"""File storage API routes — upload, download, list, delete files."""

from __future__ import annotations

import os
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, UploadFile, status
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.core.config import settings
from app.database import get_db
from app.models.auth import Profile
from app.permissions.dossier import dossier_document_module
from app.permissions.enforcer import (
    PermissionService,
    can_access_record,
    get_current_profile,
)
from app.schemas.files import (
    FileDeleteResponse,
    FileListResponse,
    FileUploadResponse,
)
from app.services.file_service import FileService, _is_within_storage_root

router = APIRouter(prefix="/files", tags=["files"])

BUCKET_MODULES = {
    "working-papers": "besoins_cabinet",
    "working-documents": "besoins_cabinet",
    "leave_documents": "conges",
    "cabinet-resources": "ressources_internes",
}


def _file_module(bucket: str, path: str = "") -> str | None:
    if bucket != "documents":
        return BUCKET_MODULES.get(bucket)

    folder = path.replace("\\", "/").split("/", 1)[0]
    if folder == "dossiers":
        return "collaborateur_documents"
    if folder == "collaborateurs":
        return "collaborateur_profiles"
    return None


def _check_file_access(
    profile: Profile,
    db: Session,
    bucket: str,
    path: str,
    action: str,
) -> None:
    normalized_path = path.replace("\\", "/")
    if bucket == "documents" and normalized_path.startswith("dossiers/"):
        permissions = PermissionService(db)
        if not any(
            permissions.has(profile.role, module, action)
            for module in ("collaborateur_documents", "collaborateur_hr")
        ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Permission insuffisante",
            )

        from app.api.v1.db_tables import _table_for

        table = _table_for("dossier_collaborateur", db.get_bind())
        row = db.execute(
            table.select()
            .with_only_columns(table.c.collaborateur_id, table.c.item_key)
            .where(table.c.document_url == normalized_path)
            .limit(1)
        ).first()
        if not row:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="File not found",
            )

        collaborator_id, item_key = row
        module = dossier_document_module(item_key)
        if not can_access_record(
            profile.role,
            module,
            action,
            record_owner_id=str(collaborator_id),
            current_user_id=str(profile.id),
            perms=permissions,
        ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Permission insuffisante",
            )
        return

    module = _file_module(bucket, path)
    if module is None:
        if profile.role != "super_admin":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Permission insuffisante",
            )
        return

    from app.api.v1.db_tables import _table_for

    if bucket != "documents" or not normalized_path.startswith("collaborateurs/"):
        permissions = PermissionService(db)
        if not permissions.has(profile.role, module, action):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Permission insuffisante",
            )
        return

    table = _table_for("collaborateurs", db.get_bind())
    row = db.execute(
        table.select()
        .with_only_columns(table.c.id)
        .where(table.c.photo_url == normalized_path)
        .limit(1)
    ).first()
    if not row:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="File not found")

    collaborator_id = str(row[0])
    permissions = PermissionService(db)
    if not can_access_record(
        profile.role,
        module,
        action,
        record_owner_id=collaborator_id,
        current_user_id=profile.id,
        perms=permissions,
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Permission insuffisante",
        )


def _check_dossier_upload_access(
    profile: Profile,
    db: Session,
    collaborator_id: str | None,
    item_key: str | None,
) -> None:
    if not collaborator_id or not item_key:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Collaborator and dossier item are required for dossier uploads.",
        )

    from app.api.v1.db_tables import _table_for

    collaborator_table = _table_for("collaborateurs", db.get_bind())
    if not db.execute(
        collaborator_table.select()
        .with_only_columns(collaborator_table.c.id)
        .where(collaborator_table.c.id == collaborator_id)
        .limit(1)
    ).first():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Collaborator not found")

    dossier_table = _table_for("dossier_collaborateur", db.get_bind())
    existing_paths = db.execute(
        dossier_table.select()
        .with_only_columns(dossier_table.c.document_url)
        .where(
            dossier_table.c.collaborateur_id == collaborator_id,
            dossier_table.c.item_key == item_key,
        )
    ).scalars().all()
    action = "edit" if any(existing_paths) else "create"
    module = dossier_document_module(item_key)
    permissions = PermissionService(db)
    if not can_access_record(
        profile.role,
        module,
        action,
        record_owner_id=collaborator_id,
        current_user_id=str(profile.id),
        perms=permissions,
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Permission insuffisante",
        )


