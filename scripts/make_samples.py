"""Generate the demo invoice set: 10 PDFs in 5 vendor layouts, 2 of them scans.

Each invoice is built to exercise one path through the pipeline; manifest.json
records what the pipeline is expected to decide and why (used by run_scenarios.py).
"""
from __future__ import annotations

import io
import json
import random
import sys
from pathlib import Path

import pypdfium2 as pdfium
from PIL import Image, ImageDraw, ImageFilter
from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "samples"
W, H = letter

BILL_TO = ["Hollis & Reed Manufacturing Inc.", "Attn: Accounts Payable", "250 Hudson Street", "New York, NY 10013"]


def m(x: float) -> str:
    return f"${x:,.2f}"


def qty_s(q) -> str:
    return f"{q:g}"


# ------------------------------------------------------------------ layouts

def classic(c: canvas.Canvas, d: dict):
    """Northwind: traditional supplier invoice, ruled table, ACH footer."""
    v = d["vendor"]
    c.setFont("Helvetica-Bold", 18); c.setFillColor(colors.HexColor("#1f3a5f"))
    c.drawString(50, H - 60, v["name"].upper())
    c.setFillColor(colors.black); c.setFont("Helvetica", 9)
    y = H - 76
    for line in v["addr"] + [v["phone"] + "  ·  " + v["email"], f"{v['tax_label']} {v['tax_id']}"]:
        c.drawString(50, y, line); y -= 12
    c.setFont("Helvetica-Bold", 26); c.setFillColor(colors.HexColor("#1f3a5f"))
    c.drawRightString(W - 50, H - 62, "INVOICE"); c.setFillColor(colors.black)
    c.setFont("Helvetica", 9.5)
    y = H - 84
    for k, val in d["meta"]:
        c.setFont("Helvetica-Bold", 9.5); c.drawRightString(W - 150, y, k)
        c.setFont("Helvetica", 9.5); c.drawRightString(W - 50, y, val); y -= 14
    y = H - 175
    c.setFont("Helvetica-Bold", 9); c.drawString(50, y, "BILL TO"); c.drawString(300, y, "SHIP TO")
    c.setFont("Helvetica", 9.5)
    for i, line in enumerate(BILL_TO):
        c.drawString(50, y - 14 - 12 * i, line)
        c.drawString(300, y - 14 - 12 * i, line if i != 1 else "Receiving Dock B")
    table(c, d, top=H - 265, header_fill=colors.HexColor("#1f3a5f"), grid=True)


def band(c: canvas.Canvas, d: dict):
    """Brightpath: coloured header band, zebra table, remit-to box."""
    v = d["vendor"]
    c.setFillColor(colors.HexColor("#0f766e")); c.rect(0, H - 110, W, 110, stroke=0, fill=1)
    c.setFillColor(colors.white); c.setFont("Helvetica-Bold", 22); c.drawString(50, H - 55, v["name"])
    c.setFont("Helvetica", 9)
    c.drawString(50, H - 72, "  |  ".join(v["addr"]))
    c.drawString(50, H - 85, f"{v['phone']}  |  {v['email']}  |  {v['tax_label']} {v['tax_id']}")
    c.setFont("Helvetica-Bold", 13); c.drawRightString(W - 50, H - 55, "TAX INVOICE")
    c.setFillColor(colors.black)
    y = H - 140
    c.setFont("Helvetica-Bold", 9); c.drawString(50, y, "Invoice to")
    c.setFont("Helvetica", 9.5)
    for i, line in enumerate(BILL_TO):
        c.drawString(50, y - 14 - 12 * i, line)
    x = 330
    for i, (k, val) in enumerate(d["meta"]):
        c.setFont("Helvetica", 8.5); c.setFillColor(colors.HexColor("#555555")); c.drawString(x, y - 14 * i, k)
        c.setFont("Helvetica-Bold", 9.5); c.setFillColor(colors.black); c.drawString(x + 95, y - 14 * i, val)
    table(c, d, top=H - 240, header_fill=colors.HexColor("#0f766e"), zebra=True)


