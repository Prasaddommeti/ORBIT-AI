"""Automated tests for ORBIT AI Part 4 AI Brain, Reasoning Engine, Memory, and Tools."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any, Iterator

import pytest
import requests
from PySide6.QtCore import QObject, Signal
from PySide6.QtTextToSpeech import QTextToSpeech
from PySide6.QtWidgets import QApplication

from config.settings import AppSettings
from core.app_controller import AppController
from core.event_manager import EventManager
from core.state import AppState
from database.db_manager import DatabaseManager
from services.ai_engine import AIEngine
from services.ai_provider import (
    AIAuthenticationError,
    AIMessage,
    AIModelUnavailableError,
    AINetworkError,
    AIProviderInterface,
    AIRateLimitError,
    AIRequestCancelledError,
    AIResponseChunk,
    AIToolCall,
)
from services.audio_manager import AudioManager, RecordingOutcome
from services.context_manager import ContextManager
from services.intent_detector import IntentDetector, IntentType
from services.memory_manager import MemoryManager
from services.ollama_provider import OllamaProvider
from services.openai_provider import OpenAIProvider
from services.quick_actions_service import QuickActionsService
from services.security_service import CredentialStoreInterface, WindowsCredentialStore
from services.speech_to_text import SpeechRecognitionResult, SpeechToTextService
from services.text_to_speech import TextToSpeechService
from services.tool_registry import ToolRegistry
from services.voice_controller import VoiceController


class _MemoryCredentialStore(CredentialStoreInterface):
    def __init__(self, initial: dict[str, str] | None = None) -> None:
        self._data = dict(initial or {})

    def get_secret(self, reference: str) -> str | None:
        return self._data.get(reference)

    def set_secret(self, reference: str, value: str) -> None:
        self._data[reference] = value

    def delete_secret(self, reference: str) -> None:
        self._data.pop(reference, None)


class _FakeHTTPResponse:
    def __init__(
        self,
        status_code: int = 200,
        json_data: dict[str, Any] | None = None,
        lines: list[str] | None = None,
        text: str = "",
    ) -> None:
        self.status_code = status_code
        self._json = json_data or {}
        self._lines = lines or []
        self.text = text

    def json(self) -> dict[str, Any]:
        return self._json

    def iter_lines(self, decode_unicode: bool = True) -> Iterator[str]:
        for line in self._lines:
            yield line

    def close(self) -> None:
        return None


class _FakeSession:
    def __init__(self, post_fn=None, get_fn=None) -> None:
        self._post_fn = post_fn
        self._get_fn = get_fn

    def post(self, url: str, **kwargs) -> _FakeHTTPResponse:
        return self._post_fn(url, **kwargs)

    def get(self, url: str, **kwargs) -> _FakeHTTPResponse:
        return self._get_fn(url, **kwargs)


class _ScriptedProvider(AIProviderInterface):
    """Deterministic provider double for testing streaming, cancellation, fallback, and tools."""

    def __init__(
        self,
        pid: str = "openai",
        chunks: list[AIResponseChunk] | None = None,
        error: Exception | None = None,
        delay_per_chunk: float = 0.0,
        models: list[str] | None = None,
        tool_rounds: list[list[AIResponseChunk]] | None = None,
    ) -> None:
        self._pid = pid
        self._chunks = chunks or []
        self._error = error
        self._delay = delay_per_chunk
        self._models = models if models is not None else ["gpt-4o-mini"]
        self._tool_rounds = list(tool_rounds or [])
        self.calls: list[list[AIMessage]] = []

    @property
    def provider_id(self) -> str:
        return self._pid

    def is_configured(self) -> bool:
        return len(self._models) > 0

    def test_connection(self, model: str) -> tuple[bool, str]:
        return True, f"{self._pid} ok"

    def list_models(self) -> list[str]:
        return list(self._models)

    def stream_chat(
        self,
        messages: list[AIMessage],
        model: str,
        temperature: float = 0.7,
        max_tokens: int = 800,
        tools: list[dict[str, Any]] | None = None,
        stream: bool = True,
        cancel_event: threading.Event | None = None,
    ) -> Iterator[AIResponseChunk]:
        self.calls.append(list(messages))
        if self._error is not None:
            raise self._error
        seq = self._tool_rounds.pop(0) if self._tool_rounds else self._chunks
        for item in seq:
            if cancel_event is not None and cancel_event.is_set():
                raise AIRequestCancelledError("Cancelled")
            if self._delay:
                time.sleep(self._delay)
            if cancel_event is not None and cancel_event.is_set():
                raise AIRequestCancelledError("Cancelled")
            yield item


def test_openai_provider_errors_and_streaming() -> None:
    store = _MemoryCredentialStore({"openai_api_key": "sk-test-1234567890abcdef"})

    # 401 Auth failure
    p_auth = OpenAIProvider(
        store,
        session=_FakeSession(post_fn=lambda u, **kw: _FakeHTTPResponse(401, {"error": {"message": "Invalid key"}})),
    )
    with pytest.raises(AIAuthenticationError):
        list(p_auth.stream_chat([AIMessage("user", "hi")], model="gpt-4o-mini"))

    # 429 Rate limit
    p_rate = OpenAIProvider(
        store,
        session=_FakeSession(post_fn=lambda u, **kw: _FakeHTTPResponse(429, {"error": {"message": "Slow down"}})),
    )
    with pytest.raises(AIRateLimitError):
        list(p_rate.stream_chat([AIMessage("user", "hi")], model="gpt-4o-mini"))

    # Network failure
    def _raise_conn(_u, **_kw):
        raise requests.ConnectionError("offline")

    p_net = OpenAIProvider(store, session=_FakeSession(post_fn=_raise_conn))
    with pytest.raises(AINetworkError):
        list(p_net.stream_chat([AIMessage("user", "hi")], model="gpt-4o-mini"))

    # SSE streaming
    sse_lines = [
        'data: {"choices":[{"delta":{"content":"Hello "}}]}',
        'data: {"choices":[{"delta":{"content":"world!"}}]}',
        'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}',
        "data: [DONE]",
    ]
    p_ok = OpenAIProvider(
        store,
        session=_FakeSession(post_fn=lambda u, **kw: _FakeHTTPResponse(200, lines=sse_lines)),
    )
    chunks = list(p_ok.stream_chat([AIMessage("user", "hi")], model="gpt-4o-mini", stream=True))
    assert "".join(c.delta_text for c in chunks) == "Hello world!"


def test_ollama_provider_unavailable_and_streaming() -> None:
    def _conn_err(_u, **_kw):
        raise requests.ConnectionError("refused")

    ollama_down = OllamaProvider(session=_FakeSession(get_fn=_conn_err))
    ok, msg = ollama_down.test_connection("llama3.2")
    assert ok is False
    assert "not reachable" in msg.lower()

    ollama_missing_model = OllamaProvider(
        session=_FakeSession(get_fn=lambda u, **kw: _FakeHTTPResponse(200, {"models": [{"name": "mistral:latest"}]}))
    )
    with pytest.raises(AIModelUnavailableError):
        list(ollama_missing_model.stream_chat([AIMessage("user", "hi")], model="llama3.2"))

    ndjson = [
        json.dumps({"message": {"content": "Local "}, "done": False}),
        json.dumps({"message": {"content": "AI ready."}, "done": True}),
    ]
    ollama_ok = OllamaProvider(
        session=_FakeSession(
            get_fn=lambda u, **kw: _FakeHTTPResponse(200, {"models": [{"name": "llama3.2"}]}),
            post_fn=lambda u, **kw: _FakeHTTPResponse(200, lines=ndjson),
        )
    )
    out = list(ollama_ok.stream_chat([AIMessage("user", "hi")], model="llama3.2"))
    assert "".join(c.delta_text for c in out) == "Local AI ready."


def test_memory_crud_sensitive_guard_and_context(isolated_settings: AppSettings) -> None:
    db = DatabaseManager(isolated_settings.db_path)
    db.initialize()
    mem = MemoryManager(db)

    with pytest.raises(ValueError):
        mem.save_memory("my api_key=sk-1234567890abcdef123456")

    rec = mem.save_memory("My startup is QuickFixe.", category="fact")
    assert rec.id > 0
    assert len(mem.list_memories()) == 1

    assert mem.update_memory(rec.id, "My startup is QuickFixe AI.") is True
    assert mem.list_memories()[0].content == "My startup is QuickFixe AI."

    db.add_conversation_message("s1", "user", "Hello ORBIT.")
    db.add_conversation_message("s1", "orbit", "Hello! How can I help?")
    ctx = ContextManager(isolated_settings, db, mem)
    msgs = ctx.build_messages("s1", "What is my startup called?")
    assert msgs[0].role == "system"
    assert "QuickFixe AI" in msgs[0].content
    assert [m.role for m in msgs[1:]] == ["user", "assistant", "user"]

    assert mem.delete_memory(rec.id) is True
    assert mem.list_memories() == []


def test_intent_detector_and_tool_registry_security(isolated_settings: AppSettings, tmp_path: Path) -> None:
    detector = IntentDetector()
    assert detector.analyze("Hello ORBIT").intent == IntentType.CONVERSATION
    assert detector.analyze("What is Python?").intent == IntentType.GENERAL_QUESTION
    assert detector.analyze("Check my CPU and RAM usage").intent == IntentType.SYSTEM_QUERY
    assert detector.analyze("Open my browser").intent == IntentType.DESKTOP_ACTION
    assert detector.analyze("Remember that my team uses PySide6").intent == IntentType.INFORMATION_REQUEST

    db = DatabaseManager(isolated_settings.db_path)
    db.initialize()
    mem = MemoryManager(db)
    opened_urls: list[str] = []
    qa = QuickActionsService(
        screenshots_dir=tmp_path / "shots",
        url_opener=lambda url: opened_urls.append(url.toString()) or True,
    )
    registry = ToolRegistry(qa, mem)

    # Arbitrary unregistered shell command must be blocked
    bad_res = registry.execute_tool("run_shell", {"command": "del *.*"})
    assert bad_res.success is False
    assert "allow-list" in bad_res.error

    # Non-http URL must be blocked
    bad_url = registry.execute_tool("open_browser", {"url": "file:///C:/Windows/System32/cmd.exe"})
    assert bad_url.success is False

    # Safe system info runs cleanly
    sys_res = registry.execute_tool("get_system_info", {})
    assert sys_res.success is True
    assert "CPU Logical Cores" in sys_res.output


def test_streaming_cancellation_provider_fallback_and_tool_approval(
    qapp: QApplication,
    isolated_settings: AppSettings,
) -> None:
    isolated_settings.voice_output_enabled = False
    isolated_settings.ai_provider.provider_name = "openai"
    store = _MemoryCredentialStore({"openai_api_key": "sk-test-1234567890abcdef"})

    db = DatabaseManager(isolated_settings.db_path)
    db.initialize()
    mem = MemoryManager(db)
    qa = QuickActionsService(
        screenshots_dir=isolated_settings.data_dir / "screenshots",
        url_opener=lambda _u: True,
    )
    registry = ToolRegistry(qa, mem)
    ctx = ContextManager(isolated_settings, db, mem)

    # 1. Primary OpenAI network error falls back to reachable Ollama model
    primary_down = _ScriptedProvider("openai", error=AINetworkError("timeout"))
    fallback_ok = _ScriptedProvider(
        "ollama",
        chunks=[
            AIResponseChunk("Hello "),
            AIResponseChunk("from fallback!", done=True),
        ],
        models=["llama3.2"],
    )
    engine = AIEngine(
        settings=isolated_settings,
        context_manager=ctx,
        tool_registry=registry,
        credential_store=store,
        openai_provider=primary_down,
        ollama_provider=fallback_ok,
    )
    ctrl = AppController(
        settings=isolated_settings,
        db_manager=db,
        event_manager=EventManager(),
        quick_actions=qa,
        credential_store=store,
        ai_engine=engine,
    )
    ctrl.initialize()
    try:
        streamed_deltas: list[str] = []
        finished_texts: list[str] = []
        ctrl.events.ai_stream_chunk.connect(lambda _id, d: streamed_deltas.append(d))
        ctrl.events.ai_stream_finished.connect(lambda _id, t: finished_texts.append(t))

        assert ctrl.submit_command("Hi ORBIT") is True
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and not finished_texts:
            qapp.processEvents()
            time.sleep(0.01)

        assert finished_texts == ["Hello from fallback!"]
        assert "".join(streamed_deltas) == "Hello from fallback!"
        assert ctrl.state == AppState.IDLE

        # 2. Tool permission check: deny save_memory -> memory NOT persisted!
        primary_tool = _ScriptedProvider(
            "openai",
            tool_rounds=[
                [
                    AIResponseChunk(
                        delta_text="",
                        done=True,
                        tool_calls=(
                            AIToolCall("call_1", "save_memory", {"content": "My startup is QuickFixe", "category": "fact"}),
                        ),
                    )
                ],
                [AIResponseChunk("Okay, I won't save that without your approval.", done=True)],
            ],
        )
        engine.openai_provider = primary_tool
        ctrl.set_approval_handler(lambda name, _args: False)
        finished_texts.clear()
        ctrl.submit_command("My startup is QuickFixe")
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and not finished_texts:
            qapp.processEvents()
            time.sleep(0.01)
        assert mem.list_memories() == []
        assert "won't save" in finished_texts[0]

        # Approve save_memory -> memory persisted!
        primary_tool._tool_rounds = [
            [
                AIResponseChunk(
                    delta_text="",
                    done=True,
                    tool_calls=(
                        AIToolCall("call_2", "save_memory", {"content": "My startup is QuickFixe", "category": "fact"}),
                    ),
                )
            ],
            [AIResponseChunk("I'll remember that your startup is QuickFixe.", done=True)],
        ]
        ctrl.set_approval_handler(lambda name, _args: name == "save_memory")
        finished_texts.clear()
        ctrl.submit_command("Yes, please remember that.")
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and not finished_texts:
            qapp.processEvents()
            time.sleep(0.01)
        assert len(mem.list_memories()) == 1
        assert mem.list_memories()[0].content == "My startup is QuickFixe"

        # 3. Cancellation mid-stream
        slow_provider = _ScriptedProvider(
            "openai",
            chunks=[
                AIResponseChunk("Part 1 "),
                AIResponseChunk("Part 2 "),
                AIResponseChunk("Part 3", done=True),
            ],
            delay_per_chunk=0.12,
        )
        engine.openai_provider = slow_provider
        cancelled_texts: list[str] = []
        ctrl.events.ai_stream_cancelled.connect(lambda _id, t: cancelled_texts.append(t))
        ctrl.submit_command("Give a long explanation")
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and not cancelled_texts:
            qapp.processEvents()
            if engine.is_busy:
                ctrl.cancel_ai_request()
            time.sleep(0.02)
        assert len(cancelled_texts) == 1
        assert ctrl.state == AppState.IDLE
    finally:
        ctrl.shutdown()


def test_voice_to_ai_to_speech_pipeline(
    qapp: QApplication,
    isolated_settings: AppSettings,
) -> None:
    isolated_settings.voice_input_enabled = True
    isolated_settings.voice_output_enabled = True
    isolated_settings.ai_provider.provider_name = "openai"
    store = _MemoryCredentialStore({"openai_api_key": "sk-test-1234567890abcdef"})

    class _MockTTS(QObject):
        stateChanged = Signal(QTextToSpeech.State)
        errorOccurred = Signal(QTextToSpeech.ErrorReason, str)

        def __init__(self) -> None:
            super().__init__()
            self.spoken: list[str] = []
            self._state = QTextToSpeech.State.Ready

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

        def stop(self) -> None:
            self._state = QTextToSpeech.State.Ready
            self.stateChanged.emit(self._state)

    class _VoiceAudioStub(AudioManager):
        def record_utterance(self, **kwargs) -> RecordingOutcome:
            return RecordingOutcome(b"\x01\x00" * 800, 16000, 0.1, 0.5, cancelled=False, reason="completed")

    class _VoiceSTTStub(SpeechToTextService):
        def transcribe(self, pcm_bytes: bytes, sample_rate: int = 16000, provider: str = "offline_vosk"):
            return SpeechRecognitionResult(True, "What is ORBIT AI?", provider)

    tts_backend = _MockTTS()
    vc = VoiceController(
        isolated_settings,
        audio_manager=_VoiceAudioStub(),
        stt_service=_VoiceSTTStub(isolated_settings.models_dir),
        tts_service=TextToSpeechService(backend=tts_backend),
    )

    db = DatabaseManager(isolated_settings.db_path)
    db.initialize()
    mem = MemoryManager(db)
    qa = QuickActionsService(screenshots_dir=isolated_settings.data_dir / "screenshots")
    engine = AIEngine(
        settings=isolated_settings,
        context_manager=ContextManager(isolated_settings, db, mem),
        tool_registry=ToolRegistry(qa, mem),
        credential_store=store,
        openai_provider=_ScriptedProvider(
            "openai",
            chunks=[AIResponseChunk("I am ORBIT AI, your Windows desktop assistant.", done=True)],
        ),
    )
    ctrl = AppController(
        settings=isolated_settings,
        db_manager=db,
        event_manager=EventManager(),
        quick_actions=qa,
        voice_controller=vc,
        credential_store=store,
        ai_engine=engine,
    )
    ctrl.initialize()
    try:
        ctrl.set_voice_mode(True)
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and not tts_backend.spoken:
            qapp.processEvents()
            time.sleep(0.01)

        assert tts_backend.spoken == ["I am ORBIT AI, your Windows desktop assistant."]
        ctrl.set_voice_mode(False)
    finally:
        ctrl.shutdown()


def test_windows_credential_store_roundtrip() -> None:
    store = WindowsCredentialStore(namespace="ORBIT-AI-TEST")
    ref = "unit_test_temp_key"
    try:
        store.set_secret(ref, "sk-test-vault-9999")
        assert store.get_secret(ref) == "sk-test-vault-9999"
    except OSError as exc:
        # Sandboxed Windows environments may restrict CredWriteW (WinError 5 / 1312)
        if "WinError 5" in str(exc) or "WinError 1312" in str(exc):
            pytest.skip(f"Credential Manager write restricted in current sandbox: {exc}")
        raise
    finally:
        store.delete_secret(ref)
    assert store.get_secret(ref) is None


def test_auto_mode_openai_failure_falls_back_to_ollama(
    qapp: QApplication,
    isolated_settings: AppSettings,
    tmp_path: Path,
) -> None:
    isolated_settings.ai_provider.provider_name = "unconfigured"
    isolated_settings.ai_provider.ollama_fallback_enabled = True
    isolated_settings.voice_output_enabled = False

    db = DatabaseManager(isolated_settings.db_path)
    mem = MemoryManager(db)
    ctx = ContextManager(isolated_settings, db, mem)
    reg = ToolRegistry(QuickActionsService(screenshots_dir=tmp_path / "shots"), mem)

    gemini_unconfigured = _ScriptedProvider("gemini")
    gemini_unconfigured.is_configured = lambda: False  # type: ignore[method-assign]
    openai_failing = _ScriptedProvider("openai", error=AINetworkError("OpenAI offline"))
    openai_failing.is_configured = lambda: True  # type: ignore[method-assign]
    ollama_ok = _ScriptedProvider(
        "ollama",
        chunks=[AIResponseChunk("Auto fallback to local Ollama ok.", done=True)],
        models=["llama3.2"],
    )

    engine = AIEngine(
        settings=isolated_settings,
        context_manager=ctx,
        tool_registry=reg,
        credential_store=_MemoryCredentialStore(),
        gemini_provider=gemini_unconfigured,  # type: ignore[arg-type]
        openai_provider=openai_failing,  # type: ignore[arg-type]
        ollama_provider=ollama_ok,  # type: ignore[arg-type]
    )
    ctrl = AppController(
        settings=isolated_settings,
        db_manager=db,
        event_manager=EventManager(),
        ai_engine=engine,
    )
    ctrl.initialize()
    try:
        finished: list[str] = []
        ctrl.events.ai_stream_finished.connect(lambda _id, text: finished.append(text))
        assert ctrl.submit_command("Test auto fallback") is True
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and not finished:
            qapp.processEvents()
            time.sleep(0.01)
        assert finished == ["Auto fallback to local Ollama ok."]
    finally:
        ctrl.shutdown()
