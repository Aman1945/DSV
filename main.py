"""SABRE server — face embedding + search + scan audit log.

Endpoints
  GET  /health                 — liveness
  POST /v1/embed               — image (multipart) → embedding
  POST /v1/search              — embedding → top-k gallery matches
  POST /v1/gallery/upsert      — gallery embedding add/update (admin token)
  POST /v1/scan-logs           — scan logs ka batch upload (offline queue se)
  GET  /v1/scan-logs           — logs padho, user/device/date se filter
  GET  /v1/scan-logs/summary   — user-wise ginti

Auth: har request mein `Authorization: Bearer <token>` chahiye.
  DEVICE_TOKENS  — phone apps ke tokens (log likhna, embed, search)
  ADMIN_TOKENS   — logs padhna + gallery likhna
"""

from __future__ import annotations

import base64
import hashlib
import os
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import List, Optional

import numpy as np
from fastapi import Depends, FastAPI, File, Header, HTTPException, Query, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

import embedder
import exporter
import storage_client
from db import (
    GalleryEmbedding,
    Photo,
    ScanLog,
    SessionLocal,
    init_db,
    storage_bytes,
)

MAX_IMAGE_BYTES = int(os.getenv("MAX_IMAGE_BYTES", str(8 * 1024 * 1024)))  # 8 MB
STORE_SCAN_IMAGES = os.getenv("STORE_SCAN_IMAGES", "false").lower() == "true"

# Neon free tier 0.5 GB deta hai. Is limit ke against percentage nikalte hain
# taaki admin ko warning mil sake — plan badle to ye env se badal lein.
DB_LIMIT_BYTES = int(os.getenv("DB_LIMIT_BYTES", str(512 * 1024 * 1024)))
# Is percent ke baad app admin ko "purana data download karo" bolta hai.
DB_WARN_PERCENT = float(os.getenv("DB_WARN_PERCENT", "78"))

def _token_set(env_name: str) -> set:
    raw = os.getenv(env_name, "")
    return {t.strip() for t in raw.split(",") if t.strip()}

DEVICE_TOKENS = _token_set("DEVICE_TOKENS")
ADMIN_TOKENS = _token_set("ADMIN_TOKENS")

@asynccontextmanager
async def lifespan(_: FastAPI):
    # Tables banao aur model warm karo — pehli request slow na ho.
    init_db()
    if os.getenv("SKIP_WARMUP", "false").lower() != "true":
        embedder.warm_up()
    yield


app = FastAPI(title="SABRE Server", version="1.0.0", lifespan=lifespan)


# ──────────────────────────── auth ────────────────────────────
def _bearer(authorization: Optional[str]) -> str:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing bearer token")
    return authorization[7:].strip()


def device_auth(authorization: Optional[str] = Header(default=None)) -> str:
    token = _bearer(authorization)
    # Admin token bhi device endpoints par chal jaata hai (testing ke liye).
    if token not in DEVICE_TOKENS and token not in ADMIN_TOKENS:
        raise HTTPException(status_code=403, detail="Invalid token")
    return token


def admin_auth(authorization: Optional[str] = Header(default=None)) -> str:
    token = _bearer(authorization)
    if token not in ADMIN_TOKENS:
        raise HTTPException(status_code=403, detail="Admin token required")
    return token


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@app.get("/")
def root() -> dict:
    """Root par kuch na hone se browser 404 dikhata tha — confusing lagta hai.
    Ye sirf ek pointer hai; koi data ya secret expose nahi karta."""
    return {
        "service": "SABRE Server",
        "status": "running",
        "docs": "/docs",
        "health": "/health",
    }


@app.get("/health")
def health() -> dict:
    return {"ok": True, "store_scan_images": STORE_SCAN_IMAGES}


