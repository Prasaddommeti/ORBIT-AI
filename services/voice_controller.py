"""Background worker orchestration for ORBIT AI voice input, TTS output, and continuous voice mode."""

from __future__ import annotations

import inspect
import threading
import time

from PySide6.QtCore import QObject, QThread, QTimer, Signal

from config.settings import AppSettings
from services.audio_manager import AudioDeviceError, AudioDeviceInfo, AudioManager, MicrophoneTestResult
from services.audio_state import AudioPhase, AudioStateCoordinator
from services.logging_service import get_logger
from services.speech_to_text import SpeechRecognitionResult, SpeechToTextService, StreamingVoskSession
from services.text_to_speech import AudioOutputDeviceInfo, TextToSpeechService, VoiceInfo
from services.wake_word_service import WakeWordService


class _CaptureAndTranscribeWorker(QObject):
    """QThread worker that captures one microphone utterance and transcribes it off the UI thread."""

    level_updated = Signal(float)
    phase_changed = Signal(str, str)
    partial_text_ready = Signal(str)
    finished_result = Signal(object, bool, bool)  # (SpeechRecognitionResult | None, cancelled, silence_timeout)
    failed = Signal(str)

    def __init__(
        self,
        audio_manager: AudioManager,
        stt_service: SpeechToTextService,
        device_id: str,
        stt_provider: str,
        continuous_mode: bool,
        mic_sensitivity: float = 1.0,
        stt_language: str = "en-IN",
    ) -> None:
        super().__init__()
        self._audio = audio_manager
        self._stt = stt_service
        self._device_id = device_id
        self._stt_provider = stt_provider
        self._continuous = continuous_mode
        self._mic_sensitivity = mic_sensitivity
        self._stt_language = stt_language
        self._logger = get_logger("voice_controller.worker")

    def run(self) -> None:
        streaming_session: StreamingVoskSession | None = None
        if self._stt_provider == "offline_vosk" and hasattr(self._stt, "create_streaming_session"):
            try:
                sig = inspect.signature(self._stt.create_streaming_session).parameters
                cs_kwargs: dict[str, object] = {}
                if "language" in sig:
                    cs_kwargs["language"] = self._stt_language
                if "on_partial" in sig:
                    cs_kwargs["on_partial"] = self.partial_text_ready.emit
                streaming_session = self._stt.create_streaming_session(**cs_kwargs)  # type: ignore[arg-type]
            except Exception:
                streaming_session = self._stt.create_streaming_session()

        record_kwargs: dict[str, object] = {
            "device_id": self._device_id,
            "max_duration_sec": 15.0,
            "silence_timeout_sec": 0.50,
            "initial_silence_timeout_sec": 7.0,
            "auto_stop_on_silence": True,
            "level_callback": self.level_updated.emit,
        }
        try:
            sig_params = inspect.signature(self._audio.record_utterance).parameters
            if streaming_session is not None and "chunk_callback" in sig_params:
                record_kwargs["chunk_callback"] = streaming_session.feed
            if "sensitivity" in sig_params:
                record_kwargs["sensitivity"] = self._mic_sensitivity
            if "enable_noise_filter" in sig_params:
                record_kwargs["enable_noise_filter"] = True
        except Exception:
            pass

        try:
            try:
                outcome = self._audio.record_utterance(**record_kwargs)  # type: ignore[arg-type]
            except AudioDeviceError as exc:
                self.failed.emit(str(exc))
                return

            if outcome.cancelled:
                self.finished_result.emit(None, True, False)
                return

            if outcome.reason == "silence_timeout" and (not outcome.audio_bytes or outcome.peak_level < 0.03):
                self.finished_result.emit(None, False, True)
                return

            self.phase_changed.emit("processing", "Processing speech...")
            eos_start = time.perf_counter()
            if streaming_session is not None and streaming_session.has_audio:
                result = streaming_session.finalize()
            else:
                tx_kwargs: dict[str, object] = {
                    "pcm_bytes": outcome.audio_bytes,
                    "sample_rate": outcome.sample_rate,
                    "provider": self._stt_provider,
                }
                try:
                    if "language" in inspect.signature(self._stt.transcribe).parameters:
                        tx_kwargs["language"] = self._stt_language
                except Exception:
                    pass
                result = self._stt.transcribe(**tx_kwargs)  # type: ignore[arg-type]
        finally:
            if streaming_session is not None:
                streaming_session.release()
        if result.latency_ms <= 0.0:
            measured_ms = round((time.perf_counter() - eos_start) * 1000.0, 2)
            result = SpeechRecognitionResult(
                success=result.success,
                text=result.text,
                provider=result.provider,
                error=result.error,
                latency_ms=measured_ms,
                confidence=getattr(result, "confidence", None),
                language=getattr(result, "language", self._stt_language),
                needs_clarification=bool(getattr(result, "needs_clarification", False)),
                clarification_prompt=str(getattr(result, "clarification_prompt", "")),
                raw_text=str(getattr(result, "raw_text", result.text)),
            )
        self._logger.info(
            "STT finished (%s, latency=%.1f ms, success=%s)",
            result.provider,
            result.latency_ms,
            result.success,
        )
        self.finished_result.emit(result, False, False)


class _MicTestWorker(QObject):
    """QThread worker running a quick live microphone hardware check."""

    level_updated = Signal(float)
    completed = Signal(object)  # MicrophoneTestResult

    def __init__(self, audio_manager: AudioManager, device_id: str) -> None:
        super().__init__()
        self._audio = audio_manager
        self._device_id = device_id

    def run(self) -> None:
        try:
            _, dev_name = self._audio.resolve_device(self._device_id)
            outcome = self._audio.record_utterance(
                device_id=self._device_id,
                max_duration_sec=1.5,
                auto_stop_on_silence=False,
                level_callback=self.level_updated.emit,
            )
            if outcome.cancelled:
                self.completed.emit(MicrophoneTestResult(False, dev_name, 0.0, "Microphone test cancelled."))
                return
            pct = int(round(outcome.peak_level * 100))
            self.completed.emit(
                MicrophoneTestResult(
                    True,
                    dev_name,
                    outcome.peak_level,
                    f"Microphone '{dev_name}' active (peak level: {pct}%).",
                )
            )
        except AudioDeviceError as exc:
            self.completed.emit(MicrophoneTestResult(False, self._device_id or "Default", 0.0, str(exc)))


