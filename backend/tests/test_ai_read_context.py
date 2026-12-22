from __future__ import annotations

import json
import re
from datetime import date, datetime

from sqlalchemy import (
    Boolean,
    Column,
    Date,
    DateTime,
    MetaData,
    Numeric,
    String,
    Table,
    event,
)
from sqlalchemy.orm import Session

from app.ai.read_context import AIReadContextService
from app.services.bi_service import BusinessIntelligenceService


def _client_table(db: Session) -> Table:
    metadata = MetaData()
    clients = Table(
        "clients",
        metadata,
        Column("id", String, primary_key=True),
        Column("name", String),
        Column("client_code", String),
        Column("industry", String),
        Column("country", String),
        Column("status", String),
        Column("email", String),
        Column("tax_number", String),
        Column("created_at", DateTime),
    )
    metadata.create_all(db.get_bind())
    return clients


def test_context_search_is_read_only_and_omits_sensitive_client_fields(test_db: Session):
    clients = _client_table(test_db)
    test_db.execute(
        clients.insert(),
        {
            "id": "client-1",
            "name": "Acme Test Company",
            "client_code": "ACME-001",
            "industry": "Accounting",
            "country": "CM",
            "status": "active",
            "email": "private@example.test",
            "tax_number": "PRIVATE-TAX-001",
            "created_at": datetime(2026, 1, 1),
        },
    )
    test_db.commit()

    statements: list[str] = []

    def record_statement(_connection, _cursor, statement, _parameters, _context, _many):
        statements.append(statement)

    event.listen(test_db.get_bind(), "before_cursor_execute", record_statement)
    try:
        context = AIReadContextService(test_db, "super_admin").build_context(
            "Tell me about client ACME-001"
        )
    finally:
        event.remove(test_db.get_bind(), "before_cursor_execute", record_statement)

    parsed = json.loads(context or "[]")
    assert parsed[0]["matching_records"][0]["client_code"] == "ACME-001"
    assert "private@example.test" not in (context or "")
    assert "PRIVATE-TAX-001" not in (context or "")
    assert not any(
        re.match(r"\s*(INSERT|UPDATE|DELETE|REPLACE|ALTER|DROP|TRUNCATE)\b", statement, re.I)
        for statement in statements
    )


def test_context_does_not_read_data_without_module_view_permission(test_db: Session):
    clients = _client_table(test_db)
    test_db.execute(
        clients.insert(),
        {
            "id": "client-1",
            "name": "Confidential Client",
            "client_code": "CONF-001",
            "status": "active",
        },
    )
    test_db.commit()

    context = AIReadContextService(test_db, "junior_audit").build_context(
        "Find client CONF-001"
    )

    assert "Confidential Client" not in (context or "")
    assert json.loads(context or "[]")[0]["available"] is False


def test_context_stays_within_size_limit_by_removing_extra_records(
    test_db: Session, monkeypatch
):
    clients = _client_table(test_db)
    test_db.execute(
        clients.insert(),
        [
            {
                "id": f"client-{index}",
                "name": f"{'Company' * 40} {index}",
                "client_code": f"CODE-{index}",
                "status": "active",
            }
            for index in range(5)
        ],
    )
    test_db.commit()
    monkeypatch.setattr("app.ai.read_context.MAX_CONTEXT_CHARS", 512)

    context = AIReadContextService(test_db, "super_admin").build_context(
        "Show all clients"
    )

    parsed = json.loads(context or "[]")
    assert len(context or "") <= 512
    assert len(parsed[0]["matching_records"]) < 5


def test_collaborator_context_omits_personal_document_fields(test_db: Session):
    metadata = MetaData()
    collaborators = Table(
        "collaborateurs",
        metadata,
        Column("id", String, primary_key=True),
        Column("nom", String),
        Column("prenom", String),
        Column("fonction", String),
        Column("bureau", String),
        Column("date_naissance", Date),
        Column("cni_url", String),
    )
    metadata.create_all(test_db.get_bind())
    test_db.execute(
        collaborators.insert(),
        {
            "id": "collab-1",
            "nom": "Dupont",
            "prenom": "Alice",
            "fonction": "Auditor",
            "bureau": "Douala",
            "date_naissance": date(1990, 1, 1),
            "cni_url": "private-document-url",
        },
    )
    test_db.commit()

    context = AIReadContextService(test_db, "super_admin").build_context(
        "Tell me about collaborator Alice"
    )

    assert "Alice" in (context or "")
    assert "private-document-url" not in (context or "")
    assert "date_naissance" not in (context or "")


