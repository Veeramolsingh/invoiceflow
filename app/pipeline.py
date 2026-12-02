"""The invoice pipeline: 8 stages, every one emitting a live event.

Principles
- The LLM transcribes; deterministic code decides. Same input + same ledger
  state => same decision, every time, with a reason code for each outcome.
- Every stage runs even after a problem is found, so a reviewer (and the
  vendor) gets the complete list of issues in one pass.
- Every invoice ends in a decision. Nothing is silently dropped: failures
  become a HOLD with the reason attached.
"""
from __future__ import annotations

import hashlib
import time
import traceback
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

from . import db, extract
from . import match as M
from . import normalize as N
from .config import AP_EMAIL, COMPANY_NAME, P, today

STAGES = [
    ("intake", "Intake", "Fingerprint the file and choose the reading route"),
    ("extract", "Extract", "LLM transcribes the invoice into structured fields"),
    ("validate", "Validate", "Required fields, dates and invoice arithmetic"),
    ("vendor", "Vendor", "Approved vendor, tax ID, bank details, bill-to"),
    ("duplicate", "Duplicates", "Exact and suspected duplicates"),
    ("po", "PO match", "Find the purchase order this invoice bills against"),
    ("match", "2-way match", "Lines, unit prices, quantities, PO balance, tax"),
    ("decide", "Decision", "Approve, hold or reject, with reasons"),
]

# code -> (stage, outcome, owner, what it means). Order = priority when choosing
# the headline reason and the owner of a held invoice (fraud signals first).
RULEBOOK: dict[str, tuple[str, str, str, str]] = {
    "SYSTEM_ERROR": ("decide", "hold", "AP clerk", "The pipeline hit an unexpected error. The invoice is parked, never dropped."),
    "FILE_UNREADABLE": ("intake", "reject", "Vendor", "The file is not a readable PDF or image."),
    "DUPLICATE_FILE": ("duplicate", "reject", "AP clerk", "The identical file (same SHA-256) was already processed."),
    "DUPLICATE_INVOICE": ("duplicate", "reject", "AP clerk", "Same vendor and same invoice number (after normalisation) as an invoice already approved or in review."),
    "VENDOR_NOT_FOUND": ("vendor", "reject", "Vendor onboarding", "Vendor is not in the approved vendor master. Unonboarded vendors are never paid."),
    "VENDOR_BLOCKED": ("vendor", "reject", "AP clerk", "Vendor exists but is blocked in the vendor master."),
    "BANK_DETAILS_CHANGED": ("vendor", "hold", "Treasury", "Remittance bank details on the invoice differ from the vendor master: the classic payment-diversion fraud pattern."),
    "TAX_ID_MISMATCH": ("vendor", "hold", "Treasury", "Vendor name matches, but the printed tax ID belongs to no one or to someone else."),
    "SUSPECTED_DUPLICATE": ("duplicate", "hold", "AP clerk", "Same vendor, same amount and same PO under a different invoice number, only days after an earlier invoice. A repeat a month later is recurring billing, not a duplicate."),
    "NOT_AN_INVOICE": ("validate", "hold", "AP clerk", "No invoice number, amounts or lines: probably not an invoice. A person checks it."),
    "EXTRACTION_FAILED": ("extract", "hold", "AP clerk", "No model could read the document, even after retry and fallback. Key it manually."),
    "IDENTIFIER_NOT_IN_TEXT": ("extract", "hold", "AP clerk", "A value the model returned does not appear in the PDF's own text layer: possible misread."),
    "MISSING_INVOICE_NUMBER": ("validate", "hold", "Vendor", "No invoice number: the invoice cannot be duplicate-checked or referenced."),
    "MISSING_INVOICE_DATE": ("validate", "hold", "Vendor", "No invoice date: payment terms and duplicate windows cannot be applied."),
    "MISSING_TOTAL": ("validate", "hold", "Vendor", "No total amount printed: we never pay an amount the vendor did not state."),
    "MISSING_VENDOR_NAME": ("validate", "hold", "AP clerk", "Vendor name could not be read."),
    "INVOICE_DATE_FUTURE": ("validate", "hold", "Vendor", "Invoice is dated in the future."),
    "INVOICE_STALE": ("validate", "hold", "AP clerk", "Invoice is older than the maximum invoice age."),
    "LINE_MATH_ERROR": ("validate", "hold", "Vendor", "A line's quantity × unit price does not equal its amount."),
    "TOTALS_DONT_ADD_UP": ("validate", "hold", "Vendor", "Lines, subtotal, tax and total do not reconcile."),
    "BILL_TO_MISMATCH": ("vendor", "hold", "AP clerk", f"Invoice is not addressed to {COMPANY_NAME}."),
    "PO_VENDOR_MISMATCH": ("po", "hold", "Buyer", "The cited PO belongs to a different vendor."),
    "PO_CLOSED": ("po", "hold", "Buyer", "The cited PO is closed."),
    "PO_NOT_FOUND": ("po", "hold", "Vendor", "The cited PO number does not exist."),
    "PO_MISSING": ("po", "hold", "Vendor", "No PO cited and no open PO of this vendor fits clearly."),
    "PO_INFERRED": ("po", "hold", "AP clerk", "No PO cited; one PO fits clearly. A person confirms before money moves."),
    "CURRENCY_MISMATCH": ("match", "hold", "Buyer", "Invoice currency differs from the PO currency."),
    "UNIT_PRICE_VARIANCE": ("match", "hold", "Buyer", "Unit price is above the PO price beyond tolerance."),
    "QTY_EXCEEDS_PO": ("match", "hold", "Buyer", "Quantity billed to date (including this invoice) exceeds the quantity ordered."),
    "PO_AMOUNT_EXCEEDED": ("match", "hold", "Buyer", "Amount billed to date (including this invoice) exceeds the PO value beyond tolerance."),
    "LINE_NOT_ON_PO": ("match", "hold", "Buyer", "An invoice line matches nothing on the PO."),
    "BUNDLED_LINES": ("match", "hold", "AP clerk", "Invoice bundles several PO lines into one: quantities cannot be verified line by line."),
    "TAX_MISMATCH": ("match", "hold", "AP clerk", "Tax charged differs from the expected tax on taxable PO lines."),
}
PRIORITY = {code: i for i, code in enumerate(RULEBOOK)}
SEVERITY = {"pass": 0, "info": 1, "warn": 2, "hold": 3, "reject": 4, "skipped": -1}


