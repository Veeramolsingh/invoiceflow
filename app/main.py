"""HTTP API + static UI. One process: API, run worker and UI, deployable as a single container."""
from __future__ import annotations

import asyncio
import hashlib
import json
import queue
import shutil
import threading
import uuid
from contextlib import asynccontextmanager
from decimal import Decimal
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import db, extract, pipeline
from .config import COMPANY_NAME, GROQ_API_KEY, TEXT_FALLBACK_MODEL, TEXT_MODEL, VISION_MODEL, POLICY, ROOT, SAMPLES_DIR, UPLOADS

ALLOWED = {".pdf", ".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff"}
MAX_BYTES = 15 * 1024 * 1024
MAX_QUEUE = 25

# Single worker, FIFO queue: runs execute one at a time and in arrival order,
# so the PO ledger is never updated by two invoices at once.
JOBS: "queue.Queue[tuple[str, Path, str]]" = queue.Queue()


def _worker():
    while True:
        run_id, path, name = JOBS.get()
        try:
            pipeline.run(run_id, path, name)
        except Exception as e:  # noqa: BLE001 - last-resort guard; pipeline already parks its own errors
            db.update_run(run_id, status="done", decision="ON_HOLD", headline=f"System error: {e}", owner="AP clerk")
        finally:
            JOBS.task_done()


@asynccontextmanager
async def lifespan(_: FastAPI):
    db.init()
    threading.Thread(target=_worker, daemon=True, name="run-worker").start()
    yield


app = FastAPI(title="InvoiceFlow", lifespan=lifespan)


def _json(o, status=200):
    return JSONResponse(json.loads(db.dumps(o)), status_code=status)


def _enqueue(data: bytes, name: str, source: str) -> dict:
    ext = Path(name).suffix.lower()
    if ext not in ALLOWED:
        raise HTTPException(400, f"Unsupported file type {ext or '(none)'}. Send a PDF or an image.")
    if len(data) > MAX_BYTES:
        raise HTTPException(413, "File larger than 15 MB")
    if JOBS.qsize() >= MAX_QUEUE:
        # Public demo link: cap the backlog so nobody can flood the queue or exhaust the LLM quota.
        raise HTTPException(429, f"{MAX_QUEUE} invoices are already queued. Try again in a minute.")
    run_id = uuid.uuid4().hex[:12]
    path = UPLOADS / f"{run_id}{ext}"
    path.write_bytes(data)
    seq = db.create_run(run_id, name, ext, hashlib.sha256(data).hexdigest(), source)
    JOBS.put((run_id, path, name))
    return {"id": run_id, "seq": seq}


# ------------------------------------------------------------------ API
@app.get("/api/health")
def health():
    return {"ok": True, "text_model": TEXT_MODEL, "text_fallback_model": TEXT_FALLBACK_MODEL, "vision_model": VISION_MODEL,
            "llm_configured": bool(GROQ_API_KEY), "company": COMPANY_NAME, "queue": JOBS.qsize()}


@app.get("/api/stats")
def stats():
    return _json(db.stats())


@app.get("/api/runs")
def runs(limit: int = 200):
    return _json(db.list_runs(limit))


@app.post("/api/runs")
async def upload(file: UploadFile = File(...)):
    data = await file.read()
    return _enqueue(data, file.filename or "invoice.pdf", "upload")


@app.get("/api/runs/{run_id}")
def run_detail(run_id: str):
    r = db.get_run(run_id)
    if not r:
        raise HTTPException(404, "run not found")
    r["events"] = db.events_after(run_id, 0)
    r["ledger"] = []
    return _json(r)


@app.get("/api/runs/{run_id}/events")
async def run_events(run_id: str, request: Request):
    if not db.get_run(run_id):
        raise HTTPException(404, "run not found")

    async def gen():
        last = 0
        while True:
            evs = db.events_after(run_id, last)
            for e in evs:
                last = e["id"]
                yield f"id: {e['id']}\ndata: {db.dumps(e)}\n\n"
            run = db.get_run(run_id)
            if run["status"] == "done":
                for e in db.events_after(run_id, last):  # flush anything written after the read
                    last = e["id"]
                    yield f"id: {e['id']}\ndata: {db.dumps(e)}\n\n"
                yield "event: end\ndata: {}\n\n"
                return
            if await request.is_disconnected():
                return
            await asyncio.sleep(0.12)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.get("/api/runs/{run_id}/file")
