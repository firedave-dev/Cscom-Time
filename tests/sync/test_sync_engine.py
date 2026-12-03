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
from cscom.sync.backend import (
    PushResult,
    RemoteDocument,
    SyncBackend,
    decode_pull_cursor,
    encode_pull_cursor,
)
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
            key=lambda item: (item["serverUpdatedAt"], item["_id"]),
        )
        if cursor:
            decoded = decode_pull_cursor(cursor)
            if decoded is None:
                documents = [d for d in documents if d["serverUpdatedAt"] >= cursor]
            else:
                timestamp, uuid = decoded
                documents = [
                    d
                    for d in documents
                    if (d["serverUpdatedAt"], d["_id"]) > (timestamp, uuid)
                ]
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

    def fetch_document(self, table: str, uuid: str) -> RemoteDocument | None:
        document = self.store.get(table, {}).get(uuid)
        if document is None:
            return None
        return RemoteDocument(
            table=table,
            uuid=uuid,
            data=document,
            hlc=document.get("hlc", ""),
            server_updated_at=document["serverUpdatedAt"],
            deleted=document.get("deletedAt") is not None,
        )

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
        inbox_status = conn.execute(
            select(schema.sync_inbox.c.status).where(
                schema.sync_inbox.c.entity_uuid == "leave-conflit"
            )
        ).scalar_one()
    assert conflicts[0].entity_table == "leave_requests"
    assert "status" in conflicts[0].conflict_fields
    assert inbox_status == "CONFLICT"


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


def test_remote_employee_does_not_silently_replace_pending_local_edits(synced) -> None:
    _context, backend, engine, employee_uuid = synced
    backend.seed(
        "employees",
        employee_uuid,
        {"phone": "+223 70 00 00 01"},
        hlc="9999999999999:0002:remote",
    )

    with transaction() as conn:
        report = engine.pull_only(conn)
    with connection() as conn:
        employee = conn.execute(
            select(schema.employees).where(schema.employees.c.uuid == employee_uuid)
        ).one()
        conflict = pending_conflicts(conn)[0]

    assert report.conflicts >= 1
    assert employee.phone == "+223 70 00 00 01"
    assert conflict.entity_table == "employees"
    assert '"phone": null' in conflict.local_json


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
    """Un rejet reste récupérable même si le curseur poursuit les suivants."""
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
    with connection() as conn:
        rejected = conn.execute(
            select(schema.sync_inbox).where(
                schema.sync_inbox.c.entity_uuid == "leave-bloquant"
            )
        ).one()
    assert rejected.status == "REJECTED"
    assert rejected.payload_json


def test_staged_document_survives_interruption_before_application(synced) -> None:
    _context, backend, engine, _employee_uuid = synced
    backend.seed(
        "holidays",
        "holiday-interruption",
        {
            "holiday_date": "2026-12-25",
            "label": "Noël",
            "created_at": "2026-01-01T00:00:00Z",
        },
        hlc="9999999999993:0001:autre-poste",
    )
    document = backend.fetch_document("holidays", "holiday-interruption")
    assert document is not None

    with transaction() as conn:
        engine._stage_document(conn, document)
        engine._save_cursor(
            conn,
            "holidays",
            encode_pull_cursor(document.server_updated_at, document.uuid),
        )

    with transaction() as conn:
        report = engine.pull_only(conn)
    with connection() as conn:
        holiday = conn.execute(
            select(schema.holidays).where(schema.holidays.c.uuid == "holiday-interruption")
        ).one_or_none()

    assert report.pulled == 1
    assert holiday is not None
    assert holiday.label == "Noël"