def chk(code: str, status: str, title: str, detail: str = "", **extra) -> dict:
    owner = RULEBOOK[code][2] if code in RULEBOOK else None
    return {"code": code, "status": status, "title": title, "detail": detail, "owner": owner, **extra}


class Ctx:
    def __init__(self, run_id: str, path: Path, file_name: str):
        self.run_id, self.path, self.file_name = run_id, path, file_name
        self.checks: list[dict] = []
        self.info: dict | None = None
        self.sha: str | None = None
        self.fields: dict | None = None
        self.meta: dict | None = None
        self.inv: dict = {}
        self.vendor: dict | None = None
        self.po: dict | None = None
        self.po_method: str | None = None
        self.postings: list[dict] = []
        self.halt = False
        self.stage_out: dict[str, dict] = {}


# ======================================================================= stages

def st_intake(c: Ctx) -> dict:
    raw = c.path.read_bytes()
    c.sha = hashlib.sha256(raw).hexdigest()
    try:
        c.info = extract.inspect(c.path)
    except Exception as e:  # noqa: BLE001
        c.halt = True
        return {"summary": "File could not be opened",
                "checks": [chk("FILE_UNREADABLE", "reject", "File could not be opened", f"{type(e).__name__}: {e}",
                               vendor_ask="Resend the invoice as a PDF.")],
                "data": {"sha256": c.sha, "bytes": len(raw)}}
    route = ("Text PDF: text layer + page image to the vision model (text layer enables grounding checks)"
             if c.info["has_text_layer"] else
             "Scanned / image-only: page image to the vision model (verified by arithmetic, not by text)")
    return {"summary": f"{c.info['pages']} page(s), {'text layer found' if c.info['has_text_layer'] else 'no text layer: scan'}",
            "checks": [],
            "data": {"file": c.file_name, "bytes": len(raw), "sha256": c.sha, "pages": c.info["pages"],
                     "has_text_layer": c.info["has_text_layer"], "route": route}}


FIELD_LABELS = [
    ("vendor_name", "Vendor"), ("vendor_tax_id", "Vendor tax ID"), ("vendor_email", "Vendor email"), ("bill_to_name", "Bill to"),
    ("invoice_number", "Invoice number"), ("invoice_date", "Invoice date"), ("due_date", "Due date"),
    ("po_number", "PO reference"), ("currency", "Currency"), ("subtotal", "Subtotal"),
    ("tax_amount", "Tax"), ("tax_inclusive", "Tax inclusive"), ("total", "Total"),
    ("bank_name", "Bank"), ("bank_account_number", "Bank account"), ("bank_routing_number", "Routing number"),
    ("payment_terms", "Terms"), ("notes", "Notes on invoice"),
]
GROUNDED = ("invoice_number", "po_number", "vendor_tax_id", "bank_account_number", "bank_routing_number", "total")


def st_extract(c: Ctx) -> dict:
    try:
        c.fields, c.meta = extract.extract(c.path, c.info, c.sha)
    except extract.ExtractionError as e:
        c.halt = True
        return {"summary": "Extraction failed",
                "checks": [chk("EXTRACTION_FAILED", "hold", "Invoice could not be read automatically", str(e))],
                "data": {}}
    checks = []
    f = c.fields
    text_alnum = N.alnum(c.info["text"]) if c.info["has_text_layer"] else ""
    text_money = c.info["text"].replace(",", "").replace("$", "").replace(" ", "") if c.info["has_text_layer"] else ""
    rows, ungrounded = [], []
    for key, label in FIELD_LABELS:
        v = f.get(key)
        if v is None or v == "":
            state = "not_printed"
        elif key in GROUNDED and c.info["has_text_layer"]:
            if key == "total":
                ok = f"{N.money(v):.2f}" in text_money if N.money(v) is not None else False
            else:
                ok = N.alnum(str(v)) in text_alnum
            state = "verified" if ok else "not_in_text"
            if not ok:
                ungrounded.append(label)
        elif key in GROUNDED:
            state = "vision"
        else:
            state = "read"
        rows.append({"key": key, "label": label, "value": v, "state": state})
    if ungrounded:
        checks.append(chk("IDENTIFIER_NOT_IN_TEXT", "hold", f"{', '.join(ungrounded)} not found in the PDF text",
                          "The model returned a value that does not appear in the document's own text layer. "
                          "A person compares it with the PDF before anything is paid."))
    if c.meta.get("source") == "cache":
        checks.append(chk("EXTRACTED_FROM_CACHE", "warn", "Model unavailable: used the stored extraction of this exact file",
                          f"Cached {c.meta.get('cached_at')}. Errors: {'; '.join(c.meta.get('errors', []))}"))
    n_lines = len(f.get("line_items") or [])
    grounded_n = sum(1 for r in rows if r["state"] == "verified")
    summary = (f"{n_lines} line item(s) read by {c.meta['model']} in {c.meta.get('latency_ms', 0)} ms"
               + (f"; {grounded_n} identifiers verified against the text layer" if c.info["has_text_layer"] else
                  "; scan, so values are verified by arithmetic next"))
    return {"summary": summary, "checks": checks,
            "data": {"meta": c.meta, "fields": rows, "line_items": f.get("line_items") or [],
                     "evidence": {k: f.get(f"evidence_{k}") for k in ("invoice_number", "po_number", "total")}}}


