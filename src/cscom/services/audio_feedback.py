"""Audio feedback for the kiosk, kept off the Qt interface thread."""

from __future__ import annotations

import queue
import threading
from collections.abc import Callable
from typing import Any

from cscom.core.enums import AnomalyCode, PunchType

AudioEvent = tuple[str, str | None, int, str | None]
SpeechHandler = Callable[[str, int, str | None], None]
ToneHandler = Callable[[str], None]


class AudioFeedback:
    def __init__(
        self,
        *,
        enabled: bool = True,
        volume: int = 80,
        discreet: bool = True,
        voice_id: str | None = None,
        speaker: SpeechHandler | None = None,
        tone_player: ToneHandler | None = None,
    ) -> None:
        self.enabled = enabled
        self.volume = max(0, min(100, volume))
        self.discreet = discreet
        self.voice_id = voice_id
        self._speaker = speaker
        self._tone_player = tone_player or self._play_tone
        self._events: queue.Queue[AudioEvent | None] = queue.Queue(maxsize=1)
        self._event_lock = threading.Lock()
        self._closed = False
        self._worker = threading.Thread(
            target=self._run, name="cscom-audio-feedback", daemon=True
        )
        self._worker.start()

    def operation_succeeded(
        self,
        event_type: PunchType,
        *,
        employee_name: str = "",
        late_minutes: int = 0,
        anomaly: AnomalyCode | None = None,
    ) -> None:
        if not self.enabled:
            return
        speech = self._announcement(
            event_type,
            employee_name=employee_name,
            late_minutes=late_minutes,
            anomaly=anomaly,
            discreet=self.discreet,
        )
        self._enqueue(("success", speech, self.volume, self.voice_id))

    def operation_failed(self) -> None:
        if self.enabled:
            self._enqueue(("failure", None, self.volume, self.voice_id))

    def read_error(self) -> None:
        if self.enabled:
            self._enqueue(("error", None, self.volume, self.voice_id))

    def close(self) -> None:
        with self._event_lock:
            if self._closed:
                return
            self._closed = True
            self._discard_pending()
            self._events.put_nowait(None)
        self._worker.join(timeout=1)

    def _enqueue(self, event: AudioEvent) -> None:
        with self._event_lock:
            if self._closed:
                return
            self._discard_pending()
            self._events.put_nowait(event)

    def _discard_pending(self) -> None:
        while True:
            try:
                self._events.get_nowait()
            except queue.Empty:
                return

    def _run(self) -> None:
        voice: Any = None
        pythoncom: Any = None
        pywintypes: Any = None
        com_initialized = False
        if self._speaker is None:
            try:
                import pythoncom as com
                import pywintypes as win_errors
                from win32com.client import Dispatch
            except ImportError:
                pass
            else:
                pythoncom = com
                pywintypes = win_errors
                try:
                    pythoncom.CoInitialize()
                    com_initialized = True
                    voice = Dispatch("SAPI.SpVoice")
                except pywintypes.com_error:
                    voice = None

        try:
            while True:
                event = self._events.get()
                if event is None:
                    return
                tone, speech, volume, voice_id = event
                self._tone_player(tone)
                if speech:
                    if self._speaker is not None:
                        self._speaker(speech, volume, voice_id)
                    elif voice is not None:
                        self._speak(voice, speech, volume, voice_id, pywintypes)
        finally:
            voice = None
            if com_initialized:
                pythoncom.CoUninitialize()

    @staticmethod
    def _announcement(
        event_type: PunchType,
        *,
        employee_name: str,
        late_minutes: int,
        anomaly: AnomalyCode | None,
        discreet: bool,
    ) -> str:
        message = {
            PunchType.IN: "Bienvenue !",
            PunchType.OUT: (
                "Au revoir ! Départ d’urgence enregistré."
                if anomaly is AnomalyCode.URGENT_EXIT
                else "Au revoir !"
            ),
            PunchType.BREAK_OUT: "Sortie en pause enregistrée.",
            PunchType.BREAK_IN: "Retour de pause enregistré.",
            PunchType.TEMP_OUT: "Sortie temporaire enregistrée.",
            PunchType.RETURN: "Retour enregistré.",
        }[event_type]
        if discreet or not employee_name:
            return message

        details = employee_name.strip()
        if event_type is PunchType.IN:
            if late_minutes <= 0:
                details = f"{details}, à l’heure"
            elif late_minutes <= 15:
                delay = "retard de 1 à 15 minutes"
            elif late_minutes <= 30:
                delay = "retard de 16 à 30 minutes"
            elif late_minutes <= 60:
                delay = "retard de 31 à 60 minutes"
            else:
                delay = "retard de plus de 60 minutes"
            if late_minutes > 0:
                details = f"{details}, {delay}"
        return f"{message.rstrip(' !.')}, {details}."

    @staticmethod
    def _speak(
        voice: Any,
        text: str,
        volume: int,
        voice_id: str | None,
        pywintypes: Any,
    ) -> None:
        try:
            if voice_id:
                voices = voice.GetVoices()
                for index in range(voices.Count):
                    token = voices.Item(index)
                    if token.Id == voice_id:
                        voice.Voice = token
                        break
            voice.Volume = volume
            voice.Speak(text, 3)
        except pywintypes.com_error:
            return

    @staticmethod
    def available_voices() -> list[tuple[str, str]]:
        try:
            import pythoncom
            import pywintypes
            from win32com.client import Dispatch
        except ImportError:
            return []

        initialized = False
        voice: Any = None
        voices: Any = None
        try:
            pythoncom.CoInitialize()
            initialized = True
            voice = Dispatch("SAPI.SpVoice")
            voices = voice.GetVoices()
            return [
                (str(token.Id), str(token.GetDescription()))
                for token in (voices.Item(index) for index in range(voices.Count))
            ]
        except pywintypes.com_error:
            return []
        finally:
            voices = None
            voice = None
            if initialized:
                pythoncom.CoUninitialize()

    @staticmethod
    def _play_tone(tone: str) -> None:
        try:
            import winsound
        except ImportError:
            return

        sound = {
            "success": winsound.MB_OK,
            "failure": winsound.MB_ICONEXCLAMATION,
            "error": winsound.MB_ICONHAND,
        }.get(tone, winsound.MB_OK)
        try:
            winsound.MessageBeep(sound)
        except (OSError, RuntimeError):
            return
