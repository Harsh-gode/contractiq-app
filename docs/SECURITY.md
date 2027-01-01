# Security and privacy

What the code does today, and what it does not. Status: tested locally; not yet deployed.

## Guests

Nobody needs an account. The first upload opens a guest session; a visit alone does not.

| Control | How |
|---|---|
| Token | 256 random bits, made by the server, sent as a bearer token. The server stores only its SHA-256 hash. It is never in a URL or a log |
| Isolation | Each guest is a separate owner with a random ID. The ownership rules below apply unchanged: another guest's record is answered with 404, like one that does not exist. There is no shared guest |
| End | After 24 hours without use (recorded to within 5 minutes) or 7 days in any case. Then the contracts, reviews and session are deleted, within about an hour, or when a running review ends |
| Delete now | **Your session** in the header |
| Personal data | None is asked for. Addresses are used only for limits and only in memory. Reviewer names are typed by the guest and can be anything |

| Limit | Per guest | Per address | All guests |
|---|---|---|---|
| Reviews | 1 at a time; 2 a day (`CONTRACTIQ_GUEST_RUNS_PER_DAY`) | 6 a day | The daily limit, shared with accounts |
| Uploads | 15 an hour; 10 kept at once | 30 an hour | 120 an hour |
| New sessions | | 10 an hour | 200 an hour |
| Requests | 300 a minute | | |

The server enforces all of them. Counters for addresses, uploads, sessions and requests are in memory, so a restart clears them.

**What limits per address can and cannot do.** They are off until `CONTRACTIQ_CLIENT_IP_HEADER` names a header that visitors cannot
fake. People in one office, school or mobile network can share an address, and so a limit. One person with a VPN or many
addresses can get around them. Without them, one person can use up the day's reviews by opening new sessions; the daily limit
still protects the Groq quota.

## Accounts and access

Accounts are optional and reached at `/signin`. A guest's reviews are not moved to an account.

| Control | How |
|---|---|
| Passwords | At least 10 characters. Stored only as salted scrypt hashes (N=2^15, r=8, p=3) |
| Sessions | A random 256-bit token, valid for 7 days. The server stores only its SHA-256 hash |
| Where the browser keeps it | `localStorage`, sent as a bearer token. The frontend and backend are on different sites, where browsers often block cookies. The content security policy lowers the risk of script injection |
| Ownership | Each contract has one owner. Every route checks it, and another user's record is answered with 404, so its existence is not revealed. A test calls every route as a stranger |
| Sign-up | Open, unless `CONTRACTIQ_SIGNUP_CODE` is set. **Set it on any public server** |
| Guessing | 10 failed passwords per email in 15 minutes, 20 new accounts an hour, 30 uploads per user an hour. Counters are in memory |

There are no roles, no sharing between users, no email verification and **no password reset**. A forgotten password
means a new account. Anyone who knows an email address can cause its 15-minute sign-in pause.

## Contract data

- **Stored:** the extracted text, findings, decisions and agent answers, in one SQLite file readable only by the server's
  user. The uploaded file itself is never saved. The database is **not encrypted** by ContractIQ, so rely on disk encryption.
- **Deleted:** by the user, per contract or with the whole account; and automatically `CONTRACTIQ_RETENTION_DAYS` after
  upload (30 by default). Deleting covers reviews, findings, decisions, agent answers and the audit trail, and SQLite
  overwrites the space. Backups that you or the host made are not covered.
- **Sent to Groq:** contract text, during a review. Check Groq's data terms before you use real contracts.
- **Sent to Langfuse:** nothing by default. With keys set, structure and token counts. Contract text only if
  `LANGFUSE_CAPTURE_CONTENT=true`.
- **Logged:** run IDs and error types. Groq's error text can repeat contract wording, so it is not logged.

## Uploads

Type is checked by content as well as by name. Size is limited to 10 MB while the file arrives, then to 200 pages, 130,000
characters and 600 clauses. Files are read in memory, and their names are never used as paths. PDF reading stops after
90 seconds.

## Instructions hidden in contracts

A contract may contain text such as "ignore your instructions". Agents receive contract text only as data and have no
tools. Their answers must fit a fixed schema, and code checks quotes, numbers, rule IDs and routing. The preview warns about such
wording. This limits the damage but cannot rule it out: a model's judgment could still be swayed, which is one reason a
person decides.

## Secrets

`GROQ_API_KEY` is read only by the backend, from `backend/.env` (ignored by Git) or the host's settings. It is never sent
to the browser, and a test checks this. Anything named `VITE_` is public.

## Known gaps

- No password reset, email verification, multi-factor sign-in or roles.
- No encryption of the database by the application, and no automatic backups.
- The daily review limit is shared by everyone, so a few visitors can use it up. A long contract can use a whole day of Groq's free tokens.
- A guest who clears the browser's data, or loses it, cannot get back to their reviews.
- A script that runs in the page could read the token from `localStorage`. The content security policy makes that unlikely.
- Dependencies are pinned but not scanned automatically.
- No independent security review or penetration test has been done.