def test_invoice_context_omits_client_snapshot(test_db: Session):
    metadata = MetaData()
    invoices = Table(
        "invoices",
        metadata,
        Column("id", String, primary_key=True),
        Column("invoice_number", String),
        Column("client_id", String),
        Column("currency", String),
        Column("total_general", Numeric(12, 2)),
        Column("status", String),
        Column("archived", Boolean),
        Column("client_details_snapshot", String),
    )
    metadata.create_all(test_db.get_bind())
    test_db.execute(
        invoices.insert(),
        {
            "id": "invoice-1",
            "invoice_number": "INV-001",
            "client_id": "client-1",
            "currency": "XAF",
            "total_general": 125,
            "status": "sent",
            "archived": False,
            "client_details_snapshot": "private-snapshot",
        },
    )
    test_db.commit()

    context = AIReadContextService(test_db, "super_admin").build_context(
        "Show invoice INV-001"
    )
    invoice = json.loads(context or "[]")[0]["matching_records"][0]

    assert invoice["invoice_number"] == "INV-001"
    assert invoice["total_general"] == "125.00"
    assert "private-snapshot" not in (context or "")


def test_fixed_asset_context_includes_only_allowlisted_fields(test_db: Session):
    metadata = MetaData()
    assets = Table(
        "fixed_assets",
        metadata,
        Column("id", String, primary_key=True),
        Column("asset_code", String),
        Column("asset_name", String),
        Column("category", String),
        Column("purchase_value", Numeric(12, 2)),
        Column("currency", String),
        Column("supplier_secret", String),
    )
    metadata.create_all(test_db.get_bind())
    test_db.execute(
        assets.insert(),
        {
            "id": "asset-1",
            "asset_code": "ASSET-001",
            "asset_name": "Office laptop",
            "category": "IT",
            "purchase_value": 500,
            "currency": "XAF",
            "supplier_secret": "private-supplier-data",
        },
    )
    test_db.commit()

    context = AIReadContextService(test_db, "super_admin").build_context(
        "Tell me about asset ASSET-001"
    )
    asset = json.loads(context or "[]")[0]["matching_records"][0]

    assert asset["asset_name"] == "Office laptop"
    assert "private-supplier-data" not in (context or "")


def test_context_can_find_expenses_from_read_only_line_items(test_db: Session):
    metadata = MetaData()
    reports = Table(
        "expense_reports",
        metadata,
        Column("id", String, primary_key=True),
        Column("reference", String),
        Column("collaborateur_name", String),
        Column("status", String),
        Column("total_ttc", Numeric(12, 2)),
    )
    lines = Table(
        "expense_lines",
        metadata,
        Column("id", String, primary_key=True),
        Column("expense_report_id", String),
        Column("designation", String),
        Column("category", String),
        Column("montant_ht", Numeric(12, 2)),
    )
    metadata.create_all(test_db.get_bind())
    test_db.execute(
        reports.insert(),
        {
            "id": "expense-1",
            "reference": "EXP-001",
            "collaborateur_name": "A. Collaborator",
            "status": "soumis",
            "total_ttc": 25,
        },
    )
    test_db.execute(
        lines.insert(),
        {
            "id": "line-1",
            "expense_report_id": "expense-1",
            "designation": "Taxi to customer",
            "category": "Transport",
            "montant_ht": 25,
        },
    )
    test_db.commit()

    context = AIReadContextService(test_db, "super_admin").build_context(
        "Find expense report EXP-001 for taxi"
    )

    report = json.loads(context or "[]")[0]["matching_records"][0]
    assert report["reference"] == "EXP-001"
    assert report["line_items"][0]["designation"] == "Taxi to customer"


