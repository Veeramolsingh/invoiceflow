"""Outage test: with the LLM provider unreachable (invalid key), the 10 demo invoices must still
run end to end from the verified extractions shipped in data/extraction_cache.json, labelled
as cached, and reach their designed decisions.   python scripts/test_offline.py"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
import uuid
from pathlib import Path

os.environ["GROQ_API_KEY"] = "gsk_deliberately_invalid_key_for_outage_test"  # before the engine reads config
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import db, pipeline  # noqa: E402
from app.config import SAMPLES_DIR, UPLOADS  # noqa: E402

# A brand-new database, like a fresh Streamlit Cloud container: its only cache is the shipped file.
db.DB_PATH = Path(tempfile.mkdtemp()) / "offline.db"
db.init()


def main() -> int:
    ok = 0
    manifest = json.loads((SAMPLES_DIR / "manifest.json").read_text(encoding="utf-8"))
    for s in manifest:
        data = (SAMPLES_DIR / s["file"]).read_bytes()
        rid = uuid.uuid4().hex[:12]
        path = UPLOADS / f"{rid}.pdf"
        path.write_bytes(data)
        db.create_run(rid, s["file"], ".pdf", hashlib.sha256(data).hexdigest(), "test")
        pipeline.run(rid, path, s["file"])
        r = db.get_run(rid)
        meta = r["result"].get("extraction_meta") or {}
        codes = [x["code"] for x in r["result"]["reasons"]]
        passed = (meta.get("source") == "cache" and r["decision"] == s["expect"]
                  and all(c in codes for c in s["expect_codes"]))
        ok += passed
        print(f"{'PASS' if passed else 'FAIL'}  {s['file']:<36} source={meta.get('source')!s:<6} {r['decision']}")
    print(f"\n{ok}/{len(manifest)} demo invoices reached their designed decision with the LLM unreachable")
    return 0 if ok == len(manifest) else 1


if __name__ == "__main__":
    sys.exit(main())
