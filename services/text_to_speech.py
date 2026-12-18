"""Windows-compatible Text-to-Speech service built on PySide6 QtTextToSpeech."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from PySide6.QtCore import QObject, Signal
from PySide6.QtTextToSpeech import QTextToSpeech, QVoice

from services.logging_service import get_logger


@dataclass(frozen=True, slots=True)
class VoiceInfo:
    """Metadata describing an installed system TTS voice."""

    name: str
    locale: str


class _TTSBackendProtocol(Protocol):
    def state(self) -> QTextToSpeech.State: ...
    def availableVoices(self) -> list[QVoice]: ...
    def setVoice(self, voice: QVoice) -> None: ...
    def setRate(self, rate: float) -> None: ...
    def setVolume(self, volume: float) -> None: ...
    def say(self, text: str) -> None: ...
    def stop(self) -> None: ...


class TextToSpeechService(QObject):
    """Non-blocking TTS wrapper preventing overlapping speech and handling engine absence."""

    speaking_started = Signal(str)
    speaking_finished = Signal()
    speaking_error = Signal(str)

    def __init__(
        self,
        parent: QObject | None = None,
        engine_name: str | None = None,
        backend: _TTSBackendProtocol | None = None,
    ) -> None:
        super().__init__(parent)
        self._logger = get_logger("text_to_speech")
        self._tts: QTextToSpeech | _TTSBackendProtocol | None = backend
        self._engine_name = engine_name or ""
        self._current_text = ""
        self._voices_cache: list[QVoice] = []
        self._active_utterance = False
        self._suppress_next_ready = False

        if self._tts is None:
            self._init_qt_engine(engine_name)
        elif hasattr(self._tts, "stateChanged"):
            self._tts.stateChanged.connect(self._on_state_changed)  # type: ignore[attr-defined]

    def _init_qt_engine(self, preferred_engine: str | None = None) -> None:
        available = QTextToSpeech.availableEngines()
        candidates: list[str] = []
        if preferred_engine:
            candidates.append(preferred_engine)
        for fallback in ("winrt", "sapi"):
            if fallback in available and fallback not in candidates:
                candidates.append(fallback)
        if not candidates and available:
            non_mock = [e for e in available if e != "mock"]
            candidates.extend(non_mock)

        for eng in candidates:
            try:
                tts = QTextToSpeech(eng, self)
                tts.stateChanged.connect(self._on_state_changed)
                tts.errorOccurred.connect(self._on_error)
                self._tts = tts
                self._engine_name = eng
                self._voices_cache = list(tts.availableVoices())
                self._logger.info("Initialized QtTextToSpeech engine '%s' (%d voices).", eng, len(self._voices_cache))
                return
            except Exception as exc:
                self._logger.warning("Failed to initialize TTS engine '%s': %s", eng, exc)

        self._logger.warning("No usable Windows TTS engine found (available=%s).", available)
        self._tts = None

    @property
    def engine_name(self) -> str:
        """Return active TTS engine name (e.g., 'winrt', 'sapi')."""
        return self._engine_name

    @property
    def is_available(self) -> bool:
        """Return True if a TTS engine is initialized."""
        return self._tts is not None

    def is_speaking(self) -> bool:
        """Return True while audio speech playback is active."""
        if self._tts is None:
            return False
        return self._tts.state() == QTextToSpeech.State.Speaking

    def available_voices(self) -> list[VoiceInfo]:
        """Return installed system voices."""
        if self._tts is None:
            return []
        voices = list(self._tts.availableVoices())
        self._voices_cache = voices
        return [VoiceInfo(name=v.name(), locale=v.locale().name()) for v in voices]

    def set_voice(self, voice_name: str) -> bool:
        """Select a system voice by name."""
        if self._tts is None or not voice_name.strip():
            return False
        voices = self._voices_cache or list(self._tts.availableVoices())
        for voice in voices:
            if voice.name() == voice_name.strip():
                self._tts.setVoice(voice)
                return True
        return False

    def set_rate(self, speed_multiplier: float) -> None:
        """Set speech speed from a 0.5x..2.0x multiplier mapped to Qt's -1.0..1.0 scale."""
        if self._tts is None:
            return
        clamped = max(0.5, min(2.0, float(speed_multiplier)))
        qt_rate = max(-0.8, min(1.0, clamped - 1.0))
        self._tts.setRate(qt_rate)

    def set_volume(self, volume: float) -> None:
        """Set speech output volume in [0.0, 1.0]."""
        if self._tts is None:
            return
        self._tts.setVolume(max(0.0, min(1.0, float(volume))))

    def speak(self, text: str) -> bool:
        """Speak text aloud, cleanly cancelling any prior overlapping utterance."""
        cleaned = text.strip()
        if not cleaned:
            return False
        if self._tts is None:
            self.speaking_error.emit("No Windows text-to-speech engine is available.")
            return False

        if self.is_speaking():
            self._suppress_next_ready = True
            self._tts.stop()

        self._current_text = cleaned
        self._active_utterance = True
        self.speaking_started.emit(cleaned)
        self._tts.say(cleaned)
        return True

    def stop(self) -> None:
        """Stop active speech playback immediately."""
        if self._tts is None:
            return
        was_speaking = self.is_speaking() or self._active_utterance
        self._active_utterance = False
        if self.is_speaking():
            self._suppress_next_ready = True
            self._tts.stop()
        if was_speaking:
            self.speaking_finished.emit()

    def _on_state_changed(self, state: QTextToSpeech.State) -> None:
        if state == QTextToSpeech.State.Ready and self._active_utterance:
            if self._suppress_next_ready:
                self._suppress_next_ready = False
                return
            self._active_utterance = False
            self.speaking_finished.emit()

    def _on_error(self, _reason: QTextToSpeech.ErrorReason, error_string: str) -> None:
        self._active_utterance = False
        self._logger.error("TTS playback error: %s", error_string)
        self.speaking_error.emit(error_string or "Text-to-speech playback failed.")

    def shutdown(self) -> None:
        """Stop any ongoing playback cleanly on application exit."""
        self.stop()
