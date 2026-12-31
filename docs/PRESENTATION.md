# Slide outline (6 slides)

**Screenshots:** the images in `docs/screenshots` show the real app, but the AI text in them comes from the scripted
test model and says so. Retake them after a live run.

1. **ContractIQ: contract review where every claim has evidence**
   - The problem: reviewers need to trust an AI finding before acting on it.
   - One line: models read and draft, code verifies and routes, people decide.
   - Screenshot: redline (5).

2. **Architecture: five agent roles, one playbook tool, code between every step**
   - Diagram from `ARCHITECTURE.md`, section 2.
   - All agents use one Groq model, so the validators are separate calls but not fully independent. Code checks cover
     what a shared mistake could miss.
   - LangGraph with two bounded retry loops: re-extract and redraft.
   - Structured data between stages; every call logged and traced.

3. **The product in use**
   - Screenshots: progress (2), redline (5), report (6).

4. **What broke: a draft that was never validated could be approved**
   - All tests passed. Reading the code showed that approval looked for failed checks, not for passed ones.
   - Fix: a failing test first, then one shared rule for both places.
   - Lesson: "nothing failed" is not the same as "it passed".

5. **When it acts and when it asks**
   - Named checks instead of a confidence score.
   - The liability rule contradicts the assignment's own notes, so the system shows both readings and asks.
   - Screenshot: liability (3).

6. **Product decisions and next steps**
   - High severity always goes to a person. Terms with no rule are never called compliant. Jurisdictions are never guessed.
   - Left out on purpose: OCR for scans, tracked changes, multiple playbooks, team sharing.
   - Next: a ruling on the liability rule, and a larger test set of real contracts.

Use your own words for slide 4, and add any problem you hit in the live run: it may be a better story.
