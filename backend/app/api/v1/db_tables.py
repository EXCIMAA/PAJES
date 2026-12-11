"""Generic table CRUD endpoints using SQLAlchemy table reflection.

Provides GET/POST/PUT/DELETE access to any table in the public schema,
with permission enforcement based on READ_MODULE_MAP.
Intended to replace direct Supabase table access from the frontend.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import delete, insert, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core import utcnow
from app.database import get_db
from app.models.auth import Profile
from app.permissions.dossier import dossier_document_module
from app.permissions.enforcer import (
    PermissionService,
    can_access_record,
    get_current_profile,
)

router = APIRouter(prefix="/db/tables", tags=["db-tables"])

# Table -> module mapping for permission checks.
READ_MODULE_MAP: dict[str, str] = {
    "cabinet_resources": "ressources_internes",
    "caisse": "caisse",
    "dossier_collaborateur": "collaborateur_documents",
    "weekly_missions": "missions",
    "findings": "findings",
    "leave_requests": "conges",
    "collaborateurs_cabinet": "manuel",
    "competences_evaluations": "manuel",
    "documents_client": "manuel",
    "doc_interne": "manuel",
    "doc_technique": "manuel",
    "archivage": "manuel",
    "intervenants": "manuel",
    "missions": "missions",
    "time_entries": "manuel",
    "lab_questionnaire": "manuel",
    "repartition_parametres": "manuel",
    "repartition_lignes": "manuel",
    "echeances": "manuel",
    "lettres_mission": "manuel",
    "review_notes": "review_notes",
    "working_papers": "besoins_cabinet",
    "team_members": "collaborateurs",
    "fixed_assets": "immobilisations",
    "stock_items": "stock",
    "inventory_items": "stock",
    "stock_movements": "stock",
    "expense_reports": "notes_de_frais",
    "role_permissions": "users",
    "missions_cac": "missions",
    "missions_cac_intervenants": "missions",
    "audit_tasks": "missions",
    "audit_mission_assignments": "missions",
    "expense_lines": "notes_de_frais",
    "working_documents": "besoins_cabinet",
    "grille_honoraires": "missions",
    "depreciation_schedules": "immobilisations",
    "scores": "collaborateurs",
    "interventions": "manuel",
    "clients": "clients",
    "fournisseurs": "fournisseurs",
    "invoices": "factures",
    "invoice_lines": "factures",
    "notifications": "notifications",
    "profiles": "users",
    "engagements": "missions",
    "activity_log": "manuel",
    "audit_log": "manuel",
}

WRITE_ACTION_MODULE_MAP: dict[str, str] = dict(READ_MODULE_MAP)
REQUIRED_RECEIPT_COUNTERPARTY = "NGATCHA PATRICK"


def _check_permission(profile: Profile, db: Session, module: str, action: str) -> None:
    perms = PermissionService(db)
    if not perms.has(profile.role, module, action):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Permission insuffisante",
        )


def _check_dossier_access(
    profile: Profile,
    db: Session,
    action: str,
    item_key: str | None,
    collaborator_id: str | None,
) -> None:
    module = dossier_document_module(item_key)
    permissions = PermissionService(db)
    if not can_access_record(
        profile.role,
        module,
        action,
        record_owner_id=str(collaborator_id) if collaborator_id else None,
        current_user_id=str(profile.id),
        perms=permissions,
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Permission insuffisante",
        )


def _table_for(name: str, bind) -> Any:
    from app.database import reflect_table

    schema = "public" if bind.dialect.name == "postgresql" else None
    try:
        return reflect_table(bind, name, schema)
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Database table '{name}' is unavailable.",
        ) from exc


def _row_to_dict(row: Any) -> dict[str, Any]:
    record = dict(row._mapping)
    for key, value in list(record.items()):
        if hasattr(value, "hex"):
            record[key] = str(value)
        elif hasattr(value, "isoformat"):
            record[key] = value.isoformat()
    return record


def _apply_caisse_receipt_rule(table_name: str, values: dict[str, Any]) -> None:
    if table_name == "caisse" and values.get("type") == "APPROVISIONNEMENT":
        values["recu_de"] = REQUIRED_RECEIPT_COUNTERPARTY


def _guard_caisse_update(
    table_name: str,
    table: Any,
    row_id: str,
    body: dict[str, Any],
    db: Session,
) -> None:
    if table_name != "caisse":
        return

    row = db.execute(
        select(table.c.type, table.c.recu_de).where(table.c.id == row_id)
    ).first()
    if not row:
        return

    existing = row._mapping
    requested_type = body.get("type", existing["type"])
    if requested_type != existing["type"] or (
        "recu_de" in body and body["recu_de"] != existing["recu_de"]
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "Le type et le tiers des pièces de caisse existantes "
                "ne peuvent pas être modifiés."
            ),
        )


@router.get("/{table_name}")
def list_table_rows(
    table_name: str,
    profile: Annotated[Profile, Depends(get_current_profile)],
    db: Annotated[Session, Depends(get_db)],
    limit: Annotated[int, Query(ge=1, le=1000)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
    order_by: Annotated[str | None, Query()] = None,
    order_asc: Annotated[bool, Query()] = True,
):
    bind = db.get_bind()
    table = _table_for(table_name, bind)
    if table_name != "dossier_collaborateur":
        module = READ_MODULE_MAP.get(table_name, table_name)
        _check_permission(profile, db, module, "view")

    stmt = select(table)
    if order_by and order_by in table.c:
        col = table.c[order_by]
        stmt = stmt.order_by(col.asc() if order_asc else col.desc())
    stmt = stmt.offset(offset).limit(limit)
    rows = db.execute(stmt).all()
    if table_name == "dossier_collaborateur":
        permissions = PermissionService(db)
        if not any(
            permissions.has(profile.role, module, "view")
            for module in ("collaborateur_documents", "collaborateur_hr")
        ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Permission insuffisante",
            )
        rows = [
            row
            for row in rows
            if can_access_record(
                profile.role,
                dossier_document_module(row._mapping.get("item_key")),
                "view",
                record_owner_id=str(row._mapping.get("collaborateur_id") or ""),
                current_user_id=str(profile.id),
                perms=permissions,
            )
        ]
    return [_row_to_dict(r) for r in rows]


@router.get("/{table_name}/{row_id}")
def get_table_row(
    table_name: str,
    row_id: str,
    profile: Annotated[Profile, Depends(get_current_profile)],
    db: Annotated[Session, Depends(get_db)],
):
    bind = db.get_bind()
    table = _table_for(table_name, bind)
    if table_name != "dossier_collaborateur":
        module = READ_MODULE_MAP.get(table_name, table_name)
        _check_permission(profile, db, module, "view")

    id_col = table.c.get("id")
    if id_col is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Table '{table_name}' has no 'id' column.",
        )
    stmt = select(table).where(id_col == row_id)
    row = db.execute(stmt).first()
    if not row:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Row not found")
    if table_name == "dossier_collaborateur":
        _check_dossier_access(
            profile,
            db,
            "view",
            row._mapping.get("item_key"),
            row._mapping.get("collaborateur_id"),
        )
    return _row_to_dict(row)


@router.post("/{table_name}/upsert", status_code=status.HTTP_201_CREATED)
def upsert_table_row(
    table_name: str,
    body: dict[str, Any],
    profile: Annotated[Profile, Depends(get_current_profile)],
    db: Annotated[Session, Depends(get_db)],
):
    bind = db.get_bind()
    table = _table_for(table_name, bind)

    id_col = table.c.get("id")
    values = {k: v for k, v in body.items() if k in table.c and k != "id"}

    if id_col is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Table '{table_name}' has no 'id' column.",
        )

    if table_name != "dossier_collaborateur":
        module = WRITE_ACTION_MODULE_MAP.get(table_name, table_name)
        _check_permission(profile, db, module, "create")

    id_value = body.get("id") or str(__import__("uuid").uuid4())
    if table_name == "caisse" and db.execute(
        select(id_col).where(id_col == id_value)
    ).first():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Une pièce de caisse existante ne peut pas être remplacée par upsert.",
        )

    _apply_caisse_receipt_rule(table_name, values)
    values["id"] = id_value
    if table_name == "dossier_collaborateur":
        existing = db.execute(select(table).where(id_col == id_value)).first()
        if existing:
            old = existing._mapping
            if str(old.get("collaborateur_id")) != str(values.get("collaborateur_id")):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Permission insuffisante",
                )
            _check_dossier_access(
                profile,
                db,
                "edit",
                old.get("item_key"),
                old.get("collaborateur_id"),
            )
            _check_dossier_access(
                profile,
                db,
                "edit",
                values.get("item_key"),
                values.get("collaborateur_id"),
            )
        else:
            _check_dossier_access(
                profile,
                db,
                "create",
                values.get("item_key"),
                values.get("collaborateur_id"),
            )

    try:
        result = db.execute(
            insert(table)
            .values(**values)
            .on_conflict_do_update(
                index_elements=[id_col],
                set_={k: v for k, v in values.items() if k != "id"},
            )
            .returning(table)
        ).first()
        db.commit()
    except SQLAlchemyError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Could not upsert into '{table_name}'.",
        ) from exc
    if not result:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Upsert returned no data.",
        )
    return _row_to_dict(result)


@router.post("/{table_name}", status_code=status.HTTP_201_CREATED)
def create_table_row(
    table_name: str,
    body: dict[str, Any],
    profile: Annotated[Profile, Depends(get_current_profile)],
    db: Annotated[Session, Depends(get_db)],
):
    bind = db.get_bind()
    table = _table_for(table_name, bind)

    values = {k: v for k, v in body.items() if k in table.c}
    if table_name != "dossier_collaborateur":
        module = WRITE_ACTION_MODULE_MAP.get(table_name, table_name)
        _check_permission(profile, db, module, "create")
    else:
        _check_dossier_access(
            profile,
            db,
            "create",
            values.get("item_key"),
            values.get("collaborateur_id"),
        )
    _apply_caisse_receipt_rule(table_name, values)
    if "id" in table.c and "id" not in values:
        import uuid

        values["id"] = str(uuid.uuid4())

    try:
        result = db.execute(insert(table).values(**values).returning(table)).first()
        db.commit()
    except SQLAlchemyError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Could not insert into '{table_name}'.",
        ) from exc
    if not result:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Insert returned no data.",
        )
    return _row_to_dict(result)


@router.put("/{table_name}/{row_id}")
def update_table_row(
    table_name: str,
    row_id: str,
    body: dict[str, Any],
    profile: Annotated[Profile, Depends(get_current_profile)],
    db: Annotated[Session, Depends(get_db)],
):
    bind = db.get_bind()
    table = _table_for(table_name, bind)
    id_col = table.c.get("id")
    if id_col is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Table '{table_name}' has no 'id' column.",
        )

    values = {k: v for k, v in body.items() if k in table.c and k != "id"}
    if table_name != "dossier_collaborateur":
        module = WRITE_ACTION_MODULE_MAP.get(table_name, table_name)
        _check_permission(profile, db, module, "edit")
    else:
        existing = db.execute(select(table).where(id_col == row_id)).first()
        if not existing:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Row not found")
        old = existing._mapping
        if "collaborateur_id" in values and str(values["collaborateur_id"]) != str(
            old.get("collaborateur_id")
        ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Permission insuffisante",
            )
        _check_dossier_access(
            profile,
            db,
            "edit",
            old.get("item_key"),
            old.get("collaborateur_id"),
        )
        if values.get("item_key", old.get("item_key")) != old.get("item_key"):
            _check_dossier_access(
                profile,
                db,
                "edit",
                values.get("item_key"),
                old.get("collaborateur_id"),
            )
    _guard_caisse_update(table_name, table, row_id, body, db)
    if "updated_at" in table.c:
        values["updated_at"] = utcnow()

    try:
        result = (
            db.execute(update(table).where(id_col == row_id).values(**values).returning(table))
            .first()
        )
        db.commit()
    except SQLAlchemyError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Could not update '{table_name}'.",
        ) from exc
    if not result:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Row not found")
    return _row_to_dict(result)


@router.delete("/{table_name}/{row_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_table_row(
    table_name: str,
    row_id: str,
    profile: Annotated[Profile, Depends(get_current_profile)],
    db: Annotated[Session, Depends(get_db)],
):
    bind = db.get_bind()
    table = _table_for(table_name, bind)
    id_col = table.c.get("id")
    if id_col is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Table '{table_name}' has no 'id' column.",
        )

    if table_name != "dossier_collaborateur":
        module = WRITE_ACTION_MODULE_MAP.get(table_name, table_name)
        _check_permission(profile, db, module, "delete")
    else:
        existing = db.execute(select(table).where(id_col == row_id)).first()
        if not existing:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Row not found")
        row = existing._mapping
        _check_dossier_access(
            profile,
            db,
            "delete",
            row.get("item_key"),
            row.get("collaborateur_id"),
        )

    if table_name == "fixed_assets":
        status_col = table.c.get("status")
        if status_col is None:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Fixed assets do not support archival.",
            )
        existing = db.execute(
            select(status_col).where(id_col == row_id)
        ).first()
        if not existing:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Row not found")
        current_status = str(existing[0] or "Draft")
        if not current_status.startswith("Archived_") and current_status != "Archived":
            values = {"status": f"Archived_{current_status}"}
            if "updated_at" in table.c:
                values["updated_at"] = utcnow()
            try:
                db.execute(update(table).where(id_col == row_id).values(**values))
                db.commit()
            except SQLAlchemyError as exc:
                db.rollback()
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Could not archive fixed asset.",
                ) from exc
        return None

    try:
        result = db.execute(delete(table).where(id_col == row_id))
        db.commit()
    except SQLAlchemyError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Could not delete from '{table_name}'.",
        ) from exc
    if result.rowcount == 0:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Row not found")
