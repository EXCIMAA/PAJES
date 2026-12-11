from __future__ import annotations

import uuid
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import Column, ForeignKey, MetaData, String, Table, text
from sqlalchemy.orm import Session

from app.api.v1.files import _check_dossier_upload_access, _check_file_access
from app.core import utcnow
from app.core.config import settings
from app.core.security import create_opaque_token, hash_password, hash_token
from app.models.auth import AuthSession, Profile, RolePermission
from app.models.auth import UserCredential as User
from app.models.files import FileMetadata
from app.services.file_service import _validate_storage_location


def _workflow_tables(db: Session) -> None:
    metadata = MetaData()
    Table(
        "caisse",
        metadata,
        Column("id", String(36), primary_key=True),
        Column("type", String(40)),
        Column("recu_de", String(255)),
        Column("destinataire", String(255)),
        Column("somme", String(40)),
        Column("updated_at", String(40)),
    )
    Table(
        "fixed_assets",
        metadata,
        Column("id", String(36), primary_key=True),
        Column("status", String(40)),
        Column("updated_at", String(40)),
    )
    Table(
        "depreciation_schedules",
        metadata,
        Column("id", String(36), primary_key=True),
        Column(
            "asset_id",
            String(36),
            ForeignKey("fixed_assets.id", ondelete="CASCADE"),
        ),
    )
    metadata.create_all(db.get_bind())


def _authenticate(
    client: TestClient, db: Session, role: str = "super_admin"
) -> None:
    user_id = str(uuid.uuid4())
    email = f"{user_id}@test.local"
    user = User(
        id=user_id,
        email=email,
        password_hash=hash_password("Test1234!"),
        is_active=True,
    )
    profile = Profile(
        id=user_id,
        email=email,
        full_name="Test Admin",
        role=role,
    )
    user.profile = profile
    db.add_all([user, profile])
    db.commit()

    token = create_opaque_token()
    db.add(
        AuthSession(
            user_id=user_id,
            token_hash=hash_token(token),
            expires_at=utcnow() + timedelta(minutes=settings.auth_session_ttl_minutes),
        )
    )
    db.commit()
    client.cookies.set("pajes_session", token)
    csrf_token = client.cookies.get("pajes_csrf")
    assert csrf_token
    client.headers["X-CSRF-Token"] = csrf_token


def test_new_caisse_receipt_uses_required_counterparty(
    client: TestClient, test_db: Session
) -> None:
    _workflow_tables(test_db)
    _authenticate(client, test_db)

    response = client.post(
        "/api/v1/db/tables/caisse",
        json={
            "type": "APPROVISIONNEMENT",
            "recu_de": "Valeur fournie par le client",
            "somme": "12500",
        },
    )

    assert response.status_code == 201
    assert response.json()["recu_de"] == "NGATCHA PATRICK"


def test_caisse_update_preserves_existing_counterparty(
    client: TestClient, test_db: Session
) -> None:
    _workflow_tables(test_db)
    _authenticate(client, test_db)
    test_db.execute(
        text(
            "INSERT INTO caisse (id, type, recu_de, somme) "
            "VALUES ('legacy-piece', 'APPROVISIONNEMENT', 'Ancien tiers', '1000')"
        )
    )
    test_db.commit()

    update_amount = client.put(
        "/api/v1/db/tables/caisse/legacy-piece",
        json={"somme": "2000"},
    )
    change_counterparty = client.put(
        "/api/v1/db/tables/caisse/legacy-piece",
        json={"recu_de": "NGATCHA PATRICK"},
    )

    assert update_amount.status_code == 200
    assert update_amount.json()["recu_de"] == "Ancien tiers"
    assert change_counterparty.status_code == 409


def test_fixed_asset_delete_archives_without_removing_record(
    client: TestClient, test_db: Session
) -> None:
    _workflow_tables(test_db)
    _authenticate(client, test_db)
    test_db.execute(
        text("INSERT INTO fixed_assets (id, status) VALUES ('asset-1', 'Active')")
    )
    test_db.execute(
        text(
            "INSERT INTO depreciation_schedules (id, asset_id) "
            "VALUES ('schedule-1', 'asset-1')"
        )
    )
    test_db.commit()

    archived = client.delete("/api/v1/db/tables/fixed_assets/asset-1")
    row = test_db.execute(
        text("SELECT status FROM fixed_assets WHERE id = 'asset-1'")
    ).first()
    schedule = test_db.execute(
        text("SELECT id FROM depreciation_schedules WHERE id = 'schedule-1'")
    ).first()

    assert archived.status_code == 204
    assert row is not None
    assert row[0] == "Archived_Active"
    assert schedule is not None


