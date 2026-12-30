# Deployment

Backend on Render, frontend on Vercel, both from one private GitHub repository.

## 1. Render: New > Web Service

| Setting | Value |
|---|---|
| Language | Python 3 |
| Root Directory | `backend` |
| Build Command | `pip install -r requirements.txt` |
| Start Command | `uvicorn app.main:create_app --factory --host 0.0.0.0 --port $PORT` |
| Health Check Path | `/api/health` |
| Instances | 1. Reviews live in memory, so two instances would not share them |

| Environment variable | Value |
|---|---|
| `PYTHON_VERSION` | `3.14.10` |
| `GROQ_API_KEY` | your key |
| `GROQ_MODEL` | `openai/gpt-oss-20b` |
| `GROQ_REASONING_EFFORT` | `low`. This model and effort are the pair the full Track B review was checked with |
| `CONTRACTIQ_MAX_RUNS_PER_DAY` | `2` |
| `CONTRACTIQ_ALLOWED_ORIGINS` | the Vercel address, added in step 3 |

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

## Limits

- **There is no login.** Anyone with the link can use your Groq quota and read every contract uploaded. Use sample
  contracts only.
- A Render restart, redeploy or sleep erases all reviews. Free services sleep after 15 idle minutes and take about a
  minute to wake.
