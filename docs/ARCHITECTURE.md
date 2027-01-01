# ContractIQ architecture

Status: implemented. What has and has not been verified is listed in section 12.
The rules are in `backend/app/playbook/data/playbook_v1.json`.

## 1. Governing idea

**Models read and draft. Code verifies and routes. People decide.**

Models are used where language understanding is needed. Anything that can be checked exactly (does this quote
exist, is 7 less than 30, does this rule exist) is checked in code.

## 2. Workflow

```mermaid
flowchart TD
    U[Upload] --> I[Ingestion - code]
    I --> E[extract - agent]
    E --> G[verify_evidence - code]
    G -->|quotes or coverage failed, once| E
    G --> A[assess - agent plus code]
    P[(Playbook)] --> A
    P --> V
    A -->|deviations| R[redline - agent]
    A -->|none| V
    R --> V[validate - two blind agents plus code]
    V -->|draft rejected, once| R
    V --> F[finalize - disposition policy, code]
    F --> H[Human review]
    H --> X[Decisions and risk report]
```

Everything from `extract` to `finalize` is a LangGraph state graph (`backend/app/pipeline/workflow.py`). Its state holds
Pydantic records.

| Stage | What happens | If it fails |
|---|---|---|
| Ingestion | PDF, DOCX or TXT becomes canonical text, numbered clauses and page references. The user checks the text before starting | The file is refused with a reason |
| extract | Agent reads the contract in batches and returns provisions: clause, topic, quote, numbers | Unusable batch: divided up to twice, then the run stops rather than leave a gap. Bad quotes: that batch is retried once |
| verify_evidence | Code finds each quote in the contract and checks that no sentence was skipped | The real clause is shown and the finding is escalated |
| assess | Agent judges a group of terms against the whole playbook; code settles numbers and rule references | Missing answers are asked for again, then only those findings are escalated |
| redline | Agent drafts wording for each deviation | Escalated as having no usable draft |
| validate | One agent re-judges the provisions blind, another checks the draft; code checks numbers and placeholders | One redraft, then escalated |
| finalize | Code applies the disposition policy and saves everything at once | The run fails and saves no findings |

If Groq cannot be reached, hits its daily limit or rejects the key, the run stops and records an `error_code`, whether a retry
can work (`retryable`) and from when (`retry_at`). Finished agent results are stored until the review ends, so a resumed review repeats none, even after
a restart. A user can also stop a review and resume it.

Clause 1 of the sample holds both renewal and termination terms. The unit of assessment is therefore a
**provision** within a clause, not the clause itself.

## 3. How the non-negotiables are enforced

**Exact quotes.** The extraction agent returns a quote. Code locates it in the canonical text, tolerating only
whitespace and quote-mark differences, and stores the character offsets. The UI displays the slice of the source
at those offsets, never the model's string. If the quote is missing, or occurs more than once and cannot be
placed within its clause, it fails.

**No invented rules.** Rule text comes from a versioned playbook file. Agents refer to rules by ID only, and an
ID is accepted only if it is in the playbook the agent was given.

**Nothing skipped.** Two coverage checks run in code. Every sentence of every clause must belong to a finding, and
every rule must be assessed or recorded as not addressed by the contract. The title and opening text are not assessed;
the report says so.

**Missed rules.** If no agent linked a term to a rule but its words are plainly about one, such as "indemnify", code flags the
term and names the rule (`app/pipeline/topics.py`). It never applies the rule: the verdict stays UNMAPPED and a person decides.

**Numeric rules.** The agent extracts "7 days"; code confirms that value and unit appear in the quote and compares it
with 30. The same comparison runs on the replacement text, using the validator's reading. No model can overrule a number.
Wording code cannot read exactly, such as "one month", is escalated rather than converted.

**No invented terms in drafts.** Code rejects a draft that contains a number found in neither the clause nor the rule,
or that names a jurisdiction instead of leaving `{{jurisdiction}}` for a person.