@router.post("/upload", response_model=FileUploadResponse, status_code=status.HTTP_201_CREATED)
def upload_file(
    profile: Annotated[Profile, Depends(get_current_profile)],
    db: Annotated[Session, Depends(get_db)],
    file: UploadFile,
    bucket: str = Query("documents", max_length=100),
    folder: str = Query("general", max_length=100),
    collaborateur_id: Annotated[str | None, Query(max_length=100)] = None,
    item_key: Annotated[str | None, Query(max_length=100)] = None,
):
    if bucket == "documents" and folder == "dossiers":
        _check_dossier_upload_access(profile, db, collaborateur_id, item_key)
    else:
        _check_file_access(profile, db, bucket, folder, "create")
    return FileService(db).upload(
        file=file,
        bucket=bucket,
        folder=folder,
        uploaded_by=profile.id,
    )


@router.get("", response_model=FileListResponse)
def list_files(
    profile: Annotated[Profile, Depends(get_current_profile)],
    db: Annotated[Session, Depends(get_db)],
    bucket: Annotated[str | None, Query(max_length=100)] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    if bucket is None:
        if profile.role != "super_admin":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="La liste globale des fichiers est réservée aux administrateurs.",
            )
    else:
        _check_file_access(profile, db, bucket, "", "view")
    return FileService(db).list_files(bucket=bucket, limit=limit, offset=offset)


@router.get("/download")
def download_by_path(
    profile: Annotated[Profile, Depends(get_current_profile)],
    path: Annotated[str, Query(max_length=1024)],
    db: Annotated[Session, Depends(get_db)],
    bucket: Annotated[str, Query(max_length=100)] = "documents",
):
    """Serve a stored file by its bucket-relative path.

    The frontend stores storage paths (e.g. ``dossiers/<uuid>_cv_lm.pdf``) in
    tables like ``dossier_collaborateur.document_url`` and links to this
    endpoint. Resolution is confined to the configured storage root to prevent
    path traversal.
    """
    _check_file_access(profile, db, bucket, path, "view")
    metadata = FileService(db).get_file_by_path(bucket, path)
    if not metadata:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="File not found")

    candidates = [
        os.path.join(settings.storage_local_dir, bucket, path),
        os.path.join(settings.storage_local_dir, path),
    ]
    for candidate in candidates:
        full_path = os.path.realpath(candidate)
        if _is_within_storage_root(full_path) and os.path.isfile(full_path):
            return FileResponse(
                path=full_path,
                filename=os.path.basename(full_path),
                media_type="application/octet-stream",
            )
    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="File not found")


@router.get("/{file_id}/download")
def download_file(
    file_id: str,
    profile: Annotated[Profile, Depends(get_current_profile)],
    db: Annotated[Session, Depends(get_db)],
    request: Request,
):
    result = FileService(db).get_file_path(file_id)
    if not result:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="File not found")
    row, full_path = result
    _check_file_access(profile, db, row.bucket, row.storage_path, "view")
    return FileResponse(
        path=full_path,
        filename=row.original_name,
        media_type=row.mime_type or "application/octet-stream",
        headers={"X-File-Id": str(row.id)},
    )


@router.delete("/{file_id}", response_model=FileDeleteResponse)
def delete_file(
    file_id: str,
    profile: Annotated[Profile, Depends(get_current_profile)],
    db: Annotated[Session, Depends(get_db)],
):
    row = FileService(db).get_file(file_id)
    if not row:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="File not found")
    _check_file_access(profile, db, row.bucket, row.storage_path, "delete")
    return FileService(db).delete_file(file_id, current_user_id=profile.id)
