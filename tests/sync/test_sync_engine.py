"""Tests du moteur de synchronisation, avec une base centrale simulée.

Pas de MongoDB ici : un ``FakeBackend`` en mémoire suffit à vérifier ce qui
compte vraiment — qu'aucune donnée ne se perd, qu'aucun doublon n'apparaît, et
qu'une divergence sensible remonte à un humain au lieu d'être écrasée en
silence.
"""

from __future__ import annotations

import pytest
from sqlalchemy import insert, select

from cscom.core.clock import HybridClock
from cscom.core.enums import DeviceType, OutboxStatus
from cscom.data import schema
from cscom.data.database import connection, transaction
from cscom.services.auth_service import AuthService
from cscom.services.bootstrap_service import BootstrapService
from cscom.services.context import AppContext
from cscom.services.employee_service import EmployeeForm, EmployeeService
from cscom.sync.backend import PushResult, RemoteDocument, SyncBackend
from cscom.sync.engine import SyncEngine, count_conflicts, pending_conflicts, resolve_conflict


class FakeBackend(SyncBackend):
    """Base centrale en mémoire, avec la même sémantique que MongoDB."""

    def __init__(self) -> None:
        self.store: dict[str, dict[str, dict]] = {}
        self.clock = 0
        self.push_calls = 0

    def _tick(self) -> str:
        self.clock += 1
        return f"{self.clock:012d}"

    def ping(self) -> bool:
        return True

    def org_config(self) -> dict | None:
        return {"_id": "cscom-socoura", "schemaVersion": 1}

    def device_status(self, device_uuid: str) -> str | None:
        return "APPROVED"

    def claim_activation(self, code: str, device: dict) -> dict | None:
        return {"_id": device.get("_id"), "status": "APPROVED"}

    def pull(self, table: str, cursor: str | None, limit: int) -> list[RemoteDocument]:
        documents = sorted(
            self.store.get(table, {}).values(),
            key=lambda item: item["serverUpdatedAt"],
        )
        if cursor:
            documents = [d for d in documents if d["serverUpdatedAt"] > cursor]
        return [
            RemoteDocument(
                table=table,
                uuid=document["_id"],
                data=document,
                hlc=document.get("hlc", ""),
                server_updated_at=document["serverUpdatedAt"],
                deleted=document.get("deletedAt") is not None,
            )
            for document in documents[:limit]
        ]

    def push(self, table: str, uuid: str, payload: dict, hlc: str) -> PushResult:
        self.push_calls += 1
        bucket = self.store.setdefault(table, {})
        current = bucket.get(uuid)

        if current is not None and current.get("hlc", "") >= hlc:
            return PushResult(
                applied=False,
                conflict=True,
                remote=RemoteDocument(
                    table=table,
                    uuid=uuid,
                    data=current,
                    hlc=current.get("hlc", ""),
                    server_updated_at=current["serverUpdatedAt"],
                ),
            )

        bucket[uuid] = {
            **payload,
            "_id": uuid,
            "hlc": hlc,
            "serverUpdatedAt": self._tick(),
        }
        return PushResult(applied=True)

    def insert_many(self, table: str, documents: list[dict]) -> int:
        bucket = self.store.setdefault(table, {})
        inserted = 0
        for document in documents:
            if document["_id"] not in bucket:
                bucket[document["_id"]] = {**document, "serverUpdatedAt": self._tick()}
                inserted += 1
        return inserted

    # Aide de test : place un document comme s'il venait d'un autre poste.
    def seed(self, table: str, uuid: str, data: dict, hlc: str) -> None:
        self.store.setdefault(table, {})[uuid] = {
            **data,
            "_id": uuid,
            "hlc": hlc,
            "serverUpdatedAt": self._tick(),
        }