**Contradictory rules.** P-01 carries an open clarification listing its readings. Code evaluates each reading and
forces NEEDS_CLARIFICATION. No model may override that. The reviewer sees the outcome and draft language per
reading, with none preselected, and must record a reading and a reason. That ruling applies to the one review
and does not edit the playbook.

**No answer-key leakage.** The sample's "What your agent should catch" section is used only in tests. The P-01
clarification describes the readings neutrally and is applied by code, not placed in the assessor's prompt.

**Untrusted contract text.** Contracts may contain text aimed at the model. They are passed as delimited data,
and agents have no tools. The preview warns about wording that addresses an AI system.

## 4. Verdict, severity and disposition are separate

| Field | Values | Question answered |
|---|---|---|
| Verdict | COMPLIANT, NON_COMPLIANT, UNMAPPED, NOT_ADDRESSED, NEEDS_CLARIFICATION | What does the playbook say? |
| Severity | LOW, MEDIUM, HIGH | How much does it matter? |
| Disposition | NO_ACTION, AUTO_SUGGEST, ESCALATE | How should the reviewer treat it? |

NOT_ADDRESSED is for a rule on which the contract is silent; UNMAPPED is for contract text no rule covers.

## 5. Confidence is a set of gates, not a score

Self-reported model confidence is poorly calibrated and hard to defend to a reviewer. A finding becomes
AUTO_SUGGEST only when every gate passes; otherwise it is escalated with the failed gates listed.

| Gate | Escalation reason |
|---|---|
| Quote found exactly in the contract | `QUOTE_NOT_GROUNDED` |
| Rule has no open clarification | `RULE_AMBIGUOUS` |
| A rule covers the provision | `NO_PLAYBOOK_POSITION` |
| Independent validator reaches the same verdict | `VALIDATOR_DISAGREES` |
| Redline passes its own rule check | `REDLINE_FAILS_RULE` |
| Redline needs no missing business fact | `MISSING_INPUT` |
| Rule does not itself require escalation | `RULE_MANDATES_ESCALATION` |
| Severity is not HIGH | `HIGH_SEVERITY` |

AUTO_SUGGEST means "ready for approval", not "approved". Fully compliant findings get NO_ACTION, provided the
grounding, ambiguity and validator gates pass. HIGH severity always escalates, even when the verdict is compliant.
A check that never ran counts as failed. Two further reasons cover missing drafts and silent contracts:
`REDLINE_MISSING` and `CONTRACT_SILENT`. `PROVISION_AMBIGUOUS` covers unclear contract wording, as opposed to an
unclear rule.

Expected outcomes for the sample contract. Severity levels are approved ContractIQ configuration:

| Rule | Severity | Disposition | Reason |
|---|---|---|---|
| P-01 Liability | HIGH | ESCALATE | Ambiguous rule |
| P-02 Termination notice | MEDIUM | AUTO_SUGGEST | 7 < 30, clear fix |
| P-03 Auto-renewal | MEDIUM | AUTO_SUGGEST | 10 < 30, clear fix; adds "without penalty" |
| P-04 Data ownership | HIGH | ESCALATE | High severity |
| P-05 Indemnification | HIGH | ESCALATE | High severity |
| P-06 Payment terms | MEDIUM | ESCALATE | Rule mandates it |
| P-07 Governing law | MEDIUM | ESCALATE | Jurisdiction must be chosen by a person |

Every escalated deviation still arrives with draft language.

## 6. Independent validation

Two separate agents, each in a fresh context. High-severity terms are judged in groups of at most three:

1. **Verdict validator.** Sees the quote, the clause and the whole playbook, but not the first verdict or reasoning. It
   judges the evidence, picks the rule and gives a verdict. Its numbers go through the same code as the first agent's.
   Any difference in rule or verdict escalates the finding.
2. **Redline validator.** Sees the original, the draft and the requirement, but not the drafter's explanation. It checks
   that the draft meets the rule and changes nothing else.

