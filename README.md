# ContractIQ

Reviews a vendor contract against a seven-rule playbook, quotes the exact wording behind every finding, drafts
replacement language and leaves every decision to a person. There is nothing to
sign up for: upload a contract and start. Each visitor sees only their own contracts.

ContractIQ is AI-assisted. It is **not a substitute for qualified legal advice**.

Independent prototype for an internship assignment. Not affiliated with, or integrated into, any Zycus product.

## Start it

Needs Python 3.14, Node 26 and a Groq API key.

1. Copy `backend\.env.example` to `backend\.env` and set `GROQ_API_KEY`.
2. Double-click `start.bat`. The first start installs what is missing.
3. Open http://localhost:5173 and choose a contract or **Use the sample contract**.

Or start the two parts yourself, in two PowerShell windows, from this folder:

```powershell
# once
python -m venv .venv
.venv\Scripts\python -m pip install -r backend/requirements-dev.txt
cd frontend; npm ci; cd ..

# window 1: backend, http://localhost:8000 (API documentation at /docs)
cd backend
..\.venv\Scripts\python -m uvicorn app.main:create_app --factory --port 8000

# window 2: frontend, http://localhost:5173
cd frontend
npm run dev
```

On macOS or Linux, use `.venv/bin/python` in place of `.venv\Scripts\python`.

Reviews are kept in `backend/data/contractiq.db`, which Git ignores. A restart keeps them, and a review that was
cut off can be resumed. A guest's data is deleted after 24 hours
without use, 7 days at most, or when you delete it. Accounts are optional, at `/signin`; their contracts are kept for 30 days.

## What it does

1. Reads a PDF, Word or text file and shows the extracted text. Scanned PDFs are refused, because there is no OCR.
2. Splits it into terms, matches every quote to the contract, and judges each term against the playbook.
3. Has a second agent judge the same terms without seeing the first answer.
4. Drafts wording for each deviation and checks the draft.
5. Escalates whatever is uncertain or serious. You accept, edit or reject.
6. Produces a report to print, save as PDF or download for Word.

## Test it

From `backend`:

```powershell
..\.venv\Scripts\python -m pytest -n 4                       # free; no key needed
..\.venv\Scripts\python -m tests.evals.live_check --quick    # real Groq; one check per agent
..\.venv\Scripts\python -m tests.evals.live_check            # real Groq; one full review
..\.venv\Scripts\python -m tests.evals.live_check ..\samples\contracts\northwind_vendor_services_agreement.docx
..\.venv\Scripts\python -m tests.e2e.browser_check           # Chrome; first: pip install playwright, npm run build
..\.venv\Scripts\python -m tests.e2e.account_check           # Chrome; accounts, deleting, exported files
..\.venv\Scripts\python -m tests.e2e.guest_check             # Chrome; guests, isolation, expired sessions
```

Only `live_check` says anything about real model answers. The other tests use a scripted stand-in. Details: `docs/TESTING.md`.

## Groq limits

Groq publishes base limits of 10 requests and 8,000 tokens a minute, and 100 requests and 200,000 tokens a day, for
`openai/gpt-oss-120b`. Your account's limits page shows your own. The
sample needs about 7 requests, and a contract of 36,700 characters about 60. Tokens usually run out before requests do. The
app waits out per-minute limits, explains daily ones, and keeps finished steps so that a review can be resumed.

## Contents

- `backend/app/playbook/data/playbook_v1.json`: the seven rules
- `samples/contracts/`: the supplied Track B contract, without its answer key (not in Git)
- `backend/app/samples/`: a synthetic contract used by the sample button
- `docs/ARCHITECTURE.md`: how it works, what is verified, known limits
- `docs/DEMO.md`, `docs/PRESENTATION.md`: demo walkthrough and slide outline
- `docs/BUILD_LOG.md`: what broke and how it was fixed
- `docs/SECURITY.md`: guests, accounts, data handling and known gaps
- `docs/TESTING.md`: what each check proves, and what is not proven
- `docs/DEPLOYMENT.md`: Render and Vercel settings, checklist and rollback
