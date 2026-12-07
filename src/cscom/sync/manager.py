"""Fil de synchronisation : envoi immédiat, réception rapprochée.

Tout se passe dans un fil séparé — connexion, envoi, réception, webhooks.
L'agent au poste de pointage ne doit jamais attendre après le réseau.

**Le coût d'un cycle, et pourquoi il est découpé.** Un cycle complet passe par
l'API centrale : vérification du poste, lectures des collections et envoi des
modifications. Sur une liaison lente, ces requêtes occupent déjà plusieurs
secondes. Le faire toutes les secondes saturerait la liaison sans rien accélérer.

Trois décisions règlent le problème :

1. **La session HTTP reste ouverte.** `requests.Session` réutilise ses
   connexions TLS pendant la synchronisation.
2. **L'envoi est déclenché par l'écriture**, pas par l'horloge. Un pointage
   part dans la seconde. Quand rien ne bouge, il ne part rien : le contrôle
   « y a-t-il quelque chose à envoyer ? » est une lecture SQLite locale,
   gratuite.
3. **La réception garde son rythme**, plus rapproché qu'avant mais régulier :
   personne n'attend après elle.

**Hors ligne, rien n'est perdu ni oublié.** Tant qu'une écriture locale attend,
chaque tour vérifie si l'API répond ; l'envoi part dès qu'elle revient. Si la
session centrale manque (connexion faite hors ligne) ou a expiré (kiosque
allumé toute la nuit), elle est rouverte automatiquement : voir
``cscom.sync.central_session``.
"""

from __future__ import annotations

import json
import random
from collections.abc import Callable
from dataclasses import dataclass

from PyQt6.QtCore import QThread, pyqtSignal
from sqlalchemy import func, select

from cscom.core.enums import SyncStatus
from cscom.data import schema
from cscom.data.database import connection, transaction
from cscom.data.repositories.base_repo import WriteContext
from cscom.sync import pulse
from cscom.sync.api_backend import ApiBackend
from cscom.sync.backend import SyncBackend
from cscom.sync.engine import SyncEngine, count_conflicts

# Attente maximale avant de reconsidérer la situation. Un envoi demandé
# interrompt cette attente immédiatement.
TICK_SECONDS = 2.0

# Intervalle de réception. C'est la partie coûteuse (23 lectures) : assez
# rapprochée pour que les postes se voient vite, assez espacée pour ne pas
# saturer une liaison lente ni le palier gratuit d'Atlas.
PULL_SECONDS = 12.0

# Deux postes qui démarrent ensemble tireraient en même temps à chaque tour.
# Un décalage aléatoire les désynchronise.
PULL_JITTER = 3.0

# Vérification de l'approbation du poste : inutile à chaque cycle, l'état ne
# change qu'exceptionnellement.
DEVICE_CHECK_SECONDS = 300.0

# Mise en commun des clés (visages, badges) : à la connexion, puis de loin en
# loin pour recevoir celles d'un poste mis à jour entre-temps.
KEYS_SECONDS = 600.0

# Après un échec, on espace les tentatives sans jamais dépasser deux minutes :
# au-delà, un retour de réseau passerait inaperçu trop longtemps.
BACKOFF_SECONDS = (5, 15, 30, 60, 120)

# Délai minimal entre deux réouvertures de session centrale ratées : chaque
# essai est une vérification de mot de passe côté API.
RELOGIN_SECONDS = 60.0


@dataclass(frozen=True, slots=True)
class SyncSnapshot:
    """Ce que l'indicateur a besoin de savoir."""

    status: SyncStatus
    pending: int = 0
    conflicts: int = 0
    detail: str = ""


