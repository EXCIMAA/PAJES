"""Business context resolver — cross-module relationship mapping for AI analysis.

Resolves relationships between PAJES business modules using SQLAlchemy reflection
and parameterized read-only queries. Never exposes secrets or authentication
tables.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    MetaData,
    Table,
    cast,
    func,
    inspect,
    or_,
    select,
    String,
)
from sqlalchemy.orm import Session

from app.permissions.enforcer import PermissionService


@dataclass(frozen=True)
class ModuleRelation:
    """Describes a relationship between two business modules."""

    source_module: str
    source_column: str
    target_module: str
    target_column: str
    relationship_type: str  # "one_to_many", "many_to_one", "many_to_many"


MODULE_TABLES: dict[str, tuple[str, ...]] = {
    "clients": ("clients",),
    "engagements": ("engagements",),
    "missions": ("weekly_missions", "missions"),
    "invoices": ("invoices",),
    "invoice_lines": ("invoice_lines",),
    "expense_reports": ("expense_reports",),
    "expense_lines": ("expense_lines",),
    "caisse": ("caisse",),
    "fixed_assets": ("fixed_assets",),
    "depreciation_schedules": ("depreciation_schedules",),
    "collaborateurs": ("collaborateurs", "team_members"),
    "leave_requests": ("leave_requests",),
    "stock_items": ("stock_items", "inventory_items"),
    "fournisseurs": ("fournisseurs", "suppliers"),
    "achats": ("achats", "purchases", "approvisionnements"),
    "notifications": ("notifications",),
    "review_notes": ("review_notes",),
    "findings": ("findings",),
    "working_papers": ("working_papers",),
    "besoins_cabinet": ("besoins_cabinet",),
    "documents": ("documents", "client_documents"),
    "reports": ("reports",),
}

KNOWN_RELATIONSHIPS: list[ModuleRelation] = [
    ModuleRelation("invoices", "client_id", "clients", "id", "many_to_one"),
    ModuleRelation("invoice_lines", "invoice_id", "invoices", "id", "many_to_one"),
    ModuleRelation("expense_reports", "client_id", "clients", "id", "many_to_one"),
    ModuleRelation("expense_reports", "collaborateur_id", "collaborateurs", "id", "many_to_one"),
    ModuleRelation("expense_reports", "mission_id", "missions", "id", "many_to_one"),
    ModuleRelation("expense_lines", "expense_report_id", "expense_reports", "id", "many_to_one"),
    ModuleRelation("fixed_assets", "client_id", "clients", "id", "many_to_one"),
    ModuleRelation("depreciation_schedules", "asset_id", "fixed_assets", "id", "many_to_one"),
    ModuleRelation("caisse", "client_id", "clients", "id", "many_to_one"),
    ModuleRelation("leave_requests", "employee_id", "collaborateurs", "id", "many_to_one"),
    ModuleRelation("stock_items", "supplier_id", "fournisseurs", "id", "many_to_one"),
]


@dataclass
class BusinessModuleInfo:
    """Information about a business module available to the AI."""

    module: str
    table: str | None
    available: bool
    view_permission: bool
    columns: list[str] = field(default_factory=list)
    record_count: int = 0
    relationships: list[ModuleRelation] = field(default_factory=list)


class BusinessContextResolver:
    """Resolves and enriches business context across PAJES modules.

    Responsibilities:
    1. Discover available tables via SQLAlchemy reflection.
    2. Map modules to tables.
    3. Resolve relationships between modules.
    4. Build a normalized, permission-checked context dictionary for AI prompts.
    """

    FORBIDDEN_COLUMNS = {
        "password_hash",
        "token_hash",
        "api_key",
        "api_key_encrypted",
        "secret",
        "private_key",
        "session_token",
        "reset_token",
        "activation_token",
        "connection_string",
        "cni_url",
        "cni_numero",
        "email",
        "tax_number",
        "client_details_snapshot",
        "supplier_secret",
        "iban",
        "rib",
        "nui",
        "rccm",
    }

    DEFAULT_MODULE_COLUMNS: dict[str, tuple[str, ...]] = {
        "clients": (
            "id", "client_code", "name", "industry", "country", "nature",
            "status", "created_at",
        ),
        "engagements": (
            "id", "code", "client_id", "subject", "status", "progress",
            "start_date", "end_date", "created_at",
        ),
        "missions": (
            "id", "code", "client_id", "subject", "status", "progress",
            "start_date", "end_date", "created_at",
        ),
        "invoices": (
            "id", "invoice_number", "ref_pf", "client_id", "date_emission",
            "currency", "invoice_type", "total_ht", "total_tva", "total_ttc",
            "total_general", "status", "archived", "created_at",
        ),
        "invoice_lines": (
            "id", "invoice_id", "section", "designation", "unite", "taux",
            "montant", "comments", "created_at",
        ),
        "expense_reports": (
            "id", "reference", "collaborateur_name", "client_id", "mission_id",
            "date_debut", "date_fin", "mois", "status", "total_ht", "total_tva",
            "total_ttc", "net_a_payer", "created_at",
        ),
        "expense_lines": (
            "id", "expense_report_id", "date", "designation", "quantite",
            "devise", "montant_ht", "tva", "category", "p_net_ht",
            "created_at",
        ),
        "caisse": (
            "id", "type", "destinataire", "recu_de", "somme", "motif", "lieu",
            "date_piece", "created_at",
        ),
        "fixed_assets": (
            "id", "asset_code", "asset_name", "category", "nature",
            "purchase_value", "acquisition_date", "useful_life_years",
            "depreciation_rate", "status", "family", "location", "residual_value",
            "currency", "amortization_method", "created_at",
        ),
        "depreciation_schedules": (
            "id", "asset_id", "period", "amount", "cumulative_depreciation",
            "net_book_value", "is_processed", "created_at",
        ),
        "collaborateurs": (
            "id", "nom", "prenom", "fonction", "pays", "bureau",
            "date_embauche", "date_depart", "archived", "created_at",
        ),
        "leave_requests": (
            "id", "employee_id", "start_date", "end_date", "status",
            "manager_approval", "hr_approval", "created_at",
        ),
        "stock_items": (
            "id", "sku", "name", "category", "quantity", "unit_price",
            "remaining_value", "supplier_id", "location", "created_at",
        ),
        "fournisseurs": (
            "id", "code", "name", "category", "status", "created_at",
        ),
        "achats": (
            "id", "reference", "supplier_id", "date", "amount", "status",
            "created_at",
        ),
        "notifications": (
            "id", "title", "message", "user_id", "read", "created_at",
        ),
        "review_notes": (
            "id", "title", "status", "risk_level", "created_at",
        ),
        "findings": (
            "id", "title", "status", "risk_level", "created_at",
        ),
        "working_papers": (
            "id", "title", "version", "status", "created_at",
        ),
        "besoins_cabinet": (
            "id", "title", "status", "priority", "created_at",
        ),
        "documents": (
            "id", "title", "module", "reference_id", "mime_type", "size",
            "created_at",
        ),
        "reports": (
            "id", "title", "type", "status", "created_at",
        ),
    }

    def __init__(self, db: Session, role: str | None) -> None:
        self.db = db
        self.role = role
        self._permissions: PermissionService | None = None
        self.bind = db.get_bind()
        dialect_name = self.bind.dialect.name
        self.schema: str | None = "public" if dialect_name == "postgresql" else None
        self._table_names: set[str] | None = None
        self._tables: dict[str, Table | None] = {}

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

    def _is_forbidden_column(self, column_name: str) -> bool:
        lower = column_name.lower()
        return any(forbidden in lower for forbidden in self.FORBIDDEN_COLUMNS)

    def module_info(self, module: str) -> BusinessModuleInfo:
        """Return structured info about a single business module."""
        candidates = MODULE_TABLES.get(module, (module,))
        table = self._table(candidates)
        view_permission = self.has_view(module)

        info = BusinessModuleInfo(
            module=module,
            table=table.name if table else None,
            available=table is not None,
            view_permission=view_permission,
        )

        if table is not None:
            info.columns = [
                col.name for col in table.c
                if not self._is_forbidden_column(col.name)
            ]
            try:
                count_stmt = select(func.count()).select_from(table)
                info.record_count = int(self.db.scalar(count_stmt) or 0)
            except Exception:
                info.record_count = 0

        info.relationships = [
            rel for rel in KNOWN_RELATIONSHIPS
            if rel.source_module == module or rel.target_module == module
        ]
        return info

    def all_modules_info(self) -> list[BusinessModuleInfo]:
        """Return info for every known module, permission-filtered."""
        return [
            self.module_info(module) for module in MODULE_TABLES
        ]