"""Tests de l'horloge logique hybride.

Ces tests décrivent la propriété qui protège les données du centre : sur des
postes hors ligne dont les horloges dérivent, aucune écriture ne doit pouvoir
être écrasée par une machine dont la date est fausse.
"""

from __future__ import annotations

from datetime import UTC, datetime
from itertools import pairwise

import pytest

from cscom.core.clock import HLCTimestamp, HybridClock, parse_iso, utc_iso


def test_timestamps_are_strictly_increasing() -> None:
    clock = HybridClock("poste-a")
    stamps = [clock.now() for _ in range(500)]

    for previous, current in pairwise(stamps):
        assert previous < current


def test_string_form_sorts_like_the_timestamp() -> None:
    """L'ordre lexicographique doit refléter l'ordre logique : la base trie du texte."""
    clock = HybridClock("poste-a")
    stamps = [clock.now() for _ in range(200)]
    rendered = [str(stamp) for stamp in stamps]

    assert rendered == sorted(rendered)


def test_clock_does_not_go_backwards_when_system_time_does(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cas réel : pile CMOS morte, la date recule de trois jours au redémarrage."""
    clock = HybridClock("poste-kiosque")
    before = clock.now()

    import cscom.core.clock as clock_module

    monkeypatch.setattr(
        clock_module, "utc_now", lambda: datetime(2020, 1, 1, tzinfo=UTC)
    )

    after = clock.now()
    assert before < after, "l'horloge logique doit continuer d'avancer"


def test_observing_a_remote_timestamp_moves_the_clock_forward() -> None:
    """Après lecture d'un enregistrement distant, on écrit forcément après lui."""
    clock = HybridClock("poste-a")
    remote = HLCTimestamp(
        millis=int(datetime.now(UTC).timestamp() * 1000) + 60_000,
        counter=7,
        device_id="poste-b",
    )

    clock.observe(remote)
    assert remote < clock.now()


def test_two_devices_never_produce_the_same_timestamp() -> None:
    """Même milliseconde, même compteur : l'identifiant de poste départage."""
    same_millis = 1_756_032_000_000
    a = HLCTimestamp(same_millis, 0, "poste-a")
    b = HLCTimestamp(same_millis, 0, "poste-b")

    assert a < b
    assert str(a) != str(b)


def test_timestamp_parsing_roundtrip() -> None:
    original = HLCTimestamp(1_756_032_000_000, 42, "poste-kiosque-01")
    assert HLCTimestamp.parse(str(original)) == original


def test_utc_iso_is_always_suffixed_with_z() -> None:
    """Format unique en base : sans quoi les comparaisons de chaînes mentent."""
    rendered = utc_iso()
    assert rendered.endswith("Z")
    assert parse_iso(rendered) is not None


def test_parse_iso_tolerates_empty_values() -> None:
    assert parse_iso(None) is None
    assert parse_iso("") is None
