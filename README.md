# Night Watch (`night-watch-tokhok`)

Real-time fraud rule engine and ledger service for **RUET Byte City AI Hackathon — Mission 01: Night Watch**.

## Endpoints

- `GET /health` — Returns `200 {"status": "ok"}`.
- `POST /decide` — Accepts one event JSON, orders it per `session_id` (`seq`), evaluates the live ruleset, updates the session ledger, and returns the decision synchronously.

## Architecture

- `app/main.py` — FastAPI routes (`/health`, `/decide`) and catch-all error handler.
- `app/handler.py` — Request parsing, validation, and session dispatch seam.
- `app/validate.py` — Event schema and field validation (`400` error codes).
- `app/session.py` — Per-session isolated state, `seq` reorder buffer, `gap_timeout_ms` timer, and idempotency/mismatch checks (`409`).
- `app/engine.py` — Money-in/out pipeline, hold capacity, freezes, and `ANALYST_VERDICT` handling.
- `app/features.py` — Feature and built-in fact computation from session history.
- `app/rules.py` — Strict-typed rule evaluator and `facts` collector.
- `app/compiler.py` — English-to-JSON rule compiler with `sha256` caching.

## Local Setup & Run

Requires Python 3.11+.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1
```

## Running Tests

```bash
python -m pytest -v
```

## Deployment (Render)

- **Build Command:** `pip install -r requirements.txt`
- **Start Command:** `uvicorn app.main:app --host 0.0.0.0 --port $PORT --workers 1`
- **Health Check Path:** `/health`
- **Notes:** Single worker (`--workers 1`) is required so all in-memory session state stays in one process. Set any API keys via Render Environment Variables (never in the repository).

## AI Tools Used

- Antigravity
- ChatGPT
- Gemini
