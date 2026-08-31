"""Database models for the SABRE server.

Do table groups:
  * scan_logs  — har face scan ka audit record (kisne kiya, kiska match nikla)
  * gallery_embeddings — server-side face search ke liye embeddings

Default DB PostgreSQL hai (same VM par chalta hai). Chhote setup ke liye
DATABASE_URL ko sqlite:///sabre.db kar dene se bhi chal jaayega.
"""

from datetime import datetime, timezone
import os
import socket
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    DateTime,
    Float,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    create_engine,
)
from sqlalchemy.orm import declarative_base, sessionmaker

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///sabre.db")

# Neon / Render / Heroku plain "postgresql://" ya "postgres://" dete hain, par
# SQLAlchemy ko driver chahiye. Isliye khud hi normalize kar dete hain — aap
# connection string bina badle paste kar sakte hain.
if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = DATABASE_URL.replace("postgres://", "postgresql+psycopg://", 1)
elif DATABASE_URL.startswith("postgresql://"):
    DATABASE_URL = DATABASE_URL.replace("postgresql://", "postgresql+psycopg://", 1)


def _force_ipv4(url: str) -> str:
    """Host ka IPv4 resolve karke `hostaddr` set kar deta hai.

    Kyun: Render (aur kai hosts) ke paas IPv6 outbound nahi hota, par Neon ka
    hostname A aur AAAA dono deta hai. libpq AAAA pehle try karta hai aur
    "Network is unreachable" de kar mar jaata hai.

    `host` ko chhedte nahi — sirf `hostaddr` add karte hain. Isse TCP connection
    IPv4 par jaata hai, par SNI aur TLS verification hostname se hi hote hain,
    jo Neon ke SNI-based routing ke liye zaroori hai.

    A record na mile to URL waisa hi chhod dete hain.
    """
    if "+psycopg" not in url:
        return url
    try:
        parsed = urlparse(url)
        if not parsed.hostname or "hostaddr" in parsed.query:
            return url
        infos = socket.getaddrinfo(
            parsed.hostname, parsed.port or 5432, socket.AF_INET, socket.SOCK_STREAM
        )
        if not infos:
            return url
        ipv4 = infos[0][4][0]
        params = dict(parse_qsl(parsed.query))
        params["hostaddr"] = ipv4

        # NOTE: yahan `options=endpoint=<id>` mat bhejein. hostaddr ke saath bhi
        # libpq SNI hostname se hi bhejta hai, aur Neon usi se project resolve
        # kar leta hai. Dono bhejne par Neon dono ko compare karta hai aur
        # "Inconsistent project name inferred from SNI" de kar reject kar deta
        # hai (pooled host ka SNI '-pooler' ke saath aata hai).
        return urlunparse(parsed._replace(query=urlencode(params)))
    except (socket.gaierror, ValueError):
        # DNS fail ya galat URL — waise hi chhod do, asli error connect par
        # zyada saaf dikhega.
        return url


if os.getenv("FORCE_IPV4", "true").lower() == "true":
    DATABASE_URL = _force_ipv4(DATABASE_URL)