def letterhead(c: canvas.Canvas, d: dict):
    """Meridian: professional-services letter, PO referenced in prose."""
    v = d["vendor"]
    c.setFont("Times-Bold", 20); c.drawCentredString(W / 2, H - 60, v["name"])
    c.setFont("Times-Roman", 9.5)
    c.drawCentredString(W / 2, H - 75, " · ".join(v["addr"]))
    c.drawCentredString(W / 2, H - 88, f"{v['phone']} · {v['email']} · {v['tax_label']} {v['tax_id']}")
    c.line(50, H - 98, W - 50, H - 98)
    c.setFont("Times-Bold", 14); c.drawString(50, H - 130, "Invoice for Professional Services")
    c.setFont("Times-Roman", 10.5)
    y = H - 150
    for k, val in d["meta"]:
        c.drawString(50, y, f"{k}: {val}"); y -= 14
    y -= 8
    for i, line in enumerate(BILL_TO):
        c.drawString(50, y - 13 * i, line)
    y -= 13 * len(BILL_TO) + 14
    for para in d.get("intro", []):
        c.drawString(50, y, para); y -= 14
    table(c, d, top=y - 10, header_fill=colors.HexColor("#444444"), font="Times-Roman", bold="Times-Bold")


def plain(c: canvas.Canvas, d: dict):
    """Greenleaf: small-business typewriter invoice (scanned in the demo)."""
    v = d["vendor"]
    c.setFont("Courier-Bold", 16); c.drawString(50, H - 60, v["name"])
    c.setFont("Courier", 9.5)
    y = H - 76
    for line in v["addr"] + [v["phone"], f"{v['tax_label']} {v['tax_id']}"]:
        c.drawString(50, y, line); y -= 12
    c.setFont("Courier-Bold", 14); c.drawRightString(W - 50, H - 60, "INVOICE")
    c.setFont("Courier", 10)
    y = H - 80
    for k, val in d["meta"]:
        c.drawRightString(W - 50, y, f"{k}: {val}"); y -= 13
    y = H - 170
    c.drawString(50, y, "SOLD TO:")
    for i, line in enumerate(BILL_TO):
        c.drawString(50, y - 13 * (i + 1), line)
    table(c, d, top=H - 260, header_fill=None, font="Courier", bold="Courier-Bold", grid=True)


def modern(c: canvas.Canvas, d: dict):
    """Quantum: right-aligned brand, minimal lines."""
    v = d["vendor"]
    c.setFillColor(colors.HexColor("#7c3aed")); c.circle(W - 70, H - 62, 16, stroke=0, fill=1)
    c.setFillColor(colors.black); c.setFont("Helvetica-Bold", 17); c.drawRightString(W - 95, H - 68, v["name"])
    c.setFont("Helvetica", 8.5)
    y = H - 84
    for line in v["addr"] + [v["email"], f"{v['tax_label']} {v['tax_id']}"]:
        c.drawRightString(W - 95, y, line); y -= 11
    c.setFont("Helvetica-Bold", 30); c.setFillColor(colors.HexColor("#7c3aed")); c.drawString(50, H - 68, "Invoice")
    c.setFillColor(colors.black); c.setFont("Helvetica", 9.5)
    y = H - 150
    for k, val in d["meta"]:
        c.drawString(50, y, k); c.drawString(150, y, val); y -= 14
    c.setFont("Helvetica-Bold", 9); c.drawString(330, H - 150, "Billed to")
    c.setFont("Helvetica", 9.5)
    for i, line in enumerate(BILL_TO):
        c.drawString(330, H - 164 - 12 * i, line)
    table(c, d, top=H - 250, header_fill=None, underline=True)


