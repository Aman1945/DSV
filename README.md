# SABRE Server

Face embedding + search + **scan audit log** ke liye API.

- `main.py` — FastAPI endpoints
- `db.py` — DB models (Postgres ya SQLite)
- `embedder.py` — ONNX face embedder (optional; `SKIP_WARMUP=true` se off)
- `test_api.py` — smoke tests (12 tests)
- `DEPLOY.md` — Oracle Cloud par full setup
- `scan_log_service.dart` — Flutter app ka offline log queue

## Quick start (local)

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
SKIP_WARMUP=true DEVICE_TOKENS=dev1 ADMIN_TOKENS=admin1 \
  .venv/bin/uvicorn main:app --reload
```

## Tests

```bash
.venv/bin/python test_api.py
```

## Render + Neon par deploy

1. Neon par project banayein, connection string copy karein
2. Is repo ko Render se connect karein (`render.yaml` settings utha lega)
3. Dashboard mein `DATABASE_URL`, `DEVICE_TOKENS`, `ADMIN_TOKENS` bharein
4. `curl https://<app>.onrender.com/health`

Note: Render free service 15 min idle ke baad soti hai (30–60s cold start).
App ka log queue offline-first hai, isliye logs khoyenge nahi.