# SQLite ko multi-thread ke liye alag flag chahiye; Postgres ko nahi.
_connect_args = {"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {}

engine = create_engine(DATABASE_URL, pool_pre_ping=True, connect_args=_connect_args)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
Base = declarative_base()


def _now() -> datetime:
    return datetime.now(timezone.utc)


class ScanLog(Base):
    """Ek row = ek face scan.

    Privacy note: default mein scan ki hui image STORE NAHI hoti — sirf uska
    SHA-256 hash rakha jaata hai (`scan_image_sha256`). Isse ye prove kiya ja
    sakta hai ki kaunsi image scan hui thi, bina biometric image server par
    rakhe. Image bhi rakhni ho to STORE_SCAN_IMAGES=true karein (soch kar).
    """

    __tablename__ = "scan_logs"

    # SQLite sirf INTEGER PRIMARY KEY ko autoincrement karta hai, isliye variant.
    # Postgres par ye BIGSERIAL hi rahega.
    id = Column(
        BigInteger().with_variant(Integer, "sqlite"),
        primary_key=True,
        autoincrement=True,
    )

    # Device se aaya UUID. UNIQUE hai, isliye offline queue safely retry kar
    # sakti hai — same log dobara bheja to duplicate row nahi banegi.
    client_log_id = Column(String(64), unique=True, nullable=False)

    # KISNE scan kiya
    device_id = Column(String(128), nullable=False)
    operator_email = Column(String(190), nullable=False)
    operator_role = Column(String(32), nullable=False)

    # KAB
    scanned_at = Column(DateTime(timezone=True), nullable=False)  # device ka time
    received_at = Column(DateTime(timezone=True), nullable=False, default=_now)

    # KYA scan hua
    faces_detected = Column(Integer, nullable=False, default=0)
    scan_image_sha256 = Column(String(64), nullable=True)
    scan_image = Column(LargeBinary, nullable=True)  # sirf opt-in par bharti hai

    # KISKE saath match hua (null = koi match nahi)
    matched_photo_id = Column(String(64), nullable=True)
    matched_title = Column(Text, nullable=True)
    match_percent = Column(Float, nullable=True)
    match_tier = Column(String(32), nullable=True)

    app_version = Column(String(32), nullable=True)
    notes = Column(Text, nullable=True)


# User-wise aur device-wise history nikalne ke liye — inke bina bade table par
# query slow ho jaayegi.
Index("ix_scan_logs_operator_time", ScanLog.operator_email, ScanLog.scanned_at.desc())
Index("ix_scan_logs_device_time", ScanLog.device_id, ScanLog.scanned_at.desc())
Index("ix_scan_logs_matched", ScanLog.matched_photo_id)


class GalleryEmbedding(Base):
    """Server-side face gallery — /v1/search isi par chalta hai."""

    __tablename__ = "gallery_embeddings"

    photo_id = Column(String(64), primary_key=True)
    title = Column(Text, nullable=False, default="")
    # 512 float32 = 2048 bytes. Raw bytes hi rakhte hain — parsing tez hai.
    embedding = Column(LargeBinary, nullable=False)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=_now)


class Photo(Base):
    """Gallery ka ek profile — sabhi devices par sync hota hai.

    Image files Supabase Storage mein hain (`display_path` / `thumb_path`),
    yahan sirf metadata + embedding. Isse Neon ka 0.5 GB logs ke liye bacha
    rehta hai.

    `deleted` par dhyan dein: row delete NAHI karte, flag lagate hain. Warna
    jo device offline tha use pata hi nahi chalega ki photo hataayi gayi thi —
    wo apni local copy rakhe rahega. Ye "tombstone" pattern hai.
    """

    __tablename__ = "photos"

    id = Column(String(64), primary_key=True)          # app ka photo id
    title = Column(Text, nullable=False, default="")
    description = Column(Text, nullable=False, default="")

    # Searchable metadata. NOTE: Aadhaar / phone / address jaan-boojh kar
    # yahan NAHI hain — wo phone par hi rehte hain (DPDP exposure kam rakhne
    # ke liye). Sirf wahi fields jo pehchan ke liye zaroori hain.
    source = Column(Text, nullable=True)
    location = Column(Text, nullable=True)
    date_taken = Column(Text, nullable=True)
    camera = Column(Text, nullable=True)

    display_path = Column(Text, nullable=True)
    thumb_path = Column(Text, nullable=True)
    image_sha256 = Column(String(64), nullable=True)

    # 512 float32 = 2048 bytes. Isse device ko photo download kiye bina hi
    # matching ke liye vector mil jaata hai.
    embedding = Column(LargeBinary, nullable=True)

    uploaded_by = Column(String(190), nullable=True)
    deleted = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=_now)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=_now)


# Delta sync ka dil: "mere last sync ke baad kya badla?" — iske bina har device
# poori gallery dobara maangega.
Index("ix_photos_updated", Photo.updated_at)


def init_db() -> None:
    Base.metadata.create_all(engine)


def storage_bytes() -> int:
    """DB ne kitni jagah li hai (bytes).

    Postgres par pg_database_size, SQLite par file ka size. 0 = pata nahi
    chala (query fail hui) — caller ko isse handle karna chahiye.
    """
    from sqlalchemy import text

    try:
        with engine.connect() as conn:
            if DATABASE_URL.startswith("sqlite"):
                row = conn.execute(
                    text("SELECT page_count * page_size FROM pragma_page_count(), "
                         "pragma_page_size()")
                ).first()
            else:
                row = conn.execute(
                    text("SELECT pg_database_size(current_database())")
                ).first()
            return int(row[0]) if row and row[0] is not None else 0
    except Exception:
        return 0
