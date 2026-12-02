# InvoiceFlow: design, decisions and defence

## 1. The problem, as the AP clerk lives it

Hundreds of PDFs a month. For each one: open it, find the PO in a spreadsheet, check that the numbers agree, and decide. The expensive mistakes are not typos. They are the invoices that look fine on their own:

- the third invoice that pushes a PO over its value,
- the re-sent "reminder" that gets paid twice,
- the perfect-looking invoice with a new bank account.

So the process has to read messy documents, **remember** what has already been billed, and explain every decision to the person who owns the fix.

## 2. Process map

```mermaid
flowchart LR
  A[Invoice in<br/>PDF / scan / photo] --> B[1 Intake<br/>fingerprint, text layer?]
  B -->|text layer| C1[2 Extract<br/>text model]
  B -->|scan / photo| C2[2 Extract<br/>vision model]
  C1 --> D[3 Validate<br/>required fields, dates, arithmetic]
  C2 --> D
  D --> E[4 Vendor<br/>master, tax ID, bank, bill-to]
  E --> F[5 Duplicates<br/>file hash, canonical number, same amount]
  F --> G[6 PO match<br/>cited or inferred]
  G --> H[7 2-way match<br/>lines, prices, qty, running PO balance, tax]
  H --> I{8 Decision}
  I -->|all pass| J[APPROVED<br/>post to PO ledger, schedule payment]
  I -->|needs judgement| K[ON HOLD<br/>owner + next step + vendor email]
  I -->|fact-based failure| L[REJECTED<br/>reason + vendor email]
  K -->|reviewer approves with note| J
```

Every stage emits a live event. The UI shows each stage as it runs, with its checks, data and timing.

## 3. The one principle: AI reads, code decides

The LLM has exactly one job: **transcribe the document into a strict JSON schema**. It is told never to compute, infer or fill a missing value. Every judgement after that is deterministic Python.

| Why | What it buys |
|---|---|
| A payment decision must be explainable and repeatable | Same extracted fields + same ledger state = same decision, every time. Each outcome carries a reason code. The only non-deterministic step is the read, and that is verified (grounding, arithmetic) before any rule uses it. |
| LLMs are excellent at reading messy layouts and poor at guaranteeing arithmetic or policy | Each tool does what it is reliable at. |
| Auditors ask "why was this paid?" | The answer is a rule in the Rulebook, not "the model thought so". |

The model reports and the code derives. Because the model never fills a missing total, we always know whether the vendor actually stated an amount.

## 4. Every decision and its reason

### Architecture
| Decision | Reason |
|---|---|
| **A fixed pipeline, not an autonomous agent** | Live demos and payments both need predictability. An agent can take a different path on each run; a pipeline can't. The non-deterministic part is limited to one stage (reading). |
| **All 8 stages always run, with no early exit** (except when there is nothing to read) | The reviewer sees every issue at once, and the vendor gets one complete request instead of three emails. |
| **Every invoice ends in a decision** | Errors become a HOLD with the reason (`SYSTEM_ERROR`, `EXTRACTION_FAILED`, `NOT_AN_INVOICE`). Nothing is silently dropped. |
| **Single worker, first-in-first-out queue** | Invoices against the same PO must be checked in arrival order against an up-to-date ledger. One writer means no race conditions on the ledger. |
| **SQLite** | One process and one writer. Zero setup to demo, and the whole audit trail can be queried with SQL. |
| **Every stage is written to an event table as it completes; the live view reads that table** | Opening a finished run and watching a live one render identically. A refresh mid-run loses nothing, and the event table is the audit trail. |
| **Streamlit UI on a shared engine; the HTTP API stays** | Streamlit Community Cloud gives a free public link straight from GitHub with the key held as a secret. The engine (`app/`) knows nothing about the UI: `service.py` holds the intake and review rules, so the Streamlit app and the HTTP API cannot drift apart. The API is the integration surface for email ingest or an ERP. |

