"""Moteur de synchronisation : envoi, tirage, résolution des conflits.

Trois niveaux de résolution, décrits dans docs/03-mongodb-sync.md §3 :

1. **Ajout seul** — pointages, journal des congés, journal d'audit. Aucun
   conflit possible : on insère, et un doublon signifie « déjà reçu ».
2. **Dernier écrivain gagne, comparé par horloge logique** — référentiels,
   fiches employés. Le HLC est monotone, donc une machine dont la date est
   fausse ne peut pas écraser le travail des autres.
3. **Arbitrage humain** — comptes, demandes de congé, plannings publiés. La
   version distante est appliquée pour que tous les postes convergent, la
   version locale est conservée intacte dans ``sync_conflicts``.
"""

from __future__ import annotations

import base64
import json
from dataclasses import dataclass, field

from sqlalchemy import insert, select, update
from sqlalchemy.engine import Connection
from sqlalchemy.exc import IntegrityError

from cscom.core.clock import hlc_order_key, utc_iso
from cscom.core.enums import AuditCategory, OutboxStatus, Severity
from cscom.data import schema
from cscom.data.repositories.audit_repo import AuditEntry, AuditRepository
from cscom.data.repositories.base_repo import WriteContext, new_uuid
from cscom.sync.backend import (
    APPEND_ONLY,
    MANUAL_RESOLUTION,
    SYNC_ORDER,
    RemoteDocument,
    SyncBackend,
    encode_pull_cursor,
)

PULL_BATCH = 400
PUSH_BATCH = 200

# Référentiels identifiés par un code unique. Deux postes qui les créent chacun
# de leur côté produisent des « jumeaux » : même code, uuid différent. La base
# locale n'en garde qu'un ; les références vers l'autre sont traduites vers
# celui-ci, sans quoi un employé rattaché au jumeau perdrait son service.
TWIN_KEYS: dict[str, str] = {
    "services": "code",
    "positions": "code",
    "leave_types": "code",
    "shift_types": "code",
}
_TWIN_NOTE = "Doublon d'un référentiel local de même code : références traduites."

# Génération de relecture. Les versions antérieures à la 2 comparaient les
# horodatages ISO et HLC comme du texte : une modification centrale plus
# récente pouvait être jugée ancienne, marquée traitée et jamais rejouée. Un
# poste mis à jour relit donc une fois tout le central avec le moteur corrigé.
RESYNC_GENERATION = "3"
_RESYNC_MARKER = "__resync__"


@dataclass(slots=True)
class SyncReport:
    """Ce qu'un cycle a effectivement fait."""

    pushed: int = 0
    pulled: int = 0
    conflicts: int = 0
    failures: int = 0
    deferred: int = 0
    errors: list[str] = field(default_factory=list)

    @property
    def did_something(self) -> bool:
        return bool(self.pushed or self.pulled or self.conflicts or self.deferred)

    def summary(self) -> str:
        if not self.did_something and not self.errors:
            return "Rien à synchroniser."
        parts = []
        if self.pushed:
            parts.append(f"{self.pushed} envoyé(s)")
        if self.pulled:
            parts.append(f"{self.pulled} reçu(s)")
        if self.conflicts:
            parts.append(f"{self.conflicts} conflit(s)")
        if self.failures:
            parts.append(f"{self.failures} écriture(s) refusée(s)")
        if self.deferred:
            parts.append(f"{self.deferred} document(s) en attente de dépendance")
        if self.errors:
            parts.append(f"{len(self.errors)} erreur(s)")
        return " · ".join(parts) or "Rien à synchroniser."