def test_employee_with_missing_nullable_service_is_relinked_after_parent_arrives(
    synced,
) -> None:
    _context, backend, engine, _employee_uuid = synced
    service_uuid = "service-arrives-later"
    backend.seed(
        "employees",
        "employee-waiting-for-service",
        {
            "matricule": "CSC-2099-888",
            "last_name": "Traoré",
            "first_name": "Mariam",
            "hire_date": "2024-03-01",
            "service_uuid": service_uuid,
            "status": "ACTIVE",
            "created_at": "2026-01-01T00:00:00Z",
        },
        hlc="9999999999994:0001:autre-poste",
    )

    with transaction() as conn:
        first = engine.pull_only(conn)
    with connection() as conn:
        waiting = conn.execute(
            select(schema.employees).where(
                schema.employees.c.uuid == "employee-waiting-for-service"
            )
        ).one()
        inbox = conn.execute(
            select(schema.sync_inbox).where(
                schema.sync_inbox.c.entity_uuid == "employee-waiting-for-service"
            )
        ).one()

    assert waiting.service_uuid is None
    assert inbox.status == "DEFERRED"
    assert first.deferred >= 1

    backend.seed(
        "services",
        service_uuid,
        {
            "code": "LATER",
            "name": "Service arrivé ensuite",
            "created_at": "2026-01-01T00:00:00Z",
        },
        hlc="9999999999995:0001:autre-poste",
    )
    with transaction() as conn:
        second = engine.pull_only(conn)
    with connection() as conn:
        relinked = conn.execute(
            select(schema.employees.c.service_uuid).where(
                schema.employees.c.uuid == "employee-waiting-for-service"
            )
        ).scalar_one()
        final_status = conn.execute(
            select(schema.sync_inbox.c.status).where(
                schema.sync_inbox.c.entity_uuid == "employee-waiting-for-service"
            )
        ).scalar_one()

    assert relinked == service_uuid
    assert final_status == "APPLIED"
    assert second.deferred == 0


def test_employee_manager_cycle_is_relinked_after_both_rows_arrive(synced) -> None:
    _context, backend, engine, _employee_uuid = synced
    backend.seed(
        "employees",
        "manager-cycle-a",
        {
            "matricule": "CSC-2099-891",
            "last_name": "A",
            "first_name": "Cycle",
            "hire_date": "2024-03-01",
            "manager_uuid": "manager-cycle-b",
            "status": "ACTIVE",
            "created_at": "2026-01-01T00:00:00Z",
        },
        hlc="9999999999994:0002:remote",
    )
    backend.seed(
        "employees",
        "manager-cycle-b",
        {
            "matricule": "CSC-2099-892",
            "last_name": "B",
            "first_name": "Cycle",
            "hire_date": "2024-03-01",
            "manager_uuid": "manager-cycle-a",
            "status": "ACTIVE",
            "created_at": "2026-01-01T00:00:00Z",
        },
        hlc="9999999999994:0003:remote",
    )

    with transaction() as conn:
        report = engine.pull_only(conn)
    with connection() as conn:
        rows = conn.execute(
            select(schema.employees.c.uuid, schema.employees.c.manager_uuid).where(
                schema.employees.c.uuid.in_(("manager-cycle-a", "manager-cycle-b"))
            )
        ).all()

    assert report.deferred == 0
    assert {row.uuid: row.manager_uuid for row in rows} == {
        "manager-cycle-a": "manager-cycle-b",
        "manager-cycle-b": "manager-cycle-a",
    }


def test_dependency_can_be_targeted_after_its_collection_cursor_passed(synced) -> None:
    _context, backend, engine, _employee_uuid = synced
    backend.seed(
        "services",
        "service-cursor-passed",
        {
            "code": "RECOVERY",
            "name": "Service récupéré",
            "created_at": "2026-01-01T00:00:00Z",
        },
        hlc="9999999999995:0002:remote",
    )
    document = backend.fetch_document("services", "service-cursor-passed")
    assert document is not None

    with transaction() as conn:
        engine._save_cursor(
            conn,
            "services",
            encode_pull_cursor(document.server_updated_at, document.uuid),
        )
        report = engine.replay_dependency(conn, "services", document.uuid)
    with connection() as conn:
        service = conn.execute(
            select(schema.services).where(
                schema.services.c.uuid == "service-cursor-passed"
            )
        ).one_or_none()

    assert report.pulled == 1
    assert service is not None
    assert service.name == "Service récupéré"