### Reading the invoice
| Decision | Reason |
|---|---|
| **Two routes.** Text-layer PDFs go to a text model (`gpt-oss-120b`); scans and photos go to a vision model (`qwen3.8-27b`). | A text layer has exact characters, so sending pixels would only add cost and the chance of misreading. A scan has no characters, so it needs vision. |
| **Fallback chain:** text model → second text model (`gpt-oss-20b`) → vision model → cached extraction of the identical file | On Groq, each model has its own rate budget, so the backup is a real second lane. Every fallback is labelled in the trace. |
| **On a rate limit (429), switch to the backup if the wait is over 3 seconds** | Faster than waiting, and it keeps runs moving during a live demo. |
| **Strict JSON schema, temperature 0, fixed seed** | The output always has the expected structure, and repeat runs are stable: the full 15-document suite gives the same decisions on repeated passes. |
| **Grounding check:** invoice number, PO, tax ID, bank details and total must appear verbatim in the PDF text layer | Catches any model misread or hallucination on text PDFs (`IDENTIFIER_NOT_IN_TEXT` → hold). |
| **Confidence comes from verification, not from the model's opinion of itself** | Self-reported LLM confidence is not reliable. Re-multiplying lines, re-adding totals and grounding are. |
| **Scan-aware tax-ID check** | A text layer holds exact characters (and the grounding check catches a mis-transcription), while vision misreads single characters. One digit off on an image route is a read error (non-blocking warning). Any difference on a text PDF is held for Treasury. |

### Rules
| Decision | Reason |
|---|---|
| **Money in `Decimal`, never floats** | `0.1 + 0.2 ≠ 0.3` is not acceptable in AP. |
| **Compare the PO against net (pre-tax) amounts; validate tax separately at the NYC rate on taxable PO lines** | POs are raised net of tax. Mixing the two hides both price creep and tax errors. Tax-inclusive invoices are converted to net first. |
| **Canonical invoice numbers** (`INV-010482`, `Invoice # 10482` and `inv 10482` all become `10482`) | Re-sent invoices change formatting. Canonicalising turns a disguised duplicate into an exact one. |
| **A repeat amount alone is not a duplicate; timing and the PO decide.** Same vendor + same total + same PO under a different number is held only if the invoices are under 20 days apart. Further apart is logged as recurring billing and passes. If the two cite different POs, they are never compared. | Monthly contracts, retainers and subscriptions repeat the same amount by design, so a plain same-amount rule would hold them every month. A re-sent invoice arrives days later; a monthly bill does not. The PO ledger still catches over-billing on the contract. (An earlier version held same-amount invoices within 60 days; testing against a monthly janitorial contract showed that was wrong.) |
| **A duplicate is checked against approved and on-hold invoices, not rejected ones** | A rejected invoice can legitimately be resubmitted after correction. |
| **Vendor identity is resolved by tax ID first, name second** | Names get abbreviated and misspelt. Tax IDs don't. |
| **Bank details are compared with the vendor master. A mismatch is held for Treasury and no vendor email is drafted.** | This is payment-diversion fraud. Replying to the fraudster's email defeats the check, so Treasury calls the number on file. |
| **Inferred POs are only suggested; a person confirms with one click** | Paying against a PO the vendor didn't cite is a control failure even when the match is obvious. The score, its components and the runner-up are shown. |
| **Inference requires score ≥ 0.75 and a margin of ≥ 0.15 over the runner-up** | If two POs fit similarly, the match is ambiguous, and no suggestion is better than a confident wrong one. |
| **Running PO ledger (quantity and amount)** | Split invoices are the over-billing that only memory catches. |
| **Tolerance = smaller of 1% or $50** | A percentage alone lets a $1M PO absorb a $10k overrun. |
| **Reject only on facts** (confirmed duplicate, unknown or blocked vendor, unreadable file); **hold on anything needing judgement** | A false reject costs a vendor relationship. A false hold costs one click. |
| **Holds are routed to the person who can fix them:** Treasury (bank), the buyer (price, quantity, PO overrun), AP (inferred PO, possible duplicate), the vendor (missing data) | Routing is part of the decision. "On hold" without an owner just moves the problem. |
| **Overriding a hold requires a reviewer name and a note** | Every override is in the audit trail with a reason. |
| **Vendor emails are templates filled from the reason codes, not LLM-written** | Anything sent to a vendor about money must say exactly what the rule found, nothing more. |

## 5. Edge cases (built, tested, demo-ready)

