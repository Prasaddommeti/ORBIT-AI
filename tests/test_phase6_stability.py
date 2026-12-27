"""Phase 6 automated regression & stress tests for ORBIT AI Clear button & performance stability."""

from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication, QMessageBox

from config.settings import load_settings
from core.app_controller import AppController
from core.event_manager import EventManager
from core.state import AppState
from database.db_manager import DatabaseManager
from services.audio_manager import AudioManager
from services.gemini_live_service import GeminiLiveService
from services.security_service import CredentialStoreInterface
from services.speech_to_text import SpeechToTextService
from services.text_to_speech import TextToSpeechService
from services.voice_controller import VoiceController
from ui.components.conversation_panel import ConversationPanelWidget
from ui.main_window import MainWindow


class _MemoryCredentialStore(CredentialStoreInterface):
    def __init__(self, initial: dict[str, str] | None = None) -> None:
        self._data = dict(initial or {})

    def get_secret(self, reference: str) -> str | None:
        return self._data.get(reference)

    def set_secret(self, reference: str, value: str) -> bool:
        self._data[reference] = value
        return True

    def delete_secret(self, reference: str) -> bool:
        return self._data.pop(reference, None) is not None


class _FakeGeminiLive(QObject):
    """Lightweight GeminiLiveService test double exposing all Phase 5/6 signals & hooks."""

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
        self.interrupt_calls = 0
        self.start_calls = 0
        self.stop_calls = 0
        self.submitted_tools: list[tuple[str, dict[str, Any]]] = []

    @property
    def is_available(self) -> bool:
        return True

    @property
    def is_active(self) -> bool:
        return self._active

    def start_session(self, model: str = "gemini-3.8-live", **_kwargs: Any) -> bool:
        self._active = True
        self.start_calls += 1
        self.session_connected.emit(model)
        self.voice_phase_changed.emit("listening", "Gemini Live active")
        return True

    def stop_session(self, reason: str = "Stopped") -> None:
        if self._active:
            self._active = False
            self.stop_calls += 1
            self.session_ended.emit(reason)

    def interrupt_playback(self) -> float:
        self.interrupt_calls += 1
        return 120.0

    def reset_conversation_turn(self) -> None:
        self.reset_calls += 1
        if self._active:
            self.voice_phase_changed.emit("listening", "Conversation cleared — listening...")

    def send_text_message(self, _text: str) -> bool:
        return self._active

    def submit_tool_result(self, call_id: str, payload: dict[str, Any]) -> None:
        self.submitted_tools.append((call_id, payload))

    def update_audio_preferences(self, **_kwargs: Any) -> None:
        pass


class _DummyTTS(TextToSpeechService):
    def __init__(self) -> None:
        super().__init__()
        self.stop_calls = 0

    def stop(self) -> None:
        self.stop_calls += 1
        super().stop()

    def speak(self, _text: str, **_kwargs: Any) -> bool:
        return True


def _make_controller(
    tmp_path: Path, monkeypatch: Any, live_mode: bool = False
) -> tuple[AppController, _FakeGeminiLive, _DummyTTS]:
    settings = load_settings(data_dir=tmp_path)
    settings.voice_engine_mode = "gemini_live" if live_mode else "classic_pipeline"
    db = DatabaseManager(settings.db_path)
    db.initialize()
    events = EventManager()
    dummy_tts = _DummyTTS()
    vc = VoiceController(
        settings=settings,
        stt_service=SpeechToTextService(models_dir=tmp_path / "missing_vosk"),
        tts_service=dummy_tts,
    )
    fake_live = _FakeGeminiLive()
    ctrl = AppController(
        settings=settings,
        db_manager=db,
        event_manager=events,
        voice_controller=vc,
        credential_store=_MemoryCredentialStore({"gemini_api_key": "fake-key"}),
        gemini_live=fake_live,  # type: ignore[arg-type]
    )
    ctrl.initialize()
    return ctrl, fake_live, dummy_tts


