"""InvoiceFlow: vendor invoice -> reasoned AP decision.  Streamlit UI.

    streamlit run streamlit_app.py

Same engine as the HTTP API (app/): an LLM reads the invoice, deterministic
rules decide. This file is only the screens.
"""
from __future__ import annotations

import html
import os
import queue
import threading
import time
from datetime import datetime
from pathlib import Path

import streamlit as st

# ---- keys: Streamlit secrets (hosted) > .env (local). Must run before the engine reads its config.
try:
    if "GROQ_API_KEY" in st.secrets and not os.environ.get("GROQ_API_KEY"):
        os.environ["GROQ_API_KEY"] = st.secrets["GROQ_API_KEY"]
except Exception:  # noqa: BLE001 - no secrets file locally is normal
    pass

from app import config, db, extract, pipeline, service  # noqa: E402

st.set_page_config(page_title="InvoiceFlow · AP automation", page_icon="🧾", layout="wide")

MAX_QUEUE = 25
PAGES = ["Overview", "Process invoice", "Review queue", "PO ledger", "Rulebook"]
STAGE_ICON = {"pending": "⚪", "running": "⏳", "pass": "✅", "info": "✅", "warn": "🟠", "hold": "🟠",
              "reject": "⛔", "skipped": "➖"}
DEC = {"APPROVED": ("Approved", "ok"), "ON_HOLD": ("On hold", "hold"), "REJECTED": ("Rejected", "rej")}


# ======================================================================= engine (one per server process)
@st.cache_resource
def engine() -> "queue.Queue":
    """Start the single run worker. One worker + FIFO queue = invoices are checked in arrival
    order against an up-to-date PO ledger, never two at once."""
    db.init()
    jobs: queue.Queue = queue.Queue()

    def worker():
        while True:
            run_id, path, name = jobs.get()
            try:
                pipeline.run(run_id, path, name)
            except Exception as e:  # noqa: BLE001 - pipeline parks its own errors; this is the last guard
                db.update_run(run_id, status="done", decision="ON_HOLD", headline=f"System error: {e}", owner="AP clerk")
            finally:
                jobs.task_done()

    threading.Thread(target=worker, daemon=True, name="run-worker").start()
    return jobs


JOBS = engine()


def submit(data: bytes, name: str, source: str) -> str:
    if JOBS.qsize() >= MAX_QUEUE:
        raise service.UserError(f"{MAX_QUEUE} invoices are already queued. Try again in a minute.")
    run_id, path = service.accept(data, name, source)
    JOBS.put((run_id, path, name))
    return run_id


def open_run(run_id: str):
    st.query_params["run"] = run_id
    st.rerun()


# ======================================================================= formatting
esc = lambda s: html.escape(str(s if s is not None else ""))  # noqa: E731


def money(v) -> str:
    return "—" if v in (None, "") else f"${float(v):,.2f}"


def qty(v) -> str:
    return "—" if v is None else f"{float(v):,.2f}".rstrip("0").rstrip(".")


def when(iso: str | None, seconds=False) -> str:
    if not iso:
        return "—"
    d = datetime.fromisoformat(iso).astimezone()
    tz = d.tzname() or ""
    return d.strftime("%b %d, %I:%M:%S %p" if seconds else "%b %d, %I:%M %p") + (f" {tz}" if 0 < len(tz) <= 5 else "")


def md(s) -> str:
    """Streamlit markdown treats $...$ as LaTeX; escape dollars in plain-text labels."""
    return str(s if s is not None else "").replace("$", r"\$")


def secs(ms) -> str:
    return "—" if ms is None else (f"{ms} ms" if ms < 1000 else f"{ms / 1000:.1f} s")


def status_label(r: dict) -> str:
    if r.get("status") not in (None, "done"):
        return "⏳ Queued" if r["status"] == "queued" else "⏳ Running"
    if r.get("review_status") == "approved":
        return "✅ Approved · reviewer"
    if r.get("review_status") == "rejected":
        return "⛔ Rejected · reviewer"
    return {"APPROVED": "✅ Approved", "ON_HOLD": "🟠 On hold", "REJECTED": "⛔ Rejected"}.get(r.get("decision"), "—")


def pill(decision: str, review_status: str | None = None) -> str:
    if review_status:
        cls, label = ("ok", "Approved · reviewer") if review_status == "approved" else ("rej", "Rejected · reviewer")
    else:
        label, cls = DEC.get(decision, ("—", "neutral"))
    return f'<span class="pill {cls}">{label}</span>'


