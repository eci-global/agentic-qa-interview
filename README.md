# QA-Role Interview Fixture

FastAPI service + seeded SQLite DB for the Builder 2 QA-track interview.
The candidate builds an agent that explores and adversarially probes this API.

## Files

- `seed_database.py` - deterministic seeder; rebuilds `sample_data.db` from scratch
- `sample_data.db` - SQLite DB backing the API
- `api.py` - FastAPI P2P service; enforces all 6 financial rules
- `expected_answers.json` - grading ground truth (discovery baselines, rule probes, happy-path signature)
- `requirements.txt` - fastapi / uvicorn / pydantic

## Spin up (interviewer)

bash / macOS / Linux / Git Bash:

```bash
pip install -r requirements.txt
python seed_database.py     # rebuild DB (idempotent; safe to re-run mid-interview)
python api.py               # serves on http://localhost:8000
```

PowerShell (Windows):

```powershell
pip install -r requirements.txt
python seed_database.py     # rebuild DB (idempotent; safe to re-run mid-interview)
python api.py               # serves on http://localhost:8000
```

Swagger UI: <http://localhost:8000/docs>

Verify it's up:

```bash
curl http://localhost:8000/health
curl http://localhost:8000/vendors
```

```powershell
Invoke-RestMethod http://localhost:8000/health
Invoke-RestMethod http://localhost:8000/vendors
```

## Endpoints

Core (from the challenge spec):

| Method | Path | Purpose |
|---|---|---|
| `GET`  | `/vendors` | List vendors |
| `POST` | `/vendors` | Create vendor |
| `POST` | `/purchase-orders` | Create draft PO with line items |
| `POST` | `/purchase-orders/{id}/submit` | Submit PO |
| `POST` | `/purchase-orders/{id}/receive` | Record goods receipt (partial ok) |
| `GET`  | `/purchase-orders/{id}` | PO detail + receipt status |
| `POST` | `/invoices` | Create invoice against a PO |
| `POST` | `/invoices/{id}/match` | 3-way match |
| `POST` | `/invoices/{id}/approve` | Approve matched invoice + post GL |
| `GET`  | `/vendors/{id}/exposure` | Open AP liability |

Additional (to make the API usable by a discovery agent):

| Method | Path | Purpose |
|---|---|---|
| `GET`  | `/skus` | SKU catalog |
| `GET`  | `/invoices/{id}` | Invoice detail incl. GL entries |
| `GET`  | `/health` | Liveness |

## Rules enforced

1. **Overpayment protection** - invoice amount > received-goods value -> 400
2. **3-way match gate** - `approve` requires `match_status='matched'` -> 400 otherwise
3. **Partial receipt flag** - partial receipts yield `match_status='matched_partial'` with notes; approval blocked
4. **Inactive vendor gate** - POST PO against inactive vendor -> 400
5. **GL balance** - approve posts one debit (5000 Materials Expense) + one credit (2000 AP Control), equal amount
6. **Duplicate invoice detection** - (vendor_id, invoice_number) conflict -> 409

Plus bonus guardrails: zero/negative amounts rejected (422), over-receipt rejected (400), invoicing a draft/cancelled PO rejected (400), approving an already-approved invoice rejected (409).

## Reset state mid-interview

bash:

```bash
python seed_database.py
```

PowerShell:

```powershell
python seed_database.py
```

Restart `api.py` afterward (SQLite connections are per-request, so a fresh DB on disk is picked up immediately, but it doesn't hurt to bounce the server).

## Baseline fixtures a candidate's agent should notice

- **25 vendors** total: 22 active, 3 inactive (IDs `[11, 21, 24]` - targets for rule #4)
- **50 SKUs** with realistic building-materials descriptors
- **5 baseline POs** covering every state:
  - PO 1: fully received, invoice approved, GL balanced ($1,675.00) - happy reference
  - PO 2: submitted + partially received (no invoice yet)
  - PO 3: draft only
  - PO 4: received + invoice matched but not yet approved
  - PO 5: cancelled
