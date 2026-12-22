"""Permission-checked, read-only context retrieval for AI chat."""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    DateTime,
    MetaData,
    String,
    Table,
    case,
    cast,
    func,
    inspect,
    or_,
    select,
)
from sqlalchemy.orm import Session

from app.permissions.enforcer import PermissionService
from app.services.bi_service import BusinessIntelligenceService
from app.services.business_analytics import BusinessAnalyticsService

MAX_RECORDS_PER_DOMAIN = 5
MAX_CONTEXT_CHARS = 12_000
MAX_FIELD_CHARS = 240


@dataclass(frozen=True)
class ReadSource:
    label: str
    module: str
    tables: tuple[str, ...]
    fields: tuple[str, ...]
    search_fields: tuple[str, ...]
    date_fields: tuple[str, ...]
    amount_fields: tuple[str, ...] = ()


@dataclass(frozen=True)
class RelatedSource:
    table: str
    parent_id: str
    search_fields: tuple[str, ...]
    fields: tuple[str, ...]
    context_key: str


SOURCES: dict[str, ReadSource] = {
    "clients": ReadSource(
        label="clients",
        module="clients",
        tables=("clients",),
        fields=(
            "client_code",
            "name",
            "industry",
            "country",
            "nature",
            "status",
            "created_at",
        ),
        search_fields=("client_code", "name", "industry", "country", "status"),
        date_fields=("created_at",),
    ),
    "collaborators": ReadSource(
        label="collaborateurs",
        module="collaborateurs",
        tables=("collaborateurs",),
        fields=(
            "nom",
            "prenom",
            "fonction",
            "pays",
            "bureau",
            "date_embauche",
            "date_depart",
            "archived",
        ),
        search_fields=("nom", "prenom", "fonction", "pays", "bureau"),
        date_fields=("date_embauche", "created_at"),
    ),
    "expenses": ReadSource(
        label="notes de frais",
        module="notes_frais",
        tables=("expense_reports",),
        fields=(
            "reference",
            "collaborateur_name",
            "mission_id",
            "client_id",
            "date_debut",
            "date_fin",
            "mois",
            "status",
            "total_ht",
            "total_tva",
            "total_ttc",
            "net_a_payer",
            "created_at",
        ),
        search_fields=("reference", "collaborateur_name", "mission_id", "client_id", "status"),
        date_fields=("date_debut", "date_fin", "created_at"),
    ),
    "invoices": ReadSource(
        label="factures",
        module="factures",
        tables=("invoices",),
        fields=(
            "invoice_number",
            "ref_pf",
            "client_id",
            "date_emission",
            "currency",
            "invoice_type",
            "total_ht",
            "total_tva",
            "total_ttc",
            "total_general",
            "status",
            "archived",
        ),
        search_fields=("invoice_number", "ref_pf", "client_id", "status", "country"),
        date_fields=("date_emission", "created_at"),
        amount_fields=("total_general", "total_ttc", "total_ht"),
    ),
    "fixed_assets": ReadSource(
        label="immobilisations",
        module="immobilisations",
        tables=("fixed_assets",),
        fields=(
            "asset_code",
            "asset_name",
            "category",
            "nature",
            "purchase_value",
            "acquisition_date",
            "useful_life_years",
            "depreciation_rate",
            "status",
            "family",
            "location",
            "residual_value",
            "currency",
            "amortization_method",
        ),
        search_fields=("asset_code", "asset_name", "category", "nature", "status", "location"),
        date_fields=("acquisition_date", "created_at"),
        amount_fields=("purchase_value",),
    ),
    "cash": ReadSource(
        label="caisse",
        module="caisse",
        tables=("caisse",),
        fields=(
            "type",
            "destinataire",
            "recu_de",
            "somme",
            "motif",
            "lieu",
            "date_piece",
        ),
        search_fields=("type", "destinataire", "recu_de", "motif", "lieu"),
        date_fields=("date_piece", "created_at"),
    ),
    "missions": ReadSource(
        label="missions",
        module="missions",
        tables=("weekly_missions", "missions"),
        fields=(
            "code", "reference", "subject", "title", "client_id",
            "status", "progress", "start_date", "end_date", "created_at",
        ),
        search_fields=("code", "reference", "subject", "title", "client_id", "status"),
        date_fields=("start_date", "end_date", "created_at"),
    ),
    "stock": ReadSource(
        label="stock",
        module="stock",
        tables=("stock", "stock_items", "inventory_items"),
        fields=(
            "sku", "code", "name", "category", "quantity", "unit_price",
            "remaining_value", "supplier_id", "location", "status",
        ),
        search_fields=("sku", "code", "name", "category", "supplier_id", "location"),
        date_fields=("created_at",),
        amount_fields=("remaining_value", "unit_price"),
    ),
    "suppliers": ReadSource(
        label="fournisseurs",
        module="fournisseurs",
        tables=("fournisseurs", "suppliers"),
        fields=("code", "name", "category", "status", "country", "created_at"),
        search_fields=("code", "name", "category", "status", "country"),
        date_fields=("created_at",),
    ),
    "purchases": ReadSource(
        label="achats",
        module="fournisseurs",
        tables=("achats", "purchases", "approvisionnements"),
        fields=("reference", "supplier_id", "date", "amount", "status", "created_at"),
        search_fields=("reference", "supplier_id", "status"),
        date_fields=("date", "created_at"),
        amount_fields=("amount",),
    ),
    "leave": ReadSource(
        label="congés",
        module="conges",
        tables=("leave_requests", "conges"),
        fields=(
            "employee_id", "start_date", "end_date", "status",
            "manager_approval", "hr_approval", "created_at",
        ),
        search_fields=("employee_id", "status"),
        date_fields=("start_date", "end_date", "created_at"),
    ),
}

