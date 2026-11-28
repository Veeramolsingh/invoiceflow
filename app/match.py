"""Deterministic matching: vendor resolution, PO inference and line pairing."""
from __future__ import annotations

from decimal import Decimal

from . import normalize as N
from .config import P


def resolve_vendor(name: str | None, tax_id: str | None, vendors: list[dict]) -> dict:
    """Tax ID is the strongest identity signal (names get abbreviated and
    misspelt); name/alias similarity is the fallback."""
    tid = N.digits(tax_id)
    if tid and len(tid) >= 6:
        for v in vendors:
            if N.digits(v["tax_id"]) == tid:
                return {"vendor": v, "method": "tax_id", "score": 1.0,
                        "name_score": round(N.name_similarity(name, v["legal_name"]), 3)}
    best, best_score = None, 0.0
    for v in vendors:
        names = [v["legal_name"]] + [a for a in (v["aliases"] or "").split("|") if a]
        s = max(N.name_similarity(name, n) for n in names)
        if s > best_score:
            best, best_score = v, s
    if best and best_score >= P("vendor_name_match_min"):
        return {"vendor": best, "method": "name", "score": round(best_score, 3)}
    return {"vendor": None, "method": None, "score": round(best_score, 3),
            "closest": best["legal_name"] if best else None}


def _line_unit_net(line: dict) -> Decimal | None:
    if line.get("unit_net") is not None:
        return line["unit_net"]
    return None


def pair_lines(inv_lines: list[dict], po_lines: list[dict]) -> list[dict]:
    """Greedy best-first pairing of invoice lines to PO lines.

    Score = description similarity, with a small bonus when unit prices agree.
    Each PO line is used at most once.
    """
    cands = []
    for i, il in enumerate(inv_lines):
        for pl in po_lines:
            sim = N.text_similarity(il["description"], pl["description"])
            bonus = 0.0
            up = _line_unit_net(il)
            if up is not None and Decimal(pl["unit_price"]) > 0:
                diff = abs(up - Decimal(pl["unit_price"])) / Decimal(pl["unit_price"])
                if diff <= Decimal("0.02"):
                    bonus = 0.15
            cands.append((min(1.0, sim + bonus), sim, i, pl["line_no"]))
    cands.sort(reverse=True)
    used_inv, used_po, pairs = set(), set(), {}
    for score, sim, i, ln in cands:
        if i in used_inv or ln in used_po or score < P("line_match_min"):
            continue
        used_inv.add(i)
        used_po.add(ln)
        pairs[i] = (ln, round(score, 3))
    return [{"inv_index": i, "po_line_no": pairs.get(i, (None, None))[0],
             "score": pairs.get(i, (None, 0.0))[1]} for i in range(len(inv_lines))]


def infer_po(vendor_id: str, inv_lines: list[dict], net: Decimal | None, open_pos: list[dict]) -> dict:
    """Rank the vendor's open POs for an invoice that does not cite one.

    score = 0.5 * description fit + 0.5 * amount fit
      description fit: mean best similarity of invoice lines to PO lines
      amount fit:      how well the invoice net equals a whole number of a PO
                       line's unit price within that line's remaining quantity,
                       or the PO's remaining balance.
    """
    ranked = []
    for po in open_pos:
        desc = 0.0
        if inv_lines:
            desc = sum(max((N.text_similarity(il["description"], pl["description"]) for pl in po["lines"]),
                           default=0.0) for il in inv_lines) / len(inv_lines)
        amt = 0.0
        if net and net > 0:
            targets = [po["remaining"]]
            for pl in po["lines"]:
                unit = Decimal(pl["unit_price"])
                remaining_qty = Decimal(str(pl["qty_ordered"])) - Decimal(str(pl["qty_billed"]))
                k = (net / unit).to_integral_value() if unit > 0 else 0
                if unit > 0 and 1 <= k <= remaining_qty:
                    targets.append(unit * k)
            best_gap = min(abs(net - t) / net for t in targets if t is not None)
            amt = max(0.0, 1.0 - float(best_gap) * 5)  # 0% gap -> 1.0, >=20% gap -> 0
        ranked.append({"po_number": po["po_number"], "score": round(0.5 * desc + 0.5 * amt, 3),
                       "description_fit": round(desc, 3), "amount_fit": round(amt, 3),
                       "remaining": po["remaining"]})
    ranked.sort(key=lambda r: r["score"], reverse=True)
    best = ranked[0] if ranked else None
    margin = (best["score"] - ranked[1]["score"]) if len(ranked) > 1 else (best["score"] if best else 0)
    ok = bool(best and best["score"] >= P("po_inference_min_score") and margin >= P("po_inference_min_margin"))
    return {"candidates": ranked, "suggested": best["po_number"] if ok else None,
            "margin": round(margin, 3) if best else None}


def classify_same_amount(total: Decimal, inv_date, po_cited: str | None, priors: list[dict],
                         min_gap_days: int) -> dict:
    """Same vendor and same total, but a different invoice number: duplicate or recurring bill?

    A repeat amount is normal for contracts, retainers and subscriptions. What separates a
    re-sent invoice from the next month's bill is timing and the PO:
      - cited POs differ        -> a different order, not compared
      - gap < min_gap_days      -> "suspected": a re-send arrives days later, a monthly bill does not
      - gap >= min_gap_days     -> "recurring": fine, noted in the trace
    Returns {"verdict": "none" | "recurring" | "suspected", "prior": row | None, "gap": days | None}.
    """
    mine_po = N.canon_po(po_cited)
    nearest, best_gap = None, None
    for p in priors:
        if not p.get("total_amount") or not p.get("invoice_date"):
            continue
        if abs(Decimal(p["total_amount"]) - total) > Decimal("0.01"):
            continue
        their_po = N.canon_po(p.get("po_number"))
        if mine_po and their_po and mine_po != their_po:
            continue
        gap = abs((N.parse_date(p["invoice_date"]) - inv_date).days)
        if best_gap is None or gap < best_gap:
            nearest, best_gap = p, gap
    if nearest is None:
        return {"verdict": "none", "prior": None, "gap": None}
    return {"verdict": "suspected" if best_gap < min_gap_days else "recurring", "prior": nearest, "gap": best_gap}
