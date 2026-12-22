"""Business analytics service — financial calculations and cross-module analysis.

All calculations are performed server-side using SQLAlchemy and PostgreSQL.
The language model never performs financial calculations mentally.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    MetaData,
    String,
    Table,
    cast,
    func,
    inspect,
    or_,
    select,
)
from sqlalchemy.orm import Session

from app.permissions.enforcer import PermissionService
from app.services.business_context import BusinessContextResolver


class BusinessAnalyticsService:
    """Server-side financial calculations and cross-module analysis.

    Responsibilities:
    1. Calculate expense report totals (header vs line items).
    2. Calculate invoice balances and aging.
    3. Compare expenses with revenue.
    4. Analyze mission profitability.
    5. Calculate fixed asset depreciation.
    6. Detect anomalies (duplicates, unusual amounts).
    """

    EXPENSE_STATUSES = (
        "draft", "brouillon", "submitted", "soumis",
        "approved", "valide", "rejected", "rejeté",
        "paid", "rembourse", "remboursé", "cancelled", "annulé",
    )

    INVOICE_STATUSES = (
        "draft", "brouillon", "sent", "envoyé", "envoye",
        "paid", "payé", "paye", "cancelled", "annulé",
        "pending", "en attente", "overdue", "en retard",
    )

    def __init__(self, db: Session, role: str | None) -> None:
        self.db = db
        self.role = role
        self.bind = db.get_bind()
        dialect_name = self.bind.dialect.name
        self.schema: str | None = "public" if dialect_name == "postgresql" else None
        self._permissions: PermissionService | None = None
        self._table_names: set[str] | None = None
        self._tables: dict[str, Table | None] = {}
        self._context_resolver = BusinessContextResolver(db, role)

    def _permissions_service(self) -> PermissionService:
        if self._permissions is None:
            self._permissions = PermissionService(self.db)
        return self._permissions

    def has_view(self, module: str) -> bool:
        return self._permissions_service().has(self.role, module, "view")

    @property
    def table_names(self) -> set[str]:
        if self._table_names is None:
            inspector = inspect(self.bind)
            try:
                self._table_names = set(
                    inspector.get_table_names(schema=self.schema)
                )
            except Exception:
                self._table_names = set(inspector.get_table_names())
        return self._table_names

    def _table(self, candidates: tuple[str, ...]) -> Table | None:
        table_name = next(
            (name for name in candidates if name in self.table_names), None
        )
        if table_name is None:
            return None
        if table_name not in self._tables:
            self._tables[table_name] = Table(
                table_name, MetaData(), schema=self.schema,
                autoload_with=self.bind,
            )
        return self._tables[table_name]

    def _serialize_value(self, value: Any) -> Any:
        if isinstance(value, (date, datetime)):
            return value.isoformat()
        if isinstance(value, Decimal):
            return str(value)
        return value

    def expense_report_analysis(self) -> dict[str, Any]:
        """Return permission-checked, database-side expense report aggregates."""
        if not self.has_view("notes_frais"):
            return {
                "available": False,
                "reason": "The signed-in user does not have expense view permission.",
            }

        reports = self._table(("expense_reports",))
        if reports is None:
            return {
                "available": False,
                "reason": "The expense reports source is unavailable.",
            }

        filters: list[Any] = []
        if "archived" in reports.c:
            filters.append(
                or_(reports.c.archived.is_(False), reports.c.archived.is_(None))
            )

        def with_filters(statement):
            return statement.where(*filters) if filters else statement

        report_count = int(
            self.db.scalar(with_filters(select(func.count()).select_from(reports))) or 0
        )

        def first_column(names: tuple[str, ...]):
            return next((reports.c[name] for name in names if name in reports.c), None)

        header_amount = first_column(
            ("total_ttc", "total_general", "net_a_payer", "total", "montant")
        )
        header_currency = next(
            (
                reports.c[name]
                for name in ("currency", "devise", "currency_code")
                if name in reports.c
            ),
            None,
        )

        header_totals: dict[str, Any] = {}
        if header_amount is not None:
            if header_currency is not None:
                statement = with_filters(
                    select(header_currency, func.coalesce(func.sum(header_amount), 0))
                    .select_from(reports)
                    .group_by(header_currency)
                    .order_by(header_currency)
                )
                header_totals = {
                    str(currency): self._serialize_value(total)
                    for currency, total in self.db.execute(statement).all()
                    if currency is not None
                }
            else:
                statement = with_filters(
                    select(func.coalesce(func.sum(header_amount), 0)).select_from(reports)
                )
                header_totals = {
                    "currency_not_stored": self._serialize_value(
                        self.db.scalar(statement) or 0
                    )
                }

        def breakdown(column_names: tuple[str, ...]) -> list[dict[str, Any]]:
            column = next(
                (reports.c[name] for name in column_names if name in reports.c),
                None,
            )
            if column is None:
                return []
            statement = with_filters(
                select(column, func.count()).select_from(reports).group_by(column)
            )
            return [
                {
                    "value": self._serialize_value(value),
                    "count": int(count),
                }
                for value, count in self.db.execute(
                    statement.order_by(column)
                ).all()
            ]

        lines = self._table(("expense_lines",))
        line_total: dict[str, Any] = {}
        category_breakdown: list[dict[str, Any]] = []
        line_count = 0
        if lines is not None:
            line_count = int(
                self.db.scalar(select(func.count()).select_from(lines)) or 0
            )
            line_amount = next(
                (
                    lines.c[name]
                    for name in (
                        "montant_ttc",
                        "montant_ht",
                        "p_net_ht",
                        "montant",
                        "amount",
                    )
                    if name in lines.c
                ),
                None,
            )
            line_currency = next(
                (
                    lines.c[name]
                    for name in ("devise", "currency", "currency_code")
                    if name in lines.c
                ),
                None,
            )
            if line_amount is not None:
                if line_currency is not None:
                    statement = (
                        select(
                            line_currency,
                            func.coalesce(func.sum(line_amount), 0),
                        )
                        .select_from(lines)
                        .group_by(line_currency)
                        .order_by(line_currency)
                    )
                    line_total = {
                        str(currency): self._serialize_value(total)
                        for currency, total in self.db.execute(statement).all()
                        if currency is not None
                    }
                else:
                    line_total = {
                        "currency_not_stored": self._serialize_value(
                            self.db.scalar(
                                select(func.coalesce(func.sum(line_amount), 0)).select_from(lines)
                            )
                            or 0
                        )
                    }

            category = next(
                (
                    lines.c[name]
                    for name in ("category", "categorie", "expense_category")
                    if name in lines.c
                ),
                None,
            )
            if category is not None:
                category_statement = (
                    select(category, func.count())
                    .select_from(lines)
                    .group_by(category)
                    .order_by(category)
                )
                category_breakdown = [
                    {
                        "value": self._serialize_value(value),
                        "count": int(count),
                    }
                    for value, count in self.db.execute(category_statement).all()
                ]

        missing_amount = 0
        if header_amount is not None:
            missing_amount = int(
                self.db.scalar(
                    with_filters(
                        select(func.count())
                        .select_from(reports)
                        .where(
                            or_(
                                header_amount.is_(None),
                                cast(header_amount, String) == "",
                            )
                        )
                    )
                )
                or 0
            )

        missing_currency = 0
        if header_currency is None:
            missing_currency = report_count
        else:
            missing_currency = int(
                self.db.scalar(
                    with_filters(
                        select(func.count())
                        .select_from(reports)
                        .where(
                            or_(
                                header_currency.is_(None),
                                cast(header_currency, String) == "",
                            )
                        )
                    )
                )
                or 0
            )

        missing_status = 0
        if "status" in reports.c:
            missing_status = int(
                self.db.scalar(
                    with_filters(
                        select(func.count())
                        .select_from(reports)
                        .where(
                            or_(
                                reports.c.status.is_(None),
                                cast(reports.c.status, String) == "",
                            )
                        )
                    )
                )
                or 0
            )

        return {
            "available": True,
            "scope": "All authorized expense reports; database-side aggregates.",
            "report_count": report_count,
            "expense_line_count": line_count,
            "header_totals": header_totals,
            "line_totals": line_total,
            "breakdown": {
                "status": breakdown(("status",)),
                "client": breakdown(("client_id",)),
                "collaborator": breakdown(
                    ("collaborateur_id", "collaborateur_name", "employee_id")
                ),
                "mission": breakdown(("mission_id",)),
                "category": category_breakdown,
            },
            "completeness": {
                "reports_missing_amount": missing_amount,
                "reports_missing_status": missing_status,
                "reports_without_confirmed_currency": missing_currency,
            },
            "currency_note": (
                "No report currency could be confirmed."
                if header_currency is None
                else "Totals are grouped only by currencies stored in the source."
            ),
            "header_vs_line_note": (
                "Header totals and expense-line totals are reported separately and "
                "must not be treated as equivalent."
            ),
        }

    def cross_module_summary(self) -> dict[str, Any]:
        """Return permission-filtered counts and safe status summaries."""
        module_sources = {
            "clients": ("clients",),
            "missions": ("weekly_missions", "missions"),
            "invoices": ("invoices",),
            "expense_reports": ("expense_reports",),
            "caisse": ("caisse",),
            "fixed_assets": ("fixed_assets",),
            "collaborators": ("collaborateurs", "team_members"),
            "leave_requests": ("leave_requests", "conges"),
            "stock": ("stock", "stock_items", "inventory_items"),
            "suppliers": ("fournisseurs", "suppliers"),
            "purchases": ("achats", "purchases", "approvisionnements"),
        }
        permission_modules = {
            "clients": "clients",
            "missions": "missions",
            "invoices": "factures",
            "expense_reports": "notes_frais",
            "caisse": "caisse",
            "fixed_assets": "immobilisations",
            "collaborators": "collaborateurs",
            "leave_requests": "conges",
            "stock": "stock",
            "suppliers": "fournisseurs",
            "purchases": "fournisseurs",
        }
        modules: dict[str, Any] = {}
        for logical_name, candidates in module_sources.items():
            permission_module = permission_modules[logical_name]
            if not self.has_view(permission_module):
                modules[logical_name] = {
                    "available": False,
                    "reason": "The signed-in user does not have view permission.",
                }
                continue
            table = self._table(candidates)
            if table is None:
                modules[logical_name] = {
                    "available": False,
                    "reason": "The configured data source is unavailable.",
                }
                continue

            filters: list[Any] = []
            if "archived" in table.c:
                filters.append(
                    or_(table.c.archived.is_(False), table.c.archived.is_(None))
                )
            statement = select(func.count()).select_from(table)
            if filters:
                statement = statement.where(*filters)
            count = int(self.db.scalar(statement) or 0)
            summary: dict[str, Any] = {
                "available": True,
                "source": table.name,
                "record_count": count,
            }
            if "status" in table.c:
                status_statement = select(table.c.status, func.count()).select_from(table)
                if filters:
                    status_statement = status_statement.where(*filters)
                summary["by_status"] = [
                    {
                        "value": self._serialize_value(status),
                        "count": int(row_count),
                    }
                    for status, row_count in self.db.execute(
                        status_statement.group_by(table.c.status).order_by(table.c.status)
                    ).all()
                ]
            modules[logical_name] = summary

        return {
            "scope": "Permission-filtered cross-module overview.",
            "modules": modules,
            "calculation_note": (
                "Counts and statuses are database aggregates; no cross-module "
                "financial result is inferred unless source relationships and "
                "permissions are independently verified."
            ),
        }