CSS = """
<style>
:root { --border:#e4e7ec; --muted:#667085; --text2:#344054;
  --ok:#067647; --ok-bg:#ecfdf3; --ok-bd:#abefc6; --hold:#b54708; --hold-bg:#fffaeb; --hold-bd:#fedf89;
  --rej:#b42318; --rej-bg:#fef3f2; --rej-bd:#fecdca; --info:#175cd3; --info-bg:#eff8ff; --info-bd:#b2ddff; }
.block-container { padding-top: 2rem; max-width: 1400px; }
.pill { display:inline-flex; align-items:center; gap:6px; padding:1px 9px; border-radius:99px; font-size:12px; font-weight:600; border:1px solid; white-space:nowrap; }
.pill::before { content:""; width:6px; height:6px; border-radius:50%; background:currentColor; }
.pill.ok { color:var(--ok); background:var(--ok-bg); border-color:var(--ok-bd); }
.pill.hold { color:var(--hold); background:var(--hold-bg); border-color:var(--hold-bd); }
.pill.rej { color:var(--rej); background:var(--rej-bg); border-color:var(--rej-bd); }
.pill.info { color:var(--info); background:var(--info-bg); border-color:var(--info-bd); }
.pill.neutral { color:var(--muted); background:#f9fafb; border-color:var(--border); }
.tag { display:inline-block; font-size:11px; font-weight:600; text-transform:uppercase; letter-spacing:.04em; padding:1px 7px; border-radius:5px; border:1px solid var(--border); color:var(--muted); background:#f9fafb; margin-right:4px; }
.tag.edge { background:#fdf2fa; color:#c11574; border-color:#fcceee; } .tag.happy { background:var(--ok-bg); color:var(--ok); border-color:var(--ok-bd); }
.tag.scan { background:#f4f3ff; color:#5925dc; border-color:#d9d6fe; }
.checks { list-style:none; margin:4px 0 10px; padding:0; display:flex; flex-direction:column; gap:6px; }
.check { display:grid; grid-template-columns:22px 1fr; gap:8px; padding:9px 12px; border-radius:8px; border:1px solid var(--border); background:#fcfcfd; }
.check .ci { width:18px; height:18px; border-radius:50%; display:grid; place-items:center; font-size:11px; font-weight:800; color:#fff; margin-top:2px; }
.check.pass .ci { background:var(--ok); } .check.info .ci { background:var(--info); }
.check.warn .ci, .check.hold .ci { background:#f79009; } .check.reject .ci { background:#d92d20; }
.check.hold { background:var(--hold-bg); border-color:var(--hold-bd); } .check.reject { background:var(--rej-bg); border-color:var(--rej-bd); }
.check.warn { background:#fffcf5; border-color:#fedf89; }
.check .ct { font-weight:600; } .check .cd { color:var(--text2); font-size:13.5px; margin-top:2px; }
.check .cm { font-size:12px; color:var(--muted); margin-top:4px; } .code { font-family:ui-monospace,Consolas,monospace; font-size:11.5px; color:var(--muted); }
.kv { display:grid; grid-template-columns:160px 1fr; gap:4px 14px; margin:6px 0 10px; font-size:13.5px; }
.kv dt { color:var(--muted); } .kv dd { margin:0; word-break:break-word; }
.subh { font-size:12px; font-weight:650; color:var(--muted); text-transform:uppercase; letter-spacing:.04em; margin:14px 0 6px; }
table.mini { width:100%; border-collapse:separate; border-spacing:0; border:1px solid var(--border); border-radius:8px; overflow:hidden; font-size:13px; margin-bottom:6px; }
table.mini th { text-align:left; font-size:12px; color:var(--muted); background:#fafbfc; padding:6px 9px; border-bottom:1px solid var(--border); font-weight:600; }
table.mini td { padding:6px 9px; border-bottom:1px solid var(--border); vertical-align:top; }
table.mini tr:last-child td { border-bottom:0; }
.num { text-align:right; font-variant-numeric:tabular-nums; white-space:nowrap; }
.sub { font-size:12px; color:var(--muted); }
.bad { color:var(--rej); font-weight:600; } .good { color:var(--ok); font-weight:600; }
.gr { font-size:11px; font-weight:600; padding:1px 7px; border-radius:99px; white-space:nowrap; }
.gr.verified { color:var(--ok); background:var(--ok-bg); } .gr.vision { color:#5925dc; background:#f4f3ff; }
.gr.not_printed, .gr.read { color:var(--muted); background:#f2f4f7; } .gr.not_in_text { color:var(--rej); background:var(--rej-bg); }
.flag { display:inline-block; font-size:11px; font-weight:600; color:var(--hold); background:var(--hold-bg); border:1px solid var(--hold-bd); border-radius:5px; padding:0 6px; margin:2px 4px 0 0; }
.balbar { position:relative; height:14px; border-radius:7px; background:#f2f4f7; display:flex; margin-top:6px; }
.balbar .before { background:#98a2b3; border-radius:7px 0 0 7px; } .balbar .this { background:#4f46e5; }
.balbar .over { background:repeating-linear-gradient(45deg,#d92d20,#d92d20 4px,#f04438 4px,#f04438 8px); border-radius:0 7px 7px 0; }
.balbar .limit { position:absolute; top:-4px; bottom:-4px; width:2px; background:#101828; }
.legend { display:flex; gap:14px; flex-wrap:wrap; font-size:12px; color:var(--muted); margin-top:8px; }
.legend i { display:inline-block; width:9px; height:9px; border-radius:2px; margin-right:5px; }
.decision { border:1px solid; border-radius:12px; padding:16px 20px; margin-bottom:6px; }
.decision.ok { background:var(--ok-bg); border-color:var(--ok-bd); } .decision.hold { background:var(--hold-bg); border-color:var(--hold-bd); }
.decision.rej { background:var(--rej-bg); border-color:var(--rej-bd); }
.decision .big { font-size:12.5px; font-weight:700; text-transform:uppercase; letter-spacing:.06em; }
.decision.ok .big { color:var(--ok); } .decision.hold .big { color:var(--hold); } .decision.rej .big { color:var(--rej); }
.decision h3 { font-size:19px; margin:4px 0 8px; padding:0; line-height:1.35; }
.decision p { margin:0 0 6px; color:var(--text2); }
.next { display:flex; gap:10px; background:rgba(255,255,255,.75); border:1px solid rgba(16,24,40,.08); border-radius:8px; padding:9px 12px; margin-top:8px; font-size:14px; }
.next b { white-space:nowrap; }
.reasons { list-style:none; margin:10px 0 0; padding:0; } .reasons li { font-size:13.5px; margin:3px 0; display:flex; gap:8px; align-items:baseline; }
details.email { margin-top:10px; background:#fff; border:1px solid var(--border); border-radius:8px; }
details.email summary { cursor:pointer; padding:9px 12px; font-weight:600; font-size:14px; }
details.email pre { margin:0; padding:0 14px 12px; white-space:pre-wrap; font-family:inherit; font-size:13.5px; color:var(--text2); background:none; }
.sample-t { font-weight:650; font-size:15px; margin:4px 0; } .sample-s { font-size:13.5px; color:var(--text2); min-height:80px; }
</style>
"""
st.html(CSS)