@pytest.fixture
def synced(context: AppContext):
    """Poste installé avec un employé, prêt à synchroniser."""
    with transaction() as conn:
        result = BootstrapService(context).initialise_locally(
            conn, device_name="Poste RH", device_type=DeviceType.ADMIN
        )
    passwords = {a.role.value: a.temporary_password for a in result.accounts}
    with transaction() as conn:
        AuthService(context).sign_in(conn, "administration", passwords["ADMIN"])
    with transaction() as conn:
        uuid, _ = EmployeeService(context).create(
            conn, EmployeeForm(last_name="Diarra", first_name="Aminata", hire_date="2024-03-01")
        )

    backend = FakeBackend()
    engine = SyncEngine(backend, context.write)
    return context, backend, engine, uuid


# --- Envoi --------------------------------------------------------------------

def test_pending_writes_are_pushed(synced) -> None:
    context, backend, engine, employee_uuid = synced

    with transaction() as conn:
        report = engine.run_cycle(conn)

    assert report.pushed > 0
    assert employee_uuid in backend.store.get("employees", {})


def test_pull_only_never_marks_local_outbox_entries_as_sent(synced) -> None:
    _context, backend, engine, _employee_uuid = synced
    with connection() as conn:
        before = conn.execute(
            select(schema.sync_outbox.c.id).where(
                schema.sync_outbox.c.status == OutboxStatus.PENDING.value
            )
        ).all()

    with transaction() as conn:
        report = engine.pull_only(conn)

    with connection() as conn:
        after = conn.execute(
            select(schema.sync_outbox.c.id).where(
                schema.sync_outbox.c.status == OutboxStatus.PENDING.value
            )
        ).all()

    assert before
    assert backend.push_calls == 0
    assert report.pushed == 0
    assert after == before


def test_outbox_is_emptied_after_a_successful_cycle(synced) -> None:
    context, backend, engine, _ = synced

    with transaction() as conn:
        engine.run_cycle(conn)

    with connection() as conn:
        remaining = conn.execute(
            select(schema.sync_outbox).where(
                schema.sync_outbox.c.status == OutboxStatus.PENDING.value
            )
        ).all()
    assert remaining == []


def test_a_second_cycle_sends_nothing_new(synced) -> None:
    """Rejouer ne doit jamais dupliquer : l'identifiant est le même partout."""
    context, backend, engine, _ = synced

    with transaction() as conn:
        engine.run_cycle(conn)
    first_count = len(backend.store.get("employees", {}))
    calls_after_first = backend.push_calls

    with transaction() as conn:
        second = engine.run_cycle(conn)

    assert len(backend.store.get("employees", {})) == first_count
    assert second.pushed == 0
    assert backend.push_calls == calls_after_first


def test_offline_days_are_caught_up_in_order(synced) -> None:
    """Plusieurs jours hors ligne : tout part, dans l'ordre, sans perte."""
    context, backend, engine, _ = synced
    service = EmployeeService(context)

    for index in range(5):
        with transaction() as conn:
            service.create(
                conn,
                EmployeeForm(
                    last_name=f"Agent{index}", first_name="Test", hire_date="2024-01-10"
                ),
            )

    with transaction() as conn:
        report = engine.run_cycle(conn)

    assert report.pushed >= 6  # 6 employés + badges
    assert len(backend.store.get("employees", {})) == 6


# --- Tirage -------------------------------------------------------------------

def test_remote_records_are_applied_locally(synced) -> None:
    context, backend, engine, _ = synced

    backend.seed(
        "services",
        "svc-distant",
        {
            "code": "RADIO",
            "name": "Radiologie",
            "is_active": True,
            "display_order": 9,
            "created_at": "2026-08-01T00:00:00Z",
            "rev": 1,
        },
        hlc="9999999999999:0001:autre-poste",
    )

    with transaction() as conn:
        report = engine.run_cycle(conn)

    assert report.pulled >= 1
    with connection() as conn:
        row = conn.execute(
            select(schema.services).where(schema.services.c.uuid == "svc-distant")
        ).one()
    assert row.name == "Radiologie"


