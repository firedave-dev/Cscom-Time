"""Allow temporary exits and returns in attendance events.

Revision ID: 0002_explicit_attendance_movements
Revises: 0001_socle_initial
"""

from __future__ import annotations

from alembic import op

revision = "0002_explicit_attendance_movements"
down_revision = "0001_socle_initial"
branch_labels = None
depends_on = None

_EVENT_TYPES = "'IN','OUT','BREAK_OUT','BREAK_IN','TEMP_OUT','RETURN'"


def upgrade() -> None:
    with op.batch_alter_table("attendance_events", recreate="always") as batch:
        batch.drop_constraint("ck_punch_type", type_="check")
        batch.create_check_constraint(
            "ck_punch_type", f"event_type IN ({_EVENT_TYPES})"
        )


def downgrade() -> None:
    connection = op.get_bind()
    unsupported = connection.exec_driver_sql(
        "SELECT count(*) FROM attendance_events "
        "WHERE event_type IN ('TEMP_OUT','RETURN')"
    ).scalar_one()
    if unsupported:
        raise RuntimeError(
            "Cannot downgrade attendance movements while TEMP_OUT or RETURN "
            "events exist; export or reconcile them before downgrading."
        )

    with op.batch_alter_table("attendance_events", recreate="always") as batch:
        batch.drop_constraint("ck_punch_type", type_="check")
        batch.create_check_constraint(
            "ck_punch_type", "event_type IN ('IN','OUT','BREAK_OUT','BREAK_IN')"
        )