class SyncEngine:
    def __init__(self, backend: SyncBackend, context: WriteContext) -> None:
        self.backend = backend
        self.ctx = context
        self.audit = AuditRepository(context)

    # --- Cycle complet -------------------------------------------------------

    def run_cycle(self, conn: Connection) -> SyncReport:
        """Un tour complet : tirage puis envoi.

        Le tirage passe en premier pour que l'envoi parte d'un état à jour et
        détecte moins de conflits inutiles.
        """
        report = SyncReport()
        _ensure_resync(conn)
        for table in SYNC_ORDER:
            try:
                self._pull_table(conn, table, report)
            except Exception as exc:  # une table en échec n'arrête pas les autres
                report.errors.append(f"{table} (réception) : {exc}")
                report.failures += 1

        _absorb_rejected_twins(conn)
        self._retry_deferred(conn, report)
        try:
            self._push_pending(conn, report)
        except Exception as exc:
            report.errors.append(f"envoi : {exc}")
            report.failures += 1

        return report

    def push_only(self, conn: Connection) -> SyncReport:
        """Envoi seul, sans lire quoi que ce soit.

        C'est le cycle courant : un pointage vient d'être enregistré et doit
        partir. Il ne coûte qu'un seul aller-retour, contre vingt-sept pour un
        cycle complet.
        """
        report = SyncReport()
        try:
            self._push_pending(conn, report)
        except Exception as exc:
            report.errors.append(f"envoi : {exc}")
            report.failures += 1
        return report

    def pull_only(self, conn: Connection) -> SyncReport:
        """Receive central changes without a user session; never flush the outbox."""
        report = SyncReport()
        _ensure_resync(conn)
        for table in SYNC_ORDER:
            try:
                self._pull_table(conn, table, report)
            except Exception as exc:
                report.errors.append(f"{table} (réception) : {exc}")
                report.failures += 1
        _absorb_rejected_twins(conn)
        self._retry_deferred(conn, report)
        return report

    # --- Tirage --------------------------------------------------------------

    def _pull_table(self, conn: Connection, table: str, report: SyncReport) -> None:
        cursor = self._cursor(conn, table)
        documents = self.backend.pull(table, cursor, PULL_BATCH)
        for document in documents:
            self._stage_document(conn, document)

        if documents:
            last = documents[-1]
            self._save_cursor(
                conn, table, encode_pull_cursor(last.server_updated_at, last.uuid)
            )

        self._process_inbox(conn, report, collection=table)

    def replay_rejected(
        self, conn: Connection, collection: str, entity_uuid: str
    ) -> SyncReport:
        """Explicitly re-fetch and retry one rejected source document."""
        return self._replay_source_document(
            conn, collection, entity_uuid, require_rejection=True
        )

    def replay_dependency(
        self, conn: Connection, collection: str, entity_uuid: str
    ) -> SyncReport:
        """Explicitly fetch one known parent whose cursor may already have passed."""
        return self._replay_source_document(
            conn, collection, entity_uuid, require_rejection=False
        )

    def _replay_source_document(
        self,
        conn: Connection,
        collection: str,
        entity_uuid: str,
        *,
        require_rejection: bool,
    ) -> SyncReport:
        if collection not in SYNC_ORDER:
            raise ValueError(f"Collection de synchronisation inconnue : {collection}")
        if require_rejection:
            self._require_known_rejection(conn, collection, entity_uuid)

        document = self.backend.fetch_document(collection, entity_uuid)
        if document is None:
            raise LookupError(
                f"Le document central {collection}/{entity_uuid} n'existe plus."
            )
        if document.table != collection or document.uuid != entity_uuid:
            raise ValueError("Le backend a retourné un document différent de la cible demandée.")
        self._stage_document(conn, document)
        conn.execute(
            update(schema.sync_inbox)
            .where(
                schema.sync_inbox.c.collection == collection,
                schema.sync_inbox.c.entity_uuid == entity_uuid,
                schema.sync_inbox.c.server_updated_at == document.server_updated_at,
                schema.sync_inbox.c.hlc == document.hlc,
            )
            .values(
                status="PENDING",
                last_error=None,
                payload_json=_serialize_document(document),
                updated_at=utc_iso(),
            )
        )
        report = SyncReport()
        self._process_inbox(conn, report, collection=collection)
        self._retry_deferred(conn, report)
        return report

    def _require_known_rejection(
        self, conn: Connection, collection: str, entity_uuid: str
    ) -> None:
        inbox_rejection = conn.execute(
            select(schema.sync_inbox.c.id)
            .where(
                schema.sync_inbox.c.collection == collection,
                schema.sync_inbox.c.entity_uuid == entity_uuid,
                schema.sync_inbox.c.status == "REJECTED",
            )
            .limit(1)
        ).first()
        historical_rejection = conn.execute(
            select(schema.audit_logs.c.uuid)
            .where(
                schema.audit_logs.c.action == "sync.document_rejected",
                schema.audit_logs.c.entity_type == collection,
                schema.audit_logs.c.entity_uuid == entity_uuid,
            )
            .limit(1)
        ).first()
        if inbox_rejection is None and historical_rejection is None:
            raise LookupError(
                f"Aucun rejet connu pour {collection}/{entity_uuid}."
            )

    def _stage_document(self, conn: Connection, document: RemoteDocument) -> None:
        key = (
            schema.sync_inbox.c.collection == document.table,
            schema.sync_inbox.c.entity_uuid == document.uuid,
            schema.sync_inbox.c.server_updated_at == document.server_updated_at,
            schema.sync_inbox.c.hlc == document.hlc,
        )
        existing = conn.execute(
            select(schema.sync_inbox.c.id).where(*key)
        ).scalar_one_or_none()
        if existing is not None:
            return
        now = utc_iso()
        conn.execute(
            insert(schema.sync_inbox),
            {
                "collection": document.table,
                "entity_uuid": document.uuid,
                "server_updated_at": document.server_updated_at,
                "hlc": document.hlc,
                "payload_json": _serialize_document(document),
                "status": "PENDING",
                "attempts": 0,
                "last_error": None,
                "first_seen_at": now,
                "updated_at": now,
            },
        )

    def _process_inbox(
        self, conn: Connection, report: SyncReport, *, collection: str | None = None
    ) -> int:
        statement = (
            select(schema.sync_inbox)
            .where(schema.sync_inbox.c.status.in_(("PENDING", "DEFERRED")))
            .order_by(schema.sync_inbox.c.collection, schema.sync_inbox.c.id)
        )
        if collection is not None:
            statement = statement.where(schema.sync_inbox.c.collection == collection)

        progressed = 0
        for row in conn.execute(statement).all():
            document = _document_from_inbox(row)
            try:
                with conn.begin_nested():
                    outcome = self._apply_remote(conn, document)
            except Exception as exc:
                report.failures += 1
                safe_error = _safe_error(exc)
                report.errors.append(f"{row.collection}/{row.entity_uuid} : {safe_error}")
                self._log_rejected(conn, document, exc)
                outcome = "rejected"
                error = safe_error
            else:
                missing = self._missing_foreign_keys(conn, document)
                error = (
                    "Références étrangères en attente : " + ", ".join(missing)
                    if outcome == "deferred"
                    else _TWIN_NOTE
                    if outcome == "twin"
                    else None
                )

            next_status = {
                "applied": "APPLIED",
                "skipped": "APPLIED",
                "twin": "APPLIED",
                "conflict": "CONFLICT",
                "deferred": "DEFERRED",
                "rejected": "REJECTED",
            }[outcome]
            # Un jumeau garde son contenu : son code sert à traduire les
            # références qui le désignent.
            keep_payload = outcome == "twin" or next_status not in {"APPLIED", "CONFLICT"}
            if outcome == "applied":
                report.pulled += 1
            elif outcome == "conflict":
                report.conflicts += 1

            conn.execute(
                update(schema.sync_inbox)
                .where(schema.sync_inbox.c.id == row.id)
                .values(
                    status=next_status,
                    attempts=schema.sync_inbox.c.attempts + 1,
                    last_error=error,
                    payload_json=row.payload_json if keep_payload else "{}",
                    updated_at=utc_iso(),
                )
            )
            if next_status != "DEFERRED":
                progressed += 1
        return progressed

    def _retry_deferred(self, conn: Connection, report: SyncReport) -> None:
        while True:
            progressed = 0
            for table in SYNC_ORDER:
                progressed += self._process_inbox(conn, report, collection=table)
            if not progressed:
                break
        _restore_reassigned_matricules(conn)
        _drop_orphans_of_deleted_employees(conn)

        from sqlalchemy import func

        report.deferred = conn.execute(
            select(func.count())
            .select_from(schema.sync_inbox)
            .where(schema.sync_inbox.c.status == "DEFERRED")
        ).scalar_one()

    def _resolve_matricule_clash(
        self, conn: Connection, document: RemoteDocument, values: dict
    ) -> None:
        """Renumérote un employé dont le matricule est déjà pris ici.

        Deux postes hors ligne attribuent chacun le premier numéro libre de
        leur propre base : ils produisent le même. Sans ce rattrapage, la
        contrainte d'unicité rejetterait l'employé reçu — et cet agent
        n'existerait tout simplement pas sur ce poste.

        Le matricule est un libellé, pas une identité : l'identité est l'uuid,
        identique partout. On peut donc renuméroter sans rien casser. La
        modification est journalisée, parce qu'un matricule qui change tout
        seul doit pouvoir s'expliquer.
        """
        from cscom.data.repositories.employee_repo import EmployeeRepository

        matricule = values.get("matricule")
        if not matricule:
            return

        employees = EmployeeRepository(self.ctx)
        holder = conn.execute(
            select(schema.employees.c.uuid).where(
                schema.employees.c.matricule == matricule
            )
        ).scalar()

        if holder is None or holder == document.uuid:
            return  # libre, ou déjà le nôtre

        year = _year_of(matricule)
        replacement = employees.next_matricule(conn, year)
        values["matricule"] = replacement

        self.audit.write(
            conn,
            AuditEntry(
                category=AuditCategory.SYNC,
                action="sync.matricule_reassigned",
                message=(
                    f"Matricule {matricule} déjà attribué sur ce poste : "
                    f"l'employé reçu prend {replacement}."
                ),
                severity=Severity.WARNING,
                entity_type="employees",
                entity_uuid=document.uuid,
                entity_label=replacement,
                details={"was": matricule, "now": replacement, "held_by": holder},
            ),
        )

    def _log_rejected(
        self, conn: Connection, document: RemoteDocument, error: Exception
    ) -> None:
        """Journalise un document distant refusé localement."""
        self.audit.write(
            conn,
            AuditEntry(
                category=AuditCategory.SYNC,
                action="sync.document_rejected",
                message=(
                    f"Enregistrement distant refusé sur {document.table} "
                    f"({document.uuid}) : il n'a pas pu être appliqué localement."
                ),
                severity=Severity.ERROR,
                entity_type=document.table,
                entity_uuid=document.uuid,
                details={"error": _safe_error(error), "hlc": document.hlc},
            ),
        )

    def _apply_remote(self, conn: Connection, document: RemoteDocument) -> str:
        table = _table_of(document.table)
        if table is None:
            raise ValueError(f"Collection locale inconnue : {document.table}")

        local = conn.execute(
            select(table).where(table.c.uuid == document.uuid)
        ).one_or_none()

        values = _to_local(document, table)
        _translate_twins(conn, table, values)
        remote_hlc = document.hlc or ""

        if local is None and _local_twin(conn, document.table, document.uuid, values):
            return "twin"

        if local is not None:
            local_hlc = getattr(local, "updated_at", "") or ""
            if remote_hlc == local_hlc:
                return _restore_optional_foreign_keys(conn, table, local, values)
            if hlc_order_key(remote_hlc) <= hlc_order_key(local_hlc):
                return "skipped"

        missing_required, missing_optional = _foreign_key_gaps(conn, table, values)
        if missing_required:
            return "deferred"

        if local is None:
            if document.table == "employees":
                self._resolve_matricule_clash(conn, document, values)
            insert_values = dict(values)
            for column_name, _target in missing_optional:
                insert_values[column_name] = None
            conn.execute(insert(table), {"uuid": document.uuid, **insert_values})
            return "deferred" if missing_optional else "applied"

        if missing_optional:
            return "deferred"

        if document.table in APPEND_ONLY:
            # Un fait déjà connu n'a pas à être réécrit.
            return "skipped"

        if hlc_order_key(remote_hlc) <= hlc_order_key(local_hlc):
            return "skipped"

        if document.table == "employees" and values.get("matricule"):
            holder = conn.execute(
                select(schema.employees.c.uuid).where(
                    schema.employees.c.matricule == values["matricule"],
                    schema.employees.c.deleted_at.is_(None),
                    schema.employees.c.uuid != document.uuid,
                )
            ).scalar()
            if holder is not None:
                # Matricule encore pris ici : on garde le numéro local plutôt
                # que de refuser toute la fiche.
                values["matricule"] = local.matricule

        if not _materially_differs(local, values):
            # Notre propre écriture qui revient du central : rien à appliquer,
            # on adopte seulement son horodatage HLC.
            conn.execute(
                update(table)
                .where(table.c.uuid == document.uuid)
                .values(updated_at=values["updated_at"])
            )
            return "skipped"

        if (
            document.table in MANUAL_RESOLUTION or _has_pending_local_write(conn, document)
        ) and _materially_differs(local, values):
            self._record_conflict(conn, document, local, values)
            # On applique quand même le distant : tous les postes doivent
            # afficher la même chose en attendant l'arbitrage.
            conn.execute(update(table).where(table.c.uuid == document.uuid).values(**values))
            return "conflict"

        conn.execute(update(table).where(table.c.uuid == document.uuid).values(**values))
        return "applied"

    def _missing_foreign_keys(
        self, conn: Connection, document: RemoteDocument
    ) -> list[str]:
        table = _table_of(document.table)
        if table is None:
            return [f"collection inconnue: {document.table}"]
        values = _to_local(document, table)
        _translate_twins(conn, table, values)
        required, optional = _foreign_key_gaps(conn, table, values)
        return [
            f"{column}={value}"
            for column, value in (*required, *optional)
        ]

    def _record_conflict(
        self, conn: Connection, document: RemoteDocument, local, values: dict
    ) -> None:
        conn.execute(
            insert(schema.sync_conflicts),
            {
                "uuid": new_uuid(),
                "entity_table": document.table,
                "entity_uuid": document.uuid,
                "entity_label": _label_of(local),
                "local_json": json.dumps(_row_to_dict(local), ensure_ascii=False, default=str),
                "remote_json": json.dumps(values, ensure_ascii=False, default=str),
                "local_hlc": getattr(local, "updated_at", "") or "",
                "remote_hlc": document.hlc or "",
                "conflict_fields": json.dumps(
                    _differing_fields(local, values), ensure_ascii=False
                ),
                "detected_at": utc_iso(),
                "resolution": "PENDING",
                "resolved_by": None,
                "resolved_at": None,
                "resolution_note": None,
            },
        )
        self.audit.write(
            conn,
            AuditEntry(
                category=AuditCategory.SYNC,
                action="sync.conflict",
                message=(
                    f"Conflit de synchronisation sur {document.table} "
                    f"({_label_of(local) or document.uuid})."
                ),
                severity=Severity.WARNING,
                entity_type=document.table,
                entity_uuid=document.uuid,
            ),
        )

    # --- Envoi ---------------------------------------------------------------

    def _push_pending(self, conn: Connection, report: SyncReport) -> None:
        rows = conn.execute(
            select(schema.sync_outbox)
            .where(
                schema.sync_outbox.c.status.in_(
                    (OutboxStatus.PENDING.value, OutboxStatus.FAILED.value)
                )
            )
            .order_by(schema.sync_outbox.c.id)
            .limit(PUSH_BATCH)
        ).all()

        for row in rows:
            payload = json.loads(row.payload_json)
            result = self.backend.push(
                row.entity_table, row.entity_uuid, payload, row.hlc
            )

            if result.applied:
                self._mark(conn, row.id, OutboxStatus.SENT)
                report.pushed += 1
            elif result.conflict:
                # Le distant est plus récent : le prochain tirage l'apportera.
                self._mark(conn, row.id, OutboxStatus.CONFLICT, "Version distante plus récente.")
                report.conflicts += 1
            else:
                self._mark(
                    conn, row.id, OutboxStatus.FAILED, result.error or "Envoi impossible."
                )
                report.failures += 1

    def _mark(
        self, conn: Connection, entry_id: int, status: OutboxStatus, error: str | None = None
    ) -> None:
        values: dict = {"status": status.value, "last_error": error}
        if status is OutboxStatus.SENT:
            values["sent_at"] = utc_iso()
        else:
            values["attempts"] = schema.sync_outbox.c.attempts + 1
        conn.execute(
            update(schema.sync_outbox)
            .where(schema.sync_outbox.c.id == entry_id)
            .values(**values)
        )

    # --- Curseurs ------------------------------------------------------------

    def _cursor(self, conn: Connection, table: str) -> str | None:
        row = conn.execute(
            select(schema.sync_state.c.last_pull_cursor).where(
                schema.sync_state.c.collection == table
            )
        ).one_or_none()
        return row[0] if row else None

    def _save_cursor(self, conn: Connection, table: str, cursor: str | None) -> None:
        exists = conn.execute(
            select(schema.sync_state.c.collection).where(
                schema.sync_state.c.collection == table
            )
        ).one_or_none()
        values = {
            "last_pull_cursor": cursor,
            "last_pull_at": utc_iso(),
            "updated_at": utc_iso(),
        }
        if exists is None:
            conn.execute(
                insert(schema.sync_state), {"collection": table, "pending_count": 0, **values}
            )
        else:
            conn.execute(
                update(schema.sync_state)
                .where(schema.sync_state.c.collection == table)
                .values(**values)
            )