def st_validate(c: Ctx) -> dict:
    f, checks, tol = c.fields, [], P("arithmetic_tolerance_abs")
    inv = c.inv
    inv["invoice_number"] = (f.get("invoice_number") or "").strip() or None
    inv["canon"] = N.canon_invoice_number(inv["invoice_number"])
    inv["invoice_date"] = N.parse_date(f.get("invoice_date"), f.get("invoice_date_as_printed"))
    inv["due_date"] = N.parse_date(f.get("due_date"))
    inv["po_cited"] = (f.get("po_number") or "").strip() or None
    inv["currency"] = (f.get("currency") or "USD").upper()
    inv["tax_inclusive"] = bool(f.get("tax_inclusive"))
    inv["vendor_name"] = f.get("vendor_name")

    if not f.get("line_items") and f.get("total") is None and not inv["invoice_number"] and not f.get("subtotal"):
        # Nothing invoice-shaped at all: stop here instead of producing a pile of misleading failures.
        c.halt = True
        return {"summary": "Not an invoice",
                "checks": [chk("NOT_AN_INVOICE", "hold", "This document does not look like an invoice",
                               "No invoice number, no amounts and no billable lines were found. "
                               "AP checks it and discards it or keys it manually.")],
                "data": {}}

    lines = []
    for li in f.get("line_items") or []:
        q, u, a = N.qty(li.get("quantity")), N.money(li.get("unit_price")), N.money(li.get("amount"))
        if q is None and u is not None and a is not None and u != 0:
            q = (a / u).quantize(Decimal("0.01"))  # e.g. a fixed-fee line printed without a quantity
        if q is None and u is None and a is not None:
            q, u = Decimal(1), a
        if a is None and q is not None and u is not None:
            a = (q * u).quantize(N.CENT)
        lines.append({"description": li.get("description") or "", "qty": q, "unit_price": u, "amount": a})
    inv["lines"] = lines

    if not inv["vendor_name"]:
        checks.append(chk("MISSING_VENDOR_NAME", "hold", "Vendor name not found on the invoice"))
    if not inv["invoice_number"]:
        checks.append(chk("MISSING_INVOICE_NUMBER", "hold", "No invoice number on the invoice",
                          "Without a number the invoice cannot be checked for duplicates or referenced in payment.",
                          vendor_ask="Reissue the invoice with a unique invoice number."))
    d = inv["invoice_date"]
    if not d:
        checks.append(chk("MISSING_INVOICE_DATE", "hold", "No invoice date on the invoice",
                          vendor_ask="Reissue the invoice with its invoice date."))
    elif d > today() + timedelta(days=1):
        checks.append(chk("INVOICE_DATE_FUTURE", "hold", f"Invoice is dated in the future ({d:%b %d, %Y})",
                          vendor_ask="Confirm the invoice date; it is later than today."))
    elif (today() - d).days > P("max_invoice_age_days"):
        checks.append(chk("INVOICE_STALE", "hold", f"Invoice is {(today() - d).days} days old",
                          f"Older than the {P('max_invoice_age_days')}-day maximum: likely already paid or disputed."))

    # ---- arithmetic
    bad_lines = [i + 1 for i, l in enumerate(lines)
                 if l["qty"] is not None and l["unit_price"] is not None and l["amount"] is not None
                 and abs(l["qty"] * l["unit_price"] - l["amount"]) > tol]
    if bad_lines:
        checks.append(chk("LINE_MATH_ERROR", "hold", f"Line {', '.join(map(str, bad_lines))}: quantity × price ≠ amount",
                          vendor_ask=f"Correct line(s) {', '.join(map(str, bad_lines))}: quantity × unit price does not equal the line amount."))
    lines_sum = sum((l["amount"] for l in lines if l["amount"] is not None), Decimal(0))
    subtotal, tax_p, total = N.money(f.get("subtotal")), N.money(f.get("tax_amount")), N.money(f.get("total"))
    rate = P("sales_tax_rate_pct") / 100
    notes = []

    if total is None:
        derived = (subtotal or lines_sum) + (tax_p or Decimal(0)) if not inv["tax_inclusive"] else lines_sum
        checks.append(chk("MISSING_TOTAL", "hold", "No total amount printed on the invoice",
                          f"The lines add up to {N.fmt_money(derived)}, but the vendor never stated the amount due.",
                          vendor_ask="State the total amount due on the invoice."))
        total = derived

    if inv["tax_inclusive"]:
        tax = tax_p if tax_p is not None else (total - total / (1 + rate)).quantize(N.CENT)
        if tax_p is None:
            notes.append(f"Tax not printed separately; derived {N.fmt_money(tax)} at {P('sales_tax_rate_pct')}%.")
        net = total - tax
        factor = (net / total) if total else Decimal(1)
        for l in lines:
            l["amount_net"] = (l["amount"] * factor).quantize(N.CENT) if l["amount"] is not None else None
            l["unit_net"] = (l["unit_price"] * factor).quantize(N.CENT) if l["unit_price"] is not None else None
        sums = [("Lines (tax-inclusive)", lines_sum, total)]
        notes.append(f"Prices include tax: net = {N.fmt_money(total)} − {N.fmt_money(tax)} tax = {N.fmt_money(net)}.")
    else:
        tax = tax_p if tax_p is not None else ((total - subtotal) if subtotal is not None else Decimal(0))
        net = subtotal if subtotal is not None else lines_sum
        for l in lines:
            l["amount_net"], l["unit_net"] = l["amount"], l["unit_price"]
        sums = []
        if subtotal is not None and lines:
            sums.append(("Lines vs subtotal", lines_sum, subtotal))
        sums.append(("Net + tax vs total", net + tax, total))
    mismatches = [(lbl, a, b) for lbl, a, b in sums if abs(a - b) > tol]
    if mismatches:
        lbl, a, b = mismatches[0]
        checks.append(chk("TOTALS_DONT_ADD_UP", "hold", f"Totals don't reconcile ({lbl}: {N.fmt_money(a)} vs {N.fmt_money(b)})",
                          vendor_ask="Correct the invoice totals: the lines, tax and total do not add up."))
    inv.update(subtotal=subtotal, tax=tax, total=total, net=net, lines_sum=lines_sum)
    if not bad_lines and not mismatches and lines:
        checks.append(chk("ARITHMETIC_OK", "pass", "Invoice arithmetic reconciles to the cent",
                          f"{len(lines)} line(s) re-multiplied and re-added; net {N.fmt_money(net)} + tax {N.fmt_money(tax)} = {N.fmt_money(total)}."))
    return {"summary": f"Net {N.fmt_money(net)} + tax {N.fmt_money(tax)} = {N.fmt_money(total)}",
            "checks": checks,
            "data": {"invoice_number": inv["invoice_number"], "canonical_number": inv["canon"],
                     "invoice_date": str(d) if d else None, "net": net, "tax": tax, "total": total,
                     "tax_inclusive": inv["tax_inclusive"], "notes": notes,
                     "reconciliation": [{"check": lbl, "computed": a, "stated": b, "ok": abs(a - b) <= tol}
                                        for lbl, a, b in sums]}}