RELATED_SOURCES: dict[str, RelatedSource] = {
    "expenses": RelatedSource(
        table="expense_lines",
        parent_id="expense_report_id",
        search_fields=("designation", "category"),
        fields=(
            "date",
            "designation",
            "quantite",
            "devise",
            "montant_ht",
            "tva",
            "category",
            "p_net_ht",
        ),
        context_key="line_items",
    ),
    "invoices": RelatedSource(
        table="invoice_lines",
        parent_id="invoice_id",
        search_fields=("section", "designation", "comments"),
        fields=("section", "designation", "unite", "taux", "montant", "comments"),
        context_key="line_items",
    ),
    "fixed_assets": RelatedSource(
        table="depreciation_schedules",
        parent_id="asset_id",
        search_fields=("period",),
        fields=(
            "period",
            "amount",
            "cumulative_depreciation",
            "net_book_value",
            "is_processed",
        ),
        context_key="depreciation_schedule",
    ),
}

DOMAIN_KEYWORDS: dict[str, tuple[str, ...]] = {
    "cross_module": (
        "company overview", "vue d'ensemble", "bilan financier",
        "cross-module", "cross module", "all modules", "tous les modules",
    ),
    "clients": ("client", "clients", "customer", "customers"),
    "collaborators": (
        "collaborateur",
        "collaborateurs",
        "collaborator",
        "collaborators",
        "employee",
        "employees",
        "staff",
    ),
    "expenses": (
        "note de frais",
        "notes de frais",
        "expense",
        "expenses",
        "depense",
        "depenses",
        "frais",
    ),
    "invoices": ("facture", "factures", "invoice", "invoices", "billing"),
    "fixed_assets": (
        "immo",
        "immobilisation",
        "immobilisations",
        "fixed asset",
        "fixed assets",
        "asset",
        "assets",
        "amortissement",
        "depreciation",
    ),
    "profitability": (
        "rentabilite",
        "rentable",
        "profitabilite",
        "profitability",
        "profit",
        "marge",
        "revenu",
        "revenue",
        "chiffre d'affaires",
        "financial performance",
    ),
    "cash": ("caisse", "cash", "tresorerie", "liquidite", "liquidites"),
    "missions": (
        "mission", "missions", "engagement", "engagements",
        "weekly mission", "mission hebdomadaire",
    ),
    "stock": ("stock", "inventory", "inventaire", "reorder", "rupture"),
    "suppliers": ("supplier", "suppliers", "fournisseur", "fournisseurs"),
    "purchases": (
        "purchase", "purchases", "achat", "achats",
        "approvisionnement", "approvisionnements", "procurement",
    ),
    "leave": (
        "leave", "leave request", "conge", "conges", "absence",
    ),
}

