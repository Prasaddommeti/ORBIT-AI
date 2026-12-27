"""Regression tests for ORBIT AI Phase 12 fixes (thought_signature, retries, identity, Chrome, permissions, wake word)."""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from google.genai import errors as genai_errors
from google.genai import types as genai_types
from PySide6.QtCore import QObject, Signal
from PySide6.QtTextToSpeech import QTextToSpeech
from PySide6.QtWidgets import QApplication

import main as orbit_main
from config.settings import AppSettings
from core.app_controller import AppController
from core.event_manager import EventManager
from database.db_manager import DatabaseManager
from services.ai_engine import AIEngine
from services.ai_provider import AIAuthenticationError, AIMessage, AIProviderError, AIResponseChunk
from services.audio_manager import AudioManager, RecordingOutcome
from services.context_manager import ContextManager
from services.desktop_automation_service import DesktopAutomationService, WindowSummary
from services.gemini_provider import DEFAULT_GEMINI_MODEL, GeminiProvider
from services.memory_manager import MemoryManager
from services.quick_actions_service import QuickActionsService
from services.security_service import CredentialStoreInterface
from services.speech_to_text import SpeechRecognitionResult, SpeechToTextService
from services.text_to_speech import TextToSpeechService
from services.tool_registry import ToolRegistry
from services.voice_controller import VoiceController
from services.wake_word_service import WakeWordMatcher, WakeWordService


class _MemoryCredentialStore(CredentialStoreInterface):
    def __init__(self, initial: dict[str, str] | None = None) -> None:
        self._data = dict(initial or {})

    def get_secret(self, reference: str) -> str | None:
        return self._data.get(reference)

    def set_secret(self, reference: str, value: str) -> None:
        self._data[reference] = value

    def delete_secret(self, reference: str) -> None:
        self._data.pop(reference, None)


def _make_gemini_tool_response(
    tool_name: str,
    args: dict[str, Any],
    sig: bytes,
    call_id: str | None = None,
    thought_text: str = "Reasoning trace",
) -> Any:
    thought_part = genai_types.Part(text=thought_text, thought=True)
    fc_part = genai_types.Part(
        function_call=genai_types.FunctionCall(id=call_id, name=tool_name, args=args),
        thought_signature=sig,
    )
    content = genai_types.Content(role="model", parts=[thought_part, fc_part])
    cand = SimpleNamespace(content=content)
    fc = SimpleNamespace(id=call_id, name=tool_name, args=args)
    return SimpleNamespace(text="", function_calls=[fc], candidates=[cand])