@pytest.mark.parametrize(
    ("bucket", "folder"),
    [
        ("../outside", "documents"),
        ("documents", "../outside"),
        ("documents", r"safe\..\outside"),
        ("documents", "/absolute"),
    ],
)
def test_storage_location_rejects_path_traversal(
    bucket: str, folder: str
) -> None:
    with pytest.raises(HTTPException) as error:
        _validate_storage_location(bucket, folder)

    assert error.value.status_code == 400


def test_storage_location_accepts_nested_folder() -> None:
    _validate_storage_location("cabinet-resources", "resources/ADMINISTRATIVE")


def test_collaborator_file_access_checks_record_ownership(
    test_db: Session,
) -> None:
    metadata = MetaData()
    dossier_table = Table(
        "dossier_collaborateur",
        metadata,
        Column("id", String(36), primary_key=True),
        Column("collaborateur_id", String(36)),
        Column("item_key", String(100)),
        Column("document_url", String(255)),
    )
    metadata.create_all(test_db.get_bind())

    profile_id = str(uuid.uuid4())
    other_collaborator_id = str(uuid.uuid4())
    test_db.add(
        RolePermission(
            role="stagiaires",
            permissions={"collaborateur_documents": {"view": True}},
        )
    )
    test_db.execute(
        dossier_table.insert(),
        [
            {
                "id": "own-document",
                "collaborateur_id": profile_id,
                "item_key": "cv_lm",
                "document_url": "dossiers/own.pdf",
            },
            {
                "id": "other-document",
                "collaborateur_id": other_collaborator_id,
                "item_key": "cv_lm",
                "document_url": "dossiers/other.pdf",
            },
        ],
    )
    test_db.commit()
    profile = Profile(
        id=profile_id,
        email="trainee@test.local",
        full_name="Test Trainee",
        role="stagiaires",
    )

    _check_file_access(profile, test_db, "documents", "dossiers/own.pdf", "view")
    with pytest.raises(HTTPException) as error:
        _check_file_access(
            profile,
            test_db,
            "documents",
            "dossiers/other.pdf",
            "view",
        )

    assert error.value.status_code == 403


def test_confidential_dossier_file_requires_hr_permission(test_db: Session) -> None:
    metadata = MetaData()
    dossier_table = Table(
        "dossier_collaborateur",
        metadata,
        Column("id", String(36), primary_key=True),
        Column("collaborateur_id", String(36)),
        Column("item_key", String(100)),
        Column("document_url", String(255)),
    )
    metadata.create_all(test_db.get_bind())

    profile_id = str(uuid.uuid4())
    test_db.add(
        RolePermission(
            role="documents_only",
            permissions={"collaborateur_documents": {"view": True}},
        )
    )
    test_db.execute(
        dossier_table.insert(),
        [
            {
                "id": "regular-document",
                "collaborateur_id": profile_id,
                "item_key": "cv_lm",
                "document_url": "dossiers/regular.pdf",
            },
            {
                "id": "medical-document",
                "collaborateur_id": profile_id,
                "item_key": "visites_medicales",
                "document_url": "dossiers/medical.pdf",
            },
        ],
    )
    test_db.commit()
    profile = Profile(
        id=profile_id,
        email="documents@test.local",
        full_name="Documents User",
        role="documents_only",
    )

    _check_file_access(profile, test_db, "documents", "dossiers/regular.pdf", "view")
    with pytest.raises(HTTPException) as error:
        _check_file_access(
            profile,
            test_db,
            "documents",
            "dossiers/medical.pdf",
            "view",
        )

    assert error.value.status_code == 403