def kv(pairs) -> str:
    return '<dl class="kv">' + "".join(f"<dt>{k}</dt><dd>{v}</dd>" for k, v in pairs if k) + "</dl>"


CHECK_ICON = {"pass": "✓", "info": "i", "warn": "!", "hold": "!", "reject": "✕"}


def checks_html(checks: list[dict]) -> str:
    if not checks:
        return ""
    out = []
    for c in checks:
        owner = f" · Owner: {esc(c['owner'])}" if c.get("owner") and c["status"] in ("hold", "reject") else ""
        dup = (f' · <a href="?run={esc(c["duplicate_of"])}" target="_self">open the earlier invoice →</a>'
               if c.get("duplicate_of") else "")
        detail = f'<div class="cd">{esc(c["detail"])}</div>' if c.get("detail") else ""
        out.append(f'<li class="check {c["status"]}"><span class="ci">{CHECK_ICON.get(c["status"], "•")}</span><div>'
                   f'<div class="ct">{esc(c["title"])}</div>{detail}'
                   f'<div class="cm"><span class="code">{esc(c["code"])}</span>{owner}{dup}</div></div></li>')
    return '<ul class="checks">' + "".join(out) + "</ul>"


GR = {"verified": "✓ in text layer", "vision": "read from image", "not_printed": "not printed",
      "not_in_text": "✕ not in text", "read": "read"}


def d_intake(d):
    return kv([("File", esc(d.get("file"))), ("Size", f"{(d.get('bytes') or 0) / 1024:.0f} KB"), ("Pages", d.get("pages", "—")),
               ("Text layer", "Yes" if d.get("has_text_layer") else "No (scan or photo)"), ("Route", esc(d.get("route"))),
               ("SHA-256", f'<span class="code">{esc((d.get("sha256") or "")[:24])}…</span>')])


def d_extract(d):
    m = d.get("meta")
    if not m:
        return ""
    pairs = [("Model", f'<span class="code">{esc(m.get("model"))}</span>'), ("Route", esc(m.get("route"))),
             ("Latency", secs(m.get("latency_ms"))),
             ("Tokens", f"{m.get('prompt_tokens')} in · {m.get('completion_tokens')} out" if m.get("prompt_tokens") else "—")]
    if m.get("fallback_reason"):
        pairs.append(("Fallback", f'<span class="bad">Primary model unavailable:</span> {esc("; ".join(m["fallback_reason"]))}'))
    if m.get("source") == "cache":
        pairs.append(("Source", f'<span class="bad">Cached extraction ({esc(m.get("cached_at"))})</span>'))
    keep = {"invoice_number", "po_number", "total", "invoice_date"}
    rows = "".join(
        f'<tr><td class="sub" style="width:150px">{esc(f["label"])}</td>'
        f'<td>{esc(("yes" if f["value"] else "no") if isinstance(f["value"], bool) else f["value"]) if f["value"] not in (None, "") else "<span class=sub>—</span>"}</td>'
        f'<td class="num"><span class="gr {f["state"]}">{GR[f["state"]]}</span></td></tr>'
        for f in d.get("fields", []) if f["state"] != "not_printed" or f["key"] in keep)
    lines = "".join(f'<tr><td>{esc(l["description"])}</td><td class="num">{qty(l["quantity"])}</td>'
                    f'<td class="num">{money(l["unit_price"])}</td><td class="num">{money(l["amount"])}</td></tr>'
                    for l in d.get("line_items", []))
    return (kv(pairs) + f'<div class="subh">Fields</div><table class="mini"><tbody>{rows}</tbody></table>'
            f'<div class="subh">Line items as printed</div><table class="mini"><thead><tr><th>Description</th>'
            f'<th class="num">Qty</th><th class="num">Unit</th><th class="num">Amount</th></tr></thead><tbody>{lines}</tbody></table>')


