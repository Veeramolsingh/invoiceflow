"""Generate the two same-amount fixtures in data/robustness/ (separate from make_samples.py so the
demo invoices, whose hashes key the offline extraction cache, are never regenerated)."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import make_samples as ms  # noqa: E402

OUT = ms.ROOT / "data" / "robustness"

RECURRING = {"layout": "plain", "vendor": ms.GREENLEAF,
             "meta": [("Invoice", "GFS-1098"), ("Date", "October 26, 2026"), ("PO Number", "PO-4507"), ("Terms", "Net 30")],
             "lines": [("Janitorial services: monthly contract, October 2026", 1, 4200.00, 4200.00)],
             "totals": [("Subtotal", 4200.00), ("Sales Tax (8.875%)", 372.75), ("TOTAL DUE", 4572.75)],
             "footer": ["Pay to Harborview Bank, acct 6620447310, ABA 021407912"], "footer_title": "Remit",
             "thanks": "Greenleaf: keeping New York clean since 2009."}

RESEND = ms.meridian("MCG-2026-0931R", "October 8, 2026", "October 23, 2026", "September 2026", 96, "September 2026")

if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    ms.render(RECURRING, OUT / "recurring_greenleaf_oct.pdf")
    ms.render(RESEND, OUT / "resent_meridian_new_number.pdf")
    print("wrote 2 fixtures")
