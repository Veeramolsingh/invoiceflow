"""Operations shared by every front end (Streamlit UI, HTTP API): accept an
invoice, review a held invoice, list the demo samples. One implementation, so
both front ends enforce exactly the same rules."""
from __future__ import annotations

import hashlib
import json
import uuid
from decimal import Decimal
from pathlib import Path

from . import db
from .config import DATA_DIR, SAMPLES_DIR, UPLOADS

ALLOWED = {".pdf", ".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff"}
MAX_BYTES = 15 * 1024 * 1024


class UserError(ValueError):
    """A problem the person can fix (bad file, missing reviewer note)."""


def accept(data: bytes, name: str, source: str) -> tuple[str, Path]:
    """Validate and store an incoming file and create its run row. Returns (run_id, path)."""
    ext = Path(name).suffix.lower()
    if ext not in ALLOWED:
        raise UserError(f"Unsupported file type {ext or '(none)'}. Send a PDF or an image.")
    if len(data) > MAX_BYTES:
        raise UserError("File larger than 15 MB")
    run_id = uuid.uuid4().hex[:12]
    path = UPLOADS / f"{run_id}{ext}"
    path.write_bytes(data)
    db.create_run(run_id, name, ext, hashlib.sha256(data).hexdigest(), source)
    return run_id, path


def review(run_id: str, action: str, reviewer: str, note: str) -> dict:
    """A person resolves a held invoice. Approving posts its PO postings to the ledger."""
    r = db.get_run(run_id)
    if not r or r["status"] != "done":
        raise UserError("Run not found or still running")
    if r["decision"] != "ON_HOLD" or r["review_status"]:
        raise UserError("Only invoices on hold and not yet reviewed can be reviewed")
    if action not in ("approve", "reject"):
        raise UserError("Action must be approve or reject")
    reviewer, note = reviewer.strip(), note.strip()
    if not reviewer:
        raise UserError("Reviewer name is required")
    if action == "approve" and len(note) < 5:
        raise UserError("Overriding a hold needs a note explaining why (it goes in the audit trail)")
    if action == "approve":
        postings = [{**p, "qty": Decimal(str(p["qty"])), "amount": Decimal(str(p["amount"]))}
                    for p in (r["result"] or {}).get("postings", [])]
        db.post_ledger(run_id, postings, f"approved by {reviewer}: {note}")
    db.update_run(run_id, review_status="approved" if action == "approve" else "rejected",
                  reviewed_by=reviewer, review_note=note, reviewed_at=db.now_iso())
    db.add_event(run_id, "review", "pass" if action == "approve" else "reject",
                 {"label": "Human review", "summary": f"{action.title()}d by {reviewer}",
                  "checks": [], "data": {"note": note}, "ms": 0})
    return db.get_run(run_id)


def samples() -> list[dict]:
    return json.loads((SAMPLES_DIR / "manifest.json").read_text(encoding="utf-8"))


def sample_bytes(name: str) -> bytes:
    p = (SAMPLES_DIR / name).resolve()
    if p.parent != SAMPLES_DIR.resolve() or not p.exists():
        raise UserError("Sample not found")
    return p.read_bytes()


__all__ = ["accept", "review", "samples", "sample_bytes", "UserError", "DATA_DIR"]