def d_validate(d):
    out = ""
    if d.get("reconciliation"):
        rows = "".join(f'<tr><td>{esc(r["check"])}</td><td class="num">{money(r["computed"])}</td><td class="num">{money(r["stated"])}</td>'
                       f'<td>{"<span class=good>✓</span>" if r["ok"] else "<span class=bad>✕</span>"}</td></tr>' for r in d["reconciliation"])
        out += (f'<div class="subh">Arithmetic, recomputed</div><table class="mini"><thead><tr><th>Check</th><th class="num">Computed</th>'
                f'<th class="num">Printed</th><th></th></tr></thead><tbody>{rows}</tbody></table>')
    if d.get("total") is not None:
        canon = f' <span class="sub">→ canonical <span class="code">{esc(d["canonical_number"])}</span></span>' if d.get("canonical_number") else ""
        pairs = [("Invoice number", esc(d.get("invoice_number") or "—") + canon), ("Invoice date", esc(d.get("invoice_date") or "—")),
                 ("Net / tax / total", f"{money(d.get('net'))} + {money(d.get('tax'))} = <b>{money(d.get('total'))}</b>")]
        if d.get("tax_inclusive"):
            pairs.append(("Tax treatment", "Prices include tax: converted to net before matching"))
        pairs += [("Note", esc(n)) for n in d.get("notes", [])]
        out += kv(pairs)
    return out


def d_vendor(d):
    out = ""
    v = d.get("vendor")
    if v:
        res = d.get("resolution", {})
        out += kv([("Vendor master", f'{esc(v["legal_name"])} <span class="code">{esc(v["vendor_id"])}</span>'), ("Tax ID", esc(v["tax_id"])),
                   ("Match method", "Tax ID (exact)" if res.get("method") == "tax_id" else f"Name similarity {res.get('score')}"),
                   ("Phone on file", esc(v["phone"]))])
    b = d.get("bank")
    if b:
        bad = ' class="bad"' if b.get("match") is False else ""
        out += (f'<div class="subh">Remittance details</div><table class="mini"><thead><tr><th></th><th>Bank</th><th>Account</th><th>Routing</th></tr></thead><tbody>'
                f'<tr><td class="sub">On invoice</td><td{bad}>{esc(b["invoice"]["bank"] or "—")}</td><td{bad}>{esc(b["invoice"]["account"])}</td><td{bad}>{esc(b["invoice"]["routing"] or "—")}</td></tr>'
                f'<tr><td class="sub">Vendor master</td><td>{esc(b["master"]["bank"])}</td><td>{esc(b["master"]["account"])}</td><td>{esc(b["master"]["routing"])}</td></tr></tbody></table>')
    return out


def d_duplicate(d):
    return kv([("Compared against", f"{d.get('compared', 0)} earlier invoice(s) from this vendor"),
               ("Canonical number", f'<span class="code">{esc(d["canonical_number"])}</span>' if d.get("canonical_number") else "—"),
               ("Method", "File fingerprint · normalised invoice number · same amount close together under one PO")])


def d_po(d):
    out = kv([("Cited on invoice", f'<span class="code">{esc(d["cited"])}</span>' if d.get("cited") else '<span class="sub">none</span>'),
              ("Match method", {"cited": "Cited by vendor", "inferred": "Inferred from content: needs confirmation"}.get(d.get("method"), "—"))])
    inf = d.get("inference") or {}
    if inf.get("candidates"):
        sug = ' <span class="pill info">suggested</span>'
        rows = "".join(f'<tr><td class="code">{esc(c["po_number"])}{sug if i == 0 and inf.get("suggested") else ""}</td>'
                       f'<td class="num"><b>{c["score"]}</b></td><td class="num">{c["description_fit"]}</td><td class="num">{c["amount_fit"]}</td>'
                       f'<td class="num">{money(c["remaining"])}</td></tr>' for i, c in enumerate(inf["candidates"]))
        out += (f'<div class="subh">Candidate POs for this vendor</div><table class="mini"><thead><tr><th>PO</th><th class="num">Score</th>'
                f'<th class="num">Description fit</th><th class="num">Amount fit</th><th class="num">Remaining</th></tr></thead><tbody>{rows}</tbody></table>')
    p = d.get("po")
    if p:
        out += kv([("PO", f'<span class="code">{esc(p["po_number"])}</span> · {esc(p["status"])} · buyer {esc(p["buyer"])}'),
                   ("PO value", f"{money(p['total'])} · billed {money(p['billed'])} · remaining {money(p['remaining'])}")])
    return out


