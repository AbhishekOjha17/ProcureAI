# Countercheck API

FastAPI backend: 4 agents (15 skills) + Conductor, all in one process. REST for the web app, MCP for outside agents.
How it all fits together: `../documentation/SYSTEM_ARCHITECTURE.md`.

## Run it locally (Windows, PowerShell)

```powershell
cd C:\Users\abhis\OneDrive\Desktop\hackathon\kayaai\maincodebase\api
conda activate .\.venv            # or: .venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt

copy .env.example .env            # then open .env and paste your Neon DIRECT connection string into DATABASE_URL
python -m app.db.migrate          # creates the tables         -> "schema ok: 29 tables, pgvector=yes"
python -m seed.load               # loads the demo tender       -> prints the package id and a one-time MCP API key
python -m pytest                  # 4 quick checks, no database needed
uvicorn app.main:app --reload     # http://localhost:8000/docs
```

`seed.load` wipes and reloads all demo rows. Save the MCP API key it prints; it is shown once.

Demo logins (password = `DEMO_PASSWORD` in `.env`, default `countercheck-demo`):
`buyer@countercheck.demo` (Procurement manager, can approve), `engineer@…`, `site@…` (no prices, no Cartel Lens), `admin@…`.

## Try the demo story in /docs

1. `POST /api/v1/auth/login` → copy `access_token` → click **Authorize** → paste it.
2. `GET /api/v1/packages` → copy the package `id`.
3. `POST /api/v1/jobs` with `{"template": "check_bids", "args": {"package_id": "<id>"}}`.
4. `GET /api/v1/jobs/{job_id}` → 3 steps done. Cartel Lens flags pair **A–C**; One Question: B 61% vs A 39%.
5. `GET /api/v1/approvals` → approve the `send_question` → the question goes to vendor B (once, even if you click twice).
6. `POST /api/v1/inbound/email` with `{"package_id": "<id>", "vendor_short": "B", "body": "We will try to include it, should be fine."}` → hedge 0.99, not accepted.
7. Same with `"Confirmed in writing: testing and commissioning is extra at INR 3,40,000."` → accepted, B 100%.
8. `POST /api/v1/jobs` with `{"template": "watch_orders"}` → PPO vs rule-based on 3 open POs.
9. `GET /api/v1/jobs/{job_id}/spans` → what the Anatomy page draws. `GET /api/v1/ledger/verify` → hash chain ok.

## MCP

Endpoints: `/mcp/auditor/mcp`, `/mcp/tracker/mcp`, `/mcp/conductor/mcp` (run_job, get_job), `/mcp/scout/mcp`, `/mcp/receiver/mcp`.
Send the key in the `x-api-key` header. Test with the MCP Inspector: `npx @modelcontextprotocol/inspector`,
transport "Streamable HTTP", URL `http://localhost:8000/mcp/auditor/mcp`, header `x-api-key: <key>`.

## What runs where

| Folder | What |
| --- | --- |
| `app/harness/core.py` | `@skill`, Envelope, permission check, trace spans, ledger |
| `app/skills/auditor/` | bid_leveling, cartel_lens, one_question (+ `bidparse.py`: PDF → lines, sentences, metadata, pair features) |
| `app/skills/tracker/` | next_action (PPO) + labelled stubs |
| `app/models/runtime.py` | loads `../models/*` (LightGBM, ONNX, JSON); self-tests against notebook outputs |
| `app/llm/router.py` | mask → cache → Groq 120b → Groq 20b → Gemini → replay → template fallback |
| `app/jobs/runner.py` | Conductor templates, job loop (SKIP LOCKED), outbox (send once), herald |
| `app/api/routes.py` | REST + SSE |
| `app/mcp/servers.py` | one MCP server per agent |
| `seed/` | demo PDFs (`make_pdfs.py`) and loader (`load.py`) |

Without `GROQ_API_KEY`/`GEMINI_API_KEY` everything still runs: drafted text falls back to a template and is marked `fallback_used: true`.
