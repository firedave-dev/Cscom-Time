"""Socle initial : création de toutes les tables.

Revision ID: 0001_socle_initial
Revises:
Date: 2026-08-24

La création initiale s'appuie directement sur les métadonnées SQLAlchemy
(``cscom.data.schema``) plutôt que sur 600 lignes de DDL recopiées : une seule
définition à maintenir, donc aucun risque de divergence entre le modèle et la
base. Les migrations suivantes seront, elles, explicites et générées par
``alembic revision --autogenerate``.
"""

from __future__ import annotations

from alembic import op

from cscom.data.schema import metadata

revision = "0001_socle_initial"
down_revision = None
branch_labels = None
depends_on = None


# Le solde de congés n'est jamais stocké : il est la somme du journal.
# Cette vue est le seul endroit qui définit ce calcul, pour qu'aucun écran ne
# puisse afficher un solde obtenu autrement.
LEAVE_BALANCE_VIEW = """
CREATE VIEW v_leave_balances AS
SELECT employee_uuid,
       leave_type_uuid,
       period_year,
       ROUND(SUM(days_delta), 2) AS balance_days,
       ROUND(SUM(CASE WHEN days_delta > 0 THEN days_delta ELSE 0 END), 2) AS credited_days,
       ROUND(-SUM(CASE WHEN days_delta < 0 THEN days_delta ELSE 0 END), 2) AS used_days
FROM leave_ledger
WHERE deleted_at IS NULL
GROUP BY employee_uuid, leave_type_uuid, period_year
"""


def upgrade() -> None:
    metadata.create_all(bind=op.get_bind(), checkfirst=False)
    op.execute(LEAVE_BALANCE_VIEW)


def downgrade() -> None:
    op.execute("DROP VIEW IF EXISTS v_leave_balances")
    metadata.drop_all(bind=op.get_bind(), checkfirst=True)