Limit: both use the same model as the first agents, so they can share a mistake. That is why quotes, numbers, rule
references and policy are checked in plain Python as well.

## 7. Data models

Pydantic v2, `extra="forbid"`. Model-facing schemas are kept separate from stored records, so a model can never
set an ID, an offset, a disposition or an approval.

The code is the reference: `backend/app/domain/models.py` (stored records) and `agent_io.py` (model output).

| Record | Purpose | Rule enforced on it |
|---|---|---|
| `ContractDocument`, `Clause` | Canonical text and clause offsets | Clauses must lie inside the text |
| `SourceSpan` | Exact evidence | Must equal the stored contract slice, inside the named clause |
| `Provision` | One assessable term, with numeric facts | Evidence verified before saving |
| `PlaybookRule` | Verbatim rule plus configuration | Has either checks or an open clarification |
| `Finding` | Verdict, severity, disposition, reasons | Must match the disposition policy when saved |
| `RiskExplanation`, `Comparison`, `ReadingOutcome` | Why a finding was classified as it was | Reading outcomes only for ambiguous rules |
| `Redline` | Draft language | No approval field exists; must change the text |
| `ValidationCheck` | One check, by CODE or MODEL | Redline checks must name their redline |
| `ReviewDecision` | A human decision | Reviewer cannot be "system" or an agent |
| `StageExecution` | Structured input/output, model, tokens, time | Write-once |
| `AuditEvent` | Ordered history of a run | Write-once |

If a model's quote cannot be found, the provision is saved with the whole clause as evidence and a failed
`QUOTE_GROUNDED` check, so the reviewer still sees real contract text.

**Run states:** `QUEUED -> EXTRACTING -> ASSESSING -> REDLINING -> VALIDATING -> AWAITING_REVIEW -> COMPLETED`,
plus `FAILED`. A run completes only when every finding other than NO_ACTION has a decision.

**Storage:** `backend/app/store/memory.py` keeps every record in Python dictionaries and writes each change through to one
SQLite file before the request returns. The file is locked, so a second server process refuses to start on it. Only a run's status, and when a guest was last
seen and which reviews it started, can change; every other record is write-once and is copied
on the way in and out. Changes are all-or-nothing, in memory and in the file, and each one adds its audit event at the same time.

## 8. API

| Method and path | Purpose |
|---|---|
| `POST /api/auth/signup`, `/login`, `/logout` | Optional accounts. Every other route except health needs the bearer token of a guest or an account |
| `POST /api/guest`, `/api/guest/delete` | Open a guest session; end it and delete its data |
| `GET /api/account`, `POST /api/account/delete` | The signed-in user; delete the account and all its data |
| `POST /api/contracts`, `GET /api/contracts` | Upload and parse, up to 10 MB; list your contracts |
| `DELETE /api/contracts/{id}` | Delete a contract with everything made from it |
| `POST /api/contracts/sample`, `GET /api/contracts/{id}` | Load the built-in sample; read a contract |
| `POST /api/contracts/{id}/runs` | Start a run, returns 202 |
| `POST /api/runs/{id}/cancel` | Stop a review; it can be resumed |
| `GET /api/runs` | Your past reviews |
| `GET /api/runs/{id}` | Status, current stage, whether it is processing, waiting or retrying, and for how long; the UI polls this |
| `GET /api/runs/{id}/findings` | Findings, redlines and checks |
| `POST /api/findings/{id}/decisions` | Record a human decision |
| `GET /api/runs/{id}/audit` | Audit trail |
| `POST /api/runs/{id}/complete` | Close a fully decided run |
| `GET /api/runs/{id}/report`, `/report.docx` | Contract Risk Intelligence Report, as data or for Word |
| `GET /api/runs/{id}/stages` | Structured input and output of every agent call |
| `GET /api/playbook`, `GET /api/health` | Active playbook; health check |

