"""Regression tests for ORBIT AI UI Simplification & Single-Turn Voice Reliability."""

from __future__ import annotations

import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PySide6.QtCore import QObject, Signal
from PySide6.QtTextToSpeech import QTextToSpeech
from PySide6.QtWidgets import QApplication, QPushButton

from config.settings import load_settings
from core.app_controller import AppController
from core.event_manager import EventManager
from core.state import AppState
from database.db_manager import DatabaseManager
from services.audio_manager import AudioDeviceInfo, AudioManager, RecordingOutcome
from services.audio_state import AudioPhase
from services.desktop_automation_service import ActionStatus, DesktopAutomationService, WindowSummary
from services.speech_to_text import SpeechRecognitionResult, SpeechToTextService, correct_domain_entities
from services.text_to_speech import TextToSpeechService
from services.voice_controller import VoiceController
from ui.main_window import MainWindow


class _DummyTTSBackend(QObject):
    stateChanged = Signal(QTextToSpeech.State)
    errorOccurred = Signal(QTextToSpeech.ErrorReason, str)

    def __init__(self) -> None:
        super().__init__()
        self._state = QTextToSpeech.State.Ready
        self.spoken: list[str] = []
        self.stop_calls = 0

    def state(self) -> QTextToSpeech.State:
        return self._state

    def availableVoices(self) -> list:  # noqa: N802
        return []

    def setVoice(self, _v) -> None:  # noqa: N802
        return None

    def setRate(self, _r: float) -> None:  # noqa: N802
        return None

    def setVolume(self, _v: float) -> None:  # noqa: N802
        return None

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


class _OneTurnAudioManager(AudioManager):
    def __init__(self) -> None:
        super().__init__()
        self.record_calls = 0

    def list_input_devices(self) -> list[AudioDeviceInfo]:
        return [AudioDeviceInfo(0, "Mock Mic", 1, 16000.0, True)]

    def resolve_device(self, device_id: str = "") -> tuple[int | None, str]:
        return 0, device_id or "Mock Mic"

    def record_utterance(self, **_kwargs) -> RecordingOutcome:
        self.record_calls += 1
        return RecordingOutcome(b"\x02\x00" * 1600, 16000, 0.2, 0.4, cancelled=False, reason="completed")


class _StubSTT(SpeechToTextService):
    def __init__(self, models_dir: Path, text: str = "what time is it") -> None:
        super().__init__(models_dir)
        self.next_text = text

    def transcribe(
        self,
        pcm_bytes: bytes,
        sample_rate: int = 16000,
        provider: str = "offline_vosk",
        language: str = "en-IN",
    ) -> SpeechRecognitionResult:
        corr = correct_domain_entities(self.next_text, expected_language=language)
        return SpeechRecognitionResult(
            True,
            corr.corrected_text,
            provider,
            latency_ms=10.0,
            language=language,
            needs_clarification=corr.needs_clarification,
            clarification_prompt=corr.clarification_prompt,
            raw_text=self.next_text,
        )


