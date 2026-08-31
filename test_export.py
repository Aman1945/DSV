"""Storage stats + PDF/SQL export + purge ka test."""
import base64, io, os, sys, uuid
from datetime import datetime, timedelta, timezone

os.environ["DATABASE_URL"] = "sqlite:///test_exp.db"
os.environ["DEVICE_TOKENS"] = "devtok"
os.environ["ADMIN_TOKENS"] = "admintok"
os.environ["SKIP_WARMUP"] = "true"
os.environ["STORE_SCAN_IMAGES"] = "true"
os.environ["DB_LIMIT_BYTES"] = "200000"     # chhota limit, warning test ke liye

from fastapi.testclient import TestClient
from PIL import Image
import main

c = TestClient(main.app).__enter__()
D = {"Authorization": "Bearer devtok"}
A = {"Authorization": "Bearer admintok"}
ok = True

def check(n, cond, extra=""):
    global ok
    print(("PASS  " if cond else "FAIL  ") + n + ("" if cond else f"  -> {extra}"))
    ok = ok and cond

def jpeg(px=300):
    b = io.BytesIO()
    Image.new("RGB", (px, px), (90, 60, 60)).save(b, "JPEG", quality=70)
    return b.getvalue()

img = jpeg()
now = datetime.now(timezone.utc)
old = now - timedelta(days=60)

# 3 log: 2 purane (image ke saath), 1 naya match ke saath
logs = [
    {"client_log_id": str(uuid.uuid4()), "device_id": "DEV1",
     "operator_email": "user@sabre.com", "operator_role": "user",
     "scanned_at": old.isoformat(), "faces_detected": 1,
     "matched_photo_id": "p1", "matched_title": "Aman", "match_percent": 88.5,
     "match_tier": "strong", "scan_image_b64": base64.b64encode(img).decode()},
    {"client_log_id": str(uuid.uuid4()), "device_id": "DEV1",
     "operator_email": "user@sabre.com", "operator_role": "user",
     "scanned_at": old.isoformat(), "faces_detected": 0, "notes": "no_face",
     "scan_image_b64": base64.b64encode(img).decode()},
    {"client_log_id": str(uuid.uuid4()), "device_id": "DEV2",
     "operator_email": "ggwp@sabre.com", "operator_role": "admin",
     "scanned_at": now.isoformat(), "faces_detected": 1,
     "matched_photo_id": "p2", "matched_title": "Ravi", "match_percent": 61.0,
     "match_tier": "possible"},
]
r = c.post("/v1/scan-logs", headers=D, json=logs)
check("3 log insert", r.status_code == 200 and r.json()["accepted"] == 3, r.text)

# ── storage ──
r = c.get("/v1/admin/storage", headers=A)
j = r.json()
check("storage endpoint", r.status_code == 200, r.text)
check("scans=3", j["scans"] == 3, str(j))
check("images=2", j["images"] == 2, str(j))
check("db_used_bytes > 0", j["db_used_bytes"] > 0, str(j))
check("percent nikala", j["db_used_percent"] > 0, str(j))
check("should_export flag hai", "should_export" in j, str(j))
r = c.get("/v1/admin/storage", headers=D)
check("device token ko storage nahi", r.status_code == 403, str(r.status_code))

# ── PDF ──
r = c.get("/v1/admin/export/pdf", headers=A)
check("pdf status", r.status_code == 200, r.text[:200])
check("pdf magic bytes", r.content[:4] == b"%PDF", str(r.content[:8]))
check("pdf non-trivial size", len(r.content) > 3000, str(len(r.content)))
check("pdf attachment header",
      "attachment" in r.headers.get("content-disposition", ""),
      r.headers.get("content-disposition", ""))
r2 = c.get("/v1/admin/export/pdf?with_images=false", headers=A)
check("pdf bina image chhota", len(r2.content) < len(r.content),
      f"{len(r2.content)} vs {len(r.content)}")

# ── SQL ──
r = c.get("/v1/admin/export/sql", headers=A)
sql = r.text
check("sql status", r.status_code == 200, r.text[:200])
check("CREATE TABLE hai", "CREATE TABLE IF NOT EXISTS scan_logs" in sql)
check("3 INSERT hai", sql.count("INSERT INTO scan_logs") == 3, str(sql.count("INSERT INTO scan_logs")))
check("ON CONFLICT DO NOTHING", sql.count("ON CONFLICT (client_log_id) DO NOTHING") == 3)
check("image decode() se", "decode(" in sql)
check("BEGIN/COMMIT", "BEGIN;" in sql and "COMMIT;" in sql)
check("title escape hua", "'Aman'" in sql, "")
r2 = c.get("/v1/admin/export/sql?with_images=false", headers=A)
check("sql bina image chhota", len(r2.text) < len(sql))

# until filter — sirf purane 2
cut = (now - timedelta(days=1)).isoformat()
r = c.get("/v1/admin/export/sql", headers=A, params={"until": cut})
check("until filter", r.text.count("INSERT INTO scan_logs") == 2,
      str(r.text.count("INSERT INTO scan_logs")))

# ── purge ──
r = c.post("/v1/admin/purge-images", headers=A, params={"until": cut})
check("bina confirm delete nahi", r.json()["deleted"] == 0 and r.json()["would_delete"] == 2, r.text)
r = c.post("/v1/admin/purge-images", headers=A, params={"until": cut, "confirm": "true"})
check("confirm par 2 image delete", r.json()["deleted"] == 2, r.text)
r = c.get("/v1/admin/storage", headers=A)
check("images ab 0", r.json()["images"] == 0, r.text)
check("records bache hain", r.json()["scans"] == 3, r.text)

print("\nRESULT:", "ALL PASS" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