def test_older_remote_version_does_not_overwrite_local(synced) -> None:
    """Le cas qui protège des horloges déréglées."""
    context, backend, engine, employee_uuid = synced

    with transaction() as conn:
        engine.run_cycle(conn)

    with connection() as conn:
        local = conn.execute(
            select(schema.employees).where(schema.employees.c.uuid == employee_uuid)
        ).one()

    backend.seed(
        "employees",
        employee_uuid,
        {**{k: v for k, v in local._mapping.items() if k != "uuid"}, "first_name": "Ancienne"},
        hlc="0000000000001:0001:poste-en-retard",
    )

    with transaction() as conn:
        engine.run_cycle(conn)

    with connection() as conn:
        after = conn.execute(
            select(schema.employees).where(schema.employees.c.uuid == employee_uuid)
        ).one()
    assert after.first_name == "Aminata"


def test_newer_remote_version_wins(synced) -> None:
    context, backend, engine, employee_uuid = synced

    with transaction() as conn:
        engine.run_cycle(conn)
    with connection() as conn:
        local = conn.execute(
            select(schema.employees).where(schema.employees.c.uuid == employee_uuid)
        ).one()

    backend.seed(
        "employees",
        employee_uuid,
        {**{k: v for k, v in local._mapping.items() if k != "uuid"}, "phone": "+223 99 99 99 99"},
        hlc="9999999999999:0009:autre-poste",
    )

    with transaction() as conn:
        engine.run_cycle(conn)

    with connection() as conn:
        after = conn.execute(
            select(schema.employees).where(schema.employees.c.uuid == employee_uuid)
        ).one()
    assert after.phone == "+223 99 99 99 99"


def test_cursor_avoids_re_reading_everything(synced) -> None:
    context, backend, engine, _ = synced

    with transaction() as conn:
        engine.run_cycle(conn)
    with transaction() as conn:
        second = engine.run_cycle(conn)

    assert second.pulled == 0

    with connection() as conn:
        cursors = conn.execute(select(schema.sync_state)).all()
    assert cursors, "le curseur doit être enregistré"


# --- Conflits -----------------------------------------------------------------

def test_conflicting_leave_decision_goes_to_manual_arbitration(synced) -> None:
    """Deux décisions opposées sur un congé ne doivent jamais s'écraser en silence."""
    context, backend, engine, employee_uuid = synced

    with connection() as conn:
        leave_type = conn.execute(select(schema.leave_types)).first()

    payload = {
        "uuid": "leave-conflit",
        "reference": "CG-2026-0001",
        "employee_uuid": employee_uuid,
        "leave_type_uuid": leave_type.uuid,
        "start_date": "2026-09-01",
        "end_date": "2026-09-05",
        "days_count": 5,
        "status": "APPROVED",
        "created_at": "2026-08-01T00:00:00Z",
        "updated_at": "5000000000000:0001:poste-local",
        "rev": 2,
    }
    with transaction() as conn:
        conn.execute(insert(schema.leave_requests), payload)

    backend.seed(
        "leave_requests",
        "leave-conflit",
        {**payload, "status": "REJECTED", "decision_comment": "Effectif insuffisant"},
        hlc="9999999999999:0001:autre-poste",
    )

    with transaction() as conn:
        report = engine.run_cycle(conn)

    assert report.conflicts >= 1
    with connection() as conn:
        assert count_conflicts(conn) >= 1
        conflicts = pending_conflicts(conn)
    assert conflicts[0].entity_table == "leave_requests"
    assert "status" in conflicts[0].conflict_fields


def test_remote_version_is_applied_while_awaiting_arbitration(synced) -> None:
    """Tous les postes doivent afficher la même chose en attendant l'arbitrage."""
    context, backend, engine, employee_uuid = synced

    with connection() as conn:
        leave_type = conn.execute(select(schema.leave_types)).first()

    payload = {
        "uuid": "leave-conflit-2",
        "reference": "CG-2026-0002",
        "employee_uuid": employee_uuid,
        "leave_type_uuid": leave_type.uuid,
        "start_date": "2026-09-01",
        "end_date": "2026-09-05",
        "days_count": 5,
        "status": "APPROVED",
        "created_at": "2026-08-01T00:00:00Z",
        "updated_at": "5000000000000:0001:poste-local",
        "rev": 2,
    }
    with transaction() as conn:
        conn.execute(insert(schema.leave_requests), payload)
    backend.seed(
        "leave_requests",
        "leave-conflit-2",
        {**payload, "status": "REJECTED", "decision_comment": "Effectif insuffisant"},
        hlc="9999999999999:0001:autre-poste",
    )

    with transaction() as conn:
        engine.run_cycle(conn)

    with connection() as conn:
        row = conn.execute(
            select(schema.leave_requests).where(
                schema.leave_requests.c.uuid == "leave-conflit-2"
            )
        ).one()
    assert row.status == "REJECTED"