# ──────────────────────────── embed ────────────────────────────
@app.post("/v1/embed")
async def embed_image(
    image: UploadFile = File(...),
    _: str = Depends(device_auth),
) -> dict:
    data = await image.read()
    if not data:
        raise HTTPException(status_code=400, detail="Empty image")
    if len(data) > MAX_IMAGE_BYTES:
        raise HTTPException(status_code=413, detail="Image too large")
    try:
        vec = embedder.embed(data)
    except Exception as exc:  # decode / inference failure
        raise HTTPException(status_code=422, detail=f"Could not process image: {exc}")
    return {
        "embedding": vec.tolist(),
        "dim": int(vec.shape[0]),
        "sha256": hashlib.sha256(data).hexdigest(),
    }


# ──────────────────────────── search ────────────────────────────
class SearchRequest(BaseModel):
    embedding: List[float]
    top_k: int = Field(default=5, ge=1, le=50)


@app.post("/v1/search")
def search(
    req: SearchRequest,
    db: Session = Depends(get_db),
    _: str = Depends(device_auth),
) -> dict:
    query = embedder.l2_normalize(np.asarray(req.embedding, dtype=np.float32))

    rows = db.execute(
        select(GalleryEmbedding.photo_id, GalleryEmbedding.title, GalleryEmbedding.embedding)
    ).all()
    if not rows:
        return {"matches": [], "gallery_size": 0}

    ids = [r[0] for r in rows]
    titles = [r[1] for r in rows]
    matrix = np.stack([np.frombuffer(r[2], dtype=np.float32) for r in rows])

    if matrix.shape[1] != query.shape[0]:
        raise HTTPException(
            status_code=409,
            detail=f"Dim mismatch: gallery={matrix.shape[1]} query={query.shape[0]}",
        )

    scores = embedder.cosine_scores(query, matrix)
    order = np.argsort(-scores)[: req.top_k]

    return {
        "gallery_size": len(ids),
        "matches": [
            {
                "photo_id": ids[i],
                "title": titles[i],
                "cosine": round(float(scores[i]), 6),
                "percent": round(embedder.percent_from_cosine(float(scores[i])), 2),
            }
            for i in order
        ],
    }


# ──────────────────────────── gallery ────────────────────────────
class GalleryItem(BaseModel):
    photo_id: str
    title: str = ""
    embedding: List[float]


@app.post("/v1/gallery/upsert")
def gallery_upsert(
    items: List[GalleryItem],
    db: Session = Depends(get_db),
    _: str = Depends(admin_auth),
) -> dict:
    for item in items:
        vec = embedder.l2_normalize(np.asarray(item.embedding, dtype=np.float32))
        existing = db.get(GalleryEmbedding, item.photo_id)
        now = datetime.now(timezone.utc)
        if existing is None:
            db.add(
                GalleryEmbedding(
                    photo_id=item.photo_id,
                    title=item.title,
                    embedding=vec.tobytes(),
                    updated_at=now,
                )
            )
        else:
            existing.title = item.title
            existing.embedding = vec.tobytes()
            existing.updated_at = now
    db.commit()
    total = db.execute(select(func.count()).select_from(GalleryEmbedding)).scalar_one()
    return {"upserted": len(items), "gallery_size": int(total)}


# ──────────────────────────── scan logs ────────────────────────────
class ScanLogIn(BaseModel):
    client_log_id: str                  # device ka UUID — retry-safe
    device_id: str
    operator_email: str
    operator_role: str
    scanned_at: datetime
    faces_detected: int = 0
    scan_image_sha256: Optional[str] = None
    matched_photo_id: Optional[str] = None
    matched_title: Optional[str] = None
    match_percent: Optional[float] = None
    match_tier: Optional[str] = None
    app_version: Optional[str] = None
    notes: Optional[str] = None
    # Scan ka chhota thumbnail (base64 JPEG). Sirf tab store hota hai jab
    # STORE_SCAN_IMAGES=true ho — warna chup-chaap ignore ho jaata hai.
    scan_image_b64: Optional[str] = None