def test_dossier_replacement_allows_edit_without_create(
    test_db: Session,
) -> None:
    metadata = MetaData()
    collaborators = Table(
        "collaborateurs",
        metadata,
        Column("id", String(36), primary_key=True),
    )
    dossier_table = Table(
        "dossier_collaborateur",
        metadata,
        Column("id", String(36), primary_key=True),
        Column("collaborateur_id", String(36)),
        Column("item_key", String(100)),
        Column("document_url", String(255)),
    )
    metadata.create_all(test_db.get_bind())

    collaborator_id = str(uuid.uuid4())
    test_db.add(
        RolePermission(
            role="documents_editor",
            permissions={"collaborateur_documents": {"edit": True}},
        )
    )
    test_db.execute(
        collaborators.insert().values(id=collaborator_id),
    )
    test_db.execute(
        dossier_table.insert().values(
            id="existing-document",
            collaborateur_id=collaborator_id,
            item_key="cv_lm",
            document_url="dossiers/existing.pdf",
        ),
    )
    test_db.commit()
    profile = Profile(
        id=str(uuid.uuid4()),
        email="editor@test.local",
        full_name="Documents Editor",
        role="documents_editor",
    )

    _check_dossier_upload_access(
        profile,
        test_db,
        collaborator_id,
        "cv_lm",
    )
    with pytest.raises(HTTPException) as error:
        _check_dossier_upload_access(
            profile,
            test_db,
            collaborator_id,
            "bulletins_paie",
        )

    assert error.value.status_code == 403


def test_dossier_upload_uses_query_parameters_and_edit_permission(
    client: TestClient,
    test_db: Session,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    metadata = MetaData()
    collaborators = Table(
        "collaborateurs",
        metadata,
        Column("id", String(36), primary_key=True),
    )
    dossier_table = Table(
        "dossier_collaborateur",
        metadata,
        Column("id", String(36), primary_key=True),
        Column("collaborateur_id", String(36)),
        Column("item_key", String(100)),
        Column("document_url", String(255)),
    )
    metadata.create_all(test_db.get_bind())

    collaborator_id = str(uuid.uuid4())
    test_db.add(
        RolePermission(
            role="documents_editor",
            permissions={"collaborateur_documents": {"edit": True}},
        )
    )
    test_db.execute(collaborators.insert().values(id=collaborator_id))
    test_db.execute(
        dossier_table.insert().values(
            id="existing-document",
            collaborateur_id=collaborator_id,
            item_key="cv_lm",
            document_url="dossiers/existing.pdf",
        ),
    )
    test_db.commit()
    monkeypatch.setattr(settings, "storage_local_dir", str(tmp_path))
    _authenticate(client, test_db, role="documents_editor")

    response = client.post(
        "/api/v1/files/upload",
        params={
            "bucket": "documents",
            "folder": "dossiers",
            "collaborateur_id": collaborator_id,
            "item_key": "cv_lm",
        },
        files={"file": ("replacement.pdf", b"private document", "application/pdf")},
    )

    assert response.status_code == 201
    result = response.json()
    assert result["bucket"] == "documents"
    assert result["storage_path"].startswith("dossiers/")
    assert (tmp_path / "documents" / result["storage_path"]).is_file()


def test_private_collaborator_download_requires_module_permission(
    client: TestClient, test_db: Session
) -> None:
    _authenticate(client, test_db, role="assistant_administratif")

    response = client.get(
        "/api/v1/files/download",
        params={"bucket": "documents", "path": "dossiers/private.pdf"},
    )

    assert response.status_code == 403


def test_local_working_paper_download_uses_private_metadata(
    client: TestClient,
    test_db: Session,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _authenticate(client, test_db)
    monkeypatch.setattr(settings, "storage_local_dir", str(tmp_path))
    storage_path = "papers/restored.xlsx"
    content = b"PK\x03\x04private workbook"
    file_path = tmp_path / "working-papers" / storage_path
    file_path.parent.mkdir(parents=True)
    file_path.write_bytes(content)
    test_db.add(
        FileMetadata(
            id=str(uuid.uuid4()),
            original_name="restored.xlsx",
            storage_path=storage_path,
            bucket="working-papers",
            mime_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            size_bytes=len(content),
            uploaded_by=None,
            is_public=False,
        )
    )
    test_db.commit()

    response = client.get(
        "/api/v1/files/download",
        params={"bucket": "working-papers", "path": storage_path},
    )

    assert response.status_code == 200
    assert response.content == content
