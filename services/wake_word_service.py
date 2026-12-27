"""Offline low-CPU 'Hey ORBIT' wake-word detection service using Vosk grammar mode."""

from __future__ import annotations

import json
import threading
import time
from typing import Any

from PySide6.QtCore import QObject, QThread, Signal

from services.audio_manager import (
    SAMPLE_RATE,
    AudioDeviceError,
    AudioManager,
    compute_pcm16_rms_level,
    suppress_noise_pcm16,
)
from services.logging_service import get_logger
from services.speech_to_text import SpeechToTextService

try:
    import sounddevice as sd
except ImportError:  # pragma: no cover - handled gracefully at runtime
    sd = None  # type: ignore[assignment]

try:
    import vosk
except ImportError:  # pragma: no cover - handled gracefully at runtime
    vosk = None  # type: ignore[assignment]


WAKE_PHRASE = "hey orbit"
WAKE_PHRASE_ALIASES: tuple[str, ...] = ("hey orbit", "hi orbit", "hey or bit")
WAKE_GRAMMAR_JSON = json.dumps(["hey orbit", "hi orbit", "hey or bit", "hey", "orbit", "[unk]"])
WAKE_BLOCK_FRAMES = 1600  # 100 ms chunks at 16 kHz -> minimal wakeup overhead (10 Hz)


class WakeWordMatcher:
    """Lightweight offline grammar recognizer checking for exact 'hey orbit' utterances."""

    def __init__(self, model: Any, sample_rate: int = SAMPLE_RATE) -> None:
        if vosk is None:
            raise RuntimeError("Offline wake-word detection requires the 'vosk' package.")
        self._sample_rate = float(sample_rate)
        self._model = model
        self._recognizer = vosk.KaldiRecognizer(model, self._sample_rate, WAKE_GRAMMAR_JSON)
        self._partial_hits = 0

    def reset(self) -> None:
        self._partial_hits = 0
        if getattr(self, "_model", None) is not None and vosk is not None:
            self._recognizer = vosk.KaldiRecognizer(self._model, self._sample_rate, WAKE_GRAMMAR_JSON)

    @staticmethod
    def _contains_wake_phrase(text: str) -> bool:
        norm = " ".join(str(text or "").lower().split()).strip()
        if not norm:
            return False
        padded = f" {norm} "
        return any(f" {ph} " in padded for ph in WAKE_PHRASE_ALIASES)

    def process_chunk(self, pcm_bytes: bytes) -> bool:
        """Feed 16 kHz mono PCM16 bytes; return True strictly when 'hey orbit' is recognized."""
        if not pcm_bytes:
            return False

        if self._recognizer.AcceptWaveform(pcm_bytes):
            payload = json.loads(self._recognizer.Result() or "{}")
            text = str(payload.get("text", "")).strip().lower()
            self._partial_hits = 0
            if self._contains_wake_phrase(text):
                self.reset()
                return True
            return False

        partial = json.loads(self._recognizer.PartialResult() or "{}")
        p_text = " ".join(str(partial.get("partial", "")).strip().lower().split())
        if self._contains_wake_phrase(p_text):
            # If user continues immediately with another word (e.g. "hey orbit [unk]"),
            # trigger immediately so the opening command syllable isn't clipped.
            trailing_tokens = any(p_text.startswith(f"{ph} ") for ph in WAKE_PHRASE_ALIASES)
            self._partial_hits += 1
            if trailing_tokens or self._partial_hits >= 2:
                self.reset()
                return True
        else:
            self._partial_hits = 0
        return False


