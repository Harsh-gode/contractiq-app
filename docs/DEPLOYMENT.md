# Deployment

Backend on Render, frontend on Vercel, both from one GitHub repository. **The version described here has not been deployed yet.**
Update the backend first and the frontend straight after: the progress page needs fields that the earlier backend does not send.

## 1. Render: New > Web Service

| Setting | Value |
|---|---|
| Language | Python 3 |
| Root Directory | `backend` |
| Build Command | `pip install -r requirements.txt` |
| Start Command | `uvicorn app.main:create_app --factory --host 0.0.0.0 --port $PORT --workers 1` |
| Health Check Path | `/api/health` |
| Instances | 1, with one worker. Each process keeps its own copy of the records, so a second would not see them |

| Environment variable | Value |
|---|---|
| `PYTHON_VERSION` | `3.14.10` |
| `GROQ_API_KEY` | your key |
| `GROQ_MODEL` | `openai/gpt-oss-20b` |
| `GROQ_REASONING_EFFORT` | `low`. This model and effort are the pair the full Track B review was checked with |
| `CONTRACTIQ_MAX_RUNS_PER_DAY` | `2` |
| `CONTRACTIQ_REVIEW_TIMEOUT_MINUTES` | optional, `60` by default |
| `CONTRACTIQ_ALLOWED_ORIGINS` | the Vercel address, added in step 3 |
| `CONTRACTIQ_SIGNUP_CODE` | an invitation code for accounts. Without it anyone can create one. Guests do not need it |
| `CONTRACTIQ_GUEST_RUNS_PER_DAY` | optional, `2` by default: reviews per guest per day |
| `CONTRACTIQ_CLIENT_IP_HEADER` | `CF-Connecting-IP`, after the test below |
| `CONTRACTIQ_DATABASE` | a path on a persistent disk, such as `/var/data/contractiq.db`. See "Keeping data" |
| `CONTRACTIQ_RETENTION_DAYS` | optional, `30` by default |

Or choose **New > Blueprint**, which reads the same settings from `render.yaml`.

## 2. Vercel: Add New > Project

| Setting | Value |
|---|---|
| Root Directory | `frontend` |
| Framework Preset | Vite |
| Build, output and install settings | leave as they are; `vercel.json` sets them |
| Node.js Version | 26.x |
| Environment variable `VITE_API_BASE_URL` | the Render address, without `/api` |

The address is built into the site, so redeploy after changing it.

## 3. Connect them

Set `CONTRACTIQ_ALLOWED_ORIGINS` on Render to the exact Vercel address, such as `https://contractiq.vercel.app`. Render
redeploys. Vercel preview addresses differ and are blocked unless added, separated by commas.

## Limits per visitor address

Render's proxy passes on whatever a visitor writes in `X-Forwarded-For`, so never use that. Render is reported to sit behind
Cloudflare, which sets `CF-Connecting-IP`, but Render does not document this. So test it after setting the variable. This sends
12 requests with made-up addresses, and uses no Groq quota:

```
for i in $(seq 1 12); do curl -s -o /dev/null -w "%{http_code} " -X POST -H "CF-Connecting-IP: 198.51.100.$i" https://YOUR-BACKEND/api/guest; done
```

Two results are safe: ten `201` and then `429` (the made-up address was replaced), or only `403` (it was refused). Twelve `201`
mean that visitors can fake it: remove the variable. Your own network cannot open new sessions for an hour afterwards.

## Keeping data

**Render's free plan deletes local files at every restart, redeploy and sleep, and it sleeps after 15 idle minutes.** On that
plan all accounts and reviews disappear each time. To keep them you need a paid Render instance with a persistent disk:

1. Add a disk mounted at `/var/data`. Check the current price on Render first.
2. Set `CONTRACTIQ_DATABASE=/var/data/contractiq.db`.
3. Keep one instance and one worker. A service with a disk stops briefly during each deploy.

To back up, copy the file while the service is stopped. Moving to several workers needs a shared database such as Postgres,
and that is not built.

## Checklist

Before:

- [ ] `python -m pytest -n 4`, all four browser checks and `npm run build` pass.
- [ ] `git status` and `git diff --cached` show no `.env`, `.db` or key.
- [ ] A full live check has been run and its verdicts read by a person.
- [ ] You have decided about the disk and set `CONTRACTIQ_SIGNUP_CODE`.
- [ ] You have noted the commit now running on Render and on Vercel, for a rollback.

Deploy, at a time when no review is running:

1. Render: set the variables, deploy, and wait for `/api/health` to answer `"status": "ok"`.
2. Vercel: deploy straight after. The address and `VITE_API_BASE_URL` stay as they are.

After:

- [ ] `/api/health` shows `ai_configured: true` and `signup_code_required: true`.
- [ ] `/api/runs` without a session answers 401, and `/docs` shows no API description.
- [ ] Without signing up, review the sample, record a decision, download the report, delete the contract.
- [ ] With a disk: restart the service and sign in again with the same account.
- [ ] Groq's usage page shows about the expected number of requests.

## Rollback

1. Vercel: **Deployments**, choose the previous one, **Promote to Production**. Each deployment has the backend address of its
   build inside it, so the earlier site calls the earlier backend again.
2. If `VITE_API_BASE_URL` was changed, set it back, or the next build will use the new backend.
3. Only if the same Render service was updated: **Events**, choose the previous deploy, **Rollback**. If the new version runs as
   a separate service, leave the old one as it is.

The new frontend needs the new backend, so never roll back the backend alone.

**With a disk, back up the database file before every update.** An earlier version does not start with a file that a later one has
written to, because it does not know the newer fields. Give it the backup, or an empty file through `CONTRACTIQ_DATABASE`. Never
let two services or versions use one file. On the free plan there is no file to protect: each deploy starts empty.

## Limits

- Free services take about a minute to wake. An open progress page keeps the service awake; closing it can interrupt a
  running review, which then has to be resumed, or started again if the data was lost.
- Groq limits belong to the organisation, not the key. A new key in the same organisation shares the same quota.
- `SECURITY.md` lists what is missing before use with confidential contracts.