def table(c, d, top, header_fill=None, grid=False, zebra=False, underline=False, font="Helvetica", bold="Helvetica-Bold"):
    cols = d.get("columns", ("Description", "Qty", "Unit Price", "Amount"))
    xs = [50, 340, 420, 500]
    right = W - 50
    rh = 20
    y = top
    if header_fill is not None:
        c.setFillColor(header_fill); c.rect(50, y - 6, right - 50, rh, stroke=0, fill=1); c.setFillColor(colors.white)
    c.setFont(bold, 9.5)
    c.drawString(xs[0] + 6, y, cols[0])
    for i in (1, 2, 3):
        c.drawRightString((xs[i + 1] if i < 3 else right) - 6, y, cols[i])
    c.setFillColor(colors.black)
    if underline:
        c.line(50, y - 8, right, y - 8)
    y -= rh
    c.setFont(font, 9.5)
    for idx, (desc, q, u, a) in enumerate(d["lines"]):
        if zebra and idx % 2 == 0:
            c.setFillColor(colors.HexColor("#eef6f5")); c.rect(50, y - 6, right - 50, rh, stroke=0, fill=1)
            c.setFillColor(colors.black)
        c.drawString(xs[0] + 6, y, desc)
        c.drawRightString(xs[2] - 6, y, "" if q is None else qty_s(q))
        c.drawRightString(xs[3] - 6, y, "" if u is None else m(u))
        c.drawRightString(right - 6, y, m(a))
        if grid:
            c.setStrokeColor(colors.HexColor("#bbbbbb")); c.line(50, y - 6, right, y - 6); c.setStrokeColor(colors.black)
        y -= rh
    y -= 8
    for k, val in d["totals"]:
        last = k == d["totals"][-1][0]
        c.setFont(bold if last else font, 11 if last else 9.5)
        c.drawRightString(xs[3] - 6, y, k)
        c.drawRightString(right - 6, y, m(val) if isinstance(val, (int, float)) else val)
        y -= 16
    y -= 14
    if d.get("notice"):
        c.setStrokeColor(colors.HexColor("#b91c1c")); c.setFillColor(colors.HexColor("#fef2f2"))
        c.rect(50, y - 30, right - 50, 40, stroke=1, fill=1)
        c.setFillColor(colors.HexColor("#b91c1c")); c.setFont(bold, 9.5)
        for i, line in enumerate(d["notice"]):
            c.drawString(60, y - 3 - 13 * i, line)
        c.setFillColor(colors.black); c.setStrokeColor(colors.black)
        y -= 52
    c.setFont(bold, 9.5)
    if d.get("footer"):
        c.drawString(50, y, d.get("footer_title", "Payment instructions")); y -= 14
        c.setFont(font, 9.5)
        for line in d["footer"]:
            c.drawString(50, y, line); y -= 13
    if d.get("stamp"):
        c.saveState(); c.translate(W - 190, 160); c.rotate(14)
        c.setStrokeColor(colors.HexColor("#c0392b")); c.setFillColor(colors.HexColor("#c0392b")); c.setLineWidth(2)
        c.roundRect(-10, -12, 170, 44, 6, stroke=1, fill=0)
        c.setFont("Helvetica-Bold", 13); c.drawString(0, 14, d["stamp"][0])
        c.setFont("Helvetica-Bold", 9); c.drawString(0, -2, d["stamp"][1])
        c.restoreState()
    c.setFont(font, 8); c.setFillColor(colors.HexColor("#777777"))
    c.drawCentredString(W / 2, 30, d.get("thanks", "Thank you for your business."))


LAYOUTS = {"classic": classic, "band": band, "letter": letterhead, "plain": plain, "modern": modern}


def render(d: dict, path: Path):
    c = canvas.Canvas(str(path), pagesize=letter)
    c.setTitle(d.get("doc_title", "Invoice")); c.setAuthor(d["vendor"]["name"])
    LAYOUTS[d["layout"]](c, d)
    c.showPage(); c.save()


def scanify(src: Path, dst: Path, angle: float, seed: int):
    """Rasterise and degrade: grey paper, noise, blur, skew, speckles, JPEG. No text layer survives."""
    rnd = random.Random(seed)
    pdf = pdfium.PdfDocument(str(src))
    img = pdf[0].render(scale=150 / 72).to_pil().convert("L")
    pdf.close()
    img = img.rotate(angle, resample=Image.BICUBIC, expand=True, fillcolor=246)
    noise = Image.effect_noise(img.size, 40)
    img = Image.blend(img, noise, 0.07)
    img = img.filter(ImageFilter.GaussianBlur(0.7))
    dr = ImageDraw.Draw(img)
    for _ in range(900):
        x, y = rnd.randrange(img.width), rnd.randrange(img.height)
        dr.point((x, y), fill=rnd.randrange(60, 160))
    dr.rectangle([0, 0, img.width, 18], fill=205)  # scanner-lid shadow
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=42)
    Image.open(buf).save(dst, "PDF", resolution=150)