def _d(x) -> str:
    """Nov 6, 2026"""
    if isinstance(x, str):
        x = N.parse_date(x)
    return f"{x:%b} {x.day}, {x.year}" if x else "—"


def _mask(acct: str | None) -> str:
    dg = N.digits(acct)
    return f"••••{dg[-4:]}" if dg else "—"


def st_vendor(c: Ctx) -> dict:
    f, checks = c.fields, []
    res = M.resolve_vendor(f.get("vendor_name"), f.get("vendor_tax_id"), db.vendors())
    v = res["vendor"]
    data = {"resolution": {k: res[k] for k in res if k != "vendor"}}
    if not v:
        checks.append(chk("VENDOR_NOT_FOUND", "reject", f"“{f.get('vendor_name') or 'Unknown'}” is not an approved vendor",
                          f"No tax ID match and no name match above {P('vendor_name_match_min')} "
                          f"(closest: {res.get('closest')} at {res['score']}).",
                          vendor_ask=f"You are not yet set up as a supplier to {COMPANY_NAME}. Please complete vendor "
                                     f"onboarding with our procurement team; we cannot pay invoices before that."))
        return {"summary": "Vendor not in master", "checks": checks, "data": data}
    c.vendor = v
    data["vendor"] = {k: v[k] for k in ("vendor_id", "legal_name", "tax_id", "status", "phone", "payment_terms_days")}
    if v["status"] != "active":
        checks.append(chk("VENDOR_BLOCKED", "reject", f"{v['legal_name']} is {v['status']} in the vendor master"))
    how = "tax ID" if res["method"] == "tax_id" else f"name similarity {res['score']}"
    checks.append(chk("VENDOR_MATCHED", "pass", f"Approved vendor: {v['legal_name']} ({v['vendor_id']})", f"Matched by {how}."))

    printed_tid = N.digits(f.get("vendor_tax_id"))
    if printed_tid and res["method"] == "name" and printed_tid != N.digits(v["tax_id"]):
        dist = N.edit_distance(printed_tid, N.digits(v["tax_id"]))
        if not c.info["has_text_layer"] and dist == 1:
            # A scan/photo misreads single characters; a text layer never does. One digit off on an
            # image route, with the name matching exactly, is a read error, not a different entity.
            checks.append(chk("TAX_ID_NEAR_MATCH", "warn", "Tax ID read one digit off the vendor master (scan misread)",
                              f"Read as {f.get('vendor_tax_id')}; master has {v['tax_id']}. Identity confirmed by name; "
                              f"payment details are checked separately below."))
        else:
            checks.append(chk("TAX_ID_MISMATCH", "hold", "Tax ID on invoice differs from vendor master",
                              f"Invoice shows {f.get('vendor_tax_id')}; master has {v['tax_id']} ({dist} digit(s) different)."))

    acct, routing = N.digits(f.get("bank_account_number")), N.digits(f.get("bank_routing_number"))
    bank = {"invoice": {"bank": f.get("bank_name"), "account": _mask(acct), "routing": routing or None},
            "master": {"bank": v["bank_name"], "account": _mask(v["account_number"]), "routing": v["routing_number"]}}
    if acct or routing:
        same = (not acct or acct == N.digits(v["account_number"])) and (not routing or routing == N.digits(v["routing_number"]))
        bank["match"] = same
        if same:
            checks.append(chk("BANK_MATCH", "pass", "Remittance details match the vendor master"))
        else:
            quote = f" The invoice says: “{f['notes']}”" if f.get("notes") else ""
            checks.append(chk("BANK_DETAILS_CHANGED", "hold", "Bank details differ from the vendor master: possible payment fraud",
                              f"Invoice asks for payment to {f.get('bank_name') or 'an unknown bank'} {_mask(acct)} "
                              f"(routing {routing or '—'}); master has {v['bank_name']} {_mask(v['account_number'])} "
                              f"(routing {v['routing_number']}).{quote} Verify by phone using the number on file "
                              f"({v['phone']}), never the contact details on the invoice."))
    else:
        bank["match"] = None
        checks.append(chk("BANK_NOT_PRINTED", "info", "No bank details on the invoice: payment goes to the account on file"))
    data["bank"] = bank

    bt = f.get("bill_to_name")
    if bt:
        first = bt.strip().splitlines()[0]
        addressed_to_us = (N.canon_name(COMPANY_NAME) in N.canon_name(bt)
                           or N.name_similarity(first, COMPANY_NAME) >= 0.8)
        if not addressed_to_us:
            checks.append(chk("BILL_TO_MISMATCH", "hold", f"Invoice is addressed to “{first}”, not {COMPANY_NAME}"))
    return {"summary": f"{v['legal_name']} · matched by {how}", "checks": checks, "data": data}