def test_gemini_thought_signature_preserved_for_single_and_sequential_tools(
    qapp: QApplication,
    isolated_settings: AppSettings,
    tmp_path: Path,
) -> None:
    isolated_settings.voice_output_enabled = False
    isolated_settings.ai_provider.provider_name = "gemini"
    isolated_settings.ai_provider.streaming_enabled = True

    sig1 = b"opaque-sig-save-memory-12345"
    sig2 = b"opaque-sig-open-browser-67890"
    sig3 = b"opaque-sig-screenshot-abcde"

    recorded_contents: list[list[Any]] = []
    round_responses = [
        [_make_gemini_tool_response("save_memory", {"content": "User name is Prasad Dommeti", "category": "fact"}, sig1, call_id="call_mem")],
        [_make_gemini_tool_response("open_browser", {"url": "https://example.com"}, sig2, call_id="call_br")],
        [_make_gemini_tool_response("take_screenshot", {}, sig3, call_id=None)],
        [SimpleNamespace(text="Saved memory, opened browser, and captured screenshot.", function_calls=[], candidates=[])],
    ]

    class _SequentialToolModels:
        def generate_content_stream(self, **kwargs):
            recorded_contents.append(kwargs["contents"])
            items = round_responses.pop(0)
            for item in items:
                yield item

    store = _MemoryCredentialStore({"gemini_api_key": "fake-gemini-key"})
    gemini = GeminiProvider(store, client_factory=lambda _k: SimpleNamespace(models=_SequentialToolModels()))

    db = DatabaseManager(isolated_settings.db_path)
    db.initialize()
    mem = MemoryManager(db)
    shots = tmp_path / "shots"
    opened_urls: list[str] = []
    from PySide6.QtGui import QImage

    def _grab(dest: Path) -> bool:
        img = QImage(16, 16, QImage.Format.Format_ARGB32)
        img.fill(0xFF080D18)
        return img.save(str(dest), "PNG")

    qa = QuickActionsService(
        screenshots_dir=shots,
        url_opener=lambda u: opened_urls.append(u.toString()) or True,
        screenshot_grabber=_grab,
    )
    reg = ToolRegistry(qa, mem)
    ctx = ContextManager(isolated_settings, db, mem)
    engine = AIEngine(
        settings=isolated_settings,
        context_manager=ctx,
        tool_registry=reg,
        credential_store=store,
        gemini_provider=gemini,
    )
    # Use _AIWorker with 4 rounds supported via sequential direct check + 3-round AppController check
    assert reg.evaluate_permission("save_memory").needs_confirmation is True

    # Verify save_memory -> open_browser -> final answer through real AppController pipeline
    # Re-seed 2-tool sequential sequence (within 3-round limit) plus third direct take_screenshot check
    round_responses[:] = [
        [_make_gemini_tool_response("save_memory", {"content": "User name is Prasad Dommeti", "category": "fact"}, sig1, call_id="call_mem")],
        [_make_gemini_tool_response("open_browser", {"url": "https://example.com"}, sig2, call_id="call_br")],
        [SimpleNamespace(text="Done! Remembered your name and opened browser.", function_calls=[], candidates=[])],
    ]

    ctrl = AppController(
        settings=isolated_settings,
        db_manager=db,
        event_manager=EventManager(),
        quick_actions=qa,
        credential_store=store,
        ai_engine=engine,
        approval_handler=lambda _name, _args: True,
    )
    ctrl.initialize()
    try:
        finished: list[str] = []
        ctrl.events.ai_stream_finished.connect(lambda _id, text: finished.append(text))
        assert ctrl.submit_command("Remember my name is Prasad Dommeti and open example.com") is True
        deadline = time.monotonic() + 4.0
        while time.monotonic() < deadline and not finished:
            qapp.processEvents()
            time.sleep(0.01)

        assert finished == ["Done! Remembered your name and opened browser."]
        assert mem.list_memories()[0].content == "User name is Prasad Dommeti"
        assert opened_urls == ["https://example.com"]

        # Crucial check: Round 2 & Round 3 sent original opaque thought_signature intact!
        assert len(recorded_contents) == 3
        round2_model_turn = recorded_contents[1][1]
        assert round2_model_turn.role == "model"
        assert round2_model_turn.parts[0].thought is True
        assert round2_model_turn.parts[1].thought_signature == sig1

        round3_model_turn = recorded_contents[2][3]
        assert round3_model_turn.parts[1].thought_signature == sig2

        # Also test non-streaming take_screenshot thought_signature preservation
        non_stream_calls: list[Any] = []

        class _ShotModels:
            def __init__(self) -> None:
                self.n = 0

            def generate_content(self, **kwargs):
                non_stream_calls.append(kwargs["contents"])
                self.n += 1
                if self.n == 1:
                    return _make_gemini_tool_response("take_screenshot", {}, sig3, call_id=None)
                return SimpleNamespace(text="Screenshot taken.", function_calls=[], candidates=[])

        shot_models = _ShotModels()
        p2 = GeminiProvider(store, client_factory=lambda _k: SimpleNamespace(models=shot_models))
        c1 = list(p2.stream_chat([AIMessage("user", "Take screenshot")], model=DEFAULT_GEMINI_MODEL, stream=False))
        assert c1[0].provider_payload is not None
        follow = [
            AIMessage("user", "Take screenshot"),
            AIMessage("assistant", "", tool_calls=c1[0].tool_calls, provider_payload=c1[0].provider_payload),
            AIMessage("tool", "Screenshot saved.", name="take_screenshot", tool_call_id="gemini_call_0"),
        ]
        c2 = list(p2.stream_chat(follow, model=DEFAULT_GEMINI_MODEL, stream=False))
        assert c2[0].delta_text == "Screenshot taken."
        assert non_stream_calls[1][1].parts[1].thought_signature == sig3
        # Ensure synthetic fallback ID ("gemini_call_0") was not injected into FunctionResponse.id
        assert non_stream_calls[1][2].parts[0].function_response.id is None
    finally:
        ctrl.shutdown()


