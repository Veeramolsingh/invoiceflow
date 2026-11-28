"""Unit tests for the same-amount rule (no LLM, no database): recurring bills must pass,
re-sent invoices must be caught.   python scripts/test_duplicates.py"""
from __future__ import annotations

import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.match import classify_same_amount  # noqa: E402

GAP = 20


def prior(total, day, po="PO-4507", number="GFS-1"):
    return {"total_amount": str(total), "invoice_date": day, "po_number": po, "invoice_number": number, "seq": 1, "id": "x"}


def verdict(total, day, po, priors):
    return classify_same_amount(Decimal(str(total)), day, po, priors, GAP)["verdict"]


CASES = [
    # (name, total, invoice date, cited PO, earlier invoices, expected)
    ("monthly contract, 30 days apart, same PO", 4572.75, date(2026, 11, 25), "PO-4507",
     [prior(4572.75, "2026-10-26")], "recurring"),
    ("monthly, 31 days, PO printed differently (PO#4507)", 4572.75, date(2026, 11, 25), "PO#4507",
     [prior(4572.75, "2026-10-25")], "recurring"),
    ("quarterly retainer, 91 days apart", 9000, date(2026, 11, 1), "PO-1",
     [prior(9000, "2026-08-02", po="PO-1")], "recurring"),
    ("re-sent under a new number 5 days later, same PO", 14400, date(2026, 10, 8), "PO-4503",
     [prior(14400, "2026-10-03", po="PO-4503")], "suspected"),
    ("re-sent the very next day", 14400, date(2026, 10, 4), "PO-4503",
     [prior(14400, "2026-10-03", po="PO-4503")], "suspected"),
    ("just inside the limit: 19 days", 500, date(2026, 11, 20), "PO-9",
     [prior(500, "2026-11-01", po="PO-9")], "suspected"),
    ("exactly at the limit: 20 days is recurring", 500, date(2026, 11, 21), "PO-9",
     [prior(500, "2026-11-01", po="PO-9")], "recurring"),
    ("same amount days apart but different POs: two separate orders", 1850, date(2026, 11, 12), "PO-4508",
     [prior(1850, "2026-11-10", po="PO-4600")], "none"),
    ("same amount, only one side cites a PO: still compared", 1850, date(2026, 11, 12), None,
     [prior(1850, "2026-11-10", po="PO-4508")], "suspected"),
    ("different amount", 4572.75, date(2026, 11, 25), "PO-4507", [prior(4600, "2026-11-24")], "none"),
    ("amount differs by a cent: still the same amount", 100.00, date(2026, 11, 2), "PO-1",
     [prior(100.01, "2026-11-01", po="PO-1")], "suspected"),
    ("no earlier invoices", 4572.75, date(2026, 11, 25), "PO-4507", [], "none"),
    ("earlier invoice has no date: ignored", 4572.75, date(2026, 11, 25), "PO-4507",
     [prior(4572.75, None)], "none"),
    ("a monthly bill AND a re-send nearby: the re-send is what matters", 4572.75, date(2026, 11, 26), "PO-4507",
     [prior(4572.75, "2026-10-26"), prior(4572.75, "2026-11-25")], "suspected"),
]


def main() -> int:
    bad = 0
    for name, total, day, po, priors, expected in CASES:
        got = verdict(total, day, po, priors)
        ok = got == expected
        bad += not ok
        print(f"{'PASS' if ok else 'FAIL'}  {name:<66} {got}" + ("" if ok else f"  (expected {expected})"))
    print(f"\n{len(CASES) - bad}/{len(CASES)} cases correct")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
