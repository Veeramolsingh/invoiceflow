"""SQLite persistence: vendor master, POs, runs, run events and the PO ledger.

SQLite because the whole system is one process with one writer (the run
worker), it needs zero setup to demo, and every run is auditable with plain SQL.
"""
from __future__ import annotations

import csv
import json
import shutil
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal

from .config import DATA_DIR, DB_PATH, PAGES, STORAGE, UPLOADS

SCHEMA = """
CREATE TABLE IF NOT EXISTS vendors (
  vendor_id TEXT PRIMARY KEY, legal_name TEXT NOT NULL, aliases TEXT, tax_id TEXT,
  address TEXT, bank_name TEXT, account_number TEXT, routing_number TEXT,
  payment_terms_days INTEGER, status TEXT, contact_email TEXT, phone TEXT
);
CREATE TABLE IF NOT EXISTS purchase_orders (
  po_number TEXT PRIMARY KEY, vendor_id TEXT NOT NULL, po_date TEXT, status TEXT,
  buyer TEXT, currency TEXT
);
CREATE TABLE IF NOT EXISTS po_lines (
  po_number TEXT NOT NULL, line_no INTEGER NOT NULL, description TEXT NOT NULL,
  taxable INTEGER NOT NULL, qty_ordered REAL NOT NULL, unit_price TEXT NOT NULL,
  qty_billed REAL NOT NULL DEFAULT 0, amount_billed TEXT NOT NULL DEFAULT '0',
  PRIMARY KEY (po_number, line_no)
);
CREATE TABLE IF NOT EXISTS runs (
  id TEXT PRIMARY KEY, seq INTEGER, created_at TEXT, finished_at TEXT, file_name TEXT,
  file_ext TEXT, file_sha256 TEXT, source TEXT, status TEXT, decision TEXT,
  vendor_id TEXT, vendor_name TEXT, invoice_number TEXT, invoice_number_canon TEXT,
  invoice_date TEXT, po_number TEXT, net_amount TEXT, total_amount TEXT,
  headline TEXT, owner TEXT, duration_ms INTEGER, result_json TEXT,
  review_status TEXT, reviewed_by TEXT, review_note TEXT, reviewed_at TEXT,
  posted INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS run_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL, ts TEXT,
  stage TEXT, status TEXT, payload TEXT
);
CREATE INDEX IF NOT EXISTS ix_events_run ON run_events(run_id, id);
CREATE TABLE IF NOT EXISTS ledger (
  id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, po_number TEXT, line_no INTEGER,
  qty REAL, amount TEXT, posted_at TEXT, reason TEXT
);
CREATE TABLE IF NOT EXISTS extraction_cache (
  sha256 TEXT PRIMARY KEY, model TEXT, payload TEXT, created_at TEXT
);
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _json_default(o):
    if isinstance(o, Decimal):
        return format(o, "f")
    raise TypeError(type(o))


def dumps(o) -> str:
    return json.dumps(o, default=_json_default)


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


@contextmanager
def tx():
    c = connect()
    try:
        yield c
        c.commit()
    finally:
        c.close()


def init(reset: bool = False) -> None:
    for d in (STORAGE, UPLOADS, PAGES):
        d.mkdir(parents=True, exist_ok=True)
    with tx() as c:
        c.executescript(SCHEMA)
        if reset:
            # Keep extraction_cache: it is the offline fallback, not business state.
            for t in ("vendors", "purchase_orders", "po_lines", "runs", "run_events", "ledger"):
                c.execute(f"DELETE FROM {t}")
        if c.execute("SELECT COUNT(*) FROM vendors").fetchone()[0] == 0:
            _seed(c)
        # Ship verified extractions of the demo invoices: if the LLM provider is down during a
        # demo, the samples still run (labelled "cached"). Live extraction is always tried first.
        seed_cache = DATA_DIR / "extraction_cache.json"
        if seed_cache.exists() and c.execute("SELECT COUNT(*) FROM extraction_cache").fetchone()[0] == 0:
            for e in json.loads(seed_cache.read_text(encoding="utf-8")):
                c.execute("INSERT OR IGNORE INTO extraction_cache VALUES (?,?,?,?)",
                          (e["sha256"], e["model"], json.dumps(e["payload"]), e["created_at"]))
    if reset:
        for d in (UPLOADS, PAGES):
            shutil.rmtree(d, ignore_errors=True)
            d.mkdir(parents=True, exist_ok=True)


def _seed(c: sqlite3.Connection) -> None:
    with open(DATA_DIR / "vendors.csv", newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            c.execute(
                "INSERT INTO vendors VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (r["vendor_id"], r["legal_name"], r["aliases"], r["tax_id"], r["address"],
                 r["bank_name"], r["account_number"], r["routing_number"],
                 int(r["payment_terms_days"]), r["status"], r["contact_email"], r["phone"]),
            )
    with open(DATA_DIR / "purchase_orders.csv", newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            c.execute(
                "INSERT OR IGNORE INTO purchase_orders VALUES (?,?,?,?,?,?)",
                (r["po_number"], r["vendor_id"], r["po_date"], r["status"], r["buyer"], r["currency"]),
            )
            qty_billed = float(r["qty_billed_to_date"] or 0)
            unit = Decimal(r["unit_price"])
            c.execute(
                "INSERT INTO po_lines VALUES (?,?,?,?,?,?,?,?)",
                (r["po_number"], int(r["line_no"]), r["description"], int(r["taxable"]),
                 float(r["qty_ordered"]), str(unit), qty_billed,
                 str((unit * Decimal(str(qty_billed))).quantize(Decimal("0.01")))),
            )


# ---------------------------------------------------------------- reads
def vendors() -> list[dict]:
    with tx() as c:
        return [dict(r) for r in c.execute("SELECT * FROM vendors ORDER BY vendor_id")]


def vendor(vendor_id: str) -> dict | None:
    with tx() as c:
        r = c.execute("SELECT * FROM vendors WHERE vendor_id=?", (vendor_id,)).fetchone()
        return dict(r) if r else None


def _po_with_lines(c, r) -> dict:
    po = dict(r)
    lines = [dict(x) for x in c.execute(
        "SELECT * FROM po_lines WHERE po_number=? ORDER BY line_no", (po["po_number"],))]
    total = sum((Decimal(l["unit_price"]) * Decimal(str(l["qty_ordered"])) for l in lines), Decimal(0))
    billed = sum((Decimal(l["amount_billed"]) for l in lines), Decimal(0))
    po["lines"] = lines
    po["total"] = total.quantize(Decimal("0.01"))
    po["billed"] = billed.quantize(Decimal("0.01"))
    po["remaining"] = (total - billed).quantize(Decimal("0.01"))
    return po


def po(po_number: str) -> dict | None:
    with tx() as c:
        r = c.execute("SELECT * FROM purchase_orders WHERE po_number=?", (po_number,)).fetchone()
        return _po_with_lines(c, r) if r else None


def all_pos() -> list[dict]:
    with tx() as c:
        rows = c.execute("SELECT * FROM purchase_orders ORDER BY po_number").fetchall()
        out = []
        for r in rows:
            p = _po_with_lines(c, r)
            p["vendor_name"] = (c.execute("SELECT legal_name FROM vendors WHERE vendor_id=?",
                                          (p["vendor_id"],)).fetchone() or [None])[0]
            p["invoices"] = [dict(x) for x in c.execute(
                "SELECT id, seq, invoice_number, total_amount, decision, review_status, posted "
                "FROM runs WHERE po_number=? AND status='done' ORDER BY seq", (p["po_number"],))]
            out.append(p)
        return out


def po_numbers() -> list[str]:
    with tx() as c:
        return [r[0] for r in c.execute("SELECT po_number FROM purchase_orders")]


def open_pos_for_vendor(vendor_id: str) -> list[dict]:
    with tx() as c:
        rows = c.execute("SELECT * FROM purchase_orders WHERE vendor_id=? AND status='open'",
                         (vendor_id,)).fetchall()
        return [_po_with_lines(c, r) for r in rows]


EFFECTIVE = ("CASE WHEN review_status='approved' THEN 'APPROVED' "
             "WHEN review_status='rejected' THEN 'REJECTED' ELSE decision END")


def prior_invoices(exclude_run: str) -> list[dict]:
    """Completed, non-rejected invoices: the population duplicates are checked against."""
    with tx() as c:
        return [dict(r) for r in c.execute(
            f"SELECT *, {EFFECTIVE} AS effective FROM runs WHERE status='done' AND id<>? "
            f"AND {EFFECTIVE}<>'REJECTED' ORDER BY seq", (exclude_run,))]


# ---------------------------------------------------------------- runs
def create_run(run_id: str, file_name: str, file_ext: str, sha: str, source: str) -> int:
    with tx() as c:
        seq = (c.execute("SELECT COALESCE(MAX(seq),0)+1 FROM runs").fetchone()[0])
        c.execute(
            "INSERT INTO runs (id, seq, created_at, file_name, file_ext, file_sha256, source, status) "
            "VALUES (?,?,?,?,?,?,?, 'queued')",
            (run_id, seq, now_iso(), file_name, file_ext, sha, source))
        return seq


def update_run(run_id: str, **fields) -> None:
    if not fields:
        return
    cols = ", ".join(f"{k}=?" for k in fields)
    vals = [str(v) if isinstance(v, Decimal) else v for v in fields.values()]
    with tx() as c:
        c.execute(f"UPDATE runs SET {cols} WHERE id=?", (*vals, run_id))


def get_run(run_id: str) -> dict | None:
    with tx() as c:
        r = c.execute(f"SELECT *, {EFFECTIVE} AS effective FROM runs WHERE id=?", (run_id,)).fetchone()
        if not r:
            return None
        d = dict(r)
        d["result"] = json.loads(d.pop("result_json") or "null")
        return d


def list_runs(limit: int = 200) -> list[dict]:
    with tx() as c:
        rows = c.execute(
            f"SELECT id, seq, created_at, finished_at, file_name, source, status, decision, "
            f"vendor_id, vendor_name, invoice_number, invoice_date, po_number, net_amount, "
            f"total_amount, headline, owner, duration_ms, review_status, reviewed_by, posted, "
            f"{EFFECTIVE} AS effective FROM runs ORDER BY seq DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]


def add_event(run_id: str, stage: str, status: str, payload: dict) -> None:
    with tx() as c:
        c.execute("INSERT INTO run_events (run_id, ts, stage, status, payload) VALUES (?,?,?,?,?)",
                  (run_id, now_iso(), stage, status, dumps(payload)))


def events_after(run_id: str, after_id: int) -> list[dict]:
    with tx() as c:
        rows = c.execute("SELECT * FROM run_events WHERE run_id=? AND id>? ORDER BY id",
                         (run_id, after_id)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["payload"] = json.loads(d["payload"])
            out.append(d)
        return out


def post_ledger(run_id: str, postings: list[dict], reason: str) -> None:
    """Consume PO quantity/amount. Idempotent per run via runs.posted."""
    with tx() as c:
        if c.execute("SELECT posted FROM runs WHERE id=?", (run_id,)).fetchone()[0]:
            return
        for p in postings:
            row = c.execute("SELECT qty_billed, amount_billed FROM po_lines WHERE po_number=? AND line_no=?",
                            (p["po_number"], p["line_no"])).fetchone()
            new_amount = (Decimal(row["amount_billed"]) + Decimal(str(p["amount"]))).quantize(Decimal("0.01"))
            c.execute("UPDATE po_lines SET qty_billed=?, amount_billed=? WHERE po_number=? AND line_no=?",
                      (row["qty_billed"] + float(p["qty"]), str(new_amount), p["po_number"], p["line_no"]))
            c.execute("INSERT INTO ledger (run_id, po_number, line_no, qty, amount, posted_at, reason) "
                      "VALUES (?,?,?,?,?,?,?)",
                      (run_id, p["po_number"], p["line_no"], float(p["qty"]), str(p["amount"]),
                       now_iso(), reason))
        c.execute("UPDATE runs SET posted=1 WHERE id=?", (run_id,))


def stats() -> dict:
    with tx() as c:
        rows = c.execute(
            f"SELECT {EFFECTIVE} AS eff, decision, review_status, total_amount, duration_ms "
            f"FROM runs WHERE status='done'").fetchall()
        n = len(rows)
        by = {"APPROVED": 0, "ON_HOLD": 0, "REJECTED": 0}
        auto = 0
        value_approved = Decimal(0)
        durations = []
        for r in rows:
            by[r["eff"]] = by.get(r["eff"], 0) + 1
            if r["decision"] == "APPROVED":
                auto += 1
            if r["eff"] == "APPROVED" and r["total_amount"]:
                value_approved += Decimal(r["total_amount"])
            if r["duration_ms"]:
                durations.append(r["duration_ms"])
        durations.sort()
        pending = c.execute("SELECT COUNT(*) FROM runs WHERE status='done' AND decision='ON_HOLD' "
                            "AND review_status IS NULL").fetchone()[0]
        running = c.execute("SELECT COUNT(*) FROM runs WHERE status IN ('queued','running')").fetchone()[0]
        return {
            "processed": n,
            "auto_approved": auto,
            "straight_through_pct": round(100 * auto / n) if n else 0,
            "by_status": by,
            "pending_review": pending,
            "in_flight": running,
            "value_approved": str(value_approved.quantize(Decimal("0.01"))),
            "median_ms": durations[len(durations) // 2] if durations else None,
        }


def cache_get(sha: str) -> dict | None:
    with tx() as c:
        r = c.execute("SELECT * FROM extraction_cache WHERE sha256=?", (sha,)).fetchone()
        return dict(r) if r else None


def cache_put(sha: str, model: str, payload: dict) -> None:
    with tx() as c:
        c.execute("INSERT OR REPLACE INTO extraction_cache VALUES (?,?,?,?)",
                  (sha, model, dumps(payload), now_iso()))