class _WakeWordWorker(QObject):
    """Low-CPU QThread worker listening locally for 'Hey ORBIT' without retaining audio."""

    wake_detected = Signal()
    status_changed = Signal(str, str)  # (phase, detail)
    error_occurred = Signal(str)
    finished = Signal()

    def __init__(
        self,
        audio_manager: AudioManager,
        stt_service: SpeechToTextService,
        device_id: str = "",
    ) -> None:
        super().__init__()
        self._audio = audio_manager
        self._stt = stt_service
        self._device_id = device_id
        self._stop_event = threading.Event()
        self._logger = get_logger("wake_word")

    def stop(self) -> None:
        self._stop_event.set()

    def run(self) -> None:
        try:
            if sd is None or vosk is None:
                self.error_occurred.emit("Offline Wake Word requires 'sounddevice' and 'vosk'.")
                return

            model = self._stt.get_or_load_model()
            if model is None:
                self.error_occurred.emit(
                    "Offline Vosk model not installed. Download it in Settings -> Voice Settings to use 'Hey ORBIT'."
                )
                return

            try:
                device_index, device_name = self._audio.resolve_device(self._device_id)
            except AudioDeviceError as exc:
                self.error_occurred.emit(str(exc))
                return

            matcher = WakeWordMatcher(model=model, sample_rate=SAMPLE_RATE)
            self._logger.info("Wake-word standby active on '%s' (grammar='hey orbit').", device_name)
            self.status_changed.emit("wake_standby", "Standby — Say 'Hey ORBIT' or click Start Talking")

            silence_streak = 0
            detected = False
            hp_prev_in = 0
            hp_prev_out = 0.0
            wake_floor = 0.014
            with sd.RawInputStream(
                samplerate=SAMPLE_RATE,
                blocksize=WAKE_BLOCK_FRAMES,
                device=device_index,
                channels=1,
                dtype="int16",
            ) as stream:
                while not self._stop_event.is_set():
                    raw_data, _overflowed = stream.read(WAKE_BLOCK_FRAMES)
                    if self._stop_event.is_set():
                        break
                    pcm, hp_prev_in, hp_prev_out = suppress_noise_pcm16(
                        bytes(raw_data),
                        prev_in=hp_prev_in,
                        prev_out=hp_prev_out,
                    )
                    level = compute_pcm16_rms_level(pcm)

                    # Skip Kaldi decoder during ambient noise / silence using adaptive floor
                    wake_gate = max(0.018, wake_floor * 1.6)
                    if level < wake_gate:
                        wake_floor = wake_floor * 0.92 + min(0.08, level) * 0.08
                        silence_streak += 1
                        if silence_streak == 20:  # Reset recognizer after 2s continuous silence
                            matcher.reset()
                        continue
                    silence_streak = 0

                    if matcher.process_chunk(pcm):
                        self._logger.info("Offline wake phrase 'Hey ORBIT' detected.")
                        detected = True
                        break
            if detected and not self._stop_event.is_set():
                self.wake_detected.emit()
        except Exception as exc:
            self._logger.warning("Wake-word stream stopped with error: %s", exc)
            self.error_occurred.emit(f"Wake-word microphone error: {exc}")
        finally:
            self.finished.emit()


class WakeWordService(QObject):
    """Coordinates optional offline 'Hey ORBIT' standby lifecycle without retaining audio."""

    wake_detected = Signal()
    status_changed = Signal(str, str)
    error_occurred = Signal(str)

    def __init__(
        self,
        audio_manager: AudioManager,
        stt_service: SpeechToTextService,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._audio = audio_manager
        self._stt = stt_service
        self._thread: QThread | None = None
        self._worker: _WakeWordWorker | None = None
        self._retired_workers: list[_WakeWordWorker] = []
        self._paused = False
        self._logger = get_logger("wake_word_service")

    @property
    def is_available(self) -> bool:
        return sd is not None and self._stt.is_offline_model_available()

    @property
    def is_active(self) -> bool:
        return self._thread is not None and self._thread.isRunning()

    @property
    def is_paused(self) -> bool:
        return self._paused

    def start(self, device_id: str = "") -> bool:
        if self.is_active:
            return True
        if not self.is_available:
            self.error_occurred.emit(
                "Wake Word requires an installed offline Vosk model and active audio backend."
            )
            return False
        self._paused = False

        thread = QThread(self)
        worker = _WakeWordWorker(self._audio, self._stt, device_id=device_id)
        worker.moveToThread(thread)

        self._retired_workers.append(worker)
        worker.destroyed.connect(
            lambda _obj=None, w=worker: self._retired_workers.remove(w)
            if w in self._retired_workers
            else None
        )

        thread.started.connect(worker.run)
        worker.wake_detected.connect(self.wake_detected.emit)
        worker.status_changed.connect(self.status_changed.emit)
        worker.error_occurred.connect(self.error_occurred.emit)
        worker.finished.connect(thread.quit)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(lambda t=thread: self._clear_refs(t))

        self._thread = thread
        self._worker = worker
        thread.start()
        return True

    def stop(self, paused: bool = False) -> None:
        self._paused = paused
        if self._worker is not None:
            self._worker.stop()
        if self._thread is not None and self._thread.isRunning():
            self._thread.quit()
            self._thread.wait(2000)

    def _clear_refs(self, finished_thread: QThread) -> None:
        if self._thread is finished_thread:
            self._thread = None
            self._worker = None