def test_keeping_the_local_version_restores_it_and_requeues_it(synced) -> None:
    context, backend, engine, employee_uuid = synced

    with connection() as conn:
        leave_type = conn.execute(select(schema.leave_types)).first()

    payload = {
        "uuid": "leave-conflit-3",
        "reference": "CG-2026-0003",
        "employee_uuid": employee_uuid,
        "leave_type_uuid": leave_type.uuid,
        "start_date": "2026-09-01",
        "end_date": "2026-09-05",
        "days_count": 5,
        "status": "APPROVED",
        "created_at": "2026-08-01T00:00:00Z",
        "updated_at": "5000000000000:0001:poste-local",
        "rev": 2,
    }
    with transaction() as conn:
        conn.execute(insert(schema.leave_requests), payload)
    backend.seed(
        "leave_requests",
        "leave-conflit-3",
        {**payload, "status": "REJECTED", "decision_comment": "Effectif insuffisant"},
        hlc="9999999999999:0001:autre-poste",
    )
    with transaction() as conn:
        engine.run_cycle(conn)

    with connection() as conn:
        conflict = pending_conflicts(conn)[0]

    with transaction() as conn:
        resolve_conflict(
            conn, context.write, conflict.uuid, "LOCAL", "Décision confirmée par la direction."
        )

    with connection() as conn:
        row = conn.execute(
            select(schema.leave_requests).where(
                schema.leave_requests.c.uuid == "leave-conflit-3"
            )
        ).one()
        assert row.status == "APPROVED"
        assert count_conflicts(conn) == 0
        queued = conn.execute(
            select(schema.sync_outbox).where(
                schema.sync_outbox.c.entity_uuid == "leave-conflit-3"
            )
        ).all()
    assert queued, "la version retenue doit repartir vers les autres postes"


def test_append_only_records_are_never_rewritten(synced) -> None:
    """Un pointage connu ne doit pas être réécrit par la synchronisation."""
    context, backend, engine, employee_uuid = synced

    with transaction() as conn:
        conn.execute(
            insert(schema.attendance_events),
            {
                "uuid": "punch-1",
                "employee_uuid": employee_uuid,
                "device_uuid": context.device.uuid,
                "work_date": "2026-08-24",
                "event_type": "IN",
                "event_time": "2026-08-24T07:52:00Z",
                "local_time": "2026-08-24T07:52:00",
                "method": "QR_FACE",
                "status": "VALID",
                "created_at": "2026-08-24T07:52:00Z",
                "updated_at": "1000000000000:0001:poste-local",
                "rev": 1,
            },
        )

    backend.seed(
        "attendance_events",
        "punch-1",
        {
            "employee_uuid": employee_uuid,
            "device_uuid": context.device.uuid,
            "work_date": "2026-08-24",
            "event_type": "OUT",  # version distante altérée
            "event_time": "2026-08-24T07:52:00Z",
            "local_time": "2026-08-24T07:52:00",
            "method": "QR_FACE",
            "status": "VALID",
            "created_at": "2026-08-24T07:52:00Z",
            "rev": 9,
        },
        hlc="9999999999999:0001:autre-poste",
    )

    with transaction() as conn:
        engine.run_cycle(conn)

    with connection() as conn:
        row = conn.execute(
            select(schema.attendance_events).where(
                schema.attendance_events.c.uuid == "punch-1"
            )
        ).one()
    assert row.event_type == "IN"