def d_match(d):
    if not d.get("lines"):
        return ""
    rows = ""
    for l in d["lines"]:
        sub = (f'→ line {l["po_line_no"]}: {esc(l.get("po_description"))} · match {l["score"]}' if l.get("po_line_no") else "→ no matching PO line")
        flags = "".join(f'<span class="flag">{esc(f)}</span>' for f in l.get("flags", []))
        over = l.get("qty_after") is not None and float(l["qty_after"]) > float(l["qty_ordered"])
        var = l.get("variance_pct")
        rows += (f'<tr><td>{esc(l["invoice_description"])}<div class="sub">{sub}</div>{flags}</td><td class="num">{qty(l.get("qty"))}</td>'
                 f'<td class="num">{qty(l.get("qty_ordered"))}</td><td class="num">{qty(l.get("qty_billed_before"))}</td>'
                 f'<td class="num{" bad" if over else ""}">{qty(l.get("qty_after"))}</td><td class="num">{money(l.get("unit_net"))}</td>'
                 f'<td class="num">{money(l.get("unit_po"))}</td>'
                 f'<td class="num{" bad" if var is not None and float(var) > 1 else ""}">{"—" if var is None else f"{float(var):+.2f}%"}</td></tr>')
    b, t = d["balance"], d["tax"]
    total, before, now = float(b["po_total"]), float(b["billed_before"]), float(b["this_invoice"])
    scale = max(total, before + now) or 1
    within, over = max(0.0, min(now, total - before)), max(0.0, before + now - total)
    over_lbl = f'<span class="bad"><i style="background:#d92d20"></i>Over PO by {money(over)}</span>' if over > 0 else ""
    return (f'<div class="subh">Line by line</div><table class="mini"><thead><tr><th>Invoice line → PO line</th><th class="num">Qty</th>'
            f'<th class="num">Ordered</th><th class="num">Billed before</th><th class="num">After</th><th class="num">Unit (net)</th>'
            f'<th class="num">PO unit</th><th class="num">Var.</th></tr></thead><tbody>{rows}</tbody></table>'
            f'<div class="subh">Running PO balance ({esc(d["po_number"])})</div>'
            f'<div class="balbar"><div class="before" style="width:{before / scale * 100}%"></div><div class="this" style="width:{within / scale * 100}%"></div>'
            f'<div class="over" style="width:{over / scale * 100}%"></div><div class="limit" style="left:{total / scale * 100}%"></div></div>'
            f'<div class="legend"><span><i style="background:#98a2b3"></i>Billed before {money(before)}</span>'
            f'<span><i style="background:#4f46e5"></i>This invoice {money(now)}</span>{over_lbl}'
            f'<span>▮ PO value {money(total)} (tolerance {money(b["tolerance"])})</span></div>'
            f'<div class="subh">Sales tax</div>'
            + kv([("Charged", money(t["charged"])), ("Expected", f'{money(t["expected"])} <span class="sub">({t["rate_pct"]}% of taxable {money(t["taxable_base"])})</span>'),
                  ("Result", '<span class="good">✓ matches</span>' if t["ok"] else '<span class="bad">✕ differs</span>')]))


DETAIL = {"intake": d_intake, "extract": d_extract, "validate": d_validate, "vendor": d_vendor,
          "duplicate": d_duplicate, "po": d_po, "match": d_match}


# ======================================================================= sidebar
def sidebar():
    s = db.stats()
    with st.sidebar:
        st.markdown("### 🧾 InvoiceFlow")
        st.caption("Accounts payable · invoice to decision")
        labels = {p: (f"{p} ({s['pending_review']})" if p == "Review queue" and s["pending_review"] else p) for p in PAGES}
        if "page" not in st.session_state:
            st.session_state.page = "Process invoice"
        if "_goto" in st.session_state:  # page jump requested during the previous run
            st.session_state.page = st.session_state.pop("_goto")

        def go():
            st.query_params.pop("run", None)

        st.radio("Navigate", PAGES, key="page", format_func=lambda p: labels[p], label_visibility="collapsed", on_change=go)
        st.divider()
        if config.GROQ_API_KEY:
            st.caption(f"🟢 Groq connected  \n`{config.TEXT_MODEL}`  \n`{config.VISION_MODEL}`")
        else:
            st.error("No GROQ_API_KEY set. Add it to Streamlit secrets or .env.")
        with st.popover("Reset demo data", width="stretch"):
            st.write("Deletes all runs and returns the PO ledger to its starting state.")
            if st.button("Yes, reset", type="primary"):
                if JOBS.qsize() or db.stats()["in_flight"]:
                    st.warning("Runs are still processing; try again in a moment.")
                else:
                    db.init(reset=True)
                    st.query_params.clear()
                    st.rerun()


