"""Deterministic normalisation helpers: money, dates, identifiers, names, text similarity."""
from __future__ import annotations

import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from difflib import SequenceMatcher

CENT = Decimal("0.01")


def money(v) -> Decimal | None:
    """Parse a number the model returned (or a printed string) into Decimal cents."""
    if v is None or v == "":
        return None
    if isinstance(v, (int, float, Decimal)):
        return Decimal(str(v)).quantize(CENT)
    s = re.sub(r"[^\d.\-()]", "", str(v))
    neg = s.startswith("(") and s.endswith(")")
    s = s.strip("()")
    try:
        d = Decimal(s).quantize(CENT)
    except InvalidOperation:
        return None
    return -d if neg else d


def qty(v) -> Decimal | None:
    if v is None or v == "":
        return None
    try:
        return Decimal(str(v))
    except InvalidOperation:
        return None


_DATE_FORMATS = ("%Y-%m-%d", "%B %d, %Y", "%b %d, %Y", "%d %B %Y", "%d %b %Y",
                 "%m/%d/%Y", "%m/%d/%y", "%d-%b-%Y", "%b. %d, %Y")


def parse_date(iso: str | None, printed: str | None = None) -> date | None:
    for cand in (iso, printed):
        if not cand:
            continue
        c = cand.strip().replace("Sept", "Sep")
        for fmt in _DATE_FORMATS:
            try:
                return datetime.strptime(c, fmt).date()
            except ValueError:
                continue
    return None


def alnum(s: str | None) -> str:
    return re.sub(r"[^A-Z0-9]", "", (s or "").upper())


_INV_PREFIX = re.compile(r"^(INVOICE|INV|NO|NUMBER|NUM|BILL)+")


def canon_invoice_number(s: str | None) -> str | None:
    """'INV-010482', 'Invoice # 10482', 'inv 10482' -> '10482'.

    Vendors re-send invoices with cosmetic changes to the number; canonicalising
    is what turns a disguised duplicate into an exact one.
    """
    if not s:
        return None
    a = _INV_PREFIX.sub("", alnum(s))
    a = a.lstrip("0")
    return a or None


def canon_po(s: str | None) -> str | None:
    """'PO-4501', 'PO#4501', 'P.O. 4501', 'Purchase Order 4501' -> '4501'."""
    if not s:
        return None
    a = alnum(s)
    a = re.sub(r"^(PURCHASEORDER|PONUMBER|PONO|PO)+", "", a).lstrip("0")
    return a or None


def digits(s: str | None) -> str:
    return re.sub(r"\D", "", s or "")


_SUFFIXES = {"llc", "inc", "ltd", "llp", "lp", "co", "corp", "corporation", "company",
             "the", "incorporated", "limited", "group", "plc"}


def canon_name(s: str | None) -> str:
    words = re.sub(r"[^a-z0-9 ]", " ", (s or "").lower().replace("&", " and ")).split()
    return " ".join(w for w in words if w not in _SUFFIXES)


def name_similarity(a: str | None, b: str | None) -> float:
    ca, cb = canon_name(a), canon_name(b)
    if not ca or not cb:
        return 0.0
    if ca == cb:
        return 1.0
    return SequenceMatcher(None, ca, cb).ratio()


_STOP = {"the", "a", "an", "of", "for", "and", "with", "per", "to", "in", "on", "x", "pcs",
         "each", "ea", "case", "pack", "unit", "units", "item", "items", "services", "service"}
_SYNONYMS = {"chairs": "chair", "cartridges": "cartridge", "monitors": "monitor", "laptops": "laptop",
             "notebook": "laptop", "notebooks": "laptop", "stations": "station", "docks": "dock",
             "docking": "dock", "reams": "ream", "markers": "marker", "notes": "note",
             "hrs": "hours", "hour": "hours", "lb": "lb", "consultancy": "consulting",
             "cleaning": "clean", "janitorial": "janitorial", "monthly": "month"}


def tokens(s: str | None) -> set[str]:
    out = set()
    for w in re.findall(r"[a-z0-9]+", (s or "").lower()):
        w = _SYNONYMS.get(w, w)
        if w in _STOP or len(w) < 2:
            continue
        out.add(w)
    return out


def text_similarity(a: str | None, b: str | None) -> float:
    """Blend of token overlap (robust to word order) and character similarity."""
    ta, tb = tokens(a), tokens(b)
    if not ta or not tb:
        return 0.0
    overlap = len(ta & tb) / min(len(ta), len(tb))
    seq = SequenceMatcher(None, " ".join(sorted(ta)), " ".join(sorted(tb))).ratio()
    return round(0.65 * overlap + 0.35 * seq, 3)


def edit_distance(a: str, b: str) -> int:
    """Levenshtein distance (small strings: IDs, account numbers)."""
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def fmt_qty(d) -> str:
    """240.0 -> '240', 1.50 -> '1.5' (never scientific notation)."""
    if d is None:
        return "—"
    return format(Decimal(str(d)).normalize(), "f")


def fmt_money(d: Decimal | None) -> str:
    return "—" if d is None else f"${d:,.2f}"
