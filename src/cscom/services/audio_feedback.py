"""Audio feedback for the kiosk, kept off the Qt interface thread."""

from __future__ import annotations

import queue
import threading

from cscom.core.enums import PunchType

AudioEvent = tuple[str, str | None, int]


class AudioFeedback:
    def __init__(self, *, enabled: bool = True, volume: int = 80) -> None:
        self.enabled = enabled
        self.volume = max(0, min(100, volume))
        self._events: queue.Queue[AudioEvent] = queue.Queue()
        self._worker = threading.Thread(
            target=self._run, name="cscom-audio-feedback", daemon=True
        )
        self._worker.start()

    def operation_succeeded(self, event_type: PunchType) -> None:
        if not self.enabled:
            return
        speech = {
            PunchType.IN: "Bienvenue !",
            PunchType.OUT: "Au revoir !",
        }.get(event_type)
        self._events.put(("success", speech, self.volume))

    def operation_failed(self) -> None:
        if self.enabled:
            self._events.put(("failure", None, self.volume))

    def read_error(self) -> None:
        if self.enabled:
            self._events.put(("error", None, self.volume))

    def _run(self) -> None:
        while True:
            tone, speech, volume = self._events.get()
            self._play_tone(tone)
            if speech:
                self._speak(speech, volume)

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

    @staticmethod
    def _speak(text: str, volume: int) -> None:
        try:
            import pythoncom
            import pywintypes
            from win32com.client import Dispatch
        except ImportError:
            return

        try:
            pythoncom.CoInitialize()
        except pywintypes.com_error:
            return
        try:
            try:
                voice = Dispatch("SAPI.SpVoice")
                voice.Volume = volume
                voice.Speak(text, 0)
            except pywintypes.com_error:
                return
        finally:
            pythoncom.CoUninitialize()