@app.post("/v1/scan-logs")
def create_scan_logs(
    logs: List[ScanLogIn],
    db: Session = Depends(get_db),
    _: str = Depends(device_auth),
) -> dict:
    """Batch insert. Jo client_log_id pehle se hai use chhod deta hai, isliye
    offline queue bina dar ke retry kar sakti hai."""
    if not logs:
        return {"accepted": 0, "duplicates": 0}

    incoming = {log.client_log_id for log in logs}
    existing = set(
        db.execute(
            select(ScanLog.client_log_id).where(ScanLog.client_log_id.in_(incoming))
        )
        .scalars()
        .all()
    )

    accepted = 0
    for log in logs:
        if log.client_log_id in existing:
            continue
        db.add(
            ScanLog(
                client_log_id=log.client_log_id,
                device_id=log.device_id,
                operator_email=log.operator_email.strip().lower(),
                operator_role=log.operator_role,
                scanned_at=log.scanned_at,
                received_at=datetime.now(timezone.utc),
                faces_detected=log.faces_detected,
                scan_image_sha256=log.scan_image_sha256,
                matched_photo_id=log.matched_photo_id,
                matched_title=log.matched_title,
                match_percent=log.match_percent,
                match_tier=log.match_tier,
                app_version=log.app_version,
                notes=log.notes,
                scan_image=_decode_image(log.scan_image_b64),
            )
        )
        existing.add(log.client_log_id)  # same batch mein duplicate ho to
        accepted += 1

    db.commit()
    return {"accepted": accepted, "duplicates": len(logs) - accepted}


def _decode_b64(b64: Optional[str], *, max_bytes: int) -> Optional[bytes]:
    """base64 → bytes, size cap ke saath. Kharab input par None."""
    if not b64:
        return None
    try:
        data = base64.b64decode(b64, validate=True)
    except (ValueError, TypeError):
        return None
    return data if len(data) <= max_bytes else None


def _decode_image(b64: Optional[str]) -> Optional[bytes]:
    """base64 → bytes. STORE_SCAN_IMAGES off ho to kuch store nahi karte."""
    if not STORE_SCAN_IMAGES or not b64:
        return None
    try:
        data = base64.b64decode(b64, validate=True)
    except (ValueError, TypeError):
        return None
    # Thumbnail hi expect karte hain. Bada aaya to chhod dete hain, warna
    # 0.5 GB ka DB jaldi bhar jayega.
    if len(data) > 400_000:
        return None
    return data


@app.get("/v1/scan-logs/{log_id}/image")
def scan_log_image(
    log_id: int,
    db: Session = Depends(get_db),
    _: str = Depends(admin_auth),
):
    """Scan ka thumbnail. Admin token chahiye — ye biometric image hai."""
    row = db.get(ScanLog, log_id)
    if row is None or not row.scan_image:
        raise HTTPException(status_code=404, detail="No image for this log")
    return Response(content=row.scan_image, media_type="image/jpeg")


