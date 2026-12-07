"""Référentiels en double, relecture unique après mise à jour, matricules rendus.

Cas réels du centre : un poste a créé ses propres services et fonctions, le
central contient donc deux « MAT Maternité ». Le poste qui reçoit le second le
refusait, et les employés rattachés à ce second exemplaire perdaient leur
service et leur fonction.
"""

from __future__ import annotations

from sqlalchemy import delete, select, update

from cscom.data import schema
from cscom.data.database import connection, transaction
from cscom.sync import engine as sync_engine
from tests.sync.test_sync_engine import FakeBackend, synced  # noqa: F401

_HLC = "9999999999{:03d}:00000:autre-poste"


def _local_uuid(table, code: str) -> str:
    with connection() as conn:
        return conn.execute(select(table.c.uuid).where(table.c.code == code)).scalar_one()


def _employee(uuid: str):
    with connection() as conn:
        return conn.execute(
            select(schema.employees).where(schema.employees.c.uuid == uuid)
        ).one()


def _inbox_status(uuid: str) -> str:
    with connection() as conn:
        return conn.execute(
            select(schema.sync_inbox.c.status)
            .where(schema.sync_inbox.c.entity_uuid == uuid)
            .order_by(schema.sync_inbox.c.id.desc())
        ).scalars().first()


def _seed_twins(backend: FakeBackend) -> None:
    backend.seed(
        "services",
        "jumeau-mat",
        {"code": "MAT", "name": "Maternité", "created_at": "2026-08-26T15:05:27Z"},
        hlc=_HLC.format(1),
    )
    backend.seed(
        "positions",
        "jumeau-sagef",
        {"code": "SAGEF", "title": "Sage-femme", "created_at": "2026-08-26T15:05:27Z"},
        hlc=_HLC.format(2),
    )
    backend.seed(
        "employees",
        "salimata",
        {
            "matricule": "CSC-2026-008",
            "last_name": "Salimata",
            "first_name": "Touré",
            "hire_date": "2024-03-01",
            "service_uuid": "jumeau-mat",
            "position_uuid": "jumeau-sagef",
            "status": "ACTIVE",
            "created_at": "2026-08-27T00:00:00Z",
        },
        hlc=_HLC.format(3),
    )


def test_references_to_a_twin_point_to_the_local_record(synced) -> None:  # noqa: F811
    _context, backend, engine, _ = synced
    _seed_twins(backend)

    with transaction() as conn:
        report = engine.pull_only(conn)

    salimata = _employee("salimata")
    assert salimata.service_uuid == _local_uuid(schema.services, "MAT")
    assert salimata.position_uuid == _local_uuid(schema.positions, "SAGEF")
    assert _inbox_status("jumeau-mat") == "APPLIED"
    assert _inbox_status("salimata") == "APPLIED"
    assert report.deferred == 0 and not report.errors


def test_twins_rejected_by_an_older_version_are_absorbed(synced, monkeypatch) -> None:  # noqa: F811
    """Poste mis à jour : ses jumeaux étaient en erreur, ses employés sans service."""
    _context, backend, engine, _ = synced
    _seed_twins(backend)
    with monkeypatch.context() as old_engine:
        old_engine.setattr(sync_engine, "_local_twin", lambda *args: None)
        old_engine.setattr(sync_engine, "_translate_twins", lambda *args: None)
        old_engine.setattr(sync_engine, "_absorb_rejected_twins", lambda conn: None)
        with transaction() as conn:
            engine.pull_only(conn)
    assert _inbox_status("jumeau-mat") == "REJECTED"
    assert _employee("salimata").service_uuid is None

    with transaction() as conn:
        engine.pull_only(conn)

    salimata = _employee("salimata")
    assert salimata.service_uuid == _local_uuid(schema.services, "MAT")
    assert salimata.position_uuid == _local_uuid(schema.positions, "SAGEF")
    assert _inbox_status("jumeau-mat") == "APPLIED"
    assert _inbox_status("salimata") == "APPLIED"


def _forget_resync(conn) -> None:
    """Simule un poste qui n'a encore jamais tourné avec le moteur corrigé."""
    conn.execute(
        delete(schema.sync_state).where(
            schema.sync_state.c.collection == sync_engine._RESYNC_MARKER
        )
    )