# --- Résolution manuelle ------------------------------------------------------

def pending_conflicts(conn: Connection) -> list:
    return list(
        conn.execute(
            select(schema.sync_conflicts)
            .where(schema.sync_conflicts.c.resolution.in_((None, "PENDING")))
            .order_by(schema.sync_conflicts.c.detected_at.desc())
        ).all()
    )


def count_conflicts(conn: Connection) -> int:
    from sqlalchemy import func

    return conn.execute(
        select(func.count())
        .select_from(schema.sync_conflicts)
        .where(schema.sync_conflicts.c.resolution.in_((None, "PENDING")))
    ).scalar_one()


def resolve_conflict(
    conn: Connection,
    context: WriteContext,
    conflict_uuid: str,
    choice: str,
    note: str,
) -> None:
    """Arbitre un conflit. ``choice`` vaut LOCAL ou REMOTE."""
    row = conn.execute(
        select(schema.sync_conflicts).where(schema.sync_conflicts.c.uuid == conflict_uuid)
    ).one()

    if choice == "LOCAL":
        table = _table_of(row.entity_table)
        if table is not None:
            values = json.loads(row.local_json)
            values.pop("uuid", None)
            # Nouvelle horloge : la version retenue doit gagner au prochain envoi.
            values["updated_at"] = str(context.clock.now())
            conn.execute(
                update(table).where(table.c.uuid == row.entity_uuid).values(**values)
            )
            _requeue(conn, context, row.entity_table, row.entity_uuid, values)

    conn.execute(
        update(schema.sync_conflicts)
        .where(schema.sync_conflicts.c.uuid == conflict_uuid)
        .values(
            resolution=choice,
            resolved_by=context.user_uuid,
            resolved_at=utc_iso(),
            resolution_note=note,
        )
    )

    AuditRepository(context).write(
        conn,
        AuditEntry(
            category=AuditCategory.SYNC,
            action="sync.resolve_conflict",
            message=(
                f"Conflit résolu sur {row.entity_table} : version "
                f"{'locale' if choice == 'LOCAL' else 'distante'} retenue."
            ),
            severity=Severity.WARNING,
            entity_type=row.entity_table,
            entity_uuid=row.entity_uuid,
            justification=note,
        ),
    )


