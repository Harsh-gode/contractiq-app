# ContractIQ

Reviews a vendor contract against a seven-rule playbook, quotes the exact wording behind every finding, drafts
replacement language and leaves every decision to a person. Reviews are held in memory only.

Independent prototype for an internship assignment. Not affiliated with, or integrated into, any Zycus product.

## Start it

Needs Python 3.14, Node 26 and a Groq API key.

1. Copy `.env.example` to `backend\.env` and set `GROQ_API_KEY`.
2. Double-click `start.bat`. The first start installs what is missing.
3. Open http://localhost:5173 and choose a contract, or **Use the sample contract**.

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

**Reviews are kept in memory. Restarting the backend erases them**, so print or save the report first.

## Test it

From `backend`:

```powershell
..\.venv\Scripts\python -m pytest -n 4                       # free; no key needed
..\.venv\Scripts\python -m tests.evals.live_check --quick    # real Groq; one check per agent
..\.venv\Scripts\python -m tests.evals.live_check            # real Groq; one full review
..\.venv\Scripts\python -m tests.evals.live_check ..\samples\contracts\northwind_vendor_services_agreement.docx
..\.venv\Scripts\python -m tests.e2e.browser_check           # Chrome; first: pip install playwright, npm run build
```

Only `live_check` says anything about real model answers. The other tests use a scripted stand-in.

## Groq limits

Groq publishes base limits of 10 requests and 8,000 tokens a minute, and 100 requests and 200,000 tokens a day, for
`openai/gpt-oss-120b`. Your account's limits page shows your own. A full review needs about 50 requests, so expect it
to take ten minutes or more, and **about two reviews a day**. The app waits out per-minute limits and explains daily
ones.

## Contents

- `backend/app/playbook/data/playbook_v1.json`: the seven rules
- `samples/contracts/`: the supplied Track B contract, without its answer key (not in Git)
- `backend/app/samples/`: a synthetic contract used by the sample button
- `docs/ARCHITECTURE.md`: how it works, what is verified, known limits
- `docs/DEMO.md`, `docs/PRESENTATION.md`: demo walkthrough and slide outline
- `docs/BUILD_LOG.md`: what broke and how it was fixed
- `docs/DEPLOYMENT.md`: Render and Vercel settings