def test_unknown_remote_columns_are_ignored(synced) -> None:
    """Un poste plus récent ne doit pas casser la synchronisation d'un ancien."""
    context, backend, engine, _ = synced

    backend.seed(
        "services",
        "svc-futur",
        {
            "code": "FUTUR",
            "name": "Service futur",
            "is_active": True,
            "created_at": "2026-08-01T00:00:00Z",
            "rev": 1,
            "champ_invente_dans_une_version_suivante": "valeur",
        },
        hlc="9999999999999:0002:autre-poste",
    )

    with transaction() as conn:
        report = engine.run_cycle(conn)

    assert not report.errors
    with connection() as conn:
        row = conn.execute(
            select(schema.services).where(schema.services.c.uuid == "svc-futur")
        ).one()
    assert row.name == "Service futur"


def test_a_failing_table_does_not_stop_the_others(synced) -> None:
    context, backend, engine, _ = synced

    original_pull = backend.pull

    def broken(table: str, cursor, limit):
        if table == "employees":
            raise RuntimeError("collection injoignable")
        return original_pull(table, cursor, limit)

    backend.pull = broken  # type: ignore[assignment]
    backend.seed(
        "services",
        "svc-ok",
        {"code": "OK", "name": "Service joignable", "is_active": True,
         "created_at": "2026-08-01T00:00:00Z", "rev": 1},
        hlc="9999999999999:0003:autre-poste",
    )

    with transaction() as conn:
        report = engine.run_cycle(conn)

    assert report.errors, "l'échec doit être signalé"
    with connection() as conn:
        row = conn.execute(
            select(schema.services).where(schema.services.c.uuid == "svc-ok")
        ).one_or_none()
    assert row is not None, "les autres tables doivent quand même passer"


def test_local_only_tables_never_reach_the_backend(synced) -> None:
    context, backend, engine, _ = synced

    with transaction() as conn:
        engine.run_cycle(conn)

    for table in ("user_sessions", "attendance_days", "sync_outbox", "discord_outbox"):
        assert table not in backend.store


def test_write_context_clock_is_monotonic_across_a_cycle(synced) -> None:
    """Deux écritures successives ne peuvent pas porter le même horodatage."""
    context, backend, engine, _ = synced
    clock = HybridClock(context.device.uuid)
    stamps = [str(clock.now()) for _ in range(50)]
    assert stamps == sorted(stamps)
    assert len(set(stamps)) == 50


def test_one_malformed_remote_record_does_not_block_its_collection(synced) -> None:
    """Un enregistrement refusé localement ne doit pas figer toute la collection.

    Cas réel : un poste plus récent envoie un refus de congé sans motif, que
    la contrainte locale rejette. Sans isolation par document, le curseur
    cesserait d'avancer et cette collection ne se synchroniserait plus jamais —
    sans le moindre message.
    """
    context, backend, engine, employee_uuid = synced

    with connection() as conn:
        leave_type = conn.execute(select(schema.leave_types)).first()

    base = {
        "employee_uuid": employee_uuid,
        "leave_type_uuid": leave_type.uuid,
        "start_date": "2026-09-01",
        "end_date": "2026-09-05",
        "days_count": 5,
        "created_at": "2026-08-01T00:00:00Z",
        "rev": 1,
    }
    # Refus sans motif : viole la contrainte locale.
    backend.seed(
        "leave_requests",
        "leave-invalide",
        {**base, "reference": "CG-2026-9001", "status": "REJECTED"},
        hlc="9999999999990:0001:autre-poste",
    )
    # Demande parfaitement valide, arrivée juste après.
    backend.seed(
        "leave_requests",
        "leave-valide",
        {**base, "reference": "CG-2026-9002", "status": "PENDING"},
        hlc="9999999999991:0001:autre-poste",
    )

    with transaction() as conn:
        report = engine.run_cycle(conn)

    assert report.errors, "le refus doit être signalé"
    assert report.failures >= 1

    with connection() as conn:
        good = conn.execute(
            select(schema.leave_requests).where(
                schema.leave_requests.c.uuid == "leave-valide"
            )
        ).one_or_none()
        bad = conn.execute(
            select(schema.leave_requests).where(
                schema.leave_requests.c.uuid == "leave-invalide"
            )
        ).one_or_none()
        rejected_log = conn.execute(
            select(schema.audit_logs).where(
                schema.audit_logs.c.action == "sync.document_rejected"
            )
        ).all()

    assert good is not None, "l'enregistrement valide doit passer malgré le voisin fautif"
    assert bad is None, "l'enregistrement fautif ne doit pas être écrit à moitié"
    assert rejected_log, "le refus doit laisser une trace au journal"