def _requeue(
    conn: Connection, context: WriteContext, table_name: str, uuid: str, values: dict
) -> None:
    conn.execute(
        insert(schema.sync_outbox),
        {
            "entity_table": table_name,
            "entity_uuid": uuid,
            "operation": "UPSERT",
            "payload_json": json.dumps(values, ensure_ascii=False, default=str),
            "base_rev": int(values.get("rev", 1)),
            "hlc": values.get("updated_at", str(context.clock.now())),
            "status": OutboxStatus.PENDING.value,
            "attempts": 0,
            "created_at": utc_iso(),
        },
    )


# --- Utilitaires --------------------------------------------------------------

def _year_of(matricule: str) -> int:
    """Année inscrite dans un matricule ``CSC-AAAA-NNN``."""
    from cscom.core.clock import local_today

    parts = matricule.split("-")
    if len(parts) >= 2 and parts[1].isdigit():
        return int(parts[1])
    return local_today().year


def _table_of(name: str):
    return schema.metadata.tables.get(name)


def _document_from_inbox(row) -> RemoteDocument:
    payload = json.loads(row.payload_json, object_hook=_json_object_hook)
    return RemoteDocument(
        table=row.collection,
        uuid=row.entity_uuid,
        data=payload["data"],
        hlc=row.hlc,
        server_updated_at=row.server_updated_at,
        deleted=bool(payload.get("deleted", False)),
    )