@app.get("/v1/scan-logs")
def list_scan_logs(
    db: Session = Depends(get_db),
    _: str = Depends(admin_auth),
    operator_email: Optional[str] = Query(default=None),
    device_id: Optional[str] = Query(default=None),
    matched_photo_id: Optional[str] = Query(default=None),
    since: Optional[datetime] = Query(default=None),
    until: Optional[datetime] = Query(default=None),
    limit: int = Query(default=100, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
) -> dict:
    stmt = select(ScanLog)
    if operator_email:
        stmt = stmt.where(ScanLog.operator_email == operator_email.strip().lower())
    if device_id:
        stmt = stmt.where(ScanLog.device_id == device_id)
    if matched_photo_id:
        stmt = stmt.where(ScanLog.matched_photo_id == matched_photo_id)
    if since:
        stmt = stmt.where(ScanLog.scanned_at >= since)
    if until:
        stmt = stmt.where(ScanLog.scanned_at <= until)

    stmt = stmt.order_by(ScanLog.scanned_at.desc()).limit(limit).offset(offset)
    rows = db.execute(stmt).scalars().all()

    return {
        "count": len(rows),
        "logs": [
            {
                "id": r.id,
                "client_log_id": r.client_log_id,
                "device_id": r.device_id,
                "operator_email": r.operator_email,
                "operator_role": r.operator_role,
                "scanned_at": r.scanned_at.isoformat() if r.scanned_at else None,
                "received_at": r.received_at.isoformat() if r.received_at else None,
                "faces_detected": r.faces_detected,
                "scan_image_sha256": r.scan_image_sha256,
                "matched_photo_id": r.matched_photo_id,
                "matched_title": r.matched_title,
                "match_percent": r.match_percent,
                "match_tier": r.match_tier,
                "app_version": r.app_version,
                "has_image": r.scan_image is not None,
            }
            for r in rows
        ],
    }


def _admin_logs(
    db: Session,
    until: Optional[datetime],
    limit: int,
) -> List[ScanLog]:
    stmt = select(ScanLog).order_by(ScanLog.scanned_at.asc()).limit(limit)
    if until:
        stmt = stmt.where(ScanLog.scanned_at <= until)
    return list(db.execute(stmt).scalars().all())


@app.get("/v1/admin/storage")
def admin_storage(
    db: Session = Depends(get_db),
    _: str = Depends(admin_auth),
) -> dict:
    """DB kitni bhar chuki hai. App isi se warning dikhata hai."""
    used = storage_bytes()
    scans = int(db.execute(select(func.count()).select_from(ScanLog)).scalar_one())
    images = int(
        db.execute(
            select(func.count()).select_from(ScanLog).where(ScanLog.scan_image.isnot(None))
        ).scalar_one()
    )
    oldest = db.execute(select(func.min(ScanLog.scanned_at))).scalar_one()
    newest = db.execute(select(func.max(ScanLog.scanned_at))).scalar_one()

    pct = (used / DB_LIMIT_BYTES * 100) if DB_LIMIT_BYTES else 0.0
    return {
        "db_used_bytes": used,
        "db_limit_bytes": DB_LIMIT_BYTES,
        "db_used_percent": round(pct, 2),
        "warn_percent": DB_WARN_PERCENT,
        "should_export": pct >= DB_WARN_PERCENT,
        "scans": scans,
        "images": images,
        "oldest_scan": oldest.isoformat() if oldest else None,
        "newest_scan": newest.isoformat() if newest else None,
    }


@app.get("/v1/admin/export/pdf")
def export_pdf(
    db: Session = Depends(get_db),
    _: str = Depends(admin_auth),
    until: Optional[datetime] = Query(default=None),
    limit: int = Query(default=2000, ge=1, le=20000),
    with_images: bool = Query(default=True),
):
    """Aam aadmi ke padhne layak report — kisne kya scan kiya, photo ke saath."""
    logs = _admin_logs(db, until, limit)
    if not logs:
        raise HTTPException(status_code=404, detail="Is period mein koi scan nahi")

    now = datetime.now(timezone.utc)
    pdf = exporter.build_pdf(
        logs, generated_at=now, until=until, include_images=with_images
    )
    name = f"sabre-scan-report-{now:%Y%m%d-%H%M}.pdf"
    return Response(
        content=pdf,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


@app.get("/v1/admin/export/sql")
def export_sql(
    db: Session = Depends(get_db),
    _: str = Depends(admin_auth),
    until: Optional[datetime] = Query(default=None),
    limit: int = Query(default=5000, ge=1, le=50000),
    with_images: bool = Query(default=True),
):
    """Technical export — local Postgres mein `psql -f` se daal sakte hain.
    Dobara import karne par duplicate nahi bante."""
    logs = _admin_logs(db, until, limit)
    sql = exporter.build_sql(logs, include_images=with_images)
    now = datetime.now(timezone.utc)
    name = f"sabre-scan-logs-{now:%Y%m%d-%H%M}.sql"
    return Response(
        content=sql,
        media_type="application/sql",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


@app.post("/v1/admin/purge-images")
def purge_images(
    db: Session = Depends(get_db),
    _: str = Depends(admin_auth),
    until: datetime = Query(...),
    confirm: bool = Query(default=False),
) -> dict:
    """Purani scan IMAGES hata deta hai — record (kisne, kab, kya match) rehta
    hai. Yahi jagah khali karta hai, kyunki 99% storage images hi leti hain.

    `confirm=true` dena zaroori hai — galti se chalne se bachne ke liye.
    """
    if not confirm:
        pending = int(
            db.execute(
                select(func.count()).select_from(ScanLog).where(
                    ScanLog.scan_image.isnot(None), ScanLog.scanned_at <= until
                )
            ).scalar_one()
        )
        return {
            "deleted": 0,
            "would_delete": pending,
            "detail": "confirm=true bhejein tab delete hoga",
        }

    rows = list(
        db.execute(
            select(ScanLog).where(
                ScanLog.scan_image.isnot(None), ScanLog.scanned_at <= until
            )
        ).scalars().all()
    )
    for r in rows:
        r.scan_image = None
    db.commit()
    return {"deleted": len(rows), "until": until.isoformat()}


# ──────────────────────── gallery photos (sync) ────────────────────────
#
# Admin ek phone par photo add karta hai → server par jaati hai → baaki sab
# phones "since" query se utha lete hain. Har phone apni local copy rakhta hai,
# isliye offline chalta rehta hai.


class PhotoIn(BaseModel):
    id: str
    title: str = ""
    description: str = ""
    source: Optional[str] = None
    location: Optional[str] = None
    date_taken: Optional[str] = None
    camera: Optional[str] = None
    uploaded_by: Optional[str] = None
    embedding: Optional[List[float]] = None
    # Do size: display (full-screen) aur thumb (grid). Dono base64 JPEG.
    display_b64: Optional[str] = None
    thumb_b64: Optional[str] = None


def _photo_out(p: Photo) -> dict:
    return {
        "id": p.id,
        "title": p.title,
        "description": p.description,
        "source": p.source,
        "location": p.location,
        "date_taken": p.date_taken,
        "camera": p.camera,
        "uploaded_by": p.uploaded_by,
        "image_sha256": p.image_sha256,
        "has_display": bool(p.display_path),
        "has_thumb": bool(p.thumb_path),
        "embedding": (
            np.frombuffer(p.embedding, dtype=np.float32).tolist()
            if p.embedding
            else None
        ),
        "deleted": p.deleted,
        "updated_at": p.updated_at.isoformat() if p.updated_at else None,
    }


@app.post("/v1/photos")
def upsert_photo(
    item: PhotoIn,
    db: Session = Depends(get_db),
    _: str = Depends(device_auth),
) -> dict:
    """Photo add/update. Admin app isse call karta hai."""
    if not storage_client.is_configured() and (item.display_b64 or item.thumb_b64):
        raise HTTPException(
            status_code=503,
            detail="Storage configured nahi hai (SUPABASE_URL / SERVICE_KEY)",
        )

    now = datetime.now(timezone.utc)
    row = db.get(Photo, item.id)
    if row is None:
        row = Photo(id=item.id, created_at=now)
        db.add(row)

    row.title = item.title
    row.description = item.description
    row.source = item.source
    row.location = item.location
    row.date_taken = item.date_taken
    row.camera = item.camera
    row.uploaded_by = item.uploaded_by
    row.deleted = False           # dobara upload = wapas zinda
    row.updated_at = now

    if item.embedding:
        vec = embedder.l2_normalize(np.asarray(item.embedding, dtype=np.float32))
        row.embedding = vec.tobytes()

    try:
        if item.display_b64:
            data = _decode_b64(item.display_b64, max_bytes=1_500_000)
            if data:
                row.display_path = storage_client.upload(
                    storage_client.display_path(item.id), data
                )
                row.image_sha256 = hashlib.sha256(data).hexdigest()
        if item.thumb_b64:
            data = _decode_b64(item.thumb_b64, max_bytes=300_000)
            if data:
                row.thumb_path = storage_client.upload(
                    storage_client.thumb_path(item.id), data
                )
    except storage_client.StorageError as exc:
        db.rollback()
        raise HTTPException(status_code=502, detail=str(exc))

    db.commit()
    return _photo_out(row)


@app.get("/v1/photos")
def list_photos(
    db: Session = Depends(get_db),
    _: str = Depends(device_auth),
    since: Optional[datetime] = Query(default=None),
    limit: int = Query(default=500, ge=1, le=2000),
    with_embeddings: bool = Query(default=True),
) -> dict:
    """Delta sync. `since` do to sirf badle hue photos aayenge (deleted bhi,
    taaki device apni local copy hata sake)."""
    stmt = select(Photo).order_by(Photo.updated_at.asc()).limit(limit)
    if since:
        stmt = stmt.where(Photo.updated_at > since)
    rows = list(db.execute(stmt).scalars().all())

    out = []
    for r in rows:
        d = _photo_out(r)
        if not with_embeddings:
            d.pop("embedding", None)
        out.append(d)

    newest = max((r.updated_at for r in rows if r.updated_at), default=None)
    return {
        "count": len(out),
        "photos": out,
        # Device isse apna next `since` set karta hai. Server ka time use karte
        # hain, device ka nahi — clock alag ho to sync mein chhed reh jaata hai.
        "sync_cursor": (newest or since or datetime.now(timezone.utc)).isoformat(),
    }


@app.get("/v1/photos/{photo_id}/image")
def photo_image(
    photo_id: str,
    db: Session = Depends(get_db),
    _: str = Depends(device_auth),
    variant: str = Query(default="thumb", pattern="^(thumb|display)$"),
):
    """Photo ka thumb ya display. Server proxy karta hai — bucket private hai."""
    row = db.get(Photo, photo_id)
    if row is None or row.deleted:
        raise HTTPException(status_code=404, detail="Photo not found")

    path = row.thumb_path if variant == "thumb" else row.display_path
    if not path:
        raise HTTPException(status_code=404, detail=f"No {variant} for this photo")

    try:
        data = storage_client.download(path)
    except storage_client.StorageError as exc:
        raise HTTPException(status_code=502, detail=str(exc))

    return Response(
        content=data,
        media_type="image/jpeg",
        headers={"Cache-Control": "public, max-age=86400"},
    )


@app.delete("/v1/photos/{photo_id}")
def delete_photo(
    photo_id: str,
    db: Session = Depends(get_db),
    _: str = Depends(admin_auth),
) -> dict:
    """Soft delete + storage se files hataana.

    Row rakhte hain (deleted=true) taaki offline devices ko bhi pata chale ki
    photo hataayi gayi thi. Files delete kar dete hain, kyunki wahi jagah leti
    hain.
    """
    row = db.get(Photo, photo_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Photo not found")

    if storage_client.is_configured():
        for path in (row.display_path, row.thumb_path):
            if path:
                storage_client.delete(path)

    row.display_path = None
    row.thumb_path = None
    row.embedding = None
    row.deleted = True
    row.updated_at = datetime.now(timezone.utc)
    db.commit()
    return {"deleted": photo_id}


@app.get("/v1/scan-logs/summary")
def scan_log_summary(
    db: Session = Depends(get_db),
    _: str = Depends(admin_auth),
    since: Optional[datetime] = Query(default=None),
) -> dict:
    """User-wise ginti — kisne kitne scan kiye, kitne match nikle."""
    matched = func.count(ScanLog.matched_photo_id)
    stmt = select(
        ScanLog.operator_email,
        ScanLog.operator_role,
        func.count(ScanLog.id).label("scans"),
        matched.label("matches"),
        func.max(ScanLog.scanned_at).label("last_scan"),
    ).group_by(ScanLog.operator_email, ScanLog.operator_role)

    if since:
        stmt = stmt.where(ScanLog.scanned_at >= since)

    rows = db.execute(stmt.order_by(func.count(ScanLog.id).desc())).all()
    return {
        "users": [
            {
                "operator_email": r[0],
                "operator_role": r[1],
                "scans": int(r[2]),
                "matches": int(r[3]),
                "last_scan": r[4].isoformat() if r[4] else None,
            }
            for r in rows
        ]
    }