| # | Scenario | Why it's realistic | What the process does |
|---|---|---|---|
| 1 | **Split PO, quietly over-billed** (`02`→`03`→`04`) | Consulting billed monthly against a 240-hour PO. 96 + 88 + 72 = 256 hours. Each invoice alone is fine. | Approves the first two, posting to the ledger. Holds the third (`QTY_EXCEEDS_PO`, `PO_AMOUNT_EXCEEDED`: 16 hours / $2,400 over) and routes it to the buyer with "change order or credit note". |
| 2 | **Disguised duplicate** (`05`) | The vendor re-sends invoice #1 as a scanned "payment reminder" with a new date and the number reformatted. Different file, different hash. | Reads the scan by vision, canonicalises `10482` = `INV-010482`, and rejects (`DUPLICATE_INVOICE`) with evidence: same vendor, amount and PO, plus a link to the original. The ledger independently shows PO-4501 is already fully billed. |
| 3 | **Scan, no PO, tax baked into the price** (`06`) | Small vendor, crooked scan, "price includes NY sales tax". | Vision read; strips the tax to net ($4,572.75 → $4,200.00); ranks the vendor's two open POs and suggests PO-4507 (0.85 vs 0.05). Holds for one-click confirmation. On approval, it posts to the ledger (11/12 months billed). |
| 4 | **Perfect invoice, new bank account** (`07`) | Business email compromise: everything matches to the cent, but the bank account is new. | Holds for Treasury (`BANK_DETAILS_CHANGED`), quotes the invoice's own "our banking details have changed" note, says to call the number on file, and drafts **no** email. |

Extra coverage: unit price +6.1% (held for the buyer), missing invoice number (held, vendor email drafted), unknown vendor plus non-existent PO (rejected, sent to onboarding).

Recurring versus re-sent (the same-amount rule): Greenleaf's monthly janitorial invoice repeats the same amount and PO 30 days after the last one, and is approved with a "recurring billing" note. Meridian's September invoice re-sent 5 days later as `MCG-2026-0931R` is held as a suspected duplicate, even though the exact-duplicate check cannot see it (different number).

Robustness: a phone photo of an invoice (caught as a duplicate across formats), a non-invoice document (`NOT_AN_INVOICE`), and a corrupt file (`FILE_UNREADABLE`).

## 6. Assumptions (the brief's ambiguity, resolved)

- One buyer entity (Hollis & Reed Manufacturing, NYC), USD, sales tax 8.875% on goods and taxable services, and 0% on professional services.
- **2-way match** (invoice ↔ PO). The brief describes PO matching; goods receipts are not in scope.
- POs are net of tax. The vendor master and POs arrive as CSV exports from the ERP (`data/`).
- One invoice per file. The first 3 pages are read.
- Payment due date: the printed due date if present, otherwise invoice date + the vendor's terms on file.
- US date format for ambiguous dates such as 03/04/2026.

## 7. Known limitations, and what I'd do next

| Limitation | Impact today | Next step |
|---|---|---|
| Groq on-demand tier: about 8k tokens/min per model | About 5 invoices/min. The fallback chain keeps runs moving. | Paid tier or batch API, and parallel workers with per-PO locking. |
| 2-way match only | Can't confirm goods were received | Add goods-receipt data and a 3-way match (quantity received ≥ quantity billed). |
| Line matching is lexical (token overlap + synonym list) | Unusual wording can fail to pair a line. That fails safe: `LINE_NOT_ON_PO` hold. | Embeddings for descriptions, plus vendor SKU mapping learned from reviewer confirmations. |
| Scans can't be grounded against text | A vision misread could slip into a field | Already mitigated by arithmetic reconciliation, duplicate canonicalisation and the scan-aware tax-ID rule. Next: dual-read scans with two models and compare. |
| Single currency and tax rate | Foreign or multi-state vendors are held (`CURRENCY_MISMATCH` / `TAX_MISMATCH`) | Tax rate by ship-to jurisdiction; FX table. |
| No partial approval | A reviewer can't approve 56 of 72 hours | Line-level approve/short-pay with an automatic credit-note request. |
| No credit notes or negative invoices | They would be held | Add a document type and netting against open invoices. |
| Intake is upload/API | No mailbox watcher | An IMAP / Microsoft Graph adapter feeding the same queue (intake is one function). |
| Reviewer identity is free text | Fine for a demo, not for SOX | SSO and role-based review limits (for example, a buyer can approve variances up to $X). |
| The 20-day recurring gap is a fixed threshold | A vendor that bills the same amount weekly would be held for one click until the threshold is tuned (it is one setting in the Rulebook) | Learn each vendor's billing rhythm from its approved history and flag only invoices that arrive much earlier than that rhythm. |
| SQLite, single process | Fine for hundreds per month | Postgres + a job queue at volume. |

