"""Document intake + LLM extraction.

Design: the model's only job is transcription (unstructured document ->
structured fields). It never computes, infers or decides. Every downstream
judgement is made by deterministic code that can be re-run and explained.
"""
from __future__ import annotations

import base64
import io
import json
import re
import time
from pathlib import Path

import httpx
import pypdfium2 as pdfium
from PIL import Image
from pypdf import PdfReader

from . import db
from .config import GROQ_API_KEY, GROQ_URL, PAGES, TEXT_FALLBACK_MODEL, TEXT_MODEL, VISION_MODEL

MAX_PAGES = 3

# ------------------------------------------------------------------ intake


def inspect(path: Path) -> dict:
    """Page count and text layer. A PDF with a real text layer gets its text
    sent alongside the page image, and enables the grounding check."""
    ext = path.suffix.lower()
    if ext in (".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff"):
        with Image.open(path) as im:
            w, h = im.size
        return {"kind": "image", "pages": 1, "text": "", "has_text_layer": False, "size": [w, h]}
    reader = PdfReader(str(path))
    texts = []
    for p in reader.pages[:MAX_PAGES]:
        try:
            texts.append(p.extract_text() or "")
        except Exception:  # noqa: BLE001 - malformed text streams are common in the wild
            texts.append("")
    text = "\n\n".join(texts).strip()
    has_text = len(re.findall(r"[A-Za-z0-9]", text)) >= 40
    return {"kind": "pdf", "pages": len(reader.pages), "text": text if has_text else "",
            "has_text_layer": has_text}


def render_pages(path: Path, scale: float = 2.0, max_pages: int = MAX_PAGES) -> list[Image.Image]:
    if path.suffix.lower() != ".pdf":
        im = Image.open(path)
        im.load()
        return [im.convert("RGB")]
    pdf = pdfium.PdfDocument(str(path))
    try:
        return [pdf[i].render(scale=scale).to_pil().convert("RGB") for i in range(min(len(pdf), max_pages))]
    finally:
        pdf.close()


def page_png(run_id: str, path: Path, n: int) -> Path:
    """Cached preview image of page n for the UI."""
    out = PAGES / f"{run_id}_{n}.png"
    if not out.exists():
        imgs = render_pages(path, scale=1.6, max_pages=n + 1)
        if n >= len(imgs):
            raise IndexError(n)
        imgs[n].save(out, "PNG", optimize=True)
    return out


def _data_url(img: Image.Image, max_side: int = 1800) -> str:
    im = img.copy()
    im.thumbnail((max_side, max_side))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=88)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()


# ------------------------------------------------------------------ schema

def _n(t):
    return {"type": [t, "null"]}


LINE_SCHEMA = {
    "type": "object",
    "properties": {
        "description": {"type": "string"},
        "quantity": _n("number"),
        "unit_price": _n("number"),
        "amount": _n("number"),
    },
    "required": ["description", "quantity", "unit_price", "amount"],
    "additionalProperties": False,
}

FIELDS = {
    "vendor_name": _n("string"), "vendor_address": _n("string"), "vendor_tax_id": _n("string"), "vendor_email": _n("string"),
    "bill_to_name": _n("string"),
    "invoice_number": _n("string"), "invoice_date": _n("string"), "invoice_date_as_printed": _n("string"),
    "due_date": _n("string"), "po_number": _n("string"), "currency": _n("string"),
    "line_items": {"type": "array", "items": LINE_SCHEMA},
    "subtotal": _n("number"), "tax_amount": _n("number"), "tax_rate_percent": _n("number"),
    "tax_inclusive": {"type": "boolean"}, "total": _n("number"),
    "bank_name": _n("string"), "bank_account_number": _n("string"), "bank_routing_number": _n("string"),
    "payment_terms": _n("string"), "notes": _n("string"),
    "evidence_invoice_number": _n("string"), "evidence_po_number": _n("string"), "evidence_total": _n("string"),
}
SCHEMA = {"type": "object", "properties": FIELDS, "required": list(FIELDS), "additionalProperties": False}

SYSTEM_PROMPT = """You are the data-capture step of an accounts-payable system. You transcribe a vendor invoice into JSON. You do not judge, approve, calculate or correct anything.

Rules:
1. Transcribe only what is printed. If a field is not printed on the document, return null. Never compute, infer or guess a value (do not add up lines to fill a missing total, do not invent an invoice number).
2. Copy identifiers exactly as printed, character for character: invoice number, PO number, tax ID, bank account and routing numbers.
3. Amounts are plain numbers: no currency symbols, no thousands separators. Quantities likewise.
4. Dates: invoice_date and due_date as YYYY-MM-DD; also copy the invoice date exactly as printed into invoice_date_as_printed.
5. line_items: one entry per printed billable line, in order. Do not merge or split lines. Do not include subtotal/tax/total rows as line items.
6. tax_inclusive is true only if the document states that prices or the total include tax. tax_amount is the tax figure printed on the document (null if none is printed).
7. po_number: only a value explicitly labelled as a purchase order / PO reference. A contract, SOW or job number is not a PO.
8. vendor_name and bill_to_name: the company name only (one line), without address lines.
9. bank_*: the remittance / payment bank details printed on the invoice, if any.
10. notes: copy verbatim any statement about changed bank or payment details, resubmission, reminders, credits or disputes. Otherwise null.
11. evidence_*: copy the exact snippet of printed text (max 60 characters) that contains the invoice number, the PO number and the total. null if the value is not printed.
12. currency: ISO code (USD, EUR, ...) based on the symbol or code printed; null if none is printed."""


