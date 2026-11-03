"""Persist remote sync documents before applying them.

Revision ID: 0003_durable_sync_inbox
Revises: 0002_explicit_attendance_movements
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision = "0003_durable_sync_inbox"
down_revision = "0002_explicit_attendance_movements"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    with op.batch_alter_table("sync_state") as batch:
        batch.alter_column(
            "last_pull_cursor",
            existing_type=sa.String(length=30),
            type_=sa.String(length=1024),
            existing_nullable=True,
        )

    if "sync_inbox" not in inspect(connection).get_table_names():
        op.create_table(
            "sync_inbox",
            sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
            sa.Column("collection", sa.String(length=40), nullable=False),
            sa.Column("entity_uuid", sa.String(length=36), nullable=False),
            sa.Column("server_updated_at", sa.String(length=40), nullable=False),
            sa.Column("hlc", sa.String(length=60), nullable=False),
            sa.Column("payload_json", sa.Text(), nullable=False),
            sa.Column("status", sa.String(length=12), server_default="PENDING", nullable=False),
            sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
            sa.Column("last_error", sa.Text(), nullable=True),
            sa.Column("first_seen_at", sa.String(length=30), nullable=False),
            sa.Column("updated_at", sa.String(length=30), nullable=False),
            sa.CheckConstraint(
                "status IN ('PENDING','DEFERRED','APPLIED','CONFLICT','REJECTED')",
                name="ck_sync_inbox_status",
            ),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint(
                "collection",
                "entity_uuid",
                "server_updated_at",
                "hlc",
                name="ux_sync_inbox_version",
            ),
        )
    index_names = {
        index["name"] for index in inspect(connection).get_indexes("sync_inbox")
    }
    if "ix_sync_inbox_pending" not in index_names:
        op.create_index(
            "ix_sync_inbox_pending",
            "sync_inbox",
            ["status", "collection", "id"],
            unique=False,
        )


def downgrade() -> None:
    connection = op.get_bind()
    inbox_rows = connection.exec_driver_sql(
        "SELECT count(*) FROM sync_inbox"
    ).scalar_one()
    if inbox_rows:
        raise RuntimeError(
            "Cannot downgrade while sync inbox documents are retained; "
            "export or resolve them before downgrading."
        )
    long_cursors = connection.exec_driver_sql(
        "SELECT count(*) FROM sync_state "
        "WHERE last_pull_cursor IS NOT NULL AND length(last_pull_cursor) > 30"
    ).scalar_one()
    if long_cursors:
        raise RuntimeError(
            "Cannot downgrade while composite sync cursors are stored; "
            "complete or back up synchronization state first."
        )
    op.drop_index("ix_sync_inbox_pending", table_name="sync_inbox")
    op.drop_table("sync_inbox")
    with op.batch_alter_table("sync_state") as batch:
        batch.alter_column(
            "last_pull_cursor",
            existing_type=sa.String(length=1024),
            type_=sa.String(length=30),
            existing_nullable=True,
        )