def test_gemini_transient_retries_and_no_retry_on_client_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("time.sleep", lambda _s: None)
    store = _MemoryCredentialStore({"gemini_api_key": "fake-key"})

    # 1. Two 503 errors then success on 3rd attempt
    attempts = {"count": 0}

    class _Flaky503Models:
        def generate_content(self, **_kwargs):
            attempts["count"] += 1
            if attempts["count"] < 3:
                raise genai_errors.ServerError(503, {"error": {"message": "High demand"}})
            return SimpleNamespace(text="Recovered on attempt 3.", function_calls=[], candidates=[])

    p_retry = GeminiProvider(store, client_factory=lambda _k: SimpleNamespace(models=_Flaky503Models()))
    out = list(p_retry.stream_chat([AIMessage("user", "hi")], model=DEFAULT_GEMINI_MODEL, stream=False))
    assert attempts["count"] == 3
    assert out[0].delta_text == "Recovered on attempt 3."

    # 2. HTTP 401 must NOT retry (fails immediately on attempt 1)
    auth_attempts = {"count": 0}

    class _Auth401Models:
        def generate_content(self, **_kwargs):
            auth_attempts["count"] += 1
            raise genai_errors.ClientError(401, {"error": {"message": "Bad key"}})

    p_auth = GeminiProvider(store, client_factory=lambda _k: SimpleNamespace(models=_Auth401Models()))
    with pytest.raises(AIAuthenticationError):
        list(p_auth.stream_chat([AIMessage("user", "hi")], model=DEFAULT_GEMINI_MODEL, stream=False))
    assert auth_attempts["count"] == 1


def test_orbit_identity_system_prompt_and_memory_dedup(
    isolated_settings: AppSettings,
) -> None:
    isolated_settings.ai_provider.provider_name = "gemini"
    db = DatabaseManager(isolated_settings.db_path)
    db.initialize()
    mem = MemoryManager(db)
    ctx = ContextManager(isolated_settings, db, mem)

    prompt = ctx.build_system_prompt()
    assert "Prasad Dommeti" in prompt
    assert "Google Gemini" in prompt
    assert "I was created and developed by Prasad Dommeti. I use Google Gemini as my AI engine." in prompt

    # Deduplicating memory save + noise rejection + retrieval
    r1 = mem.save_memory("My name is Prasad Dommeti", category="fact")
    r2 = mem.save_memory("my name is prasad dommeti.", category="fact")
    assert r1.id == r2.id
    assert len(mem.list_memories()) == 1

    with pytest.raises(ValueError):
        mem.save_memory("a")


def test_open_chrome_vs_open_browser_and_chrome_missing(tmp_path: Path) -> None:
    opened_urls: list[str] = []
    launched_cmds: list[list[str]] = []

    fake_chrome = tmp_path / "chrome.exe"
    fake_chrome.write_text("stub", encoding="utf-8")

    qa = QuickActionsService(
        screenshots_dir=tmp_path / "shots",
        url_opener=lambda url: opened_urls.append(url.toString()) or True,
        process_launcher=lambda cmd: launched_cmds.append(cmd),
        chrome_locator=lambda: str(fake_chrome),
    )

    res_chrome = qa.open_chrome("https://openai.com")
    assert res_chrome.success is True
    assert launched_cmds == [[str(fake_chrome), "--force-renderer-accessibility", "https://openai.com"]]

    res_browser = qa.open_browser("https://example.com")
    assert res_browser.success is True
    assert opened_urls == ["https://example.com"]

    qa_missing = QuickActionsService(
        screenshots_dir=tmp_path / "shots",
        chrome_locator=lambda: None,
    )
    res_missing = qa_missing.open_chrome()
    assert res_missing.success is False
    assert "not installed" in res_missing.message.lower()


