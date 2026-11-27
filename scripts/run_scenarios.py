"""Regression test: reset, run every sample in order through the real pipeline
(real LLM calls), and assert each decision and reason code is the designed one.

    python scripts/run_scenarios.py            # all samples
    python scripts/run_scenarios.py --repeat 3 # run the whole set 3x to check stability
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import db, pipeline  # noqa: E402
from app.config import SAMPLES_DIR, UPLOADS  # noqa: E402


ROBUST_DIR = ROOT / "data" / "robustness"


def run_once() -> tuple[int, int]:
    db.init(reset=True)
    manifest = [(SAMPLES_DIR, s) for s in json.loads((SAMPLES_DIR / "manifest.json").read_text(encoding="utf-8"))]
    manifest += [(ROBUST_DIR, s) for s in json.loads((ROBUST_DIR / "manifest.json").read_text(encoding="utf-8"))]
    ok = 0
    for folder, s in manifest:
        data = (folder / s["file"]).read_bytes()
        rid = uuid.uuid4().hex[:12]
        ext = Path(s["file"]).suffix.lower()
        path = UPLOADS / f"{rid}{ext}"
        path.write_bytes(data)
        db.create_run(rid, s["file"], ext, hashlib.sha256(data).hexdigest(), "test")
        t = time.perf_counter()
        pipeline.run(rid, path, s["file"])
        r = db.get_run(rid)
        codes = [x["code"] for x in r["result"]["reasons"]]
        missing = [c for c in s["expect_codes"] if c not in codes]
        unwanted = [c for c in s.get("absent_codes", []) if c in codes]
        passed = r["decision"] == s["expect"] and not missing and not unwanted
        ok += passed
        print(f"{'PASS' if passed else 'FAIL'}  {s['file']:<36} {r['decision']:<9} "
              f"{time.perf_counter() - t:5.1f}s  {', '.join(codes) or '-'}")
        if not passed:
            print(f"      expected {s['expect']} with {s['expect_codes']} and without {s.get('absent_codes', [])}; headline: {r['headline']}")
    return ok, len(manifest)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--repeat", type=int, default=1)
    a = ap.parse_args()
    total_ok = total = 0
    for i in range(a.repeat):
        if a.repeat > 1:
            print(f"--- pass {i + 1}/{a.repeat}")
        o, n = run_once()
        total_ok, total = total_ok + o, total + n
    print(f"\n{total_ok}/{total} scenarios behaved as designed")
    sys.exit(0 if total_ok == total else 1)