def test_clear_button_resets_banner_when_empty_and_clears_main_window_busy(tmp_path: Path, monkeypatch: Any) -> None:
    app = QApplication.instance() or QApplication([])
    panel = ConversationPanelWidget()
    cleared_signals: list[bool] = []
    panel.clear_requested.connect(lambda: cleared_signals.append(True))

    # Even with 0 stored messages, an active thinking/processing banner must allow Clear.
    panel.set_activity_banner("processing", "Thinking with Gemini...")
    assert not panel.thinking_indicator.isHidden()
    monkeypatch.setattr(QMessageBox, "question", lambda *_a, **_k: QMessageBox.StandardButton.Yes)
    panel._confirm_clear()
    assert cleared_signals == [True]

    panel.clear_messages()
    app.processEvents()
    assert panel.thinking_indicator.isHidden() is True

    # Verify MainWindow._on_conversation_cleared resets busy buttons and both conversation panels.
    ctrl, _live, _tts = _make_controller(tmp_path, monkeypatch, live_mode=False)
    win = MainWindow(ctrl)
    win.dashboard_command.set_ai_busy(True)
    win.full_command.set_ai_busy(True)
    ctrl.events.conversation_updated.emit(
        {"session_id": ctrl._session_id, "role": "user", "content": "Hello ORBIT", "created_at": "2026-01-01T00:00:00"}
    )
    app.processEvents()
    assert len(win.dashboard_conversation._messages) == 1

    ctrl.clear_conversations()
    app.processEvents()
    assert len(win.dashboard_conversation._messages) == 0
    assert len(win.full_conversation._messages) == 0
    assert win.dashboard_command.stop_button.isEnabled() is False
    assert win.full_command.stop_button.isEnabled() is False
    assert win.dashboard_command.start_talking_button.isEnabled() is True
    win.close()
    ctrl.shutdown()


def test_clear_cancels_pending_classic_stream_and_drops_stale_chunks_and_tool_results(
    tmp_path: Path, monkeypatch: Any
) -> None:
    app = QApplication.instance() or QApplication([])
    ctrl, _live, dummy_tts = _make_controller(tmp_path, monkeypatch, live_mode=False)

    # Persist user setting + long-term memory + conversation message before Clear
    ctrl.update_settings({"sound_effects_enabled": False})
    ctrl.add_user_memory("My favorite IDE is VS Code", category="preference")
    ctrl.db_manager.add_conversation_message(ctrl._session_id, "user", "Before clear message")

    # Simulate an active Classic AI stream and a slow asynchronous tool executing on a background thread
    stream_id = "req-stale-1"
    ctrl._on_ai_stream_started(stream_id)
    ctrl._on_ai_stream_chunk(stream_id, "Partial stale text ")

    tool_started = threading.Event()
    release_tool = threading.Event()
    submitted_to_engine: list[tuple[str, Any]] = []
    monkeypatch.setattr(ctrl.ai_engine, "submit_tool_result", lambda req_id, res: submitted_to_engine.append((req_id, res)))

    def _slow_tool(name: str, _args: dict[str, Any]) -> Any:
        from services.tool_registry import ToolExecutionResult

        tool_started.set()
        release_tool.wait(timeout=2.0)
        return ToolExecutionResult(True, name, "Opened stale result", "")

    monkeypatch.setattr(ctrl.tool_registry, "execute_tool", _slow_tool)
    t0 = time.perf_counter()
    ctrl._on_ai_tool_requested("tool-req-1", "open_chrome", {}, False)
    elapsed_dispatch = time.perf_counter() - t0
    assert elapsed_dispatch < 0.15, "Tool execution blocked the Qt UI thread!"
    assert tool_started.wait(timeout=1.0)

    # Now user clicks Clear while AI stream & slow tool are still in flight!
    old_session = ctrl._session_id
    ctrl.clear_conversations()
    release_tool.set()
    app.processEvents()
    time.sleep(0.05)
    app.processEvents()

    # Subsequent stale chunk / finish arriving after Clear MUST be ignored
    ctrl._on_ai_stream_chunk(stream_id, "more stale output")
    ctrl._on_ai_stream_finished(stream_id, "Full stale response", "gemini")
    app.processEvents()

    assert ctrl._session_id != old_session
    assert dummy_tts.stop_calls >= 1
    assert ctrl.db_manager.get_conversation_history(limit=20) == []
    assert ctrl.settings.sound_effects_enabled is False
    assert any("VS Code" in m.content for m in ctrl.list_memories())
    # Tool result from cleared epoch must never be logged to new activity feed
    activities = [a["message"] for a in ctrl.db_manager.get_recent_activities(limit=20)]
    assert not any("Opened stale result" in msg for msg in activities)
    ctrl.shutdown()


