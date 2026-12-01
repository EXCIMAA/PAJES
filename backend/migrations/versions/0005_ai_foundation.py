"""AI Center foundation tables: providers, models, agents.

Additive migration. Revision ID: 0005_ai_foundation
Revises: 0004_file_metadata
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005_ai_foundation"
down_revision: str | None = "0004_file_metadata"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "ai_providers",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=50), nullable=False),
        sa.Column("display_name", sa.String(length=100), nullable=False),
        sa.Column("provider_type", sa.String(length=30), nullable=False),
        sa.Column("base_url", sa.Text(), nullable=True),
        sa.Column("api_key_encrypted", sa.Text(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("is_default", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("health_status", sa.String(length=20), nullable=False, server_default="unknown"),
        sa.Column("last_checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_by",
            sa.Uuid(),
            sa.ForeignKey("public.profiles.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("id", name="pk_ai_providers"),
        sa.UniqueConstraint("name", name="uq_ai_providers_name"),
        schema="public",
    )

    op.create_table(
        "ai_models",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "provider_id",
            sa.Uuid(),
            sa.ForeignKey("public.ai_providers.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("model_key", sa.String(length=120), nullable=False),
        sa.Column("display_name", sa.String(length=150), nullable=False),
        sa.Column("supports_streaming", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("supports_vision", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("supports_tools", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("supports_files", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("context_window", sa.Integer(), nullable=True),
        sa.Column("default_max_tokens", sa.Integer(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("id", name="pk_ai_models"),
        sa.UniqueConstraint("provider_id", "model_key", name="uq_ai_models_provider_key"),
        sa.CheckConstraint(
            "default_max_tokens IS NULL OR default_max_tokens > 0",
            name="ck_ai_models_max_tokens",
        ),
        schema="public",
    )
    op.create_index("ix_ai_models_provider", "ai_models", ["provider_id"], schema="public")

    op.create_table(
        "ai_agents",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("code", sa.String(length=50), nullable=False),
        sa.Column("name", sa.String(length=150), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("system_prompt", sa.Text(), nullable=True),
        sa.Column("required_module", sa.String(length=50), nullable=True),
        sa.Column(
            "default_provider_id",
            sa.Uuid(),
            sa.ForeignKey("public.ai_providers.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "default_model_id",
            sa.Uuid(),
            sa.ForeignKey("public.ai_models.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("capabilities", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("id", name="pk_ai_agents"),
        sa.UniqueConstraint("code", name="uq_ai_agents_code"),
        schema="public",
    )


def downgrade() -> None:
    op.drop_table("ai_agents", schema="public")
    op.drop_index("ix_ai_models_provider", table_name="ai_models", schema="public")
    op.drop_table("ai_models", schema="public")
    op.drop_table("ai_providers", schema="public")
