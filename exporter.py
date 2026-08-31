"""Scan logs ke do export banata hai.

1. PDF  — aam aadmi ke liye. Kisne kitne scan kiye, kya match hua, photo ke
          saath. Court/client ko dikhane layak.
2. SQL  — technician ke liye. Local Postgres mein daal ke purana + naya data
          mila sakein. `ON CONFLICT DO NOTHING` hai, isliye dobara import
          karne se duplicate nahi bante.
"""

from __future__ import annotations

import base64
import io
from datetime import datetime, timezone
from typing import List, Optional

from fpdf import FPDF

from db import ScanLog

# ─────────────────────────── PDF ───────────────────────────

# fpdf ke built-in fonts sirf latin-1 lete hain. Profile titles mein em-dash
# (SUSPECTS OF SECURITY — PAGE 2) aur kabhi Hindi text bhi hota hai, isliye
# PDF mein jaane wala HAR string yahan se guzarta hai. Warna ek em-dash poori
# report ko fail kar deta hai.
_SUBS = {
    "\u2014": "-", "\u2013": "-", "\u2012": "-", "\u2212": "-",
    "\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"',
    "\u2026": "...", "\u2192": "->", "\u2190": "<-",
    "\u00a0": " ", "\u2022": "*", "\u20b9": "Rs.",
}


def _safe(text: Optional[str]) -> str:
    """latin-1 ke bahar ke characters hata deta hai (jo replace ho sakte hain
    unhe badal deta hai, baaki '?' ban jaate hain)."""
    if text is None:
        return "-"
    out = str(text)
    for bad, good in _SUBS.items():
        out = out.replace(bad, good)
    return out.encode("latin-1", "replace").decode("latin-1")



_NAVY = (27, 54, 93)
_GREY = (110, 110, 110)
_RED = (176, 42, 55)
_GREEN = (28, 110, 60)


class _Report(FPDF):
    def __init__(self, title: str, subtitle: str):
        super().__init__(orientation="P", unit="mm", format="A4")
        self._title = _safe(title)
        self._subtitle = _safe(subtitle)
        self.set_auto_page_break(auto=True, margin=18)

    def header(self) -> None:
        if self.page_no() == 1:
            return
        self.set_font("Helvetica", "", 8)
        self.set_text_color(*_GREY)
        self.cell(0, 6, self._title, align="L")
        self.cell(0, 6, self._subtitle, align="R", new_x="LMARGIN", new_y="NEXT")
        self.set_draw_color(210, 210, 210)
        self.line(self.l_margin, self.get_y(), self.w - self.r_margin, self.get_y())
        self.ln(4)

    def footer(self) -> None:
        self.set_y(-14)
        self.set_font("Helvetica", "", 8)
        self.set_text_color(*_GREY)
        self.cell(0, 6, f"Page {self.page_no()} of {{nb}}", align="C")


def _fmt(dt: Optional[datetime]) -> str:
    if dt is None:
        return "-"
    return dt.strftime("%d %b %Y, %I:%M %p")