class _ModelDownloadWorker(QObject):
    """QThread worker downloading the lightweight offline Vosk model when requested."""

    progress = Signal(int)
    completed = Signal(bool, str)

    def __init__(self, stt_service: SpeechToTextService) -> None:
        super().__init__()
        self._stt = stt_service

    def run(self) -> None:
        try:
            path = self._stt.download_default_offline_model(progress_callback=self.progress.emit)
            self.completed.emit(True, f"Offline speech model ready at {path.name}.")
        except Exception as exc:
            self.completed.emit(False, f"Offline model download failed: {exc}")


class VoiceController(QObject):
    """Coordinates microphone capture, STT transcription, TTS playback, and Voice Mode."""

    voice_status_changed = Signal(str, str)  # (phase: idle|listening|processing|speaking|wake_standby|error, detail)
    level_updated = Signal(float)
    voice_mode_changed = Signal(bool)
    wake_word_mode_changed = Signal(bool)
    wake_phrase_triggered = Signal()
    recognized_for_input = Signal(str)
    partial_text_ready = Signal(str)
    continuous_utterance_ready = Signal(str)
    activity_requested = Signal(str, str, str)  # (level, category, message)
    notification_requested = Signal(str, str)  # (level, message)
    mic_test_finished = Signal(object)
    model_download_progress = Signal(int)
    model_download_finished = Signal(bool, str)

    def __init__(
        self,
        settings: AppSettings,
        audio_manager: AudioManager | None = None,
        stt_service: SpeechToTextService | None = None,
        tts_service: TextToSpeechService | None = None,
        wake_word_service: WakeWordService | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.settings = settings
        self.audio_manager = audio_manager or AudioManager()
        self.stt_service = stt_service or SpeechToTextService(settings.models_dir)
        self.tts_service = tts_service or TextToSpeechService(self)
        self.wake_word_service = wake_word_service or WakeWordService(
            self.audio_manager,
            self.stt_service,
            parent=self,
        )
        self._logger = get_logger("voice_controller")

        self._voice_mode = False
        self._auto_submit_single_turn = False
        self._wake_word_enabled = False
        self._wake_command_pending = False
        self._defer_wake_to_live = False
        self._shutting_down = False
        self._tts_pending = False
        self._manual_interrupt_pending = False
        self._pending_idle_resume = False
        self._last_tts_end_mono = 0.0
        self.audio_state = AudioStateCoordinator(
            tail_delay_ms=settings.playback_tail_delay_ms,
            voice_barge_in_enabled=settings.voice_barge_in_enabled,
        )
        self._capture_thread: QThread | None = None
        self._capture_worker: _CaptureAndTranscribeWorker | None = None
        self._test_thread: QThread | None = None
        self._test_worker: _MicTestWorker | None = None
        self._download_thread: QThread | None = None
        self._download_worker: _ModelDownloadWorker | None = None
        self._warmup_thread: threading.Thread | None = None

        self.tts_service.speaking_started.connect(self._on_tts_started)
        self.tts_service.speaking_finished.connect(self._on_tts_finished)
        self.tts_service.speaking_error.connect(self._on_tts_error)
        self.wake_word_service.wake_detected.connect(self._on_wake_phrase_detected)
        self.wake_word_service.status_changed.connect(self.voice_status_changed.emit)
        self.wake_word_service.error_occurred.connect(self._on_wake_error)
        self._wake_recovery_timer = QTimer(self)
        self._wake_recovery_timer.setInterval(4000)
        self._wake_recovery_timer.timeout.connect(self._try_recover_wake_word)
        self.apply_settings(settings)

    def is_available(self) -> bool:
        """Fulfill VoiceEngineBoundary: return True when voice input is enabled and backend ready."""
        return self.settings.voice_input_enabled and self.audio_manager.is_available

    @property
    def is_listening(self) -> bool:
        return self._capture_thread is not None and self._capture_thread.isRunning()

    @property
    def is_speaking(self) -> bool:
        return self.tts_service.is_speaking()

    @property
    def voice_mode_enabled(self) -> bool:
        return self._voice_mode

    @property
    def wake_word_enabled(self) -> bool:
        return self._wake_word_enabled

    def apply_settings(self, settings: AppSettings) -> None:
        """Synchronize voice, output speaker, speed, volume, and input settings."""
        self.settings = settings
        self.audio_state.configure(
            tail_delay_ms=settings.playback_tail_delay_ms,
            voice_barge_in_enabled=settings.voice_barge_in_enabled,
        )
        if hasattr(self.tts_service, "set_output_device"):
            self.tts_service.set_output_device(settings.audio_output_device_id)
        if settings.voice_name:
            self.tts_service.set_voice(settings.voice_name)
        self.tts_service.set_rate(settings.speech_rate)
        self.tts_service.set_volume(settings.speech_volume)
        if not settings.voice_input_enabled and (self.is_listening or self._voice_mode or self._wake_word_enabled):
            self.set_voice_mode(False)
            self.set_wake_word_enabled(False)
            self.cancel_listening()

    def list_microphones(self) -> list[AudioDeviceInfo]:
        return self.audio_manager.list_input_devices()

    def list_audio_outputs(self) -> list[AudioOutputDeviceInfo]:
        if hasattr(self.tts_service, "available_output_devices"):
            return self.tts_service.available_output_devices()
        return []

    def list_voices(self) -> list[VoiceInfo]:
        return self.tts_service.available_voices()

    def warmup_offline_model(self) -> None:
        """Asynchronously preload offline Vosk model on a daemon thread (no QObject teardown race)."""
        if (
            self._shutting_down
            or self.settings.stt_provider != "offline_vosk"
            or not self.stt_service.is_offline_model_available()
            or (self._warmup_thread is not None and self._warmup_thread.is_alive())
        ):
            return

        def _load() -> None:
            try:
                t0 = time.perf_counter()
                self.stt_service.get_or_load_model()
                if hasattr(self.stt_service, "prewarm_recognizer"):
                    self.stt_service.prewarm_recognizer(language=getattr(self.settings, "stt_language", "en-IN"))
                self._logger.info("[TIMING] vosk_warmup_and_pool_ms=%.1f", (time.perf_counter() - t0) * 1000.0)
            except Exception as exc:
                self._logger.debug("Vosk warmup skipped: %s", exc)

        thread = threading.Thread(target=_load, name="orbit-vosk-warmup", daemon=True)
        self._warmup_thread = thread
        thread.start()

    def is_offline_model_available(self) -> bool:
        return self.stt_service.is_offline_model_available()

    def diagnose_voice_system(self) -> dict[str, object]:
        """Collect non-destructive hardware, dependency, and offline model diagnostics."""
        from services import speech_to_text as stt_mod

        input_devs = self.list_microphones()
        output_devs = self.list_audio_outputs()
        try:
            _, resolved_mic = self.audio_manager.resolve_device(self.settings.microphone_device_id)
            mic_error = ""
        except AudioDeviceError as exc:
            resolved_mic = ""
            mic_error = str(exc)

        model_dir = self.stt_service.find_offline_model_dir(
            language=getattr(self.settings, "stt_language", "en-IN")
        )
        vosk_installed = stt_mod.vosk is not None
        tts_available = bool(self.tts_service.is_available)
        tts_engine = str(getattr(self.tts_service, "engine_name", "unavailable"))
        neural_available = bool(
            hasattr(self.tts_service, "_neural_provider")
            and getattr(self.tts_service._neural_provider, "is_available", False)
        )
        return {
            "sounddevice_available": bool(self.audio_manager.is_available),
            "voice_input_enabled": bool(self.settings.voice_input_enabled),
            "voice_output_enabled": bool(self.settings.voice_output_enabled),
            "input_device_count": len(input_devs),
            "output_device_count": len(output_devs),
            "selected_microphone": resolved_mic,
            "microphone_error": mic_error,
            "vosk_installed": vosk_installed,
            "offline_model_available": model_dir is not None and vosk_installed,
            "offline_model_name": model_dir.name if model_dir is not None else "",
            "stt_provider": self.settings.stt_provider,
            "tts_available": tts_available,
            "tts_engine": tts_engine,
            "neural_tts_available": neural_available,
            "speech_rate": float(self.settings.speech_rate),
            "offline_ready": bool(input_devs) and model_dir is not None and vosk_installed and tts_available,
        }

    def format_voice_diagnostics(self) -> str:
        """Render a clear user-facing voice diagnostics summary without exposing user paths."""
        diag = self.diagnose_voice_system()
        mic_line = (
            f"OK — {diag['selected_microphone']} ({diag['input_device_count']} device(s))"
            if diag["selected_microphone"]
            else f"MISSING — {diag['microphone_error'] or 'No microphone detected'}"
        )
        model_line = (
            f"Installed ({diag['offline_model_name']})"
            if diag["offline_model_available"]
            else (
                "Not installed (click 'Download Offline Model (~40 MB)' or switch to Online STT)"
                if diag["vosk_installed"]
                else "Vosk library not installed"
            )
        )
        tts_line = (
            f"OK — {diag['tts_engine']} (speed {float(diag['speech_rate']):.2f}x, "
            f"neural={'yes' if diag['neural_tts_available'] else 'no'})"
            if diag["tts_available"]
            else "Unavailable"
        )
        lines = [
            "ORBIT AI — Voice System Diagnostics",
            "",
            f"• Audio Backend (sounddevice): {'OK' if diag['sounddevice_available'] else 'Missing'}",
            f"• Microphone: {mic_line}",
            f"• Speaker / Output Devices: {diag['output_device_count']} detected",
            f"• Speech Recognition Engine: {diag['stt_provider']}",
            f"• Offline Vosk Model: {model_line}",
            f"• Text-to-Speech (TTS): {tts_line}",
            f"• Offline Voice Commands Ready: {'YES' if diag['offline_ready'] else 'NO — see items above'}",
        ]
        if not diag["input_device_count"]:
            lines.append("\nTip: Connect a microphone and verify Windows Settings → Privacy & security → Microphone.")
        return "\n".join(lines)

    def set_voice_mode(self, enabled: bool) -> None:
        """Explicitly enable or disable continuous voice conversation mode."""
        if enabled == self._voice_mode:
            return
        if enabled and not self.settings.voice_input_enabled:
            self.notification_requested.emit("WARNING", "Enable Voice Input in Settings before activating Voice Mode.")
            self.voice_mode_changed.emit(False)
            return

        self._voice_mode = enabled
        self.voice_mode_changed.emit(enabled)
        if enabled:
            self.wake_word_service.stop(paused=True)
            self.activity_requested.emit("INFO", "VOICE", "Continuous Voice Mode enabled.")
            self.start_listening()
        else:
            self.activity_requested.emit("INFO", "VOICE", "Continuous Voice Mode disabled.")
            self.cancel_listening()
            self.stop_speaking()
            if self._wake_word_enabled and self.settings.voice_input_enabled:
                QTimer.singleShot(200, self._resume_wake_word_standby)

    def set_wake_word_enabled(self, enabled: bool) -> None:
        """Enable or disable offline 'Hey ORBIT' wake-word standby mode."""
        if enabled == self._wake_word_enabled:
            return
        if enabled and not self.settings.voice_input_enabled:
            self.notification_requested.emit("WARNING", "Enable Voice Input in Settings before activating Wake Word.")
            self.wake_word_mode_changed.emit(False)
            return
        if enabled and not self.wake_word_service.is_available:
            self.notification_requested.emit(
                "WARNING",
                "Wake Word requires the offline Vosk model. Download it in Settings -> Voice Settings.",
            )
            self.wake_word_mode_changed.emit(False)
            return

        self._wake_word_enabled = enabled
        self._wake_command_pending = False
        self.wake_word_mode_changed.emit(enabled)
        if enabled:
            self.activity_requested.emit("INFO", "VOICE", "Offline Wake Word ('Hey ORBIT') enabled.")
            if not self.is_listening and not self._voice_mode and not self.is_speaking:
                self.audio_state.transition(AudioPhase.WAKE_STANDBY)
                self.wake_word_service.start(self.settings.microphone_device_id)
        else:
            self.wake_word_service.stop(paused=False)
            self.activity_requested.emit("INFO", "VOICE", "Offline Wake Word disabled.")
            if not self.is_listening and not self.is_speaking:
                self.voice_status_changed.emit("idle", "Wake Word disabled.")

    def pause_wake_word(self) -> None:
        """Pause active wake-word microphone standby immediately."""
        if self.wake_word_service.is_active:
            self.wake_word_service.stop(paused=True)
            self.voice_status_changed.emit("idle", "Wake Word standby paused.")

    def _resume_wake_word_standby(self) -> None:
        if (
            not self._shutting_down
            and self._wake_word_enabled
            and self.settings.voice_input_enabled
            and not self._voice_mode
            and not self.is_listening
            and not self.is_speaking
            and not self._tts_pending
            and not self._wake_command_pending
        ):
            rem = self.audio_state.remaining_tail_sec()
            if rem > 0.01:
                QTimer.singleShot(int(rem * 1000) + 20, self._resume_wake_word_standby)
                return
            if self.audio_state.phase == AudioPhase.PLAYBACK_FINISHING:
                self.audio_state.finish_tail_to(AudioPhase.WAKE_STANDBY)
            else:
                self.audio_state.transition(AudioPhase.WAKE_STANDBY)
            if self.wake_word_service.start(self.settings.microphone_device_id):
                self._wake_recovery_timer.stop()
                self.voice_status_changed.emit(
                    "wake_standby",
                    "Standby — Say 'Hey ORBIT' or click Start Talking",
                )

    def ensure_standby_if_idle(self) -> None:
        """Resume continuous Voice Mode listening or wake-word standby cleanly when idle."""
        if (
            self._shutting_down
            or not self.settings.voice_input_enabled
            or self.is_speaking
            or self._tts_pending
            or self._wake_command_pending
        ):
            return
        if self.is_listening:
            self._pending_idle_resume = True
            return
        if self._voice_mode:
            QTimer.singleShot(40, self._resume_voice_mode_listening)
            return
        if (
            self._wake_word_enabled
            and not self.wake_word_service.is_active
            and self.wake_word_service.is_available
        ):
            QTimer.singleShot(180, self._resume_wake_word_standby)

    def _on_wake_phrase_detected(self) -> None:
        if self._shutting_down or not self._wake_word_enabled:
            return
        self.activity_requested.emit("INFO", "VOICE", "Wake phrase 'Hey ORBIT' detected.")
        self.wake_word_service.stop(paused=True)
        self.voice_status_changed.emit("wake_detected", "Wake phrase 'Hey ORBIT' detected — activating...")
        self.wake_phrase_triggered.emit()
        if self._defer_wake_to_live:
            return
        if not self._voice_mode:
            self._voice_mode = True
            self.voice_mode_changed.emit(True)
        self._wake_command_pending = True
        if not self.start_listening(auto_submit=True):
            self._wake_command_pending = False
            self._voice_mode = False
            self.voice_mode_changed.emit(False)
            self.ensure_standby_if_idle()

    def _on_wake_error(self, error_msg: str) -> None:
        if not self.wake_word_service.is_available:
            self._wake_word_enabled = False
            self.wake_word_mode_changed.emit(False)
            self._wake_recovery_timer.stop()
            self.audio_state.transition(AudioPhase.ERROR)
            self.notification_requested.emit("ERROR", error_msg)
            self.voice_status_changed.emit("error", error_msg)
            return

        # Keep user preference enabled so ORBIT auto-recovers once microphone reconnects
        self._logger.warning("Wake-word standby interrupted (%s); scheduling recovery.", error_msg)
        self.audio_state.transition(AudioPhase.ERROR)
        self.notification_requested.emit("ERROR", error_msg)
        self.voice_status_changed.emit("error", error_msg)
        if not self._shutting_down and self._wake_word_enabled and not self._wake_recovery_timer.isActive():
            self._wake_recovery_timer.start()

    def _try_recover_wake_word(self) -> None:
        if self._shutting_down or not self._wake_word_enabled or not self.settings.voice_input_enabled:
            self._wake_recovery_timer.stop()
            return
        if self.wake_word_service.is_active:
            self._wake_recovery_timer.stop()
            return
        if (
            self._voice_mode
            or self.is_listening
            or self.is_speaking
            or self._tts_pending
            or self._wake_command_pending
            or not self.wake_word_service.is_available
        ):
            return
        if self.audio_manager.list_input_devices():
            self._wake_recovery_timer.stop()
            self._logger.info("Microphone device detected again; restoring 'Hey ORBIT' wake-word standby.")
            self.activity_requested.emit("INFO", "VOICE", "Microphone restored — Hey ORBIT standby resumed.")
            self._resume_wake_word_standby()

    def toggle_listening(self) -> None:
        """Start recording if idle, or stop recording to transcribe if currently listening."""
        if self.is_listening:
            self.stop_listening()
        else:
            self.start_listening()

    def start_listening(self, auto_submit: bool | None = None) -> bool:
        """Begin explicit user-triggered microphone capture on a background QThread."""
        if self._shutting_down:
            return False
        if not self.settings.voice_input_enabled:
            self.notification_requested.emit("INFO", "Voice input is disabled in Settings.")
            return False
        if not self.audio_manager.is_available:
            self.notification_requested.emit("ERROR", "Audio capture backend (sounddevice) is unavailable.")
            return False
        if (
            self.settings.stt_provider == "offline_vosk"
            and type(self.stt_service) is SpeechToTextService
            and not self.stt_service.is_offline_model_available()
        ):
            msg = (
                "Offline Vosk speech model is not installed yet. "
                "Open Settings -> Voice and Speech to download it (~40 MB), or switch to Online STT."
            )
            self.notification_requested.emit("WARNING", msg)
            self.voice_status_changed.emit(
                "error",
                "Offline voice model missing — download it in Settings -> Voice and Speech.",
            )
            return False
        if self.is_listening:
            self._logger.debug("Ignored duplicate start_listening while already recording.")
            return False
        if (
            self._tts_pending
            or self.is_speaking
            or self.audio_state.phase in {AudioPhase.PROCESSING, AudioPhase.SPEAKING, AudioPhase.PLAYBACK_FINISHING}
        ):
            self._logger.debug("Blocked start_listening because audio playback/processing/tail guard is still active.")
            return False
        if auto_submit is not None:
            self._auto_submit_single_turn = bool(auto_submit)
        self._pending_idle_resume = False

        # Pause wake-word stream while full microphone capture runs so the device isn't contended
        if self.wake_word_service.is_active:
            self.wake_word_service.stop(paused=True)

        self.audio_state.transition(AudioPhase.LISTENING)

        thread = QThread(self)
        worker = _CaptureAndTranscribeWorker(
            audio_manager=self.audio_manager,
            stt_service=self.stt_service,
            device_id=self.settings.microphone_device_id,
            stt_provider=self.settings.stt_provider,
            continuous_mode=self._voice_mode,
            mic_sensitivity=self.settings.mic_sensitivity,
            stt_language=getattr(self.settings, "stt_language", "en-IN"),
        )
        worker.moveToThread(thread)

        thread.started.connect(worker.run)
        worker.level_updated.connect(self.level_updated.emit)
        worker.phase_changed.connect(self.voice_status_changed.emit)
        worker.partial_text_ready.connect(self.partial_text_ready.emit)
        worker.finished_result.connect(self._on_capture_finished)
        worker.failed.connect(self._on_capture_failed)
        worker.finished_result.connect(thread.quit)
        worker.failed.connect(thread.quit)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(self._clear_capture_refs)

        self._capture_thread = thread
        self._capture_worker = worker
        self.voice_status_changed.emit("listening", "Listening... Speak clearly or click Stop.")
        thread.start()
        return True

    def stop_listening(self) -> None:
        """Stop active recording cleanly and proceed to speech-to-text transcription."""
        if self.is_listening:
            self.audio_manager.stop_recording()
            self.voice_status_changed.emit("processing", "Finalizing audio...")

    def cancel_listening(self) -> None:
        """Abort active recording immediately without transcribing."""
        if self.is_listening:
            self.audio_manager.cancel_recording()
            self.level_updated.emit(0.0)
            self.voice_status_changed.emit("idle", "Recording cancelled.")

    def speak_response(self, text: str) -> bool:
        """Speak assistant response text if voice output is enabled (with duplicate guard and timing log)."""
        if self._shutting_down or not self.settings.voice_output_enabled:
            self._logger.debug("Skipping TTS speak_response (shutting_down=%s, voice_output=%s).", self._shutting_down, self.settings.voice_output_enabled)
            return False
        norm_tts = " ".join((text or "").split()).strip().lower()
        now_tts = time.monotonic()
        last_norm = getattr(self, "_last_spoken_norm", "")
        last_ts = getattr(self, "_last_spoken_ts", 0.0)
        if norm_tts and norm_tts == last_norm and (now_tts - last_ts) < 1.5 and self.is_speaking:
            self._logger.debug("Suppressed duplicate TTS utterance while already speaking same text.")
            return False
        self._last_spoken_norm = norm_tts
        self._last_spoken_ts = now_tts
        t_tts0 = time.perf_counter()
        if self.wake_word_service.is_active:
            self.wake_word_service.stop(paused=True)
        if self.is_listening:
            self.audio_manager.cancel_recording()
        self._manual_interrupt_pending = False
        self._tts_pending = True
        self.audio_state.transition(AudioPhase.PROCESSING)
        if hasattr(self.tts_service, "set_output_device"):
            self.tts_service.set_output_device(self.settings.audio_output_device_id)
        self.tts_service.set_rate(self.settings.speech_rate)
        self.tts_service.set_volume(self.settings.speech_volume)
        self.tts_service.set_voice(self.settings.voice_name)
        started = self.tts_service.speak(text)
        tts_ms = (time.perf_counter() - t_tts0) * 1000.0
        self._logger.info("TTS speak_response dispatch took %.1f ms (started=%s).", tts_ms, started)
        if not started:
            self._tts_pending = False
        return started

    def supports_streaming_tts(self) -> bool:
        """Return True when the active TTS backend can play sentence chunks incrementally."""
        return bool(getattr(self.tts_service, "supports_streaming", False))

    def prewarm_tts(self) -> None:
        """Pre-connect neural TTS WebSocket cleanly off the UI thread ahead of first sentence."""
        if not self._shutting_down and self.settings.voice_output_enabled:
            if hasattr(self.tts_service, "set_voice"):
                self.tts_service.set_voice(self.settings.voice_name)
            fn = getattr(self.tts_service, "prewarm", None)
            if callable(fn):
                fn()

    def begin_streaming_speech(self) -> bool:
        """Open a streaming TTS session while immediately gating microphone and wake word against echo."""
        if self._shutting_down or not self.settings.voice_output_enabled or not self.supports_streaming_tts():
            return False
        if self.wake_word_service.is_active:
            self.wake_word_service.stop(paused=True)
        if self.is_listening:
            self.audio_manager.cancel_recording()
        self._manual_interrupt_pending = False
        self._tts_pending = True
        self.audio_state.transition(AudioPhase.PROCESSING)
        if hasattr(self.tts_service, "set_output_device"):
            self.tts_service.set_output_device(self.settings.audio_output_device_id)
        self.tts_service.set_rate(self.settings.speech_rate)
        self.tts_service.set_volume(self.settings.speech_volume)
        self.tts_service.set_voice(self.settings.voice_name)
        started = bool(self.tts_service.begin_stream())
        if not started:
            self._tts_pending = False
        return started

    def push_streaming_speech(self, sentence: str) -> bool:
        """Forward a newly completed AI response sentence to the active streaming TTS worker."""
        if self._shutting_down or not self.settings.voice_output_enabled:
            return False
        push_fn = getattr(self.tts_service, "push_stream_text", None)
        return bool(push_fn(sentence)) if callable(push_fn) else False

    def end_streaming_speech(self) -> None:
        """Signal that the AI response stream finished generating sentences."""
        end_fn = getattr(self.tts_service, "end_stream", None)
        if callable(end_fn):
            end_fn()

    def stop_speaking(self) -> None:
        """Immediately halt active speech playback (intentional user interrupt)."""
        self._manual_interrupt_pending = True
        self._tts_pending = False
        was_active = self.tts_service.is_speaking() or self.audio_state.phase in {
            AudioPhase.SPEAKING,
            AudioPhase.PLAYBACK_FINISHING,
            AudioPhase.PROCESSING,
        }
        self.tts_service.stop()
        # If tts_service.stop() did not emit speaking_finished synchronously, resume cleanly now
        if self._manual_interrupt_pending and was_active and not self.tts_service.is_speaking():
            self._manual_interrupt_pending = False
            if self._voice_mode and self.settings.voice_input_enabled and not self.is_listening:
                self.audio_state.interrupt_to_listening()
                self.voice_status_changed.emit("listening", "Playback stopped — listening...")
                QTimer.singleShot(80, self.start_listening)
            elif not self._voice_mode:
                self.audio_state.transition(AudioPhase.IDLE)
                self.voice_status_changed.emit("idle", "Playback stopped.")

    def test_voice(self) -> bool:
        """Speak a short verification phrase using the currently selected voice settings."""
        if not self.tts_service.is_available:
            self.notification_requested.emit("ERROR", "No Windows text-to-speech engine found.")
            return False
        if hasattr(self.tts_service, "set_output_device"):
            self.tts_service.set_output_device(self.settings.audio_output_device_id)
        self.tts_service.set_rate(self.settings.speech_rate)
        self.tts_service.set_volume(self.settings.speech_volume)
        self.tts_service.set_voice(self.settings.voice_name)
        return self.tts_service.speak("ORBIT AI voice interface online and calibrated.")

    def preview_voice(self, voice_name: str = "") -> bool:
        """Speak a natural preview sample for any specific voice selected in Settings."""
        if not self.tts_service.is_available:
            self.notification_requested.emit("ERROR", "No text-to-speech engine found.")
            return False
        if hasattr(self.tts_service, "set_output_device"):
            self.tts_service.set_output_device(self.settings.audio_output_device_id)
        self.tts_service.set_rate(self.settings.speech_rate)
        self.tts_service.set_volume(self.settings.speech_volume)
        target = (voice_name or "").strip()
        self.tts_service.set_voice(target)
        if not target:
            sample = (
                "Hello! I am ORBIT AI speaking with your recommended natural voice. "
                "Your schedule is clear, and all systems are running smoothly."
            )
        else:
            label = target.replace("Microsoft ", "").split(" - ")[0].replace("en-US-", "").replace("en-IN-", "").replace("en-GB-", "").replace("Neural", "")
            sample = (
                f"Hello! This is {label} on ORBIT AI. "
                "Your battery is at 95 percent, and everything is ready when you are."
            )
        return self.tts_service.speak(sample)

    def test_microphone(self) -> None:
        """Run a short live microphone capture test in the background."""
        if self.is_listening or (self._test_thread is not None and self._test_thread.isRunning()):
            self.notification_requested.emit("WARNING", "Microphone is already active.")
            return

        thread = QThread(self)
        worker = _MicTestWorker(self.audio_manager, self.settings.microphone_device_id)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.level_updated.connect(self.level_updated.emit)
        worker.completed.connect(self._on_mic_test_completed)
        worker.completed.connect(thread.quit)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(self._clear_test_refs)

        self._test_thread = thread
        self._test_worker = worker
        thread.start()

    def download_offline_model(self) -> None:
        """Download the default offline Vosk model on a background QThread."""
        if self._download_thread is not None and self._download_thread.isRunning():
            return
        thread = QThread(self)
        worker = _ModelDownloadWorker(self.stt_service)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.progress.connect(self.model_download_progress.emit)
        worker.completed.connect(self.model_download_finished.emit)
        worker.completed.connect(thread.quit)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(self._clear_download_refs)

        self._download_thread = thread
        self._download_worker = worker
        thread.start()

    def _clear_capture_refs(self) -> None:
        self._capture_thread = None
        self._capture_worker = None
        if self._pending_idle_resume:
            self._pending_idle_resume = False
            self.ensure_standby_if_idle()

    def _clear_test_refs(self) -> None:
        self._test_thread = None
        self._test_worker = None

    def _clear_download_refs(self) -> None:
        self._download_thread = None
        self._download_worker = None

    def _on_mic_test_completed(self, result: MicrophoneTestResult) -> None:
        self.level_updated.emit(0.0)
        self.mic_test_finished.emit(result)
        level = "INFO" if result.success else "WARNING"
        self.notification_requested.emit(level, result.message)

    def _on_capture_finished(
        self,
        result: SpeechRecognitionResult | None,
        cancelled: bool,
        silence_timeout: bool,
    ) -> None:
        self.level_updated.emit(0.0)
        self.partial_text_ready.emit("")
        from_wake = self._wake_command_pending
        self._wake_command_pending = False

        auto_submit = self._auto_submit_single_turn
        self._auto_submit_single_turn = False

        tts_or_tail_active = (
            self._tts_pending
            or self.is_speaking
            or self.audio_state.phase in {AudioPhase.PROCESSING, AudioPhase.SPEAKING, AudioPhase.PLAYBACK_FINISHING}
        )
        if cancelled:
            self.partial_text_ready.emit("")
            if tts_or_tail_active:
                self._logger.debug("Cancelled mic capture drained cleanly while TTS/processing stayed active.")
                return
            self.audio_state.transition(AudioPhase.IDLE)
            self.voice_status_changed.emit("idle", "Stopped.")
            if self._wake_word_enabled and not self._voice_mode:
                QTimer.singleShot(180, self._resume_wake_word_standby)
            return

        if silence_timeout or result is None:
            self.partial_text_ready.emit("")
            if tts_or_tail_active:
                return
            if self._voice_mode and self.settings.voice_input_enabled and not self._shutting_down:
                self.audio_state.transition(AudioPhase.LISTENING)
                self.voice_status_changed.emit(
                    "listening",
                    "Listening... Say a command, 'Goodbye ORBIT', or 'Stop Listening'.",
                )
                QTimer.singleShot(60, self._resume_voice_mode_listening)
                return
            msg = "No speech detected (silence timeout)."
            self.audio_state.transition(AudioPhase.IDLE)
            self.notification_requested.emit("INFO", msg)
            self.voice_status_changed.emit("idle", msg)
            if self._wake_word_enabled and not self._voice_mode:
                QTimer.singleShot(200, self._resume_wake_word_standby)
            return

        if not result.success or not result.text:
            self.partial_text_ready.emit("")
            if tts_or_tail_active:
                return
            err = result.error or "Speech recognition could not capture clear words."
            if self._voice_mode and self.settings.voice_input_enabled and not self._shutting_down:
                self.audio_state.transition(AudioPhase.LISTENING)
                self.voice_status_changed.emit(
                    "listening",
                    "Listening... Speak clearly, or say 'Goodbye ORBIT' / 'Stop Listening'.",
                )
                QTimer.singleShot(100, self._resume_voice_mode_listening)
                return
            self.notification_requested.emit("WARNING", err)
            self.activity_requested.emit("WARNING", "VOICE", err)
            self.audio_state.transition(AudioPhase.IDLE)
            if "no speech" in err.lower() or "closer to the microphone" in err.lower():
                self.voice_status_changed.emit("idle", err)
            else:
                self.voice_status_changed.emit("error", err)
            if self._wake_word_enabled and not self._voice_mode:
                QTimer.singleShot(250, self._resume_wake_word_standby)
            return

        if self._tts_pending or self.is_speaking or self.audio_state.phase in {AudioPhase.SPEAKING, AudioPhase.PLAYBACK_FINISHING}:
            self.partial_text_ready.emit("")
            self._logger.debug("Discarded late microphone capture while ORBIT is speaking/finishing playback.")
            self.voice_status_changed.emit("speaking", "Speaking response...")
            return

        from services.speech_to_text import is_voice_exit_command

        exit_requested, _exit_kind = is_voice_exit_command(result.text)
        if exit_requested:
            self.partial_text_ready.emit("")
            if self._voice_mode:
                self._voice_mode = False
                self.voice_mode_changed.emit(False)
            self._auto_submit_single_turn = False
            self.audio_state.transition(AudioPhase.PROCESSING)
            self.voice_status_changed.emit("processing", "Ending conversation...")
            self.continuous_utterance_ready.emit(result.text)
            return

        if result.latency_ms > 0:
            self.activity_requested.emit(
                "INFO",
                "VOICE",
                f"Speech recognized ({result.provider}, {result.latency_ms:.0f} ms).",
            )
        else:
            self.activity_requested.emit("INFO", "VOICE", f"Speech recognized ({result.provider}).")
        if getattr(result, "needs_clarification", False):
            self.partial_text_ready.emit("")
            prompt = str(getattr(result, "clarification_prompt", "") or "").strip() or (
                f'Uncertain speech recognition ("{result.text}"). Please confirm or edit before sending.'
            )
            self.activity_requested.emit("WARNING", "VOICE", prompt)
            self.notification_requested.emit("WARNING", prompt)
            self.recognized_for_input.emit(result.text)
            if self._voice_mode and self.settings.voice_input_enabled and not self._shutting_down:
                self.audio_state.transition(AudioPhase.LISTENING)
                self.voice_status_changed.emit("listening", prompt)
                QTimer.singleShot(140, self._resume_voice_mode_listening)
                return
            self.audio_state.transition(AudioPhase.IDLE)
            self.voice_status_changed.emit("idle", prompt)
            if self._wake_word_enabled and not self._voice_mode:
                QTimer.singleShot(250, self._resume_wake_word_standby)
            return

        self._logger.info(
            "[TIMING] speech_finalized_stt_ms=%.1f (provider=%s, len=%d)",
            result.latency_ms,
            result.provider,
            len(result.text),
        )
        if self._voice_mode or from_wake or auto_submit:
            self.partial_text_ready.emit("")
            self.audio_state.transition(AudioPhase.PROCESSING)
            self.voice_status_changed.emit("processing", "Processing command...")
            self.continuous_utterance_ready.emit(result.text)
            if self._wake_word_enabled and not self._voice_mode and not self.settings.voice_output_enabled:
                QTimer.singleShot(250, self._resume_wake_word_standby)
        else:
            self.partial_text_ready.emit("")
            self.audio_state.transition(AudioPhase.IDLE)
            self.recognized_for_input.emit(result.text)
            self.voice_status_changed.emit("idle", "Speech transcribed to command input.")
            if self._wake_word_enabled and not self._voice_mode:
                QTimer.singleShot(250, self._resume_wake_word_standby)

    def _on_capture_failed(self, error_msg: str) -> None:
        self.level_updated.emit(0.0)
        self._wake_command_pending = False
        if self._voice_mode:
            self._voice_mode = False
            self.voice_mode_changed.emit(False)
        self.audio_state.transition(AudioPhase.ERROR)
        self.activity_requested.emit("ERROR", "VOICE", error_msg)
        self.notification_requested.emit("ERROR", error_msg)
        self.voice_status_changed.emit("error", error_msg)
        if (
            not self._shutting_down
            and self._wake_word_enabled
            and self.settings.voice_input_enabled
            and self.wake_word_service.is_available
            and not self._wake_recovery_timer.isActive()
        ):
            self._wake_recovery_timer.start()

    def _on_tts_started(self, _text: str) -> None:
        self._tts_pending = False
        self._manual_interrupt_pending = False
        if self.wake_word_service.is_active:
            self.wake_word_service.stop(paused=True)
        if self.is_listening:
            self.audio_manager.cancel_recording()
        self.audio_state.enter_speaking()
        self._logger.info("UI speaking state entered.")
        self.voice_status_changed.emit("speaking", "Speaking response...")

    def _on_tts_finished(self) -> None:
        self._tts_pending = False
        self._last_tts_end_mono = time.monotonic()
        if self._shutting_down:
            self.audio_state.transition(AudioPhase.IDLE)
            return
        if self._manual_interrupt_pending:
            self._manual_interrupt_pending = False
            if self._voice_mode and self.settings.voice_input_enabled:
                self.audio_state.interrupt_to_listening()
                self.voice_status_changed.emit("listening", "Playback stopped — listening...")
                QTimer.singleShot(80, self.start_listening)
            elif self._wake_word_enabled and self.settings.voice_input_enabled:
                self.audio_state.transition(AudioPhase.WAKE_STANDBY)
                self.voice_status_changed.emit("wake_standby", "Playback stopped — Wake Word active.")
                QTimer.singleShot(150, self._resume_wake_word_standby)
            else:
                self.audio_state.transition(AudioPhase.IDLE)
                self.voice_status_changed.emit("idle", "Playback stopped.")
            return

        delay_s = self.audio_state.enter_playback_finishing()
        tail_ms = int(round(delay_s * 1000.0))
        delay_qt_ms = max(150, tail_ms + 20)
        if self._voice_mode and self.settings.voice_input_enabled:
            self.voice_status_changed.emit("playback_finishing", f"Finishing audio playback ({tail_ms} ms)...")
            QTimer.singleShot(delay_qt_ms, self._resume_voice_mode_listening)
        elif self._wake_word_enabled and self.settings.voice_input_enabled:
            self.voice_status_changed.emit("playback_finishing", f"Finishing audio playback ({tail_ms} ms)...")
            QTimer.singleShot(delay_qt_ms, self._resume_wake_word_standby)
        else:
            self.voice_status_changed.emit("playback_finishing", f"Finishing audio playback ({tail_ms} ms)...")
            QTimer.singleShot(delay_qt_ms, self._finish_playback_to_idle)

    def _finish_playback_to_idle(self) -> None:
        if not self._shutting_down and not self._voice_mode and not self.is_listening and not self.is_speaking:
            rem = self.audio_state.remaining_tail_sec()
            if rem > 0.01:
                QTimer.singleShot(int(rem * 1000) + 20, self._finish_playback_to_idle)
                return
            self.audio_state.finish_tail_to(AudioPhase.IDLE)
            self.voice_status_changed.emit("idle", "Ready — click Start Talking to speak.")

    def _resume_voice_mode_listening(self) -> None:
        if self._shutting_down or not self._voice_mode or self.is_speaking or self._tts_pending:
            return
        if self.is_listening:
            self._pending_idle_resume = True
            return
        rem = self.audio_state.remaining_tail_sec()
        if rem > 0.01:
            QTimer.singleShot(int(rem * 1000) + 20, self._resume_voice_mode_listening)
            return
        if self.audio_state.phase == AudioPhase.PLAYBACK_FINISHING:
            done, resume_ms = self.audio_state.finish_tail_to(AudioPhase.LISTENING)
            if done:
                self._logger.info("Classic playback tail finished in %.1f ms; resuming microphone.", resume_ms)
        else:
            self.audio_state.transition(AudioPhase.LISTENING)
        self.start_listening()

    def _on_tts_error(self, error_msg: str) -> None:
        self._tts_pending = False
        self._manual_interrupt_pending = False
        self._last_tts_end_mono = time.monotonic()
        self.audio_state.transition(AudioPhase.ERROR)
        self.notification_requested.emit("ERROR", f"Speech playback error: {error_msg}")
        self.voice_status_changed.emit("error", error_msg)
        if self._voice_mode and self.settings.voice_input_enabled and not self._shutting_down:
            QTimer.singleShot(300, self._resume_voice_mode_listening)
        elif self._wake_word_enabled and not self._voice_mode and self.settings.voice_input_enabled and not self._shutting_down:
            QTimer.singleShot(600, self._resume_wake_word_standby)

    def shutdown(self) -> None:
        """Stop all voice workers, microphone streams, and TTS playback cleanly."""
        self._shutting_down = True
        self._voice_mode = False
        self._auto_submit_single_turn = False
        self._wake_word_enabled = False
        self._wake_recovery_timer.stop()
        self.wake_word_service.stop(paused=False)
        self.audio_manager.cancel_recording()
        self.tts_service.shutdown()
        for thread in (self._capture_thread, self._test_thread, self._download_thread):
            if thread is not None and thread.isRunning():
                thread.quit()
                thread.wait(2000)
        if self._warmup_thread is not None and self._warmup_thread.is_alive():
            self._warmup_thread.join(timeout=1.5)
