"""XportPRO Connect HTTP server and REST API.

Serves the static frontend and enforces server-side session authentication,
role/shipment-participant authorization, input validation, private document
storage, and controlled CSV milestone imports.
"""

from __future__ import annotations

import base64
import csv
import io
import json
import mimetypes
import os
import re
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlparse

from db import (
    ACTIVITY_STATUSES,
    ALLOWED_UPLOAD_EXTENSIONS,
    BASE_DIR,
    DEFAULT_DB_PATH,
    DOCUMENT_TYPES,
    MAX_UPLOAD_BYTES,
    MILESTONE_STAGES,
    PRIVATE_UPLOADS_DIR,
    REQUEST_SERVICES,
    SERVICE_CATEGORIES,
    SHIPMENT_STATUSES,
    explainable_match_providers,
    get_connection,
    init_db,
    utc_now_iso,
    verify_password,
)

SESSION_COOKIE_NAME = "xportpro_session"
SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]+")


class ApiError(Exception):
    def __init__(self, status_code: int, message: str, details: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.message = message
        self.details = details or {}


def sanitize_filename(raw_name: str) -> str:
    base = Path(raw_name or "upload.bin").name
    cleaned = SAFE_FILENAME_RE.sub("_", base).strip("._")
    return cleaned or "document.bin"


def parse_json_body(handler: BaseHTTPRequestHandler, max_bytes: int = 10 * 1024 * 1024) -> Dict[str, Any]:
    raw_len = handler.headers.get("Content-Length")
    if not raw_len:
        return {}
    try:
        length = int(raw_len)
    except ValueError as exc:
        raise ApiError(400, "Invalid Content-Length header.") from exc
    if length <= 0:
        return {}
    if length > max_bytes:
        raise ApiError(413, "Request payload exceeds the maximum allowed size.")
    raw = handler.rfile.read(length)
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ApiError(400, "Invalid JSON payload.") from exc
    if not isinstance(data, dict):
        raise ApiError(400, "JSON body must be an object.")
    return data


def is_shipment_participant(conn: sqlite3.Connection, shipment_id: int, org_id: int) -> bool:
    row = conn.execute(
        """SELECT 1 FROM shipments s
           LEFT JOIN shipment_participants sp
             ON sp.shipment_id = s.id AND sp.organization_id = ?
           WHERE s.id = ? AND (s.exporter_org_id = ? OR sp.organization_id IS NOT NULL)
           LIMIT 1""",
        (org_id, shipment_id, org_id),
    ).fetchone()
    return row is not None


def get_shipment_or_404(conn: sqlite3.Connection, shipment_id: int) -> sqlite3.Row:
    row = conn.execute(
        """SELECT s.*, o.name AS exporter_org_name
           FROM shipments s
           JOIN organizations o ON o.id = s.exporter_org_id
           WHERE s.id = ?""",
        (shipment_id,),
    ).fetchone()
    if not row:
        raise ApiError(404, "Shipment not found.")
    return row


def require_shipment_access(conn: sqlite3.Connection, shipment_id: int, user: Dict[str, Any]) -> sqlite3.Row:
    shipment = get_shipment_or_404(conn, shipment_id)
    if not is_shipment_participant(conn, shipment_id, user["organization_id"]):
        raise ApiError(403, "Access denied: your organization is not a participant on this shipment.")
    return shipment


def add_audit_event(
    conn: sqlite3.Connection,
    shipment_id: Optional[int],
    user: Dict[str, Any],
    action: str,
    summary: str,
    metadata: Optional[Dict[str, Any]] = None,
) -> None:
    conn.execute(
        """INSERT INTO audit_events (shipment_id, actor_user_id, actor_org_id, action, summary, metadata_json, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (
            shipment_id,
            user["id"],
            user["organization_id"],
            action,
            summary,
            json.dumps(metadata or {}),
            utc_now_iso(),
        ),
    )


def create_notification(
    conn: sqlite3.Connection,
    recipient_org_id: int,
    shipment_id: Optional[int],
    category: str,
    title: str,
    body: str,
) -> None:
    conn.execute(
        """INSERT INTO notifications (recipient_org_id, shipment_id, category, title, body, channel, is_read, created_at)
           VALUES (?, ?, ?, ?, ?, 'in_app_only', 0, ?)""",
        (recipient_org_id, shipment_id, category, title, body, utc_now_iso()),
    )


def notify_other_participants(
    conn: sqlite3.Connection,
    shipment_id: int,
    actor_org_id: int,
    category: str,
    title: str,
    body: str,
) -> None:
    rows = conn.execute(
        "SELECT DISTINCT organization_id FROM shipment_participants WHERE shipment_id = ? AND organization_id != ?",
        (shipment_id, actor_org_id),
    ).fetchall()
    for row in rows:
        create_notification(conn, row["organization_id"], shipment_id, category, title, body)


def serialize_provider(row: sqlite3.Row) -> Dict[str, Any]:
    return {
        "id": row["id"],
        "organization_id": row["organization_id"],
        "display_name": row["display_name"],
        "primary_category": row["primary_category"],
        "service_categories": json.loads(row["service_categories_json"]),
        "operating_locations": json.loads(row["operating_locations_json"]),
        "trade_lanes": json.loads(row["trade_lanes_json"]),
        "cargo_types": json.loads(row["cargo_types_json"]),
        "verification_status": row["verification_status"],
        "verification_note": row["verification_note"],
        "verified_fields": json.loads(row["verified_fields_json"]),
        "summary": row["summary"],
        "contact_name": row["contact_name"],
        "contact_email": row["contact_email"],
        "contact_phone": row["contact_phone"],
        "profile_status": row["profile_status"],
        "is_demo": bool(row["is_demo"]),
        "updated_at": row["updated_at"],
    }


def serialize_shipment_summary(conn: sqlite3.Connection, row: sqlite3.Row) -> Dict[str, Any]:
    sid = row["id"]
    participant_count = conn.execute(
        "SELECT COUNT(*) FROM shipment_participants WHERE shipment_id = ?", (sid,)
    ).fetchone()[0]
    pending_activities = conn.execute(
        "SELECT COUNT(*) FROM activities WHERE shipment_id = ? AND status NOT IN ('Completed', 'Declined')",
        (sid,),
    ).fetchone()[0]
    completed_milestones = conn.execute(
        "SELECT COUNT(*) FROM milestones WHERE shipment_id = ? AND status = 'Completed'", (sid,)
    ).fetchone()[0]
    total_milestones = conn.execute(
        "SELECT COUNT(*) FROM milestones WHERE shipment_id = ?", (sid,)
    ).fetchone()[0]
    doc_count = conn.execute("SELECT COUNT(*) FROM documents WHERE shipment_id = ?", (sid,)).fetchone()[0]
    return {
        "id": sid,
        "reference_code": row["reference_code"],
        "exporter_org_id": row["exporter_org_id"],
        "exporter_org_name": row["exporter_org_name"],
        "title": row["title"],
        "buyer_name": row["buyer_name"],
        "origin_location": row["origin_location"],
        "destination_location": row["destination_location"],
        "trade_lane": row["trade_lane"],
        "cargo_type": row["cargo_type"],
        "incoterm": row["incoterm"],
        "weight_kg": row["weight_kg"],
        "target_dispatch_date": row["target_dispatch_date"],
        "status": row["status"],
        "notes": row["notes"],
        "participant_count": participant_count,
        "pending_activities": pending_activities,
        "completed_milestones": completed_milestones,
        "total_milestones": total_milestones,
        "document_count": doc_count,
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def serialize_request(conn: sqlite3.Connection, row: sqlite3.Row) -> Dict[str, Any]:
    events = conn.execute(
        """SELECT re.*, u.name AS actor_name, o.name AS actor_org_name
           FROM request_events re
           JOIN users u ON u.id = re.actor_user_id
           JOIN organizations o ON o.id = re.actor_org_id
           WHERE re.request_id = ?
           ORDER BY re.created_at ASC, re.id ASC""",
        (row["id"],),
    ).fetchall()
    return {
        "id": row["id"],
        "shipment_id": row["shipment_id"],
        "shipment_reference": row["shipment_reference"],
        "shipment_title": row["shipment_title"],
        "trade_lane": row["trade_lane"],
        "requester_org_id": row["requester_org_id"],
        "requester_org_name": row["requester_org_name"],
        "provider_org_id": row["provider_org_id"],
        "provider_org_name": row["provider_org_name"],
        "service_type": row["service_type"],
        "requirements": json.loads(row["requirements_json"]),
        "required_by_date": row["required_by_date"],
        "status": row["status"],
        "quoted_amount": row["quoted_amount"],
        "quoted_currency": row["quoted_currency"],
        "estimated_transit_days": row["estimated_transit_days"],
        "provider_notes": row["provider_notes"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "events": [
            {
                "id": ev["id"],
                "event_type": ev["event_type"],
                "message": ev["message"],
                "actor_name": ev["actor_name"],
                "actor_org_name": ev["actor_org_name"],
                "created_at": ev["created_at"],
            }
            for ev in events
        ],
    }


class XportPROApp:
    def __init__(self, db_path: Path = DEFAULT_DB_PATH, uploads_dir: Path = PRIVATE_UPLOADS_DIR) -> None:
        self.db_path = db_path
        self.uploads_dir = uploads_dir
        init_db(self.db_path, self.uploads_dir)

    def conn(self) -> sqlite3.Connection:
        return get_connection(self.db_path)

    def authenticate_request(self, handler: BaseHTTPRequestHandler) -> Optional[Dict[str, Any]]:
        token = handler.headers.get("X-Session-Token")
        if not token:
            cookie_hdr = handler.headers.get("Cookie", "")
            if cookie_hdr:
                jar = cookies.SimpleCookie()
                try:
                    jar.load(cookie_hdr)
                    if SESSION_COOKIE_NAME in jar:
                        token = jar[SESSION_COOKIE_NAME].value
                except cookies.CookieError:
                    token = None
        if not token:
            return None

        with self.conn() as conn:
            row = conn.execute(
                """SELECT u.id, u.organization_id, u.name, u.email, u.role, u.title, u.is_demo,
                          o.name AS organization_name, o.org_type, s.expires_at
                   FROM sessions s
                   JOIN users u ON u.id = s.user_id
                   JOIN organizations o ON o.id = u.organization_id
                   WHERE s.token = ?""",
                (token,),
            ).fetchone()
            if not row:
                return None
            if row["expires_at"] < utc_now_iso():
                conn.execute("DELETE FROM sessions WHERE token = ?", (token,))
                conn.commit()
                return None
            return {
                "id": row["id"],
                "organization_id": row["organization_id"],
                "organization_name": row["organization_name"],
                "org_type": row["org_type"],
                "name": row["name"],
                "email": row["email"],
                "role": row["role"],
                "title": row["title"],
                "is_demo": bool(row["is_demo"]),
                "session_token": token,
            }

    def require_auth(self, handler: BaseHTTPRequestHandler) -> Dict[str, Any]:
        user = self.authenticate_request(handler)
        if not user:
            raise ApiError(401, "Authentication required. Please sign in with a demo account.")
        return user


class XportPROHandler(BaseHTTPRequestHandler):
    server_version = "XportPROConnect/1.0"

    @property
    def app(self) -> XportPROApp:
        return self.server.app  # type: ignore[attr-defined]

    def log_message(self, format: str, *args: Any) -> None:
        # Suppress noisy default stderr logging during test runs when quiet
        if os.environ.get("XPORTPRO_QUIET") == "1":
            return
        super().log_message(format, *args)

    def send_json(
        self,
        status_code: int,
        payload: Any,
        extra_headers: Optional[List[Tuple[str, str]]] = None,
    ) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if extra_headers:
            for k, v in extra_headers:
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def send_file_response(self, file_path: Path, content_type: str, download_name: Optional[str] = None) -> None:
        data = file_path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Content-Type-Options", "nosniff")
        if download_name:
            self.send_header("Content-Disposition", f'attachment; filename="{sanitize_filename(download_name)}"')
            self.send_header("Cache-Control", "private, no-store")
        self.end_headers()
        self.wfile.write(data)

    def handle_error_exception(self, exc: Exception) -> None:
        if isinstance(exc, ApiError):
            self.send_json(exc.status_code, {"error": exc.message, "details": exc.details})
        else:
            self.send_json(500, {"error": f"Internal server error: {exc}"})

    def do_GET(self) -> None:
        try:
            self._route_get()
        except Exception as exc:
            self.handle_error_exception(exc)

    def do_POST(self) -> None:
        try:
            self._route_post()
        except Exception as exc:
            self.handle_error_exception(exc)

    def do_PATCH(self) -> None:
        try:
            self._route_patch()
        except Exception as exc:
            self.handle_error_exception(exc)

    def _route_get(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        # Static frontend files (explicit allowlist — never serve .db or private_uploads/)
        static_map = {
            "/": ("index.html", "text/html; charset=utf-8"),
            "/index.html": ("index.html", "text/html; charset=utf-8"),
            "/styles.css": ("styles.css", "text/css; charset=utf-8"),
            "/app.js": ("app.js", "application/javascript; charset=utf-8"),
        }
        if path in static_map:
            fname, ctype = static_map[path]
            fpath = BASE_DIR / fname
            if not fpath.exists():
                raise ApiError(404, f"Asset {fname} not found.")
            self.send_file_response(fpath, ctype)
            return

        if path == "/api/health":
            self.send_json(200, {"status": "ok", "mode": "demo", "timestamp": utc_now_iso()})
            return

        if path == "/api/demo/accounts":
            with self.app.conn() as conn:
                rows = conn.execute(
                    """SELECT u.id, u.name, u.email, u.role, u.title, o.id AS organization_id, o.name AS organization_name,
                              p.verification_status
                       FROM users u
                       JOIN organizations o ON o.id = u.organization_id
                       LEFT JOIN providers p ON p.organization_id = o.id
                       WHERE u.id <= 4
                       ORDER BY u.id ASC"""
                ).fetchall()
            self.send_json(200, {
                "demo_password_hint": "demo1234",
                "accounts": [dict(r) for r in rows],
            })
            return

        if path == "/api/auth/me":
            user = self.app.authenticate_request(self)
            self.send_json(200, {
                "user": user,
                "constants": {
                    "service_categories": SERVICE_CATEGORIES,
                    "request_services": REQUEST_SERVICES,
                    "activity_statuses": ACTIVITY_STATUSES,
                    "shipment_statuses": SHIPMENT_STATUSES,
                    "milestone_stages": MILESTONE_STAGES,
                    "document_types": DOCUMENT_TYPES,
                    "allowed_upload_extensions": sorted(ALLOWED_UPLOAD_EXTENSIONS),
                    "max_upload_bytes": MAX_UPLOAD_BYTES,
                },
            })
            return

        if path == "/api/imports/template":
            _ = self.app.require_auth(self)
            csv_text = (
                "shipment_reference,stage_name,status,notes\n"
                "EXP-2026-104,Factory Pickup,Completed,Picked up from Bhiwandi warehouse via CSV import\n"
                "EXP-2026-104,Export Customs Clearance,Completed,Shipping Bill LEO granted manually\n"
            )
            data = csv_text.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/csv; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Content-Disposition", 'attachment; filename="xportpro_milestone_import_template.csv"')
            self.end_headers()
            self.wfile.write(data)
            return

        # All endpoints below require authentication
        user = self.app.require_auth(self)

        if path == "/api/dashboard":
            self.send_json(200, self._build_dashboard(user))
            return

        if path == "/api/providers":
            self.send_json(200, self._list_providers(qs))
            return

        if path == "/api/providers/match":
            self.send_json(200, self._match_providers(user, qs))
            return

        m_provider = re.fullmatch(r"/api/providers/(\d+)", path)
        if m_provider:
            pid = int(m_provider.group(1))
            with self.app.conn() as conn:
                row = conn.execute("SELECT * FROM providers WHERE id = ?", (pid,)).fetchone()
                if not row:
                    raise ApiError(404, "Provider profile not found.")
                self.send_json(200, {"provider": serialize_provider(row)})
            return

        if path == "/api/shipments":
            self.send_json(200, self._list_shipments(user, qs))
            return

        m_shipment = re.fullmatch(r"/api/shipments/(\d+)", path)
        if m_shipment:
            sid = int(m_shipment.group(1))
            self.send_json(200, self._get_shipment_detail(user, sid))
            return

        if path == "/api/requests":
            self.send_json(200, self._list_requests(user))
            return

        m_doc_download = re.fullmatch(r"/api/documents/(\d+)/download", path)
        if m_doc_download:
            doc_id = int(m_doc_download.group(1))
            self._download_document(user, doc_id)
            return

        if path == "/api/notifications":
            with self.app.conn() as conn:
                rows = conn.execute(
                    """SELECT * FROM notifications
                       WHERE recipient_org_id = ?
                       ORDER BY created_at DESC, id DESC
                       LIMIT 40""",
                    (user["organization_id"],),
                ).fetchall()
                unread = sum(1 for r in rows if r["is_read"] == 0)
            self.send_json(200, {
                "unread_count": unread,
                "notifications": [dict(r) for r in rows],
            })
            return

        if path == "/api/imports/history":
            with self.app.conn() as conn:
                rows = conn.execute(
                    """SELECT ij.*, u.name AS actor_name, o.name AS actor_org_name
                       FROM import_jobs ij
                       JOIN users u ON u.id = ij.actor_user_id
                       JOIN organizations o ON o.id = ij.actor_org_id
                       WHERE ij.actor_org_id = ?
                       ORDER BY ij.created_at DESC, ij.id DESC
                       LIMIT 20""",
                    (user["organization_id"],),
                ).fetchall()
            self.send_json(200, {
                "jobs": [
                    {
                        "id": r["id"],
                        "filename": r["filename"],
                        "total_rows": r["total_rows"],
                        "applied_rows": r["applied_rows"],
                        "rejected_rows": r["rejected_rows"],
                        "report": json.loads(r["report_json"]),
                        "actor_name": r["actor_name"],
                        "actor_org_name": r["actor_org_name"],
                        "created_at": r["created_at"],
                    }
                    for r in rows
                ]
            })
            return

        raise ApiError(404, f"Endpoint not found: {path}")

    def _route_post(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        body = parse_json_body(self)

        if path == "/api/auth/login":
            self._handle_login(body)
            return

        if path == "/api/auth/logout":
            user = self.app.authenticate_request(self)
            if user:
                with self.app.conn() as conn:
                    conn.execute("DELETE FROM sessions WHERE token = ?", (user["session_token"],))
                    conn.commit()
            self.send_json(
                200,
                {"ok": True},
                extra_headers=[
                    ("Set-Cookie", f"{SESSION_COOKIE_NAME}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0")
                ],
            )
            return

        user = self.app.require_auth(self)

        if path == "/api/shipments":
            self.send_json(201, self._create_shipment(user, body))
            return

        m_part = re.fullmatch(r"/api/shipments/(\d+)/participants", path)
        if m_part:
            self.send_json(201, self._add_participant(user, int(m_part.group(1)), body))
            return

        if path == "/api/requests":
            self.send_json(201, self._create_request(user, body))
            return

        m_req_resp = re.fullmatch(r"/api/requests/(\d+)/respond", path)
        if m_req_resp:
            self.send_json(200, self._respond_request(user, int(m_req_resp.group(1)), body))
            return

        m_act = re.fullmatch(r"/api/shipments/(\d+)/activities", path)
        if m_act:
            self.send_json(201, self._create_activity(user, int(m_act.group(1)), body))
            return

        m_act_status = re.fullmatch(r"/api/activities/(\d+)/status", path)
        if m_act_status:
            self.send_json(200, self._update_activity_status(user, int(m_act_status.group(1)), body))
            return

        m_act_remind = re.fullmatch(r"/api/activities/(\d+)/remind", path)
        if m_act_remind:
            self.send_json(200, self._remind_activity(user, int(m_act_remind.group(1)), body))
            return

        m_mile = re.fullmatch(r"/api/milestones/(\d+)/update", path)
        if m_mile:
            self.send_json(200, self._update_milestone(user, int(m_mile.group(1)), body))
            return

        m_doc = re.fullmatch(r"/api/shipments/(\d+)/documents", path)
        if m_doc:
            self.send_json(201, self._upload_document(user, int(m_doc.group(1)), body))
            return

        m_msg = re.fullmatch(r"/api/shipments/(\d+)/messages", path)
        if m_msg:
            self.send_json(201, self._post_message(user, int(m_msg.group(1)), body))
            return

        if path == "/api/notifications/read":
            notif_id = body.get("notification_id")
            with self.app.conn() as conn:
                if notif_id is not None:
                    conn.execute(
                        "UPDATE notifications SET is_read = 1 WHERE id = ? AND recipient_org_id = ?",
                        (int(notif_id), user["organization_id"]),
                    )
                else:
                    conn.execute(
                        "UPDATE notifications SET is_read = 1 WHERE recipient_org_id = ?",
                        (user["organization_id"],),
                    )
                conn.commit()
            self.send_json(200, {"ok": True})
            return

        if path == "/api/imports/milestones":
            self.send_json(200, self._import_milestones_csv(user, body))
            return

        raise ApiError(404, f"Endpoint not found: {path}")

    def _route_patch(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        body = parse_json_body(self)
        user = self.app.require_auth(self)

        if path == "/api/providers/me":
            self.send_json(200, self._update_my_provider_profile(user, body))
            return

        raise ApiError(404, f"Endpoint not found: {path}")

    # --- Handlers ---

    def _handle_login(self, body: Dict[str, Any]) -> None:
        email = str(body.get("email") or "").strip().lower()
        password = str(body.get("password") or "")
        if not email or not password:
            raise ApiError(400, "Email and password are required.")

        with self.app.conn() as conn:
            row = conn.execute(
                """SELECT u.*, o.name AS organization_name, o.org_type
                   FROM users u
                   JOIN organizations o ON o.id = u.organization_id
                   WHERE lower(u.email) = ?""",
                (email,),
            ).fetchone()
            if not row or not verify_password(password, row["password_hash"]):
                raise ApiError(401, "Invalid email or password.")

            token = secrets.token_urlsafe(32)
            expires = utc_now_iso(offset_hours=24)
            conn.execute(
                "INSERT INTO sessions (token, user_id, created_at, expires_at) VALUES (?, ?, ?, ?)",
                (token, row["id"], utc_now_iso(), expires),
            )
            conn.commit()

        user_payload = {
            "id": row["id"],
            "organization_id": row["organization_id"],
            "organization_name": row["organization_name"],
            "org_type": row["org_type"],
            "name": row["name"],
            "email": row["email"],
            "role": row["role"],
            "title": row["title"],
            "is_demo": bool(row["is_demo"]),
            "session_token": token,
        }
        self.send_json(
            200,
            {"user": user_payload},
            extra_headers=[
                ("Set-Cookie", f"{SESSION_COOKIE_NAME}={token}; Path=/; HttpOnly; SameSite=Lax; Max-Age=86400")
            ],
        )

    def _build_dashboard(self, user: Dict[str, Any]) -> Dict[str, Any]:
        org_id = user["organization_id"]
        with self.app.conn() as conn:
            shipments = conn.execute(
                """SELECT DISTINCT s.*, o.name AS exporter_org_name
                   FROM shipments s
                   JOIN organizations o ON o.id = s.exporter_org_id
                   LEFT JOIN shipment_participants sp
                     ON sp.shipment_id = s.id AND sp.organization_id = ?
                   WHERE s.exporter_org_id = ? OR sp.organization_id IS NOT NULL
                   ORDER BY s.updated_at DESC""",
                (org_id, org_id),
            ).fetchall()

            if user["role"] == "exporter":
                open_requests = conn.execute(
                    "SELECT COUNT(*) FROM service_requests WHERE requester_org_id = ? AND status IN ('Requested', 'Clarification Needed', 'Quoted')",
                    (org_id,),
                ).fetchone()[0]
                assigned_activities = conn.execute(
                    """SELECT a.*, s.reference_code, o.name AS assigned_org_name
                       FROM activities a
                       JOIN shipments s ON s.id = a.shipment_id
                       JOIN organizations o ON o.id = a.assigned_org_id
                       WHERE s.exporter_org_id = ? AND a.status NOT IN ('Completed', 'Declined')
                       ORDER BY a.due_date ASC LIMIT 8""",
                    (org_id,),
                ).fetchall()
            else:
                open_requests = conn.execute(
                    "SELECT COUNT(*) FROM service_requests WHERE provider_org_id = ? AND status IN ('Requested', 'Clarification Needed', 'Quoted')",
                    (org_id,),
                ).fetchone()[0]
                assigned_activities = conn.execute(
                    """SELECT a.*, s.reference_code, o.name AS assigned_org_name
                       FROM activities a
                       JOIN shipments s ON s.id = a.shipment_id
                       JOIN organizations o ON o.id = a.assigned_org_id
                       WHERE a.assigned_org_id = ? AND a.status NOT IN ('Completed', 'Declined')
                       ORDER BY a.due_date ASC LIMIT 8""",
                    (org_id,),
                ).fetchall()

            unread_notifications = conn.execute(
                "SELECT COUNT(*) FROM notifications WHERE recipient_org_id = ? AND is_read = 0",
                (org_id,),
            ).fetchone()[0]

            recent_audit = conn.execute(
                """SELECT ae.*, u.name AS actor_name, o.name AS actor_org_name, s.reference_code
                   FROM audit_events ae
                   JOIN users u ON u.id = ae.actor_user_id
                   JOIN organizations o ON o.id = ae.actor_org_id
                   LEFT JOIN shipments s ON s.id = ae.shipment_id
                   LEFT JOIN shipment_participants sp
                     ON sp.shipment_id = ae.shipment_id AND sp.organization_id = ?
                   WHERE ae.shipment_id IS NULL
                      OR s.exporter_org_id = ?
                      OR sp.organization_id IS NOT NULL
                   ORDER BY ae.created_at DESC, ae.id DESC
                   LIMIT 10""",
                (org_id, org_id),
            ).fetchall()

            provider_count = conn.execute("SELECT COUNT(*) FROM providers").fetchone()[0]

        return {
            "metrics": {
                "accessible_shipments": len(shipments),
                "open_service_requests": open_requests,
                "active_activities": len(assigned_activities),
                "unread_notifications": unread_notifications,
                "directory_providers": provider_count,
            },
            "recent_shipments": [
                {
                    "id": s["id"],
                    "reference_code": s["reference_code"],
                    "title": s["title"],
                    "trade_lane": s["trade_lane"],
                    "status": s["status"],
                    "target_dispatch_date": s["target_dispatch_date"],
                }
                for s in shipments[:5]
            ],
            "attention_activities": [dict(a) for a in assigned_activities],
            "recent_audit": [dict(a) for a in recent_audit],
        }

    def _list_providers(self, qs: Dict[str, List[str]]) -> Dict[str, Any]:
        q = (qs.get("q", [""])[0] or "").strip().lower()
        category = (qs.get("category", [""])[0] or "").strip().lower()
        location = (qs.get("location", [""])[0] or "").strip().lower()
        trade_lane = (qs.get("trade_lane", [""])[0] or "").strip().lower()
        cargo_type = (qs.get("cargo_type", [""])[0] or "").strip().lower()
        verification = (qs.get("verification_status", [""])[0] or "").strip().lower()

        with self.app.conn() as conn:
            rows = conn.execute("SELECT * FROM providers ORDER BY id ASC").fetchall()

        providers = []
        for r in rows:
            item = serialize_provider(r)
            if category and not any(category in c.lower() for c in item["service_categories"]):
                continue
            if location and not any(location in loc.lower() for loc in item["operating_locations"]):
                continue
            if trade_lane and not any(trade_lane in ln.lower() for ln in item["trade_lanes"]):
                continue
            if cargo_type and not any(cargo_type in cg.lower() for cg in item["cargo_types"]):
                continue
            if verification and item["verification_status"] != verification:
                continue
            if q:
                haystack = " ".join([
                    item["display_name"],
                    item["primary_category"],
                    item["summary"],
                    " ".join(item["service_categories"]),
                    " ".join(item["operating_locations"]),
                    " ".join(item["trade_lanes"]),
                    " ".join(item["cargo_types"]),
                ]).lower()
                if q not in haystack:
                    continue
            providers.append(item)

        return {"providers": providers, "total": len(providers)}

    def _match_providers(self, user: Dict[str, Any], qs: Dict[str, List[str]]) -> Dict[str, Any]:
        shipment_id_raw = qs.get("shipment_id", [""])[0]
        service_category = (qs.get("service_category", [""])[0] or "").strip() or None
        location = (qs.get("location", [""])[0] or "").strip() or None
        trade_lane = (qs.get("trade_lane", [""])[0] or "").strip() or None
        cargo_type = (qs.get("cargo_type", [""])[0] or "").strip() or None

        with self.app.conn() as conn:
            shipment_context = None
            if shipment_id_raw:
                shipment = require_shipment_access(conn, int(shipment_id_raw), user)
                location = location or shipment["origin_location"]
                trade_lane = trade_lane or shipment["trade_lane"]
                cargo_type = cargo_type or shipment["cargo_type"]
                shipment_context = {
                    "id": shipment["id"],
                    "reference_code": shipment["reference_code"],
                    "title": shipment["title"],
                }
            matches = explainable_match_providers(
                conn,
                service_category=service_category,
                location=location,
                trade_lane=trade_lane,
                cargo_type=cargo_type,
            )

        return {
            "shipment": shipment_context,
            "criteria": {
                "service_category": service_category,
                "location": location,
                "trade_lane": trade_lane,
                "cargo_type": cargo_type,
            },
            "method": "Deterministic rule-based scoring over directory attributes (not AI).",
            "matches": matches,
        }

    def _update_my_provider_profile(self, user: Dict[str, Any], body: Dict[str, Any]) -> Dict[str, Any]:
        if user["role"] != "provider":
            raise ApiError(403, "Only logistics provider accounts can update a provider profile.")

        with self.app.conn() as conn:
            row = conn.execute(
                "SELECT * FROM providers WHERE organization_id = ?", (user["organization_id"],)
            ).fetchone()
            if not row:
                raise ApiError(404, "Provider profile not found for your organization.")

            summary = str(body.get("summary", row["summary"])).strip()
            profile_status = str(body.get("profile_status", row["profile_status"])).strip()
            contact_name = str(body.get("contact_name", row["contact_name"])).strip()
            contact_phone = str(body.get("contact_phone", row["contact_phone"])).strip()

            if not summary or not contact_name or not contact_phone:
                raise ApiError(400, "Summary, contact name, and contact phone cannot be empty.")
            if profile_status not in {"Active", "Limited Capacity"}:
                raise ApiError(400, "Invalid profile_status. Choose Active or Limited Capacity.")

            def clean_list(val: Any, fallback_json: str) -> str:
                if val is None:
                    return fallback_json
                if not isinstance(val, list):
                    raise ApiError(400, "List fields must be JSON arrays of strings.")
                cleaned = [str(x).strip() for x in val if str(x).strip()]
                if not cleaned:
                    raise ApiError(400, "Operating locations, trade lanes, and cargo types cannot be empty.")
                return json.dumps(cleaned)

            locations_json = clean_list(body.get("operating_locations"), row["operating_locations_json"])
            lanes_json = clean_list(body.get("trade_lanes"), row["trade_lanes_json"])
            cargos_json = clean_list(body.get("cargo_types"), row["cargo_types_json"])

            conn.execute(
                """UPDATE providers
                   SET summary = ?, profile_status = ?, contact_name = ?, contact_phone = ?,
                       operating_locations_json = ?, trade_lanes_json = ?, cargo_types_json = ?,
                       updated_at = ?
                   WHERE id = ?""",
                (
                    summary,
                    profile_status,
                    contact_name,
                    contact_phone,
                    locations_json,
                    lanes_json,
                    cargos_json,
                    utc_now_iso(),
                    row["id"],
                ),
            )
            add_audit_event(
                conn,
                None,
                user,
                "provider_profile_updated",
                f"{row['display_name']} updated self-declared profile details.",
            )
            conn.commit()
            updated = conn.execute("SELECT * FROM providers WHERE id = ?", (row["id"],)).fetchone()
        return {"provider": serialize_provider(updated)}

    def _list_shipments(self, user: Dict[str, Any], qs: Dict[str, List[str]]) -> Dict[str, Any]:
        q = (qs.get("q", [""])[0] or "").strip().lower()
        status = (qs.get("status", [""])[0] or "").strip()
        org_id = user["organization_id"]

        with self.app.conn() as conn:
            rows = conn.execute(
                """SELECT DISTINCT s.*, o.name AS exporter_org_name
                   FROM shipments s
                   JOIN organizations o ON o.id = s.exporter_org_id
                   LEFT JOIN shipment_participants sp
                     ON sp.shipment_id = s.id AND sp.organization_id = ?
                   WHERE s.exporter_org_id = ? OR sp.organization_id IS NOT NULL
                   ORDER BY s.updated_at DESC, s.id DESC""",
                (org_id, org_id),
            ).fetchall()

            items = []
            for r in rows:
                if status and r["status"] != status:
                    continue
                if q:
                    hay = f"{r['reference_code']} {r['title']} {r['buyer_name']} {r['origin_location']} {r['destination_location']} {r['trade_lane']}".lower()
                    if q not in hay:
                        continue
                items.append(serialize_shipment_summary(conn, r))

        return {"shipments": items}

    def _create_shipment(self, user: Dict[str, Any], body: Dict[str, Any]) -> Dict[str, Any]:
        if user["role"] != "exporter":
            raise ApiError(403, "Only exporter accounts can create export shipments.")

        required = [
            "title",
            "buyer_name",
            "origin_location",
            "destination_location",
            "trade_lane",
            "cargo_type",
            "incoterm",
            "target_dispatch_date",
        ]
        missing = [f for f in required if not str(body.get(f) or "").strip()]
        if missing:
            raise ApiError(400, f"Missing required fields: {', '.join(missing)}")

        try:
            weight_kg = float(body.get("weight_kg", 0))
        except (TypeError, ValueError) as exc:
            raise ApiError(400, "Weight (kg) must be a valid number.") from exc
        if weight_kg <= 0:
            raise ApiError(400, "Weight (kg) must be greater than zero.")

        now = utc_now_iso()
        with self.app.conn() as conn:
            count = conn.execute("SELECT COUNT(*) FROM shipments").fetchone()[0]
            ref_code = str(body.get("reference_code") or f"EXP-2026-{106 + count}").strip().upper()
            existing = conn.execute("SELECT 1 FROM shipments WHERE reference_code = ?", (ref_code,)).fetchone()
            if existing:
                ref_code = f"{ref_code}-{secrets.token_hex(2).upper()}"

            cur = conn.execute(
                """INSERT INTO shipments (
                    reference_code, exporter_org_id, title, buyer_name,
                    origin_location, destination_location, trade_lane, cargo_type,
                    incoterm, weight_kg, target_dispatch_date, status, notes,
                    created_by_user_id, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Draft', ?, ?, ?, ?)""",
                (
                    ref_code,
                    user["organization_id"],
                    str(body["title"]).strip(),
                    str(body["buyer_name"]).strip(),
                    str(body["origin_location"]).strip(),
                    str(body["destination_location"]).strip(),
                    str(body["trade_lane"]).strip(),
                    str(body["cargo_type"]).strip(),
                    str(body["incoterm"]).strip(),
                    weight_kg,
                    str(body["target_dispatch_date"]).strip(),
                    str(body.get("notes") or "").strip(),
                    user["id"],
                    now,
                    now,
                ),
            )
            shipment_id = cur.lastrowid
            conn.execute(
                """INSERT INTO shipment_participants (shipment_id, organization_id, participant_role, added_by_user_id, added_at)
                   VALUES (?, ?, 'Exporter', ?, ?)""",
                (shipment_id, user["organization_id"], user["id"], now),
            )
            for stage in MILESTONE_STAGES:
                conn.execute(
                    """INSERT INTO milestones (shipment_id, stage_name, status, source_type, notes, updated_by_user_id, updated_by_org_id, updated_at)
                       VALUES (?, ?, 'Pending', 'manual', '', NULL, NULL, ?)""",
                    (shipment_id, stage, now),
                )
            add_audit_event(
                conn,
                shipment_id,
                user,
                "shipment_created",
                f"Created shipment {ref_code} ({body['origin_location']} -> {body['destination_location']}).",
            )
            conn.commit()
            row = get_shipment_or_404(conn, shipment_id)
            return {"shipment": serialize_shipment_summary(conn, row)}

    def _get_shipment_detail(self, user: Dict[str, Any], shipment_id: int) -> Dict[str, Any]:
        with self.app.conn() as conn:
            shipment = require_shipment_access(conn, shipment_id, user)

            participants = conn.execute(
                """SELECT sp.id, sp.organization_id, sp.participant_role, sp.added_at,
                          o.name AS organization_name, o.org_type, p.verification_status
                   FROM shipment_participants sp
                   JOIN organizations o ON o.id = sp.organization_id
                   LEFT JOIN providers p ON p.organization_id = o.id
                   WHERE sp.shipment_id = ?
                   ORDER BY sp.added_at ASC""",
                (shipment_id,),
            ).fetchall()

            activities = conn.execute(
                """SELECT a.*, o.name AS assigned_org_name, u.name AS assigned_by_name
                   FROM activities a
                   JOIN organizations o ON o.id = a.assigned_org_id
                   JOIN users u ON u.id = a.assigned_by_user_id
                   WHERE a.shipment_id = ?
                   ORDER BY a.due_date ASC, a.id ASC""",
                (shipment_id,),
            ).fetchall()

            milestones = conn.execute(
                """SELECT m.*, u.name AS updated_by_name, o.name AS updated_by_org_name
                   FROM milestones m
                   LEFT JOIN users u ON u.id = m.updated_by_user_id
                   LEFT JOIN organizations o ON o.id = m.updated_by_org_id
                   WHERE m.shipment_id = ?
                   ORDER BY m.id ASC""",
                (shipment_id,),
            ).fetchall()

            documents = conn.execute(
                """SELECT d.id, d.shipment_id, d.doc_type, d.original_filename, d.mime_type,
                          d.size_bytes, d.notes, d.created_at,
                          u.name AS uploaded_by_name, o.name AS uploaded_by_org_name
                   FROM documents d
                   JOIN users u ON u.id = d.uploaded_by_user_id
                   JOIN organizations o ON o.id = d.uploaded_by_org_id
                   WHERE d.shipment_id = ?
                   ORDER BY d.created_at DESC, d.id DESC""",
                (shipment_id,),
            ).fetchall()

            messages = conn.execute(
                """SELECT m.*, u.name AS sender_name, o.name AS sender_org_name
                   FROM messages m
                   JOIN users u ON u.id = m.sender_user_id
                   JOIN organizations o ON o.id = m.sender_org_id
                   WHERE m.shipment_id = ?
                   ORDER BY m.created_at ASC, m.id ASC""",
                (shipment_id,),
            ).fetchall()

            if user["role"] == "exporter":
                req_rows = conn.execute(
                    """SELECT sr.*, s.reference_code AS shipment_reference, s.title AS shipment_title, s.trade_lane,
                              ro.name AS requester_org_name, po.name AS provider_org_name
                       FROM service_requests sr
                       JOIN shipments s ON s.id = sr.shipment_id
                       JOIN organizations ro ON ro.id = sr.requester_org_id
                       JOIN organizations po ON po.id = sr.provider_org_id
                       WHERE sr.shipment_id = ?
                       ORDER BY sr.created_at DESC""",
                    (shipment_id,),
                ).fetchall()
            else:
                req_rows = conn.execute(
                    """SELECT sr.*, s.reference_code AS shipment_reference, s.title AS shipment_title, s.trade_lane,
                              ro.name AS requester_org_name, po.name AS provider_org_name
                       FROM service_requests sr
                       JOIN shipments s ON s.id = sr.shipment_id
                       JOIN organizations ro ON ro.id = sr.requester_org_id
                       JOIN organizations po ON po.id = sr.provider_org_id
                       WHERE sr.shipment_id = ? AND sr.provider_org_id = ?
                       ORDER BY sr.created_at DESC""",
                    (shipment_id, user["organization_id"]),
                ).fetchall()

            audit_events = conn.execute(
                """SELECT ae.*, u.name AS actor_name, o.name AS actor_org_name
                   FROM audit_events ae
                   JOIN users u ON u.id = ae.actor_user_id
                   JOIN organizations o ON o.id = ae.actor_org_id
                   WHERE ae.shipment_id = ?
                   ORDER BY ae.created_at DESC, ae.id DESC""",
                (shipment_id,),
            ).fetchall()

            return {
                "shipment": serialize_shipment_summary(conn, shipment),
                "participants": [dict(p) for p in participants],
                "activities": [dict(a) for a in activities],
                "milestones": [dict(m) for m in milestones],
                "documents": [dict(d) for d in documents],
                "messages": [dict(m) for m in messages],
                "service_requests": [serialize_request(conn, r) for r in req_rows],
                "audit_events": [dict(a) for a in audit_events],
            }

    def _add_participant(self, user: Dict[str, Any], shipment_id: int, body: Dict[str, Any]) -> Dict[str, Any]:
        if user["role"] != "exporter":
            raise ApiError(403, "Only the exporter can invite or add participants to a shipment.")

        provider_org_id = body.get("organization_id")
        if not provider_org_id:
            raise ApiError(400, "organization_id is required.")

        with self.app.conn() as conn:
            shipment = require_shipment_access(conn, shipment_id, user)
            if shipment["exporter_org_id"] != user["organization_id"]:
                raise ApiError(403, "Only the owning exporter can add participants.")

            prov = conn.execute(
                "SELECT p.primary_category, o.name FROM providers p JOIN organizations o ON o.id = p.organization_id WHERE o.id = ?",
                (int(provider_org_id),),
            ).fetchone()
            if not prov:
                raise ApiError(404, "Selected logistics provider organization was not found.")

            role_label = str(body.get("participant_role") or prov["primary_category"]).strip()
            existing = conn.execute(
                "SELECT 1 FROM shipment_participants WHERE shipment_id = ? AND organization_id = ?",
                (shipment_id, int(provider_org_id)),
            ).fetchone()
            if existing:
                raise ApiError(409, f"{prov['name']} is already a participant on this shipment.")

            now = utc_now_iso()
            conn.execute(
                """INSERT INTO shipment_participants (shipment_id, organization_id, participant_role, added_by_user_id, added_at)
                   VALUES (?, ?, ?, ?, ?)""",
                (shipment_id, int(provider_org_id), role_label, user["id"], now),
            )
            if shipment["status"] == "Draft":
                conn.execute("UPDATE shipments SET status = 'Coordinating', updated_at = ? WHERE id = ?", (now, shipment_id))
            add_audit_event(
                conn,
                shipment_id,
                user,
                "participant_added",
                f"Added {prov['name']} ({role_label}) to shipment {shipment['reference_code']}.",
            )
            create_notification(
                conn,
                int(provider_org_id),
                shipment_id,
                "task",
                f"Added to Shipment {shipment['reference_code']}",
                f"{user['organization_name']} added your organization as {role_label}.",
            )
            conn.commit()
        return {"ok": True}

    def _list_requests(self, user: Dict[str, Any]) -> Dict[str, Any]:
        org_id = user["organization_id"]
        with self.app.conn() as conn:
            if user["role"] == "exporter":
                rows = conn.execute(
                    """SELECT sr.*, s.reference_code AS shipment_reference, s.title AS shipment_title, s.trade_lane,
                              ro.name AS requester_org_name, po.name AS provider_org_name
                       FROM service_requests sr
                       JOIN shipments s ON s.id = sr.shipment_id
                       JOIN organizations ro ON ro.id = sr.requester_org_id
                       JOIN organizations po ON po.id = sr.provider_org_id
                       WHERE sr.requester_org_id = ?
                       ORDER BY sr.updated_at DESC, sr.id DESC""",
                    (org_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    """SELECT sr.*, s.reference_code AS shipment_reference, s.title AS shipment_title, s.trade_lane,
                              ro.name AS requester_org_name, po.name AS provider_org_name
                       FROM service_requests sr
                       JOIN shipments s ON s.id = sr.shipment_id
                       JOIN organizations ro ON ro.id = sr.requester_org_id
                       JOIN organizations po ON po.id = sr.provider_org_id
                       WHERE sr.provider_org_id = ?
                       ORDER BY sr.updated_at DESC, sr.id DESC""",
                    (org_id,),
                ).fetchall()
            return {"requests": [serialize_request(conn, r) for r in rows]}

    def _create_request(self, user: Dict[str, Any], body: Dict[str, Any]) -> Dict[str, Any]:
        if user["role"] != "exporter":
            raise ApiError(403, "Only exporters can create service requests.")

        shipment_id = body.get("shipment_id")
        provider_org_id = body.get("provider_org_id")
        service_type = str(body.get("service_type") or "").strip()
        required_by_date = str(body.get("required_by_date") or "").strip()
        requirements = body.get("requirements") or {}

        if not shipment_id or not provider_org_id or not service_type or not required_by_date:
            raise ApiError(400, "shipment_id, provider_org_id, service_type, and required_by_date are required.")
        if service_type not in REQUEST_SERVICES:
            raise ApiError(400, f"Invalid service_type. Choose from: {', '.join(REQUEST_SERVICES)}")
        if not isinstance(requirements, dict):
            raise ApiError(400, "requirements must be a JSON object.")

        with self.app.conn() as conn:
            shipment = require_shipment_access(conn, int(shipment_id), user)
            if shipment["exporter_org_id"] != user["organization_id"]:
                raise ApiError(403, "You can only request services for your own shipments.")

            prov = conn.execute(
                "SELECT o.id, o.name FROM providers p JOIN organizations o ON o.id = p.organization_id WHERE o.id = ?",
                (int(provider_org_id),),
            ).fetchone()
            if not prov:
                raise ApiError(404, "Selected logistics provider does not exist.")

            now = utc_now_iso()
            cur = conn.execute(
                """INSERT INTO service_requests (
                    shipment_id, requester_org_id, provider_org_id, service_type,
                    requirements_json, required_by_date, status, created_by_user_id, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'Requested', ?, ?, ?)""",
                (
                    shipment["id"],
                    user["organization_id"],
                    prov["id"],
                    service_type,
                    json.dumps(requirements),
                    required_by_date,
                    user["id"],
                    now,
                    now,
                ),
            )
            req_id = cur.lastrowid
            conn.execute(
                """INSERT INTO request_events (request_id, actor_user_id, actor_org_id, event_type, message, created_at)
                   VALUES (?, ?, ?, 'Requested', ?, ?)""",
                (
                    req_id,
                    user["id"],
                    user["organization_id"],
                    f"Submitted {service_type} request to {prov['name']} for {shipment['reference_code']}.",
                    now,
                ),
            )
            add_audit_event(
                conn,
                shipment["id"],
                user,
                "request_created",
                f"Requested {service_type} quote from {prov['name']}.",
            )
            create_notification(
                conn,
                prov["id"],
                shipment["id"],
                "request",
                f"New {service_type} Request ({shipment['reference_code']})",
                f"{user['organization_name']} requested a quotation by {required_by_date}.",
            )
            conn.commit()

            row = conn.execute(
                """SELECT sr.*, s.reference_code AS shipment_reference, s.title AS shipment_title, s.trade_lane,
                          ro.name AS requester_org_name, po.name AS provider_org_name
                   FROM service_requests sr
                   JOIN shipments s ON s.id = sr.shipment_id
                   JOIN organizations ro ON ro.id = sr.requester_org_id
                   JOIN organizations po ON po.id = sr.provider_org_id
                   WHERE sr.id = ?""",
                (req_id,),
            ).fetchone()
            return {"request": serialize_request(conn, row)}

    def _respond_request(self, user: Dict[str, Any], request_id: int, body: Dict[str, Any]) -> Dict[str, Any]:
        action = str(body.get("action") or "").strip()
        notes = str(body.get("notes") or "").strip()
        now = utc_now_iso()

        with self.app.conn() as conn:
            req = conn.execute(
                """SELECT sr.*, s.reference_code AS shipment_reference, s.status AS shipment_status,
                          po.name AS provider_org_name, ro.name AS requester_org_name, p.primary_category
                   FROM service_requests sr
                   JOIN shipments s ON s.id = sr.shipment_id
                   JOIN organizations po ON po.id = sr.provider_org_id
                   JOIN organizations ro ON ro.id = sr.requester_org_id
                   LEFT JOIN providers p ON p.organization_id = sr.provider_org_id
                   WHERE sr.id = ?""",
                (request_id,),
            ).fetchone()
            if not req:
                raise ApiError(404, "Service request not found.")

            is_provider_owner = user["role"] == "provider" and user["organization_id"] == req["provider_org_id"]
            is_exporter_owner = user["role"] == "exporter" and user["organization_id"] == req["requester_org_id"]

            if not (is_provider_owner or is_exporter_owner):
                raise ApiError(403, "Access denied: you are not authorized to act on this service request.")

            if is_provider_owner:
                if action == "submit_quote":
                    if req["status"] in {"Accepted", "Declined", "Withdrawn"}:
                        raise ApiError(400, f"Cannot quote a request in '{req['status']}' state.")
                    amount = str(body.get("quoted_amount") or "").strip()
                    currency = str(body.get("quoted_currency") or "USD").strip().upper()
                    transit = body.get("estimated_transit_days")
                    try:
                        numeric_amt = float(amount)
                        transit_days = int(transit)
                    except (TypeError, ValueError) as exc:
                        raise ApiError(400, "Quoted amount and estimated transit days must be valid numbers.") from exc
                    if numeric_amt <= 0 or transit_days <= 0:
                        raise ApiError(400, "Quoted amount and transit days must be greater than zero.")

                    conn.execute(
                        """UPDATE service_requests
                           SET status = 'Quoted', quoted_amount = ?, quoted_currency = ?,
                               estimated_transit_days = ?, provider_notes = ?, updated_at = ?
                           WHERE id = ?""",
                        (amount, currency, transit_days, notes, now, request_id),
                    )
                    msg = f"Quoted {currency} {amount} ({transit_days} days est. transit). {notes}".strip()
                    conn.execute(
                        """INSERT INTO request_events (request_id, actor_user_id, actor_org_id, event_type, message, created_at)
                           VALUES (?, ?, ?, 'Quoted', ?, ?)""",
                        (request_id, user["id"], user["organization_id"], msg, now),
                    )
                    add_audit_event(
                        conn,
                        req["shipment_id"],
                        user,
                        "request_quoted",
                        f"{req['provider_org_name']} quoted {currency} {amount} for {req['service_type']}.",
                    )
                    create_notification(
                        conn,
                        req["requester_org_id"],
                        req["shipment_id"],
                        "request",
                        f"Quote Received on {req['shipment_reference']}",
                        f"{req['provider_org_name']} quoted {currency} {amount} for {req['service_type']}.",
                    )

                elif action == "request_clarification":
                    if not notes:
                        raise ApiError(400, "Please explain what clarification is needed.")
                    conn.execute(
                        "UPDATE service_requests SET status = 'Clarification Needed', provider_notes = ?, updated_at = ? WHERE id = ?",
                        (notes, now, request_id),
                    )
                    conn.execute(
                        """INSERT INTO request_events (request_id, actor_user_id, actor_org_id, event_type, message, created_at)
                           VALUES (?, ?, ?, 'Clarification Needed', ?, ?)""",
                        (request_id, user["id"], user["organization_id"], notes, now),
                    )
                    add_audit_event(
                        conn,
                        req["shipment_id"],
                        user,
                        "request_clarification",
                        f"{req['provider_org_name']} requested clarification on {req['service_type']} request.",
                    )
                    create_notification(
                        conn,
                        req["requester_org_id"],
                        req["shipment_id"],
                        "exception",
                        f"Clarification Needed on {req['shipment_reference']}",
                        f"{req['provider_org_name']}: {notes}",
                    )

                elif action == "decline":
                    if not notes:
                        notes = "Provider declined this request."
                    conn.execute(
                        "UPDATE service_requests SET status = 'Declined', provider_notes = ?, updated_at = ? WHERE id = ?",
                        (notes, now, request_id),
                    )
                    conn.execute(
                        """INSERT INTO request_events (request_id, actor_user_id, actor_org_id, event_type, message, created_at)
                           VALUES (?, ?, ?, 'Declined', ?, ?)""",
                        (request_id, user["id"], user["organization_id"], notes, now),
                    )
                    add_audit_event(
                        conn,
                        req["shipment_id"],
                        user,
                        "request_declined",
                        f"{req['provider_org_name']} declined {req['service_type']} request.",
                    )
                    create_notification(
                        conn,
                        req["requester_org_id"],
                        req["shipment_id"],
                        "request",
                        f"Request Declined on {req['shipment_reference']}",
                        f"{req['provider_org_name']} declined {req['service_type']}: {notes}",
                    )
                else:
                    raise ApiError(400, "Invalid provider action. Use submit_quote, request_clarification, or decline.")

            elif is_exporter_owner:
                if action == "accept":
                    if req["status"] != "Quoted":
                        raise ApiError(400, "Only a quoted service request can be accepted.")
                    conn.execute(
                        "UPDATE service_requests SET status = 'Accepted', updated_at = ? WHERE id = ?",
                        (now, request_id),
                    )
                    conn.execute(
                        """INSERT INTO request_events (request_id, actor_user_id, actor_org_id, event_type, message, created_at)
                           VALUES (?, ?, ?, 'Accepted', ?, ?)""",
                        (
                            request_id,
                            user["id"],
                            user["organization_id"],
                            notes or f"Exporter accepted quote ({req['quoted_currency']} {req['quoted_amount']}).",
                            now,
                        ),
                    )
                    # Grant provider organization shipment participant access automatically
                    exists_part = conn.execute(
                        "SELECT 1 FROM shipment_participants WHERE shipment_id = ? AND organization_id = ?",
                        (req["shipment_id"], req["provider_org_id"]),
                    ).fetchone()
                    if not exists_part:
                        conn.execute(
                            """INSERT INTO shipment_participants (shipment_id, organization_id, participant_role, added_by_user_id, added_at)
                               VALUES (?, ?, ?, ?, ?)""",
                            (
                                req["shipment_id"],
                                req["provider_org_id"],
                                req["primary_category"] or req["service_type"],
                                user["id"],
                                now,
                            ),
                        )
                    if req["shipment_status"] == "Draft":
                        conn.execute(
                            "UPDATE shipments SET status = 'Coordinating', updated_at = ? WHERE id = ?",
                            (now, req["shipment_id"]),
                        )
                    add_audit_event(
                        conn,
                        req["shipment_id"],
                        user,
                        "request_accepted",
                        f"Accepted {req['provider_org_name']} quote and granted shipment workspace access.",
                    )
                    create_notification(
                        conn,
                        req["provider_org_id"],
                        req["shipment_id"],
                        "request",
                        f"Quote Accepted for {req['shipment_reference']}",
                        f"{req['requester_org_name']} accepted your {req['service_type']} quote. Shipment workspace is now accessible.",
                    )

                elif action == "reply_clarification":
                    if not notes:
                        raise ApiError(400, "Clarification response message cannot be empty.")
                    conn.execute(
                        "UPDATE service_requests SET status = 'Requested', updated_at = ? WHERE id = ?",
                        (now, request_id),
                    )
                    conn.execute(
                        """INSERT INTO request_events (request_id, actor_user_id, actor_org_id, event_type, message, created_at)
                           VALUES (?, ?, ?, 'Exporter Replied', ?, ?)""",
                        (request_id, user["id"], user["organization_id"], notes, now),
                    )
                    add_audit_event(
                        conn,
                        req["shipment_id"],
                        user,
                        "request_replied",
                        f"Exporter replied to clarification for {req['provider_org_name']}.",
                    )
                    create_notification(
                        conn,
                        req["provider_org_id"],
                        req["shipment_id"],
                        "request",
                        f"Exporter Replied on {req['shipment_reference']}",
                        notes,
                    )

                elif action in {"decline", "withdraw"}:
                    target_status = "Withdrawn" if action == "withdraw" else "Declined"
                    conn.execute(
                        "UPDATE service_requests SET status = ?, updated_at = ? WHERE id = ?",
                        (target_status, now, request_id),
                    )
                    conn.execute(
                        """INSERT INTO request_events (request_id, actor_user_id, actor_org_id, event_type, message, created_at)
                           VALUES (?, ?, ?, ?, ?, ?)""",
                        (request_id, user["id"], user["organization_id"], target_status, notes or f"Exporter marked request as {target_status}.", now),
                    )
                    add_audit_event(
                        conn,
                        req["shipment_id"],
                        user,
                        "request_closed",
                        f"Marked {req['service_type']} request with {req['provider_org_name']} as {target_status}.",
                    )
                else:
                    raise ApiError(400, "Invalid exporter action. Use accept, reply_clarification, decline, or withdraw.")

            conn.commit()
            updated = conn.execute(
                """SELECT sr.*, s.reference_code AS shipment_reference, s.title AS shipment_title, s.trade_lane,
                          ro.name AS requester_org_name, po.name AS provider_org_name
                   FROM service_requests sr
                   JOIN shipments s ON s.id = sr.shipment_id
                   JOIN organizations ro ON ro.id = sr.requester_org_id
                   JOIN organizations po ON po.id = sr.provider_org_id
                   WHERE sr.id = ?""",
                (request_id,),
            ).fetchone()
            return {"request": serialize_request(conn, updated)}

    def _create_activity(self, user: Dict[str, Any], shipment_id: int, body: Dict[str, Any]) -> Dict[str, Any]:
        if user["role"] != "exporter":
            raise ApiError(403, "Only exporters can assign shipment activities.")

        title = str(body.get("title") or "").strip()
        service_category = str(body.get("service_category") or "").strip()
        assigned_org_id = body.get("assigned_org_id")
        due_date = str(body.get("due_date") or "").strip()
        notes = str(body.get("notes") or "").strip()

        if not title or not service_category or not assigned_org_id or not due_date:
            raise ApiError(400, "title, service_category, assigned_org_id, and due_date are required.")

        with self.app.conn() as conn:
            shipment = require_shipment_access(conn, shipment_id, user)
            if shipment["exporter_org_id"] != user["organization_id"]:
                raise ApiError(403, "Only the owning exporter can assign activities on this shipment.")

            assigned_org = conn.execute(
                """SELECT o.id, o.name, sp.participant_role
                   FROM organizations o
                   JOIN shipment_participants sp ON sp.organization_id = o.id AND sp.shipment_id = ?
                   WHERE o.id = ?""",
                (shipment_id, int(assigned_org_id)),
            ).fetchone()
            if not assigned_org:
                raise ApiError(400, "Assignee must be an added participant on this shipment.")

            now = utc_now_iso()
            cur = conn.execute(
                """INSERT INTO activities (
                    shipment_id, title, service_category, assigned_org_id, assigned_by_user_id,
                    due_date, status, notes, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'Pending', ?, ?, ?)""",
                (shipment_id, title, service_category, assigned_org["id"], user["id"], due_date, notes, now, now),
            )
            add_audit_event(
                conn,
                shipment_id,
                user,
                "activity_assigned",
                f"Assigned activity '{title}' to {assigned_org['name']} (due {due_date}).",
            )
            create_notification(
                conn,
                assigned_org["id"],
                shipment_id,
                "task",
                f"New Assigned Activity on {shipment['reference_code']}",
                f"{title} (due {due_date}).",
            )
            conn.commit()
            act = conn.execute(
                """SELECT a.*, o.name AS assigned_org_name, u.name AS assigned_by_name
                   FROM activities a
                   JOIN organizations o ON o.id = a.assigned_org_id
                   JOIN users u ON u.id = a.assigned_by_user_id
                   WHERE a.id = ?""",
                (cur.lastrowid,),
            ).fetchone()
        return {"activity": dict(act)}

    def _update_activity_status(self, user: Dict[str, Any], activity_id: int, body: Dict[str, Any]) -> Dict[str, Any]:
        new_status = str(body.get("status") or "").strip()
        notes = str(body.get("notes") or "").strip()
        if new_status not in ACTIVITY_STATUSES:
            raise ApiError(400, f"Invalid status. Allowed: {', '.join(ACTIVITY_STATUSES)}")

        with self.app.conn() as conn:
            act = conn.execute(
                """SELECT a.*, s.reference_code, s.exporter_org_id, o.name AS assigned_org_name
                   FROM activities a
                   JOIN shipments s ON s.id = a.shipment_id
                   JOIN organizations o ON o.id = a.assigned_org_id
                   WHERE a.id = ?""",
                (activity_id,),
            ).fetchone()
            if not act:
                raise ApiError(404, "Activity not found.")

            is_assignee = user["organization_id"] == act["assigned_org_id"]
            is_exporter = user["role"] == "exporter" and user["organization_id"] == act["exporter_org_id"]
            if not (is_assignee or is_exporter):
                raise ApiError(403, "Only the assigned provider or owning exporter can update this activity.")

            if new_status in {"Declined", "Clarification Needed"} and not notes:
                raise ApiError(400, f"Please include a note explaining '{new_status}'.")

            now = utc_now_iso()
            merged_notes = notes if notes else act["notes"]
            conn.execute(
                "UPDATE activities SET status = ?, notes = ?, updated_at = ? WHERE id = ?",
                (new_status, merged_notes, now, activity_id),
            )
            add_audit_event(
                conn,
                act["shipment_id"],
                user,
                "activity_updated",
                f"Activity '{act['title']}' updated to {new_status} by {user['organization_name']}. {notes}".strip(),
            )
            target_org = act["exporter_org_id"] if is_assignee else act["assigned_org_id"]
            notif_cat = "exception" if new_status in {"Declined", "Clarification Needed"} else "task"
            create_notification(
                conn,
                target_org,
                act["shipment_id"],
                notif_cat,
                f"Activity '{act['title']}' -> {new_status}",
                notes or f"Updated by {user['organization_name']} on {act['reference_code']}.",
            )
            conn.commit()
            updated = conn.execute(
                """SELECT a.*, o.name AS assigned_org_name, u.name AS assigned_by_name
                   FROM activities a
                   JOIN organizations o ON o.id = a.assigned_org_id
                   JOIN users u ON u.id = a.assigned_by_user_id
                   WHERE a.id = ?""",
                (activity_id,),
            ).fetchone()
        return {"activity": dict(updated)}

    def _remind_activity(self, user: Dict[str, Any], activity_id: int, body: Dict[str, Any]) -> Dict[str, Any]:
        if user["role"] != "exporter":
            raise ApiError(403, "Only exporters can send task reminders.")

        note = str(body.get("note") or "").strip()
        with self.app.conn() as conn:
            act = conn.execute(
                """SELECT a.*, s.reference_code, s.exporter_org_id, o.name AS assigned_org_name
                   FROM activities a
                   JOIN shipments s ON s.id = a.shipment_id
                   JOIN organizations o ON o.id = a.assigned_org_id
                   WHERE a.id = ?""",
                (activity_id,),
            ).fetchone()
            if not act:
                raise ApiError(404, "Activity not found.")
            if act["exporter_org_id"] != user["organization_id"]:
                raise ApiError(403, "Only the owning exporter can send reminders for this activity.")
            if act["status"] in {"Completed", "Declined"}:
                raise ApiError(400, f"Cannot send a reminder for an activity in '{act['status']}' state.")

            msg = note or f"Please review and update '{act['title']}' (due {act['due_date']})."
            create_notification(
                conn,
                act["assigned_org_id"],
                act["shipment_id"],
                "reminder",
                f"Reminder: {act['title']} ({act['reference_code']})",
                msg,
            )
            add_audit_event(
                conn,
                act["shipment_id"],
                user,
                "activity_reminder_sent",
                f"Sent in-app reminder to {act['assigned_org_name']} for '{act['title']}'.",
            )
            conn.commit()
        return {"ok": True}

    def _update_milestone(self, user: Dict[str, Any], milestone_id: int, body: Dict[str, Any]) -> Dict[str, Any]:
        new_status = str(body.get("status") or "").strip()
        notes = str(body.get("notes") or "").strip()
        if new_status not in {"Pending", "Completed", "Exception"}:
            raise ApiError(400, "Milestone status must be Pending, Completed, or Exception.")

        with self.app.conn() as conn:
            row = conn.execute(
                """SELECT m.*, s.reference_code
                   FROM milestones m
                   JOIN shipments s ON s.id = m.shipment_id
                   WHERE m.id = ?""",
                (milestone_id,),
            ).fetchone()
            if not row:
                raise ApiError(404, "Milestone not found.")

            require_shipment_access(conn, row["shipment_id"], user)
            now = utc_now_iso()
            conn.execute(
                """UPDATE milestones
                   SET status = ?, source_type = 'manual', notes = ?, updated_by_user_id = ?, updated_by_org_id = ?, updated_at = ?
                   WHERE id = ?""",
                (new_status, notes, user["id"], user["organization_id"], now, milestone_id),
            )
            self._sync_shipment_rollup_status(conn, row["shipment_id"], now)
            add_audit_event(
                conn,
                row["shipment_id"],
                user,
                "milestone_updated",
                f"Marked '{row['stage_name']}' as {new_status} [Manual Update]. {notes}".strip(),
            )
            if new_status == "Exception":
                notify_other_participants(
                    conn,
                    row["shipment_id"],
                    user["organization_id"],
                    "exception",
                    f"Milestone Exception on {row['reference_code']}",
                    f"{row['stage_name']}: {notes or 'Exception flagged manually.'}",
                )
            conn.commit()
            updated = conn.execute(
                """SELECT m.*, u.name AS updated_by_name, o.name AS updated_by_org_name
                   FROM milestones m
                   LEFT JOIN users u ON u.id = m.updated_by_user_id
                   LEFT JOIN organizations o ON o.id = m.updated_by_org_id
                   WHERE m.id = ?""",
                (milestone_id,),
            ).fetchone()
        return {"milestone": dict(updated)}

    def _sync_shipment_rollup_status(self, conn: sqlite3.Connection, shipment_id: int, now: str) -> None:
        milestones = conn.execute(
            "SELECT stage_name, status FROM milestones WHERE shipment_id = ?", (shipment_id,)
        ).fetchall()
        statuses = {m["stage_name"]: m["status"] for m in milestones}
        if any(m["status"] == "Exception" for m in milestones):
            next_status = "Customs Hold"
        elif statuses.get("Delivered") == "Completed":
            next_status = "Completed"
        elif statuses.get("Vessel Departed") == "Completed" or statuses.get("Destination Arrival") == "Completed":
            next_status = "In Transit"
        elif any(m["status"] == "Completed" for m in milestones):
            next_status = "Coordinating"
        else:
            next_status = "Coordinating"
        conn.execute("UPDATE shipments SET status = ?, updated_at = ? WHERE id = ?", (next_status, now, shipment_id))

    def _upload_document(self, user: Dict[str, Any], shipment_id: int, body: Dict[str, Any]) -> Dict[str, Any]:
        doc_type = str(body.get("doc_type") or "").strip()
        filename = str(body.get("filename") or "").strip()
        content_b64 = str(body.get("content_base64") or "").strip()
        notes = str(body.get("notes") or "").strip()

        if doc_type not in DOCUMENT_TYPES:
            raise ApiError(400, f"Invalid doc_type. Allowed: {', '.join(DOCUMENT_TYPES)}")
        if not filename or not content_b64:
            raise ApiError(400, "filename and file content are required.")

        safe_orig = sanitize_filename(filename)
        ext = Path(safe_orig).suffix.lower()
        if ext not in ALLOWED_UPLOAD_EXTENSIONS:
            raise ApiError(
                400,
                f"Unsupported file extension '{ext or '(none)'}'. Allowed: {', '.join(sorted(ALLOWED_UPLOAD_EXTENSIONS))}",
            )

        # Strip optional data URL prefix if sent from FileReader
        if "," in content_b64 and content_b64.startswith("data:"):
            content_b64 = content_b64.split(",", 1)[1]

        try:
            raw_bytes = base64.b64decode(content_b64, validate=True)
        except Exception as exc:
            raise ApiError(400, "File content must be valid base64 data.") from exc

        if len(raw_bytes) == 0:
            raise ApiError(400, "Uploaded file cannot be empty.")
        if len(raw_bytes) > MAX_UPLOAD_BYTES:
            raise ApiError(400, f"File exceeds maximum size of {MAX_UPLOAD_BYTES // (1024 * 1024)} MB.")

        with self.app.conn() as conn:
            shipment = require_shipment_access(conn, shipment_id, user)
            stored_name = f"shp{shipment_id}_{secrets.token_hex(8)}_{safe_orig}"
            self.app.uploads_dir.mkdir(parents=True, exist_ok=True)
            (self.app.uploads_dir / stored_name).write_bytes(raw_bytes)

            mime_type = str(body.get("mime_type") or mimetypes.guess_type(safe_orig)[0] or "application/octet-stream")
            now = utc_now_iso()
            cur = conn.execute(
                """INSERT INTO documents (
                    shipment_id, doc_type, original_filename, stored_filename, mime_type,
                    size_bytes, notes, uploaded_by_user_id, uploaded_by_org_id, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    shipment_id,
                    doc_type,
                    safe_orig,
                    stored_name,
                    mime_type,
                    len(raw_bytes),
                    notes,
                    user["id"],
                    user["organization_id"],
                    now,
                ),
            )
            add_audit_event(
                conn,
                shipment_id,
                user,
                "document_uploaded",
                f"Uploaded {doc_type} ({safe_orig}).",
            )
            notify_other_participants(
                conn,
                shipment_id,
                user["organization_id"],
                "document",
                f"Document Shared on {shipment['reference_code']}",
                f"{user['organization_name']} uploaded {doc_type}: {safe_orig}.",
            )
            conn.commit()
            doc_row = conn.execute(
                """SELECT d.id, d.shipment_id, d.doc_type, d.original_filename, d.mime_type,
                          d.size_bytes, d.notes, d.created_at,
                          u.name AS uploaded_by_name, o.name AS uploaded_by_org_name
                   FROM documents d
                   JOIN users u ON u.id = d.uploaded_by_user_id
                   JOIN organizations o ON o.id = d.uploaded_by_org_id
                   WHERE d.id = ?""",
                (cur.lastrowid,),
            ).fetchone()
        return {"document": dict(doc_row)}

    def _download_document(self, user: Dict[str, Any], doc_id: int) -> None:
        with self.app.conn() as conn:
            doc = conn.execute("SELECT * FROM documents WHERE id = ?", (doc_id,)).fetchone()
            if not doc:
                raise ApiError(404, "Document not found.")
            require_shipment_access(conn, doc["shipment_id"], user)

        file_path = self.app.uploads_dir / doc["stored_filename"]
        if not file_path.exists():
            raise ApiError(404, "Stored document file is missing on server.")
        self.send_file_response(file_path, doc["mime_type"], download_name=doc["original_filename"])

    def _post_message(self, user: Dict[str, Any], shipment_id: int, body: Dict[str, Any]) -> Dict[str, Any]:
        kind = str(body.get("message_kind") or "message").strip()
        text = str(body.get("body") or "").strip()
        if kind not in {"message", "query", "exception"}:
            raise ApiError(400, "message_kind must be message, query, or exception.")
        if not text:
            raise ApiError(400, "Message body cannot be empty.")

        with self.app.conn() as conn:
            shipment = require_shipment_access(conn, shipment_id, user)
            now = utc_now_iso()
            cur = conn.execute(
                """INSERT INTO messages (shipment_id, request_id, sender_user_id, sender_org_id, message_kind, body, created_at)
                   VALUES (?, NULL, ?, ?, ?, ?, ?)""",
                (shipment_id, user["id"], user["organization_id"], kind, text, now),
            )
            if kind in {"query", "exception"}:
                add_audit_event(
                    conn,
                    shipment_id,
                    user,
                    f"{kind}_posted",
                    f"{user['organization_name']} posted a {kind}: {text}",
                )
            notify_other_participants(
                conn,
                shipment_id,
                user["organization_id"],
                "exception" if kind in {"query", "exception"} else "message",
                f"{'Exception Alert' if kind == 'exception' else 'Query' if kind == 'query' else 'New Message'} on {shipment['reference_code']}",
                f"{user['organization_name']}: {text}",
            )
            conn.commit()
            row = conn.execute(
                """SELECT m.*, u.name AS sender_name, o.name AS sender_org_name
                   FROM messages m
                   JOIN users u ON u.id = m.sender_user_id
                   JOIN organizations o ON o.id = m.sender_org_id
                   WHERE m.id = ?""",
                (cur.lastrowid,),
            ).fetchone()
        return {"message": dict(row)}

    def _import_milestones_csv(self, user: Dict[str, Any], body: Dict[str, Any]) -> Dict[str, Any]:
        filename = sanitize_filename(str(body.get("filename") or "milestone_import.csv"))
        csv_text = str(body.get("csv_text") or "").strip()
        if not csv_text:
            raise ApiError(400, "CSV content is required.")

        reader = csv.DictReader(io.StringIO(csv_text))
        expected_cols = {"shipment_reference", "stage_name", "status"}
        if not reader.fieldnames or not expected_cols.issubset({c.strip() for c in reader.fieldnames}):
            raise ApiError(
                400,
                "CSV must include headers: shipment_reference,stage_name,status,notes",
            )

        results: List[Dict[str, Any]] = []
        applied = 0
        rejected = 0
        now = utc_now_iso()

        with self.app.conn() as conn:
            rows = list(reader)
            if not rows:
                raise ApiError(400, "CSV file contains no data rows.")
            if len(rows) > 100:
                raise ApiError(400, "Controlled import limit is 100 rows per batch.")

            for idx, row in enumerate(rows, start=2):
                ref = str(row.get("shipment_reference") or "").strip().upper()
                stage = str(row.get("stage_name") or "").strip()
                status = str(row.get("status") or "").strip()
                notes = str(row.get("notes") or "").strip()

                if not ref or not stage or status not in {"Pending", "Completed", "Exception"}:
                    rejected += 1
                    results.append({
                        "line": idx,
                        "shipment_reference": ref,
                        "stage_name": stage,
                        "outcome": "rejected",
                        "reason": "Missing shipment_reference/stage_name or invalid status (use Pending, Completed, or Exception).",
                    })
                    continue

                shipment = conn.execute(
                    "SELECT id, reference_code FROM shipments WHERE upper(reference_code) = ?", (ref,)
                ).fetchone()
                if not shipment:
                    rejected += 1
                    results.append({
                        "line": idx,
                        "shipment_reference": ref,
                        "stage_name": stage,
                        "outcome": "rejected",
                        "reason": f"Shipment '{ref}' not found.",
                    })
                    continue

                if not is_shipment_participant(conn, shipment["id"], user["organization_id"]):
                    rejected += 1
                    results.append({
                        "line": idx,
                        "shipment_reference": ref,
                        "stage_name": stage,
                        "outcome": "rejected",
                        "reason": "Permission denied: your organization is not a participant on this shipment.",
                    })
                    continue

                milestone = conn.execute(
                    "SELECT id FROM milestones WHERE shipment_id = ? AND lower(stage_name) = lower(?)",
                    (shipment["id"], stage),
                ).fetchone()
                if not milestone:
                    rejected += 1
                    results.append({
                        "line": idx,
                        "shipment_reference": ref,
                        "stage_name": stage,
                        "outcome": "rejected",
                        "reason": f"Unknown milestone stage '{stage}'.",
                    })
                    continue

                conn.execute(
                    """UPDATE milestones
                       SET status = ?, source_type = 'csv_import', notes = ?,
                           updated_by_user_id = ?, updated_by_org_id = ?, updated_at = ?
                       WHERE id = ?""",
                    (status, notes or "Updated via controlled CSV import.", user["id"], user["organization_id"], now, milestone["id"]),
                )
                self._sync_shipment_rollup_status(conn, shipment["id"], now)
                add_audit_event(
                    conn,
                    shipment["id"],
                    user,
                    "milestone_csv_import",
                    f"Updated '{stage}' to {status} [Controlled CSV Import: {filename}].",
                )
                applied += 1
                results.append({
                    "line": idx,
                    "shipment_reference": ref,
                    "stage_name": stage,
                    "outcome": "applied",
                    "reason": f"Updated to {status}.",
                })

            conn.execute(
                """INSERT INTO import_jobs (actor_user_id, actor_org_id, filename, total_rows, applied_rows, rejected_rows, report_json, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (user["id"], user["organization_id"], filename, len(rows), applied, rejected, json.dumps(results), now),
            )
            conn.commit()

        return {
            "filename": filename,
            "total_rows": len(rows),
            "applied_rows": applied,
            "rejected_rows": rejected,
            "results": results,
        }


def make_server(
    host: str = "127.0.0.1",
    port: int = 8000,
    db_path: Path = DEFAULT_DB_PATH,
    uploads_dir: Path = PRIVATE_UPLOADS_DIR,
) -> ThreadingHTTPServer:
    app = XportPROApp(db_path=db_path, uploads_dir=uploads_dir)
    httpd = ThreadingHTTPServer((host, port), XportPROHandler)
    httpd.app = app  # type: ignore[attr-defined]
    return httpd


def main() -> None:
    port = int(os.environ.get("PORT", "8000"))
    host = os.environ.get("HOST", "127.0.0.1")
    httpd = make_server(host=host, port=port)
    print(f"XportPRO Connect running at http://{host}:{port}")
    print("Demo accounts password: demo1234")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down XportPRO Connect...")
        httpd.server_close()


if __name__ == "__main__":
    main()
