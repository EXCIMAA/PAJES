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