def _safe_error(error: Exception) -> str:
    if isinstance(error, IntegrityError):
        return "La base locale a refusé la contrainte du document distant."
    message = str(error).split("[SQL:", 1)[0].strip()
    return f"{type(error).__name__}: {message[:200]}"


def _serialize_document(document: RemoteDocument) -> str:
    return json.dumps(
        {"data": document.data, "deleted": document.deleted},
        ensure_ascii=False,
        default=_json_default,
    )


def _json_default(value):
    from datetime import datetime

    if isinstance(value, bytes):
        return {"__b64__": base64.b64encode(value).decode("ascii")}
    if isinstance(value, datetime):
        return value.isoformat()
    raise TypeError(f"Valeur non sérialisable dans l'inbox : {type(value).__name__}")


def _json_object_hook(value: dict):
    if set(value) == {"__b64__"} and isinstance(value["__b64__"], str):
        return base64.b64decode(value["__b64__"], validate=True)
    return value


def _local_twin(conn: Connection, table_name: str, uuid: str, values: dict) -> str | None:
    """Uuid de l'exemplaire local portant le même code, s'il en existe un autre."""
    key = TWIN_KEYS.get(table_name)
    table = _table_of(table_name)
    if key is None or table is None or values.get("deleted_at"):
        return None
    code = values.get(key)
    if not code:
        return None
    return conn.execute(
        select(table.c.uuid).where(
            table.c[key] == code,
            table.c.deleted_at.is_(None),
            table.c.uuid != uuid,
        )
    ).scalar()


