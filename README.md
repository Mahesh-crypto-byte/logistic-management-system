# XportPRO Connect — Logistics Service Provider Connectivity & Collaboration

Hackathon MVP for **Problem Statement 1**: an integrated digital workspace connecting MSME exporters with freight forwarders, customs brokers, transporters, shipping lines, and warehouses.

> **Demo Mode Notice:** This prototype runs locally with clearly labeled sample data. External carrier tracking APIs, partner ERP integrations, email/SMS notifications, and live regulatory verification registries are not connected.

## Quick Start (Zero Dependencies — Python 3.9+ Only)

1. Open Terminal in this project folder.
2. Start the server:
   ```bash
   python3 server.py
   ```
3. Open your browser to:
   **http://127.0.0.1:8000**

*(Optional: set `PORT=8080 python3 server.py` if port 8000 is busy.)*

## Demo Accounts (Password: `demo1234`)

You can sign in with 1-click from the login screen or switch roles anytime using the **Switch demo account** dropdown in the top bar:

- **Exporter:** `exporter@aaravtextiles.demo` — *Aarav Textiles Pvt Ltd (Demo Exporter)*
- **Verified Partner (Freight Forwarder):** `priya@bluewavefreight.demo` — *BlueWave Freight Solutions*
- **Verified Partner (Customs Broker):** `rohan@swiftclear.demo` — *SwiftClear Customs Brokers*
- **Self-Declared / Unverified Partner (Transporter):** `vikram@deccanhaulage.demo` — *Deccan Haulage & Transport*

## End-to-End Demo Journey

1. **Sign in as Exporter (`Aarav Textiles`)**: View KPI summary, accessible shipments (`EXP-2026-104`, `EXP-2026-105`), and audit history.
2. **Partner Directory & Explainable Matching**: Browse providers with search/filters distinguishing `Verified (Demo Registry)` vs `Self-Declared (Unverified)`, or open `EXP-2026-104` and click **Find Matching Partners** to see deterministic criteria matching (explicitly labeled as rule-based, not AI).
3. **Service Request & Quotation**: Notice `EXP-2026-104` has a pending `Transportation` request to `Deccan Haulage & Transport` (or create a new request). Before acceptance, `Deccan Haulage` cannot access `EXP-2026-104` or its documents.
4. **Switch to `Deccan Haulage`**: Open **Service Requests & Quotes**, review the request, and submit a quotation (e.g., `INR 18500`, `1` day).
5. **Switch back to `Aarav Textiles`**: Accept the quote (automatically grants `Deccan Haulage` shipment workspace access) and assign an activity under **Activities & Participants**.
6. **Switch to Partner & Post Updates**: Acknowledge/complete the assigned activity, post a `[Manual Update]` milestone, send a shipment message/query, or upload a document.
7. **Controlled CSV Import**: Open **Connectivity & CSV Import** to download a sample CSV template and run a permission-checked bulk milestone import.

## Running Automated Tests

```bash
python3 -m unittest discover -s tests -v
```

## Production Infrastructure & Credentials Still Needed

To move beyond demo mode into production:
- Replace SQLite (`xportpro.db`) with managed PostgreSQL and database migrations.
- Replace local `private_uploads/` storage with private Amazon S3 / GCS buckets and short-lived pre-signed URLs.
- Connect an identity provider / SSO for organization onboarding and real KYC/CHA/MTO license verification workflows.
- Add real partner ERP / shipping-line API credentials behind integration adapters, and wire SMTP / SMS providers for out-of-app notification delivery.
