# Pixel Trading Floor

A retro 16-bit trading floor where four Claude agents sit at their own desks, watch live crypto markets and report to each other in real time.

| Desk | Model | What it does | When it runs |
|---|---|---|---|
| News Desk | Claude Haiku 5.5 | Reads RSS headlines, removes duplicates, tags tickers, sentiment (BULLISH / BEARISH / NEUTRAL) and impact, writes a one-sentence summary | Every 60 s, but only calls Claude for **new** headlines, in one batch |
| Crypto Desk | Claude Haiku 5.5 | Python works out 15m / 1h / 24h moves, round-number level breaks and volume spikes. Haiku turns each event into a short trader callout | Every 20 s price poll. Claude is only called when an event fires (with cooldowns) |
| Risk Desk | Claude Sonnet 5.5 | Checks a fast move against recent headlines. Labels it NEWS_DRIVEN / LIQUIDITY_SWEEP / ANOMALY and gives a severity from LOW to CRITICAL | Only when woken: a >2.5% move in 15 min, or a HIGH-impact headline |
| Analyst Desk | Claude Opus 5.5 | Reads the last 24 h from SQLite and writes the Morning Brief (Market Overview, Key Catalysts, Risk Radar, Watchlist) | Daily at 07:00 (Zurich time by default) or when you press the button |

Each desk's system prompt is sent with prompt caching (`cache_control: ephemeral`). Every call is forced to use a tool, so answers always come back as clean JSON. The inspector drawer shows each desk's tokens and dollar cost.

## Directory structure

```
pixel-trading-floor/
├── README.md
├── backend/
│   ├── .env.example        # only ANTHROPIC_API_KEY is required
│   ├── requirements.txt
│   ├── database.py         # SQLite (aiosqlite): headlines, prices, alerts, briefs, desk logs
│   ├── data_feeds.py       # CoinGecko → Binance → simulation fallback; RSS via feedparser; event detection maths
│   ├── agents.py           # the four desks: models, cached prompts, tools, cost tracking, rule-based fallbacks
│   ├── orchestrator.py     # event-driven loops, risk wake-ups, brief scheduler, shock drill, pause/resume
│   └── main.py             # FastAPI REST + WebSocket broadcaster (also serves the built frontend)
└── frontend/
    ├── index.html
    ├── package.json
    ├── tsconfig.json
    ├── vite.config.ts      # proxies /api and /ws to the backend on :8000
    └── src/
        ├── main.tsx
        ├── index.css               # Tailwind v4 theme, pixel buttons, CRT scanlines
        ├── types.ts
        ├── useFloor.ts             # WebSocket state + auto-reconnect
        ├── App.tsx                 # layout, controls bar, price table, risk radar, news wire
        └── components/
            ├── TradingFloorCanvas.tsx  # procedural pixel art, avatars, speech bubbles, animations
            ├── DeskInspector.tsx       # side drawer: live terminal, model badge, token/cost tracker, system prompt
            └── MorningBriefModal.tsx   # newspaper-style brief
```

## Requirements

- Python 3.11 or newer
- Node.js 20.19+ or 22+
- An Anthropic API key from https://platform.claude.com. API usage is billed separately from a Claude.ai subscription, so add a few dollars of credit.

## Run it (two terminals)

**Terminal 1: backend**

macOS / Linux:
```bash
cd pixel-trading-floor/backend
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # then open .env and paste your key
uvicorn main:app --reload --port 8000
```

Windows (PowerShell):
```powershell
cd pixel-trading-floor\backend
py -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy .env.example .env      # then open .env and paste your key
uvicorn main:app --reload --port 8000
```

**Terminal 2: frontend**
```bash
cd pixel-trading-floor/frontend
npm install
npm run dev
```

Open **http://localhost:5173**.

### One-server mode (optional)
```bash
cd frontend && npm run build
cd ../backend && uvicorn main:app --port 8000
```
Then open http://localhost:8000. FastAPI serves the built UI itself.

## Using it

- **Simulate Market Shock** knocks 4–6% off BTC, ETH or SOL (and smaller amounts off the others) and injects a fake "BREAKING (SIMULATED)" headline. Within a few seconds the Crypto Desk calls it out, the News Desk tags it HIGH, the Risk Desk's beacon flashes and they walk a memo over to the Analyst. Drill items are labelled DRILL everywhere.
- **Generate Morning Brief** has Opus read the last 24 h and opens the newspaper when it's done.
- **Pause / Resume Floor** stops all polling and agent calls.
- **Click any desk** to open its live terminal, model, token and cost tracker, and system prompt.
- **CRT** toggles the scanline effect.

## Costs (prices checked December 2026, per million tokens)

| Model | Input | Output | Cache write (5 min) | Cache read |
|---|---|---|---|---|
| Haiku 5.5 | $0.10 | $0.50 | $0.125 | $0.01 |
| Sonnet 5.5 | $2.00 | $10.00 | $2.50 | $0.10 |
| Opus 5.5 | $4.00 | $20.00 | $5.00 | $0.20 |

These are hard-coded in `backend/agents.py` (`PRICING`) for the cost tracker. Update them if Anthropic changes prices. Rough guide: a quiet hour costs well under a cent, and a Morning Brief is a few cents. The cache only works if a desk is called again within 5 minutes, so desks that sleep for long stretches (Risk, Analyst) mostly pay full input price. That's fine at these volumes.

## Settings (`backend/.env`, all optional)

`NEWS_MODEL`, `CRYPTO_MODEL`, `RISK_MODEL`, `ANALYST_MODEL`, `PRICE_POLL_SECONDS` (20), `NEWS_POLL_SECONDS` (60), `MOVE_THRESHOLD_PCT` (2.5), `MOVE_WINDOW_MINUTES` (15), `BRIEF_HOUR` (7), `TIMEZONE` (Europe/Zurich).

## Things to know

- **No API key?** The floor still runs in **RULES MODE**: keyword sentiment, template callouts and a template brief. The header shows it, so you can test the UI for free.
- **Price fallbacks:** CoinGecko first, then Binance. If both are unreachable, prices switch to a clearly labelled random-walk simulation. CoinGecko's free tier rate-limits, so keep `PRICE_POLL_SECONDS` at 15 or above. Binance's API is blocked in some countries.
- **The 15-minute move needs history.** Right after start-up, the "15m" column compares against the oldest price collected so far.
- Data is stored in `backend/trading_floor.db`. Delete it to start fresh.
- This is a learning and demo project, not trading advice.
