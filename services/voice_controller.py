"""Background worker orchestration for ORBIT AI voice input, TTS output, and continuous voice mode."""

from __future__ import annotations

from PySide6.QtCore import QObject, QThread, QTimer, Signal

from config.settings import AppSettings
from services.audio_manager import AudioDeviceError, AudioDeviceInfo, AudioManager, MicrophoneTestResult
from services.logging_service import get_logger
from services.speech_to_text import SpeechRecognitionResult, SpeechToTextService
from services.text_to_speech import TextToSpeechService, VoiceInfo


class _CaptureAndTranscribeWorker(QObject):
    """QThread worker that captures one microphone utterance and transcribes it off the UI thread."""

    level_updated = Signal(float)
    phase_changed = Signal(str, str)
    finished_result = Signal(object, bool, bool)  # (SpeechRecognitionResult | None, cancelled, silence_timeout)
    failed = Signal(str)

    def __init__(
        self,
        audio_manager: AudioManager,
        stt_service: SpeechToTextService,
        device_id: str,
        stt_provider: str,
        continuous_mode: bool,
    ) -> None:
        super().__init__()
        self._audio = audio_manager
        self._stt = stt_service
        self._device_id = device_id
        self._stt_provider = stt_provider
        self._continuous = continuous_mode

    def run(self) -> None:
        try:
            outcome = self._audio.record_utterance(
                device_id=self._device_id,
                max_duration_sec=15.0,
                silence_timeout_sec=2.0,
                initial_silence_timeout_sec=6.0,
                auto_stop_on_silence=True,
                level_callback=self.level_updated.emit,
            )
        except AudioDeviceError as exc:
            self.failed.emit(str(exc))
            return

        if outcome.cancelled:
            self.finished_result.emit(None, True, False)
            return

        if outcome.reason == "silence_timeout" and outcome.peak_level < 0.03:
            self.finished_result.emit(None, False, True)
            return

        self.phase_changed.emit("processing", "Processing speech...")
        result = self._stt.transcribe(
            pcm_bytes=outcome.audio_bytes,
            sample_rate=outcome.sample_rate,
            provider=self._stt_provider,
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

    voice_status_changed = Signal(str, str)  # (phase: idle|listening|processing|speaking|error, detail)
    level_updated = Signal(float)
    voice_mode_changed = Signal(bool)
    recognized_for_input = Signal(str)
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
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.settings = settings
        self.audio_manager = audio_manager or AudioManager()
        self.stt_service = stt_service or SpeechToTextService(settings.models_dir)
        self.tts_service = tts_service or TextToSpeechService(self)
        self._logger = get_logger("voice_controller")

        self._voice_mode = False
        self._shutting_down = False
        self._capture_thread: QThread | None = None
        self._capture_worker: _CaptureAndTranscribeWorker | None = None
        self._test_thread: QThread | None = None
        self._test_worker: _MicTestWorker | None = None
        self._download_thread: QThread | None = None
        self._download_worker: _ModelDownloadWorker | None = None

        self.tts_service.speaking_started.connect(self._on_tts_started)
        self.tts_service.speaking_finished.connect(self._on_tts_finished)
        self.tts_service.speaking_error.connect(self._on_tts_error)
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

    def apply_settings(self, settings: AppSettings) -> None:
        """Synchronize voice, speed, volume, and input settings."""
        self.settings = settings
        if settings.voice_name:
            self.tts_service.set_voice(settings.voice_name)
        self.tts_service.set_rate(settings.speech_rate)
        self.tts_service.set_volume(settings.speech_volume)
        if not settings.voice_input_enabled and (self.is_listening or self._voice_mode):
            self.set_voice_mode(False)
            self.cancel_listening()

    def list_microphones(self) -> list[AudioDeviceInfo]:
        return self.audio_manager.list_input_devices()

    def list_voices(self) -> list[VoiceInfo]:
        return self.tts_service.available_voices()

    def is_offline_model_available(self) -> bool:
        return self.stt_service.is_offline_model_available()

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
            self.activity_requested.emit("INFO", "VOICE", "Continuous Voice Mode enabled.")
            self.start_listening()
        else:
            self.activity_requested.emit("INFO", "VOICE", "Continuous Voice Mode disabled.")
            self.cancel_listening()
            self.stop_speaking()

    def toggle_listening(self) -> None:
        """Start recording if idle, or stop recording to transcribe if currently listening."""
        if self.is_listening:
            self.stop_listening()
        else:
            self.start_listening()

    def start_listening(self) -> bool:
        """Begin explicit user-triggered microphone capture on a background QThread."""
        if self._shutting_down:
            return False
        if not self.settings.voice_input_enabled:
            self.notification_requested.emit("INFO", "Voice input is disabled in Settings.")
            return False
        if not self.audio_manager.is_available:
            self.notification_requested.emit("ERROR", "Audio capture backend (sounddevice) is unavailable.")
            return False
        if self.is_listening:
            return True

        # Do not record while ORBIT is actively speaking
        if self.tts_service.is_speaking():
            self.tts_service.stop()

        thread = QThread(self)
        worker = _CaptureAndTranscribeWorker(
            audio_manager=self.audio_manager,
            stt_service=self.stt_service,
            device_id=self.settings.microphone_device_id,
            stt_provider=self.settings.stt_provider,
            continuous_mode=self._voice_mode,
        )
        worker.moveToThread(thread)

        thread.started.connect(worker.run)
        worker.level_updated.connect(self.level_updated.emit)
        worker.phase_changed.connect(self.voice_status_changed.emit)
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
        """Speak assistant response text if voice output is enabled."""
        if self._shutting_down or not self.settings.voice_output_enabled:
            return False
        self.tts_service.set_rate(self.settings.speech_rate)
        self.tts_service.set_volume(self.settings.speech_volume)
        if self.settings.voice_name:
            self.tts_service.set_voice(self.settings.voice_name)
        return self.tts_service.speak(text)

    def stop_speaking(self) -> None:
        """Immediately halt active speech playback."""
        self.tts_service.stop()

    def test_voice(self) -> bool:
        """Speak a short verification phrase using the currently selected voice settings."""
        if not self.tts_service.is_available:
            self.notification_requested.emit("ERROR", "No Windows text-to-speech engine found.")
            return False
        self.tts_service.set_rate(self.settings.speech_rate)
        self.tts_service.set_volume(self.settings.speech_volume)
        if self.settings.voice_name:
            self.tts_service.set_voice(self.settings.voice_name)
        return self.tts_service.speak("ORBIT AI voice interface online and calibrated.")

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
        if cancelled:
            self.voice_status_changed.emit("idle", "Recording cancelled.")
            return

        if silence_timeout or result is None:
            msg = "No speech detected (silence timeout)."
            if self._voice_mode:
                self._voice_mode = False
                self.voice_mode_changed.emit(False)
                msg = "No speech detected. Continuous Voice Mode paused."
            self.notification_requested.emit("INFO", msg)
            self.voice_status_changed.emit("idle", msg)
            return

        if not result.success or not result.text:
            err = result.error or "Speech recognition returned no text."
            self.notification_requested.emit("WARNING", err)
            self.activity_requested.emit("WARNING", "VOICE", err)
            self.voice_status_changed.emit("error", err)
            if self._voice_mode:
                self._voice_mode = False
                self.voice_mode_changed.emit(False)
            return

        self.activity_requested.emit("INFO", "VOICE", f"Speech recognized ({result.provider}).")
        if self._voice_mode:
            self.continuous_utterance_ready.emit(result.text)
        else:
            self.recognized_for_input.emit(result.text)
            self.voice_status_changed.emit("completed", "Speech transcribed to command input.")

    def _on_capture_failed(self, error_msg: str) -> None:
        self.level_updated.emit(0.0)
        if self._voice_mode:
            self._voice_mode = False
            self.voice_mode_changed.emit(False)
        self.activity_requested.emit("ERROR", "VOICE", error_msg)
        self.notification_requested.emit("ERROR", error_msg)
        self.voice_status_changed.emit("error", error_msg)

    def _on_tts_started(self, _text: str) -> None:
        self.voice_status_changed.emit("speaking", "Speaking response...")

    def _on_tts_finished(self) -> None:
        if self._shutting_down:
            return
        if self._voice_mode and self.settings.voice_input_enabled:
            self.voice_status_changed.emit("completed", "Response spoken. Resuming listening...")
            QTimer.singleShot(250, self._resume_voice_mode_listening)
        else:
            self.voice_status_changed.emit("completed", "Speech output finished.")

    def _resume_voice_mode_listening(self) -> None:
        if not self._shutting_down and self._voice_mode and not self.is_listening:
            self.start_listening()

    def _on_tts_error(self, error_msg: str) -> None:
        self.notification_requested.emit("ERROR", f"Speech playback error: {error_msg}")
        self.voice_status_changed.emit("error", error_msg)

    def shutdown(self) -> None:
        """Stop all voice workers, microphone streams, and TTS playback cleanly."""
        self._shutting_down = True
        self._voice_mode = False
        self.audio_manager.cancel_recording()
        self.tts_service.shutdown()
        for thread in (self._capture_thread, self._test_thread, self._download_thread):
            if thread is not None and thread.isRunning():
                thread.quit()
                thread.wait(2000)