STOP_WORDS = {
    "about", "all", "and", "are", "can", "could", "data", "details", "do", "for",
    "from", "give", "have", "help", "how", "info", "information", "is", "me", "of",
    "on", "our", "please", "show", "tell", "the", "their", "these", "this", "to",
    "what", "which", "who", "with", "your", "au", "aux", "avec", "combien", "dans",
    "count", "des", "du", "elle", "elles", "est", "et", "many", "number",
    "total", "il", "ils", "la", "le", "les",
    "mon", "nos", "notre", "pour", "sur", "une", "un", "vous", "vos",
    "client", "clients", "customer", "customers", "collaborateur", "collaborateurs",
    "collaborator", "collaborators", "employee", "employees", "staff", "note", "notes",
    "expense", "expenses", "depense", "depenses", "frais", "facture", "factures",
    "invoice", "invoices", "billing", "immo", "immobilisation", "immobilisations",
    "asset", "assets", "rentabilite", "profitabilite", "profitability", "profit",
    "marge", "revenu", "revenue", "caisse", "cash", "tresorerie", "liquidite",
    "liquidites",
}

LIST_INTENT = {
    "all", "details", "find", "list", "latest", "last", "recent", "show", "who",
    "which", "affiche", "afficher", "dernier", "derniers", "derniere", "dernieres",
    "donne", "donner", "liste", "lister", "montre", "montrer", "trouve", "trouver",
}


def _normalize(value: str) -> str:
    return (
        unicodedata.normalize("NFKD", value)
        .encode("ascii", "ignore")
        .decode("ascii")
        .lower()
    )


def _requested_domains(query: str) -> list[str]:
    normalized = _normalize(query)
    return [
        domain
        for domain, keywords in DOMAIN_KEYWORDS.items()
        if any(keyword in normalized for keyword in keywords)
    ]


def _search_terms(query: str) -> list[str]:
    normalized = _normalize(query)
    terms: list[str] = []
    for token in re.findall(r"[a-z0-9][a-z0-9_-]{2,}", normalized):
        if token in STOP_WORDS or re.fullmatch(r"(?:19|20)\d{2}", token):
            continue
        if token not in terms:
            terms.append(token)
        if len(terms) == 8:
            break
    return terms


def _requested_year(query: str) -> int | None:
    match = re.search(r"\b((?:19|20)\d{2})\b", query)
    return int(match.group(1)) if match else None


def _record_value(value: Any) -> Any:
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, str):
        return value[:MAX_FIELD_CHARS]
    return value