# ======================================================================= pages
def page_overview():
    st.title("Overview")
    st.caption("Hollis & Reed Manufacturing · accounts payable, invoice to decision")

    @st.fragment(run_every="2s")
    def live():
        s, runs = db.stats(), db.list_runs()
        k = [("Invoices processed", s["processed"], f"{s['in_flight']} in flight" if s["in_flight"] else "all runs"),
             ("Straight-through", f"{s['straight_through_pct']}%" if s["processed"] else "—", f"{s['auto_approved']} approved with no human touch"),
             ("Awaiting review", s["pending_review"], "on hold, owner assigned"),
             ("Rejected", s["by_status"].get("REJECTED", 0), "duplicates, unknown vendors"),
             ("Value approved", money(s["value_approved"]), "incl. reviewer approvals"),
             ("Median time per invoice", secs(s["median_ms"]), "end to end, including the LLM read")]
        for row in (k[:3], k[3:]):
            for c, (label, val, sub) in zip(st.columns(3), row):
                c.metric(label, val, help=sub, border=True)
        if s["in_flight"]:
            st.caption(f"⏳ {s['in_flight']} invoice(s) processing. This page updates by itself.")
        if not runs:
            st.info("No invoices yet. Go to **Process invoice** to run one, or run the demo set.")
            return
        st.markdown("##### All runs  <span class='sub'>(click a row to open it)</span>", unsafe_allow_html=True)
        table = [{"#": r["seq"], "Received": when(r["created_at"]),
                  "Invoice": r["invoice_number"] or (f"(no number) {r['file_name']}" if r["status"] == "done" else r["file_name"]),
                  "Vendor": r["vendor_name"] or "—", "PO": r["po_number"] or "—",
                  "Total": money(r["total_amount"]) if r["total_amount"] else "", "Status": status_label(r),
                  "Reason / next step": r["headline"] or "", "Owner": (r["owner"] or "") if not r["review_status"] else "",
                  "Time": secs(r["duration_ms"]) if r["duration_ms"] else ""} for r in runs]
        ev = st.dataframe(table, hide_index=True, width="stretch", on_select="rerun", selection_mode="single-row",
                          key="runs_table", column_config={"#": st.column_config.NumberColumn(width="small"),
                                                           "Reason / next step": st.column_config.TextColumn(width="large")})
        if ev.selection.rows:
            st.query_params["run"] = runs[ev.selection.rows[0]]["id"]
            st.rerun(scope="app")

    live()


def page_process():
    st.title("Process an invoice")
    st.caption("Drop a vendor invoice (PDF, scan or photo). The run opens live: every stage, every check, every reason.")
    up = st.file_uploader("Invoice", type=[e.strip(".") for e in service.ALLOWED], label_visibility="collapsed")
    if up is not None and st.button(f"Process {up.name}", type="primary"):
        try:
            open_run(submit(up.getvalue(), up.name, "upload"))
        except service.UserError as e:
            st.error(str(e))

    st.divider()
    head, btn = st.columns([4, 1])
    head.subheader("Demo invoices")
    head.caption("Ten invoices across five vendor layouts. Run them in order: the split-PO and duplicate cases depend on earlier invoices.")
    if btn.button("Run all 10 in order", width="stretch"):
        try:
            for s in service.samples():
                submit(service.sample_bytes(s["file"]), s["file"], "sample")
            st.session_state._goto = "Overview"
            st.rerun()
        except service.UserError as e:
            st.error(str(e))
    samples = service.samples()
    for row in range(0, len(samples), 3):
        cols = st.columns(3)
        for c, s in zip(cols, samples[row:row + 3]):
            with c.container(border=True):
                kind = "happy path" if s["kind"] == "happy" else s["kind"]
                scan_tag = '<span class="tag scan">scan</span>' if s["scanned"] else ""
                st.html(f'<span class="code">{esc(s["file"])}</span><br><span class="tag {s["kind"]}">{kind}</span>{scan_tag}'
                        f'<div class="sample-t">{esc(s["title"])}</div><div class="sample-s">{esc(s["story"])}</div>'
                        f'<div class="sub" style="margin:6px 0">Designed outcome: {pill(s["expect"])}</div>')
                a, b = st.columns(2)
                if a.button("Run", key=f"run_{s['file']}", type="primary", width="stretch"):
                    try:
                        open_run(submit(service.sample_bytes(s["file"]), s["file"], "sample"))
                    except service.UserError as e:
                        st.error(str(e))
                b.download_button("PDF", service.sample_bytes(s["file"]), file_name=s["file"], mime="application/pdf",
                                  key=f"pdf_{s['file']}", width="stretch")


def decision_html(run: dict) -> str:
    r = run["result"]
    reviewed = run.get("review_status")
    cls = ("ok" if reviewed == "approved" else "rej") if reviewed else {"APPROVED": "ok", "ON_HOLD": "hold", "REJECTED": "rej"}[r["decision"]]
    if reviewed:
        big = f"{'Approved' if reviewed == 'approved' else 'Rejected'} by reviewer · was on hold for {esc(r['owner'])}"
    else:
        big = {"APPROVED": "Approved · straight through", "ON_HOLD": "On hold", "REJECTED": "Rejected"}[r["decision"]]
        big += f" · {esc(r['owner'])}" if r.get("owner") else ""
    reasons = r.get("reasons") or []
    rs = ""
    if len(reasons) > 1:
        rs = '<ul class="reasons">' + "".join(
            f'<li><span class="pill {"rej" if x["status"] == "reject" else "hold"}">{x["status"]}</span><span>{esc(x["title"])}</span>'
            f'<span class="code">{esc(x["code"])}</span></li>' for x in reasons) + "</ul>"
    email = ""
    if r.get("vendor_email"):
        e = r["vendor_email"]
        email = (f'<details class="email"><summary>Drafted email to vendor · {esc(e["to"])}</summary>'
                 f'<pre><b>Subject: {esc(e["subject"])}</b>\n\n{esc(e["body"])}</pre></details>')
    rev = ""
    if reviewed:
        rev = (f'<div class="next"><b>{"Approved" if reviewed == "approved" else "Rejected"} by {esc(run["reviewed_by"])}</b>'
               f'<span>{esc(run.get("review_note") or "")} <span class="sub">· {when(run.get("reviewed_at"), True)}</span></span></div>')
    return (f'<div class="decision {cls}"><div class="big">{big}</div><h3>{esc(r["headline"])}</h3><p>{esc(r["explanation"])}</p>'
            f'<div class="next"><b>Next step</b><span>{esc(r["next_action"])}</span></div>{rs}{email}{rev}</div>')


