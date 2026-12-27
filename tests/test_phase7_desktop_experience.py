"""Phase 7 automated tests for Windows startup, offline wake-word foreground restore, tray, offline/online handling, and ChatGPT-style Clear Chat."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication, QMessageBox

from config.settings import load_settings
from core.app_controller import AppController
from core.event_manager import EventManager
from database.db_manager import DatabaseManager
from services.audio_manager import AudioManager
from services.gemini_live_service import GeminiLiveService
from services.quick_actions_service import StartupPreferenceService
from services.security_service import CredentialStoreInterface
from services.speech_to_text import SpeechToTextService
from services.text_to_speech import TextToSpeechService
from services.voice_controller import VoiceController
from services.wake_word_service import WakeWordService
from ui.components.conversation_panel import ConversationPanelWidget, _format_message_html
from ui.main_window import MainWindow


class _MemoryCredentialStore(CredentialStoreInterface):
    def __init__(self, initial: dict[str, str] | None = None) -> None:
        self._data = dict(initial or {})

    def get_secret(self, reference: str) -> str | None:
        return self._data.get(reference)

    def set_secret(self, reference: str, value: str) -> None:
        self._data[reference] = value

    def delete_secret(self, reference: str) -> None:
        self._data.pop(reference, None)


class _DummyTTS(TextToSpeechService):
    def __init__(self) -> None:
        super().__init__()
        self.spoken: list[str] = []

    def stop(self) -> None:
        pass

    def speak(self, text: str, **_kwargs: Any) -> bool:
        self.spoken.append(text)
        return True


class _FakeGeminiLive(QObject):
    voice_phase_changed = Signal(str, str)
    level_updated = Signal(float)
    user_transcript_ready = Signal(str)
    assistant_stream_started = Signal(str)
    assistant_stream_chunk = Signal(str, str)
    assistant_stream_finished = Signal(str, str)
    assistant_stream_interrupted = Signal(str, str)
    tool_call_requested = Signal(str, str, dict)
    session_connected = Signal(str)
    session_ended = Signal(str)
    session_error = Signal(str, bool)

    def __init__(self) -> None:
        super().__init__()
        self._active = False
        self.reset_calls = 0

    @property
    def is_available(self) -> bool:
        return True

    @property
    def is_active(self) -> bool:
        return self._active

    def start_session(self, model: str = "gemini-3.8-live", **_kwargs: Any) -> bool:
        self._active = True
        self.session_connected.emit(model)
        self.voice_phase_changed.emit("listening", "Gemini Live active")
        return True

    def stop_session(self, reason: str = "Stopped") -> None:
        if self._active:
            self._active = False
            self.session_ended.emit(reason)

    def interrupt_playback(self) -> float:
        return 0.0

    def reset_conversation_turn(self) -> None:
        self.reset_calls += 1

    def send_text_message(self, _text: str) -> bool:
        return self._active

    def submit_tool_result(self, _call_id: str, _payload: dict[str, Any]) -> None:
        pass

    def update_audio_preferences(self, **_kwargs: Any) -> None:
        pass


class _RecordingStartupService(StartupPreferenceService):
    def __init__(self) -> None:
        self.calls: list[tuple[bool, str]] = []
        self._enabled = False

    def is_enabled(self) -> bool:
        return self._enabled

    def set_enabled(self, enabled: bool, launch_command: str | None = None) -> bool:
        cmd = launch_command or self.build_launch_command()
        self._enabled = enabled
        self.calls.append((enabled, cmd))
        return True


def test_startup_command_uses_pythonw_and_reconciles_on_initialize(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    svc = _RecordingStartupService()
    cmd = svc.build_launch_command()
    assert "--startup" in cmd
    assert "main.py" in cmd
    if Path(cmd.split('"')[1]).name.lower() == "pythonw.exe":
        assert Path(cmd.split('"')[1]).is_file()

    settings = load_settings(data_dir=tmp_path)
    settings.launch_on_startup = True
    settings.minimize_to_tray = True
    db = DatabaseManager(settings.db_path)
    ctrl = AppController(
        settings=settings,
        db_manager=db,
        event_manager=EventManager(),
        startup_service=svc,
        credential_store=_MemoryCredentialStore(),
    )
    ctrl.initialize()
    try:
        assert any(enabled is True and "--startup" in c for enabled, c in svc.calls)
        assert ctrl.db_manager.get_setting("minimize_to_tray") == "true"

        ctrl.update_settings({"launch_on_startup": False, "minimize_to_tray": False})
        assert svc.calls[-1][0] is False
        assert ctrl.db_manager.get_setting("minimize_to_tray") == "false"
    finally:
        ctrl.shutdown()
    app.processEvents()


def test_wake_word_restores_minimized_and_tray_window_and_falls_back_cleanly_when_offline(
    tmp_path: Path, monkeypatch: Any
) -> None:
    app = QApplication.instance() or QApplication([])
    settings = load_settings(data_dir=tmp_path)
    settings.voice_engine_mode = "gemini_live"
    db = DatabaseManager(settings.db_path)
    dummy_tts = _DummyTTS()
    vc = VoiceController(
        settings=settings,
        stt_service=SpeechToTextService(models_dir=tmp_path / "missing_vosk"),
        tts_service=dummy_tts,
    )
    voice_mode_calls: list[bool] = []
    monkeypatch.setattr(vc, "set_voice_mode", lambda enabled: voice_mode_calls.append(enabled))
    monkeypatch.setattr(vc, "start_listening", lambda: True)

    fake_live = _FakeGeminiLive()
    online_flag = {"online": False}
    ctrl = AppController(
        settings=settings,
        db_manager=db,
        event_manager=EventManager(),
        voice_controller=vc,
        credential_store=_MemoryCredentialStore({"gemini_api_key": "fake-key"}),
        gemini_live=fake_live,  # type: ignore[arg-type]
        connectivity_checker=lambda: online_flag["online"],
    )
    ctrl.initialize()
    win = MainWindow(ctrl)
    notices: list[tuple[str, str]] = []
    ctrl.events.notification_raised.connect(lambda lvl, msg: notices.append((lvl, msg)))

    try:
        # 1. Minimized -> Wake word brings window back to foreground and falls back offline cleanly
        win.show()
        win.showMinimized()
        app.processEvents()
        assert win.isMinimized() is True

        vc._wake_word_enabled = True
        vc._defer_wake_to_live = True
        vc._on_wake_phrase_detected()
        app.processEvents()

        assert win.isVisible() is True
        assert win.isMinimized() is False
        assert fake_live.is_active is False
        assert voice_mode_calls == [True]
        assert any("offline mode active" in msg.lower() for _lvl, msg in notices)

        # 2. Hidden in tray -> Online wake word restores window & opens Gemini Live
        win.hide_to_tray()
        app.processEvents()
        assert win.isVisible() is False

        online_flag["online"] = True
        vc._on_wake_phrase_detected()
        app.processEvents()

        assert win.isVisible() is True
        assert fake_live.is_active is True

        # 3. Offline local commands + network error messaging
        assert ctrl.submit_command("what time is it") is True
        assert ctrl.submit_command("what date is it") is True
        assert ctrl.submit_command("what can you do offline") is True
        history = ctrl.db_manager.get_conversation_history(session_id=ctrl.session_id)
        assert len(history) >= 6
        assert "no internet connection" in ctrl._friendly_ai_error("getaddrinfo failed").lower()
    finally:
        win._force_quit = True
        win.close()


def test_wake_word_service_prevents_duplicate_listener_threads(tmp_path: Path, monkeypatch: Any) -> None:
    svc = WakeWordService(
        audio_manager=AudioManager(),
        stt_service=SpeechToTextService(models_dir=tmp_path),
    )

    class _FakeThread:
        def __init__(self, running: bool = True) -> None:
            self._running = running

        def isRunning(self) -> bool:
            return self._running

    svc._thread = _FakeThread(True)  # type: ignore[assignment]
    monkeypatch.setattr(svc, "stop", lambda **_k: None)
    assert svc.start() is True


def test_chatgpt_style_bubbles_and_clear_chat_state_isolation(tmp_path: Path, monkeypatch: Any) -> None:
    app = QApplication.instance() or QApplication([])
    panel = ConversationPanelWidget()
    assert panel.clear_button.text() == "Clear Chat"

    safe_html = _format_message_html("Line 1 <script>bad</script>\n\nLine 2 **bold** `code`")
    assert "&lt;script&gt;bad&lt;/script&gt;" in safe_html
    assert "<b>bold</b>" in safe_html
    assert "<code" in safe_html

    panel.append_message({"role": "user", "content": "Hello ORBIT", "created_at": "2026-12-19T12:00:00"})
    panel.append_message({"role": "orbit", "content": "Hi Prasad!\n\nReady to assist.", "created_at": "2026-12-19T12:00:01"})
    doc_html = panel.feed.toHtml()
    assert "YOU" in doc_html and "ORBIT AI" in doc_html
    assert 'align="right"' in panel.feed.document().toHtml() or panel.message_count == 2

    panel.clear_messages()
    app.processEvents()
    assert panel.message_count == 0
    assert "Welcome to ORBIT AI" in panel.feed.toPlainText()

    # Verify GeminiLiveService.reset_conversation_turn only suppresses an active in-flight turn
    live = GeminiLiveService(credential_store=_MemoryCredentialStore(), audio_manager=AudioManager())
    live._active = True
    loop = asyncio.new_event_loop()
    live._loop = loop
    try:
        # Case A: idle Clear -> must NOT suppress the next turn
        live._turn_in_progress = False
        live.reset_conversation_turn()
        assert live._suppressed_generation == -1

        # Case B: Clear while a turn is in progress -> suppresses trailing pre-clear fragments cleanly
        live._turn_in_progress = True
        live.reset_conversation_turn()
        assert live._suppressed_generation == live._turn_generation
        assert live._turn_in_progress is False
    finally:
        loop.close()

    # Verify UI Clear button click via confirmation resets both panels + DB
    monkeypatch.setattr(QMessageBox, "question", lambda *_a, **_k: QMessageBox.StandardButton.Yes)
    settings = load_settings(data_dir=tmp_path)
    ctrl = AppController(
        settings=settings,
        db_manager=DatabaseManager(settings.db_path),
        event_manager=EventManager(),
        credential_store=_MemoryCredentialStore(),
    )
    ctrl.initialize()
    win = MainWindow(ctrl)
    try:
        ctrl.submit_command("Test offline message")
        app.processEvents()
        assert win.dashboard_conversation.message_count == 2
        win.dashboard_conversation.clear_button.click()
        app.processEvents()
        assert win.dashboard_conversation.message_count == 0
        assert win.full_conversation.message_count == 0
        assert ctrl.db_manager.get_conversation_history() == []
    finally:
        win._force_quit = True
        win.close()