def st_duplicate(c: Ctx) -> dict:
    prior = db.prior_invoices(c.run_id)
    inv, checks = c.inv, []
    same_file = [p for p in prior if p["file_sha256"] == c.sha]
    if same_file:
        p = same_file[0]
        checks.append(chk("DUPLICATE_FILE", "reject", f"Identical file already processed (run #{p['seq']})",
                          f"Byte-for-byte the same file as run #{p['seq']} ({p['effective']}).",
                          duplicate_of=p["id"]))
    if not c.vendor:
        return {"summary": "Skipped: vendor unknown", "checks": checks, "data": {"compared": 0}}
    mine = [p for p in prior if p["vendor_id"] == c.vendor["vendor_id"]]
    if inv["canon"]:
        hits = [p for p in mine if p["invoice_number_canon"] == inv["canon"] and p["file_sha256"] != c.sha]
        if hits:
            p = hits[0]
            same_amt = p["total_amount"] and abs(Decimal(p["total_amount"]) - inv["total"]) <= Decimal("0.01")
            checks.append(chk(
                "DUPLICATE_INVOICE", "reject",
                f"Duplicate of invoice {p['invoice_number']} (run #{p['seq']}, {p['effective'].replace('_', ' ').lower()})",
                f"“{inv['invoice_number']}” and “{p['invoice_number']}” are the same number once formatting is removed "
                f"(both → {inv['canon']}). Same vendor"
                + (f", same amount ({N.fmt_money(inv['total'])})" if same_amt else "")
                + (f", same PO ({p['po_number']})" if p["po_number"] else "")
                + (f". Original dated {_d(p['invoice_date'])}, this copy dated {_d(inv['invoice_date'])}." if p["invoice_date"] != str(inv["invoice_date"]) else "."),
                duplicate_of=p["id"],
                vendor_ask=f"This is a copy of invoice {p['invoice_number']}, which we already have. No need to resend it."))
    if not any(ch["code"].startswith("DUPLICATE") for ch in checks) and inv["invoice_date"]:
        gap_min = P("recurring_min_gap_days")
        sig = M.classify_same_amount(inv["total"], inv["invoice_date"], inv["po_cited"], mine, gap_min)
        p, gap = sig["prior"], sig["gap"]
        if sig["verdict"] == "suspected":
            checks.append(chk("SUSPECTED_DUPLICATE", "hold",
                              f"Same amount as invoice {p['invoice_number']} from {gap} day(s) earlier",
                              f"Different invoice number, but same vendor, same total {N.fmt_money(inv['total'])}"
                              + (f" and same PO ({p['po_number']})" if p["po_number"] else "")
                              + f", only {gap} day(s) apart (run #{p['seq']}). A monthly bill would be at least "
                                f"{gap_min} days apart.", duplicate_of=p["id"]))
        elif sig["verdict"] == "recurring":
            checks.append(chk("RECURRING_BILLING", "info",
                              f"Same amount as invoice {p['invoice_number']}, {gap} days apart: recurring billing, not a duplicate",
                              f"Same vendor and total {N.fmt_money(inv['total'])}, but {gap} days apart (at least {gap_min} "
                              f"separates a recurring bill from a re-send). The PO ledger separately checks the contract "
                              f"is not over-billed.", duplicate_of=p["id"]))
    if not any(ch["status"] in ("hold", "reject") for ch in checks):
        checks.append(chk("NO_DUPLICATE", "pass", f"Not a duplicate: compared with {len(mine)} earlier invoice(s) from this vendor",
                          "Checked file fingerprint, normalised invoice number, and same amount close together under the same PO."))
    return {"summary": f"Compared with {len(mine)} earlier invoice(s) from this vendor",
            "checks": checks, "data": {"compared": len(mine), "canonical_number": inv["canon"]}}


def _po_brief(po: dict) -> dict:
    return {"po_number": po["po_number"], "vendor_id": po["vendor_id"], "buyer": po["buyer"], "status": po["status"],
            "total": po["total"], "billed": po["billed"], "remaining": po["remaining"],
            "lines": [{"line_no": l["line_no"], "description": l["description"], "qty_ordered": l["qty_ordered"],
                       "qty_billed": l["qty_billed"], "unit_price": l["unit_price"], "taxable": l["taxable"]}
                      for l in po["lines"]]}


def st_po(c: Ctx) -> dict:
    inv, checks, data = c.inv, [], {}
    cited = inv["po_cited"]
    canon = N.canon_po(cited)
    by_canon = {N.canon_po(n): n for n in db.po_numbers()}
    data["cited"], data["canonical"] = cited, canon
    found = db.po(by_canon[canon]) if canon in by_canon else None

    if found:
        if c.vendor and found["vendor_id"] != c.vendor["vendor_id"]:
            checks.append(chk("PO_VENDOR_MISMATCH", "hold", f"{found['po_number']} belongs to another vendor",
                              f"{found['po_number']} was raised with {found['vendor_id']}, not {c.vendor['vendor_id']}."))
        elif found["status"] != "open":
            checks.append(chk("PO_CLOSED", "hold", f"{found['po_number']} is {found['status']}"))
        else:
            c.po, c.po_method = found, "cited"
            checks.append(chk("PO_MATCHED", "pass", f"Invoice cites {found['po_number']}: found, open, same vendor",
                              f"Printed as “{cited}”."))
        data["po"] = _po_brief(found)
    elif cited:
        checks.append(chk("PO_NOT_FOUND", "hold", f"Cited PO “{cited}” does not exist",
                          vendor_ask=f"The PO number on your invoice ({cited}) does not exist in our system. Please confirm the correct PO number."))

    if not c.po and c.vendor and not found:
        inf = M.infer_po(c.vendor["vendor_id"], [{"description": l["description"]} for l in inv["lines"]],
                         inv.get("net"), db.open_pos_for_vendor(c.vendor["vendor_id"]))
        data["inference"] = inf
        if inf["suggested"]:
            c.po, c.po_method = db.po(inf["suggested"]), "inferred"
            best = inf["candidates"][0]
            runner = (f"; runner-up {inf['candidates'][1]['po_number']} scored {inf['candidates'][1]['score']}"
                      if len(inf["candidates"]) > 1 else "; it is the vendor's only open PO")
            checks.append(chk("PO_INFERRED", "hold", f"No PO cited: matched to {best['po_number']} by content (score {best['score']})",
                              f"Description fit {best['description_fit']}, amount fit {best['amount_fit']}{runner}. "
                              f"Policy: never pay against a PO the vendor didn't cite without a person confirming it."))
            data["po"] = _po_brief(c.po)
        elif not cited:
            checks.append(chk("PO_MISSING", "hold", "No PO cited, and no open PO fits clearly",
                              f"{len(inf['candidates'])} open PO(s) for this vendor; none scored ≥ {P('po_inference_min_score')} "
                              f"with a {P('po_inference_min_margin')} margin.",
                              vendor_ask="Quote the purchase order number this invoice bills against."))
    elif not c.vendor and not cited:
        checks.append(chk("PO_MISSING", "hold", "No PO cited", vendor_ask="Quote the purchase order number this invoice bills against."))
    summary = (f"{c.po['po_number']} ({c.po_method})" if c.po else "No usable PO")
    data["method"] = c.po_method
    return {"summary": summary, "checks": checks, "data": data}