def test_cash_context_computes_read_only_flow_without_assuming_currency(
    test_db: Session,
):
    metadata = MetaData()
    cash = Table(
        "caisse",
        metadata,
        Column("id", String, primary_key=True),
        Column("type", String),
        Column("somme", Numeric(12, 2)),
        Column("motif", String),
        Column("date_piece", Date),
    )
    metadata.create_all(test_db.get_bind())
    test_db.execute(
        cash.insert(),
        [
            {
                "id": "cash-in",
                "type": "APPROVISIONNEMENT",
                "somme": 100,
                "date_piece": date(2026, 1, 1),
            },
            {
                "id": "cash-out",
                "type": "DEPENSE",
                "somme": 30,
                "date_piece": date(2026, 1, 2),
            },
        ],
    )
    test_db.commit()

    context = AIReadContextService(test_db, "super_admin").build_context(
        "What is the caisse balance in 2026?"
    )

    movement = json.loads(context or "[]")[0]["movement_summary"]
    assert float(movement["inflows"]) == 100
    assert float(movement["outflows"]) == 30
    assert float(movement["net"]) == 70
    assert movement["currency"] == "Not stored in the cash source."


def test_expense_context_includes_server_side_comprehensive_analysis(test_db: Session):
    metadata = MetaData()
    reports = Table(
        "expense_reports",
        metadata,
        Column("id", String, primary_key=True),
        Column("reference", String),
        Column("status", String),
        Column("collaborateur_id", String),
        Column("collaborateur_name", String),
        Column("mission_id", String),
        Column("client_id", String),
        Column("total_ttc", Numeric(12, 2)),
        Column("created_at", DateTime),
    )
    lines = Table(
        "expense_lines",
        metadata,
        Column("id", String, primary_key=True),
        Column("expense_report_id", String),
        Column("category", String),
        Column("designation", String),
        Column("montant_ht", Numeric(12, 2)),
        Column("devise", String),
    )
    metadata.create_all(test_db.get_bind())
    test_db.execute(
        reports.insert(),
        [
            {
                "id": "report-1",
                "reference": "NF-1",
                "status": "valide",
                "collaborateur_id": "person-1",
                "collaborateur_name": "Alice",
                "mission_id": "mission-1",
                "client_id": "client-1",
                "total_ttc": 120,
                "created_at": datetime(2026, 1, 1),
            },
            {
                "id": "report-2",
                "reference": "NF-2",
                "status": "soumis",
                "collaborateur_id": "person-2",
                "collaborateur_name": "Bob",
                "mission_id": "mission-1",
                "client_id": "client-2",
                "total_ttc": 80,
                "created_at": datetime(2026, 1, 2),
            },
        ],
    )
    test_db.execute(
        lines.insert(),
        [
            {
                "id": "line-1",
                "expense_report_id": "report-1",
                "category": "Transport",
                "designation": "Taxi",
                "montant_ht": 100,
                "devise": "XAF",
            },
            {
                "id": "line-2",
                "expense_report_id": "report-2",
                "category": "Hébergement",
                "designation": "Hotel",
                "montant_ht": 70,
                "devise": "XAF",
            },
        ],
    )
    test_db.commit()

    context = AIReadContextService(test_db, "super_admin").build_context(
        "Analyze all expense reports"
    )
    parsed = json.loads(context or "[]")
    expenses = next(section for section in parsed if section["domain"] == "notes de frais")
    analysis = expenses["server_side_expense_analysis"]

    assert analysis["available"] is True
    assert analysis["report_count"] == 2
    assert analysis["expense_line_count"] == 2
    assert float(analysis["line_totals"]["XAF"]) == 170
    assert {item["value"] for item in analysis["breakdown"]["status"]} == {
        "valide",
        "soumis",
    }


