"""Photo sync ke tests. Supabase ko in-memory se mock karte hain, taaki asli
account/network ke bina bhi pura flow verify ho jaye."""
import base64, io, os, sys, time
from datetime import datetime, timedelta, timezone

os.environ["DATABASE_URL"] = "sqlite:///test_photos.db"
os.environ["DEVICE_TOKENS"] = "devtok"
os.environ["ADMIN_TOKENS"] = "admintok"
os.environ["SKIP_WARMUP"] = "true"

from fastapi.testclient import TestClient
from PIL import Image
import numpy as np

import storage_client
import main

# ── Supabase mock ──
_FAKE: dict[str, bytes] = {}
storage_client.is_configured = lambda: True
storage_client.upload = lambda path, data, content_type="image/jpeg": (
    _FAKE.__setitem__(path, data) or path
)
def _dl(path):
    if path not in _FAKE:
        raise storage_client.StorageError("File not found")
    return _FAKE[path]
storage_client.download = _dl
storage_client.delete = lambda path: (_FAKE.pop(path, None) is not None) or True

c = TestClient(main.app).__enter__()
D = {"Authorization": "Bearer devtok"}
A = {"Authorization": "Bearer admintok"}
ok = True

def check(n, cond, extra=""):
    global ok
    print(("PASS  " if cond else "FAIL  ") + n + ("" if cond else f"  -> {extra}"))
    ok = ok and cond

def jpeg(px, colour=(80, 90, 100)):
    b = io.BytesIO()
    Image.new("RGB", (px, px), colour).save(b, "JPEG", quality=75)
    return b.getvalue()

def b64(x): return base64.b64encode(x).decode()

emb = np.eye(512, dtype=np.float32)[3].tolist()
disp, thumb = jpeg(900), jpeg(300)

# ── upload ──
r = c.post("/v1/photos", headers=D, json={
    "id": "ph1", "title": "Aman", "description": "test",
    "location": "Kurla", "uploaded_by": "ggwp@sabre.com",
    "embedding": emb, "display_b64": b64(disp), "thumb_b64": b64(thumb),
})
check("photo upload", r.status_code == 200, r.text)
j = r.json()
check("has_display/has_thumb", j["has_display"] and j["has_thumb"], str(j))
check("embedding wapas aaya", j["embedding"] and len(j["embedding"]) == 512, "")
check("sha256 set", bool(j["image_sha256"]), str(j))
check("storage mein 2 file", len(_FAKE) == 2, str(list(_FAKE)))

# ── list ──
r = c.get("/v1/photos", headers=D)
check("list count 1", r.json()["count"] == 1, r.text)
cursor = r.json()["sync_cursor"]
check("sync_cursor mila", bool(cursor), r.text)

# ── image proxy ──
r = c.get("/v1/photos/ph1/image?variant=thumb", headers=D)
check("thumb download", r.status_code == 200 and r.content == thumb, str(r.status_code))
r = c.get("/v1/photos/ph1/image?variant=display", headers=D)
check("display download", r.status_code == 200 and r.content == disp, str(r.status_code))
r = c.get("/v1/photos/ph1/image?variant=bogus", headers=D)
check("galat variant 422", r.status_code == 422, str(r.status_code))
r = c.get("/v1/photos/nope/image", headers=D)
check("missing photo 404", r.status_code == 404, str(r.status_code))

# ── delta sync ──
time.sleep(0.01)
r = c.get("/v1/photos", headers=D, params={"since": cursor})
check("since ke baad kuch naya nahi", r.json()["count"] == 0, r.text)

r = c.post("/v1/photos", headers=D, json={
    "id": "ph2", "title": "Ravi", "embedding": emb, "thumb_b64": b64(jpeg(300, (10, 90, 10))),
})
check("doosri photo", r.status_code == 200, r.text)
r = c.get("/v1/photos", headers=D, params={"since": cursor})
check("delta mein sirf nayi", r.json()["count"] == 1 and r.json()["photos"][0]["id"] == "ph2", r.text)

# ── embeddings skip (data bachane ke liye) ──
r = c.get("/v1/photos", headers=D, params={"with_embeddings": "false"})
check("embedding skip", all("embedding" not in p for p in r.json()["photos"]), r.text)

# ── update (title badla) ──
r = c.post("/v1/photos", headers=D, json={"id": "ph1", "title": "Aman Kumar"})
check("update", r.json()["title"] == "Aman Kumar", r.text)
r = c.get("/v1/photos", headers=D, params={"since": cursor})
ids = {p["id"] for p in r.json()["photos"]}
check("update delta mein aaya", "ph1" in ids, str(ids))

# ── delete = tombstone ──
r = c.delete("/v1/photos/ph1", headers=D)
check("device token delete nahi kar sakta", r.status_code == 403, str(r.status_code))
r = c.delete("/v1/photos/ph1", headers=A)
check("admin delete", r.status_code == 200, r.text)
r = c.get("/v1/photos", headers=D)
ph1 = [p for p in r.json()["photos"] if p["id"] == "ph1"][0]
check("row bachi hai (tombstone)", ph1["deleted"] is True, str(ph1))
check("paths hat gaye", not ph1["has_display"] and not ph1["has_thumb"], str(ph1))
check("storage se file hati", storage_client.display_path("ph1") not in _FAKE, str(list(_FAKE)))
r = c.get("/v1/photos/ph1/image", headers=D)
check("deleted photo ki image 404", r.status_code == 404, str(r.status_code))

# ── bahut badi image reject ho, par photo bane ──
r = c.post("/v1/photos", headers=D, json={
    "id": "ph3", "title": "Big", "display_b64": b64(b"\xff\xd8" + b"x" * 2_000_000),
})
check("badi image reject par row bani", r.status_code == 200 and not r.json()["has_display"], r.text)

print("\nRESULT:", "ALL PASS" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
