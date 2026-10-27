"""Environnement Alembic.

Les migrations sont exécutées au démarrage de l'application, pas à la main :
l'utilisateur du centre ne tape jamais de commande. Ce fichier sert donc aussi
bien à ``alembic revision --autogenerate`` (poste de développement) qu'à
l'exécution embarquée (``cscom.data.migrator``).
"""

from __future__ import annotations

from alembic import context
from sqlalchemy import engine_from_config, pool

from cscom.data.schema import metadata

config = context.config
target_metadata = metadata


def run_migrations_offline() -> None:
    context.configure(
        url=config.get_main_option("sqlalchemy.url"),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        render_as_batch=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = config.attributes.get("connection", None)

    if connectable is None:
        connectable = engine_from_config(
            config.get_section(config.config_ini_section, {}),
            prefix="sqlalchemy.",
            poolclass=pool.NullPool,
        )
        with connectable.connect() as connection:
            _run(connection)
    else:
        # Connexion fournie par l'application : on ne la referme pas ici.
        _run(connectable)


def _run(connection) -> None:  # noqa: ANN001
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        # SQLite ne sait pas modifier une colonne en place : le mode « batch »
        # recrée la table proprement. Sans cela, la moindre évolution future
        # d'une colonne serait impossible sans script manuel.
        render_as_batch=True,
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