def build_pdf(
    logs: List[ScanLog],
    *,
    generated_at: datetime,
    until: Optional[datetime] = None,
    include_images: bool = True,
) -> bytes:
    """Logs ka PDF report. `logs` newest-first ya oldest-first, koi bhi."""
    ordered = sorted(logs, key=lambda l: (l.scanned_at or generated_at))

    pdf = _Report("SABRE - Scan Report", f"Generated {generated_at:%d %b %Y}")
    pdf.alias_nb_pages()
    pdf.add_page()

    # ── Cover ──
    pdf.set_font("Helvetica", "B", 20)
    pdf.set_text_color(*_NAVY)
    pdf.cell(0, 12, "SABRE", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", "B", 13)
    pdf.cell(0, 8, "FACE SCAN ACTIVITY REPORT", new_x="LMARGIN", new_y="NEXT")
    pdf.ln(2)
    pdf.set_font("Helvetica", "", 10)
    pdf.set_text_color(60, 60, 60)
    pdf.cell(0, 6, f"Generated on: {_fmt(generated_at)}", new_x="LMARGIN", new_y="NEXT")
    if until:
        pdf.cell(0, 6, f"Covers scans up to: {_fmt(until)}",
                 new_x="LMARGIN", new_y="NEXT")
    pdf.cell(0, 6, f"Total scans in this report: {len(ordered)}",
             new_x="LMARGIN", new_y="NEXT")
    pdf.ln(6)

    # ── Plain-language explanation ──
    pdf.set_font("Helvetica", "B", 11)
    pdf.set_text_color(*_NAVY)
    pdf.cell(0, 7, "What this report shows", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", "", 9.5)
    pdf.set_text_color(60, 60, 60)
    pdf.multi_cell(
        0, 5.5,
        "Every time an operator scanned a face on the SABRE app, the app recorded "
        "it. This report lists each of those scans: who did it, when, the photo "
        "that was scanned, and which person in the database it matched (if any).\n\n"
        "A HIGH match percentage means the two faces are likely the same person. "
        "A LOW percentage, or 'NO MATCH', means the scanned face was not found in "
        "the database. The percentage is a computer estimate, not proof of "
        "identity - a person should always confirm before acting on it.",
    )
    pdf.ln(4)

    # ── Per-user summary ──
    per_user: dict[str, dict] = {}
    for l in ordered:
        u = per_user.setdefault(
            l.operator_email, {"scans": 0, "matches": 0, "last": None}
        )
        u["scans"] += 1
        if l.matched_photo_id:
            u["matches"] += 1
        if l.scanned_at and (u["last"] is None or l.scanned_at > u["last"]):
            u["last"] = l.scanned_at

    pdf.set_font("Helvetica", "B", 11)
    pdf.set_text_color(*_NAVY)
    pdf.cell(0, 7, "Summary by operator", new_x="LMARGIN", new_y="NEXT")
    pdf.ln(1)

    widths = [66, 24, 24, 26, 40]
    heads = ["Operator", "Scans", "Matched", "No match", "Last scan"]
    pdf.set_font("Helvetica", "B", 8.5)
    pdf.set_fill_color(*_NAVY)
    pdf.set_text_color(255, 255, 255)
    for w, h in zip(widths, heads):
        pdf.cell(w, 7, h, border=0, fill=True, align="L")
    pdf.ln()

    pdf.set_font("Helvetica", "", 8.5)
    pdf.set_text_color(40, 40, 40)
    for i, (email, st) in enumerate(
        sorted(per_user.items(), key=lambda kv: -kv[1]["scans"])
    ):
        fill = i % 2 == 0
        pdf.set_fill_color(245, 245, 245)
        cells = [
            _safe(email)[:40],
            str(st["scans"]),
            str(st["matches"]),
            str(st["scans"] - st["matches"]),
            _fmt(st["last"]),
        ]
        for w, c in zip(widths, cells):
            pdf.cell(w, 6.5, c, border="B", fill=fill, align="L")
        pdf.ln()

    # ── Scan-by-scan detail ──
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 12)
    pdf.set_text_color(*_NAVY)
    pdf.cell(0, 8, "Scan details", new_x="LMARGIN", new_y="NEXT")
    pdf.ln(1)

    for idx, l in enumerate(ordered, start=1):
        matched = bool(l.matched_photo_id)
        # Naya block page par fit hona chahiye
        if pdf.get_y() > pdf.h - 70:
            pdf.add_page()

        top = pdf.get_y()

        # Scanned photo (agar hai)
        img_w = 32.0
        drew_image = False
        if include_images and l.scan_image:
            try:
                pdf.image(io.BytesIO(l.scan_image), x=pdf.l_margin, y=top,
                          w=img_w, h=img_w)
                drew_image = True
            except Exception:
                drew_image = False
        if not drew_image:
            pdf.set_draw_color(200, 200, 200)
            pdf.set_fill_color(238, 238, 238)
            pdf.rect(pdf.l_margin, top, img_w, img_w, style="DF")
            pdf.set_xy(pdf.l_margin, top + img_w / 2 - 3)
            pdf.set_font("Helvetica", "", 7)
            pdf.set_text_color(*_GREY)
            pdf.cell(img_w, 6, "no photo", align="C")

        # Text block
        tx = pdf.l_margin + img_w + 5
        pdf.set_xy(tx, top)
        pdf.set_font("Helvetica", "B", 10)
        pdf.set_text_color(*(_GREEN if matched else _RED))
        label = _safe(l.matched_title or l.matched_photo_id) if matched else "NO MATCH"
        pct = f"   ({l.match_percent:.1f}% similar)" if l.match_percent is not None else ""
        pdf.cell(0, 5.5, _safe(f"#{idx}  {label}{pct}"), new_x="LMARGIN", new_y="NEXT")

        pdf.set_x(tx)
        pdf.set_font("Helvetica", "", 8.5)
        pdf.set_text_color(60, 60, 60)
        pdf.cell(0, 5, _safe(f"Scanned by: {l.operator_email}  ({l.operator_role})"),
                 new_x="LMARGIN", new_y="NEXT")
        pdf.set_x(tx)
        pdf.cell(0, 5, f"When: {_fmt(l.scanned_at)}", new_x="LMARGIN", new_y="NEXT")
        pdf.set_x(tx)
        pdf.cell(0, 5, _safe(f"Device: {l.device_id}"), new_x="LMARGIN", new_y="NEXT")
        pdf.set_x(tx)
        faces = l.faces_detected
        pdf.cell(0, 5, f"Faces found in photo: {faces}",
                 new_x="LMARGIN", new_y="NEXT")
        if l.notes:
            pdf.set_x(tx)
            pdf.set_text_color(150, 90, 20)
            pdf.cell(0, 5, _safe(f"Note: {l.notes}"), new_x="LMARGIN", new_y="NEXT")

        pdf.set_y(max(pdf.get_y(), top + img_w) + 4)
        pdf.set_draw_color(225, 225, 225)
        pdf.line(pdf.l_margin, pdf.get_y(), pdf.w - pdf.r_margin, pdf.get_y())
        pdf.ln(4)

    out = pdf.output()
    return bytes(out)


# ─────────────────────────── SQL ───────────────────────────

_SCHEMA = """-- SABRE scan_logs export
--
-- Local Postgres mein daalne ke liye:
--     createdb sabre_archive
--     psql sabre_archive -f this_file.sql
--
-- Ye file dobara import karne se duplicate NAHI bante (client_log_id UNIQUE +
-- ON CONFLICT DO NOTHING). Isliye purana aur naya export ek hi database mein
-- daal sakte hain — sab mil kar ek complete history ban jayegi.

CREATE TABLE IF NOT EXISTS scan_logs (
    id                BIGSERIAL PRIMARY KEY,
    client_log_id     TEXT UNIQUE NOT NULL,
    device_id         TEXT NOT NULL,
    operator_email    TEXT NOT NULL,
    operator_role     TEXT NOT NULL,
    scanned_at        TIMESTAMPTZ NOT NULL,
    received_at       TIMESTAMPTZ NOT NULL,
    faces_detected    INTEGER NOT NULL DEFAULT 0,
    scan_image_sha256 TEXT,
    scan_image        BYTEA,
    matched_photo_id  TEXT,
    matched_title     TEXT,
    match_percent     REAL,
    match_tier        TEXT,
    app_version       TEXT,
    notes             TEXT
);

CREATE INDEX IF NOT EXISTS ix_scan_logs_operator_time
    ON scan_logs (operator_email, scanned_at DESC);
CREATE INDEX IF NOT EXISTS ix_scan_logs_device_time
    ON scan_logs (device_id, scanned_at DESC);
CREATE INDEX IF NOT EXISTS ix_scan_logs_matched
    ON scan_logs (matched_photo_id);

BEGIN;
"""


def _sql_str(v: Optional[str]) -> str:
    if v is None:
        return "NULL"
    return "'" + v.replace("'", "''") + "'"


def _sql_num(v) -> str:
    return "NULL" if v is None else str(v)


def _sql_ts(v: Optional[datetime]) -> str:
    if v is None:
        return "NULL"
    if v.tzinfo is None:
        v = v.replace(tzinfo=timezone.utc)
    return "'" + v.isoformat() + "'"


def build_sql(logs: List[ScanLog], *, include_images: bool = True) -> str:
    """INSERT statements. Images base64 se decode hoti hain, taaki file plain
    text rahe aur psql se seedha chal jaye."""
    parts = [_SCHEMA]
    cols = (
        "client_log_id, device_id, operator_email, operator_role, scanned_at, "
        "received_at, faces_detected, scan_image_sha256, scan_image, "
        "matched_photo_id, matched_title, match_percent, match_tier, "
        "app_version, notes"
    )

    for l in sorted(logs, key=lambda x: x.id or 0):
        if include_images and l.scan_image:
            b64 = base64.b64encode(l.scan_image).decode()
            image_sql = f"decode('{b64}', 'base64')"
        else:
            image_sql = "NULL"

        values = ", ".join([
            _sql_str(l.client_log_id),
            _sql_str(l.device_id),
            _sql_str(l.operator_email),
            _sql_str(l.operator_role),
            _sql_ts(l.scanned_at),
            _sql_ts(l.received_at),
            _sql_num(l.faces_detected),
            _sql_str(l.scan_image_sha256),
            image_sql,
            _sql_str(l.matched_photo_id),
            _sql_str(l.matched_title),
            _sql_num(l.match_percent),
            _sql_str(l.match_tier),
            _sql_str(l.app_version),
            _sql_str(l.notes),
        ])
        parts.append(
            f"INSERT INTO scan_logs ({cols}) VALUES ({values})\n"
            f"    ON CONFLICT (client_log_id) DO NOTHING;\n"
        )

    parts.append("\nCOMMIT;\n")
    parts.append(f"-- {len(logs)} rows exported\n")
    return "".join(parts)
