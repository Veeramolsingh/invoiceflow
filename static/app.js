/* InvoiceFlow UI: plain JS, no build step. Hash routes:
   #/  overview · #/process · #/run/:id · #/review · #/pos · #/rules */
"use strict";

const view = document.getElementById("view");
let cleanup = [];                       // teardown fns for the current page (EventSource, timers)
const STAGES = [
  ["intake", "Intake"], ["extract", "Extract"], ["validate", "Validate"], ["vendor", "Vendor"],
  ["duplicate", "Duplicates"], ["po", "PO match"], ["match", "2-way match"], ["decide", "Decision"],
];

// ---------------------------------------------------------------- helpers
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const money = (v) => (v === null || v === undefined || v === "" ? "—" : Number(v).toLocaleString("en-US", { style: "currency", currency: "USD" }));
const qty = (v) => (v === null || v === undefined ? "—" : Number(v).toLocaleString("en-US", { maximumFractionDigits: 2 }));
const pct = (v) => (v === null || v === undefined ? "—" : `${Number(v) > 0 ? "+" : ""}${Number(v).toFixed(2)}%`);
const dt = (iso) => (iso ? new Date(iso).toLocaleString("en-US", { month: "short", day: "numeric", hour: "numeric", minute: "2-digit", second: "2-digit" }) : "—");
const dtShort = (iso) => (iso ? new Date(iso).toLocaleString("en-US", { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" }) : "—");
const day = (s) => (s ? new Date(s + "T00:00:00").toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" }) : "—");
const secs = (ms) => (ms === null || ms === undefined ? "—" : ms < 1000 ? `${ms} ms` : `${(ms / 1000).toFixed(1)} s`);

async function api(path, opts = {}) {
  const r = await fetch(path, opts);
  const body = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(body.detail || `HTTP ${r.status}`);
  return body;
}
function toast(msg) {
  const t = document.getElementById("toast");
  t.textContent = msg; t.classList.add("show");
  clearTimeout(t._h); t._h = setTimeout(() => t.classList.remove("show"), 2600);
}
const DEC = { APPROVED: ["Approved", "ok"], ON_HOLD: ["On hold", "hold"], REJECTED: ["Rejected", "rej"] };
function statusPill(r) {
  if (r.status && r.status !== "done") return `<span class="pill info run">${r.status === "queued" ? "Queued" : "Running"}</span>`;
  if (r.review_status === "approved") return `<span class="pill ok">Approved · reviewer</span>`;
  if (r.review_status === "rejected") return `<span class="pill rej">Rejected · reviewer</span>`;
  const [label, cls] = DEC[r.decision] || ["—", "neutral"];
  return `<span class="pill ${cls}">${label}</span>`;
}
const ICON = { pass: "✓", info: "✓", warn: "!", hold: "!", reject: "✕", skipped: "–", running: "", pending: "" };
const CHECK_ICON = { pass: "✓", info: "i", warn: "!", hold: "!", reject: "✕" };

// ---------------------------------------------------------------- router
const routes = [
  [/^#?\/?$/, overview, "overview"],
  [/^#\/process$/, processPage, "process"],
  [/^#\/run\/(\w+)$/, runPage, null],
  [/^#\/review$/, reviewPage, "review"],
  [/^#\/pos$/, posPage, "pos"],
  [/^#\/rules$/, rulesPage, "rules"],
];
async function route() {
  cleanup.forEach((f) => f()); cleanup = [];
  const h = location.hash || "#/";
  for (const [re, fn, nav] of routes) {
    const m = h.match(re);
    if (m) {
      document.querySelectorAll("nav a").forEach((a) => a.classList.toggle("active", a.dataset.nav === nav));
      view.innerHTML = `<div class="empty"><span class="spinner" style="display:inline-block;vertical-align:middle;margin-right:8px"></span>Loading…</div>`;
      try { await fn(...m.slice(1)); } catch (e) { view.innerHTML = `<div class="card empty">Something went wrong: ${esc(e.message)}</div>`; }
      view.focus({ preventScroll: true });
      return;
    }
  }
  location.hash = "#/";
}
window.addEventListener("hashchange", route);

async function refreshChrome() {
  try {
    const [h, s] = await Promise.all([api("/api/health"), api("/api/stats")]);
    const sys = document.getElementById("sys-status");
    sys.className = "sys " + (h.llm_configured ? "ok" : "bad");
    sys.innerHTML = `<span class="dot"></span><span>${h.llm_configured ? "Groq connected" : "No API key"}<br><span class="mono" style="font-size:11px">${esc(h.text_model)}<br>${esc(h.vision_model)}</span></span>`;
    const b = document.getElementById("nav-review-count");
    b.hidden = !s.pending_review; b.textContent = s.pending_review;
  } catch { /* server restarting */ }
}
document.getElementById("btn-reset").addEventListener("click", async () => {
  if (!confirm("Reset demo data? All runs are deleted and the PO ledger returns to its starting state.")) return;
  try { await api("/api/reset", { method: "POST" }); toast("Demo data reset"); refreshChrome(); route(); }
  catch (e) { toast(e.message); }
});

// ---------------------------------------------------------------- overview
async function overview() {
  view.innerHTML = `
    <div class="page-head"><div><h1>Overview</h1><p>Hollis &amp; Reed Manufacturing · accounts payable, invoice to decision</p></div>
      <a class="btn btn-primary" href="#/process">Process an invoice</a></div>
    <div class="grid-kpi" id="kpis"></div>
    <div class="card"><div class="card-head"><h2>All runs</h2><span class="muted" id="runs-meta"></span></div>
      <div class="tbl-wrap" id="runs"></div></div>`;
  const load = async () => {
    const [s, runs] = await Promise.all([api("/api/stats"), api("/api/runs")]);
    const k = [
      ["Invoices processed", s.processed, s.in_flight ? `${s.in_flight} in flight` : "all runs"],
      ["Straight-through", s.processed ? `${s.straight_through_pct}%` : "—", `${s.auto_approved} approved with no human touch`],
      ["Awaiting review", s.pending_review, "on hold, owner assigned"],
      ["Rejected", s.by_status.REJECTED || 0, "duplicates, unknown vendors"],
      ["Value approved", money(s.value_approved), "incl. reviewer approvals"],
      ["Median time", secs(s.median_ms), "per invoice, end to end"],
    ];
    document.getElementById("kpis").innerHTML = k.map(([l, v, sub]) =>
      `<div class="card kpi"><div class="label">${l}</div><div class="value">${v}</div><div class="sub">${sub}</div></div>`).join("");
    document.getElementById("runs-meta").textContent = runs.length ? `${runs.length} run${runs.length > 1 ? "s" : ""}` : "";
    document.getElementById("runs").innerHTML = runs.length ? `
      <table><thead><tr><th>#</th><th>Received</th><th>Invoice</th><th>Vendor</th><th>PO</th><th class="num">Total</th><th>Status</th><th>Reason / next step</th><th class="num">Time</th></tr></thead>
      <tbody>${runs.map((r) => `
        <tr class="click" data-id="${r.id}">
          <td class="mono">${r.seq}</td>
          <td class="nowrap">${dtShort(r.created_at)}<div class="cell-sub">${esc(r.source)}</div></td>
          <td>${esc(r.invoice_number || (r.status === "done" ? "(no number)" : "…"))}<div class="cell-sub">${esc(r.file_name)}</div></td>
          <td>${esc(r.vendor_name || "—")}</td>
          <td class="mono">${esc(r.po_number || "—")}</td>
          <td class="num">${money(r.total_amount)}</td>
          <td>${statusPill(r)}</td>
          <td style="max-width:340px">${esc(r.headline || "")}${r.owner && !r.review_status ? `<div class="cell-sub">Owner: ${esc(r.owner)}</div>` : ""}</td>
          <td class="num muted">${secs(r.duration_ms)}</td></tr>`).join("")}</tbody></table>`
      : `<div class="empty">No invoices yet. <a href="#/process">Process one</a> or run the demo set.</div>`;
    view.querySelectorAll("tr[data-id]").forEach((tr) => tr.addEventListener("click", () => (location.hash = `#/run/${tr.dataset.id}`)));
    refreshChrome();
    return s.in_flight;
  };
  await load();
  const t = setInterval(load, 2000);
  cleanup.push(() => clearInterval(t));
}

// ---------------------------------------------------------------- process
async function processPage() {
  const samples = await api("/api/samples");
  view.innerHTML = `
    <div class="page-head"><div><h1>Process an invoice</h1><p>Drop a vendor invoice (PDF or image). The run opens live: every stage, every check, every reason.</p></div></div>
    <label class="drop" id="drop">
      <input type="file" id="file" accept=".pdf,.png,.jpg,.jpeg,.webp,.tif,.tiff" hidden>
      <div><b>Drop an invoice here</b> or click to choose a file</div>
      <div class="muted" style="margin-top:4px">PDF with a text layer, scanned PDF, or a photo · up to 15 MB</div>
    </label>
    <div class="page-head" style="margin:28px 0 12px"><div><h2>Demo invoices</h2><p>Ten invoices across five vendor layouts. Run them in order: the split-PO and duplicate cases depend on earlier invoices.</p></div>
      <button class="btn" id="run-all">Run all 10 in order</button></div>
    <div class="samples">${samples.map((s, i) => `
      <div class="card sample">
        <div class="row" style="justify-content:space-between"><span class="n">${esc(s.file)}</span>
          <span class="row" style="gap:4px"><span class="tag ${s.kind}">${s.kind === "happy" ? "happy path" : s.kind}</span>${s.scanned ? '<span class="tag scan">scan</span>' : ""}</span></div>
        <div class="t">${esc(s.title)}</div>
        <div class="story">${esc(s.story)}</div>
        <div class="foot"><span class="muted" style="font-size:12px">Designed outcome: ${statusPill({ status: "done", decision: s.expect })}</span>
          <span class="row" style="gap:6px"><a class="btn btn-sm btn-ghost" href="/api/samples/${encodeURIComponent(s.file)}/file" target="_blank" rel="noopener">View PDF</a>
          <button class="btn btn-sm btn-primary" data-run="${esc(s.file)}">Run</button></span></div>
      </div>`).join("")}</div>`;
  const drop = document.getElementById("drop"), input = document.getElementById("file");
  const send = async (file) => {
    const fd = new FormData(); fd.append("file", file);
    try { const r = await api("/api/runs", { method: "POST", body: fd }); location.hash = `#/run/${r.id}`; }
    catch (e) { toast(e.message); }
  };
  input.addEventListener("change", () => input.files[0] && send(input.files[0]));
  ["dragenter", "dragover"].forEach((ev) => drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.add("over"); }));
  ["dragleave", "drop"].forEach((ev) => drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.remove("over"); }));
  drop.addEventListener("drop", (e) => e.dataTransfer.files[0] && send(e.dataTransfer.files[0]));
  view.querySelectorAll("[data-run]").forEach((b) => b.addEventListener("click", async () => {
    b.disabled = true;
    try { const r = await api(`/api/samples/${encodeURIComponent(b.dataset.run)}/run`, { method: "POST" }); location.hash = `#/run/${r.id}`; }
    catch (e) { toast(e.message); b.disabled = false; }
  }));
  document.getElementById("run-all").addEventListener("click", async (e) => {
    e.target.disabled = true;
    try { await api("/api/samples/run-all", { method: "POST" }); toast("10 invoices queued; watch them land"); location.hash = "#/"; }
    catch (err) { toast(err.message); e.target.disabled = false; }
  });
}

// ---------------------------------------------------------------- run (live)
async function runPage(id) {
  const run = await api(`/api/runs/${id}`);
  view.innerHTML = `
    <div class="page-head"><div><a href="#/" class="muted">← Overview</a>
      <h1 style="margin-top:6px">Run #${run.seq} · ${esc(run.file_name)}</h1>
      <p id="run-sub">Received ${dt(run.created_at)} · ${esc(run.source)}</p></div>
      <div id="run-pill">${statusPill(run)}</div></div>
    <div id="decision"></div>
    <div class="run-grid">
      <div class="timeline" id="timeline">${STAGES.map(([k, l]) => `
        <div class="stage st-pending" id="stage-${k}">
          <div class="stage-rail"><div class="stage-icon"></div></div>
          <div class="card stage-card"><div class="stage-top"><span class="t">${l}</span><span class="s">Waiting</span><span class="ms"></span><span class="chev">›</span></div>
          <div class="stage-body"></div></div></div>`).join("")}</div>
      <div class="doc-panel card"><div class="card-head"><h2>Document</h2><a href="/api/runs/${id}/file" target="_blank" rel="noopener">Open original ↗</a></div>
        <img id="doc-img" alt="Invoice page 1" src="/api/runs/${id}/page/0"></div>
    </div>`;
  document.getElementById("decision").innerHTML = run.status === "done" ? "" :
    `<div class="card decision pending"><div class="running-banner"><span class="spinner"></span><div><b>Processing…</b><div class="muted">Stages appear as they finish. Reading the document is the only slow step.</div></div></div></div>`;
  view.querySelectorAll(".stage-top").forEach((top) => top.addEventListener("click", () => {
    const st = top.closest(".stage");
    if (!st.classList.contains("st-pending")) st.classList.toggle("open");
  }));

  const es = new EventSource(`/api/runs/${id}/events`);
  cleanup.push(() => es.close());
  es.onmessage = (m) => applyEvent(JSON.parse(m.data));
  es.addEventListener("end", async () => {
    es.close();
    const fresh = await api(`/api/runs/${id}`);
    document.getElementById("run-pill").innerHTML = statusPill(fresh);
    document.getElementById("run-sub").textContent = `Received ${dt(fresh.created_at)} · ${fresh.source} · finished in ${secs(fresh.duration_ms)}`;
    renderDecision(fresh);
    refreshChrome();
  });
  es.onerror = () => { /* the browser retries automatically; server replays from the start */ };
}

function applyEvent(ev) {
  const el = document.getElementById(`stage-${ev.stage}`);
  if (!el) return;                         // e.g. "review" / "error" events
  const p = ev.payload || {};
  el.className = `stage st-${ev.status}`;
  el.querySelector(".stage-icon").textContent = ICON[ev.status] ?? "";
  const s = el.querySelector(".s"), ms = el.querySelector(".ms");
  if (ev.status === "running") { s.textContent = p.description || "Running…"; ms.textContent = ""; return; }
  s.textContent = p.summary || "";
  ms.textContent = p.ms !== undefined ? secs(p.ms) : "";
  if (ev.stage === "decide") { el.querySelector(".stage-body").innerHTML = `<div class="muted" style="padding-top:12px">${esc(p.data?.explanation || "")}</div>`; return; }
  el.querySelector(".stage-body").innerHTML = renderChecks(p.checks || []) + (STAGE_DETAIL[ev.stage]?.(p.data || {}) || "");
  if (["hold", "reject", "warn"].includes(ev.status)) el.classList.add("open");
}

function renderChecks(checks) {
  if (!checks.length) return "";
  return `<ul class="checks">${checks.map((c) => `
    <li class="check ${c.status}"><span class="ci">${CHECK_ICON[c.status] || "•"}</span><div>
      <div class="ct">${esc(c.title)}</div>${c.detail ? `<div class="cd">${esc(c.detail)}</div>` : ""}
      <div class="cm"><span class="code">${esc(c.code)}</span>${c.owner && ["hold", "reject"].includes(c.status) ? `<span>Owner: ${esc(c.owner)}</span>` : ""}
      ${c.duplicate_of ? `<a href="#/run/${esc(c.duplicate_of)}">Open original run →</a>` : ""}</div></div></li>`).join("")}</ul>`;
}

const kv = (pairs) => `<dl class="kv">${pairs.filter(Boolean).map(([k, v]) => `<dt>${k}</dt><dd>${v}</dd>`).join("")}</dl>`;
const GR = { verified: "✓ in text layer", vision: "read from image", not_printed: "not printed", not_in_text: "✕ not in text", read: "read" };

const STAGE_DETAIL = {
  intake: (d) => kv([["File", esc(d.file)], ["Size", d.bytes ? `${(d.bytes / 1024).toFixed(0)} KB` : "—"], ["Pages", d.pages ?? "—"],
    ["Text layer", d.has_text_layer ? "Yes" : "No (scan or photo)"], ["Route", esc(d.route)], ["SHA-256", `<span class="mono">${esc((d.sha256 || "").slice(0, 24))}…</span>`]]),
  extract: (d) => {
    if (!d.meta) return "";
    const m = d.meta;
    const fields = (d.fields || []).filter((f) => f.state !== "not_printed" || ["invoice_number", "po_number", "total", "invoice_date"].includes(f.key));
    return kv([["Model", `<span class="mono">${esc(m.model)}</span>`], ["Route", esc(m.route)], ["Latency", secs(m.latency_ms)],
      ["Tokens", m.prompt_tokens ? `${m.prompt_tokens} in · ${m.completion_tokens} out` : "—"],
      m.fallback_reason ? ["Fallback", `<span class="bad">Primary model unavailable:</span> ${esc(m.fallback_reason.join("; "))}`] : null,
      m.rate_limit_wait_s ? ["Rate-limit wait", `${m.rate_limit_wait_s} s`] : null,
      m.source === "cache" ? ["Source", `<span class="bad">Cached extraction (${esc(m.cached_at)})</span>`] : null])
      + `<div class="sub-h">Fields</div><table class="mini"><tbody>${fields.map((f) => `
        <tr><td class="muted" style="width:150px">${esc(f.label)}</td><td>${f.value === null || f.value === undefined ? '<span class="muted">—</span>' : esc(typeof f.value === "boolean" ? (f.value ? "yes" : "no") : f.value)}</td>
        <td style="width:120px;text-align:right"><span class="gr ${f.state}">${GR[f.state]}</span></td></tr>`).join("")}</tbody></table>`
      + `<div class="sub-h">Line items as printed</div><table class="mini"><thead><tr><th>Description</th><th class="num">Qty</th><th class="num">Unit</th><th class="num">Amount</th></tr></thead><tbody>
        ${(d.line_items || []).map((l) => `<tr><td>${esc(l.description)}</td><td class="num">${qty(l.quantity)}</td><td class="num">${money(l.unit_price)}</td><td class="num">${money(l.amount)}</td></tr>`).join("")}</tbody></table>`;
  },
  validate: (d) => (d.reconciliation ? `<div class="sub-h">Arithmetic, recomputed</div><table class="mini"><thead><tr><th>Check</th><th class="num">Computed</th><th class="num">Printed</th><th></th></tr></thead><tbody>
      ${d.reconciliation.map((r) => `<tr><td>${esc(r.check)}</td><td class="num">${money(r.computed)}</td><td class="num">${money(r.stated)}</td><td>${r.ok ? '<span class="good">✓</span>' : '<span class="bad">✕</span>'}</td></tr>`).join("")}</tbody></table>` : "")
    + kv([["Invoice number", esc(d.invoice_number || "—") + (d.canonical_number ? ` <span class="muted">→ canonical <span class="mono">${esc(d.canonical_number)}</span></span>` : "")],
      ["Invoice date", day(d.invoice_date)], ["Net / tax / total", `${money(d.net)} + ${money(d.tax)} = <b>${money(d.total)}</b>`],
      d.tax_inclusive ? ["Tax treatment", "Prices include tax: converted to net before matching"] : null,
      ...(d.notes || []).map((n) => ["Note", esc(n)])]),
  vendor: (d) => {
    const b = d.bank;
    return (d.vendor ? kv([["Vendor master", `${esc(d.vendor.legal_name)} <span class="mono muted">${esc(d.vendor.vendor_id)}</span>`], ["Tax ID", esc(d.vendor.tax_id)],
      ["Match method", esc(d.resolution?.method === "tax_id" ? "Tax ID (exact)" : `Name similarity ${d.resolution?.score}`)], ["Phone on file", esc(d.vendor.phone)]]) : "")
      + (b ? `<div class="sub-h">Remittance details</div><table class="mini"><thead><tr><th></th><th>Bank</th><th>Account</th><th>Routing</th></tr></thead><tbody>
        <tr><td class="muted">On invoice</td><td class="${b.match === false ? "bad" : ""}">${esc(b.invoice.bank || "—")}</td><td class="mono ${b.match === false ? "bad" : ""}">${esc(b.invoice.account)}</td><td class="mono ${b.match === false ? "bad" : ""}">${esc(b.invoice.routing || "—")}</td></tr>
        <tr><td class="muted">Vendor master</td><td>${esc(b.master.bank)}</td><td class="mono">${esc(b.master.account)}</td><td class="mono">${esc(b.master.routing)}</td></tr></tbody></table>` : "");
  },
  duplicate: (d) => kv([["Compared against", `${d.compared ?? 0} earlier invoice(s) from this vendor`],
    ["Canonical number", d.canonical_number ? `<span class="mono">${esc(d.canonical_number)}</span>` : "—"],
    ["Method", "File fingerprint · normalised invoice number · same amount close together under one PO"]]),
  po: (d) => {
    let h = kv([["Cited on invoice", d.cited ? `<span class="mono">${esc(d.cited)}</span>` : '<span class="muted">none</span>'],
      ["Match method", d.method ? (d.method === "cited" ? "Cited by vendor" : "Inferred from content: needs confirmation") : "—"]]);
    if (d.inference?.candidates?.length) {
      h += `<div class="sub-h">Candidate POs for this vendor</div><table class="mini"><thead><tr><th>PO</th><th class="num">Score</th><th class="num">Description fit</th><th class="num">Amount fit</th><th class="num">Remaining</th></tr></thead><tbody>
        ${d.inference.candidates.map((c, i) => `<tr><td class="mono">${esc(c.po_number)}${i === 0 && d.inference.suggested ? ' <span class="pill info">suggested</span>' : ""}</td><td class="num"><b>${c.score}</b></td><td class="num">${c.description_fit}</td><td class="num">${c.amount_fit}</td><td class="num">${money(c.remaining)}</td></tr>`).join("")}</tbody></table>`;
    }
    if (d.po) h += kv([["PO", `<span class="mono">${esc(d.po.po_number)}</span> · ${esc(d.po.status)} · buyer ${esc(d.po.buyer)}`],
      ["PO value", `${money(d.po.total)} · billed ${money(d.po.billed)} · remaining ${money(d.po.remaining)}`]]);
    return h;
  },
  match: (d) => {
    if (!d.lines) return "";
    const b = d.balance, total = Number(b.po_total), before = Number(b.billed_before), now = Number(b.this_invoice);
    const scale = Math.max(total, before + now) || 1;
    const within = Math.max(0, Math.min(now, total - before)), over = Math.max(0, before + now - total);
    return `<div class="sub-h">Line by line</div><div class="tbl-wrap"><table class="mini"><thead><tr><th>Invoice line → PO line</th><th class="num">Qty</th><th class="num">Ordered</th><th class="num">Billed before</th><th class="num">After</th><th class="num">Unit (net)</th><th class="num">PO unit</th><th class="num">Var.</th></tr></thead><tbody>
      ${d.lines.map((l) => `<tr><td>${esc(l.invoice_description)}<div class="cell-sub">${l.po_line_no ? `→ line ${l.po_line_no}: ${esc(l.po_description)} · match ${l.score}` : "→ no matching PO line"}</div>${(l.flags || []).map((f) => `<span class="flag">${esc(f)}</span>`).join("")}</td>
        <td class="num">${qty(l.qty)}</td><td class="num">${qty(l.qty_ordered)}</td><td class="num">${qty(l.qty_billed_before)}</td>
        <td class="num ${l.qty_after !== undefined && Number(l.qty_after) > Number(l.qty_ordered) ? "bad" : ""}">${qty(l.qty_after)}</td>
        <td class="num">${money(l.unit_net)}</td><td class="num">${money(l.unit_po)}</td>
        <td class="num ${Number(l.variance_pct) > 1 ? "bad" : ""}">${pct(l.variance_pct)}</td></tr>`).join("")}</tbody></table></div>
      <div class="sub-h">Running PO balance (${esc(d.po_number)})</div>
      <div class="bal"><div class="bal-bar">
        <div class="seg before" style="width:${(before / scale) * 100}%"></div>
        <div class="seg this" style="width:${(within / scale) * 100}%"></div>
        <div class="seg over" style="width:${(over / scale) * 100}%"></div>
        <div class="limit" style="left:${(total / scale) * 100}%" title="PO value"></div></div>
        <div class="bal-legend"><span><i style="background:#98a2b3"></i>Billed before ${money(before)}</span><span><i style="background:var(--accent)"></i>This invoice ${money(now)}</span>
        ${over > 0 ? `<span class="bad"><i style="background:#d92d20"></i>Over PO by ${money(over)}</span>` : ""}<span>▮ PO value ${money(total)} (tolerance ${money(b.tolerance)})</span></div></div>
      <div class="sub-h">Sales tax</div>${kv([["Charged", money(d.tax.charged)], ["Expected", `${money(d.tax.expected)} <span class="muted">(${d.tax.rate_pct}% of taxable ${money(d.tax.taxable_base)})</span>`], ["Result", d.tax.ok ? '<span class="good">✓ matches</span>' : '<span class="bad">✕ differs</span>']])}`;
  },
};

function renderDecision(run) {
  const r = run.result;
  const box = document.getElementById("decision");
  if (!r) { box.innerHTML = ""; return; }
  const reviewed = run.review_status;
  const cls = reviewed ? (reviewed === "approved" ? "ok" : "rej") : { APPROVED: "ok", ON_HOLD: "hold", REJECTED: "rej" }[r.decision];
  const big = reviewed ? `${reviewed === "approved" ? "Approved" : "Rejected"} by reviewer · was on hold for ${esc(r.owner)}`
    : `${{ APPROVED: "Approved · straight through", ON_HOLD: "On hold", REJECTED: "Rejected" }[r.decision]}${r.owner ? ` · ${esc(r.owner)}` : ""}`;
  const reasons = r.reasons || [];
  box.innerHTML = `
    <div class="card decision ${cls}">
      <div class="big">${big}</div>
      <h2>${esc(r.headline)}</h2>
      <p>${esc(r.explanation)}</p>
      <div class="next"><b>Next step</b><span>${esc(r.next_action)}</span></div>
      ${reasons.length > 1 ? `<ul class="reasons">${reasons.map((x) => `<li><span class="pill ${x.status === "reject" ? "rej" : "hold"}">${x.status === "reject" ? "reject" : "hold"}</span><span>${esc(x.title)}</span><span class="code">${esc(x.code)}</span></li>`).join("")}</ul>` : ""}
      ${r.vendor_email ? `<details class="email"><summary>Drafted email to vendor · ${esc(r.vendor_email.to)}</summary><pre><b>Subject: ${esc(r.vendor_email.subject)}</b>\n\n${esc(r.vendor_email.body)}</pre></details>` : ""}
      ${r.decision === "ON_HOLD" && !reviewed ? `
        <div class="review-box">
          <label class="field">Reviewer<input type="text" id="rv-name" placeholder="Your name" value="${esc(localStorage.getItem("reviewer") || "")}"></label>
          <label class="field">Note for the audit trail<input type="text" id="rv-note" placeholder="${r.po_method === "inferred" ? `e.g. Confirmed ${esc(r.po_number)} with facilities` : "Why are you overriding or rejecting?"}"></label>
          <div class="row"><button class="btn btn-ok" id="rv-approve">${r.po_method === "inferred" ? `Confirm ${esc(r.po_number)} & approve` : "Approve anyway"}</button><button class="btn btn-danger" id="rv-reject">Reject</button></div>
        </div><div class="err" id="rv-err"></div>` : ""}
      ${reviewed ? `<div class="next"><b>${reviewed === "approved" ? "Approved" : "Rejected"} by ${esc(run.reviewed_by)}</b><span>${esc(run.review_note || "")} <span class="muted">· ${dt(run.reviewed_at)}</span></span></div>` : ""}
    </div>`;
  const send = async (action) => {
    const name = document.getElementById("rv-name").value.trim(), note = document.getElementById("rv-note").value.trim();
    localStorage.setItem("reviewer", name);
    try {
      const fresh = await api(`/api/runs/${run.id}/review`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ action, reviewer: name, note }) });
      toast(action === "approve" ? "Approved and posted to the PO ledger" : "Rejected");
      document.getElementById("run-pill").innerHTML = statusPill(fresh);
      renderDecision(fresh); refreshChrome();
    } catch (e) { document.getElementById("rv-err").textContent = e.message; }
  };
  document.getElementById("rv-approve")?.addEventListener("click", () => send("approve"));
  document.getElementById("rv-reject")?.addEventListener("click", () => send("reject"));
}

// ---------------------------------------------------------------- review queue
async function reviewPage() {
  const runs = await api("/api/runs");
  const pending = runs.filter((r) => r.status === "done" && r.decision === "ON_HOLD" && !r.review_status);
  const done = runs.filter((r) => r.review_status);
  const row = (r) => `<tr class="click" data-id="${r.id}"><td class="mono">${r.seq}</td><td>${esc(r.vendor_name || "—")}<div class="cell-sub">${esc(r.invoice_number || "(no number)")}</div></td>
    <td class="num">${money(r.total_amount)}</td><td>${esc(r.headline)}</td><td>${esc(r.owner || "—")}</td><td>${statusPill(r)}</td></tr>`;
  view.innerHTML = `
    <div class="page-head"><div><h1>Review queue</h1><p>Only what needs a person. Each item already says why, and who owns it.</p></div></div>
    <div class="card"><div class="card-head"><h2>Waiting (${pending.length})</h2></div>
      ${pending.length ? `<table><thead><tr><th>#</th><th>Vendor / invoice</th><th class="num">Total</th><th>Why it's held</th><th>Owner</th><th>Status</th></tr></thead><tbody>${pending.map(row).join("")}</tbody></table>` : `<div class="empty">Nothing waiting. Every processed invoice is decided.</div>`}</div>
    ${done.length ? `<div class="card" style="margin-top:16px"><div class="card-head"><h2>Reviewed</h2></div><table><thead><tr><th>#</th><th>Vendor / invoice</th><th class="num">Total</th><th>Original reason</th><th>Owner</th><th>Outcome</th></tr></thead><tbody>${done.map(row).join("")}</tbody></table></div>` : ""}`;
  view.querySelectorAll("tr[data-id]").forEach((tr) => tr.addEventListener("click", () => (location.hash = `#/run/${tr.dataset.id}`)));
}

// ---------------------------------------------------------------- PO ledger
async function posPage() {
  const pos = await api("/api/pos");
  view.innerHTML = `
    <div class="page-head"><div><h1>PO ledger</h1><p>What each purchase order allows, what has been billed against it, and by which invoices. This is the memory that catches split-invoice over-billing.</p></div></div>
    <div class="card"><div class="tbl-wrap"><table><thead><tr><th>PO</th><th>Vendor</th><th>Buyer</th><th>Status</th><th class="num">Value</th><th class="num">Billed</th><th class="num">Remaining</th><th style="width:160px">Used</th><th>Invoices</th></tr></thead><tbody>
    ${pos.map((p) => {
      const used = Number(p.total) ? Math.min(100, (Number(p.billed) / Number(p.total)) * 100) : 0;
      return `<tr><td class="mono">${esc(p.po_number)}<div class="cell-sub">${day(p.po_date)}</div></td><td>${esc(p.vendor_name)}</td><td>${esc(p.buyer)}</td>
        <td><span class="pill ${p.status === "open" ? "info" : "neutral"}">${esc(p.status)}</span></td>
        <td class="num">${money(p.total)}</td><td class="num">${money(p.billed)}</td><td class="num">${money(p.remaining)}</td>
        <td><div class="po-bar"><span class="${used >= 99.9 ? "full" : ""}" style="width:${used}%"></span></div><div class="cell-sub">${used.toFixed(0)}% · ${p.lines.map((l) => `${qty(l.qty_billed)}/${qty(l.qty_ordered)}`).join(" · ")}</div></td>
        <td>${p.invoices.length ? p.invoices.map((i) => `<a href="#/run/${i.id}">#${i.seq} ${esc(i.invoice_number || "(no no.)")}</a> ${statusPill({ status: "done", decision: i.decision, review_status: i.review_status })}`).join("<br>") : '<span class="muted">—</span>'}</td></tr>`;
    }).join("")}</tbody></table></div></div>`;
}

// ---------------------------------------------------------------- rulebook
async function rulesPage() {
  const p = await api("/api/policy");
  const oc = { hold: "hold", reject: "rej" };
  view.innerHTML = `
    <div class="page-head"><div><h1>Rulebook</h1><p>Every rule the process applies, in plain language. The thresholds below are the exact values the code runs.</p></div></div>
    <div class="stack">
      <div class="card"><div class="card-head"><h2>How a decision is made</h2></div><div class="card-body">
        <p style="margin-top:0">The AI model only <b>reads</b> the invoice. It turns the PDF into fields. Everything after that is fixed rules: the same invoice data and the same ledger always give the same decision.</p>
        <ul style="margin:0;padding-left:18px;color:var(--text-2)">
          <li><b>Rejected</b> only on facts: a confirmed duplicate, a vendor we have never onboarded or have blocked, or a file that cannot be opened. Nothing fuzzy ever rejects.</li>
          <li><b>On hold</b> whenever anything needs judgement, routed to the person who can resolve it (Treasury, the buyer, AP, or the vendor).</li>
          <li><b>Approved</b> only when every check passes. Then it is posted to the PO and scheduled for payment to the account on file.</li>
          <li>All checks always run, so a reviewer sees every issue at once and the vendor gets one complete request.</li></ul>
        <div class="sub-h">Stages</div><ol style="margin:0;padding-left:18px;color:var(--text-2)">${p.stages.map((s) => `<li><b>${esc(s.label)}</b>: ${esc(s.description)}</li>`).join("")}</ol>
        <div class="sub-h">Models (Groq)</div><div class="muted">Text PDFs: <span class="mono">${esc(p.models.text)}</span> (backup <span class="mono">${esc(p.models.text_fallback)}</span>) · Scans and photos: <span class="mono">${esc(p.models.vision)}</span></div>
      </div></div>
      <div class="card"><div class="card-head"><h2>Thresholds</h2></div><table><thead><tr><th>Setting</th><th class="num">Value</th><th>Why</th></tr></thead><tbody>
        ${p.thresholds.map((t) => `<tr><td><b>${esc(t.label)}</b><div class="code">${esc(t.key)}</div></td><td class="num">${t.unit === "USD" ? money(t.value) : `${esc(t.value)} ${t.unit === "%" ? "%" : esc(t.unit)}`}</td><td class="muted">${esc(t.why)}</td></tr>`).join("")}</tbody></table></div>
      <div class="card"><div class="card-head"><h2>Rules (in priority order)</h2></div><table><thead><tr><th>Code</th><th>Stage</th><th>Outcome</th><th>Owner</th><th>Meaning</th></tr></thead><tbody>
        ${p.rules.map((r) => `<tr><td class="mono">${esc(r.code)}</td><td>${esc(r.stage)}</td><td><span class="pill ${oc[r.outcome]}">${esc(r.outcome)}</span></td><td>${esc(r.owner)}</td><td class="muted">${esc(r.meaning)}</td></tr>`).join("")}</tbody></table></div>
    </div>`;
}

refreshChrome();
setInterval(refreshChrome, 5000);
route();