def test_required_employee_reference_is_replayed_after_employee_arrives(synced) -> None:
    _context, backend, engine, _employee_uuid = synced
    missing_employee = "employee-for-delayed-punch"
    backend.seed(
        "attendance_events",
        "punch-waiting-for-employee",
        {
            "employee_uuid": missing_employee,
            "device_uuid": "device-central",
            "work_date": "2026-01-02",
            "event_type": "IN",
            "event_time": "2026-01-02T08:00:00Z",
            "local_time": "2026-01-02T08:00:00",
            "method": "QR_ONLY",
            "status": "VALID",
            "created_at": "2026-01-01T00:00:00Z",
        },
        hlc="9999999999996:0001:autre-poste",
    )

    with transaction() as conn:
        first = engine.pull_only(conn)
    with connection() as conn:
        assert conn.execute(
            select(schema.attendance_events.c.uuid).where(
                schema.attendance_events.c.uuid == "punch-waiting-for-employee"
            )
        ).one_or_none() is None
        assert conn.execute(
            select(schema.sync_inbox.c.status).where(
                schema.sync_inbox.c.entity_uuid == "punch-waiting-for-employee"
            )
        ).scalar_one() == "DEFERRED"
    assert first.deferred >= 1

    backend.seed(
        "employees",
        missing_employee,
        {
            "matricule": "CSC-2099-889",
            "last_name": "Coulibaly",
            "first_name": "Seydou",
            "hire_date": "2024-03-01",
            "status": "ACTIVE",
            "created_at": "2026-01-01T00:00:00Z",
        },
        hlc="9999999999997:0001:autre-poste",
    )
    with transaction() as conn:
        engine.pull_only(conn)
    with connection() as conn:
        event = conn.execute(
            select(schema.attendance_events).where(
                schema.attendance_events.c.uuid == "punch-waiting-for-employee"
            )
        ).one_or_none()
    assert event is not None
    assert event.employee_uuid == missing_employee


def test_equal_timestamp_pages_are_stable_and_duplicate_safe(synced) -> None:
    _context, backend, engine, _employee_uuid = synced
    timestamp = "2026-02-01T00:00:00+00:00"
    total = 405
    for index in range(total):
        uuid = f"holiday-tie-{index:04d}"
        backend.seed(
            "holidays",
            uuid,
            {
                "holiday_date": f"2099-{index:04d}",
                "label": uuid,
                "created_at": "2026-01-01T00:00:00Z",
            },
            hlc=f"{index + 1:012d}:0001:remote",
        )
        backend.store["holidays"][uuid]["serverUpdatedAt"] = timestamp

    with transaction() as conn:
        first = engine.pull_only(conn)
    with transaction() as conn:
        second = engine.pull_only(conn)
    with transaction() as conn:
        third = engine.pull_only(conn)
    with connection() as conn:
        count = conn.execute(
            select(schema.holidays.c.uuid).where(
                schema.holidays.c.uuid.like("holiday-tie-%")
            )
        ).all()

    assert first.pulled == 400
    assert second.pulled == 5
    assert third.pulled == 0
    assert len(count) == total


def test_explicit_replay_fetches_and_applies_a_corrected_rejection(synced) -> None:
    _context, backend, engine, _employee_uuid = synced
    backend.seed(
        "employees",
        "employee-replay",
        {
            "matricule": "CSC-2099-890",
            "first_name": "Fatoumata",
            "hire_date": "2024-03-01",
            "status": "ACTIVE",
            "created_at": "2026-01-01T00:00:00Z",
        },
        hlc="9999999999998:0001:autre-poste",
    )
    with transaction() as conn:
        rejected = engine.pull_only(conn)
    assert rejected.failures >= 1
    with transaction() as conn:
        conn.execute(
            schema.sync_inbox.delete().where(
                schema.sync_inbox.c.entity_uuid == "employee-replay"
            )
        )

    source = backend.store["employees"]["employee-replay"]
    source["last_name"] = "Diarra"
    source["hlc"] = "9999999999999:0001:autre-poste"
    source["serverUpdatedAt"] = backend._tick()
    with transaction() as conn:
        replay = engine.replay_rejected(conn, "employees", "employee-replay")
    with connection() as conn:
        employee = conn.execute(
            select(schema.employees).where(schema.employees.c.uuid == "employee-replay")
        ).one_or_none()

    assert replay.pulled == 1
    assert employee is not None
    assert employee.last_name == "Diarra"


