# Build log

Real problems found while building, for the "one thing that broke" slide.

## Block 2: an unvalidated redline could be approved

- **Symptom:** none visible. All 62 tests passed; the gap was found by reading the code again.
- **Cause:** the escalation policy treats a check that never ran as failed, but the approval code only looked for
  checks that had failed. A redline with no validation records at all could be approved.
- **Fix:** a test that reproduced it, then one shared `check_passed` function for both places.
- **Lesson:** "no failures" and "passed" are different claims, and safety gates must test for the second.

## Block 6: the risk report hid a policy warning

- **Symptom:** a reviewer changed a notice period to 20 days. The review screen warned that the rule expects 30. The
  report showed the 20-day wording with no warning.
- **Found by:** reading the report screenshot. 157 backend tests and the browser check had passed.
- **Fix:** the report now prints the warning, and the browser check looks for it.

## Block 6: selecting a finding hid the page's main button

- **Symptom:** the title bar and **Complete review** slid out of view when a finding was selected.
- **Cause:** the workspace could grow past the window, so scrolling the contract to the quote scrolled the page too.
- **Fix:** the workspace has a fixed height, and the browser check confirms that the page does not move.

## Block 7: clean install failed during the deployment rehearsal

- **Symptom:** pip could not write one of its files.
- **Cause:** the temporary folder's path exceeded the Windows length limit. Not a project fault, and it does not affect Linux.
- **Fix:** rehearsed from a shorter path. If you see this error, keep the project close to the drive root.

## Groq migration: tools and structured answers cannot share a request

- **Problem:** the assessor used a tool and a structured answer in one request. Groq's documentation says that is not
  supported.
- **Fix:** two requests: a forced playbook lookup, then a schema-bound answer. Tests confirm that an answer without a
  valid lookup is rejected.
- **Also changed:** Groq's base limits are low, so agents now pause together when it asks them to wait.
- **Not proven by these tests:** the quality of real answers. Only `tests/evals/live_check.py` shows that.

## Simplification: SQLite replaced with memory

- **Change:** the app is now local only. The database, access code, Docker and Render files are gone.
- **What stayed:** storage sat behind one module, so the workflow, policy checks and API kept working unchanged. The
  guarantees the database gave (write-once records, all-or-nothing changes) are now provided by the in-memory store.
- **Tests:** three tests about restarts, the database file and the access code were replaced with tests of the new
  behaviour. The rest only changed how they set up storage.

## Fewer Groq requests

- **Problem:** the sample needed 50 requests, half of a day's base limit. Each term cost two assessor requests and one validator
  request.
- **Fix:** the playbook is part of the request, so the lookup is gone, and several terms share a request. The sample needs 7.
- **Risk handled:** in a shared answer an item can be missing, repeated or invented. Code checks every answer against what was asked.
  Tests cover each case, and high-severity terms are validated in small groups.
- **Found by measuring:** a clause whose quote failed was sent up to three times in one request and passed Groq's limit for a
  minute. It is now sent once.

## Accounts and stored reviews

- **Change:** each user signs in and sees only their own contracts. Records are written through to SQLite again, because accounts
  have no value if a restart erases them.
- **Found by tests:** the framework's default error for bad input repeated the rejected password. The API now leaves input out.
- **Found in Chrome:** after signing out on a review, the next user landed on it and got an error. Signing out now goes home.
