"""Integration tests for XportPRO Connect API and server-side authorization."""

from __future__ import annotations

import base64
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

os.environ["XPORTPRO_QUIET"] = "1"

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from server import XportPROApp, XportPROHandler


class _InProcessSocket:
    """Minimal socket-like wrapper so BaseHTTPRequestHandler runs without TCP ports."""

    def __init__(self, raw_request: bytes) -> None:
        self._rfile = io.BytesIO(raw_request)
        self._wfile = io.BytesIO()

    def makefile(self, mode: str, *args, **kwargs):  # type: ignore[no-untyped-def]
        if "r" in mode:
            return self._rfile
        return self._wfile

    def sendall(self, data: bytes) -> None:
        self._wfile.write(data)

    def raw_response(self) -> bytes:
        return self._wfile.getvalue()


class XportPROApiTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp_dir.name) / "test.db"
        self.uploads_dir = Path(self.tmp_dir.name) / "uploads"
        self.app = XportPROApp(db_path=self.db_path, uploads_dir=self.uploads_dir)
        self.dummy_server = SimpleNamespace(app=self.app)

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def request(
        self,
        method: str,
        path: str,
        body: dict | None = None,
        token: str | None = None,
    ) -> tuple[int, bytes, dict]:
        headers = [f"{method} {path} HTTP/1.1", "Host: 127.0.0.1"]
        payload = b""
        if body is not None:
            payload = json.dumps(body).encode("utf-8")
            headers.append("Content-Type: application/json")
            headers.append(f"Content-Length: {len(payload)}")
        if token:
            headers.append(f"X-Session-Token: {token}")
        raw_req = ("\r\n".join(headers) + "\r\n\r\n").encode("utf-8") + payload
        sock = _InProcessSocket(raw_req)
        XportPROHandler(sock, ("127.0.0.1", 0), self.dummy_server)  # type: ignore[arg-type]

        raw_resp = sock.raw_response()
        head_bytes, body_bytes = raw_resp.split(b"\r\n\r\n", 1)
        head_lines = head_bytes.decode("utf-8").split("\r\n")
        status_code = int(head_lines[0].split(" ")[1])
        resp_headers = {}
        for line in head_lines[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                resp_headers[k.strip()] = v.strip()
        return status_code, body_bytes, resp_headers

    def login(self, email: str) -> str:
        code, raw, _ = self.request("POST", "/api/auth/login", {"email": email, "password": "demo1234"})
        self.assertEqual(code, 200)
        return json.loads(raw)["user"]["session_token"]

    def test_auth_required_and_participant_isolation(self) -> None:
        code, _, _ = self.request("GET", "/api/shipments")
        self.assertEqual(code, 401)

        deccan_token = self.login("vikram@deccanhaulage.demo")
        # Deccan Haulage is NOT a participant on shipment 1 or 2 initially
        code, raw, _ = self.request("GET", "/api/shipments", token=deccan_token)
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(raw)["shipments"], [])

        # Direct access to shipment 1 and document 1 must be forbidden
        code, _, _ = self.request("GET", "/api/shipments/1", token=deccan_token)
        self.assertEqual(code, 403)
        code, _, _ = self.request("GET", "/api/documents/1/download", token=deccan_token)
        self.assertEqual(code, 403)

        # BlueWave IS participant on shipment 1, NOT shipment 2
        blue_token = self.login("priya@bluewavefreight.demo")
        code, _, _ = self.request("GET", "/api/shipments/1", token=blue_token)
        self.assertEqual(code, 200)
        code, dl_bytes, _ = self.request("GET", "/api/documents/1/download", token=blue_token)
        self.assertEqual(code, 200)
        self.assertIn(b"DEMO COMMERCIAL INVOICE", dl_bytes)
        code, _, _ = self.request("GET", "/api/shipments/2", token=blue_token)
        self.assertEqual(code, 403)

    def test_directory_and_deterministic_matching(self) -> None:
        exp_token = self.login("exporter@aaravtextiles.demo")
        code, raw, _ = self.request("GET", "/api/providers?verification_status=unverified_self_declared", token=exp_token)
        self.assertEqual(code, 200)
        providers = json.loads(raw)["providers"]
        self.assertTrue(len(providers) >= 1)
        self.assertTrue(all(p["verification_status"] == "unverified_self_declared" for p in providers))

        code, raw, _ = self.request(
            "GET",
            "/api/providers/match?shipment_id=1&service_category=Customs%20Clearance",
            token=exp_token,
        )
        self.assertEqual(code, 200)
        payload = json.loads(raw)
        self.assertIn("not AI", payload["method"])
        self.assertEqual(payload["matches"][0]["display_name"], "SwiftClear Customs Brokers")
        self.assertEqual(payload["matches"][0]["match_score"], 100)

    def test_end_to_end_collaboration_and_upload_validation(self) -> None:
        exp_token = self.login("exporter@aaravtextiles.demo")
        deccan_token = self.login("vikram@deccanhaulage.demo")

        # 1. Deccan sees its incoming request (id 2) and submits a quote
        code, raw, _ = self.request("GET", "/api/requests", token=deccan_token)
        self.assertEqual(code, 200)
        reqs = json.loads(raw)["requests"]
        self.assertEqual(len(reqs), 1)
        req_id = reqs[0]["id"]

        code, raw, _ = self.request(
            "POST",
            f"/api/requests/{req_id}/respond",
            {
                "action": "submit_quote",
                "quoted_amount": "18500",
                "quoted_currency": "INR",
                "estimated_transit_days": 1,
                "notes": "20ft closed-body pickup available tomorrow morning.",
            },
            token=deccan_token,
        )
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(raw)["request"]["status"], "Quoted")

        # 2. Exporter accepts quote -> grants Deccan participant access to shipment 1
        code, raw, _ = self.request(
            "POST",
            f"/api/requests/{req_id}/respond",
            {"action": "accept"},
            token=exp_token,
        )
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(raw)["request"]["status"], "Accepted")

        # Deccan can now access shipment 1
        code, _, _ = self.request("GET", "/api/shipments/1", token=deccan_token)
        self.assertEqual(code, 200)

        # 3. Exporter assigns an activity to Deccan Haulage (org_id 4)
        code, raw, _ = self.request(
            "POST",
            "/api/shipments/1/activities",
            {
                "title": "Pickup container from Bhiwandi",
                "service_category": "Transportation",
                "assigned_org_id": 4,
                "due_date": "2026-12-20",
                "notes": "Gate 3 loading bay.",
            },
            token=exp_token,
        )
        self.assertEqual(code, 201)
        act_id = json.loads(raw)["activity"]["id"]

        # 4. Deccan completes the activity
        code, raw, _ = self.request(
            "POST",
            f"/api/activities/{act_id}/status",
            {"status": "Completed", "notes": "Delivered to Nhava Sheva CFS."},
            token=deccan_token,
        )
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(raw)["activity"]["status"], "Completed")

        # 5. Deccan posts a manual milestone update
        code, raw, _ = self.request("GET", "/api/shipments/1", token=deccan_token)
        milestones = json.loads(raw)["milestones"]
        pickup_m = next(m for m in milestones if m["stage_name"] == "Factory Pickup")
        code, raw, _ = self.request(
            "POST",
            f"/api/milestones/{pickup_m['id']}/update",
            {"status": "Completed", "notes": "Truck departed Bhiwandi."},
            token=deccan_token,
        )
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(raw)["milestone"]["source_type"], "manual")

        # 6. Document upload validation & authorized download
        bad_b64 = base64.b64encode(b"bad").decode("ascii")
        code, _, _ = self.request(
            "POST",
            "/api/shipments/1/documents",
            {"doc_type": "Packing List", "filename": "malware.exe", "content_base64": bad_b64},
            token=deccan_token,
        )
        self.assertEqual(code, 400)

        good_b64 = base64.b64encode(b"LR #9910 Transport Receipt Demo").decode("ascii")
        code, raw, _ = self.request(
            "POST",
            "/api/shipments/1/documents",
            {
                "doc_type": "Transport Document (BL/AWB)",
                "filename": "lorry_receipt_9910.txt",
                "content_base64": good_b64,
                "notes": "Signed LR copy",
            },
            token=deccan_token,
        )
        self.assertEqual(code, 201)
        doc_id = json.loads(raw)["document"]["id"]

        code, content, _ = self.request("GET", f"/api/documents/{doc_id}/download", token=exp_token)
        self.assertEqual(code, 200)
        self.assertEqual(content, b"LR #9910 Transport Receipt Demo")

        # 7. Controlled CSV import enforces shipment participant permission per row
        csv_payload = (
            "shipment_reference,stage_name,status,notes\n"
            "EXP-2026-104,Port Gate-In,Completed,Gated in at Nhava Sheva\n"
            "EXP-2026-105,Factory Pickup,Completed,Unauthorized shipment for Deccan\n"
        )
        code, raw, _ = self.request(
            "POST",
            "/api/imports/milestones",
            {"filename": "deccan_batch.csv", "csv_text": csv_payload},
            token=deccan_token,
        )
        self.assertEqual(code, 200)
        report = json.loads(raw)
        self.assertEqual(report["applied_rows"], 1)
        self.assertEqual(report["rejected_rows"], 1)
        self.assertIn("Permission denied", report["results"][1]["reason"])

    def test_static_assets_messages_notifications_and_provider_profile(self) -> None:
        # Static assets & health
        for route, expected_bytes in [
            ("/", b"XportPRO Connect"),
            ("/styles.css", b":root"),
            ("/app.js", b"performLogin"),
            ("/api/health", b'"status": "ok"'),
        ]:
            code, raw, _ = self.request("GET", route)
            self.assertEqual(code, 200, f"Failed route {route}")
            self.assertIn(expected_bytes, raw)

        # Provider profile self-update cannot alter verification_status
        blue_token = self.login("priya@bluewavefreight.demo")
        code, raw, _ = self.request(
            "PATCH",
            "/api/providers/me",
            {
                "summary": "Updated FCL/LCL EU corridor specialist.",
                "profile_status": "Limited Capacity",
            },
            token=blue_token,
        )
        self.assertEqual(code, 200)
        prof = json.loads(raw)["provider"]
        self.assertEqual(prof["profile_status"], "Limited Capacity")
        self.assertEqual(prof["verification_status"], "verified_demo")

        # Shipment message triggers in-app notification for other participants
        exp_token = self.login("exporter@aaravtextiles.demo")
        code, _, _ = self.request(
            "POST",
            "/api/shipments/1/messages",
            {"message_kind": "query", "body": "Please confirm container cut-off date."},
            token=blue_token,
        )
        self.assertEqual(code, 201)

        code, raw, _ = self.request("GET", "/api/notifications", token=exp_token)
        self.assertEqual(code, 200)
        notifs = json.loads(raw)["notifications"]
        self.assertTrue(any("Please confirm container cut-off date." in n["body"] for n in notifs))
        self.assertTrue(all(n["channel"] == "in_app_only" for n in notifs))

        # Task reminder on open activity (activity 2 is assigned to BlueWave on shipment 1)
        code, _, _ = self.request("POST", "/api/activities/2/remind", {}, token=blue_token)
        self.assertEqual(code, 403)
        code, _, _ = self.request("POST", "/api/activities/2/remind", {"note": "Need BL draft today."}, token=exp_token)
        self.assertEqual(code, 200)
        code, raw, _ = self.request("GET", "/api/notifications", token=blue_token)
        self.assertEqual(code, 200)
        blue_notifs = json.loads(raw)["notifications"]
        self.assertTrue(any(n["category"] == "reminder" and "Need BL draft today." in n["body"] for n in blue_notifs))

        # Withdraw service request flow
        code, raw, _ = self.request(
            "POST",
            "/api/requests",
            {
                "shipment_id": 2,
                "provider_org_id": 2,
                "service_type": "Freight Forwarding",
                "required_by_date": "2026-12-28",
                "requirements": {"detail_1": "20ft FCL"},
            },
            token=exp_token,
        )
        self.assertEqual(code, 201)
        new_req_id = json.loads(raw)["request"]["id"]
        code, raw, _ = self.request(
            "POST",
            f"/api/requests/{new_req_id}/respond",
            {"action": "withdraw", "notes": "Buyer postponed lot."},
            token=exp_token,
        )
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(raw)["request"]["status"], "Withdrawn")


if __name__ == "__main__":
    unittest.main()