def test_the_cursor_moves_past_a_rejected_record(synced) -> None:
    """Sinon la collection resterait bloquée sur le même document à chaque cycle."""
    context, backend, engine, employee_uuid = synced

    with connection() as conn:
        leave_type = conn.execute(select(schema.leave_types)).first()

    backend.seed(
        "leave_requests",
        "leave-bloquant",
        {
            "employee_uuid": employee_uuid,
            "leave_type_uuid": leave_type.uuid,
            "reference": "CG-2026-9003",
            "start_date": "2026-09-01",
            "end_date": "2026-09-05",
            "days_count": 5,
            "status": "REJECTED",
            "created_at": "2026-08-01T00:00:00Z",
            "rev": 1,
        },
        hlc="9999999999992:0001:autre-poste",
    )

    with transaction() as conn:
        first = engine.run_cycle(conn)
    with transaction() as conn:
        second = engine.run_cycle(conn)

    assert first.failures >= 1
    assert second.failures == 0, "le second cycle ne doit plus buter sur le même document"


def test_two_offline_stations_can_create_the_same_matricule(synced) -> None:
    """Le matricule est un libellé, pas une identité — il se renumérote.

    Deux postes hors ligne attribuent chacun le premier numéro libre de leur
    propre base : ils produisent le même. Sans rattrapage, l'employé reçu
    serait rejeté par la contrainte d'unicité et n'existerait pas ici.
    """
    context, backend, engine, local_employee = synced

    with connection() as conn:
        local = conn.execute(
            select(schema.employees).where(schema.employees.c.uuid == local_employee)
        ).one()

    # Un autre poste a créé un agent différent, avec le même matricule.
    backend.seed(
        "employees",
        "employe-autre-poste",
        {
            "matricule": local.matricule,
            "last_name": "Sangaré",
            "first_name": "Awa",
            "hire_date": "2024-03-01",
            "status": "ACTIVE",
            "created_at": "2026-08-01T00:00:00Z",
            "rev": 1,
        },
        hlc="9999999999999:0001:autre-poste",
    )

    with transaction() as conn:
        report = engine.run_cycle(conn)

    with connection() as conn:
        arrived = conn.execute(
            select(schema.employees).where(
                schema.employees.c.uuid == "employe-autre-poste"
            )
        ).one_or_none()
        kept = conn.execute(
            select(schema.employees).where(schema.employees.c.uuid == local_employee)
        ).one()
        note = conn.execute(
            select(schema.audit_logs).where(
                schema.audit_logs.c.action == "sync.matricule_reassigned"
            )
        ).all()

    assert arrived is not None, "l'agent de l'autre poste ne doit pas être perdu"
    assert arrived.last_name == "Sangaré"
    assert arrived.matricule != local.matricule, "il doit avoir été renuméroté"
    assert kept.matricule == local.matricule, "l'agent local garde le sien"
    assert note, "la renumérotation doit être journalisée"
    assert report.pulled >= 1


def test_an_employee_keeps_its_matricule_when_free(synced) -> None:
    """Pas de renumérotation gratuite : seul un vrai conflit en déclenche une."""
    context, backend, engine, _ = synced

    backend.seed(
        "employees",
        "employe-libre",
        {
            "matricule": "CSC-2099-777",
            "last_name": "Keïta",
            "first_name": "Moussa",
            "hire_date": "2024-03-01",
            "status": "ACTIVE",
            "created_at": "2026-08-01T00:00:00Z",
            "rev": 1,
        },
        hlc="9999999999998:0001:autre-poste",
    )

    with transaction() as conn:
        engine.run_cycle(conn)

    with connection() as conn:
        row = conn.execute(
            select(schema.employees).where(schema.employees.c.uuid == "employe-libre")
        ).one()
    assert row.matricule == "CSC-2099-777"