class SyncManager(QThread):
    """Envoi événementiel, réception périodique, connexion persistante."""

    stateChanged = pyqtSignal(object)  # SyncSnapshot
    keysChanged = pyqtSignal()  # trousseau enrichi : visages à relire

    def __init__(
        self,
        write_context: WriteContext,
        parent=None,
        *,
        user_token: str | None = None,
        relogin: Callable[[], str | None] | None = None,
    ) -> None:
        super().__init__(parent)
        self.ctx = write_context
        self._user_token = user_token
        self._relogin = relogin
        self._elapsed_since_relogin = RELOGIN_SECONDS
        self._running = False
        self._failures = 0

        self._backend: SyncBackend | None = None
        self._backend_url: str | None = None
        self._backend_token: str | None = None
        self._backend_user_token: str | None = None
        self._elapsed_since_pull = 0.0
        self._elapsed_since_device_check = 0.0
        self._elapsed_since_keys = KEYS_SECONDS
        self._device_ok = True
        self._next_pull_delay = PULL_SECONDS

    # --- Contrôle ------------------------------------------------------------

    def stop(self) -> None:
        self._running = False
        pulse.request_push()  # débloque l'attente en cours
        self.wait(8000)

    def request_now(self) -> None:
        """Force un cycle complet, réception comprise (bouton « Synchroniser »)."""
        self._elapsed_since_pull = PULL_SECONDS
        pulse.request_push()

    # --- Boucle --------------------------------------------------------------

    def run(self) -> None:
        self._running = True
        pulse.clear()
        self._emit_local_state()

        while self._running:
            woken = pulse.wait(TICK_SECONDS)
            if not self._running:
                break

            self._elapsed_since_pull += TICK_SECONDS
            self._elapsed_since_device_check += TICK_SECONDS
            self._elapsed_since_relogin += TICK_SECONDS
            self._elapsed_since_keys += TICK_SECONDS

            try:
                self._tick(force_push=woken)
            except Exception as error:  # jamais laisser mourir le fil
                self._failures += 1
                self._emit_error(str(error))

        self._disconnect()
        self._running = False

    def _tick(self, *, force_push: bool) -> None:
        pending, conflicts = self._counts()
        due_for_pull = self._elapsed_since_pull >= self._next_pull_delay

        # Rien à envoyer, rien à recevoir : on ne touche pas au réseau.
        if not pending and not force_push and not due_for_pull:
            self._flush_discord()
            return

        api_url, token = self._api_settings()
        if not api_url:
            self._disconnect()
            # Sans adresse configurée, l'application fonctionne en local et
            # conserve tout : ce n'est pas une panne, c'est un état normal.
            self._emit(
                SyncStatus.OFFLINE, pending, conflicts, "base centrale non configurée"
            )
            self._flush_discord()
            self._elapsed_since_pull = 0.0
            return

        backend = self._connect(api_url, token, self._user_token)
        if backend is None:
            self._emit(SyncStatus.OFFLINE, pending, conflicts, "pas de connexion")
            self._flush_discord()
            return

        if not self._check_device(backend):
            self._emit(
                SyncStatus.BLOCKED, pending, conflicts, "ce poste n'est pas approuvé"
            )
            return

        self._share_keys(backend)

        if pending and not self._user_token and self._reopen_session():
            backend = self._connect(api_url, token, self._user_token)
            if backend is None:
                self._emit(SyncStatus.OFFLINE, pending, conflicts, "pas de connexion")
                return

        self._emit(SyncStatus.SYNCING, pending, conflicts)
        engine = SyncEngine(backend, self.ctx)

        try:
            with transaction() as conn:
                if self._user_token:
                    report = (
                        engine.run_cycle(conn) if due_for_pull else engine.push_only(conn)
                    )
                elif due_for_pull:
                    report = engine.pull_only(conn)
                else:
                    self._emit(
                        SyncStatus.OFFLINE,
                        pending,
                        conflicts,
                        "session centrale absente : reconnectez-vous pour envoyer "
                        f"{pending} modification(s)",
                    )
                    return
        except Exception as error:
            self._disconnect()
            self._failures += 1
            self._emit_error(str(error))
            self._flush_discord()
            return

        if due_for_pull:
            self._elapsed_since_pull = 0.0
            # Décalage aléatoire : deux postes ne doivent pas tirer en chœur.
            self._next_pull_delay = PULL_SECONDS + random.uniform(0, PULL_JITTER)

        self._failures = 0
        if getattr(backend, "session_rejected", False):
            # Session expirée ou invalidée : on la rouvre, l'envoi repartira
            # au tour suivant (les écritures restent en file).
            backend.session_rejected = False
            self._user_token = None
            self._elapsed_since_relogin = RELOGIN_SECONDS
            self._reopen_session()
        pending, conflicts = self._counts()

        if report.failures:
            self._elapsed_since_device_check = DEVICE_CHECK_SECONDS
            if not self._check_device(backend):
                self._emit(
                    SyncStatus.BLOCKED, pending, conflicts, "ce poste n'est pas approuvé"
                )
                return

        if conflicts:
            self._emit(SyncStatus.CONFLICT, pending, conflicts)
        elif report.errors or report.failures:
            detail = report.errors[0][:70] if report.errors else report.summary()
            self._emit(SyncStatus.OFFLINE, pending, conflicts, detail)
        elif pending and not self._user_token:
            # Réception faite, mais rien ne peut partir : ne pas afficher
            # « synchronisé » alors que des modifications attendent.
            self._emit(
                SyncStatus.OFFLINE,
                pending,
                conflicts,
                f"{pending} modification(s) bloquée(s) : session centrale refusée. "
                "Reconnectez-vous avec le mot de passe défini au central.",
            )
        else:
            self._emit(SyncStatus.SYNCED, pending, conflicts, report.summary())

        self._flush_discord()

    def _reopen_session(self) -> bool:
        """Rouvre la session centrale, au plus une fois par minute en cas d'échec."""
        if self._relogin is None or self._elapsed_since_relogin < RELOGIN_SECONDS:
            return False
        self._elapsed_since_relogin = 0.0
        try:
            token = self._relogin()
        except Exception:
            return False
        if not token:
            return False
        self._user_token = token
        self._elapsed_since_relogin = RELOGIN_SECONDS
        return True

    def _share_keys(self, backend: SyncBackend) -> None:
        """Échange les clés de ce poste contre le trousseau commun.

        Sans cela, un visage enregistré sur un poste reste illisible sur les
        autres et le kiosque répond « visage non enregistré ». Un échec n'est
        pas bloquant : on réessaie au tour suivant.
        """
        exchange = getattr(backend, "exchange_keys", None)
        if exchange is None or self._elapsed_since_keys < KEYS_SECONDS:
            return
        from cscom.config.secrets import get_store

        store = get_store()
        try:
            ring = exchange(
                [key.hex() for key in store.org_keys()],
                [key.hex() for key in store.badge_keys()],
            )
            changed = store.merge_keyring(
                org_keys=list(ring.get("org_keys") or []),
                badge_keys=list(ring.get("badge_keys") or []),
                primary_org=ring.get("primary_org"),
                primary_badge=ring.get("primary_badge"),
            )
        except Exception:
            # API pas encore mise à jour (404) ou réseau : on retentera.
            self._elapsed_since_keys = KEYS_SECONDS - 60.0
            return
        self._elapsed_since_keys = 0.0
        if changed:
            self.keysChanged.emit()

    # --- Connexion persistante -----------------------------------------------

    def _connect(
        self, api_url: str, token: str | None, user_token: str | None
    ) -> SyncBackend | None:
        """Rend la session API en cours, ou en ouvre une."""
        if self._backend is not None and (
            self._backend_url != api_url.rstrip("/")
            or self._backend_token != token
            or self._backend_user_token != user_token
        ):
            self._disconnect()
        if self._backend is not None:
            return self._backend

        try:
            from cscom.config.secrets import get_store

            backend = ApiBackend(
                api_url,
                token,
                user_token=user_token,
                user_tokens=get_store().api_user_tokens(api_url),
            )
            if not backend.ping():
                backend.close()
                return None
        except (OSError, ValueError):
            return None

        self._backend = backend
        self._backend_url = api_url.rstrip("/")
        self._backend_token = token
        self._backend_user_token = user_token
        self._elapsed_since_device_check = DEVICE_CHECK_SECONDS  # vérifier tout de suite
        return backend

    def _disconnect(self) -> None:
        if self._backend is not None:
            try:
                self._backend.close()
            finally:
                self._backend = None
                self._backend_url = None
                self._backend_token = None
                self._backend_user_token = None

    def _check_device(self, backend: SyncBackend) -> bool:
        """Approbation du poste, revérifiée de loin en loin.

        C'est le garde-fou qui compte le jour où l'adresse de connexion fuite :
        l'application refuse de fonctionner depuis un poste inconnu. Mais cet
        état ne change qu'exceptionnellement — l'interroger à chaque cycle
        serait un aller-retour gâché.
        """
        if self._elapsed_since_device_check < DEVICE_CHECK_SECONDS:
            return self._device_ok

        self._elapsed_since_device_check = 0.0
        status = backend.device_status(self.ctx.device_uuid)
        self._device_ok = status == "APPROVED"
        return self._device_ok

    # --- Discord -------------------------------------------------------------

    def _flush_discord(self) -> None:
        """Vide la file des messages en attente.

        Indépendant de la base centrale : Discord peut très bien répondre alors
        qu'Atlas ne répond pas.
        """
        from cscom.config.secrets import get_store
        from cscom.logging_.discord_notifier import DiscordQueue, post

        try:
            hooks = get_store().discord_webhooks()
        except Exception:
            return
        if not hooks:
            return

        queue = DiscordQueue()
        try:
            with connection() as conn:
                entries = queue.pending(conn)
        except Exception:
            return

        for entry in entries:
            if not self._running:
                return

            url = hooks.get(entry.webhook_target) or hooks.get("default")
            if not url:
                continue

            ok, error = post(url, json.loads(entry.payload_json))
            try:
                with transaction() as conn:
                    if ok:
                        queue.mark_sent(conn, entry.id)
                    else:
                        queue.mark_failed(conn, entry.id, int(entry.attempts), error)
            except Exception:
                return

    # --- État ----------------------------------------------------------------

    def _counts(self) -> tuple[int, int]:
        """Compteurs locaux. Lecture SQLite : assez peu coûteuse pour être
        faite à chaque tour."""
        try:
            with connection() as conn:
                pending = conn.execute(
                    select(func.count())
                    .select_from(schema.sync_outbox)
                    .where(schema.sync_outbox.c.status.in_(("PENDING", "FAILED")))
                ).scalar_one()
                conflicts = count_conflicts(conn)
            return int(pending), int(conflicts)
        except Exception:
            return 0, 0

    def _emit(
        self, status: SyncStatus, pending: int, conflicts: int, detail: str = ""
    ) -> None:
        self.stateChanged.emit(
            SyncSnapshot(status=status, pending=pending, conflicts=conflicts, detail=detail)
        )

    def _emit_error(self, message: str) -> None:
        pending, conflicts = self._counts()
        self._emit(SyncStatus.OFFLINE, pending, conflicts, message[:70])

    def _emit_local_state(self) -> None:
        pending, conflicts = self._counts()
        self._emit(SyncStatus.OFFLINE, pending, conflicts, "démarrage")

    def _api_settings(self) -> tuple[str | None, str | None]:
        from cscom.config.secrets import get_store

        store = get_store()
        return store.api_url(), store.device_token()

    @property
    def backoff_delay(self) -> float:
        if not self._failures:
            return 0.0
        index = min(self._failures - 1, len(BACKOFF_SECONDS) - 1)
        return float(BACKOFF_SECONDS[index])