## 9. Technology decisions

| Decision | Reason | Rejected alternative |
|---|---|---|
| LangGraph | Makes stages, branches and the two bounded retry loops explicit | Hand-written pipeline, the first proposal |
| Fixed order, no agent tools | Auditable; no stage can be skipped | Autonomous supervisor agent |
| The whole playbook in each request | Seven rules fit; a lookup cost one more request per term | Lookup tool, used earlier; vector database |
| Several terms per request | Groq's base limit is 100 requests a day; the sample fell from 50 to 7 | One request per term |
| Own quote grounding | Independent of the provider, and checked in code | Provider citations |
| Small provider interface, one adapter at first | A second provider can be added without touching the agents | LiteLLM or similar |
| Separate React and FastAPI servers on localhost | Vite passes `/api` calls to the backend; CORS allows only port 5173 | One server |
| Memory plus one SQLite file | Survives restarts with no new service or dependency; enough for one process | Postgres, needed for more than one process |
| Own accounts, standard-library hashing | No outside service, cost or new dependency | Hosted identity provider |
| In-process background thread, one review at a time | Enough for single-instance demo traffic | Celery and Redis |

**Models.** Every role uses `openai/gpt-oss-120b` on Groq through the official SDK; `GROQ_MODEL` changes it. A second
provider is deferred.

- Each answer in a group names its item. Code asks again for items that are missing or answered twice, and divides a group
  that fails, up to twice. A group is sized so that prompt and answer stay under 8,000 tokens.
- Unusable output is retried a fixed number of times, then the finding is escalated. No substitute answer is ever made up.
- Requests queue in order (`app/llm/pacing.py`). Each is sent when it should fit the tokens left this minute, judged from Groq's
  headers, the tokens really used and the sizes in earlier refusals. A refused request keeps its place and waits as long as Groq asked.
- `GroqLLM._send` is the only retry layer; the SDK's own retries are off. A per-minute limit holds back all agents.
  Outages and timeouts are retried with growing, randomised waits. One request may take at most five minutes.
- A daily limit is recognised from Groq's message or headers, never from the length of the wait. It stops the run at once
  and blocks new ones until it resets.
- The extraction answer repeats the contract, so batches are sized from `GROQ_MAX_COMPLETION_TOKENS`.
- Groq sets the longest possible answer aside before it accepts a request and returns the rest later. So a request about few
  terms asks for less room than one about ten, and tokens that come back are counted as free again.
- `GROQ_SERVICE_TIER=flex` uses Groq's Flex tier: 10 times the limits at the normal price, for paying customers. It is off by
  default. A request that Flex has no room for (error 498) uses the normal tier.
- Extraction, and drafts of long passages, may use up to 4,096 tokens for an answer; the rest may use up to 2,048 (`GROQ_SHORT_COMPLETION_TOKENS`). An unusable answer is asked for again with the full
  amount, and only then is its group divided.
- Data is sent as compact JSON, without indentation. Automatic field titles are left out of the answer schemas.
- Saved answers are reused only for the same contract, request, prompt, schema, model and reasoning setting.
- The extraction retry sends the whole batch, not only the clauses with problems: reading it all again can also correct a
  wrong topic, which the evidence checks do not look at.
- Error text from Groq can repeat contract wording, so it is never logged or shown.

**Timing.** Every agent call stores its duration, the time spent waiting for a rate limit and for Groq's answer, its requests,
tokens, and retries with the reason for each (such as `tokens_per_minute` or `answer_cut_off`). Every review stores a `timing` record with the seconds spent in each stage and in total since Start was
pressed. Both are in `GET /api/runs/{id}/stages` and in the server log, without contract text.

In the `timing` record, `clock_seconds` is real time: answering, waiting for Groq's limits, and ContractIQ's own work. The
`queued`, `limited`, `backing_off` and `answering` seconds are added up per call, so overlapping calls can exceed the total.

