<p align="center">
  <img src="web/public/precureai-logo.png" alt="ProcureAI" width="320">
</p>
 
<p align="center">
  <b>Vendors make claims. ProcureAI checks the record.</b><br>
  Six AI agents that run a big equipment purchase from the first bid to the day it reaches site.
</p>
 
<p align="center">
  Kaya AI Grand Challenge, Edition 2, Track 3
</p>
 
---
 
## Demo video
[![Watch the video](https://img.youtube.com/vi/OhuhqO_kMqQ/0.jpg)](https://youtube.com)

**▶ Watch the 5-minute demo:** https://youtu.be/OhuhqO_kMqQ
 
---
 
## The problem
 
A contractor buying switchgear, busducts or cables collects bids from several vendors. Three things keep going wrong:
 
1. **The wrong vendor wins.** Bids arrive as messy PDFs in different units. Some vendors quietly agree on prices, and others leave out a clause from the spec. Someone has to catch all of this by hand.
2. **Orders arrive late.** Vendors promise a date and miss it, and nobody notices until the site is waiting.
3. **Nobody knows who to chase first.** A team with 40 open orders has time to chase 5, so they chase whoever shouted last.
 
ProcureAI reads every bid, checks it, recommends a vendor with the evidence attached, and then watches the order until delivery. A person approves every email, award and other step that can't be undone.
 
---
 
## The six agents
 
<table>
  <tr>
    <td align="center" width="140"><img src="web/public/agents/conductor.png" width="72"><br><b>Conductor</b></td>
    <td>Plans multi-step jobs, hands work to the other agents, picks up where it left off after a restart, and answers "Ask the data" questions with charts.</td>
  </tr>
  <tr>
    <td align="center"><img src="web/public/agents/auditor.png" width="72"><br><b>Auditor</b></td>
    <td>Reads bids from uploads and Gmail, levels prices, checks the spec clause by clause, runs Cartel Lens, writes the one question worth asking a vendor, and builds the award card.</td>
  </tr>
  <tr>
    <td align="center"><img src="web/public/agents/tracker.png" width="72"><br><b>Tracker</b></td>
    <td>Watches every open order: forecasts arrival, finds the critical path, ranks who to chase, drafts polite or firm follow-ups, and checks vendors' price-rise claims.</td>
  </tr>
  <tr>
    <td align="center"><img src="web/public/agents/scout.png" width="72"><br><b>Scout</b></td>
    <td>Finds new vendors on the web, looks up each bidder's public track record, and reads long PDFs page by page.</td>
  </tr>
  <tr>
    <td align="center"><img src="web/public/agents/herald.png" width="72"><br><b>Herald</b></td>
    <td>Tells the right person: approval cards, alerts and a morning digest on Telegram and email.</td>
  </tr>
  <tr>
    <td align="center"><img src="web/public/agents/receiver.png" width="72"><br><b>Receiver</b></td>
    <td>The front door for people. Handles Telegram messages and voice notes, and checks deliveries when they arrive.</td>
  </tr>
</table>
 
Each agent has its own skills, its own schedule and its own MCP server. A job is a small graph of skills, and every step is written to a ledger so you can replay it later.
 
---
 
## System architecture
 
<p align="center">
  <img src="web/public/ProcureAI%20End-to-End%20System%20Architecture.png" alt="ProcureAI end-to-end system architecture" width="100%">
</p>
 
---
 
## Features
 
### Bids and vendors
 
- **Bids by email.** Vendors email their bid PDF. A Gmail poller matches it to the right package and vendor, files it, and pings Telegram.
- **PDF reading that doesn't give up.** Tables are parsed first, then an LLM reads the text, and Gemini vision handles scans and odd layouts.
- **Bid leveling.** Every bid on the same units and scope, with the items each vendor left out priced in.
- **Spec compliance.** Every clause of the spec checked against every bid. Click a cell to see the exact words from the bid.
- **Cartel Lens.** A LightGBM model scores every pair of vendors for collusion, using signals like prices that move together, PDFs created minutes apart, the same PDF author and the same spelling mistakes. SHAP shows why each pair was flagged.
- **One Question.** Finds the single question to a vendor that most reduces the chance of picking the wrong bid.
- **Track record.** Web search for each bidder's public record, with source links. If nothing turns up, it says "No public record found".
- **Award card.** All checks on one card, with a recommendation or "do not award yet". Approving it creates the purchase order, and Tracker starts watching it.
 
### Orders and delivery
 
- **Lead-time forecast.** An arrival range (P10 to P90) for each order, drawn against the vendor's promise and the need-by date.
- **Schedule DAG and critical path.** NetworkX finds the chain of steps with zero slack, so you can see which late order delays the whole project.
- **Follow-up priority.** Every order gets a score out of 100 and a tier (aggressive, steady or relaxed) that sets how often and how firmly Tracker chases.
- **Next-action policy.** A PPO policy trained on Kaggle and run as ONNX picks the next step for each order, from wait and follow up to escalate, expedite or switch vendor.
- **Price-rise check.** When a vendor claims a material price went up, the claim is checked against public FRED price data.
- **Driver tracking.** The driver shares their location through a Telegram link or a web page. The map shows distance and ETA to site, plus a weather risk from Open-Meteo.
 
### Seeing and asking
 
- **Command center.** KPIs, agents at work, and what needs you today.
- **Ask the data.** Type a question in plain English. Groq writes Python, the code runs in an E2B sandbox, and you get a chart and a table back.
- **Anatomy and Replay.** See any job as swimlanes per agent, and replay how a decision was reached.
- **Costs and ops.** LLM calls per provider, quotas, and a map of which agent used which skill.
- **Agents page.** Set when each agent wakes up, and read the log of what it did.
- **Access.** Decide which role can use which tool.
- **MCP.** Make an API key and connect any agent to Claude, Cursor or ChatGPT with one command.
 
---
 
## Models
 
All models were trained in Kaggle notebooks (`model-training-notebooks/`). The app only loads the finished files from `models/`.
 
| Model | What it does | Result |
| --- | --- | --- |
| Cartel Lens (LightGBM) | Scores a pair of bids for collusion from 9 pair features, calibrated, explained with SHAP | ROC-AUC 0.978 on 50,466 pairs, grouped 5-fold CV |
| Next action (PPO, ONNX) | 12 order inputs → 1 of 7 actions | 85.6% on time in its environment, against 64.4% for fixed rules |
| Hedge classifier (logistic regression) | Marks vague vendor replies such as "we will try our best" | AUC 0.957 on held-out phrasing |
 
---
 
## Tech stack
 
| Layer | What we use |
| --- | --- |
| Web | Next.js 16, React 19, TypeScript |
| API | FastAPI, Uvicorn, Pydantic |
| Database | Neon Postgres with pgvector, asyncpg |
| Agents | Our own skill harness, job DAG runner and scheduler |
| MCP | One server per agent (`mcp` 2.x) |
| LLM and vision | Groq (gpt-oss-120b and 20b), Gemini 2.5 Flash, Google Vision |
| Trained models | LightGBM, ONNX Runtime, SHAP |
| Maths | NumPy, NetworkX |
| Tools | E2B sandbox, Tavily search, FRED, Open-Meteo |
| Messaging | Gmail API, Telegram Bot API, Sarvam and Deepgram for voice notes |
| Hosting | Vercel (web), Render (API), Neon (database) |
 
---
 
## Setup guide
 
### What you need
 
- Python 3.12
- Node.js 20 or newer
- A free [Neon](https://neon.tech) Postgres database
- A [Groq](https://console.groq.com) API key (the app still runs without one and uses template text instead)
 
Every other key is optional. Each feature shows "off" until its key is set.
 
### 1. Clone the repo
 
```bash
git clone https://github.com/AbhishekOjha17/ProcureAI.git
cd ProcureAI
```
 
### 2. Start the API
 
```bash
cd api
python -m venv .venv
# Windows:  .venv\Scripts\activate
# Mac/Linux: source .venv/bin/activate
pip install -r requirements-dev.txt
 
cp .env.example .env        # Windows: copy .env.example .env
```
 
Open `api/.env` and fill in at least:
 
| Key | Where to get it |
| --- | --- |
| `DATABASE_URL` | Neon → your project → Connect → copy the **direct** (not pooled) string |
| `GROQ_API_KEY` | console.groq.com → API Keys |
| `JWT_SECRET`, `MCP_ADMIN_KEY` | Any long random strings |
| `DEMO_PASSWORD` | Password for the demo users |
| `CORS_ORIGINS` | `http://localhost:3000` |
 
Then create the tables, load the demo data and start the server:
 
```bash
python -m app.db.migrate      # creates the tables
python -m seed.load           # loads the demo tender and prints a one-time MCP API key
uvicorn app.main:app --reload # http://localhost:8000/docs
```
 
Save the MCP key that `seed.load` prints. It is shown only once.
 
### 3. Start the web app
 
```bash
cd ../web
npm install
cp .env.example .env.local    # set API_BASE_URL=http://localhost:8000
npm run dev                   # http://localhost:3000
```
 
### 4. Log in
 
| User | Role |
| --- | --- |
| `buyer@countercheck.demo` | Procurement manager, can approve awards and emails |
| `admin@countercheck.demo` | Admin, manages MCP keys and access |
| `engineer@countercheck.demo` | Engineer |
| `site@countercheck.demo` | Site team (no prices, no Cartel Lens) |
 
The password is the `DEMO_PASSWORD` you set (default `countercheck-demo`).
 
### 5. Optional integrations
 
| Feature | Keys in `api/.env` |
| --- | --- |
| Gemini vision for scanned PDFs | `GEMINI_API_KEY`, `GEMINI_MODEL` |
| Bids and replies by email | Run `python -m scripts.gmail_auth` once to fill the four `GMAIL_*` keys. Set `EMAIL_ALLOWED_TO` to your own test addresses |
| Vendor search and track record | `TAVILY_API_KEY` |
| Ask the data, page-by-page PDF reading | `E2B_API_KEY` |
| Price-rise check | `FRED_API_KEY` |
| Telegram agents and driver tracking | `TELEGRAM_BOT_TOKEN`, `TELEGRAM_WEBHOOK_SECRET`, `PUBLIC_BASE_URL` |
| Voice notes | `SARVAM_API_KEY` or `DEEPGRAM_API_KEY` |
 
Emails only ever go to addresses listed in `EMAIL_ALLOWED_TO`, so a test run can't mail a real vendor.
 
### 6. Connect an agent over MCP
 
Each agent runs at `http://localhost:8000/mcp/<agent>/mcp` (conductor, auditor, tracker, scout, receiver). Send your key in the `x-api-key` header. For example, with Claude Code:
 
```bash
claude mcp add --transport http procureai-auditor http://localhost:8000/mcp/auditor/mcp \
  --header "x-api-key: <your key>"
```
 
You can also make and revoke keys on the MCP page in the web app.
 
### 7. Run the tests
 
```bash
cd api
python -m pytest
```
 
### Deploy
 
- **API on Render:** New → Blueprint → pick this repo. `render.yaml` sets it up; fill in the keys marked `sync: false` in the dashboard.
- **Web on Vercel:** import the `web` folder and set `API_BASE_URL` to your Render URL.
- **Database:** your Neon project.
 
---
 
## Project layout
 
```
api/                        FastAPI app, agents, skills, MCP servers, tests
  app/skills/               auditor, tracker, scout, conductor skills
  app/integrations/         Gmail, Telegram, tracking, web search, sandbox
  app/mcp/                  one MCP server per agent
  seed/                     demo tender and loader
web/                        Next.js app
  public/agents/            agent logos
models/                     trained model files loaded by the API
model-training-notebooks/   Kaggle notebooks used for training
documentation/              detailed design, testing guide, architecture notes
```
 
More detail is in [`documentation/`](documentation/): the full feature guide, system architecture, technical design, model training and testing guide.
 
---
 
## Team
 
Built for the Kaya AI Grand Challenge, Edition 2.
 
