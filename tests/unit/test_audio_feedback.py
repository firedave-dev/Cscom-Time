from __future__ import annotations

import threading

import pytest

from cscom.core.enums import AnomalyCode, PunchType
from cscom.services.audio_feedback import AudioFeedback


@pytest.mark.parametrize(
    ("late_minutes", "expected"),
    (
        (0, "Bienvenue, Awa Traoré, à l’heure."),
        (1, "Bienvenue, Awa Traoré, retard de 1 à 15 minutes."),
        (15, "Bienvenue, Awa Traoré, retard de 1 à 15 minutes."),
        (16, "Bienvenue, Awa Traoré, retard de 16 à 30 minutes."),
        (30, "Bienvenue, Awa Traoré, retard de 16 à 30 minutes."),
        (31, "Bienvenue, Awa Traoré, retard de 31 à 60 minutes."),
        (60, "Bienvenue, Awa Traoré, retard de 31 à 60 minutes."),
        (61, "Bienvenue, Awa Traoré, retard de plus de 60 minutes."),
    ),
)
def test_detailed_arrival_uses_approved_delay_bands(
    late_minutes: int, expected: str
) -> None:
    assert (
        AudioFeedback._announcement(
            PunchType.IN,
            employee_name="Awa Traoré",
            late_minutes=late_minutes,
            anomaly=None,
            discreet=False,
        )
        == expected
    )


def test_discreet_mode_never_speaks_name_or_delay() -> None:
    assert (
        AudioFeedback._announcement(
            PunchType.IN,
            employee_name="Awa Traoré",
            late_minutes=90,
            anomaly=None,
            discreet=True,
        )
        == "Bienvenue !"
    )


def test_urgent_exit_has_distinct_confirmed_announcement() -> None:
    assert AudioFeedback._announcement(
        PunchType.OUT,
        employee_name="Awa Traoré",
        late_minutes=0,
        anomaly=AnomalyCode.URGENT_EXIT,
        discreet=True,
    ) == "Au revoir ! Départ d’urgence enregistré."


def test_failed_operation_plays_tone_without_speaking() -> None:
    tone_played = threading.Event()
    speech: list[str] = []
    feedback = AudioFeedback(
        speaker=lambda text, _volume, _voice: speech.append(text),
        tone_player=lambda _tone: tone_played.set(),
    )
    try:
        feedback.operation_failed()
        assert tone_played.wait(1)
        assert speech == []
    finally:
        feedback.close()


def test_pending_announcements_are_coalesced() -> None:
    first_tone_started = threading.Event()
    release_first_tone = threading.Event()
    last_speech = threading.Event()
    speech: list[str] = []

    def play_tone(tone: str) -> None:
        if tone == "success" and not first_tone_started.is_set():
            first_tone_started.set()
            release_first_tone.wait(1)

    def speak(text: str, _volume: int, _voice: str | None) -> None:
        speech.append(text)
        if text == "Sortie en pause enregistrée.":
            last_speech.set()

    feedback = AudioFeedback(speaker=speak, tone_player=play_tone)
    try:
        feedback.operation_succeeded(PunchType.IN)
        assert first_tone_started.wait(1)
        feedback.operation_succeeded(PunchType.OUT)
        feedback.operation_succeeded(PunchType.BREAK_OUT)
        release_first_tone.set()
        assert last_speech.wait(1)
        assert speech == ["Bienvenue !", "Sortie en pause enregistrée."]
    finally:
        release_first_tone.set()
        feedback.close()