def st_match(c: Ctx) -> dict:
    if not c.po:
        return {"summary": "Skipped: no PO to match against", "checks": [], "data": {}, "skipped": True}
    inv, po, checks = c.inv, c.po, []
    buyer = po["buyer"]
    if inv["currency"] != (po["currency"] or "USD"):
        checks.append(chk("CURRENCY_MISMATCH", "hold", f"Invoice in {inv['currency']}, PO in {po['currency']}"))

    lines = inv["lines"]
    pairs = M.pair_lines(lines, po["lines"])
    po_by_no = {l["line_no"]: l for l in po["lines"]}
    rows, postings = [], []
    upt = P("unit_price_tolerance_pct")
    unmatched = [p for p in pairs if p["po_line_no"] is None]
    bundled = (len(lines) == 1 and len(po["lines"]) > 1 and unmatched
               and abs(inv["net"] - po["remaining"]) <= max(P("arithmetic_tolerance_abs"), po["remaining"] * Decimal("0.01")))

    for p in pairs:
        il = lines[p["inv_index"]]
        row = {"invoice_description": il["description"], "qty": il["qty"], "unit_net": il["unit_net"],
               "amount_net": il["amount_net"], "score": p["score"], "flags": []}
        if p["po_line_no"] is None:
            row["po_line_no"] = None
            if not bundled:
                checks.append(chk("LINE_NOT_ON_PO", "hold", f"“{il['description']}” is not on {po['po_number']}",
                                  f"No PO line scores ≥ {P('line_match_min')} for this description.", owner=f"{buyer} (Buyer)"))
                row["flags"].append("not on PO")
            rows.append(row)
            continue
        pl = po_by_no[p["po_line_no"]]
        unit_po = Decimal(pl["unit_price"])
        ordered = Decimal(str(pl["qty_ordered"]))
        before = Decimal(str(pl["qty_billed"]))
        q = il["qty"] or Decimal(0)
        after = before + q
        var_pct = ((il["unit_net"] - unit_po) / unit_po * 100).quantize(Decimal("0.01")) if il["unit_net"] is not None and unit_po else None
        row.update(po_line_no=pl["line_no"], po_description=pl["description"], unit_po=unit_po,
                   variance_pct=var_pct, qty_ordered=ordered, qty_billed_before=before, qty_after=after,
                   taxable=bool(pl["taxable"]))
        if var_pct is not None and var_pct > upt:
            impact = ((il["unit_net"] - unit_po) * q).quantize(N.CENT)
            checks.append(chk("UNIT_PRICE_VARIANCE", "hold",
                              f"{pl['description']}: billed {N.fmt_money(il['unit_net'])} vs PO {N.fmt_money(unit_po)} (+{var_pct}%)",
                              f"Above the {upt}% tolerance; overcharge {N.fmt_money(impact)} on {N.fmt_qty(q)} unit(s).",
                              owner=f"{buyer} (Buyer)"))
            row["flags"].append(f"+{var_pct}% price")
        if after > ordered:
            over = after - ordered
            checks.append(chk("QTY_EXCEEDS_PO", "hold",
                              f"{pl['description']}: {N.fmt_qty(after)} billed vs {N.fmt_qty(ordered)} ordered ({N.fmt_qty(over)} over)",
                              f"Ordered {N.fmt_qty(ordered)}; {N.fmt_qty(before)} already billed on earlier invoices; "
                              f"this invoice bills {N.fmt_qty(q)} more. Each invoice alone looks fine, the running total does not.",
                              owner=f"{buyer} (Buyer)"))
            row["flags"].append(f"{N.fmt_qty(over)} over ordered qty")
        rows.append(row)
        postings.append({"po_number": po["po_number"], "line_no": pl["line_no"], "qty": q, "amount": il["amount_net"] or Decimal(0)})

    if bundled:
        checks.append(chk("BUNDLED_LINES", "hold", f"One bundled line for {len(po['lines'])} PO lines",
                          f"The amount equals the PO's remaining balance ({N.fmt_money(po['remaining'])}) but quantities "
                          f"can't be verified per line. On approval it is allocated pro rata."))
        remaining_total = po["remaining"] or Decimal(1)
        for pl in po["lines"]:
            rem_amt = Decimal(pl["unit_price"]) * (Decimal(str(pl["qty_ordered"])) - Decimal(str(pl["qty_billed"])))
            share = (inv["net"] * rem_amt / remaining_total).quantize(N.CENT)
            postings.append({"po_number": po["po_number"], "line_no": pl["line_no"],
                             "qty": (share / Decimal(pl["unit_price"])).quantize(Decimal("0.01")), "amount": share})

    # ---- running PO balance (the split-invoice check)
    tol = min(po["total"] * P("po_amount_tolerance_pct") / 100, P("po_amount_tolerance_abs")).quantize(N.CENT)
    after_amt = po["billed"] + inv["net"]
    balance = {"po_total": po["total"], "billed_before": po["billed"], "this_invoice": inv["net"],
               "billed_after": after_amt, "tolerance": tol, "prior_invoices": None}
    if after_amt > po["total"] + tol:
        checks.append(chk("PO_AMOUNT_EXCEEDED", "hold",
                          f"{po['po_number']} would be over-billed by {N.fmt_money(after_amt - po['total'])}",
                          f"PO value {N.fmt_money(po['total'])}; already billed {N.fmt_money(po['billed'])}; "
                          f"this invoice {N.fmt_money(inv['net'])} → {N.fmt_money(after_amt)}. Tolerance {N.fmt_money(tol)}.",
                          owner=f"{buyer} (Buyer)"))

    # ---- tax
    rate = P("sales_tax_rate_pct")
    taxable_base = sum((r["amount_net"] or Decimal(0) for r in rows if r.get("taxable")), Decimal(0))
    if bundled:
        taxable_base = sum((pp["amount"] for pp in postings if po_by_no[pp["line_no"]]["taxable"]), Decimal(0))
    expected_tax = (taxable_base * rate / 100).quantize(N.CENT)
    tax_ok = abs(expected_tax - inv["tax"]) <= P("tax_tolerance_abs")
    if not tax_ok:
        checks.append(chk("TAX_MISMATCH", "hold", f"Tax charged {N.fmt_money(inv['tax'])}, expected {N.fmt_money(expected_tax)}",
                          f"{rate}% of taxable PO lines ({N.fmt_money(taxable_base)}); professional services are non-taxable."))
    tax = {"charged": inv["tax"], "expected": expected_tax, "taxable_base": taxable_base, "rate_pct": rate, "ok": tax_ok}

    c.postings = postings
    holds = [x for x in checks if x["status"] == "hold"]
    if not holds:
        checks.append(chk("MATCH_OK", "pass", f"All {len(rows)} line(s) match {po['po_number']} within tolerance",
                          f"Unit prices within {upt}%, quantities within ordered, PO balance after this invoice "
                          f"{N.fmt_money(po['total'] - after_amt)}, tax {N.fmt_money(inv['tax'])} as expected."))
    return {"summary": f"{len(rows)} line(s) vs {po['po_number']} · {len(holds)} issue(s)",
            "checks": checks, "data": {"po_number": po["po_number"], "method": c.po_method, "lines": rows,
                                       "balance": balance, "tax": tax, "bundled": bool(bundled), "postings": postings}}


