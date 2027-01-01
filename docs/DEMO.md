# Demo walkthrough

About 8 minutes, plus the review itself, which can take several minutes on Groq's base limits. Rehearse it with the real model first: exact AI wording varies between runs.

**Before:** run `start.bat`, then complete one review before you present, so you can show it instead of
waiting. Use the same browser for the demo:
a guest's reviews open only there, for 24 hours after the last use.

| Step | Do | Say |
|---|---|---|
| 1 | Choose **Use the sample contract**. An uploaded file shows its extracted text first | "This is a synthetic cloud contract with good and bad terms." |
| 2 | Watch the progress page | "Agents extract, assess, draft and validate. Code checks each hand-over." |
| 3 | Open **Termination notice** | "14 days against a 30-day minimum. The quote is cut from the contract itself. This passed every check, but it still needs my approval." |
| 4 | Open its **Validation** panel | "A second agent judged this without seeing the first verdict." |
| | Point at the note under **Assessment** | "It says when a result is uncertain, and it says that two agents can still both be wrong." |
| 5 | Check the reviewer name and accept the draft | "Only a named person can make wording final." |
| 6 | Open **Liability cap** | "The playbook says the cap must not exceed 12 months. The assignment's notes treat a low cap as the problem. The system explains the contradiction, shows both readings and asks." |
| 7 | Choose each reading in turn | "At most 12: compliant. At least 12: a breach, with a draft." |
| 8 | Open **Governing law** | "The playbook names no approved jurisdiction, so the draft leaves a blank instead of guessing." |
| 9 | Edit **Payment terms** or another term to 20 days | "People can overrule policy, but the warning is recorded." |
| 10 | Open **Risk report** | "All seven rules, unmapped terms, reasons, decisions and limitations. It prints to PDF or downloads for Word." |

For step 9, use a rule with a day limit that is still open, or change your termination decision.

**The supplied contract:** upload `samples/contracts/northwind_vendor_services_agreement.docx`. Six rules should be
non-compliant and liability should need clarification. The original assignment file is refused on purpose, because it
contains the answer key.

**Likely questions**

- *How do you measure confidence?* "I don't ask the model for a score. A finding must pass named checks, and each
  failure is a stated reason to escalate."
- *Can it hallucinate a quote?* "It can try. Code looks for the quote in the contract, and one that isn't there is
  never shown as evidence."
- *What if both agents are wrong?* "Possible, since they use the same model. Quotes, numbers and rule IDs are checked in
  code, and a person decides everything that isn't clearly compliant."