def test_permission_policies_trusted_mode_and_revoke(
    qapp: QApplication,
    isolated_settings: AppSettings,
    tmp_path: Path,
) -> None:
    db = DatabaseManager(isolated_settings.db_path)
    ctrl = AppController(
        settings=isolated_settings,
        db_manager=db,
        event_manager=EventManager(),
        quick_actions=QuickActionsService(screenshots_dir=tmp_path / "shots"),
    )
    ctrl.initialize()
    try:
        # Part 8 default: Trusted Automation Mode is enabled, system_info & safe tools auto-allow, unknown blocked
        assert ctrl.settings.trusted_desktop_mode is True
        assert ctrl.tool_registry.evaluate_permission("open_chrome").needs_confirmation is False
        assert ctrl.tool_registry.evaluate_permission("open_browser").needs_confirmation is False
        assert ctrl.tool_registry.evaluate_permission("take_screenshot").needs_confirmation is False
        assert ctrl.tool_registry.evaluate_permission("get_system_info").needs_confirmation is False
        assert ctrl.tool_registry.evaluate_permission("save_memory").needs_confirmation is True
        assert ctrl.tool_registry.evaluate_permission("delete_file").allowed is False

        # Explicitly disable Trusted Automation Mode -> restores prompt-on-use for launchers/screenshots
        ctrl.update_settings({"trusted_desktop_mode": False})
        assert ctrl.tool_registry.evaluate_permission("open_chrome").needs_confirmation is True
        assert ctrl.tool_registry.evaluate_permission("take_screenshot").needs_confirmation is True

        # Enable Trusted Mode again -> launchers & ordinary desktop tools auto-allow, save_memory STILL asks confirmation!
        ctrl.update_settings({"trusted_desktop_mode": True, "tool_policy_take_screenshot": "always_allow"})
        assert ctrl.tool_registry.evaluate_permission("open_chrome").needs_confirmation is False
        assert ctrl.tool_registry.evaluate_permission("open_file_explorer").needs_confirmation is False
        assert ctrl.tool_registry.evaluate_permission("open_vscode").needs_confirmation is False
        assert ctrl.tool_registry.evaluate_permission("take_screenshot").needs_confirmation is False
        assert ctrl.tool_registry.evaluate_permission("save_memory").needs_confirmation is True

        # Revoke all -> restores prompt-on-use
        ctrl.revoke_trusted_permissions()
        assert ctrl.settings.trusted_desktop_mode is False
        assert ctrl.tool_registry.evaluate_permission("open_chrome").needs_confirmation is True
        assert ctrl.tool_registry.evaluate_permission("take_screenshot").needs_confirmation is True
        assert db.get_setting("trusted_desktop_mode") == "false"
    finally:
        ctrl.shutdown()


def test_new_conversation_preserves_memories_and_deterministic_routing(
    qapp: QApplication,
    isolated_settings: AppSettings,
    tmp_path: Path,
) -> None:
    isolated_settings.voice_output_enabled = False
    launched: list[list[str]] = []

    class _IsolatedChromeDriver:
        def list_windows(self) -> list[WindowSummary]:
            if launched:
                return [WindowSummary(handle=1, title="New Tab - Google Chrome", process_name="chrome.exe")]
            return []

        def focus_window(self, title_query: str) -> WindowSummary | None:
            if launched and "chrome" in title_query.lower():
                return WindowSummary(handle=1, title="New Tab - Google Chrome", process_name="chrome.exe")
            return None

        def get_active_window_title(self) -> str:
            return "New Tab - Google Chrome" if launched else ""

        def send_unicode_text(self, text: str) -> None:
            pass

        def send_shortcut(self, shortcut: str) -> None:
            pass

        def find_and_click(self, window_query: str, control_name: str, control_type: str = "") -> tuple[bool, str]:
            return False, "not implemented"

        def find_and_type(self, window_query: str, text: str, control_name: str = "", control_type: str = "", replace_existing: bool = False, press_enter: bool = False) -> tuple[bool, str]:
            return False, "not implemented"

        def inspect_window_texts(self, window_query: str) -> list[str]:
            return []

    qa = QuickActionsService(
        screenshots_dir=tmp_path / "shots",
        chrome_locator=lambda: "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe",
        process_launcher=lambda cmd: launched.append(cmd),
    )
    da = DesktopAutomationService(quick_actions=qa, driver=_IsolatedChromeDriver())
    db = DatabaseManager(isolated_settings.db_path)
    ctrl = AppController(
        settings=isolated_settings,
        db_manager=db,
        event_manager=EventManager(),
        quick_actions=qa,
        desktop_automation=da,
        approval_handler=lambda _name, _args: True,
    )
    ctrl.initialize()
    try:
        ctrl.add_user_memory("Favorite color is cyan", category="preference")
        assert ctrl.submit_command("open chrome") is True
        assert launched == [
            ["C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe", "--force-renderer-accessibility"]
        ]

        # Immediate duplicate within cooldown is ignored
        assert ctrl.submit_command("open chrome") is False

        old_session = ctrl.session_id
        new_session = ctrl.start_new_conversation()
        assert new_session != old_session
        assert len(ctrl.list_memories()) == 1
        assert ctrl.list_memories()[0].content == "Favorite color is cyan"
    finally:
        ctrl.shutdown()


