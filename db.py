"""SQLite persistence layer and demo seed data for XportPRO Connect.

All demo records are explicitly tagged as demo data. No external APIs,
live carrier tracking, or live verification registries are connected.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_DB_PATH = BASE_DIR / "xportpro.db"
PRIVATE_UPLOADS_DIR = BASE_DIR / "private_uploads"

ALLOWED_ROLES = {"exporter", "provider"}
SERVICE_CATEGORIES = [
    "Freight Forwarder",
    "Customs Broker",
    "Transporter",
    "Shipping Line",
    "Warehouse",
]
REQUEST_SERVICES = [
    "Freight Forwarding",
    "Customs Clearance",
    "Transportation",
    "Warehousing",
]
ACTIVITY_STATUSES = [
    "Pending",
    "Acknowledged",
    "In Progress",
    "Clarification Needed",
    "Completed",
    "Declined",
]
SHIPMENT_STATUSES = [
    "Draft",
    "Coordinating",
    "In Transit",
    "Customs Hold",
    "Completed",
]
MILESTONE_STAGES = [
    "Booking Confirmed",
    "Factory Pickup",
    "Export Customs Clearance",
    "Port Gate-In",
    "Vessel Departed",
    "Destination Arrival",
    "Delivered",
]
DOCUMENT_TYPES = [
    "Commercial Invoice",
    "Packing List",
    "Shipping Instruction",
    "Shipping Bill",
    "Transport Document (BL/AWB)",
    "Other Shipment File",
]
ALLOWED_UPLOAD_EXTENSIONS = {".pdf", ".png", ".jpg", ".jpeg", ".csv", ".txt", ".xlsx", ".docx"}
MAX_UPLOAD_BYTES = 5 * 1024 * 1024  # 5 MB


def utc_now_iso(offset_hours: int = 0) -> str:
    dt = datetime.now(timezone.utc) + timedelta(hours=offset_hours)
    return dt.replace(microsecond=0).isoformat()


def hash_password(password: str, salt: Optional[str] = None) -> str:
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 100_000).hex()
    return f"{salt}${digest}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        salt, expected = stored_hash.split("$", 1)
    except ValueError:
        return False
    actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 100_000).hex()
    return secrets.compare_digest(actual, expected)


def get_connection(db_path: Path = DEFAULT_DB_PATH) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS organizations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    org_type TEXT NOT NULL CHECK (org_type IN ('exporter', 'provider')),
    city TEXT NOT NULL,
    country TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    organization_id INTEGER NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    email TEXT NOT NULL UNIQUE,
    role TEXT NOT NULL CHECK (role IN ('exporter', 'provider')),
    title TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    is_demo INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
    token TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS providers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    organization_id INTEGER NOT NULL UNIQUE REFERENCES organizations(id) ON DELETE CASCADE,
    display_name TEXT NOT NULL,
    primary_category TEXT NOT NULL,
    service_categories_json TEXT NOT NULL,
    operating_locations_json TEXT NOT NULL,
    trade_lanes_json TEXT NOT NULL,
    cargo_types_json TEXT NOT NULL,
    verification_status TEXT NOT NULL CHECK (verification_status IN ('verified_demo', 'unverified_self_declared')),
    verification_note TEXT NOT NULL,
    verified_fields_json TEXT NOT NULL,
    summary TEXT NOT NULL,
    contact_name TEXT NOT NULL,
    contact_email TEXT NOT NULL,
    contact_phone TEXT NOT NULL,
    profile_status TEXT NOT NULL CHECK (profile_status IN ('Active', 'Limited Capacity')),
    is_demo INTEGER NOT NULL DEFAULT 1,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS shipments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    reference_code TEXT NOT NULL UNIQUE,
    exporter_org_id INTEGER NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    buyer_name TEXT NOT NULL,
    origin_location TEXT NOT NULL,
    destination_location TEXT NOT NULL,
    trade_lane TEXT NOT NULL,
    cargo_type TEXT NOT NULL,
    incoterm TEXT NOT NULL,
    weight_kg REAL NOT NULL,
    target_dispatch_date TEXT NOT NULL,
    status TEXT NOT NULL,
    notes TEXT NOT NULL DEFAULT '',
    created_by_user_id INTEGER NOT NULL REFERENCES users(id),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS shipment_participants (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    shipment_id INTEGER NOT NULL REFERENCES shipments(id) ON DELETE CASCADE,
    organization_id INTEGER NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    participant_role TEXT NOT NULL,
    added_by_user_id INTEGER NOT NULL REFERENCES users(id),
    added_at TEXT NOT NULL,
    UNIQUE (shipment_id, organization_id)
);

CREATE TABLE IF NOT EXISTS service_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    shipment_id INTEGER NOT NULL REFERENCES shipments(id) ON DELETE CASCADE,
    requester_org_id INTEGER NOT NULL REFERENCES organizations(id),
    provider_org_id INTEGER NOT NULL REFERENCES organizations(id),
    service_type TEXT NOT NULL,
    requirements_json TEXT NOT NULL,
    required_by_date TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN (
        'Requested',
        'Clarification Needed',
        'Quoted',
        'Accepted',
        'Declined',
        'Withdrawn'
    )),
    quoted_amount TEXT,
    quoted_currency TEXT,
    estimated_transit_days INTEGER,
    provider_notes TEXT,
    created_by_user_id INTEGER NOT NULL REFERENCES users(id),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS request_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    request_id INTEGER NOT NULL REFERENCES service_requests(id) ON DELETE CASCADE,
    actor_user_id INTEGER NOT NULL REFERENCES users(id),
    actor_org_id INTEGER NOT NULL REFERENCES organizations(id),
    event_type TEXT NOT NULL,
    message TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS activities (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    shipment_id INTEGER NOT NULL REFERENCES shipments(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    service_category TEXT NOT NULL,
    assigned_org_id INTEGER NOT NULL REFERENCES organizations(id),
    assigned_by_user_id INTEGER NOT NULL REFERENCES users(id),
    due_date TEXT NOT NULL,
    status TEXT NOT NULL,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS milestones (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    shipment_id INTEGER NOT NULL REFERENCES shipments(id) ON DELETE CASCADE,
    stage_name TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('Pending', 'Completed', 'Exception')),
    source_type TEXT NOT NULL DEFAULT 'manual',
    notes TEXT NOT NULL DEFAULT '',
    updated_by_user_id INTEGER REFERENCES users(id),
    updated_by_org_id INTEGER REFERENCES organizations(id),
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS documents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    shipment_id INTEGER NOT NULL REFERENCES shipments(id) ON DELETE CASCADE,
    doc_type TEXT NOT NULL,
    original_filename TEXT NOT NULL,
    stored_filename TEXT NOT NULL,
    mime_type TEXT NOT NULL,
    size_bytes INTEGER NOT NULL,
    notes TEXT NOT NULL DEFAULT '',
    uploaded_by_user_id INTEGER NOT NULL REFERENCES users(id),
    uploaded_by_org_id INTEGER NOT NULL REFERENCES organizations(id),
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    shipment_id INTEGER NOT NULL REFERENCES shipments(id) ON DELETE CASCADE,
    request_id INTEGER REFERENCES service_requests(id) ON DELETE SET NULL,
    sender_user_id INTEGER NOT NULL REFERENCES users(id),
    sender_org_id INTEGER NOT NULL REFERENCES organizations(id),
    message_kind TEXT NOT NULL CHECK (message_kind IN ('message', 'query', 'exception')),
    body TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    recipient_org_id INTEGER NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    shipment_id INTEGER REFERENCES shipments(id) ON DELETE CASCADE,
    category TEXT NOT NULL CHECK (category IN ('request', 'task', 'reminder', 'exception', 'message', 'document')),
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    channel TEXT NOT NULL DEFAULT 'in_app_only',
    is_read INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    shipment_id INTEGER REFERENCES shipments(id) ON DELETE CASCADE,
    actor_user_id INTEGER NOT NULL REFERENCES users(id),
    actor_org_id INTEGER NOT NULL REFERENCES organizations(id),
    action TEXT NOT NULL,
    summary TEXT NOT NULL,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS import_jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    actor_user_id INTEGER NOT NULL REFERENCES users(id),
    actor_org_id INTEGER NOT NULL REFERENCES organizations(id),
    filename TEXT NOT NULL,
    total_rows INTEGER NOT NULL,
    applied_rows INTEGER NOT NULL,
    rejected_rows INTEGER NOT NULL,
    report_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""


def init_db(db_path: Path = DEFAULT_DB_PATH, uploads_dir: Path = PRIVATE_UPLOADS_DIR) -> None:
    uploads_dir.mkdir(parents=True, exist_ok=True)
    with get_connection(db_path) as conn:
        conn.executescript(SCHEMA_SQL)
        existing_users = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        if existing_users == 0:
            seed_demo_data(conn, uploads_dir)


def _create_sample_doc_file(uploads_dir: Path, stored_filename: str, content: str) -> int:
    target = uploads_dir / stored_filename
    data = content.encode("utf-8")
    target.write_bytes(data)
    return len(data)


def seed_demo_data(conn: sqlite3.Connection, uploads_dir: Path) -> None:
    """Populate realistic, clearly labeled demo data for the hackathon walkthrough."""
    demo_pw_hash = hash_password("demo1234")

    # 1. Organizations
    orgs = [
        ("Aarav Textiles Pvt Ltd (Demo Exporter)", "exporter", "Mumbai", "India"),
        ("BlueWave Freight Solutions", "provider", "Mumbai / Nhava Sheva", "India"),
        ("SwiftClear Customs Brokers", "provider", "Mumbai / Nhava Sheva", "India"),
        ("Deccan Haulage & Transport", "provider", "Pune / Mumbai", "India"),
        ("EuroLink Maritime Lines", "provider", "Rotterdam / Hamburg", "Netherlands"),
        ("HarborVault Bonded Warehousing", "provider", "Navi Mumbai", "India"),
        ("Coastal Express Logistics", "provider", "Chennai", "India"),
    ]
    org_ids: Dict[str, int] = {}
    for name, otype, city, country in orgs:
        cur = conn.execute(
            "INSERT INTO organizations (name, org_type, city, country, created_at) VALUES (?, ?, ?, ?, ?)",
            (name, otype, city, country, utc_now_iso(-72)),
        )
        org_ids[name] = cur.lastrowid

    # 2. Users (1 exporter + 3 switchable partner accounts + 3 directory-only providers)
    users_seed = [
        ("Aarav Textiles Pvt Ltd (Demo Exporter)", "Aarav Mehta", "exporter@aaravtextiles.demo", "exporter", "Export Operations Lead"),
        ("BlueWave Freight Solutions", "Priya Nair", "priya@bluewavefreight.demo", "provider", "Senior Freight Coordinator"),
        ("SwiftClear Customs Brokers", "Rohan Kulkarni", "rohan@swiftclear.demo", "provider", "Licensed Customs Broker"),
        ("Deccan Haulage & Transport", "Vikram Deshmukh", "vikram@deccanhaulage.demo", "provider", "Fleet Operations Manager"),
        ("EuroLink Maritime Lines", "Elena Becker", "elena@eurolink.demo", "provider", "Trade Lane Desk"),
        ("HarborVault Bonded Warehousing", "Sameer Joshi", "sameer@harborvault.demo", "provider", "Warehouse Supervisor"),
        ("Coastal Express Logistics", "Ananya Iyer", "ananya@coastalexpress.demo", "provider", "South Corridor Lead"),
    ]
    user_ids: Dict[str, int] = {}
    for org_name, uname, email, role, title in users_seed:
        cur = conn.execute(
            """INSERT INTO users (organization_id, name, email, role, title, password_hash, is_demo, created_at)
               VALUES (?, ?, ?, ?, ?, ?, 1, ?)""",
            (org_ids[org_name], uname, email, role, title, demo_pw_hash, utc_now_iso(-72)),
        )
        user_ids[email] = cur.lastrowid

    # 3. Providers (explicitly distinguishing verified_demo vs unverified_self_declared)
    providers_seed = [
        {
            "org_name": "BlueWave Freight Solutions",
            "primary_category": "Freight Forwarder",
            "categories": ["Freight Forwarder", "Customs Broker"],
            "locations": ["Mumbai", "Nhava Sheva", "Hamburg", "Rotterdam"],
            "lanes": ["India -> EU", "India -> UK"],
            "cargos": ["Textiles & Apparel", "Auto Components", "General Cargo"],
            "verification_status": "verified_demo",
            "verification_note": "Demo Registry: Business registration & MTO license checked in XportPRO sample directory.",
            "verified_fields": ["display_name", "primary_category", "operating_locations", "trade_lanes"],
            "summary": "MSME-focused ocean and air freight forwarder handling FCL/LCL consolidation from Nhava Sheva to Northern Europe.",
            "contact_name": "Priya Nair",
            "contact_email": "priya@bluewavefreight.demo",
            "contact_phone": "+91-22-4001-1102 (Demo)",
            "profile_status": "Active",
        },
        {
            "org_name": "SwiftClear Customs Brokers",
            "primary_category": "Customs Broker",
            "categories": ["Customs Broker"],
            "locations": ["Mumbai", "Nhava Sheva", "Mundra", "Delhi ICD"],
            "lanes": ["India -> EU", "India -> Middle East", "India -> USA"],
            "cargos": ["Textiles & Apparel", "Spices & Agro", "Engineering Goods"],
            "verification_status": "verified_demo",
            "verification_note": "Demo Registry: CHA license record verified in XportPRO sample directory.",
            "verified_fields": ["display_name", "primary_category", "operating_locations"],
            "summary": "Export customs clearance, Shipping Bill filing assistance, and port inspection coordination at Nhava Sheva and Mundra.",
            "contact_name": "Rohan Kulkarni",
            "contact_email": "rohan@swiftclear.demo",
            "contact_phone": "+91-22-4001-2204 (Demo)",
            "profile_status": "Active",
        },
        {
            "org_name": "Deccan Haulage & Transport",
            "primary_category": "Transporter",
            "categories": ["Transporter"],
            "locations": ["Mumbai", "Pune", "Bhiwandi", "Nhava Sheva"],
            "lanes": ["India -> EU", "India -> Middle East", "Domestic Port Drayage"],
            "cargos": ["Textiles & Apparel", "Auto Components", "Palletized Cargo"],
            "verification_status": "unverified_self_declared",
            "verification_note": "Self-declared profile: Fleet and lane details were entered by the provider and have not been independently verified.",
            "verified_fields": [],
            "summary": "First-mile factory pickup and containerized port drayage across Maharashtra industrial clusters to Nhava Sheva terminal.",
            "contact_name": "Vikram Deshmukh",
            "contact_email": "vikram@deccanhaulage.demo",
            "contact_phone": "+91-20-4001-3309 (Demo)",
            "profile_status": "Active",
        },
        {
            "org_name": "EuroLink Maritime Lines",
            "primary_category": "Shipping Line",
            "categories": ["Shipping Line", "Freight Forwarder"],
            "locations": ["Nhava Sheva", "Hamburg", "Rotterdam", "Antwerp"],
            "lanes": ["India -> EU"],
            "cargos": ["Textiles & Apparel", "Auto Components", "Chemicals (Non-Haz)"],
            "verification_status": "verified_demo",
            "verification_note": "Demo Registry: Carrier code and EU port schedule metadata confirmed in XportPRO sample directory.",
            "verified_fields": ["display_name", "primary_category", "trade_lanes"],
            "summary": "Direct weekly feeder and mainline sailings between West India ports and North European gateways.",
            "contact_name": "Elena Becker",
            "contact_email": "elena@eurolink.demo",
            "contact_phone": "+49-40-4001-4401 (Demo)",
            "profile_status": "Active",
        },
        {
            "org_name": "HarborVault Bonded Warehousing",
            "primary_category": "Warehouse",
            "categories": ["Warehouse"],
            "locations": ["Navi Mumbai", "Nhava Sheva", "Mumbai"],
            "lanes": ["India -> EU", "India -> Middle East", "India -> USA"],
            "cargos": ["Textiles & Apparel", "Spices & Agro", "Electronics"],
            "verification_status": "verified_demo",
            "verification_note": "Demo Registry: Warehouse facility address verified in XportPRO sample directory.",
            "verified_fields": ["display_name", "primary_category", "operating_locations"],
            "summary": "Export consolidation, palletization, moisture-controlled storage, and pre-stuffing inspection 14 km from Nhava Sheva.",
            "contact_name": "Sameer Joshi",
            "contact_email": "sameer@harborvault.demo",
            "contact_phone": "+91-22-4001-5508 (Demo)",
            "profile_status": "Active",
        },
        {
            "org_name": "Coastal Express Logistics",
            "primary_category": "Freight Forwarder",
            "categories": ["Freight Forwarder", "Transporter", "Warehouse"],
            "locations": ["Chennai", "Bangalore", "Dubai", "Jebel Ali"],
            "lanes": ["India -> Middle East", "India -> Southeast Asia"],
            "cargos": ["Spices & Agro", "Engineering Goods", "General Cargo"],
            "verification_status": "unverified_self_declared",
            "verification_note": "Self-declared profile: Submitted by provider; verification documents pending review.",
            "verified_fields": [],
            "summary": "Multimodal corridor connecting South Indian MSME hubs to Jebel Ali and Singapore.",
            "contact_name": "Ananya Iyer",
            "contact_email": "ananya@coastalexpress.demo",
            "contact_phone": "+91-44-4001-6612 (Demo)",
            "profile_status": "Limited Capacity",
        },
    ]

    for p in providers_seed:
        conn.execute(
            """INSERT INTO providers (
                organization_id, display_name, primary_category, service_categories_json,
                operating_locations_json, trade_lanes_json, cargo_types_json,
                verification_status, verification_note, verified_fields_json,
                summary, contact_name, contact_email, contact_phone, profile_status, is_demo, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)""",
            (
                org_ids[p["org_name"]],
                p["org_name"],
                p["primary_category"],
                json.dumps(p["categories"]),
                json.dumps(p["locations"]),
                json.dumps(p["lanes"]),
                json.dumps(p["cargos"]),
                p["verification_status"],
                p["verification_note"],
                json.dumps(p["verified_fields"]),
                p["summary"],
                p["contact_name"],
                p["contact_email"],
                p["contact_phone"],
                p["profile_status"],
                utc_now_iso(-24),
            ),
        )

    # 4. Shipments
    exporter_org = org_ids["Aarav Textiles Pvt Ltd (Demo Exporter)"]
    exporter_user = user_ids["exporter@aaravtextiles.demo"]
    bluewave_org = org_ids["BlueWave Freight Solutions"]
    bluewave_user = user_ids["priya@bluewavefreight.demo"]
    swift_org = org_ids["SwiftClear Customs Brokers"]
    swift_user = user_ids["rohan@swiftclear.demo"]

    today = datetime.now(timezone.utc).date()
    shipments_seed = [
        (
            "EXP-2026-104",
            exporter_org,
            "Organic Cotton Apparel — Hamburg Lot A",
            "Nordic Apparel GmbH (Demo Buyer)",
            "Mumbai / Nhava Sheva",
            "Hamburg, Germany",
            "India -> EU",
            "Textiles & Apparel",
            "FOB Nhava Sheva",
            4850.0,
            (today + timedelta(days=5)).isoformat(),
            "Coordinating",
            "40 cartons + 12 pallets, humidity-sensitive cotton garments. Needs customs clearance and sea freight booking.",
            exporter_user,
            utc_now_iso(-40),
            utc_now_iso(-2),
        ),
        (
            "EXP-2026-105",
            exporter_org,
            "Dyed Linen Fabrics — Dubai Retail",
            "Al Noor Trading LLC (Demo Buyer)",
            "Mumbai / Nhava Sheva",
            "Jebel Ali, UAE",
            "India -> Middle East",
            "Textiles & Apparel",
            "CIF Jebel Ali",
            2200.0,
            (today + timedelta(days=9)).isoformat(),
            "Draft",
            "Preparing initial partner requests for customs and ocean freight.",
            exporter_user,
            utc_now_iso(-18),
            utc_now_iso(-18),
        ),
    ]
    shipment_ids: Dict[str, int] = {}
    for row in shipments_seed:
        cur = conn.execute(
            """INSERT INTO shipments (
                reference_code, exporter_org_id, title, buyer_name,
                origin_location, destination_location, trade_lane, cargo_type,
                incoterm, weight_kg, target_dispatch_date, status, notes,
                created_by_user_id, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            row,
        )
        shipment_ids[row[0]] = cur.lastrowid

    s1 = shipment_ids["EXP-2026-104"]
    s2 = shipment_ids["EXP-2026-105"]

    # Participants:
    # EXP-2026-104 has Exporter + BlueWave + SwiftClear (Deccan Haulage is NOT a participant yet -> tests server auth!)
    # EXP-2026-105 has only Exporter (partners cannot see it until invited/accepted!)
    participants = [
        (s1, exporter_org, "Exporter", exporter_user, utc_now_iso(-40)),
        (s1, bluewave_org, "Freight Forwarder", exporter_user, utc_now_iso(-32)),
        (s1, swift_org, "Customs Broker", exporter_user, utc_now_iso(-30)),
        (s2, exporter_org, "Exporter", exporter_user, utc_now_iso(-18)),
    ]
    for p_row in participants:
        conn.execute(
            """INSERT INTO shipment_participants (shipment_id, organization_id, participant_role, added_by_user_id, added_at)
               VALUES (?, ?, ?, ?, ?)""",
            p_row,
        )

    # 5. Service Requests (1 Accepted for BlueWave, 1 Requested for SwiftClear on EXP-2026-105? No, keep SwiftClear pending on EXP-2026-104 or 105)
    req1_cur = conn.execute(
        """INSERT INTO service_requests (
            shipment_id, requester_org_id, provider_org_id, service_type,
            requirements_json, required_by_date, status, quoted_amount, quoted_currency,
            estimated_transit_days, provider_notes, created_by_user_id, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            s1,
            exporter_org,
            bluewave_org,
            "Freight Forwarding",
            json.dumps({
                "container_type": "20ft FCL",
                "origin": "Nhava Sheva",
                "destination": "Hamburg",
                "cargo": "Textiles & Apparel (4,850 kg)",
                "special_notes": "Moisture-protected container liner requested.",
            }),
            (today + timedelta(days=4)).isoformat(),
            "Accepted",
            "1850",
            "USD",
            24,
            "Includes Nhava Sheva THC and container liner; sailing subject to carrier schedule confirmation.",
            exporter_user,
            utc_now_iso(-36),
            utc_now_iso(-32),
        ),
    )
    req1_id = req1_cur.lastrowid

    conn.execute(
        """INSERT INTO request_events (request_id, actor_user_id, actor_org_id, event_type, message, created_at)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (req1_id, exporter_user, exporter_org, "Requested", "Submitted FCL ocean freight request for EXP-2026-104.", utc_now_iso(-36)),
    )
    conn.execute(
        """INSERT INTO request_events (request_id, actor_user_id, actor_org_id, event_type, message, created_at)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (req1_id, bluewave_user, bluewave_org, "Quoted", "Quoted USD 1,850 with estimated 24-day ocean transit.", utc_now_iso(-34)),
    )
    conn.execute(
        """INSERT INTO request_events (request_id, actor_user_id, actor_org_id, event_type, message, created_at)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (req1_id, exporter_user, exporter_org, "Accepted", "Exporter accepted quote and added BlueWave Freight Solutions to shipment.", utc_now_iso(-32)),
    )

    # A second active service request waiting on Deccan Haulage for EXP-2026-104 so user can also test responding as Deccan Haulage!
    req2_cur = conn.execute(
        """INSERT INTO service_requests (
            shipment_id, requester_org_id, provider_org_id, service_type,
            requirements_json, required_by_date, status, quoted_amount, quoted_currency,
            estimated_transit_days, provider_notes, created_by_user_id, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, NULL, NULL, NULL, NULL, ?, ?, ?)""",
        (
            s1,
            exporter_org,
            org_ids["Deccan Haulage & Transport"],
            "Transportation",
            json.dumps({
                "pickup_address": "Bhiwandi Textile Park, Gate 3",
                "drop_port": "Nhava Sheva CFS",
                "cargo": "40 cartons + 12 pallets (4,850 kg)",
                "special_notes": "Closed-body container truck needed.",
            }),
            (today + timedelta(days=2)).isoformat(),
            "Requested",
            exporter_user,
            utc_now_iso(-10),
            utc_now_iso(-10),
        ),
    )
    conn.execute(
        """INSERT INTO request_events (request_id, actor_user_id, actor_org_id, event_type, message, created_at)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (req2_cur.lastrowid, exporter_user, exporter_org, "Requested", "Requested closed-body truck quote from Bhiwandi to Nhava Sheva CFS.", utc_now_iso(-10)),
    )

    # 6. Activities on EXP-2026-104
    activities_seed = [
        (
            s1,
            "Prepare & File Export Shipping Bill",
            "Customs Clearance",
            swift_org,
            exporter_user,
            (today + timedelta(days=2)).isoformat(),
            "In Progress",
            "Awaiting final Packing List confirmation before submission.",
            utc_now_iso(-28),
            utc_now_iso(-6),
        ),
        (
            s1,
            "Confirm 20ft FCL Space & Issue Draft BL",
            "Freight Forwarding",
            bluewave_org,
            exporter_user,
            (today + timedelta(days=3)).isoformat(),
            "Acknowledged",
            "Container allocation requested with carrier.",
            utc_now_iso(-26),
            utc_now_iso(-12),
        ),
    ]
    for act in activities_seed:
        conn.execute(
            """INSERT INTO activities (
                shipment_id, title, service_category, assigned_org_id, assigned_by_user_id,
                due_date, status, notes, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            act,
        )

    # 7. Milestones on EXP-2026-104 and EXP-2026-105
    for idx, stage in enumerate(MILESTONE_STAGES):
        if idx == 0:
            conn.execute(
                """INSERT INTO milestones (shipment_id, stage_name, status, source_type, notes, updated_by_user_id, updated_by_org_id, updated_at)
                   VALUES (?, ?, 'Completed', 'manual', ?, ?, ?, ?)""",
                (s1, stage, "Exporter confirmed booking allocation with BlueWave Freight (Demo).", bluewave_user, bluewave_org, utc_now_iso(-24)),
            )
        else:
            conn.execute(
                """INSERT INTO milestones (shipment_id, stage_name, status, source_type, notes, updated_by_user_id, updated_by_org_id, updated_at)
                   VALUES (?, ?, 'Pending', 'manual', '', NULL, NULL, ?)""",
                (s1, stage, utc_now_iso(-40)),
            )
        conn.execute(
            """INSERT INTO milestones (shipment_id, stage_name, status, source_type, notes, updated_by_user_id, updated_by_org_id, updated_at)
               VALUES (?, ?, 'Pending', 'manual', '', NULL, NULL, ?)""",
            (s2, stage, utc_now_iso(-18)),
        )

    # 8. Documents (real private files created in private_uploads/)
    inv_stored = f"demo_{secrets.token_hex(6)}_commercial_invoice.txt"
    inv_size = _create_sample_doc_file(
        uploads_dir,
        inv_stored,
        "DEMO COMMERCIAL INVOICE (SAMPLE DATA)\nShipment: EXP-2026-104\nExporter: Aarav Textiles Pvt Ltd\nBuyer: Nordic Apparel GmbH\nGoods: Organic Cotton Apparel (40 cartons + 12 pallets)\nWeight: 4,850 kg\nIncoterm: FOB Nhava Sheva\n",
    )
    conn.execute(
        """INSERT INTO documents (
            shipment_id, doc_type, original_filename, stored_filename, mime_type,
            size_bytes, notes, uploaded_by_user_id, uploaded_by_org_id, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            s1,
            "Commercial Invoice",
            "EXP-2026-104_Commercial_Invoice_Demo.txt",
            inv_stored,
            "text/plain",
            inv_size,
            "Initial commercial invoice shared with customs broker & freight forwarder.",
            exporter_user,
            exporter_org,
            utc_now_iso(-27),
        ),
    )

    # 9. Messages & Queries
    messages_seed = [
        (s1, None, exporter_user, exporter_org, "message", "Shared Commercial Invoice for EXP-2026-104. Please review HS codes before booking cutoff.", utc_now_iso(-26)),
        (s1, None, swift_user, swift_org, "query", "Query: Please confirm whether carton net weight and gross weight are finalized for the Shipping Bill.", utc_now_iso(-6)),
        (s1, None, bluewave_user, bluewave_org, "message", "Container liner availability confirmed. Ready once customs checklist is approved.", utc_now_iso(-3)),
    ]
    for m in messages_seed:
        conn.execute(
            """INSERT INTO messages (shipment_id, request_id, sender_user_id, sender_org_id, message_kind, body, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            m,
        )

    # 10. Notifications (in-app only)
    notifications_seed = [
        (exporter_org, s1, "exception", "Broker Query on EXP-2026-104", "SwiftClear Customs Brokers asked to confirm net/gross carton weights for Shipping Bill.", 0, utc_now_iso(-6)),
        (swift_org, s1, "task", "Assigned Activity: Prepare & File Export Shipping Bill", "Assigned by Aarav Textiles Pvt Ltd on EXP-2026-104.", 0, utc_now_iso(-28)),
        (org_ids["Deccan Haulage & Transport"], s1, "request", "New Transportation Quote Request", "Aarav Textiles requested closed-body truck pickup for EXP-2026-104.", 0, utc_now_iso(-10)),
    ]
    for n in notifications_seed:
        conn.execute(
            """INSERT INTO notifications (recipient_org_id, shipment_id, category, title, body, channel, is_read, created_at)
               VALUES (?, ?, ?, ?, ?, 'in_app_only', ?, ?)""",
            n,
        )

    # 11. Audit Events
    audit_seed = [
        (s1, exporter_user, exporter_org, "shipment_created", "Created shipment EXP-2026-104 (Mumbai / Nhava Sheva -> Hamburg, Germany).", utc_now_iso(-40)),
        (s1, bluewave_user, bluewave_org, "request_quoted", "BlueWave Freight Solutions quoted USD 1,850 for Freight Forwarding.", utc_now_iso(-34)),
        (s1, exporter_user, exporter_org, "request_accepted", "Accepted Freight Forwarding quote and added BlueWave Freight Solutions as participant.", utc_now_iso(-32)),
        (s1, exporter_user, exporter_org, "document_uploaded", "Uploaded Commercial Invoice (EXP-2026-104_Commercial_Invoice_Demo.txt).", utc_now_iso(-27)),
        (s1, bluewave_user, bluewave_org, "milestone_updated", "Marked 'Booking Confirmed' as Completed [Manual Update].", utc_now_iso(-24)),
        (s1, swift_user, swift_org, "query_raised", "SwiftClear Customs Brokers raised a query on net/gross weight confirmation.", utc_now_iso(-6)),
    ]
    for a in audit_seed:
        conn.execute(
            """INSERT INTO audit_events (shipment_id, actor_user_id, actor_org_id, action, summary, metadata_json, created_at)
               VALUES (?, ?, ?, ?, ?, '{}', ?)""",
            a,
        )

    conn.commit()


def explainable_match_providers(
    conn: sqlite3.Connection,
    service_category: Optional[str] = None,
    location: Optional[str] = None,
    trade_lane: Optional[str] = None,
    cargo_type: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Deterministic, explainable provider matching based on shipment requirements.

    Never presented as AI; explicitly reports which criteria matched or did not match.
    """
    rows = conn.execute(
        """SELECT p.*, o.name AS organization_name
           FROM providers p
           JOIN organizations o ON o.id = p.organization_id
           ORDER BY p.id ASC"""
    ).fetchall()

    criteria_requested: List[Tuple[str, str]] = []
    if service_category:
        criteria_requested.append(("service_category", service_category.strip().lower()))
    if location:
        criteria_requested.append(("location", location.strip().lower()))
    if trade_lane:
        criteria_requested.append(("trade_lane", trade_lane.strip().lower()))
    if cargo_type:
        criteria_requested.append(("cargo_type", cargo_type.strip().lower()))

    results: List[Dict[str, Any]] = []
    for row in rows:
        categories = json.loads(row["service_categories_json"])
        locations = json.loads(row["operating_locations_json"])
        lanes = json.loads(row["trade_lanes_json"])
        cargos = json.loads(row["cargo_types_json"])

        matched_reasons: List[str] = []
        unmatched_reasons: List[str] = []
        score = 0

        if service_category:
            needle = service_category.strip().lower()
            # Map service request labels like "Freight Forwarding" -> "Freight Forwarder", etc.
            normalized_map = {
                "freight forwarding": "freight forwarder",
                "customs clearance": "customs broker",
                "transportation": "transporter",
                "warehousing": "warehouse",
            }
            target_cat = normalized_map.get(needle, needle)
            is_primary = target_cat in row["primary_category"].lower() or needle in row["primary_category"].lower()
            if any(target_cat in c.lower() or needle in c.lower() for c in categories):
                score += 35
                matched_reasons.append(
                    f"Primary service: {row['primary_category']}" if is_primary else f"Offers service: {service_category}"
                )
            else:
                unmatched_reasons.append(f"Does not list service '{service_category}'")
        else:
            is_primary = False

        if location:
            tokens = [t.strip().lower() for t in location.replace("/", ",").split(",") if len(t.strip()) >= 3]
            loc_hit = next(
                (loc for loc in locations if any(tok in loc.lower() or loc.lower() in tok for tok in tokens)),
                None,
            )
            if loc_hit:
                score += 25
                matched_reasons.append(f"Operates in {loc_hit}")
            else:
                unmatched_reasons.append(f"No listed hub matching '{location}'")

        if trade_lane:
            lane_needle = trade_lane.strip().lower()
            lane_hit = next((ln for ln in lanes if lane_needle in ln.lower() or ln.lower() in lane_needle), None)
            if lane_hit:
                score += 25
                matched_reasons.append(f"Covers trade lane: {lane_hit}")
            else:
                unmatched_reasons.append(f"Trade lane '{trade_lane}' not listed")

        if cargo_type:
            cargo_tokens = [t.strip().lower() for t in cargo_type.replace("&", ",").split(",") if len(t.strip()) >= 3]
            cargo_hit = next(
                (cg for cg in cargos if any(tok in cg.lower() for tok in cargo_tokens) or "general cargo" in cg.lower()),
                None,
            )
            if cargo_hit:
                score += 15
                matched_reasons.append(f"Handles cargo: {cargo_hit}")
            else:
                unmatched_reasons.append(f"Cargo '{cargo_type}' not listed")

        if row["profile_status"] == "Active":
            matched_reasons.append("Profile status: Active")
        else:
            unmatched_reasons.append("Profile status: Limited Capacity")

        total_possible = (
            (35 if service_category else 0)
            + (25 if location else 0)
            + (25 if trade_lane else 0)
            + (15 if cargo_type else 0)
        )
        match_percent = round((score / total_possible) * 100) if total_possible > 0 else 0

        results.append({
            "id": row["id"],
            "organization_id": row["organization_id"],
            "display_name": row["display_name"],
            "primary_category": row["primary_category"],
            "service_categories": categories,
            "operating_locations": locations,
            "trade_lanes": lanes,
            "cargo_types": cargos,
            "verification_status": row["verification_status"],
            "verification_note": row["verification_note"],
            "profile_status": row["profile_status"],
            "summary": row["summary"],
            "match_score": match_percent,
            "primary_category_match": is_primary,
            "criteria_matched_count": len([r for r in matched_reasons if not r.startswith("Profile status")]),
            "criteria_total_count": len(criteria_requested),
            "matched_reasons": matched_reasons,
            "unmatched_reasons": unmatched_reasons,
            "matching_method": "Deterministic criteria matching (not AI)",
        })

    results.sort(
        key=lambda item: (
            item["match_score"],
            1 if item["primary_category_match"] else 0,
            1 if item["verification_status"] == "verified_demo" else 0,
            1 if item["profile_status"] == "Active" else 0,
        ),
        reverse=True,
    )
    return results