def test_an_update_skipped_by_an_older_version_is_replayed_once(synced) -> None:  # noqa: F811
    _context, backend, engine, employee_uuid = synced
    with transaction() as conn:
        engine.run_cycle(conn)
    local = _employee(employee_uuid)

    backend.seed(
        "employees",
        employee_uuid,
        {
            **{k: v for k, v in local._mapping.items() if k != "uuid"},
            "phone": "+223 70 00 00 00",
        },
        hlc=_HLC.format(10),
    )
    with transaction() as conn:
        engine.pull_only(conn)
        # L'ancienne version l'avait jugé ancien : traité, contenu vidé, rien appliqué.
        conn.execute(
            update(schema.employees)
            .where(schema.employees.c.uuid == employee_uuid)
            .values(phone=None, updated_at=local.updated_at)
        )
        _forget_resync(conn)

    with transaction() as conn:
        engine.pull_only(conn)
    assert _employee(employee_uuid).phone == "+223 70 00 00 00"

    # Une seule fois : la relecture suivante ne repart pas de zéro.
    with transaction() as conn:
        marker = conn.execute(
            select(schema.sync_state.c.last_pull_cursor).where(
                schema.sync_state.c.collection == sync_engine._RESYNC_MARKER
            )
        ).scalar_one()
    assert marker == sync_engine.RESYNC_GENERATION


def _hire(backend: FakeBackend, uuid: str, matricule: str, hlc: int) -> None:
    backend.seed(
        "employees",
        uuid,
        {
            "matricule": matricule,
            "last_name": uuid.capitalize(),
            "first_name": "Test",
            "hire_date": "2024-03-01",
            "status": "ACTIVE",
            "created_at": "2026-08-01T00:00:00Z",
        },
        hlc=_HLC.format(hlc),
    )


def test_a_renumbered_employee_gets_its_central_matricule_back(synced) -> None:  # noqa: F811
    _context, backend, engine, _ = synced
    _hire(backend, "fiche-de-test", "CSC-2026-901", 20)
    _hire(backend, "arby", "CSC-2026-901", 21)
    with transaction() as conn:
        engine.pull_only(conn)
    assert _employee("arby").matricule != "CSC-2026-901"

    # Le central libère le matricule en renommant la fiche de test.
    test_row = backend.store["employees"]["fiche-de-test"]
    backend.seed(
        "employees",
        "fiche-de-test",
        {**test_row, "matricule": "CSC-2026-901-ANCIEN"},
        hlc=_HLC.format(22),
    )
    with transaction() as conn:
        _forget_resync(conn)
        engine.pull_only(conn)

    assert _employee("fiche-de-test").matricule == "CSC-2026-901-ANCIEN"
    assert _employee("arby").matricule == "CSC-2026-901"


def test_an_update_never_steals_a_matricule_still_held_here(synced) -> None:  # noqa: F811
    _context, backend, engine, _ = synced
    _hire(backend, "titulaire", "CSC-2026-902", 30)
    _hire(backend, "second", "CSC-2026-902", 31)
    with transaction() as conn:
        engine.pull_only(conn)
    renumbered = _employee("second").matricule

    second = backend.store["employees"]["second"]
    backend.seed(
        "employees", "second", {**second, "phone": "+223 76 00 00 00"}, hlc=_HLC.format(32)
    )
    with transaction() as conn:
        report = engine.pull_only(conn)

    after = _employee("second")
    assert after.phone == "+223 76 00 00 00"
    assert after.matricule == renumbered
    assert not report.errors


def test_a_legacy_station_without_created_at_is_accepted(synced) -> None:  # noqa: F811
    """Les postes écrits par l'API n'avaient que « createdAt »."""
    _context, backend, engine, _ = synced
    backend.seed(
        "devices",
        "poste-ancien",
        {
            "name": "Poste Directrice Technique",
            "device_type": "ADMIN",
            "hostname": "SAYE",
            "is_active": True,
            "createdAt": "2026-08-26T15:05:27Z",
        },
        hlc=_HLC.format(40),
    )
    with transaction() as conn:
        report = engine.pull_only(conn)

    assert _inbox_status("poste-ancien") == "APPLIED"
    assert not report.errors
    with connection() as conn:
        created = conn.execute(
            select(schema.devices.c.created_at).where(schema.devices.c.uuid == "poste-ancien")
        ).scalar_one()
    assert created == "2026-08-26T15:05:27Z"


def test_a_pending_document_of_a_deleted_employee_is_set_aside(synced) -> None:  # noqa: F811
    context, backend, engine, employee_uuid = synced
    backend.seed(
        "employee_schedules",
        "horaire-orphelin",
        {
            "employee_uuid": employee_uuid,
            "schedule_uuid": "horaire-introuvable",
            "valid_from": "2026-08-27",
            "created_at": "2026-08-27T00:00:00Z",
        },
        hlc=_HLC.format(41),
    )
    with transaction() as conn:
        assert engine.pull_only(conn).deferred == 1

    with transaction() as conn:
        conn.execute(
            update(schema.employees)
            .where(schema.employees.c.uuid == employee_uuid)
            .values(deleted_at="2026-12-07T15:56:25Z")
        )
    with transaction() as conn:
        report = engine.pull_only(conn)

    assert report.deferred == 0
    assert _inbox_status("horaire-orphelin") == "APPLIED"
