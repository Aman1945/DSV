"""Supabase Storage ka patla wrapper — gallery photos ke liye.

Kyun Supabase Storage aur Neon Postgres dono:
  * Gallery photos PERMANENT hain (delete nahi hongi) — 1 GB ka alag bucket
  * Scan images TEMPORARY hain (30-din retention) — Neon ke 0.5 GB mein
  Dono ko ek hi 0.5 GB mein daalne se aage jagah ki dikkat hoti.

SDK nahi use kiya — Supabase Storage ka REST API seedha hai aur `requests`/
`httpx` se ho jaata hai. Ek dependency kam.

Bucket PRIVATE hona chahiye. Photos server ke through hi jaati hain, kyunki ye
biometric data hai.
"""

from __future__ import annotations

import os
from typing import Optional

import httpx

SUPABASE_URL = os.getenv("SUPABASE_URL", "").rstrip("/")
SUPABASE_SERVICE_KEY = os.getenv("SUPABASE_SERVICE_KEY", "")
SUPABASE_BUCKET = os.getenv("SUPABASE_BUCKET", "gallery")

_TIMEOUT = httpx.Timeout(60.0, connect=20.0)


class StorageError(Exception):
    """Storage ka koi bhi problem — caller isse 502/503 mein badal deta hai."""


def is_configured() -> bool:
    """False = env vars set nahi hain. Server phir bhi chalta hai, bas photo
    sync band rehta hai (scan logs ka kaam alag hai)."""
    return bool(SUPABASE_URL and SUPABASE_SERVICE_KEY)


def _require() -> None:
    if not is_configured():
        raise StorageError(
            "Supabase configured nahi hai — SUPABASE_URL aur "
            "SUPABASE_SERVICE_KEY set karein."
        )


def _headers(extra: Optional[dict] = None) -> dict:
    h = {
        "Authorization": f"Bearer {SUPABASE_SERVICE_KEY}",
        "apikey": SUPABASE_SERVICE_KEY,
    }
    if extra:
        h.update(extra)
    return h


def _object_url(path: str) -> str:
    return f"{SUPABASE_URL}/storage/v1/object/{SUPABASE_BUCKET}/{path.lstrip('/')}"


def upload(path: str, data: bytes, *, content_type: str = "image/jpeg") -> str:
    """File upload/overwrite. Storage path return karta hai.

    `x-upsert: true` isliye ki ek photo dobara upload ho to purani ke upar
    likh de — warna 'already exists' error aata hai.
    """
    _require()
    try:
        res = httpx.post(
            _object_url(path),
            headers=_headers({"Content-Type": content_type, "x-upsert": "true"}),
            content=data,
            timeout=_TIMEOUT,
        )
    except httpx.HTTPError as exc:
        raise StorageError(f"Upload failed: {exc}") from exc

    if res.status_code not in (200, 201):
        raise StorageError(f"Upload failed ({res.status_code}): {res.text[:200]}")
    return path


def download(path: str) -> bytes:
    """File bytes. Na mile to StorageError."""
    _require()
    try:
        res = httpx.get(_object_url(path), headers=_headers(), timeout=_TIMEOUT)
    except httpx.HTTPError as exc:
        raise StorageError(f"Download failed: {exc}") from exc

    if res.status_code == 404:
        raise StorageError("File not found")
    if res.status_code != 200:
        raise StorageError(f"Download failed ({res.status_code}): {res.text[:200]}")
    return res.content


def delete(path: str) -> bool:
    """True = delete ho gaya ya pehle se nahi tha. Storage ka fail hona photo
    delete ko rokna nahi chahiye, isliye 404 ko bhi success maante hain."""
    _require()
    try:
        res = httpx.request(
            "DELETE", _object_url(path), headers=_headers(), timeout=_TIMEOUT
        )
    except httpx.HTTPError:
        return False
    return res.status_code in (200, 204, 404)


def signed_url(path: str, *, expires_in: int = 3600) -> str:
    """Temporary public link. Aage agar app ko seedha Supabase se download
    karana ho (Render ka bandwidth bachane ke liye) to ye kaam aayega."""
    _require()
    url = f"{SUPABASE_URL}/storage/v1/object/sign/{SUPABASE_BUCKET}/{path.lstrip('/')}"
    try:
        res = httpx.post(
            url,
            headers=_headers({"Content-Type": "application/json"}),
            json={"expiresIn": expires_in},
            timeout=_TIMEOUT,
        )
    except httpx.HTTPError as exc:
        raise StorageError(f"Sign failed: {exc}") from exc

    if res.status_code != 200:
        raise StorageError(f"Sign failed ({res.status_code}): {res.text[:200]}")
    signed = res.json().get("signedURL", "")
    if not signed:
        raise StorageError("Sign response mein signedURL nahi mila")
    return f"{SUPABASE_URL}/storage/v1{signed}"


# ── path naming ──
# photos/<photo_id>/display.jpg   ~150 KB, full-screen dekhne ke liye
# photos/<photo_id>/thumb.jpg     ~25 KB, gallery grid ke liye


def display_path(photo_id: str) -> str:
    return f"photos/{photo_id}/display.jpg"


def thumb_path(photo_id: str) -> str:
    return f"photos/{photo_id}/thumb.jpg"
