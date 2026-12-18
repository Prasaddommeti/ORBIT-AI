"""Automated tests for ORBIT AI Part 3 Voice Intelligence & Speech Interface."""

from __future__ import annotations

import math
import time
from array import array
from pathlib import Path

from PySide6.QtCore import QObject, Signal
from PySide6.QtTextToSpeech import QTextToSpeech
from PySide6.QtWidgets import QApplication

import main as orbit_main
from config.settings import AppSettings
from core.app_controller import AppController
from core.event_manager import EventManager
from core.state import AppState
from database.db_manager import DatabaseManager
from services.audio_manager import (
    AudioDeviceError,
    AudioDeviceInfo,
    AudioManager,
    RecordingOutcome,
    compute_pcm16_rms_level,
)
from services.speech_to_text import SpeechRecognitionResult, SpeechToTextService
from services.text_to_speech import TextToSpeechService
from services.voice_controller import VoiceController


class _MockTTSBackend(QObject):
    """Lightweight Qt-compatible TTS backend double for deterministic unit tests."""

    stateChanged = Signal(QTextToSpeech.State)
    errorOccurred = Signal(QTextToSpeech.ErrorReason, str)

    def __init__(self) -> None:
        super().__init__()
        self._state = QTextToSpeech.State.Ready
        self.spoken: list[str] = []
        self.stop_calls = 0
        self.rate = 0.0
        self.volume = 1.0

    def state(self) -> QTextToSpeech.State:
        return self._state

    def availableVoices(self) -> list:  # noqa: N802
        return []

    def setVoice(self, voice) -> None:  # noqa: N802
        return None

    def setRate(self, rate: float) -> None:  # noqa: N802
        self.rate = rate

    def setVolume(self, volume: float) -> None:  # noqa: N802
        self.volume = volume

    def say(self, text: str) -> None:
        self.spoken.append(text)
        self._state = QTextToSpeech.State.Speaking
        self.stateChanged.emit(self._state)

    def finish(self) -> None:
        self._state = QTextToSpeech.State.Ready
        self.stateChanged.emit(self._state)

    def stop(self) -> None:
        self.stop_calls += 1
        self._state = QTextToSpeech.State.Ready
        self.stateChanged.emit(self._state)


class _StubAudioManager(AudioManager):
    """AudioManager test double simulating live capture, disconnection, and cancellation."""

    def __init__(self, fail_message: str = "", cancel_on_record: bool = False) -> None:
        super().__init__()
        self.fail_message = fail_message
        self.cancel_on_record = cancel_on_record
        self.record_calls = 0

    def list_input_devices(self) -> list[AudioDeviceInfo]:
        return [
            AudioDeviceInfo(0, "Test USB Microphone", 1, 16000.0, True),
            AudioDeviceInfo(1, "Headset Mic", 1, 16000.0, False),
        ]

    def resolve_device(self, device_id: str = "") -> tuple[int | None, str]:
        return 0, device_id or "Test USB Microphone"

    def record_utterance(self, **kwargs) -> RecordingOutcome:
        self.record_calls += 1
        level_cb = kwargs.get("level_callback")
        if level_cb:
            level_cb(0.42)
        if self.fail_message:
            raise AudioDeviceError(self.fail_message)
        if self.cancel_on_record:
            return RecordingOutcome(b"", 16000, 0.2, 0.0, cancelled=True, reason="cancelled")
        pcm = array("h", [int(4000 * math.sin(i * 0.1)) for i in range(1600)]).tobytes()
        return RecordingOutcome(pcm, 16000, 0.1, 0.45, cancelled=False, reason="completed")


class _StubSTTService(SpeechToTextService):
    def __init__(self, models_dir: Path, text: str = "open file explorer") -> None:
        super().__init__(models_dir)
        self.text = text
        self.transcribe_calls = 0

    def is_offline_model_available(self) -> bool:
        return True

    def transcribe(
        self,
        pcm_bytes: bytes,
        sample_rate: int = 16000,
        provider: str = "offline_vosk",
    ) -> SpeechRecognitionResult:
        self.transcribe_calls += 1
        return SpeechRecognitionResult(True, self.text, provider)