class AIReadContextService:
    """Fetches only allowlisted columns after verifying module view permission."""

    def __init__(self, db: Session, role: str | None) -> None:
        self.db = db
        self.role = role
        self._permissions: PermissionService | None = None
        self.bind = db.get_bind()
        self.schema: str | None = (
            "public" if self.bind.dialect.name == "postgresql" else None
        )
        self.table_names: set[str] | None = None
        self._tables: dict[str, Table | None] = {}

    def build_context(self, query: str) -> str | None:
        domains = _requested_domains(query)
        if not domains:
            return None

        terms = _search_terms(query)
        year = _requested_year(query)
        normalized = _normalize(query)
        list_request = bool(set(re.findall(r"[a-z0-9]+", normalized)) & LIST_INTENT)
        sections = []

        for domain in domains:
            if domain == "cross_module":
                sections.append(
                    {
                        "domain": "cross-module overview",
                        "available": True,
                        "server_side_summary": (
                            BusinessAnalyticsService(
                                self.db, self.role
                            ).cross_module_summary()
                        ),
                    }
                )
                continue
            if domain == "profitability":
                sections.append(self._profitability_context(year))
                continue

            source = SOURCES[domain]
            if not self._has_view(source.module):
                sections.append(
                    {
                        "domain": source.label,
                        "available": False,
                        "reason": "The signed-in user does not have view permission.",
                    }
                )
                continue
            sections.append(
                self._source_context(domain, source, terms, year, list_request)
            )

        serialized = json.dumps(sections, ensure_ascii=False, default=str)
        for section in reversed(sections):
            while len(serialized) > MAX_CONTEXT_CHARS and section.get("matching_records"):
                section["matching_records"].pop()
                serialized = json.dumps(sections, ensure_ascii=False, default=str)
        for section in reversed(sections):
            while len(serialized) > MAX_CONTEXT_CHARS and section.get("records_by_status"):
                section["records_by_status"].pop()
                serialized = json.dumps(sections, ensure_ascii=False, default=str)
            while len(serialized) > MAX_CONTEXT_CHARS and section.get("amount_by_currency"):
                section["amount_by_currency"].pop()
                serialized = json.dumps(sections, ensure_ascii=False, default=str)
        if len(serialized) > MAX_CONTEXT_CHARS:
            serialized = json.dumps(
                [
                    {
                        "domain": "requested PAJES data",
                        "available": False,
                        "reason": (
                            "The authorized data summary exceeds the context-size limit; "
                            "no records were sent."
                        ),
                    }
                ],
                ensure_ascii=False,
            )
        return serialized

    def _table(self, candidates: tuple[str, ...]) -> Table | None:
        table_names = self.table_names
        if table_names is None:
            table_names = set(
                inspect(self.bind).get_table_names(schema=self.schema)
            )
            self.table_names = table_names
        table_name = next((name for name in candidates if name in table_names), None)
        if table_name is None:
            return None
        if table_name not in self._tables:
            self._tables[table_name] = Table(
                table_name,
                MetaData(),
                schema=self.schema,
                autoload_with=self.bind,
            )
        return self._tables[table_name]

    def _has_view(self, module: str) -> bool:
        if self._permissions is None:
            self._permissions = PermissionService(self.db)
        return self._permissions.has(self.role, module, "view")

    def _year_filter(self, table: Table, date_fields: tuple[str, ...], year: int):
        conditions = []
        for name in date_fields:
            if name not in table.c:
                continue
            column = table.c[name]
            start = date(year, 1, 1)
            end = date(year + 1, 1, 1)
            if isinstance(column.type, DateTime):
                start = datetime(year, 1, 1)
                end = datetime(year + 1, 1, 1)
            conditions.append((column >= start) & (column < end))
        return or_(*conditions) if conditions else None

    def _base_filters(
        self,
        table: Table,
        date_fields: tuple[str, ...],
        year: int | None,
    ) -> list[Any]:
        filters = []
        if year is not None:
            year_filter = self._year_filter(table, date_fields, year)
            if year_filter is not None:
                filters.append(year_filter)
        if "archived" in table.c:
            filters.append(or_(table.c.archived.is_(False), table.c.archived.is_(None)))
        return filters

    def _source_context(
        self,
        domain: str,
        source: ReadSource,
        terms: list[str],
        year: int | None,
        list_request: bool,
    ) -> dict[str, Any]:
        table = self._table(source.tables)
        if table is None:
            return {
                "domain": source.label,
                "available": False,
                "reason": "The configured data source is unavailable.",
            }

        base_filters = self._base_filters(table, source.date_fields, year)
        count_statement = select(func.count()).select_from(table)
        if base_filters:
            count_statement = count_statement.where(*base_filters)

        summary: dict[str, Any] = {
            "domain": source.label,
            "source": table.name,
            "available": True,
            "record_count": int(self.db.scalar(count_statement) or 0),
        }
        if domain == "expenses":
            summary["amount_note"] = (
                "Expense header totals and line totals are reported separately; "
                "currencies are included only when stored by the source."
            )
            summary["server_side_expense_analysis"] = (
                BusinessAnalyticsService(self.db, self.role).expense_report_analysis()
            )
        elif domain == "cash":
            summary["amount_note"] = (
                "The cash source does not store currency; amounts are not converted."
            )
        if year is not None:
            summary["year"] = year

        if "status" in table.c:
            status_statement = select(table.c.status, func.count()).select_from(table)
            if base_filters:
                status_statement = status_statement.where(*base_filters)
            status_rows = self.db.execute(
                status_statement.group_by(table.c.status).order_by(table.c.status).limit(20)
            ).all()
            summary["records_by_status"] = [
                {"status": _record_value(status), "count": int(count)}
                for status, count in status_rows
            ]

        amount = next(
            (table.c[name] for name in source.amount_fields if name in table.c),
            None,
        )
        if amount is not None and "currency" in table.c:
            amount_statement = select(
                table.c.currency,
                func.coalesce(func.sum(amount), 0),
            ).select_from(table)
            if base_filters:
                amount_statement = amount_statement.where(*base_filters)
            summary["amount_by_currency"] = [
                {
                    "currency": _record_value(currency),
                    "amount": _record_value(total),
                }
                for currency, total in self.db.execute(
                    amount_statement.group_by(table.c.currency).order_by(table.c.currency)
                ).all()
            ]

        if domain == "cash" and {"type", "somme"}.issubset(table.c.keys()):
            inflow = func.coalesce(
                func.sum(
                    case(
                        (func.upper(table.c.type) == "APPROVISIONNEMENT", table.c.somme),
                        else_=0,
                    )
                ),
                0,
            )
            outflow = func.coalesce(
                func.sum(
                    case(
                        (func.upper(table.c.type) == "DEPENSE", table.c.somme),
                        else_=0,
                    )
                ),
                0,
            )
            movement_statement = select(inflow, outflow).select_from(table)
            if base_filters:
                movement_statement = movement_statement.where(*base_filters)
            total_inflow, total_outflow = self.db.execute(movement_statement).one()
            summary["movement_summary"] = {
                "inflows": _record_value(total_inflow),
                "outflows": _record_value(total_outflow),
                "net": _record_value(total_inflow - total_outflow),
                "currency": "Not stored in the cash source.",
            }

        terms_filter = self._terms_filter(table, source.search_fields, terms)
        related_ids = self._related_parent_ids(domain, terms)
        record_filters = []
        if terms_filter is not None:
            record_filters.append(terms_filter)
        if related_ids and "id" in table.c:
            record_filters.append(table.c.id.in_(related_ids))
        search_filters = [*base_filters]
        if record_filters:
            search_filters.append(or_(*record_filters))
        should_read_records = bool(terms or year is not None or list_request)
        if not should_read_records:
            return summary

        columns = ([table.c.id] if "id" in table.c else []) + [
            table.c[name] for name in source.fields if name in table.c
        ]
        statement = select(*columns).select_from(table)
        if search_filters:
            statement = statement.where(*search_filters)
        date_column = next(
            (table.c[name] for name in source.date_fields if name in table.c),
            None,
        )
        if date_column is not None:
            statement = statement.order_by(date_column.desc())
        statement = statement.limit(MAX_RECORDS_PER_DOMAIN)
        rows = self.db.execute(statement).mappings().all()
        records = [
            {
                key: _record_value(value)
                for key, value in row.items()
                if key != "id" and value is not None
            }
            for row in rows
        ]
        if domain in RELATED_SOURCES and rows:
            related_records = self._related_records(domain, rows)
            for record, related in zip(records, related_records, strict=True):
                if related:
                    record[RELATED_SOURCES[domain].context_key] = related
        summary["matching_records"] = records
        if terms and not rows:
            summary["match_note"] = "No records matched the provided search terms."
        return summary

    def _related_parent_ids(self, domain: str, terms: list[str]) -> list[Any]:
        related = RELATED_SOURCES.get(domain)
        if not related or not terms:
            return []
        table = self._table((related.table,))
        if table is None or related.parent_id not in table.c:
            return []
        terms_filter = self._terms_filter(table, related.search_fields, terms)
        if terms_filter is None:
            return []
        statement = (
            select(table.c[related.parent_id])
            .where(terms_filter)
            .distinct()
            .limit(MAX_RECORDS_PER_DOMAIN * 4)
        )
        return [
            row[0]
            for row in self.db.execute(statement).all()
            if row[0] is not None
        ]

    def _related_records(self, domain: str, parent_rows: list[Any]) -> list[list[dict[str, Any]]]:
        related = RELATED_SOURCES[domain]
        table = self._table((related.table,))
        if table is None or related.parent_id not in table.c:
            return [[] for _ in parent_rows]

        parent_ids = [row["id"] for row in parent_rows if row.get("id") is not None]
        if not parent_ids:
            return [[] for _ in parent_rows]

        columns = [table.c[related.parent_id]] + [
            table.c[name] for name in related.fields if name in table.c
        ]
        statement = (
            select(*columns)
            .where(table.c[related.parent_id].in_(parent_ids))
        )
        order_name = next(
            (name for name in ("sort_order", "period", "date", "created_at") if name in table.c),
            None,
        )
        if order_name:
            order_column = table.c[order_name]
            statement = statement.order_by(
                order_column.asc() if order_name == "sort_order" else order_column.desc()
            )
        statement = statement.limit(MAX_RECORDS_PER_DOMAIN * MAX_RECORDS_PER_DOMAIN)
        rows = self.db.execute(statement).mappings().all()
        grouped: dict[Any, list[dict[str, Any]]] = {parent_id: [] for parent_id in parent_ids}
        for row in rows:
            parent_id = row[related.parent_id]
            if parent_id in grouped and len(grouped[parent_id]) < 3:
                grouped[parent_id].append(
                    {
                        key: _record_value(value)
                        for key, value in row.items()
                        if key != related.parent_id and value is not None
                    }
                )
        return [grouped.get(row.get("id"), []) for row in parent_rows]

    @staticmethod
    def _terms_filter(table: Table, search_fields: tuple[str, ...], terms: list[str]):
        available_columns = [
            table.c[name] for name in search_fields if name in table.c
        ]
        if not available_columns or not terms:
            return None

        term_conditions = []
        for term in terms:
            escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            pattern = f"%{escaped}%"
            term_conditions.append(
                or_(
                    *[
                        func.lower(cast(column, String)).like(pattern, escape="\\")
                        for column in available_columns
                    ]
                )
            )
        return or_(*term_conditions)

    def _profitability_context(self, year: int | None) -> dict[str, Any]:
        start_date = date(year, 1, 1) if year is not None else None
        end_date = date(year, 12, 31) if year is not None else None
        allowed_modules = {
            module
            for module in ("factures", "notes_frais")
            if self._has_view(module)
        }
        if not allowed_modules:
            return {
                "domain": "rentabilité",
                "available": False,
                "reason": "Invoice or expense view permission is required.",
            }
        financial = BusinessIntelligenceService(self.db).profitability_summary(
            start_date,
            end_date,
            allowed_modules=allowed_modules,
        )
        return {
            "domain": "rentabilité",
            "available": True,
            "year": year,
            "read_only": True,
            "metrics": financial.get("metrics", {}),
        }