# ------------------------------------------------------------------ vendors

NORTHWIND = {"name": "Northwind Office Supplies LLC", "addr": ["118 Commerce Way", "Secaucus, NJ 07094"],
             "phone": "(201) 555-0143", "email": "billing@northwind-supplies.example", "tax_label": "EIN", "tax_id": "84-2917731"}
BRIGHTPATH = {"name": "Brightpath IT Solutions Inc.", "addr": ["900 Tech Park Dr", "Stamford, CT 06902"],
              "phone": "(203) 555-0178", "email": "ar@brightpath-it.example", "tax_label": "Tax ID", "tax_id": "47-3308215"}
MERIDIAN = {"name": "Meridian Consulting Group LLP", "addr": ["55 Water St, 21st Floor", "New York, NY 10041"],
            "phone": "(212) 555-0119", "email": "finance@meridian-cg.example", "tax_label": "EIN", "tax_id": "26-1185402"}
GREENLEAF = {"name": "Greenleaf Facility Services LLC", "addr": ["402 Atlantic Ave", "Brooklyn, NY 11217"],
             "phone": "(718) 555-0162", "email": "accounts@greenleaf-fs.example", "tax_label": "Fed Tax ID", "tax_id": "13-6640187"}
QUANTUM = {"name": "Quantum Print & Signage", "addr": ["31 Bergen Turnpike", "Ridgefield Park, NJ 07660"],
           "phone": "(201) 555-0190", "email": "invoices@quantumprint.example", "tax_label": "EIN", "tax_id": "91-5520384"}

NW_LINES = [("Copy Paper 20lb Letter, 10-ream case", 40, 42.50, 1700.00),
            ("Toner Cartridge, Black, High Yield", 12, 96.00, 1152.00),
            ("Mesh Task Chair, Ergonomic", 6, 289.00, 1734.00)]
NW_TOTALS = [("Subtotal", 4586.00), ("Sales Tax (8.875%)", 407.01), ("TOTAL DUE", 4993.01)]
NW_FOOTER = ["ACH / wire to: Harborview Bank", "Account No. 5501938821   ·   Routing (ABA) 021407912",
             "Terms: Net 30. Please reference the invoice number with your payment."]
BP_FOOTER_OK = ["Remit to: Granite Trust Bank", "Account 4410028821  ·  Routing 021173604",
                "Terms: Net 30 days from invoice date."]


def meridian(num, date, due, month, hours, intro_month):
    amt = hours * 150.0
    return {"layout": "letter", "vendor": MERIDIAN,
            "meta": [("Invoice Number", num), ("Invoice Date", date), ("Payment Due", due)],
            "intro": [f"Fees for consulting services rendered in {intro_month}, billed under",
                      "Purchase Order PO-4503 (AP process transformation, time & materials)."],
            "columns": ("Description", "Hours", "Rate", "Amount"),
            "lines": [(f"AP process transformation consulting, {month}", hours, 150.00, amt)],
            "totals": [("Subtotal", amt), ("Sales tax (services, exempt)", 0.00), ("Amount Due", amt)],
            "footer": ["Lakeshore National Bank  ·  Account 7300114592  ·  Routing 026013576",
                       "Terms: Net 15."], "footer_title": "Remittance"}