def _twin_alias(conn: Connection, table_name: str, reference: str) -> str | None:
    """Traduit l'uuid d'un jumeau reçu du central vers l'exemplaire local."""
    if table_name not in TWIN_KEYS:
        return None
    payload = conn.execute(
        select(schema.sync_inbox.c.payload_json)
        .where(
            schema.sync_inbox.c.collection == table_name,
            schema.sync_inbox.c.entity_uuid == reference,
            schema.sync_inbox.c.payload_json != "{}",
        )
        .order_by(schema.sync_inbox.c.id.desc())
        .limit(1)
    ).scalar()
    if payload is None:
        return None
    data = json.loads(payload, object_hook=_json_object_hook).get("data") or {}
    return _local_twin(conn, table_name, reference, {**data, "deleted_at": None})


def _translate_twins(conn: Connection, table, values: dict) -> None:
    """Remplace en place les références vers un jumeau par l'exemplaire local."""
    for foreign_key in table.foreign_keys:
        target = foreign_key.column
        if target.table.name not in TWIN_KEYS:
            continue
        column_name = foreign_key.parent.name
        reference = values.get(column_name)
        if reference is None:
            continue
        if conn.execute(select(target).where(target == reference)).first() is not None:
            continue
        alias = _twin_alias(conn, target.table.name, reference)
        if alias is not None:
            values[column_name] = alias


