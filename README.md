# MSignalAI Backend

![FastAPI](https://img.shields.io/badge/FastAPI-009688?style=flat&logo=fastapi&logoColor=white)
![Python](https://img.shields.io/badge/Python_3.11-3776AB?style=flat&logo=python&logoColor=white)
![Google Gemini](https://img.shields.io/badge/Google_Gemini-4285F4?style=flat&logo=google&logoColor=white)
![LangChain](https://img.shields.io/badge/LangChain-000000?style=flat&logo=langchain&logoColor=white)
![Cloud Run](https://img.shields.io/badge/Cloud_Run-4285F4?style=flat&logo=google-cloud&logoColor=white)
[![Backend CI/CD](https://github.com/monodara/MSignalAI-backend/actions/workflows/test.yml/badge.svg)](https://github.com/monodara/MSignalAI-backend/actions/workflows/test.yml)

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
- Estimates a 5-day price range and backtests it, and computes what happened after past signals
  (see below).

## 5-day range and signal history

Both use about two years (500 bars) of daily prices.

**Expected range** (`forecast.py`). Three models give 50% and 80% ranges for the next trading days:
a random walk with constant volatility, EWMA (RiskMetrics) volatility, and ARIMA on log prices as a
benchmark. Each model is backtested walk-forward from bar 250 onward, so at every starting day it only
sees earlier prices. They are compared on coverage (how often the actual close fell inside the range)
and on the 80% interval score, which penalizes both width and misses.

Each model is scored in two variants on the same days: *normal* ranges from normal-distribution
quantiles, and *calibrated* ranges whose edges are the empirical quantiles of the model's own past
standardized errors (only errors already observed on that day, at least 40). Calibration corrects
fat tails, but when volatility rises after a calm period it makes ranges too narrow, so neither is
assumed: the best of the six model/variant pairs by interval score draws the live range. On the
stocks tested so far the normal variant usually wins. For the live range, ARIMA is refitted on the
latest 250 bars, because the backtest keeps the parameters from the first 250. Consecutive 5-day
windows overlap, so the number of independent checks (about 40) is reported next to the coverage.

**Signal history** (`signal_stats.py`). For each signal type (MACD crossovers and zero crosses, RSI
zones, MACD and RSI divergences, Bollinger Band events), the forward 5-day returns after past
occurrences are compared with the base rate over all days, using a binomial test. Because 15 signals
are tested at once, p-values are adjusted with Benjamini–Hochberg, and significance is judged by the
adjusted q-value. Each event is dated on the first day it could have been known:
- MACD divergences need 5 later bars to confirm the price extreme, so they are dated 5 bars later.
- RSI divergences are found by replaying the detector on every prefix of the history.
- Signals with fewer than 8 occurrences are not evaluated.

Both results are passed to the AI analysis with instructions to report sample sizes and
significance, and never to turn them into price targets.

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
| GET | `/stock/{symbol}/forecast?horizon=5` | Expected 50% / 80% price range for the next trading days, with a backtest of three models |
| GET | `/stock/{symbol}/signal_stats?horizon=5` | Forward returns after past occurrences of each signal, next to the base rate |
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
`.github/workflows/test.yml` runs the same commands on every push and pull request, and deploys
`main` only when they pass (see Deployment).

## Deployment

- **Runtime:** Google Cloud Run (`europe-west1`), built from the `Dockerfile`. The container listens
  on `$PORT`.
- **Scaling:** `min-instances=0` so the service costs nothing when idle, and `max-instances=1` to cap
  cost. The first request after an idle period waits for a cold start.
- **Continuous deployment:** `.github/workflows/test.yml` lints and tests every push. On `main`, a
  `deploy` job runs only after the tests pass: it builds the image, pushes it to Artifact Registry,
  deploys it to Cloud Run and checks `/health`. Deploying only a new image keeps the service's
  environment variables and scaling settings. The job authenticates with Workload Identity
  Federation, so no service account key is stored in GitHub. It is skipped until the setup below is
  done.

### One-time setup for the test-gated deploy

Run once with `gcloud` (project `msignalai`, number `718880238768`):

```bash
# 1. A service account for GitHub Actions
gcloud iam service-accounts create github-deployer --project=msignalai \
  --display-name="GitHub Actions deployer"
SA=github-deployer@msignalai.iam.gserviceaccount.com

# 2. Workload Identity Federation, restricted to this repository's main branch
gcloud iam workload-identity-pools create github --project=msignalai --location=global
gcloud iam workload-identity-pools providers create-oidc msignalai-backend \
  --project=msignalai --location=global --workload-identity-pool=github \
  --issuer-uri="https://token.actions.githubusercontent.com" \
  --attribute-mapping="google.subject=assertion.sub,attribute.repository=assertion.repository,attribute.ref=assertion.ref" \
  --attribute-condition="assertion.repository=='monodara/MSignalAI-backend' && assertion.ref=='refs/heads/main'"
gcloud iam service-accounts add-iam-policy-binding "$SA" --project=msignalai \
  --role=roles/iam.workloadIdentityUser \
  --member="principalSet://iam.googleapis.com/projects/718880238768/locations/global/workloadIdentityPools/github/attribute.repository/monodara/MSignalAI-backend"

# 3. Least-privilege roles: deploy this one service, run it as its runtime account, push images
gcloud run services add-iam-policy-binding msignal-ai-backend --region=europe-west1 \
  --member="serviceAccount:$SA" --role=roles/run.developer
gcloud iam service-accounts add-iam-policy-binding \
  718880238768-compute@developer.gserviceaccount.com --project=msignalai \
  --member="serviceAccount:$SA" --role=roles/iam.serviceAccountUser
gcloud artifacts repositories add-iam-policy-binding cloud-run-source-deploy \
  --location=europe-west1 --project=msignalai \
  --member="serviceAccount:$SA" --role=roles/artifactregistry.writer
```

Then, in the GitHub repository under *Settings → Secrets and variables → Actions → Variables*, add:

| Variable | Value |
| --- | --- |
| `WIF_PROVIDER` | `projects/718880238768/locations/global/workloadIdentityPools/github/providers/msignalai-backend` |
| `WIF_SERVICE_ACCOUNT` | `github-deployer@msignalai.iam.gserviceaccount.com` |
| `GAR_REPOSITORY` | Only if your Artifact Registry repository is not `cloud-run-source-deploy` |

After the first successful deploy from GitHub Actions, **disable the Cloud Build trigger** in the
Cloud Console (Cloud Build → Triggers). Otherwise every push is deployed twice, once without tests.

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