## 8. Demo runbook

**Before the call:** open https://veersinghzamp.streamlit.app a minute early (free apps sleep when idle), click **Reset demo data** in the sidebar, and keep the **Process invoice** page open.

**5-minute video script**
1. *(0:00)* "AP gets hundreds of invoices. The expensive mistakes are the ones that look fine. AI reads, code decides." Show the **Rulebook** for 10 seconds.
2. *(0:30)* Run `01` (happy path). Narrate the stages as they light up: text route, grounding ✓, arithmetic ✓, vendor by tax ID, no duplicate, line-by-line match. **Approved straight through**, with the next step: pay on the due date to the account on file.
3. *(1:30)* Run `02`, `03`, then `04`. On 04, open **2-way match**: "72 hours is normal. But the ledger remembers 184 already billed. 256 of 240." Show the balance bar and owner Priya (Buyer).
4. *(2:45)* Run `05`: "a scanned reminder, different number format, different date. A tired person pays this." Rejected, with "both → 10482" and a link to the original.
5. *(3:30)* Run `07`: "Perfect invoice. That's the point." Show the bank table in red, "call the number on file", and that no email was drafted.
6. *(4:15)* Run `06`: scan, no PO, tax-inclusive. Show the candidate table and click **Confirm PO-4507 & approve** with a note. Open **PO ledger**: 11/12.
7. *(4:45)* Overview: straight-through rate, review queue with owners. Done.

**Live interview:** same order, after **Reset demo data** (running the same file twice is rejected as an identical duplicate, by design). If Groq is slow, the trace shows the backup model taking over; point at it as a feature. If Groq is down, the demo invoices still run from a stored, verified reading of each exact file, labelled "cache" in the Extract stage (`scripts/test_offline.py` proves this with an invalid key).

The demo data lives on the app server. The free Streamlit app resets it whenever it restarts or wakes from sleep, which is harmless: the vendor master and POs reload from `data/`.

## 9. Questions you'll likely get

- **"Why not let the LLM decide?"** Because then "why was this paid?" has no auditable answer, and the same invoice could be decided differently tomorrow. The model is used where it's strongest: reading messy layouts.
- **"How do you know the extraction is right?"** On text PDFs, every identifier and the total must appear verbatim in the text layer. On every invoice, lines × quantity, the subtotal, tax and total must reconcile to the cent. Anything that fails is held, not paid.
- **"What if the model hallucinates a PO number?"** It must exist, belong to this vendor and be open. On text PDFs it must also appear in the document text. Otherwise the invoice is held.
- **"Why hold the inferred PO instead of auto-approving at 0.85?"** Control design. The vendor didn't cite it, so a person confirms it. It costs one click, and the system has already done the 5 minutes of searching.
- **"Why is the price-variance invoice also over the PO amount?"** Same root cause, two independent checks. The headline is the root cause (unit price), ranked by rule priority.
- **"What happens at 10,000 invoices a month?"** Paid model tier, parallel workers with per-PO locks, Postgres, a mailbox adapter. The rules take milliseconds per invoice (the LLM read is the only slow step); at that volume the duplicate lookup becomes an indexed query instead of a scan of the vendor's history.
- **"What if I upload one of my own invoices?"** The read will work (open the Extract stage to see the fields), and the decision will most likely be **rejected: vendor not onboarded**, because your vendor is not in this company's vendor master. That is the correct AP control, not a failure: unonboarded vendors are never paid.
- **"Your test invoices are synthetic."** The brief says to create them. They cover 5 vendor layouts, text PDFs, two degraded scans and a phone photo, and every one is built to exercise a specific rule. The robustness set adds a non-invoice and a corrupt file.
- **"How do you know it works?"** Three test scripts: `run_scenarios.py` (15 documents through the real pipeline with real LLM calls, decisions and reason codes asserted), `test_duplicates.py` (14 cases of the same-amount rule, no LLM), `test_offline.py` (all 10 demo invoices with the LLM unreachable).
- **"What would you build next?"** 3-way match with goods receipts, partial approval and credit notes, and learning vendor-specific line mappings from reviewer confirmations.