def _absorb_rejected_twins(conn: Connection) -> None:
    """Reclasse les jumeaux refusés par une version antérieure du moteur.

    Ils restaient en erreur alors qu'ils ne sont que des doublons : leur
    contenu est conservé pour la traduction des références.
    """
    rows = conn.execute(
        select(
            schema.sync_inbox.c.id,
            schema.sync_inbox.c.collection,
            schema.sync_inbox.c.entity_uuid,
            schema.sync_inbox.c.payload_json,
        ).where(
            schema.sync_inbox.c.status == "REJECTED",
            schema.sync_inbox.c.collection.in_(tuple(TWIN_KEYS)),
        )
    ).all()
    for row in rows:
        try:
            data = json.loads(row.payload_json, object_hook=_json_object_hook).get("data") or {}
        except (ValueError, AttributeError):
            continue
        if _local_twin(conn, row.collection, row.entity_uuid, data) is None:
            continue
        conn.execute(
            update(schema.sync_inbox)
            .where(schema.sync_inbox.c.id == row.id)
            .values(status="APPLIED", last_error=_TWIN_NOTE, updated_at=utc_iso())
        )


def _restore_reassigned_matricules(conn: Connection) -> None:
    """Rend leur matricule central aux employés renumérotés ici, une fois libre.

    ``_resolve_matricule_clash`` renumérote un employé reçu quand son matricule
    est déjà pris sur ce poste, et le journalise. Dès que le doublon est levé
    (fiche renommée au central, par exemple), l'employé retrouve son numéro :
    tous les postes doivent afficher, et imprimer, le même matricule.
    """
    logs = schema.audit_logs
    employees = schema.employees
    rows = conn.execute(
        select(logs.c.entity_uuid, logs.c.details_json)
        .where(logs.c.action == "sync.matricule_reassigned")
        .order_by(logs.c.occurred_at)
    ).all()
    for row in rows:
        try:
            details = json.loads(row.details_json or "{}")
        except ValueError:
            continue
        was, now = details.get("was"), details.get("now")
        if not was or not now or row.entity_uuid is None:
            continue
        holder = conn.execute(
            select(employees.c.uuid).where(
                employees.c.matricule == was, employees.c.deleted_at.is_(None)
            )
        ).scalar()
        if holder is not None:
            continue
        conn.execute(
            update(employees)
            .where(employees.c.uuid == row.entity_uuid, employees.c.matricule == now)
            .values(matricule=was)
        )


def _ensure_resync(conn: Connection) -> None:
    """Relit tout le central une fois par génération du moteur.

    Les curseurs sont remis à zéro et l'historique déjà traité, vidé de son
    contenu, est effacé pour que chaque document soit de nouveau reçu et
    rejoué. Ce qui est en attente, refusé ou en conflit est conservé, comme les
    jumeaux dont le contenu sert à traduire les références.
    """
    state = schema.sync_state
    marker = conn.execute(
        select(state.c.last_pull_cursor).where(state.c.collection == _RESYNC_MARKER)
    ).scalar()
    if marker == RESYNC_GENERATION:
        return

    from sqlalchemy import delete

    conn.execute(
        update(state)
        .where(state.c.collection != _RESYNC_MARKER)
        .values(last_pull_cursor=None, updated_at=utc_iso())
    )
    conn.execute(
        delete(schema.sync_inbox).where(
            schema.sync_inbox.c.status == "APPLIED",
            schema.sync_inbox.c.payload_json == "{}",
        )
    )
    # Génération 3 : les documents refusés par une version antérieure (postes
    # sans « created_at », par exemple) ont droit à un nouvel essai.
    conn.execute(
        update(schema.sync_inbox)
        .where(
            schema.sync_inbox.c.status == "REJECTED",
            schema.sync_inbox.c.payload_json != "{}",
        )
        .values(status="PENDING", last_error=None, updated_at=utc_iso())
    )
    values = {"last_pull_cursor": RESYNC_GENERATION, "updated_at": utc_iso()}
    if marker is None:
        conn.execute(
            insert(state), {"collection": _RESYNC_MARKER, "pending_count": 0, **values}
        )
    else:
        conn.execute(update(state).where(state.c.collection == _RESYNC_MARKER).values(**values))


