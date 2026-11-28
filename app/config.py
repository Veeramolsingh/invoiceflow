"""Central configuration: paths, models and the AP policy.

Every threshold the rules engine uses lives in POLICY, so the rulebook a
reviewer sees in the UI is exactly the one the code runs.
"""
from __future__ import annotations

import os
from datetime import date
from decimal import Decimal
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

GROQ_API_KEY = os.getenv("GROQ_API_KEY", "").strip()
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
# Two routes. A PDF with a text layer carries exact characters, so it goes to a
# text model (cheaper, no misreads of pixels). A scan has no characters, so it
# goes to a vision model. Each Groq model has its own token budget, so splitting
# routes across models also keeps one busy route from starving the other.
TEXT_MODEL = os.getenv("TEXT_MODEL", "openai/gpt-oss-120b")
TEXT_FALLBACK_MODEL = os.getenv("TEXT_FALLBACK_MODEL", "openai/gpt-oss-20b")
VISION_MODEL = os.getenv("VISION_MODEL", "qwen/qwen3.8-27b")

DATA_DIR = ROOT / "data"
SAMPLES_DIR = DATA_DIR / "samples"
STORAGE = ROOT / "storage"
UPLOADS = STORAGE / "uploads"
PAGES = STORAGE / "pages"
DB_PATH = STORAGE / "invoiceflow.db"

# The company the invoices are addressed to (the "buyer").
COMPANY_NAME = "Hollis & Reed Manufacturing Inc."
AP_EMAIL = "ap@hollisreed.example"


def today() -> date:
    """Business date. AS_OF_DATE pins it for reproducible demos/tests."""
    v = os.getenv("AS_OF_DATE")
    return date.fromisoformat(v) if v else date.today()


# key -> (value, unit, label, why)
POLICY: dict[str, tuple] = {
    "unit_price_tolerance_pct": (
        Decimal("1.0"), "%", "Unit price tolerance",
        "An invoice unit price may exceed the PO price by at most this much. "
        "Above it, the buyer who negotiated the price must approve.",
    ),
    "po_amount_tolerance_pct": (
        Decimal("1.0"), "%", "PO overrun tolerance (percent)",
        "Cumulative billing against a PO may exceed the PO value by the "
        "smaller of this percentage or the absolute cap below.",
    ),
    "po_amount_tolerance_abs": (
        Decimal("50.00"), "USD", "PO overrun tolerance (absolute cap)",
        "Caps the percentage tolerance so large POs cannot absorb large overruns.",
    ),
    "arithmetic_tolerance_abs": (
        Decimal("0.05"), "USD", "Arithmetic rounding tolerance",
        "Allowed rounding difference when re-adding lines, subtotal, tax and total.",
    ),
    "sales_tax_rate_pct": (
        Decimal("8.875"), "%", "Expected sales tax rate",
        "Ship-to location is New York City. Taxable PO lines must be taxed at this rate; "
        "non-taxable lines (professional services) at 0%.",
    ),
    "tax_tolerance_abs": (
        Decimal("0.10"), "USD", "Tax tolerance",
        "Allowed difference between invoiced tax and expected tax.",
    ),
    "recurring_min_gap_days": (
        20, "days", "Recurring-billing gap",
        "Same vendor + same total + same PO under a different invoice number is a suspected "
        "duplicate only if the two invoices are fewer than this many days apart. Further apart "
        "is treated as recurring billing (monthly contracts, retainers, subscriptions), not a duplicate.",
    ),
    "vendor_name_match_min": (
        0.86, "score", "Vendor name match threshold",
        "Minimum name similarity to accept a vendor when the tax ID is not printed.",
    ),
    "po_inference_min_score": (
        0.75, "score", "PO inference threshold",
        "Minimum score for suggesting a PO when the invoice does not cite one.",
    ),
    "po_inference_min_margin": (
        0.15, "score", "PO inference margin",
        "The best candidate PO must beat the runner-up by at least this much, "
        "otherwise the match is ambiguous and no suggestion is made.",
    ),
    "line_match_min": (
        0.45, "score", "Line description match threshold",
        "Minimum description similarity to pair an invoice line with a PO line.",
    ),
    "max_invoice_age_days": (
        365, "days", "Maximum invoice age",
        "Invoices older than this are held: likely stale, already paid, or past "
        "the vendor's dispute window.",
    ),
}


def P(key: str):
    return POLICY[key][0]