# ======================================================================= decision

ACTIONS = {
    "BANK_DETAILS_CHANGED": "Treasury calls {vendor} on the number in the vendor master ({phone}), never the contact details on the invoice, to confirm the bank change. Nothing is paid until then.",
    "TAX_ID_MISMATCH": "Treasury confirms the vendor's identity before payment.",
    "SUSPECTED_DUPLICATE": "AP compares the two invoices side by side and rejects one.",
    "IDENTIFIER_NOT_IN_TEXT": "AP compares the flagged values with the PDF and corrects them if needed.",
    "EXTRACTION_FAILED": "AP keys the invoice in manually.",
    "PO_INFERRED": "AP confirms {po} is the right PO (one click), or rejects.",
    "QTY_EXCEEDS_PO": "The buyer, {buyer}, either raises a change order on {po} or asks {vendor} for a credit note.",
    "PO_AMOUNT_EXCEEDED": "The buyer, {buyer}, either raises a change order on {po} or asks {vendor} for a credit note.",
    "UNIT_PRICE_VARIANCE": "The buyer, {buyer}, accepts the new price (and amends {po}) or disputes it with {vendor}.",
    "LINE_NOT_ON_PO": "The buyer, {buyer}, confirms whether the extra line was ordered.",
    "TAX_MISMATCH": "AP asks the vendor for a corrected invoice or accepts the tax difference.",
    "BUNDLED_LINES": "AP confirms the bundled amount covers the whole PO.",
}


def _due(c: Ctx):
    if c.inv.get("due_date"):
        return c.inv["due_date"]
    if c.inv.get("invoice_date") and c.vendor:
        return c.inv["invoice_date"] + timedelta(days=c.vendor["payment_terms_days"] or 30)
    return None


def _vendor_email(c: Ctx, items: list[dict]) -> dict | None:
    asks = [i["vendor_ask"] for i in items if i.get("vendor_ask")]
    if not asks or any(i["code"] == "BANK_DETAILS_CHANGED" for i in items):
        # Never reply to an invoice that may be fraudulent; Treasury calls the number on file.
        return None
    vname = c.vendor["legal_name"] if c.vendor else (c.inv.get("vendor_name") or "Supplier")
    num = c.inv.get("invoice_number")
    ref = f"invoice {num}" if num else (f"your invoice dated {_d(c.inv['invoice_date'])}" if c.inv.get("invoice_date") else "your invoice")
    dup = next((i for i in items if i["code"] == "DUPLICATE_INVOICE"), None)
    if dup:
        subject = f"Invoice {num}: already received"
        body = (f"Hello {vname} team,\n\nWe received {ref} for {N.fmt_money(c.inv.get('total'))}. {dup['vendor_ask']} "
                f"It is being handled under the original; there is nothing more you need to do.\n\n"
                f"Thank you,\nAccounts Payable, {COMPANY_NAME}\n{AP_EMAIL}")
    else:
        subject = f"{ref[0].upper() + ref[1:]}: action needed before we can pay"
        bullet = "\n".join(f"  • {a}" for a in asks)
        body = (f"Hello {vname} team,\n\nWe received {ref} for {N.fmt_money(c.inv.get('total'))}. "
                f"Before we can process it we need the following:\n\n{bullet}\n\n"
                f"Please reply to {AP_EMAIL} with a corrected invoice. It stays on file until then.\n\n"
                f"Thank you,\nAccounts Payable, {COMPANY_NAME}")
    # Known vendor: always the contact on file. Unknown vendor: the address printed on the invoice is all we have.
    to = c.vendor["contact_email"] if c.vendor else ((c.fields or {}).get("vendor_email") or "(no email printed on invoice)")
    return {"to": to, "subject": subject, "body": body}


def _group_reasons(issues: list[dict]) -> list[dict]:
    """One entry per rule code (first occurrence keeps its wording); per-line detail stays in the stage trace."""
    out, by_code = [], {}
    for x in issues:
        if x["code"] in by_code:
            by_code[x["code"]]["count"] += 1
            continue
        r = {k: x.get(k) for k in ("code", "status", "title", "detail", "owner", "duplicate_of")}
        r["count"] = 1
        by_code[x["code"]] = r
        out.append(r)
    for r in out:
        if r["count"] > 1:
            r["title"] += f" (+{r['count'] - 1} more line{'s' if r['count'] > 2 else ''})"
    return out