def test_mission_and_stock_context_are_available_for_authorized_users(test_db: Session):
    metadata = MetaData()
    missions = Table(
        "missions",
        metadata,
        Column("id", String, primary_key=True),
        Column("code", String),
        Column("subject", String),
        Column("status", String),
        Column("progress", Numeric(5, 2)),
        Column("created_at", DateTime),
    )
    stock = Table(
        "stock",
        metadata,
        Column("id", String, primary_key=True),
        Column("sku", String),
        Column("name", String),
        Column("quantity", Numeric(12, 2)),
        Column("unit_price", Numeric(12, 2)),
        Column("status", String),
    )
    metadata.create_all(test_db.get_bind())
    test_db.execute(
        missions.insert(),
        {
            "id": "mission-1",
            "code": "M-001",
            "subject": "Audit",
            "status": "ongoing",
            "progress": 50,
            "created_at": datetime(2026, 1, 1),
        },
    )
    test_db.execute(
        stock.insert(),
        {
            "id": "stock-1",
            "sku": "SKU-001",
            "name": "Printer",
            "quantity": 12,
            "unit_price": 100,
            "status": "available",
        },
    )
    test_db.commit()

    context = AIReadContextService(
        test_db, "super_admin"
    ).build_context("Show mission M-001 and inventory stock SKU-001")
    parsed = json.loads(context or "[]")

    assert {section["domain"] for section in parsed} >= {"missions", "stock"}
    assert any(
        record.get("code") == "M-001"
        for section in parsed
        if section["domain"] == "missions"
        for record in section.get("matching_records", [])
    )
    assert any(
        record.get("sku") == "SKU-001"
        for section in parsed
        if section["domain"] == "stock"
        for record in section.get("matching_records", [])
    )


def test_cross_module_overview_is_permission_filtered(test_db: Session):
    clients = _client_table(test_db)
    test_db.execute(
        clients.insert(),
        {
            "id": "client-1",
            "name": "Acme",
            "client_code": "ACME-1",
            "status": "active",
        },
    )
    test_db.commit()

    context = AIReadContextService(test_db, "super_admin").build_context(
        "Give me a company overview"
    )
    parsed = json.loads(context or "[]")
    overview = parsed[0]["server_side_summary"]

    assert parsed[0]["domain"] == "cross-module overview"
    assert overview["modules"]["clients"]["record_count"] == 1
    assert overview["modules"]["clients"]["available"] is True


def test_profitability_uses_only_permitted_invoice_and_expense_data(test_db: Session):
    metadata = MetaData()
    invoices = Table(
        "invoices",
        metadata,
        Column("id", String, primary_key=True),
        Column("date_emission", Date),
        Column("total_ttc", Numeric(12, 2)),
        Column("currency", String),
        Column("status", String),
        Column("archived", Boolean),
    )
    expenses = Table(
        "expense_reports",
        metadata,
        Column("id", String, primary_key=True),
        Column("created_at", DateTime),
        Column("total_ttc", Numeric(12, 2)),
        Column("status", String),
    )
    metadata.create_all(test_db.get_bind())
    test_db.execute(
        invoices.insert(),
        {
            "id": "invoice-1",
            "date_emission": date(2026, 2, 1),
            "total_ttc": 100,
            "currency": "XAF",
            "status": "paid",
            "archived": False,
        },
    )
    test_db.execute(
        expenses.insert(),
        {
            "id": "expense-1",
            "created_at": datetime(2026, 2, 2),
            "total_ttc": 40,
            "status": "approved",
        },
    )
    test_db.commit()

    result = BusinessIntelligenceService(test_db).profitability_summary(
        date(2026, 1, 1),
        date(2026, 12, 31),
        {"factures", "notes_frais"},
    )

    assert result["metrics"]["revenue"]["value"] == 100
    assert result["metrics"]["expenses"]["value"] == 40
    assert result["metrics"]["gross_profit"]["available"] is False

    invoice_only = BusinessIntelligenceService(test_db).profitability_summary(
        None,
        None,
        {"factures"},
    )
    assert invoice_only["metrics"]["revenue"]["available"] is True
    assert invoice_only["metrics"]["expenses"]["available"] is False
    assert invoice_only["metrics"]["gross_profit"]["available"] is False
