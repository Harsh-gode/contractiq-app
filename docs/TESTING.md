# Testing

From `backend`, with the virtual environment's Python (`..\.venv\Scripts\python` on Windows, `../.venv/bin/python` elsewhere):

| Command | What it proves | Cost |
|---|---|---|
| `python -m pytest -n 4` | Parsing, policy, agents, guests, accounts, storage, API | Free, no key |
| `python -m tests.e2e.browser_check` | A whole review in Chrome: upload, preview, decisions, report, phone width, no key, no quota | Free |
| `python -m tests.e2e.guest_check` | Guests: no form, two tabs, two browsers, expired sessions, limits, deleting everything | Free |
| `python -m tests.e2e.account_check` | Sign-up, privacy between users, stop and resume, delete, exported PDF and Word | Free |
| `python -m tests.e2e.progress_check` | The progress page during limits, outages, refreshes and lost connections | Free |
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

## Time per review

Measured on real Groq with the same 5,000-character PDF and a limit of 8,000 tokens a minute:

| Version | Seconds | Tokens not cached | Refused |
|---|---|---|---|
| First | 205 | 38,313 (cached not recorded) | not recorded |
| Retry of failed clauses only (undone: it lost a finding) | 190 | 32,902 | 13 |
| Requests in a queue | 204 | 31,382 | 1 |
| Returned tokens counted as free (`dc0cd025`) | 167.22 | 29,611 | 2 |

The last version was measured once. Groq had 9,728 of its tokens cached, against 5,376 in the review before, and that is luck: expect
about 160 to 205 seconds. Of the 167 seconds, 150 were spent waiting for the limit and 17 on answers. In a replay with ten times
the limit (Flex) a review takes 13 seconds; that has not been measured on real Groq.

Findings of that review against the one before (`1865e6a0`): all 9 violations are the same. Three terms were judged differently, and
all three still go to a person:

- 5.3 (data safeguards) was P-04, unclear, high severity. It is now without a rule or severity. Both agents found no rule in either
  review; the severity came from the topic that the extractor chose, which varies.
- 2.1 (fees) was P-06, unclear. It is now without a rule.
- 1.4 (termination for breach) had no rule. It is now "compliant" with P-02, which looks wrong; the second check disagreed.

Under 90 seconds needs fewer than about 20,000 tokens, or a higher limit. To compare two real reviews of one contract:
`python -m tests.evals.compare_runs <first run ID> <second run ID>`. It reads saved records, uses no quota, and reports lost
rules, violations, severities and redlines before it reports time.

## What has not been proven

- **Terms filed under the wrong topic.** If the extractor picks a wrong topic and both judging agents then find no rule, the term
  goes to a person without its rule, severity or redline. This happened once on real Groq with a refusal to indemnify. Code
  now flags such terms by their wording and names the rule, but unusual wording can still be missed.
- **Accuracy of batched answers over a whole contract.** The quick live check passed on `openai/gpt-oss-20b`: both judging
  agents gave the expected result for all four terms in one request. That is a small sample. Run the full check, and compare it
  with a contract you know, before relying on the results.
- Long contracts have not been run on real Groq.
- Hosted Langfuse, and the new version on Render and Vercel, have not been tested.

Three tests need the supplied assignment files, which are not in Git, and are skipped without them.