**Tracing.** With Langfuse keys set, each review is one trace: workflow, stage, agent, then model call or tool call, with
token counts. Contract text is left out unless `LANGFUSE_CAPTURE_CONTENT=true`, because contracts are confidential. The
trace ID is stored in the audit log.

## 10. Running locally

`start.bat` opens the backend on port 8000 and the frontend on port 5173. `backend/.env` holds the Groq key, which only
the backend reads. `GET /api/health` reports whether a key is set.

## 11. Folder structure

```
ContractIQ/
|-- start.bat, render.yaml
|-- docs/                      this file, SECURITY, TESTING, DEPLOYMENT, DEMO, PRESENTATION, BUILD_LOG
|-- reference_docs/, samples/  supplied material, local only
|-- backend/                   .env.example lists every setting
|   |-- app/
|   |   |-- api/               routes, sign-in, request limits
|   |   |-- auth/              guests, passwords, sessions, rate limits
|   |   |-- core/              settings, tracing
|   |   |-- domain/            stored records, model-output schemas, enums
|   |   |-- store/             records, SQLite file, ownership, deletion and integrity checks
|   |   |-- ingestion/         parsing and clause splitting
|   |   |-- playbook/          loader, data/playbook_v1.json
|   |   |-- llm/               provider interface and Groq adapter
|   |   |-- agents/            five agent roles; prompts/
|   |   |-- pipeline/          LangGraph workflow, batching, compliance logic, disposition policy, runner
|   |   |-- validation/        quote and number checks
|   |   |-- review/            human decisions, the risk report and its Word export
|   |   `-- samples/           synthetic Meridian contract
|   `-- tests/                 unit, integration, e2e (browser), evals (live model)
`-- frontend/src/              features/, components/, api.ts, types.ts
```

## 12. What has been verified

| Area | How | State |
|---|---|---|
| Seven rules, liability ambiguity, unmapped text | Pytest, scripted model | Verified |
| Failed, cut-off, refused and malformed model answers | Pytest, real Groq SDK against a local server | Verified |
| PDF reading: order, page breaks, scans, passwords, damage | Pytest, and PDFs printed by Chrome | Verified; no OCR |
| 2,000 to 120,000 characters with nothing left out | Pytest, scripted model | Verified; not run on real Groq |
| Groq endpoint reached, invalid key reported clearly | `live_check --quick` with a bad key | Verified |
| Blind validator and unsupported drafts | Pytest; tests confirmed to fail when a check is removed | Verified |
| Upload to human decision | Pytest and Chrome | Verified |
| Guests and accounts, ownership on every route, deletion, expiry, limits | Pytest and Chrome | Verified |
| Restart, crash, full disk, second process | Pytest on a real file | Verified |
| Exported PDF and Word hold every finding | Chrome, text read back | Verified |
| Langfuse trace structure and export | Pytest, and a local receiver | Verified; hosted Langfuse not tested |
| Real Groq answers, one small request per agent | `live_check --quick` | Passed on `openai/gpt-oss-20b` |
| **Quality of a full real review with batching** | `live_check` | **Not run yet** |

## 13. Known limits

- Numbers are read only in digits or simple English words, in days or months.
- Clause splitting relies on top-level numbering; otherwise each paragraph is a clause. Word's automatic numbers are not text,
  so such documents are split by paragraph.
- Scanned PDFs are refused. Columns and tables are read in the order the PDF stores them, which the preview lets a user check.
- A contract beyond roughly 40,000 characters can need more than one day of Groq's base token limit. See `TESTING.md`.
- The reviewer name on a decision can be edited; the signed-in email is stored with it.
- No password reset, roles or sharing. See `SECURITY.md`.
- One server process, one review at a time.

**Deferred by decision:** second AI provider, tracked changes in Word, OCR for scanned PDFs, audit screen, usage and cost
display, playbook editing, multiple playbooks, password reset, team sharing, portfolio analytics.
