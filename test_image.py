"""Scan image storage ka test."""
import base64, io, os, sys, uuid
from datetime import datetime, timezone

os.environ["DATABASE_URL"] = "sqlite:///test_img.db"
os.environ["DEVICE_TOKENS"] = "devtok"
os.environ["ADMIN_TOKENS"] = "admintok"
os.environ["SKIP_WARMUP"] = "true"
os.environ["STORE_SCAN_IMAGES"] = "true"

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

def jpeg(px=400):
    buf = io.BytesIO()
    Image.new("RGB", (px, px), (120, 40, 40)).save(buf, "JPEG", quality=75)
    return buf.getvalue()

def mklog(**kw):
    base = {
        "client_log_id": str(uuid.uuid4()),
        "device_id": "DEV1",
        "operator_email": "user@sabre.com",
        "operator_role": "user",
        "scanned_at": datetime.now(timezone.utc).isoformat(),
        "faces_detected": 1,
    }
    base.update(kw)
    return base

img = jpeg()
r = c.post("/v1/scan-logs", headers=D,
           json=[mklog(scan_image_b64=base64.b64encode(img).decode())])
check("image ke saath log", r.status_code == 200 and r.json()["accepted"] == 1, r.text)

r = c.get("/v1/scan-logs?limit=5", headers=A)
logs = r.json()["logs"]
check("has_image true", logs[0]["has_image"] is True, str(logs[0]))
log_id = logs[0]["id"]

r = c.get(f"/v1/scan-logs/{log_id}/image", headers=A)
check("image download", r.status_code == 200 and r.content == img, f"{r.status_code} len={len(r.content)}")
check("content-type jpeg", r.headers["content-type"] == "image/jpeg", r.headers.get("content-type",""))

# device token se image nahi milni chahiye — ye biometric data hai
r = c.get(f"/v1/scan-logs/{log_id}/image", headers=D)
check("device token ko image nahi", r.status_code == 403, str(r.status_code))

# bina image wala log
r = c.post("/v1/scan-logs", headers=D, json=[mklog()])
r = c.get("/v1/scan-logs?limit=1", headers=A)
check("has_image false", r.json()["logs"][0]["has_image"] is False, str(r.json()["logs"][0]))
r = c.get(f"/v1/scan-logs/{r.json()['logs'][0]['id']}/image", headers=A)
check("image nahi to 404", r.status_code == 404, str(r.status_code))

# bahut badi image reject
big = b"\xff\xd8" + b"x" * 500_000
r = c.post("/v1/scan-logs", headers=D,
           json=[mklog(scan_image_b64=base64.b64encode(big).decode())])
r = c.get("/v1/scan-logs?limit=1", headers=A)
check("badi image reject", r.json()["logs"][0]["has_image"] is False, str(r.json()["logs"][0]))

# kharab base64 se crash na ho
r = c.post("/v1/scan-logs", headers=D, json=[mklog(scan_image_b64="!!!not-base64!!!")])
check("kharab base64 par bhi log bana", r.status_code == 200 and r.json()["accepted"] == 1, r.text)

print("\nRESULT:", "ALL PASS" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