def test_audio_rms_and_missing_offline_model_handling(tmp_path: Path) -> None:
    silent = b"\x00\x00" * 400
    assert compute_pcm16_rms_level(silent) == 0.0

    tone = array("h", [8000, -8000] * 200).tobytes()
    assert 0.2 < compute_pcm16_rms_level(tone) <= 1.0

    stt = SpeechToTextService(tmp_path / "models")
    assert stt.is_offline_model_available() is False
    empty_res = stt.transcribe(b"", 16000, "offline_vosk")
    assert empty_res.success is False

    missing_res = stt.transcribe(tone, 16000, "offline_vosk")
    assert missing_res.success is False
    assert "not found" in missing_res.error.lower()


def test_tts_service_prevents_overlap_and_handles_controls(qapp: QApplication) -> None:
    backend = _MockTTSBackend()
    tts = TextToSpeechService(backend=backend)
    assert tts.is_available is True

    tts.set_rate(1.5)
    assert backend.rate == 0.5
    tts.set_volume(0.6)
    assert backend.volume == 0.6

    finished_events: list[bool] = []
    tts.speaking_finished.connect(lambda: finished_events.append(True))

    assert tts.speak("First phrase") is True
    assert tts.is_speaking() is True

    # Speaking again must stop the prior utterance without emitting premature finish
    assert tts.speak("Second phrase") is True
    assert backend.stop_calls == 1
    assert len(finished_events) == 0

    tts.stop()
    assert tts.is_speaking() is False
    assert len(finished_events) == 1
    tts.shutdown()


def test_voice_controller_dictation_cancellation_and_disconnection(
    qapp: QApplication,
    isolated_settings: AppSettings,
) -> None:
    # 1. Dictation puts text into command input without auto-sending
    audio = _StubAudioManager()
    stt = _StubSTTService(isolated_settings.models_dir, text="hello orbit")
    tts = TextToSpeechService(backend=_MockTTSBackend())
    vc = VoiceController(isolated_settings, audio_manager=audio, stt_service=stt, tts_service=tts)
    vc_cancel = VoiceController(
        isolated_settings,
        audio_manager=_StubAudioManager(cancel_on_record=True),
        stt_service=_StubSTTService(isolated_settings.models_dir, text="should not transcribe"),
        tts_service=TextToSpeechService(backend=_MockTTSBackend()),
    )
    vc_err = VoiceController(
        isolated_settings,
        audio_manager=_StubAudioManager(fail_message="USB microphone unplugged"),
        stt_service=stt,
        tts_service=TextToSpeechService(backend=_MockTTSBackend()),
    )

    try:
        recognized: list[str] = []
        vc.recognized_for_input.connect(recognized.append)

        assert vc.start_listening() is True
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and not recognized:
            qapp.processEvents()
            time.sleep(0.01)
        assert recognized == ["hello orbit"]
        assert stt.transcribe_calls == 1

        # 2. Recording cancellation discards audio and skips transcription
        phases: list[str] = []
        vc_cancel.voice_status_changed.connect(lambda p, _d: phases.append(p))
        vc_cancel.start_listening()
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and "idle" not in phases:
            qapp.processEvents()
            time.sleep(0.01)
        assert "idle" in phases

        # 3. Microphone disconnection surfaces error cleanly
        err_phases: list[str] = []
        vc_err.voice_status_changed.connect(lambda p, _d: err_phases.append(p))
        vc_err.start_listening()
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and "error" not in err_phases:
            qapp.processEvents()
            time.sleep(0.01)
        assert "error" in err_phases
    finally:
        vc.shutdown()
        vc_cancel.shutdown()
        vc_err.shutdown()


