"""Horloge applicative et horloge logique hybride (HLC).

Pourquoi une HLC plutôt qu'un simple ``updated_at`` : les postes du centre
fonctionnent hors ligne pendant des jours et leurs horloges dérivent (pile CMOS
morte, date jamais réglée). Un « last write wins » fondé sur l'heure système
laisse alors une machine dont la date est en avance écraser définitivement les
écritures des autres, sans que personne ne le voie.

La HLC garantit :
  * un ordre total déterministe entre tous les postes ;
  * une horloge qui ne recule jamais, même si l'heure système recule ;
  * un départage stable par identifiant de poste à égalité de milliseconde.

Format : ``<millis:013d>:<compteur:05d>:<device_id>`` — comparable lexicographiquement.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from datetime import UTC, date, datetime, time

_MAX_COUNTER = 99_999


def utc_now() -> datetime:
    """Horodatage courant, toujours en UTC et toujours conscient du fuseau."""
    return datetime.now(UTC)


def utc_iso(moment: datetime | None = None) -> str:
    """Sérialisation ISO-8601 UTC, format unique pour toute la base."""
    moment = moment or utc_now()
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def parse_iso(value: str | None) -> datetime | None:
    """Lecture d'un horodatage stocké. Tolère le suffixe ``Z``."""
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


# --- Heure locale ------------------------------------------------------------
# Le Mali est à UTC+0 toute l'année : la conversion est l'identité. On passe
# malgré tout par ces fonctions pour que l'app reste correcte si elle est un
# jour déployée dans un autre fuseau.

def to_local(moment: datetime) -> datetime:
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC)


def local_now() -> datetime:
    return to_local(utc_now())


def ensure_local(moment: datetime) -> datetime:
    """Rend un instant comparable à ``local_now()``.

    Les heures relues de la base et celles saisies dans l'interface arrivent
    sans fuseau ; ``local_now()`` en porte un. Soustraire les deux lève une
    ``TypeError``. Tout instant qui entre dans le moteur de règles passe donc
    par ici — c'est le seul endroit qui décide ce qu'est « une heure locale ».
    """
    if moment.tzinfo is None:
        return moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC)


def local_today() -> date:
    return local_now().date()


def combine_local(day: date, moment: time) -> datetime:
    """Assemble une date métier et une heure d'horaire en instant UTC."""
    return datetime.combine(day, moment).replace(tzinfo=UTC)


def parse_hhmm(value: str) -> time:
    """Lit une heure d'horaire stockée au format ``HH:MM``."""
    hours, minutes = value.split(":")
    return time(int(hours), int(minutes))


# --- Horloge logique hybride -------------------------------------------------

def hlc_order_key(value: str | None) -> str:
    """Rend comparables une date ISO et un HLC.

    Une écriture locale date ``updated_at`` en ISO (« 2026-… »), un document
    reçu en HLC (« 1787…:00000:poste »). Comparés tels quels, « 2026 » bat
    toujours « 1787 » : un poste qui a modifié une ligne refuserait ensuite
    toute version centrale, même bien plus récente. On ramène l'ISO à sa
    milliseconde au format HLC ; à milliseconde égale, la version HLC (plus
    longue) l'emporte, ce qui laisse passer la version centrale.
    """
    if not value:
        return ""
    if len(value) >= 11 and value[4] == "-" and value[10] == "T":
        moment = parse_iso(value)
        if moment is not None:
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=UTC)
            return f"{int(moment.timestamp() * 1000):013d}:00000:"
    return value


@dataclass(frozen=True, slots=True)
class HLCTimestamp:
    millis: int
    counter: int
    device_id: str

    def __str__(self) -> str:
        return f"{self.millis:013d}:{self.counter:05d}:{self.device_id}"

    @classmethod
    def parse(cls, value: str) -> HLCTimestamp:
        millis, counter, device_id = value.split(":", 2)
        return cls(int(millis), int(counter), device_id)

    def __lt__(self, other: HLCTimestamp) -> bool:
        return (self.millis, self.counter, self.device_id) < (
            other.millis,
            other.counter,
            other.device_id,
        )

    @property
    def as_datetime(self) -> datetime:
        return datetime.fromtimestamp(self.millis / 1000, tz=UTC)


class HybridClock:
    """Générateur de HLC pour un poste donné. Sûr entre threads."""

    def __init__(self, device_id: str, initial: HLCTimestamp | None = None) -> None:
        self._device_id = device_id
        self._lock = threading.Lock()
        self._last = initial or HLCTimestamp(0, 0, device_id)

    @property
    def last(self) -> HLCTimestamp:
        with self._lock:
            return self._last

    def now(self) -> HLCTimestamp:
        """Nouvel horodatage pour une écriture locale."""
        with self._lock:
            physical = int(utc_now().timestamp() * 1000)
            if physical > self._last.millis:
                self._last = HLCTimestamp(physical, 0, self._device_id)
            else:
                # L'horloge système n'a pas avancé (ou a reculé) : on incrémente
                # le compteur logique plutôt que de régresser.
                counter = self._last.counter + 1
                if counter > _MAX_COUNTER:
                    self._last = HLCTimestamp(self._last.millis + 1, 0, self._device_id)
                else:
                    self._last = HLCTimestamp(self._last.millis, counter, self._device_id)
            return self._last

    def observe(self, remote: HLCTimestamp) -> HLCTimestamp:
        """Intègre l'horodatage d'un enregistrement reçu par synchronisation.

        Après cet appel, toute écriture locale sera nécessairement postérieure à
        ce qui a été observé : c'est ce qui empêche un poste en retard de
        produire des horodatages qui semblent antérieurs à ce qu'il vient de lire.
        """
        with self._lock:
            physical = int(utc_now().timestamp() * 1000)
            reference = max(physical, self._last.millis, remote.millis)
            if reference == self._last.millis == remote.millis:
                counter = max(self._last.counter, remote.counter) + 1
            elif reference == self._last.millis:
                counter = self._last.counter + 1
            elif reference == remote.millis:
                counter = remote.counter + 1
            else:
                counter = 0
            self._last = HLCTimestamp(reference, min(counter, _MAX_COUNTER), self._device_id)
            return self._last
