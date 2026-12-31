# Testing

From `backend`, with the virtual environment's Python (`..\.venv\Scripts\python` on Windows, `../.venv/bin/python` elsewhere):

| Command | What it proves | Cost |
|---|---|---|
| `python -m pytest -n 4` | Parsing, policy, agents, accounts, storage, API | Free, no key |
| `python -m tests.e2e.browser_check` | A whole review in Chrome: upload, preview, decisions, report, phone width, no key, no quota | Free |
| `python -m tests.e2e.account_check` | Sign-up, privacy between users, stop and resume, delete, exported PDF and Word | Free |
| `python -m tests.evals.live_check --quick` | Real Groq answers from each of the five agents | 5 requests |
| `python -m tests.evals.live_check` | A full real review of the sample, compared with the expected verdicts | About 7 requests |

The browser checks need `pip install playwright`, Google Chrome and `npm run build` in `frontend`. They write screenshots and
exported files to `docs/screenshots`, or to a folder you name. `npm run typecheck` checks the frontend's types. There are no
separate frontend unit tests: the browser checks cover the interface.

Automated tests use a scripted stand-in, served through the real Groq SDK where the connection matters. They prove how the
application handles answers, **not that a real model's answers are good**. Tests never open your own database.

## Requests per review

Measured with the scripted stand-in on the same synthetic contracts. A real model may split terms differently.

| Contract | Before batching | Now | Input tokens now, estimated |
|---|---|---|---|
| 2,000 characters (the sample) | 50 | **7** | 14,000 |
| 9,300 | 120 | **18** | 46,000 |
| 36,700 | 439 | **60** | 157,000 |
| 110,000 | 1,325 | **177** | 487,000 |

Groq's base limits are 100 requests and 200,000 tokens a day, and 8,000 tokens a minute. So a contract of 36,700 characters
is near a full day's tokens, and one of 110,000 characters takes several days, resumed each day.

## What has not been proven

- **Accuracy of batched answers over a whole contract.** The quick live check passed on `openai/gpt-oss-20b`: both judging
  agents gave the expected result for all four terms in one request. That is a small sample. Run the full check, and compare it
  with a contract you know, before relying on the results.
- Long contracts have not been run on real Groq.
- Hosted Langfuse, and the new version on Render and Vercel, have not been tested.

Three tests need the supplied assignment files, which are not in Git, and are skipped without them.