def test_wake_word_matcher_and_voice_controller_standby_cycle(
    qapp: QApplication,
    isolated_settings: AppSettings,
) -> None:
    # 1. Verify WakeWordMatcher with a minimal KaldiRecognizer-compatible fake
    class _FakeRec:
        def __init__(self, final_text: str) -> None:
            self._final = final_text

        def AcceptWaveform(self, _data: bytes) -> bool:  # noqa: N802
            return True

        def Result(self) -> str:  # noqa: N802
            return json.dumps({"text": self._final})

        def PartialResult(self) -> str:  # noqa: N802
            return json.dumps({"partial": ""})

    matcher = WakeWordMatcher.__new__(WakeWordMatcher)
    matcher._partial_hits = 0  # noqa: SLF001
    matcher._recognizer = _FakeRec("[unk]")  # noqa: SLF001
    assert matcher.process_chunk(b"\x01\x00" * 100) is False

    matcher._recognizer = _FakeRec("hey orbit")  # noqa: SLF001
    assert matcher.process_chunk(b"\x01\x00" * 100) is True

    # 2. Verify live offline Vosk wake-word grammar on real installed model when available
    user_models = Path(os.environ.get("LOCALAPPDATA", "")) / "ORBIT-AI" / "models"
    stt_real = SpeechToTextService(models_dir=user_models)
    loaded_model = stt_real.get_or_load_model()
    if loaded_model is not None:
        real_matcher = WakeWordMatcher(model=loaded_model)
        assert real_matcher.process_chunk(b"\x00\x00" * 1600) is False

    # 3. Verify VoiceController transitions wake -> listening -> utterance
    class _StubWakeService(WakeWordService):
        def __init__(self, audio, stt) -> None:
            super().__init__(audio, stt)
            self.started_calls = 0
            self.stopped_calls = 0
            self._running = False

        @property
        def is_available(self) -> bool:
            return True

        @property
        def is_active(self) -> bool:
            return self._running

        def start(self, device_id: str = "") -> bool:
            self.started_calls += 1
            self._running = True
            self.status_changed.emit("wake_standby", "Wake Word active — Say 'Hey ORBIT'")
            return True

        def stop(self, paused: bool = False) -> None:
            self.stopped_calls += 1
            self._running = False

    class _InstantAudio(AudioManager):
        def list_input_devices(self):
            return []

        def record_utterance(self, **kwargs) -> RecordingOutcome:
            return RecordingOutcome(b"\x10\x00" * 800, 16000, 0.2, 0.5, False, "completed")

    class _InstantSTT(SpeechToTextService):
        def is_offline_model_available(self) -> bool:
            return True

        def transcribe(self, pcm_bytes: bytes, sample_rate: int = 16000, provider: str = "offline_vosk"):
            return SpeechRecognitionResult(True, "open chrome", provider)

    class _MockTTS(QObject):
        stateChanged = Signal(QTextToSpeech.State)
        errorOccurred = Signal(QTextToSpeech.ErrorReason, str)

        def state(self):
            return QTextToSpeech.State.Ready

        def availableVoices(self):  # noqa: N802
            return []

        def setVoice(self, _v):  # noqa: N802
            return None

        def setRate(self, _r):  # noqa: N802
            return None

        def setVolume(self, _v):  # noqa: N802
            return None

        def say(self, _t):
            return None

        def stop(self):
            return None

    isolated_settings.voice_input_enabled = True
    isolated_settings.voice_output_enabled = False
    audio = _InstantAudio()
    stt = _InstantSTT(isolated_settings.models_dir)
    wake_svc = _StubWakeService(audio, stt)
    vc = VoiceController(
        isolated_settings,
        audio_manager=audio,
        stt_service=stt,
        tts_service=TextToSpeechService(backend=_MockTTS()),
        wake_word_service=wake_svc,
    )
    try:
        utterances: list[str] = []
        vc.continuous_utterance_ready.connect(utterances.append)

        vc.set_wake_word_enabled(True)
        assert wake_svc.started_calls == 1

        wake_svc.wake_detected.emit()
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and not utterances:
            qapp.processEvents()
            time.sleep(0.01)

        assert utterances == ["open chrome"]
        vc.pause_wake_word()
        vc.set_wake_word_enabled(False)
        assert vc.wake_word_enabled is False
    finally:
        vc.shutdown()
