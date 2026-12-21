"""Persist AI Center conversations per account.

Revision ID: 0006_ai_conversation_history
Revises: 0005_ai_foundation
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006_ai_conversation_history"
down_revision: str | None = "0005_ai_foundation"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "ai_conversations",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("profile_id", sa.Uuid(), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("agent_code", sa.String(length=50), nullable=False, server_default="general"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.ForeignKeyConstraint(["profile_id"], ["public.profiles.id"], ondelete="CASCADE", name="fk_ai_conversations_profile"),
        sa.PrimaryKeyConstraint("id", name="pk_ai_conversations"),
        schema="public",
    )
    op.create_index(
        "ix_ai_conversations_profile_updated",
        "ai_conversations",
        ["profile_id", "updated_at"],
        unique=False,
        schema="public",
    )
    op.create_table(
        "ai_messages",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("conversation_id", sa.Uuid(), nullable=False),
        sa.Column("role", sa.String(length=20), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("provider", sa.String(length=100), nullable=True),
        sa.Column("model_key", sa.String(length=120), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.CheckConstraint("role IN ('user', 'assistant')", name="ck_ai_messages_role"),
        sa.ForeignKeyConstraint(
            ["conversation_id"],
            ["public.ai_conversations.id"],
            ondelete="CASCADE",
            name="fk_ai_messages_conversation",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_ai_messages"),
        schema="public",
    )
    op.create_index(
        "ix_ai_messages_conversation_created",
        "ai_messages",
        ["conversation_id", "created_at"],
        unique=False,
        schema="public",
    )


def downgrade() -> None:
    op.drop_index("ix_ai_messages_conversation_created", table_name="ai_messages", schema="public")
    op.drop_table("ai_messages", schema="public")
    op.drop_index("ix_ai_conversations_profile_updated", table_name="ai_conversations", schema="public")
    op.drop_table("ai_conversations", schema="public")
