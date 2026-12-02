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
streamlit run streamlit_app.py
```

Open http://localhost:8501, go to **Process invoice**, and click **Run all 10 in order**. Or drop in any invoice PDF or image.

## Prove it behaves as designed

```powershell
python scripts/run_scenarios.py
```

This resets the data and runs all 15 test documents through the real pipeline, with real LLM calls: 10 demo invoices plus 5 robustness files (a phone photo, a non-invoice, a corrupt file, a recurring monthly bill that must pass, and a re-send under a new number that must be held). It checks every decision and reason code. Add `--repeat 3` to check that results are stable across runs.

`python scripts/test_duplicates.py` runs 14 fast unit tests of the same-amount rule (recurring bills versus re-sends) with no LLM calls.

`python scripts/test_offline.py` runs the 10 demo invoices with the LLM deliberately unreachable: each must reach its designed decision from the verified extraction shipped in `data/extraction_cache.json`.

The demo invoices were generated once by `scripts/make_samples.py`. Don't regenerate them: the offline extraction cache is keyed on their file hashes.

## Deploy (Streamlit Community Cloud, free)

Live: https://veersinghzamp.streamlit.app

1. Sign in at https://share.streamlit.io with GitHub and click **Create app**.
2. Repository `Veeramolsingh/invoiceflow`, branch `main`, main file `streamlit_app.py`.
3. **App URL:** `veersinghzamp`.
4. **Advanced settings:** Python 3.11, and paste this into **Secrets**:
   ```toml
   GROQ_API_KEY = "your-groq-key"
   ```
5. Deploy. The first build takes a few minutes.

The free tier puts an idle app to sleep. A visitor sees a "wake up" button and waits about 30 seconds, so open the link a minute before a demo.

The same engine also has an HTTP API (`uvicorn app.main:app`) with a `Dockerfile` for container hosts. That is the integration surface for an email-ingest job or an ERP to push invoices and read decisions.

## Layout

```
app/
  config.py      paths, models, the AP policy (every threshold, with its reason)
  extract.py     intake, text/vision routing, Groq calls, fallbacks, cache
  normalize.py   money, dates, invoice/PO number canonicalisation, similarity
  match.py       vendor resolution, PO inference, line pairing
  pipeline.py    the 8 stages, the rulebook, the decision, vendor emails
  db.py          SQLite: vendor master, POs, PO ledger, runs, events
  service.py     accept an invoice, review a hold, list samples (shared by both front ends)
  main.py        HTTP API (FastAPI): upload, event stream, review, ledger, policy
streamlit_app.py the hosted UI: overview, process, live run view, review queue, PO ledger, rulebook
static/          original web UI served by the HTTP API
data/            vendors.csv, purchase_orders.csv, samples/, robustness/
scripts/         make_samples.py, run_scenarios.py
```