SAMPLES = [
    {"file": "01_northwind_clean.pdf", "kind": "happy", "expect": "APPROVED", "expect_codes": [],
     "title": "Clean invoice, exact PO match",
     "story": "Northwind bills 3 office-supply lines against PO-4501. Different wording from the PO, same items. Everything reconciles.",
     "spec": {"layout": "classic", "vendor": NORTHWIND,
              "meta": [("Invoice No.", "INV-010482"), ("Invoice Date", "November 6, 2026"),
                       ("Due Date", "December 6, 2026"), ("PO Number", "PO-4501")],
              "lines": NW_LINES, "totals": NW_TOTALS, "footer": NW_FOOTER}},
    {"file": "02_meridian_sep_hours.pdf", "kind": "happy", "expect": "APPROVED", "expect_codes": [],
     "title": "Split PO: invoice 1 of 3 (96 hours)",
     "story": "Meridian bills September consulting hours against a 240-hour PO. PO referenced in a sentence, not a field.",
     "spec": meridian("MCG-2026-0931", "October 3, 2026", "October 18, 2026", "September 2026", 96, "September 2026")},
    {"file": "03_meridian_oct_hours.pdf", "kind": "happy", "expect": "APPROVED", "expect_codes": [],
     "title": "Split PO: invoice 2 of 3 (88 hours)",
     "story": "October hours. Running total 184 of 240 hours: still inside the PO.",
     "spec": meridian("MCG-2026-1032", "November 4, 2026", "November 19, 2026", "October 2026", 88, "October 2026")},
    {"file": "04_meridian_nov_hours.pdf", "kind": "edge", "expect": "ON_HOLD",
     "expect_codes": ["QTY_EXCEEDS_PO", "PO_AMOUNT_EXCEEDED"],
     "title": "Edge 1: split PO quietly over-billed",
     "story": "72 hours is a perfectly normal invoice on its own. But 96 + 88 + 72 = 256 hours against a 240-hour PO. Only a system that remembers earlier invoices catches it.",
     "spec": meridian("MCG-2026-1127", "November 26, 2026", "December 11, 2026", "November 2026", 72, "November 2026")},
    {"file": "05_northwind_resent_scan.pdf", "kind": "edge", "expect": "REJECTED", "expect_codes": ["DUPLICATE_INVOICE"],
     "title": "Edge 2: disguised duplicate (scanned re-send)",
     "story": "Northwind re-sends invoice #1 as a scanned 'payment reminder': new date, number printed as 'Invoice # 10482' instead of 'INV-010482', different file. A tired person pays it twice.",
     "scan": {"angle": 0.9, "seed": 11},
     "spec": {"layout": "classic", "vendor": NORTHWIND,
              "meta": [("Invoice #", "10482"), ("Invoice Date", "November 20, 2026"),
                       ("Due Date", "December 6, 2026"), ("PO Number", "PO-4501")],
              "lines": NW_LINES, "totals": NW_TOTALS, "footer": NW_FOOTER,
              "stamp": ("PAYMENT REMINDER", "2nd notice · Nov 20 2026")}},
    {"file": "06_greenleaf_scan_no_po.pdf", "kind": "edge", "expect": "ON_HOLD", "expect_codes": ["PO_INFERRED"],
     "title": "Edge 3: scanned, no PO number, tax baked into the price",
     "story": "A crooked scan from a small vendor. No PO cited, and the price includes sales tax. The system must read it from the image, strip the tax, and work out which of the vendor's two open POs it belongs to.",
     "scan": {"angle": -1.3, "seed": 23},
     "spec": {"layout": "plain", "vendor": GREENLEAF,
              "meta": [("Invoice", "GFS-1126"), ("Date", "11/25/2026"), ("Terms", "Net 30")],
              "lines": [("Monthly janitorial service - November 2026", 1, 4572.75, 4572.75)],
              "totals": [("Price includes NY sales tax 8.875%", "$372.75"), ("TOTAL DUE", 4572.75)],
              "footer": ["Pay to Harborview Bank, acct 6620447310, ABA 021407912"],
              "footer_title": "Remit", "thanks": "Greenleaf: keeping New York clean since 2009."}},
    {"file": "07_brightpath_bank_change.pdf", "kind": "edge", "expect": "ON_HOLD", "expect_codes": ["BANK_DETAILS_CHANGED"],
     "title": "Edge 4: perfect invoice, new bank account",
     "story": "Matches PO-4502 to the cent. That is exactly what a payment-diversion fraudster makes sure of. The only tell: 'our banking details have changed'.",
     "spec": {"layout": "band", "vendor": BRIGHTPATH,
              "meta": [("Invoice number", "BP-INV-55817"), ("Date", "November 18, 2026"),
                       ("Customer PO", "PO-4502"), ("Terms", "Net 30")],
              "lines": [('Business Laptop 14" - 16GB / 512GB SSD', 10, 1240.00, 12400.00),
                        ("USB-C Docking Station", 10, 185.00, 1850.00)],
              "totals": [("Subtotal", 14250.00), ("Sales tax 8.875%", 1264.69), ("Total", 15514.69)],
              "notice": ["IMPORTANT: Our banking details have changed. Please update your records and",
                         "remit this and all future payments to the new account below."],
              "footer": ["Remit to: Crestline Federal Bank", "Account 7730019925  ·  Routing 063107513",
                         "Terms: Net 30 days from invoice date."]}},
    {"file": "08_brightpath_price_creep.pdf", "kind": "extra", "expect": "ON_HOLD", "expect_codes": ["UNIT_PRICE_VARIANCE"],
     "title": "Extra: unit price above PO",
     "story": "20 monitors at $329 against a PO price of $310 (+6.1%, $380 overcharge). Routed to the buyer, not AP.",
     "spec": {"layout": "band", "vendor": BRIGHTPATH,
              "meta": [("Invoice number", "BP-INV-55902"), ("Date", "November 21, 2026"),
                       ("Customer PO", "PO-4504"), ("Terms", "Net 30")],
              "lines": [('27" QHD Monitor', 20, 329.00, 6580.00)],
              "totals": [("Subtotal", 6580.00), ("Sales tax 8.875%", 583.98), ("Total", 7163.98)],
              "footer": BP_FOOTER_OK}},
    {"file": "09_northwind_no_invoice_number.pdf", "kind": "extra", "expect": "ON_HOLD", "expect_codes": ["MISSING_INVOICE_NUMBER"],
     "title": "Extra: no invoice number",
     "story": "Everything matches PO-4505, but there is no invoice number, so it can't be duplicate-checked. A vendor email is drafted automatically.",
     "spec": {"layout": "classic", "vendor": NORTHWIND,
              "meta": [("Invoice Date", "November 24, 2026"), ("Due Date", "December 24, 2026"), ("PO Number", "PO-4505")],
              "lines": [("Whiteboard Markers, Assorted (12-pack)", 30, 18.40, 552.00),
                        ("Sticky Notes 3x3, 24-pack", 25, 21.75, 543.75)],
              "totals": [("Subtotal", 1095.75), ("Sales Tax (8.875%)", 97.25), ("TOTAL DUE", 1193.00)],
              "footer": NW_FOOTER}},
    {"file": "10_quantum_unknown_vendor.pdf", "kind": "extra", "expect": "REJECTED", "expect_codes": ["VENDOR_NOT_FOUND"],
     "title": "Extra: vendor we've never onboarded",
     "story": "A plausible invoice from a print shop that isn't in the vendor master, citing a PO that doesn't exist.",
     "spec": {"layout": "modern", "vendor": QUANTUM,
              "meta": [("Invoice", "QPS-3391"), ("Issued", "November 19, 2026"), ("PO", "PO-4599"), ("Due", "On receipt")],
              "lines": [("Vinyl banner 3x8 ft, full colour", 4, 145.00, 580.00),
                        ("Foam board signs 24x36", 10, 38.50, 385.00)],
              "totals": [("Subtotal", 965.00), ("Tax 8.875%", 85.64), ("Total", 1050.64)],
              "footer": ["Bank: Pinecrest Bank  ·  Acct 2049917703  ·  Routing 031201360"]}},
]


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    tmp = OUT / "_tmp.pdf"
    for s in SAMPLES:
        dst = OUT / s["file"]
        if "scan" in s:
            render(s["spec"], tmp)
            scanify(tmp, dst, **s["scan"])
        else:
            render(s["spec"], dst)
        print("wrote", dst.name)
    tmp.unlink(missing_ok=True)
    manifest = [{k: v for k, v in s.items() if k != "spec"} | {"scanned": "scan" in s} for s in SAMPLES]
    for item in manifest:
        item.pop("scan", None)
    (OUT / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print("manifest ok")


if __name__ == "__main__":
    sys.exit(main())