def test_clear_repeated_10_times_and_keeps_gemini_live_session_open(tmp_path: Path, monkeypatch: Any) -> None:
    app = QApplication.instance() or QApplication([])
    ctrl, fake_live, _tts = _make_controller(tmp_path, monkeypatch, live_mode=True)

    ctrl.set_voice_mode(True)
    assert fake_live.is_active is True

    prev_sessions = {ctrl._session_id}
    for idx in range(10):
        turn_id = f"live-turn-{idx}"
        ctrl._on_live_user_transcript(f"Turn {idx} question")
        ctrl._on_live_assistant_started(turn_id)
        ctrl._on_live_assistant_chunk(turn_id, f"Answer part {idx}")

        ctrl.clear_conversations()
        app.processEvents()

        # Trailing chunk from cleared live turn must be discarded cleanly
        ctrl._on_live_assistant_chunk(turn_id, " trailing garbage")
        ctrl._on_live_assistant_finished(turn_id, f"Answer part {idx} trailing garbage")
        app.processEvents()

        assert ctrl._session_id not in prev_sessions
        prev_sessions.add(ctrl._session_id)
        assert fake_live.is_active is True
        assert ctrl.state == AppState.LISTENING
        assert ctrl.db_manager.get_conversation_history(limit=20) == []

    assert fake_live.reset_calls == 10
    assert fake_live.stop_calls == 0

    # Switching Live <-> Classic and toggling voice mode 5 times repeatedly
    monkeypatch.setattr(ctrl.voice_controller, "set_voice_mode", lambda _enabled: None)
    for _ in range(5):
        ctrl.update_settings({"voice_engine_mode": "classic_pipeline"})
        assert fake_live.is_active is False
        ctrl.update_settings({"voice_engine_mode": "gemini_live"})
        ctrl.set_voice_mode(True)
        assert fake_live.is_active is True
        ctrl.set_voice_mode(False)
        assert fake_live.is_active is False

    ctrl.shutdown()


def test_conversation_panel_coalesces_streaming_renders_and_caps_history() -> None:
    app = QApplication.instance() or QApplication([])
    panel = ConversationPanelWidget()
    render_calls = 0
    orig_render = panel._render_all

    def _counted_render() -> None:
        nonlocal render_calls
        render_calls += 1
        orig_render()

    panel._render_all = _counted_render  # type: ignore[method-assign]

    panel.start_streaming_message({"stream_id": "s-1", "role": "orbit", "content": "", "created_at": "2026-01-01T00:00:00"})
    render_calls = 0
    for idx in range(100):
        panel.append_stream_chunk("s-1", f"tok{idx} ")
    # Coalescing timer must NOT synchronously rebuild HTML 100 times
    assert render_calls == 0
    time.sleep(0.09)
    app.processEvents()
    assert 1 <= render_calls <= 2

    panel.finalize_streaming_message("s-1", "final text")
    # Cap check: adding 120 messages keeps at most 100 visible messages
    for idx in range(120):
        panel.append_message(
            {"role": "user" if idx % 2 == 0 else "orbit", "content": f"msg {idx}", "created_at": "2026-01-01T00:00:00"}
        )
    assert len(panel._messages) == 100


def test_gemini_live_reset_conversation_turn_clears_pending_tools_safely() -> None:
    live = GeminiLiveService(credential_store=_MemoryCredentialStore(), audio_manager=AudioManager())
    live._active = True
    loop = asyncio.new_event_loop()
    live._loop = loop
    fut = loop.create_future()
    live._pending_tools["call-99"] = fut
    before_gen = live._turn_generation

    live.reset_conversation_turn()

    assert live._turn_generation == before_gen + 1
    assert live._suppressed_generation == live._turn_generation
    assert fut.done() is True
    assert fut.result()["success"] is False
    assert "cleared" in fut.result()["error"].lower()
    assert len(live._pending_tools) == 0
    loop.close()
