# finoloai-app

The **Finolo AI backend**: a FastAPI service with user accounts, a Groww connection, portfolio risk analytics,
a stock screener and a Strategy Lab. The analytics come from
[`finolo-engine`](https://github.com/FinoloAI/finoloai-ml); the web UI is
[finoloai-dashboard](https://github.com/FinoloAI/finoloai-dashboard); deployment lives in
[finoloai-infra](https://github.com/FinoloAI/finoloai-infra).

## Features

| Area | Endpoints | Notes |
|---|---|---|
| Accounts | `POST /api/auth/signup · login · logout · logout-all · change-password`, `GET/PATCH/DELETE /api/auth/me` | argon2id hashes; HttpOnly, SameSite=Lax session cookie (JWT with a per-user version, so password changes revoke sessions); rate-limited |
| Groww | `GET /api/groww/status`, `POST/DELETE /api/groww/connect`, `POST /api/groww/demo` | Users paste their own Groww Trade API TOTP token + secret (or API key + secret). Credentials are verified live, then **encrypted at rest** (Fernet). Read-only: only `/v1/holdings/user` is called |
| Holdings | `GET /api/portfolio/holdings`, `POST /api/portfolio/sync` | Access tokens are cached and refreshed after Groww's 06:00 IST rollover or on a 401 |
| Portfolio analytics | `GET /api/portfolio/analytics?lookback_days=` | Beta, realised and GARCH volatility, drawdown, correlation matrix, risk contribution, sector mix, growth vs NIFTY 50. **Descriptive only** |
| Screener | `GET /api/screener/meta`, `GET /api/screener?filters=beta::1,sharpe:0.5:&sort=…` | The user sets every filter and the sort. NIFTY 50 metrics are computed on data **lagged by `PUBLIC_DATA_LAG_DAYS`** |
| Strategy Lab | `GET /api/lab/meta`, `POST /api/lab/runs`, `GET /api/lab/runs[/{id}]` | Replays the Bearish_Test2 models on a past period and measures what each selection rule did next. Runs in the worker; periods must end before the data lag |
| Health | `GET /api/health` | Checks the database connection |

### Why there are no recommendations

Without SEBI Research Analyst / Investment Adviser registration, Finolo must not tell users what to buy,
sell or hold. So:

- the API returns no signals, ratings, targets or forecasts on current data;
- model scoring runs only inside the Strategy Lab, on past periods;
- market-wide data (screener, lab) is delayed by `PUBLIC_DATA_LAG_DAYS`. The default is 90 days, from SEBI's January 2025
  circular. A 2026 circular reportedly changes this to 30 days from 1 July 2026; confirm on sebi.gov.in before lowering it.

This is an engineering safeguard, not legal advice. Have a securities lawyer review the product, and check
that Groww's Trade API terms allow a third-party service to hold users' credentials.

## Run locally

```bash
python -m venv .venv && . .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt                  # add -r requirements-ml.txt for LSTM models
cp .env.example .env                                  # set ENCRYPTION_KEY (command in the file)
uvicorn app.main:app --reload --port 8000             # RUN_WORKER_IN_API=true processes lab runs in-process
```

To develop the engine and app together: `pip install -e ../finoloai-ml`.

API docs: <http://localhost:8000/api/docs> (disabled in production).

```bash
pytest -q                                             # offline; market data and Groww are mocked
alembic revision --autogenerate -m "..."              # after changing app/models.py
```

## Configuration

See `.env.example` for local development and `finoloai-infra/.env.example` for production. In production
(`ENVIRONMENT=production`) the API refuses to start unless `JWT_SECRET` is at least 32 characters,
`ENCRYPTION_KEY` is set, `COOKIE_SECURE=true` and the database is PostgreSQL.

## CI / CD

`.github/workflows/ci.yml` runs the tests, checks that migrations match the models, and builds the Docker
image on every PR. Pushes to `main` and `v*` tags publish `ghcr.io/finoloai/finoloai-app`
(`latest`, `sha-…`, semver), which finoloai-infra deploys.

## Layout

```
app/
  main.py          FastAPI app, middleware, routers
  config.py        Settings (env vars) + production guard
  models.py        SQLAlchemy models    → alembic/versions
  routers/         auth, groww (+ holdings), analytics (portfolio, screener, lab)
  services/        groww.py (REST client, token refresh), market.py (prices, caching, lab)
  worker.py        Lab-run queue + daily screener refresh  (python -m app.worker)
tests/             API + Groww client tests
```