def run_file(run_id: str):
    r = db.get_run(run_id)
    if not r:
        raise HTTPException(404)
    return FileResponse(UPLOADS / f"{run_id}{r['file_ext']}", filename=r["file_name"])


@app.get("/api/runs/{run_id}/page/{n}")
def run_page(run_id: str, n: int):
    r = db.get_run(run_id)
    if not r:
        raise HTTPException(404)
    try:
        return FileResponse(extract.page_png(run_id, UPLOADS / f"{run_id}{r['file_ext']}", n), media_type="image/png")
    except IndexError:
        raise HTTPException(404, "no such page")


class Review(BaseModel):
    action: str  # approve | reject
    reviewer: str
    note: str = ""


@app.post("/api/runs/{run_id}/review")
def review(run_id: str, body: Review):
    r = db.get_run(run_id)
    if not r or r["status"] != "done":
        raise HTTPException(404, "run not found or still running")
    if r["decision"] != "ON_HOLD" or r["review_status"]:
        raise HTTPException(409, "Only invoices on hold and not yet reviewed can be reviewed")
    if body.action not in ("approve", "reject"):
        raise HTTPException(400, "action must be approve or reject")
    if not body.reviewer.strip():
        raise HTTPException(400, "reviewer name is required")
    if body.action == "approve" and len(body.note.strip()) < 5:
        raise HTTPException(400, "Overriding a hold needs a note explaining why (audit trail)")
    if body.action == "approve":
        postings = [{**p, "qty": Decimal(str(p["qty"])), "amount": Decimal(str(p["amount"]))}
                    for p in (r["result"] or {}).get("postings", [])]
        db.post_ledger(run_id, postings, f"approved by {body.reviewer}: {body.note}")
    db.update_run(run_id, review_status="approved" if body.action == "approve" else "rejected",
                  reviewed_by=body.reviewer.strip(), review_note=body.note.strip(), reviewed_at=db.now_iso())
    db.add_event(run_id, "review", "pass" if body.action == "approve" else "reject",
                 {"label": "Human review", "summary": f"{body.action.title()}d by {body.reviewer}",
                  "checks": [], "data": {"note": body.note}, "ms": 0})
    return _json(db.get_run(run_id))


@app.get("/api/samples")
def samples():
    return json.loads((SAMPLES_DIR / "manifest.json").read_text(encoding="utf-8"))


@app.get("/api/samples/{name}/file")
def sample_file(name: str):
    p = (SAMPLES_DIR / name).resolve()
    if p.parent != SAMPLES_DIR.resolve() or not p.exists():
        raise HTTPException(404)
    return FileResponse(p)


@app.post("/api/samples/{name}/run")
def run_sample(name: str):
    p = (SAMPLES_DIR / name).resolve()
    if p.parent != SAMPLES_DIR.resolve() or not p.exists():
        raise HTTPException(404, "sample not found")
    return _enqueue(p.read_bytes(), name, "sample")


@app.post("/api/samples/run-all")
def run_all_samples():
    return [_enqueue((SAMPLES_DIR / s["file"]).read_bytes(), s["file"], "sample") for s in samples()]


@app.get("/api/pos")
def pos():
    return _json(db.all_pos())


@app.get("/api/vendors")
def vendors():
    out = []
    for v in db.vendors():
        v = dict(v)
        v["account_number"] = "••••" + v["account_number"][-4:]
        out.append(v)
    return out


@app.get("/api/policy")
def policy():
    return _json({
        "company": COMPANY_NAME,
        "thresholds": [{"key": k, "value": v[0], "unit": v[1], "label": v[2], "why": v[3]} for k, v in POLICY.items()],
        "rules": [{"code": k, "stage": v[0], "outcome": v[1], "owner": v[2], "meaning": v[3]}
                  for k, v in pipeline.RULEBOOK.items()],
        "stages": [{"key": k, "label": l, "description": d} for k, l, d in pipeline.STAGES],
        "models": {"text": TEXT_MODEL, "text_fallback": TEXT_FALLBACK_MODEL, "vision": VISION_MODEL},
    })


@app.post("/api/reset")
def reset():
    if JOBS.qsize():
        raise HTTPException(409, "Runs are still queued; try again in a moment")
    db.init(reset=True)
    return {"ok": True}


app.mount("/", StaticFiles(directory=ROOT / "static", html=True), name="static")