def review_form(run: dict):
    r = run["result"]
    inferred = r.get("po_method") == "inferred"
    with st.form(f"review_{run['id']}", border=True):
        c1, c2 = st.columns([1, 2])
        name = c1.text_input("Reviewer", value=st.session_state.get("reviewer", ""), placeholder="Your name")
        note = c2.text_input("Note for the audit trail",
                             placeholder=f"e.g. Confirmed {r['po_number']} with facilities" if inferred else "Why are you overriding or rejecting?")
        a, b, _ = st.columns([1.3, 1, 3])
        approve = a.form_submit_button(f"Confirm {r['po_number']} & approve" if inferred else "Approve anyway", type="primary")
        reject = b.form_submit_button("Reject")
    if approve or reject:
        st.session_state.reviewer = name
        try:
            service.review(run["id"], "approve" if approve else "reject", name, note)
            st.toast("Approved and posted to the PO ledger" if approve else "Rejected")
            st.rerun()
        except service.UserError as e:
            st.error(str(e))


def stage_block(ph, key: str, label: str, ev: dict | None):
    status = ev["status"] if ev else "pending"
    p = (ev or {}).get("payload", {})
    if status == "running":
        title = f"{STAGE_ICON['running']} **{label}** · {p.get('description', 'Running…')}"
    elif status == "pending":
        title = f"{STAGE_ICON['pending']} **{label}** · waiting"
    else:
        title = f"{STAGE_ICON.get(status, '•')} **{label}** · {md(p.get('summary', ''))}  ·  {secs(p.get('ms'))}"
    with ph.container():
        with st.expander(title, expanded=status in ("hold", "reject", "warn")):
            if status in ("pending", "running"):
                st.caption("Not finished yet.")
            elif key == "decide":
                st.caption(md((p.get("data") or {}).get("explanation", "")))
            else:
                body = checks_html(p.get("checks", [])) + DETAIL[key](p.get("data") or {})
                st.html(body or "<span class='sub'>No details.</span>")


def page_run(run_id: str):
    run = db.get_run(run_id)
    if not run:
        st.error("Run not found (data may have been reset).")
        if st.button("← Back"):
            st.query_params.clear()
            st.rerun()
        return
    if st.button("← Back to overview"):
        st.query_params.clear()
        st.session_state._goto = "Overview"
        st.rerun()
    t, s = st.columns([5, 1])
    t.title(f"Run #{run['seq']} · {run['file_name']}")
    sub_ph = t.empty()
    pill_ph = s.empty()
    banner = st.empty()
    left, right = st.columns([1.7, 1], gap="large")
    with right:
        with st.container(border=True):
            st.markdown("**Document**")
            path = config.UPLOADS / f"{run_id}{run['file_ext']}"
            try:
                st.image(str(extract.page_png(run_id, path, 0)), width="stretch")
            except Exception:  # noqa: BLE001 - unreadable file: the run itself explains why
                st.caption("No preview: the file could not be rendered.")
            if path.exists():
                st.download_button("Open original", path.read_bytes(), file_name=run["file_name"], width="stretch")
    with left:
        phs = {k: st.empty() for k, _, _ in pipeline.STAGES}

    state: dict[str, dict] = {}
    drawn: dict[str, int] = {}
    last = 0
    while True:
        evs = db.events_after(run_id, last)
        for e in evs:
            last = e["id"]
            if e["stage"] in phs:
                state[e["stage"]] = e
        for k, label, _ in pipeline.STAGES:
            ev = state.get(k)
            ver = ev["id"] if ev else 0
            if drawn.get(k) != ver or k not in drawn:
                stage_block(phs[k], k, label, ev)
                drawn[k] = ver
        run = db.get_run(run_id)
        if run["status"] == "done" and not db.events_after(run_id, last):
            break
        pill_ph.html(f"<div style='text-align:right;margin-top:1.2rem'><span class='pill info'>"
                     f"{'Queued' if run['status'] == 'queued' else 'Running'}</span></div>")
        sub_ph.caption(f"Received {when(run['created_at'], True)} · {run['source']}")
        with banner.container():
            st.info("⏳ **Processing…** Stages appear as they finish. Reading the document is the only slow step.")
        time.sleep(0.3)

    pill_ph.html(f"<div style='text-align:right;margin-top:1.2rem'>{pill(run['decision'], run['review_status'])}</div>")
    sub_ph.caption(f"Received {when(run['created_at'], True)} · {run['source']} · finished in {secs(run['duration_ms'])}")
    with banner.container():
        if run.get("result"):
            st.html(decision_html(run))
            if run["decision"] == "ON_HOLD" and not run["review_status"]:
                review_form(run)


