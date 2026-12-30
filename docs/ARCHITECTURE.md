# ContractIQ architecture

Status: implemented. What has and has not been verified is listed in section 12.
The rules are in `backend/app/playbook/data/playbook_v1.json`.

## 1. Governing idea

**Models read and draft. Code verifies and routes. People decide.**

Models are used where language understanding is needed. Anything that can be checked exactly (does this quote
exist, is 7 less than 30, was this rule really retrieved) is checked in code.

## 2. Workflow

```mermaid
flowchart TD
    U[Upload] --> I[Ingestion - code]
    I --> E[extract - agent]
    E --> G[verify_evidence - code]
    G -->|quotes or coverage failed, once| E
    G --> A[assess - agent plus code]
    A <-->|lookup_playbook_rules| P[(Playbook tool)]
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
| Ingestion | DOCX or TXT becomes canonical text and numbered clauses | The file is refused with a reason |
| extract | Agent returns provisions: clause, topic, quote, numbers | One retry with the problems listed |
| verify_evidence | Code finds each quote in the contract and checks that no sentence was skipped | The real clause is shown and the finding is escalated |
| assess | Agent looks up the rule and judges; code settles numbers and rule references | Only that finding is escalated |
| redline | Agent drafts wording for each deviation | Escalated as having no usable draft |
| validate | One agent re-judges the provision blind, another checks the draft; code checks numbers and placeholders | One redraft, then escalated |
| finalize | Code applies the disposition policy and saves everything at once | The run fails and saves no findings |

If Groq cannot be reached or rejects the key, the run stops with a clear message and can be started again.

Clause 1 of the sample holds both renewal and termination terms. The unit of assessment is therefore a
**provision** within a clause, not the clause itself.

## 3. How the non-negotiables are enforced

**Exact quotes.** The extraction agent returns a quote. Code locates it in the canonical text, tolerating only
whitespace and quote-mark differences, and stores the character offsets. The UI displays the slice of the source
at those offsets, never the model's string. If the quote is missing, or occurs more than once and cannot be
placed within its clause, it fails.

**No invented rules.** Rule text comes from a versioned playbook file. Agents refer to rules by ID only, and an
ID is accepted only if the lookup tool returned it during that run.

**Nothing skipped.** Two coverage checks run in code. Every sentence of every clause must belong to a finding, and
every rule must be assessed or recorded as not addressed by the contract. The title and opening text are not assessed;
the report says so.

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
and the only agent tool is a read-only playbook lookup.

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

Two separate agents, each in a fresh context:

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

**Storage:** `backend/app/store/memory.py` keeps every record in Python dictionaries for the running session. Nothing is
written to disk, and a restart clears it. Only a run's status can change; every other record is write-once and is copied
on the way in and out. Changes are all-or-nothing, and each one adds its audit event at the same time.

## 8. API

| Method and path | Purpose |
|---|---|
| `POST /api/contracts` | Upload and parse |
| `POST /api/contracts/sample`, `GET /api/contracts/{id}` | Load the built-in sample; read a contract |
| `POST /api/contracts/{id}/runs` | Start a run, returns 202 |
| `GET /api/runs` | Past reviews |
| `GET /api/runs/{id}` | Status and stage progress; the UI polls this |
| `GET /api/runs/{id}/findings` | Findings, redlines and checks |
| `POST /api/findings/{id}/decisions` | Record a human decision |
| `GET /api/runs/{id}/audit` | Audit trail |
| `POST /api/runs/{id}/complete` | Close a fully decided run |
| `GET /api/runs/{id}/report` | Contract Risk Intelligence Report |
| `GET /api/runs/{id}/stages` | Structured input and output of every agent call |
| `GET /api/playbook`, `GET /api/health` | Active playbook; health check |

## 9. Technology decisions

| Decision | Reason | Rejected alternative |
|---|---|---|
| LangGraph | Makes stages, branches and the two bounded retry loops explicit | Hand-written pipeline, the first proposal |
| Fixed order, with tool use inside assessment | Auditable; no stage can be skipped | Autonomous supervisor agent |
| Exact lookup by topic | Seven rules; retrieval misses would be silent | Vector database |
| Own quote grounding | Independent of the provider, and checked in code | Provider citations |
| Small provider interface, one adapter at first | A second provider can be added without touching the agents | LiteLLM or similar |
| Separate React and FastAPI servers on localhost | Vite passes `/api` calls to the backend; CORS allows only port 5173 | One server |
| In-memory state | Nothing to install; losing history on restart is acceptable for a local demo | SQLite, used in an earlier version |
| In-process background thread, one review at a time | Enough for single-instance demo traffic | Celery and Redis |

**Models.** Every role uses `openai/gpt-oss-120b` on Groq through the official SDK; `GROQ_MODEL` changes it. A second
provider is deferred.

- Groq cannot combine tools with structured output, so the assessor makes two requests: a forced playbook lookup, then a
  schema-bound answer. An assessment without a valid lookup is never accepted.
- Unusable output is retried once, then the finding is escalated. No substitute answer is ever made up.
- When Groq reports a per-minute limit, all agents pause together. A daily limit, a bad key or an outage stops the run
  with a clear message.
- Error text from Groq can repeat contract wording, so it is never logged or shown.

**Tracing.** With Langfuse keys set, each review is one trace: workflow, stage, agent, then model call or tool call, with
token counts. Contract text is left out unless `LANGFUSE_CAPTURE_CONTENT=true`, because contracts are confidential. The
trace ID is stored in the audit log.

## 10. Running locally

`start.bat` opens the backend on port 8000 and the frontend on port 5173. `backend/.env` holds the Groq key, which only
the backend reads. `GET /api/health` reports whether a key is set. There is no login, so do not expose the ports.

## 11. Folder structure

```
ContractIQ/
|-- start.bat, render.yaml, .env.example
|-- docs/                      this file, DEPLOYMENT, DEMO, PRESENTATION, BUILD_LOG
|-- reference_docs/, samples/  supplied material, local only
|-- backend/
|   |-- app/
|   |   |-- api/               routes
|   |   |-- core/              settings, tracing
|   |   |-- domain/            stored records, model-output schemas, enums
|   |   |-- store/             in-memory state and its integrity checks
|   |   |-- ingestion/         parsing and clause splitting
|   |   |-- playbook/          loader, lookup tool, data/playbook_v1.json
|   |   |-- llm/               provider interface and Groq adapter
|   |   |-- agents/            five agent roles; prompts/
|   |   |-- pipeline/          LangGraph workflow, compliance logic, disposition policy, runner
|   |   |-- validation/        quote and number checks
|   |   |-- review/            human decisions and the risk report
|   |   `-- samples/           synthetic Meridian contract
|   `-- tests/                 unit, integration, e2e (browser), evals (live model)
`-- frontend/src/              features/, components/, api.ts, types.ts
```

## 12. What has been verified

| Area | How | State |
|---|---|---|
| Seven rules, liability ambiguity, unmapped text | Pytest, scripted model | Verified |
| Failed, cut-off, refused and malformed model answers | Pytest, real Groq SDK against a local server | Verified |
| Groq endpoint reached, invalid key reported clearly | `live_check --quick` with a bad key | Verified |
| Blind validator and unsupported drafts | Pytest; tests confirmed to fail when a check is removed | Verified |
| Upload to human decision | Pytest and Chrome | Verified |
| Langfuse trace structure and export | Pytest, and a local receiver | Verified; hosted Langfuse not tested |
| **Quality of real Groq answers** | `tests/evals/live_check.py` | **Not run: needs an API key** |

## 13. Known limits

- Numbers are read only in digits or simple English words, in days or months.
- Clause splitting relies on top-level numbering; otherwise each paragraph is a clause.
- Reviewer names are self-declared; there is no login.
- Restarting the backend erases every review.
- One server process, one review at a time.

**Deferred by decision:** second AI provider, Word export with tracked changes, PDF input, audit screen, usage and cost
display, playbook editing, multiple playbooks, user accounts, portfolio analytics.
