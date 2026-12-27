"""Unit tests for Google GeminiProvider and AIEngine/Settings Gemini integration."""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace
from typing import Any

import pytest
from google.genai import errors as genai_errors
from PySide6.QtWidgets import QApplication

import main as orbit_main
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
    AIRateLimitError,
    AIRequestCancelledError,
    AIToolCall,
)
from services.context_manager import ContextManager
from services.gemini_provider import DEFAULT_GEMINI_MODEL, GeminiProvider
from services.memory_manager import MemoryManager
from services.quick_actions_service import QuickActionsService
from services.security_service import CredentialStoreInterface
from services.tool_registry import ToolRegistry


class _MemoryCredentialStore(CredentialStoreInterface):
    def __init__(self, initial: dict[str, str] | None = None) -> None:
        self._data = dict(initial or {})

    def get_secret(self, reference: str) -> str | None:
        return self._data.get(reference)

    def set_secret(self, reference: str, value: str) -> None:
        self._data[reference] = value

    def delete_secret(self, reference: str) -> None:
        self._data.pop(reference, None)


class _FakeModelsAPI:
    def __init__(
        self,
        generate_result: Any = None,
        stream_chunks: list[Any] | None = None,
        models_list: list[Any] | None = None,
        error: Exception | None = None,
    ) -> None:
        self._generate_result = generate_result
        self._stream_chunks = stream_chunks or []
        self._models_list = models_list or [
            SimpleNamespace(name="models/gemini-3.5-flash"),
            SimpleNamespace(name="models/gemini-3.5-flash-lite"),
            SimpleNamespace(name="models/gemini-embedding-001"),
        ]
        self._error = error
        self.recorded_calls: list[dict[str, Any]] = []

    def list(self) -> list[Any]:
        if self._error is not None:
            raise self._error
        return list(self._models_list)

    def generate_content(self, **kwargs) -> Any:
        self.recorded_calls.append(kwargs)
        if self._error is not None:
            raise self._error
        return self._generate_result

    def generate_content_stream(self, **kwargs):
        self.recorded_calls.append(kwargs)
        if self._error is not None:
            raise self._error
        for chunk in self._stream_chunks:
            yield chunk


class _FakeGenAIClient:
    def __init__(self, models_api: _FakeModelsAPI) -> None:
        self.models = models_api


def test_gemini_provider_normal_and_streaming_with_history() -> None:
    store = _MemoryCredentialStore({"gemini_api_key": "fake-gemini-key-for-unit-test"})
    models_api = _FakeModelsAPI(
        generate_result=SimpleNamespace(text="ORBIT Gemini non-stream ok", function_calls=[]),
        stream_chunks=[
            SimpleNamespace(text="Hello ", function_calls=[]),
            SimpleNamespace(text="from Gemini!", function_calls=[]),
        ],
    )
    provider = GeminiProvider(
        credential_store=store,
        client_factory=lambda _key: _FakeGenAIClient(models_api),
    )

    history = [
        AIMessage(role="system", content="You are ORBIT AI."),
        AIMessage(role="user", content="My startup is QuickFixe."),
        AIMessage(role="assistant", content="Got it!"),
        AIMessage(role="user", content="What is my startup called?"),
    ]

    # Non-streaming response
    sync_chunks = list(
        provider.stream_chat(messages=history, model="gemini-3.5-flash", stream=False)
    )
    assert "".join(c.delta_text for c in sync_chunks) == "ORBIT Gemini non-stream ok"
    assert len(models_api.recorded_calls[0]["contents"]) == 3
    assert models_api.recorded_calls[0]["config"].system_instruction == "You are ORBIT AI."

    # Streaming response
    stream_chunks = list(
        provider.stream_chat(messages=history, model="gemini-3.5-flash", stream=True)
    )
    assert "".join(c.delta_text for c in stream_chunks) == "Hello from Gemini!"
    assert stream_chunks[-1].done is True


def test_gemini_provider_cancellation_and_errors() -> None:
    store = _MemoryCredentialStore({"gemini_api_key": "fake-gemini-key-for-unit-test"})

    # Mid-stream cancellation
    cancel_event = threading.Event()

    def _cancellable_stream():
        yield SimpleNamespace(text="Part 1 ", function_calls=[])
        cancel_event.set()
        yield SimpleNamespace(text="Part 2", function_calls=[])

    class _CancelModels(_FakeModelsAPI):
        def generate_content_stream(self, **kwargs):
            return _cancellable_stream()

    p_cancel = GeminiProvider(store, client_factory=lambda _k: _FakeGenAIClient(_CancelModels()))
    with pytest.raises(AIRequestCancelledError):
        list(
            p_cancel.stream_chat(
                [AIMessage("user", "Hello")],
                model="gemini-3.5-flash",
                stream=True,
                cancel_event=cancel_event,
            )
        )

    # Error mapping (401 auth, 429 rate limit, 404 model unavailable)
    p_auth = GeminiProvider(
        store,
        client_factory=lambda _k: _FakeGenAIClient(
            _FakeModelsAPI(error=genai_errors.ClientError(401, {"error": {"message": "API key not valid"}}))
        ),
    )
    with pytest.raises(AIAuthenticationError):
        list(p_auth.stream_chat([AIMessage("user", "hi")], model="gemini-3.5-flash"))

    p_rate = GeminiProvider(
        store,
        client_factory=lambda _k: _FakeGenAIClient(
            _FakeModelsAPI(error=genai_errors.ClientError(429, {"error": {"message": "Quota exceeded"}}))
        ),
    )
    with pytest.raises(AIRateLimitError):
        list(p_rate.stream_chat([AIMessage("user", "hi")], model="gemini-3.5-flash"))

    p_missing = GeminiProvider(
        store,
        client_factory=lambda _k: _FakeGenAIClient(
            _FakeModelsAPI(error=genai_errors.ClientError(404, {"error": {"message": "Model not found"}}))
        ),
    )
    with pytest.raises(AIModelUnavailableError):
        list(p_missing.stream_chat([AIMessage("user", "hi")], model="gemini-unknown"))


