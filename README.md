# night-watch-tokhok

RUET Byte City — Mission 01: Night Watch.

## Local Setup & Run

Requires Python 3.11+.

```bash
git clone <repo-url>
cd night-watch-tokhok
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Start the server (single worker required for in-memory session state):

```bash
uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1
```

Verify locally:

```bash
curl -i http://localhost:8000/health
curl -i -X POST http://localhost:8000/decide -d '{"a":1}'
curl -i -X POST http://localhost:8000/decide -d 'not json'
```

## Running Tests

```bash
python -m pytest -v
```

## Deployment (Render)

- **Build Command:** `pip install -r requirements.txt`
- **Start Command:** `uvicorn app.main:app --host 0.0.0.0 --port $PORT --workers 1`
- **Health Check Path:** `/health`

## AI Tools Used

- Antigravity