def _drop_orphans_of_deleted_employees(conn: Connection) -> int:
    """Classe les documents en attente qui ne concernent qu'une fiche supprimée.

    Exemple réel : l'horaire d'embauche de la fiche de test attendait un
    horaire qui n'existe nulle part. La fiche est supprimée ; ce document ne
    sera jamais utile et ne doit pas rester affiché « en attente » à vie.
    """
    inbox = schema.sync_inbox
    deleted = {
        uuid
        for (uuid,) in conn.execute(
            select(schema.employees.c.uuid).where(schema.employees.c.deleted_at.is_not(None))
        )
    }
    if not deleted:
        return 0
    dropped = 0
    for row_id, payload in conn.execute(
        select(inbox.c.id, inbox.c.payload_json).where(inbox.c.status == "DEFERRED")
    ).all():
        try:
            data = json.loads(payload or "{}")
        except ValueError:
            continue
        data = data.get("data", data) if isinstance(data, dict) else {}
        if data.get("employee_uuid") in deleted:
            conn.execute(
                update(inbox)
                .where(inbox.c.id == row_id)
                .values(
                    status="APPLIED",
                    last_error="Fiche supprimée : document sans objet, ignoré.",
                    updated_at=utc_iso(),
                )
            )
            dropped += 1
    return dropped


def _foreign_key_gaps(
    conn: Connection, table, values: dict
) -> tuple[list[tuple[str, object]], list[tuple[str, object]]]:
    required: list[tuple[str, object]] = []
    optional: list[tuple[str, object]] = []
    for foreign_key in table.foreign_keys:
        column_name = foreign_key.parent.name
        reference = values.get(column_name)
        if reference is None:
            continue
        target_column = foreign_key.column
        exists = conn.execute(
            select(target_column).where(target_column == reference)
        ).first()
        if exists is None:
            gap = (column_name, reference)
            (optional if foreign_key.parent.nullable else required).append(gap)
    return required, optional


def _has_pending_local_write(conn: Connection, document: RemoteDocument) -> bool:
    return (
        conn.execute(
            select(schema.sync_outbox.c.id)
            .where(
                schema.sync_outbox.c.entity_table == document.table,
                schema.sync_outbox.c.entity_uuid == document.uuid,
                schema.sync_outbox.c.status.in_(
                    (
                        OutboxStatus.PENDING.value,
                        OutboxStatus.FAILED.value,
                        OutboxStatus.IN_FLIGHT.value,
                    )
                ),
            )
            .limit(1)
        ).first()
        is not None
    )


def _restore_optional_foreign_keys(
    conn: Connection, table, local, values: dict
) -> str:
    updates = {}
    unresolved = False
    for foreign_key in table.foreign_keys:
        column_name = foreign_key.parent.name
        reference = values.get(column_name)
        if not foreign_key.parent.nullable or reference is None:
            continue
        if getattr(local, column_name) is not None:
            continue
        target_column = foreign_key.column
        exists = conn.execute(
            select(target_column).where(target_column == reference)
        ).first()
        if exists is None:
            unresolved = True
        else:
            updates[column_name] = reference

    if updates:
        conn.execute(
            update(table)
            .where(table.c.uuid == local.uuid)
            .values(**updates)
        )
    if unresolved:
        return "deferred"
    return "applied" if updates else "skipped"


def _to_local(document: RemoteDocument, table) -> dict:
    """Ne garde que les colonnes connues de la table locale.

    Un poste à jour peut recevoir des documents produits par une version plus
    récente de l'application : les champs inconnus sont ignorés plutôt que de
    faire échouer toute la synchronisation.
    """
    columns = {column.name for column in table.columns} - {"uuid"}
    values = {key: value for key, value in document.data.items() if key in columns}
    values["updated_at"] = document.hlc or values.get("updated_at") or utc_iso()
    if "created_at" in columns and not values.get("created_at"):
        # Les premiers documents de postes, écrits directement par l'API,
        # n'ont que « createdAt » : la colonne locale est obligatoire.
        created = document.data.get("createdAt") or document.server_updated_at
        values["created_at"] = str(created) if created else utc_iso()
    return values


def _row_to_dict(row) -> dict:
    return {key: value for key, value in row._mapping.items()}


_IGNORED_IN_COMPARISON = {"updated_at", "rev", "origin_device", "updated_by"}


def _differing_fields(local, remote: dict) -> list[str]:
    current = _row_to_dict(local)
    return sorted(
        key
        for key, value in remote.items()
        if key not in _IGNORED_IN_COMPARISON and current.get(key) != value
    )


def _materially_differs(local, remote: dict) -> bool:
    """Une divergence purement technique ne mérite pas d'arbitrage humain."""
    return bool(_differing_fields(local, remote))


def _label_of(row) -> str:
    for attribute in ("matricule", "reference", "username", "name", "label", "code"):
        value = getattr(row, attribute, None)
        if value:
            return str(value)
    return ""
