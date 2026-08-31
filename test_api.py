"""Server ka smoke test — ONNX model ke bina (embed endpoint chhod kar)."""
import os, uuid
from datetime import datetime, timezone

os.environ["DATABASE_URL"] = "sqlite:///test_sabre.db"
os.environ["DEVICE_TOKENS"] = "devtok"
os.environ["ADMIN_TOKENS"] = "admintok"
os.environ["SKIP_WARMUP"] = "true"

from fastapi.testclient import TestClient
import main

_cm = TestClient(main.app)
c = _cm.__enter__()   # startup/lifespan chalane ke liye
D = {"Authorization": "Bearer devtok"}
A = {"Authorization": "Bearer admintok"}

def check(name, cond, extra=""):
    print(("PASS  " if cond else "FAIL  ") + name + ("" if cond else f"  -> {extra}"))
    return cond

ok = True
r = c.get("/health");                     ok &= check("health", r.status_code == 200, r.text)

# auth
r = c.get("/v1/scan-logs");               ok &= check("no token = 401", r.status_code == 401, r.text)
r = c.get("/v1/scan-logs", headers=D);    ok &= check("device token can't read logs", r.status_code == 403, r.text)

# gallery upsert (512-dim dummy embeddings)
import numpy as np
e1 = np.eye(512, dtype=np.float32)[0].tolist()
e2 = np.eye(512, dtype=np.float32)[1].tolist()
r = c.post("/v1/gallery/upsert", headers=A, json=[
    {"photo_id": "p1", "title": "PAGE 1", "embedding": e1},
    {"photo_id": "p2", "title": "PAGE 2", "embedding": e2},
])
ok &= check("gallery upsert", r.status_code == 200 and r.json()["gallery_size"] == 2, r.text)

# search — e1 query should return p1 first at 100%
r = c.post("/v1/search", headers=D, json={"embedding": e1, "top_k": 2})
j = r.json()
ok &= check("search top match = p1", r.status_code == 200 and j["matches"][0]["photo_id"] == "p1", r.text)
ok &= check("search percent = 100", abs(j["matches"][0]["percent"] - 100.0) < 0.01, str(j["matches"][0]))

# scan logs
lid = str(uuid.uuid4())
payload = [{
    "client_log_id": lid,
    "device_id": "W1UUIS36H.110-53-3",
    "operator_email": "USER@Sabre.com",
    "operator_role": "user",
    "scanned_at": datetime.now(timezone.utc).isoformat(),
    "faces_detected": 1,
    "scan_image_sha256": "a"*64,
    "matched_photo_id": "p1",
    "matched_title": "PAGE 1",
    "match_percent": 91.5,
    "match_tier": "strong",
    "app_version": "1.0.0",
}]
r = c.post("/v1/scan-logs", headers=D, json=payload)
ok &= check("log insert", r.status_code == 200 and r.json()["accepted"] == 1, r.text)

# idempotency — same client_log_id dobara
r = c.post("/v1/scan-logs", headers=D, json=payload)
ok &= check("duplicate ignored", r.json() == {"accepted": 0, "duplicates": 1}, r.text)

# email lowercased
r = c.get("/v1/scan-logs", headers=A, params={"operator_email": "user@sabre.com"})
ok &= check("email normalized + filter", r.json()["count"] == 1, r.text)

# no-match log
r = c.post("/v1/scan-logs", headers=D, json=[{
    "client_log_id": str(uuid.uuid4()),
    "device_id": "W1UUIS36H.110-53-3",
    "operator_email": "user@sabre.com",
    "operator_role": "user",
    "scanned_at": datetime.now(timezone.utc).isoformat(),
    "faces_detected": 1,
}])
ok &= check("no-match log", r.status_code == 200 and r.json()["accepted"] == 1, r.text)

# summary — 2 scans, 1 match
r = c.get("/v1/scan-logs/summary", headers=A)
u = r.json()["users"][0]
ok &= check("summary scans=2 matches=1", u["scans"] == 2 and u["matches"] == 1, str(u))

# dim mismatch
r = c.post("/v1/search", headers=D, json={"embedding": [0.1]*128})
ok &= check("dim mismatch = 409", r.status_code == 409, r.text)

print("\nRESULT:", "ALL PASS" if ok else "SOME FAILED")