def test_1_simplified_ui_has_only_start_talking_and_stop_buttons(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    settings = load_settings(data_dir=tmp_path)
    db = DatabaseManager(settings.db_path)
    ctrl = AppController(settings=settings, db_manager=db, event_manager=EventManager())
    ctrl.initialize()
    win = MainWindow(ctrl)
    try:
        # Check command bars & conversation panel headers do NOT contain removed controls
        forbidden_labels = {
            "Wake Standby",
            "Start Listening",
            "Cancel Recording",
            "Hey ORBIT",
            "Voice Mode",
            "Stop Speaking",
            "Stop Voice",
            "Cancel AI",
        }
        for widget in (win.dashboard_command, win.full_command, win.dashboard_conversation, win.full_conversation):
            for btn in widget.findChildren(QPushButton):
                assert btn.text() not in forbidden_labels, f"Forbidden legacy button still present: {btn.text()}"

        for cmd in (win.dashboard_command, win.full_command):
            assert cmd.start_talking_button.text() == "Start Talking"
            assert cmd.stop_button.text() == "Stop"
            assert cmd.send_button.text() == "Send"
            assert cmd.clear_button.text() == "Clear"
            assert cmd.input_field.isVisibleTo(cmd) or cmd.input_field.placeholderText()
            assert cmd.mic_status_label.text() == "Idle"
            assert cmd.stop_button.isEnabled() is False

        assert getattr(win, "_tray_wake_action", None) is None
    finally:
        win.close()
        ctrl.shutdown()


def test_2_3_indian_and_normal_english_commands_and_ambiguity_guard(tmp_path: Path) -> None:
    # Normal + Indian English phonetic command normalization without guessing missing words
    c_chrome = correct_domain_entities("open crome", avg_confidence=0.90)
    assert c_chrome.needs_clarification is False
    assert c_chrome.corrected_text == "open Chrome"

    c_yt = correct_domain_entities("open you tube", avg_confidence=0.90)
    assert c_yt.needs_clarification is False
    assert c_yt.corrected_text == "open YouTube"

    c_yt_search = correct_domain_entities("search u tube for orbit ai", avg_confidence=0.90)
    assert c_yt_search.needs_clarification is False
    assert c_yt_search.corrected_text == "search YouTube for ORBIT AI"

    c_anti = correct_domain_entities("open anti gravity", avg_confidence=0.90)
    assert c_anti.needs_clarification is False
    assert c_anti.corrected_text == "open Antigravity"

    # Unclear command must NEVER guess or execute
    c_unclear = correct_domain_entities("Qué no")
    assert c_unclear.needs_clarification is True


def test_4_to_7_predictable_voice_lifecycle_stop_no_echo_no_auto_restart(tmp_path: Path, monkeypatch) -> None:
    app = QApplication.instance() or QApplication([])
    settings = load_settings(data_dir=tmp_path)
    settings.wake_word_enabled = True  # Even if saved True, mic MUST NOT auto-start at startup!
    settings.voice_input_enabled = True
    settings.voice_output_enabled = True
    settings.playback_tail_delay_ms = 160

    backend = _DummyTTSBackend()
    tts = TextToSpeechService(backend=backend)
    audio_mgr = _OneTurnAudioManager()
    stt = _StubSTT(settings.models_dir, text="what time is it")
    vc = VoiceController(settings=settings, audio_manager=audio_mgr, stt_service=stt, tts_service=tts)

    db = DatabaseManager(settings.db_path)
    ctrl = AppController(settings=settings, db_manager=db, event_manager=EventManager(), voice_controller=vc)
    ctrl.initialize()

    try:
        # Rule: Microphone starts ONLY after Start Talking (never auto-started at init!)
        assert vc.is_listening is False
        assert vc.wake_word_service.is_active is False

        phases: list[str] = []
        vc.voice_status_changed.connect(lambda p, _d: phases.append(p))

        # Trigger Start Talking
        started = ctrl.start_talking()
        assert started is True

        # Wait for capture -> processing -> spoken reply
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and not backend.spoken:
            app.processEvents()
            time.sleep(0.01)

        assert audio_mgr.record_calls == 1
        assert backend.spoken
        assert "listening" in phases
        assert "processing" in phases
        assert "speaking" in phases

        # While speaking: duplicate Start Talking, new voice submission, and mic capture are ALL blocked!
        assert ctrl.start_talking() is False
        assert vc.start_listening() is False
        assert ctrl.submit_command("accidental echo", source="voice") is False
        assert vc.audio_state.should_gate_mic_audio() == (True, False)

        # Finish speech naturally + tail -> Continuous Fast Voice Chat automatically listens for next turn!
        stt.next_text = "what is today's date"
        backend.finish()
        tts._active_utterance = False
        vc._on_tts_finished()
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and len(backend.spoken) < 2:
            app.processEvents()
            time.sleep(0.01)

        assert audio_mgr.record_calls >= 2
        assert len(backend.spoken) == 2
        assert vc.is_speaking is True

        # Stop immediately halts speech playback & ends Voice Chat cleanly back to IDLE
        ctrl.stop_voice_and_ai()
        app.processEvents()
        assert backend.stop_calls >= 1
        assert vc.voice_mode_enabled is False
        assert vc.is_listening is False
        assert vc.is_speaking is False
        assert ctrl.state == AppState.IDLE
        # Context preserved across continuous turns (4 messages total: 2 per turn)
        assert len(db.get_conversation_history(session_id=ctrl.session_id)) == 4
    finally:
        ctrl.shutdown()


def test_8_9_10_offline_mode_and_chrome_antigravity_desktop_commands(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    settings = load_settings(data_dir=tmp_path)
    settings.ai_provider.provider_name = "gemini"
    settings.ai_provider.ollama_fallback_enabled = False
    settings.voice_output_enabled = False

    db = DatabaseManager(settings.db_path)
    from services.security_service import CredentialStoreInterface

    class _MemCred(CredentialStoreInterface):
        def get_secret(self, _ref: str) -> str | None:
            return "fake-key"

        def set_secret(self, _ref: str, _secret: str) -> bool:
            return True

        def delete_secret(self, _ref: str) -> bool:
            return True

    ctrl = AppController(
        settings=settings,
        db_manager=db,
        event_manager=EventManager(),
        credential_store=_MemCred(),
        connectivity_checker=lambda: False,
    )
    ctrl.initialize()

    try:
        # 8. Offline Gemini clearly displays offline status instead of pretending online completion
        offline_replies: list[str] = []
        voice_phases: list[str] = []
        ctrl.events.conversation_updated.connect(lambda e: offline_replies.append(e["content"]) if e.get("role") == "orbit" else None)
        ctrl.events.voice_status_changed.connect(lambda p, _d: voice_phases.append(p))

        assert ctrl.submit_command("Explain quantum computing please", source="voice") is True
        app.processEvents()
        assert offline_replies and "offline" in offline_replies[-1].lower()
        assert "offline" in voice_phases

        # 9. Chrome desktop commands work through Intent -> Permission -> Desktop Action -> Verification
        assert ctrl._try_match_local_command("Open Chrome") == ("open_chrome", {})
        assert ctrl._try_match_local_command("Open YouTube") == (
            "desktop_interact",
            {"window_title": "Chrome", "action": "navigate", "url": "https://www.youtube.com"},
        )
        assert ctrl._try_match_local_command("Search YouTube") == (
            "desktop_interact",
            {"window_title": "Chrome", "action": "navigate", "url": "https://www.youtube.com"},
        )
        assert ctrl._try_match_local_command("Search YouTube for Python tutorial") == (
            "youtube_control",
            {"action": "play_song", "query": "Python tutorial"},
        )

        # 10. Antigravity command routing & duplicate-free process check
        assert ctrl._try_match_local_command("Open Antigravity") == (
            "app_control",
            {"action": "launch", "app_name": "Antigravity"},
        )
        fake_driver = SimpleNamespace(
            windows=[WindowSummary(handle=401, title="ORBIT-AI - Antigravity", process_name="Antigravity.exe")],
            focus_window=lambda q: fake_driver.windows[0] if "antigravity" in q.lower() else None,
            verify_foreground=lambda _h: True,
            get_active_window_title=lambda: "ORBIT-AI - Antigravity",
        )
        ctrl.desktop_automation._driver = fake_driver  # type: ignore[assignment]
        with patch("services.desktop_automation_service.find_running_processes", return_value=[{"pid": 55, "process_name": "Antigravity.exe"}]):
            res_ag = ctrl.desktop_automation.launch_application("Antigravity")
            assert res_ag.success is True
            assert res_ag.resolved_status == ActionStatus.SUCCESS_VERIFIED
            assert res_ag.details["launched_new"] is False
    finally:
        ctrl.shutdown()
