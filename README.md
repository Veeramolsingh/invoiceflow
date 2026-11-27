---
title: InvoiceFlow
emoji: 🧾
colorFrom: indigo
colorTo: green
sdk: docker
app_port: 7860
pinned: false
short_description: Vendor invoice to reasoned AP decision, live
---

# InvoiceFlow: vendor invoice → reasoned AP decision

PS-1 (Finance / AP). A PDF, scan or photo of a vendor invoice goes in. A decision comes out: **approved**, **on hold** (routed to the right owner) or **rejected**, with every check and reason visible in a live run view.

- **AI reads, code decides.** An LLM turns the document into fields. Deterministic rules make the decision, so it can be re-run and explained.
- **It remembers.** A running PO ledger catches split-invoice over-billing that no single invoice reveals.
- **It fails safe.** Misreads, outages and odd files become holds with a reason, never payments and never crashes.

See [DESIGN.md](DESIGN.md) for every design decision and its reason, the edge cases, the limitations and the demo script.

## Run it locally

```powershell
pip install -r requirements.txt
```
```powershell
copy .env.example .env   # then put your Groq key in .env
```
```powershell
python -m uvicorn app.main:app --port 8077
```

Open http://localhost:8077, go to **Process invoice**, and click **Run all 10 in order**. Or drop in any invoice PDF or image.

## Prove it behaves as designed

```powershell
python scripts/run_scenarios.py
```

This resets the data and runs all 13 test documents through the real pipeline, with real LLM calls: 10 demo invoices plus 3 robustness files (a phone photo, a non-invoice, a corrupt file). It checks every decision and reason code. Add `--repeat 3` to check that results are stable across runs.

To regenerate the demo invoices, run `python scripts/make_samples.py`.

## Deploy (one container)

The app is a single process with no build step: API, worker and UI together.

- **Hugging Face Spaces (Docker):** the YAML header at the top of this README is the Space config. Push the repo to a Docker Space and add `GROQ_API_KEY` as a secret.
- **Render / Railway / Fly.io:** deploy from the repo using the `Dockerfile`, and set the environment variable `GROQ_API_KEY`. The port comes from `$PORT`.
- **Docker anywhere:**
  ```powershell
  docker build -t invoiceflow .
  ```
  ```powershell
  docker run -p 7860:7860 -e GROQ_API_KEY=your-key invoiceflow
  ```

Free hosting tiers go to sleep. Open the link a minute before a demo to wake it.

## Layout

```
app/
  config.py      paths, models, the AP policy (every threshold, with its reason)
  extract.py     intake, text/vision routing, Groq calls, fallbacks, cache
  normalize.py   money, dates, invoice/PO number canonicalisation, similarity
  match.py       vendor resolution, PO inference, line pairing
  pipeline.py    the 8 stages, the rulebook, the decision, vendor emails
  db.py          SQLite: vendor master, POs, PO ledger, runs, events
  main.py        FastAPI: upload, live event stream (SSE), review, ledger, policy
static/          UI (plain HTML/CSS/JS)
data/            vendors.csv, purchase_orders.csv, samples/, robustness/
scripts/         make_samples.py, run_scenarios.py
```