def test_continuous_voice_mode_and_settings_persistence(
    qapp: QApplication,
    isolated_settings: AppSettings,
) -> None:
    backend = _MockTTSBackend()
    audio = _StubAudioManager()
    stt = _StubSTTService(isolated_settings.models_dir, text="status report")
    vc = VoiceController(
        isolated_settings,
        audio_manager=audio,
        stt_service=stt,
        tts_service=TextToSpeechService(backend=backend),
    )

    db = DatabaseManager(isolated_settings.db_path)
    ctrl = AppController(
        settings=isolated_settings,
        db_manager=db,
        event_manager=EventManager(),
        voice_controller=vc,
    )
    ctrl.initialize()

    try:
        observed_states: list[AppState] = []
        ctrl.events.state_changed.connect(lambda s, _m: observed_states.append(AppState(s)))

        # Persist voice settings and verify reload
        ctrl.update_settings(
            {
                "voice_input_enabled": True,
                "voice_output_enabled": True,
                "speech_rate": 1.35,
                "speech_volume": 0.7,
                "microphone_device_id": "Test USB Microphone",
                "stt_provider": "offline_vosk",
            }
        )

        # Enable continuous Voice Mode -> captures speech -> submits command -> speaks response
        ctrl.set_voice_mode(True)
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and not backend.spoken:
            qapp.processEvents()
            time.sleep(0.01)

        assert backend.spoken
        assert AppState.LISTENING in observed_states
        assert AppState.THINKING in observed_states
        assert AppState.EXECUTING in observed_states

        history = db.get_conversation_history(session_id=ctrl.session_id)
        assert len(history) == 2
        assert history[0]["content"] == "status report"

        # Stopping Voice Mode & TTS returns cleanly to IDLE without dangling workers
        ctrl.set_voice_mode(False)
        qapp.processEvents()
        assert vc.voice_mode_enabled is False
    finally:
        ctrl.shutdown()

    # Reload settings in fresh controller
    db2 = DatabaseManager(isolated_settings.db_path)
    ctrl2 = AppController(
        settings=isolated_settings,
        db_manager=db2,
        event_manager=EventManager(),
        voice_controller=VoiceController(
            isolated_settings,
            audio_manager=_StubAudioManager(),
            stt_service=stt,
            tts_service=TextToSpeechService(backend=_MockTTSBackend()),
        ),
    )
    ctrl2.initialize()
    try:
        assert ctrl2.settings.speech_rate == 1.35
        assert ctrl2.settings.speech_volume == 0.7
        assert ctrl2.settings.microphone_device_id == "Test USB Microphone"
        assert ctrl2.settings.stt_provider == "offline_vosk"
    finally:
        ctrl2.shutdown()


def test_real_windows_tts_and_audio_enumeration_ui_integration(
    qapp: QApplication,
    isolated_settings: AppSettings,
) -> None:
    app, window, controller, guard = orbit_main.create_application(
        settings=isolated_settings,
        enforce_single_instance=False,
    )
    try:
        assert app is qapp
        # Startup must never automatically start recording
        assert controller.voice_controller.is_listening is False
        assert controller.voice_controller.voice_mode_enabled is False

        # Verify VoiceVisualizerWidget and CommandInputWidget respond to recognized speech
        controller.events.voice_text_ready.emit("dictated command text")
        qapp.processEvents()
        assert window.dashboard_command.input_field.text() == "dictated command text"

        window.voice_visualizer.set_audio_level(0.65)
        window.voice_visualizer.set_voice_phase("listening", "Listening live")
        assert not window.voice_visualizer.grab().isNull()

        # Verify real Windows TTS engine & audio device enumeration initialized cleanly
        assert controller.voice_controller.tts_service.is_available is True
        assert isinstance(controller.voice_controller.list_microphones(), list)
        assert isinstance(controller.voice_controller.list_voices(), list)
    finally:
        window.close()
        guard.release()