def page_review():
    st.title("Review queue")
    st.caption("Only what needs a person. Each item already says why, and who owns it.")
    runs = db.list_runs()
    pending = [r for r in runs if r["status"] == "done" and r["decision"] == "ON_HOLD" and not r["review_status"]]
    done = [r for r in runs if r["review_status"]]

    def table(rows, key, last_col):
        data = [{"#": r["seq"], "Vendor": r["vendor_name"] or "—", "Invoice": r["invoice_number"] or "(no number)",
                 "Total": float(r["total_amount"]) if r["total_amount"] else None, "Why it's held": r["headline"],
                 "Owner": r["owner"] or "—", last_col: status_label(r)} for r in rows]
        ev = st.dataframe(data, hide_index=True, width="stretch", on_select="rerun", selection_mode="single-row", key=key,
                          column_config={"Total": st.column_config.NumberColumn(format="$%.2f"),
                                         "Why it's held": st.column_config.TextColumn(width="large")})
        if ev.selection.rows:
            open_run(rows[ev.selection.rows[0]]["id"])

    st.subheader(f"Waiting ({len(pending)})")
    if pending:
        table(pending, "rq_pending", "Status")
    else:
        st.success("Nothing waiting. Every processed invoice is decided.")
    if done:
        st.subheader("Reviewed")
        table(done, "rq_done", "Outcome")


def page_pos():
    st.title("PO ledger")
    st.caption("What each purchase order allows, what has been billed against it, and by which invoices. "
               "This is the memory that catches split-invoice over-billing.")
    pos = db.all_pos()
    data = []
    for p in pos:
        total = float(p["total"])
        inv = ", ".join(f"#{i['seq']} {i['invoice_number'] or '(no no.)'} {status_label({'status': 'done', **i}).split(' ')[0]}"
                        for i in p["invoices"]) or "—"
        data.append({"PO": p["po_number"], "Vendor": p["vendor_name"], "Buyer": p["buyer"], "Status": p["status"],
                     "Value": total, "Billed": float(p["billed"]), "Remaining": float(p["remaining"]),
                     "Used": (float(p["billed"]) / total) if total else 0.0,
                     "Qty billed / ordered": " · ".join(f"{qty(l['qty_billed'])}/{qty(l['qty_ordered'])}" for l in p["lines"]),
                     "Invoices": inv})
    st.dataframe(data, hide_index=True, width="stretch", column_config={
        "Value": st.column_config.NumberColumn(format="$%.2f"), "Billed": st.column_config.NumberColumn(format="$%.2f"),
        "Remaining": st.column_config.NumberColumn(format="$%.2f"),
        "Used": st.column_config.ProgressColumn(format="percent", min_value=0.0, max_value=1.0),
        "Invoices": st.column_config.TextColumn(width="large")})


def page_rules():
    st.title("Rulebook")
    st.caption("Every rule the process applies, in plain language. The thresholds below are the exact values the code runs.")
    with st.container(border=True):
        st.markdown("""
**How a decision is made.** The AI model only **reads** the invoice: it turns the document into fields.
Everything after that is fixed rules: the same invoice data and the same ledger always give the same decision,
and every outcome has a reason code you can look up below.

- **Rejected** only on facts: a confirmed duplicate, a vendor we have never onboarded or have blocked, or a file that cannot be opened. Nothing fuzzy ever rejects.
- **On hold** whenever anything needs judgement, routed to the person who can resolve it (Treasury, the buyer, AP or the vendor).
- **Approved** only when every check passes. Then it is posted to the PO and scheduled for payment to the account on file.
- All checks always run, so a reviewer sees every issue at once and the vendor gets one complete request.
""")
        st.markdown("**Stages:** " + " → ".join(f"{l}" for _, l, _ in pipeline.STAGES))
        st.caption(f"Models (Groq). Text PDFs: `{config.TEXT_MODEL}` (backup `{config.TEXT_FALLBACK_MODEL}`). "
                   f"Scans and photos: `{config.VISION_MODEL}`.")
    st.subheader("Thresholds")
    st.dataframe([{"Setting": v[2], "Value": f"${v[0]:,.2f}" if v[1] == "USD" else f"{v[0]} {v[1]}", "Why": v[3]}
                  for v in config.POLICY.values()], hide_index=True, width="stretch",
                 column_config={"Why": st.column_config.TextColumn(width="large")})
    st.subheader("Rules (in priority order)")
    st.dataframe([{"Code": k, "Stage": v[0], "Outcome": v[1], "Owner": v[2], "Meaning": v[3]} for k, v in pipeline.RULEBOOK.items()],
                 hide_index=True, width="stretch", column_config={"Meaning": st.column_config.TextColumn(width="large")})


# ======================================================================= router
sidebar()
# Render each page inside one root placeholder: the new page replaces the old one in a single step,
# so the previous page never lingers underneath while the live run view is still streaming.
_run = st.query_params.get("run")
with st.empty().container(key=f"run-{_run}" if _run else f"page-{st.session_state.page.replace(' ', '-')}"):
    if _run:
        page_run(st.query_params["run"])
    else:
        {"Overview": page_overview, "Process invoice": page_process, "Review queue": page_review,
         "PO ledger": page_pos, "Rulebook": page_rules}[st.session_state.page]()