def test_face_encoding_bytes_survive_durable_inbox(synced) -> None:
    _context, backend, engine, employee_uuid = synced
    expected_cipher = b"\x00\x01\x80face-cipher"
    backend.seed(
        "face_encodings",
        "face-encoding-inbox",
        {
            "employee_uuid": employee_uuid,
            "engine": "test-engine",
            "model_version": "1",
            "dimensions": 2,
            "encoding_cipher": expected_cipher,
            "encoding_nonce": b"nonce",
            "encoding_tag": b"tag",
            "key_id": "test-key",
            "captured_at": "2026-01-01T00:00:00Z",
            "created_at": "2026-01-01T00:00:00Z",
        },
        hlc="9999999999997:0002:autre-poste",
    )

    with transaction() as conn:
        report = engine.pull_only(conn)
    with connection() as conn:
        encoding = conn.execute(
            select(schema.face_encodings).where(
                schema.face_encodings.c.uuid == "face-encoding-inbox"
            )
        ).one_or_none()

    assert report.failures == 0
    assert encoding is not None
    assert encoding.encoding_cipher == expected_cipher


def test_sync_order_places_each_remote_foreign_key_parent_first() -> None:
    from cscom.sync.backend import SYNC_ORDER

    positions = {table: index for index, table in enumerate(SYNC_ORDER)}
    for table_name in SYNC_ORDER:
        table = schema.metadata.tables[table_name]
        for foreign_key in table.foreign_keys:
            parent = foreign_key.column.table.name
            if parent in positions and parent != table_name:
                assert positions[parent] < positions[table_name], (
                    f"{parent} doit être tiré avant {table_name}"
                )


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


def test_newer_remote_wins_over_a_local_edit_dated_in_iso(synced) -> None:
    """Une modification locale (datée en ISO) ne bloque pas une version centrale plus récente.

    Les écritures locales datent ``updated_at`` en ISO (« 2026-… ») et la base
    centrale en HLC (« 1796…:00000:… »). Comparées comme du texte, la date
    locale gagnait toujours : le poste ignorait la version centrale à vie.
    """
    from datetime import timedelta

    from sqlalchemy import update

    from cscom.core.clock import utc_iso, utc_now

    context, backend, engine, employee_uuid = synced

    with transaction() as conn:
        engine.run_cycle(conn)
        conn.execute(
            update(schema.employees)
            .where(schema.employees.c.uuid == employee_uuid)
            .values(updated_at=utc_iso(utc_now() - timedelta(minutes=5)))
        )
    with connection() as conn:
        local = conn.execute(
            select(schema.employees).where(schema.employees.c.uuid == employee_uuid)
        ).one()

    one_minute_ago = int((utc_now() - timedelta(minutes=1)).timestamp() * 1000)
    backend.seed(
        "employees",
        employee_uuid,
        {**{k: v for k, v in local._mapping.items() if k != "uuid"}, "phone": "+223 70 00 00 00"},
        hlc=f"{one_minute_ago:013d}:00000:autre-poste",
    )

    with transaction() as conn:
        engine.run_cycle(conn)

    with connection() as conn:
        after = conn.execute(
            select(schema.employees).where(schema.employees.c.uuid == employee_uuid)
        ).one()
    assert after.phone == "+223 70 00 00 00"