def decide(c: Ctx) -> dict:
    rejects = sorted([x for x in c.checks if x["status"] == "reject"], key=lambda x: PRIORITY.get(x["code"], 99))
    holds = sorted([x for x in c.checks if x["status"] == "hold"], key=lambda x: PRIORITY.get(x["code"], 99))
    decision = "REJECTED" if rejects else "ON_HOLD" if holds else "APPROVED"
    issues = rejects + holds
    primary = issues[0] if issues else None
    vname = c.vendor["legal_name"] if c.vendor else (c.inv.get("vendor_name") or "Unknown vendor")
    po_no = c.po["po_number"] if c.po else None
    total = c.inv.get("total")
    due = _due(c)
    owner = None
    if primary:
        owner = primary.get("owner") or "AP clerk"
        if owner == "Buyer" and c.po:
            owner = f"{c.po['buyer']} (Buyer)"
    vname_s = vname.rstrip(".")  # avoid "Inc.." at the end of a sentence
    fmt = {"vendor": vname_s, "po": po_no or "the PO", "owner": owner, "phone": c.vendor["phone"] if c.vendor else "on file",
           "buyer": c.po["buyer"] if c.po else "the buyer"}

    if decision == "APPROVED":
        headline = f"Matched {po_no} · scheduled for payment"
        explanation = (f"{vname} invoice {c.inv['invoice_number']} for {N.fmt_money(total)} was approved without anyone touching it. "
                       f"It matches {po_no} line by line, prices and quantities are within the PO, the arithmetic and sales tax "
                       f"check out, the payment details match the vendor master, and it is not a duplicate.")
        when = (f"now (due date {_d(due)} has passed)" if due and due < today() else f"on {_d(due)}") if due else "on terms"
        next_action = (f"Post {N.fmt_money(c.inv['net'])} against {po_no}; pay {N.fmt_money(total)} {when} "
                       f"to {c.vendor['bank_name']} {_mask(c.vendor['account_number'])} (account on file).")
    elif decision == "ON_HOLD":
        headline = primary["title"]
        more = len(issues) - 1
        who = "Waiting on the vendor." if owner == "Vendor" else f"Held for {owner}."
        explanation = (f"{who} " + (primary["detail"] or primary["title"] + ".")
                       + (f" {more} more issue{'s' if more > 1 else ''} listed below." if more else ""))
        next_action = ACTIONS.get(primary["code"], "Send the drafted request to the vendor; the invoice stays parked until a corrected copy arrives."
                                  if primary.get("vendor_ask") else "Reviewer checks the issues below and approves or rejects.").format(**fmt)
    else:
        headline = primary["title"]
        explanation = primary["detail"] or f"{primary['title']}."
        next_action = {"DUPLICATE_INVOICE": "Nothing to pay: the original is already in the system. The vendor is told it's a duplicate.",
                       "DUPLICATE_FILE": "Nothing to pay: this exact file was already processed.",
                       "VENDOR_NOT_FOUND": "Return to the vendor and point them to vendor onboarding.",
                       }.get(primary["code"], "Return to the vendor with the reason.")

    result = {
        "decision": decision, "headline": headline, "explanation": explanation, "next_action": next_action,
        "owner": owner if decision != "APPROVED" else None,
        "reasons": _group_reasons(issues),
        "passed": [x["title"] for x in c.checks if x["status"] == "pass"],
        "vendor_email": _vendor_email(c, issues) if decision != "APPROVED" else None,
        "payment": ({"amount": total, "due": str(due) if due else None,
                     "to": f"{c.vendor['bank_name']} {_mask(c.vendor['account_number'])}"} if c.vendor else None),
        "postings": c.postings, "po_number": po_no, "po_method": c.po_method,
    }
    return result


# ======================================================================= runner

def _worst(checks: list[dict]) -> str:
    return max((x["status"] for x in checks), key=lambda s: SEVERITY[s], default="pass")


def run(run_id: str, path: Path, file_name: str) -> None:
    c = Ctx(run_id, path, file_name)
    t0 = time.perf_counter()
    db.update_run(run_id, status="running")
    funcs = {"intake": st_intake, "extract": st_extract, "validate": st_validate, "vendor": st_vendor,
             "duplicate": st_duplicate, "po": st_po, "match": st_match}
    try:
        for key, label, desc in STAGES[:-1]:
            if c.halt:
                db.add_event(run_id, key, "skipped", {"label": label, "summary": "Skipped: earlier stage could not complete",
                                                      "checks": [], "data": {}, "ms": 0})
                continue
            db.add_event(run_id, key, "running", {"label": label, "description": desc})
            s0 = time.perf_counter()
            out = funcs[key](c)
            ms = int((time.perf_counter() - s0) * 1000)
            c.checks.extend(out["checks"])
            status = "skipped" if out.get("skipped") else _worst(out["checks"])
            db.add_event(run_id, key, status, {"label": label, "summary": out["summary"], "checks": out["checks"],
                                               "data": out["data"], "ms": ms})
            c.stage_out[key] = {"status": status, **out, "ms": ms}
    except Exception as e:  # noqa: BLE001 - any failure becomes a parked invoice, not a lost one
        c.checks.append(chk("SYSTEM_ERROR", "hold", "Pipeline error: invoice parked for manual handling",
                            f"{type(e).__name__}: {e}"))
        db.add_event(run_id, "error", "hold", {"label": "Error", "summary": str(e), "trace": traceback.format_exc()[-2000:],
                                               "checks": [], "data": {}, "ms": 0})

    db.add_event(run_id, "decide", "running", {"label": "Decision", "description": STAGES[-1][2]})
    s0 = time.perf_counter()
    result = decide(c)
    if result["decision"] == "APPROVED":
        db.post_ledger(run_id, c.postings, "auto-approved")
    ms_total = int((time.perf_counter() - t0) * 1000)
    status_map = {"APPROVED": "pass", "ON_HOLD": "hold", "REJECTED": "reject"}
    db.add_event(run_id, "decide", status_map[result["decision"]],
                 {"label": "Decision", "summary": result["headline"], "checks": [], "data": result,
                  "ms": int((time.perf_counter() - s0) * 1000)})
    inv = c.inv
    db.update_run(
        run_id, status="done", finished_at=db.now_iso(), decision=result["decision"],
        vendor_id=c.vendor["vendor_id"] if c.vendor else None,
        vendor_name=c.vendor["legal_name"] if c.vendor else inv.get("vendor_name"),
        invoice_number=inv.get("invoice_number"), invoice_number_canon=inv.get("canon"),
        invoice_date=str(inv["invoice_date"]) if inv.get("invoice_date") else None,
        po_number=result["po_number"], net_amount=inv.get("net"), total_amount=inv.get("total"),
        headline=result["headline"], owner=result["owner"], duration_ms=ms_total,
        result_json=db.dumps({**result, "stages": {k: {"status": v["status"], "summary": v["summary"]} for k, v in c.stage_out.items()},
                              "extraction": c.fields, "extraction_meta": c.meta}),
    )