def test_gemini_list_models_test_connection_and_function_calls() -> None:
    store = _MemoryCredentialStore({"gemini_api_key": "fake-gemini-key-for-unit-test"})
    models_api = _FakeModelsAPI(
        generate_result=SimpleNamespace(
            text="",
            function_calls=[SimpleNamespace(id="fc_1", name="get_system_info", args={})],
        )
    )
    provider = GeminiProvider(store, client_factory=lambda _k: _FakeGenAIClient(models_api))

    models = provider.list_models()
    assert DEFAULT_GEMINI_MODEL in models
    assert "gemini-embedding-001" not in models

    ok, msg = provider.test_connection(DEFAULT_GEMINI_MODEL)
    assert ok is True
    assert DEFAULT_GEMINI_MODEL in msg

    chunks = list(provider.stream_chat([AIMessage("user", "Check system info")], model=DEFAULT_GEMINI_MODEL, stream=False))
    assert len(chunks[0].tool_calls) == 1
    assert chunks[0].tool_calls[0].name == "get_system_info"


def test_ai_engine_uses_gemini_as_primary_and_settings_ui_persists(
    qapp: QApplication,
    isolated_settings: AppSettings,
) -> None:
    isolated_settings.voice_output_enabled = False
    store = _MemoryCredentialStore({"gemini_api_key": "fake-gemini-key-for-unit-test"})
    models_api = _FakeModelsAPI(
        stream_chunks=[
            SimpleNamespace(text="Gemini ", function_calls=[]),
            SimpleNamespace(text="primary active.", function_calls=[]),
        ]
    )
    gemini = GeminiProvider(store, client_factory=lambda _k: _FakeGenAIClient(models_api))

    db = DatabaseManager(isolated_settings.db_path)
    db.initialize()
    mem = MemoryManager(db)
    qa = QuickActionsService(screenshots_dir=isolated_settings.data_dir / "screenshots")
    engine = AIEngine(
        settings=isolated_settings,
        context_manager=ContextManager(isolated_settings, db, mem),
        tool_registry=ToolRegistry(qa, mem),
        credential_store=store,
        gemini_provider=gemini,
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
        finished: list[str] = []
        ctrl.events.ai_stream_finished.connect(lambda _id, text: finished.append(text))

        # Auto mode ("unconfigured") selects Gemini as primary when Gemini key is present
        assert ctrl.submit_command("Hello Gemini") is True
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and not finished:
            qapp.processEvents()
            time.sleep(0.01)

        assert finished == ["Gemini primary active."]
        assert ctrl.state == AppState.IDLE

        # Verify explicit provider & Gemini model switching persists to SQLite
        ctrl.update_settings({"ai_provider": "gemini", "ai_gemini_model": "gemini-3.5-flash-lite"})
        assert ctrl.settings.ai_provider.provider_name == "gemini"
        assert ctrl.settings.ai_provider.gemini_model == "gemini-3.5-flash-lite"
        assert db.get_setting("ai_provider") == "gemini"
        assert db.get_setting("ai_gemini_model") == "gemini-3.5-flash-lite"
    finally:
        ctrl.shutdown()


def test_settings_page_displays_gemini_provider_option(
    qapp: QApplication,
    isolated_settings: AppSettings,
) -> None:
    _app, window, controller, guard = orbit_main.create_application(
        settings=isolated_settings,
        enforce_single_instance=False,
    )
    try:
        sp = window.settings_page
        provider_values = [sp.ai_provider_combo.itemData(i) for i in range(sp.ai_provider_combo.count())]
        assert "gemini" in provider_values
        assert "openai" in provider_values
        assert "ollama" in provider_values
        assert sp.gemini_model_combo.currentText() == DEFAULT_GEMINI_MODEL
    finally:
        window.close()
        guard.release()


def test_gemini_provider_invalidates_client_cache_on_rotation_and_deletion(monkeypatch) -> None:
    for env_var in ("ORBIT_AI_GEMINI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"):
        monkeypatch.delenv(env_var, raising=False)

    created: list[str] = []

    def _factory(api_key: str):
        created.append(api_key)
        return {"id": len(created)}

    store = _MemoryCredentialStore({"gemini_api_key": "fake-key-alpha"})
    provider = GeminiProvider(credential_store=store, client_factory=_factory)

    first = provider._build_client()
    second = provider._build_client()
    assert first is second
    assert len(created) == 1

    # Rotating key in credential store builds a new client without waiting
    store.set_secret("gemini_api_key", "fake-key-beta")
    rotated = provider._build_client()
    assert rotated is not first
    assert len(created) == 2

    # Deleting key clears the cached client and raises AIAuthenticationError
    store.delete_secret("gemini_api_key")
    with pytest.raises(AIAuthenticationError):
        provider._build_client()
    assert provider._cached_client is None

    # Restoring key builds a fresh client instead of reusing cleared state
    store.set_secret("gemini_api_key", "fake-key-beta")
    restored = provider._build_client()
    assert restored is not rotated
    assert len(created) == 3