class ExtractionError(Exception):
    pass


def _call(model: str, content, timeout: float = 60.0) -> tuple[dict, dict]:
    if not GROQ_API_KEY:
        raise ExtractionError("GROQ_API_KEY is not configured")
    body = {
        "model": model,
        "temperature": 0,
        "seed": 7,
        "messages": [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": content}],
        "response_format": {"type": "json_schema",
                            "json_schema": {"name": "invoice", "strict": True, "schema": SCHEMA}},
    }
    if model.startswith("openai/gpt-oss"):
        body["reasoning_effort"] = "low"  # transcription needs no deliberation; keeps latency ~1-2 s
    t0 = time.perf_counter()
    last_err = None
    waited = 0.0
    for attempt in range(3):
        try:
            r = httpx.post(GROQ_URL, json=body, timeout=timeout,
                           headers={"Authorization": f"Bearer {GROQ_API_KEY}"})
            if r.status_code == 429:
                # Honour the provider's reset time if it is short; otherwise move to the next route now.
                ra = float(r.headers.get("retry-after", "2") or 2)
                last_err = f"rate limited (retry-after {ra:.0f}s)"
                if ra > 3 or attempt == 2:  # a backup model with its own budget is faster than waiting
                    break
                time.sleep(ra + 0.3)
                waited += ra
                continue
            if r.status_code in (500, 502, 503, 504):
                last_err = f"HTTP {r.status_code}"
                time.sleep(1.5 * (attempt + 1))
                continue
            if r.status_code != 200:
                raise ExtractionError(f"HTTP {r.status_code}: {r.text[:300]}")
            data = r.json()
            raw = data["choices"][0]["message"]["content"] or ""
            raw = re.sub(r"<think>.*?</think>", "", raw, flags=re.S).strip()
            try:
                parsed = json.loads(raw)
            except json.JSONDecodeError:
                m = re.search(r"\{.*\}", raw, re.S)
                if not m:
                    raise ExtractionError("Model did not return JSON")
                parsed = json.loads(m.group(0))
            missing = [k for k in FIELDS if k not in parsed]
            if missing:
                raise ExtractionError(f"Model output missing fields: {missing}")
            usage = data.get("usage", {})
            return parsed, {
                "model": model,
                "latency_ms": int((time.perf_counter() - t0) * 1000),
                "prompt_tokens": usage.get("prompt_tokens"),
                "completion_tokens": usage.get("completion_tokens"),
                "attempts": attempt + 1,
                "rate_limit_wait_s": round(waited, 1),
            }
        except httpx.HTTPError as e:
            last_err = f"{type(e).__name__}: {e}"
            time.sleep(1.5 * (attempt + 1))
        except (KeyError, IndexError, ValueError) as e:
            raise ExtractionError(f"Unreadable model response: {e}") from e
    raise ExtractionError(last_err or "unknown error")


def _vision_content(path: Path, text: str | None) -> list:
    intro = ("Extract this invoice.\n\n"
             + ("TEXT LAYER (exact characters from the PDF; prefer it for identifiers and amounts):\n" + text[:12000]
                if text else "This document has no text layer (scan/photo). Read it from the image carefully."))
    return [{"type": "text", "text": intro}] + [
        {"type": "image_url", "image_url": {"url": _data_url(im)}} for im in render_pages(path)]


def extract(path: Path, info: dict, sha: str) -> tuple[dict, dict]:
    """Returns (fields, meta). meta says which route/model was used and why.

    Text PDF: text model -> second text model (own rate budget) -> vision model.
    Scan/image: vision model.
    Any route: if every live model fails, the last verified extraction of this
    exact file (same SHA-256) is used and clearly labelled.
    """
    if info["has_text_layer"]:
        text_prompt = "Extract this invoice.\n\nTEXT LAYER (exact characters from the PDF):\n" + info["text"][:12000]
        chain = [(TEXT_MODEL, lambda: text_prompt, "text"),
                 (TEXT_FALLBACK_MODEL, lambda: text_prompt, "text (fallback model)"),
                 (VISION_MODEL, lambda: _vision_content(path, info["text"]), "text+vision (fallback model)")]
    else:
        chain = [(VISION_MODEL, lambda: _vision_content(path, None), "vision")]
    errors = []
    for model, build, route in chain:
        try:
            fields, meta = _call(model, build())
            meta.update(route=route, source="live")
            if errors:
                meta["fallback_reason"] = errors
            db.cache_put(sha, model, fields)
            return fields, meta
        except ExtractionError as e:
            errors.append(f"{model}: {e}")

    cached = db.cache_get(sha)
    if cached:
        return json.loads(cached["payload"]), {
            "model": cached["model"], "route": chain[0][2], "source": "cache",
            "cached_at": cached["created_at"], "latency_ms": 0, "errors": errors}
    raise ExtractionError("; ".join(errors))
