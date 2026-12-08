# MSignalAI Backend

![FastAPI](https://img.shields.io/badge/FastAPI-009688?style=flat&logo=fastapi&logoColor=white)
![Python](https://img.shields.io/badge/Python_3.11-3776AB?style=flat&logo=python&logoColor=white)
![Google Gemini](https://img.shields.io/badge/Google_Gemini-4285F4?style=flat&logo=google&logoColor=white)
![LangChain](https://img.shields.io/badge/LangChain-000000?style=flat&logo=langchain&logoColor=white)
![Cloud Run](https://img.shields.io/badge/Cloud_Run-4285F4?style=flat&logo=google-cloud&logoColor=white)
[![Backend tests](https://github.com/monodara/MSignalAI-backend/actions/workflows/test.yml/badge.svg)](https://github.com/monodara/MSignalAI-backend/actions/workflows/test.yml)

The API behind [MSignalAI](https://github.com/monodara/MSignalAI-frontend), a portfolio project that
turns technical indicators, quarterly fundamentals and recent news into rule-based signals and asks
Gemini to explain them.

**Live demo:** https://monodara.github.io/MSignalAI-frontend/ ·
**Screenshots and overview:** [frontend README](https://github.com/monodara/MSignalAI-frontend#readme)

## What it does

- Fetches daily prices (Twelve Data), quarterly statements (Financial Modeling Prep) and news (Tavily).
- Computes MACD, RSI and Bollinger Bands, including crossovers, divergences, squeezes and band walks.
- Maps indicators, financial ratios and news into a `StockState` with fixed rules
  (`technical_state_rules.py`, `fundamental_state_rules.py`, `news_state_rules.py`).
- Classifies news into structured events with Gemini and drops articles unrelated to the company.
- Generates an AI analysis from the `StockState` using a fixed JSON schema.
- Runs a LangChain chat agent whose tools are ticker search, the stock state and the analysis.

## API

Interactive docs are served at `/docs`.

| Method | Path | Description |
| --- | --- | --- |
| GET | `/health` | Health check; includes the Cloud Run revision |
| GET | `/market_etfs` | SPY, QQQ, DIA, IWM with daily change and the last 30 closes |
| GET | `/search_stock?keyword=` | Symbol search |
| GET | `/stock/{symbol}/price?interval=` | OHLCV series |
| GET | `/stock/{symbol}/quote` | Latest daily close, change and recent closes |
| GET | `/stock/{symbol}/macd` · `/rsi` · `/bollinger` | Indicator series and markers |
| GET | `/stock/{symbol}/fundamental` | Statements, calculated metrics and fundamental state |
| GET | `/stock/{symbol}/news?time_range_days=` | News events classified by AI |
| GET | `/stock/{symbol}/state?timeframe=` | Rule-based state the AI analysis is based on |
| GET | `/agent/analyze?symbol=&timeframe=` | AI analysis, cached for an hour |
| GET | `/agent/cached_analysis?symbols=A,B` | Cached analyses only; never calls the model |
| POST | `/chat/send_message` | Chat. JSON body: `user_message`, `session_id`, optional `history` |

## Configuration

Settings are read from environment variables (or a `.env` file locally).

| Variable | Required | Default | Purpose |
| --- | --- | --- | --- |
| `TWELVE_DATA_API_KEY` | yes | | Prices and symbol search |
| `FMP_API_KEY` | yes | | Financial statements |
| `TAVILY_API_KEY` | yes | | News search |
| `GEMINI_API_KEY` | yes | | Gemini |
| `GEMINI_MODEL` | no | `gemini-2.5-flash` | News classification and chat |
| `GEMINI_ANALYSIS_MODEL` | no | `gemini-3-flash-preview` | Stock analysis; falls back to `GEMINI_MODEL` when its daily quota is used up |
| `REDIS_URL` | no | | e.g. `redis://:password@host:6379/0`; takes precedence over the fields below |
| `REDIS_HOST`, `REDIS_PORT`, `REDIS_PASSWORD`, `REDIS_DB` | no | `localhost`, `6379`, none, `0` | Redis connection |
| `CORS_ORIGINS` | no | `http://localhost:3000`, `https://monodara.github.io` | JSON list or comma-separated |
| `LOG_LEVEL` | no | `INFO` | Python log level |

Redis is optional. If it is unreachable, the cache falls back to a bounded in-memory store and
retries Redis every 30 seconds.

## Running locally

Requirements: Python 3.11 (the version used in the Docker image).

```bash
python -m venv venv
source venv/bin/activate          # Windows: venv\Scripts\activate
pip install -r requirements-dev.txt
uvicorn app.main:app --reload --port 8000
```

The API is then at `http://localhost:8000` and the docs at `http://localhost:8000/docs`.

## Tests

```bash
ruff check app tests --select F,E9
pytest
```

The tests use dummy API keys and fake every external service, so they make no network calls.
`.github/workflows/test.yml` runs the same commands on every push and pull request.

## Deployment

- **Runtime:** Google Cloud Run (`europe-west1`), built from the `Dockerfile`. The container listens
  on `$PORT`.
- **Scaling:** `min-instances=0` so the service costs nothing when idle, and `max-instances=1` to cap
  cost. The first request after an idle period waits for a cold start.
- **Continuous deployment:** Cloud Build builds and deploys every push to `main`. The GitHub Actions
  test workflow reports results but does not gate the deployment.

## Project structure

```
app/
├── api/endpoints/   # stock, market, agent and chat routes
├── cache/           # Redis cache with in-memory fallback; single_flight for duplicate requests
├── config/          # Environment settings
├── database/        # SQLite storage for prices and statements
├── schemas/         # Pydantic models (StockState, chat requests)
├── services/        # Providers, indicators, state rules, Gemini and the chat agent
└── main.py          # FastAPI app, CORS, lifespan
tests/               # pytest suite
```

## Known limitations

- Prices are end-of-day data from free API tiers.
- Chat memory is kept in process (`InMemorySaver`). The frontend sends recent history so a
  conversation can be restored after a restart.
- SQLite lives inside the container and is reset on every new instance; it is only a local store
  next to the cache.
