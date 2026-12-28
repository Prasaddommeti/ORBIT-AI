"""Asynchronous AI reasoning engine orchestrating providers, streaming, tools, and fallback."""

from __future__ import annotations

import re
import threading
import uuid
from typing import Any

from PySide6.QtCore import QObject, QThread, Signal

from config.settings import AppSettings
from services.ai_provider import (
    AIAuthenticationError,
    AIMessage,
    AIModelUnavailableError,
    AINetworkError,
    AIProviderError,
    AIProviderInterface,
    AIRequestCancelledError,
    AIToolCall,
)
from services.context_manager import ContextManager
from services.gemini_provider import DEFAULT_GEMINI_MODEL, GeminiProvider
from services.intent_detector import IntentAnalysis, IntentDetector
from services.logging_service import get_logger
from services.ollama_provider import OllamaProvider
from services.openai_provider import OpenAIProvider
from services.security_service import CredentialStoreInterface, WindowsCredentialStore
from services.tool_registry import ToolExecutionResult, ToolRegistry


_ACTION_TOOL_HINT_RE = re.compile(
    r"\b(chrome|youtube|gmail|email|mail|whatsapp|chatgpt|github|terminal|powershell|project|"
    r"quickfixe|antigravity|screenshot|clipboard|browser|tab|window|folder|directory|volume|"
    r"cpu|ram|disk|remember\s+(?:that|my)|save\s+memory|search\s+(?:for|youtube|google|web|files?)|"
    r"(?:open|launch|close|focus|switch\s+to|activate|minimize|maximize|restore|click|type\s+into|paste|copy|scroll|drag)\s+\w+)\b",
    re.I,
)


class _AIWorker(QObject):
    """QThread worker executing streaming AI reasoning and tool-call loops off the UI thread."""

    stream_started = Signal(str)  # (message_id)
    stream_chunk = Signal(str, str)  # (message_id, delta_text)
    stream_finished = Signal(str, str, str)  # (message_id, full_text, provider_used)
    stream_cancelled = Signal(str, str)  # (message_id, partial_text)
    tool_execution_requested = Signal(str, str, dict, bool)  # (request_id, tool_name, args, needs_confirm)
    notice_raised = Signal(str, str)  # (level, message)
    failed = Signal(str)

    def __init__(
        self,
        settings: AppSettings,
        primary: AIProviderInterface,
        fallback: AIProviderInterface | None,
        messages: list[AIMessage],
        tools_schema: list[dict[str, Any]],
        tool_registry: ToolRegistry,
        message_id: str,
        gemini_provider: AIProviderInterface | None = None,
        openai_provider: AIProviderInterface | None = None,
    ) -> None:
        super().__init__()
        self._settings = settings
        self._primary = primary
        self._fallback = fallback
        self._gemini = gemini_provider
        self._openai = openai_provider
        self._messages = list(messages)
        self._tools_schema = tools_schema
        self._tool_registry = tool_registry
        self._message_id = message_id
        self._cancel_event = threading.Event()
        self._tool_wait_event = threading.Event()
        self._pending_request_id: str | None = None
        self._pending_tool_result: ToolExecutionResult | None = None
        self._logger = get_logger("ai_worker")

    def cancel(self) -> None:
        self._cancel_event.set()
        self._tool_wait_event.set()

    def submit_tool_result(self, request_id: str, result: ToolExecutionResult) -> None:
        if request_id == self._pending_request_id:
            self._pending_tool_result = result
            self._tool_wait_event.set()

    def _select_provider_and_model(self) -> tuple[AIProviderInterface, str]:
        cfg = self._settings.ai_provider
        if cfg.provider_name == "gemini":
            return self._primary, cfg.gemini_model or DEFAULT_GEMINI_MODEL
        if cfg.provider_name == "ollama":
            return self._primary, cfg.ollama_model or "llama3.2"
        if cfg.provider_name == "openai":
            return self._primary, cfg.model_name or "gpt-4o-mini"

        # Auto-select when "unconfigured": Gemini primary -> OpenAI -> reachable Ollama
        if self._gemini is not None and self._gemini.is_configured():
            return self._gemini, cfg.gemini_model or DEFAULT_GEMINI_MODEL
        if self._openai is not None and self._openai.is_configured():
            return self._openai, cfg.model_name or "gpt-4o-mini"
        if (
            self._fallback is not None
            and cfg.ollama_fallback_enabled
            and self._fallback.is_configured()
        ):
            models = self._fallback.list_models()
            chosen = cfg.ollama_model if cfg.ollama_model in models else (models[0] if models else "llama3.2")
            return self._fallback, chosen

        raise AIAuthenticationError(
            "No AI provider is configured. Add a Gemini or OpenAI API key, or configure local Ollama in Settings -> AI Configuration."
        )

    def _run_provider_round(
        self,
        provider: AIProviderInterface,
        model: str,
        messages: list[AIMessage],
    ) -> tuple[str, tuple[AIToolCall, ...], bool, Any]:
        cfg = self._settings.ai_provider
        started_stream = False
        chunks: list[str] = []
        final_calls: tuple[AIToolCall, ...] = ()
        final_payload: Any = None

        for chunk in provider.stream_chat(
            messages=messages,
            model=model,
            temperature=cfg.temperature,
            max_tokens=cfg.max_tokens,
            tools=self._tools_schema or None,
            stream=cfg.streaming_enabled,
            cancel_event=self._cancel_event,
        ):
            if self._cancel_event.is_set():
                raise AIRequestCancelledError("AI request cancelled.")
            if chunk.delta_text:
                if not started_stream:
                    started_stream = True
                    self.stream_started.emit(self._message_id)
                chunks.append(chunk.delta_text)
                self.stream_chunk.emit(self._message_id, chunk.delta_text)
            if chunk.tool_calls:
                final_calls = chunk.tool_calls
            if chunk.provider_payload is not None:
                final_payload = chunk.provider_payload

        return "".join(chunks), final_calls, started_stream, final_payload

    def run(self) -> None:
        partial_text = ""
        try:
            provider, model = self._select_provider_and_model()
        except AIProviderError as exc:
            self.failed.emit(str(exc))
            return

        cfg = self._settings.ai_provider
        active_provider = provider
        active_model = model
        stream_opened = False

        try:
            for _round in range(3):
                if self._cancel_event.is_set():
                    raise AIRequestCancelledError("AI request cancelled.")

                try:
                    round_text, tool_calls, did_open, round_payload = self._run_provider_round(
                        active_provider, active_model, self._messages
                    )
                except (AINetworkError, AIAuthenticationError) as primary_exc:
                    if (
                        not stream_opened
                        and active_provider is not self._fallback
                        and self._fallback is not None
                        and cfg.ollama_fallback_enabled
                        and self._fallback.is_configured()
                    ):
                        models = self._fallback.list_models()
                        fallback_model = (
                            cfg.ollama_model
                            if cfg.ollama_model in models
                            else (models[0] if models else "llama3.2")
                        )
                        self.notice_raised.emit(
                            "WARNING",
                            f"Primary AI unavailable ({primary_exc}). Falling back to local Ollama ({fallback_model}).",
                        )
                        active_provider = self._fallback
                        active_model = fallback_model
                        round_text, tool_calls, did_open, round_payload = self._run_provider_round(
                            active_provider, active_model, self._messages
                        )
                    else:
                        raise

                if did_open:
                    stream_opened = True
                partial_text += round_text

                if not tool_calls:
                    final_text = partial_text.strip()
                    if not final_text:
                        final_text = "I received an empty response from the configured AI provider."
                    if not stream_opened:
                        stream_opened = True
                        self.stream_started.emit(self._message_id)
                        self.stream_chunk.emit(self._message_id, final_text)
                    self.stream_finished.emit(self._message_id, final_text, active_provider.provider_id)
                    return

                # Record original assistant model turn (including opaque thought_signature payload)
                self._messages.append(
                    AIMessage(
                        role="assistant",
                        content=round_text,
                        tool_calls=tool_calls,
                        provider_payload=round_payload,
                    )
                )
                for tc in tool_calls:
                    valid, err = self._tool_registry.validate_call(tc.name, tc.arguments)
                    if not valid:
                        tool_res = ToolExecutionResult(False, tc.name, "", err)
                    else:
                        decision = self._tool_registry.evaluate_permission(tc.name, arguments=tc.arguments)
                        needs_confirm = decision.needs_confirmation
                        req_id = f"tool-{uuid.uuid4().hex[:8]}"
                        self._pending_request_id = req_id
                        self._pending_tool_result = None
                        self._tool_wait_event.clear()
                        self.tool_execution_requested.emit(req_id, tc.name, tc.arguments, needs_confirm)
                        self._tool_wait_event.wait()
                        if self._cancel_event.is_set():
                            raise AIRequestCancelledError("AI request cancelled during tool check.")
                        tool_res = self._pending_tool_result or ToolExecutionResult(
                            False, tc.name, "", "Tool execution did not return a result."
                        )

                    action_status = str((tool_res.details or {}).get("action_status") or "").strip()
                    status_suffix = f" [action_status={action_status}]" if action_status else ""
                    result_text = (
                        f"{tool_res.output}{status_suffix}"
                        if tool_res.success
                        else f"Error: {tool_res.error}{status_suffix}"
                    )
                    self._messages.append(
                        AIMessage(
                            role="tool",
                            content=result_text,
                            tool_call_id=tc.id,
                            name=tc.name,
                        )
                    )

            # Max tool rounds reached
            final_fallback = partial_text.strip() or "Completed tool steps."
            if not stream_opened:
                self.stream_started.emit(self._message_id)
                self.stream_chunk.emit(self._message_id, final_fallback)
            self.stream_finished.emit(self._message_id, final_fallback, active_provider.provider_id)

        except AIRequestCancelledError:
            self.stream_cancelled.emit(self._message_id, partial_text.strip())
        except AIProviderError as exc:
            self._logger.warning("AI reasoning failed: %s", exc)
            self.failed.emit(str(exc))
        except Exception as exc:
            self._logger.exception("Unexpected AIWorker failure")
            self.failed.emit(f"Unexpected AI engine error: {exc}")


class _ConnectionTestWorker(QObject):
    """QThread worker verifying provider connectivity off the Qt UI thread."""

    completed = Signal(bool, str, list)

    def __init__(self, engine: AIEngine) -> None:
        super().__init__()
        self._engine = engine

    def run(self) -> None:
        ok, msg, models = self._engine.test_provider_connection()
        self.completed.emit(ok, msg, models)


class AIEngine(QObject):
    """Coordinates hybrid AI providers, context/memory, intent detection, and streaming."""

    stream_started = Signal(str)
    stream_chunk = Signal(str, str)
    stream_finished = Signal(str, str, str)
    stream_cancelled = Signal(str, str)
    tool_execution_requested = Signal(str, str, dict, bool)
    notice_raised = Signal(str, str)
    failed = Signal(str)
    connection_tested = Signal(bool, str, list)  # (ok, message, discovered_models)

    def __init__(
        self,
        settings: AppSettings,
        context_manager: ContextManager,
        tool_registry: ToolRegistry,
        intent_detector: IntentDetector | None = None,
        credential_store: CredentialStoreInterface | None = None,
        gemini_provider: GeminiProvider | None = None,
        openai_provider: OpenAIProvider | None = None,
        ollama_provider: OllamaProvider | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.settings = settings
        self.context_manager = context_manager
        self.tool_registry = tool_registry
        self.intent_detector = intent_detector or IntentDetector()
        self.credential_store = credential_store or WindowsCredentialStore()
        self._logger = get_logger("ai_engine")

        self.gemini_provider = gemini_provider or GeminiProvider(
            credential_store=self.credential_store,
            credential_reference=settings.ai_provider.gemini_credential_reference or "gemini_api_key",
        )
        self.openai_provider = openai_provider or OpenAIProvider(
            credential_store=self.credential_store,
            credential_reference=settings.ai_provider.credential_reference or "openai_api_key",
            endpoint_url=settings.ai_provider.endpoint_url,
        )
        self.ollama_provider = ollama_provider or OllamaProvider(
            endpoint_url=settings.ai_provider.ollama_endpoint_url,
        )

        self._thread: QThread | None = None
        self._worker: _AIWorker | None = None
        self._retired_threads: list[QThread] = []
        self._conn_thread: QThread | None = None
        self._conn_worker: _ConnectionTestWorker | None = None
        self._shutting_down = False

    @property
    def fallback_provider(self) -> OllamaProvider:
        """Expose the initialized local Ollama fallback provider safely."""
        return self.ollama_provider

    @property
    def is_busy(self) -> bool:
        return self._thread is not None and self._thread.isRunning()

    def apply_settings(self, settings: AppSettings) -> None:
        """Update provider endpoints and limits when user saves settings."""
        self.settings = settings
        self.openai_provider.endpoint_url = (
            settings.ai_provider.endpoint_url.rstrip("/") or "https://api.openai.com/v1"
        )
        self.ollama_provider.endpoint_url = (
            settings.ai_provider.ollama_endpoint_url.rstrip("/") or "http://127.0.0.1:11434"
        )

    def get_api_key_status(self, provider: str = "openai") -> str:
        """Return a safe non-secret description of API key configuration."""
        if provider == "gemini":
            return self.gemini_provider.key_source_label()
        return self.openai_provider.key_source_label()

    def save_api_key(self, raw_key: str, provider: str = "openai") -> None:
        """Store API key securely in Windows Credential Manager (never SQLite or logs)."""
        if provider == "gemini":
            ref = self.settings.ai_provider.gemini_credential_reference or "gemini_api_key"
            self.credential_store.set_secret(ref, raw_key)
            self.gemini_provider.reset_client_cache()
        else:
            ref = self.settings.ai_provider.credential_reference or "openai_api_key"
            self.credential_store.set_secret(ref, raw_key)

    def clear_api_key(self, provider: str = "openai") -> None:
        """Remove stored API key from Windows Credential Manager."""
        if provider == "gemini":
            ref = self.settings.ai_provider.gemini_credential_reference or "gemini_api_key"
            self.credential_store.delete_secret(ref)
            self.gemini_provider.reset_client_cache()
        else:
            ref = self.settings.ai_provider.credential_reference or "openai_api_key"
            self.credential_store.delete_secret(ref)

    def test_provider_connection(self) -> tuple[bool, str, list[str]]:
        """Test connectivity for the active AI provider without blocking on model downloads."""
        cfg = self.settings.ai_provider
        if cfg.provider_name == "ollama":
            ok, msg = self.ollama_provider.test_connection(cfg.ollama_model)
            models = self.ollama_provider.list_models() if ok else []
            self.connection_tested.emit(ok, msg, models)
            return ok, msg, models

        if cfg.provider_name == "gemini" or (
            cfg.provider_name == "unconfigured" and self.gemini_provider.is_configured()
        ):
            ok, msg = self.gemini_provider.test_connection(cfg.gemini_model)
            models: list[str] = []
            if ok:
                try:
                    models = self.gemini_provider.list_models()
                except AIProviderError:
                    models = []
                verified = getattr(self.gemini_provider, "last_verified_model", "")
                if verified and verified not in models:
                    models.insert(0, verified)
            self.connection_tested.emit(ok, msg, models)
            return ok, msg, models

        if cfg.provider_name == "openai" or self.openai_provider.is_configured():
            ok, msg = self.openai_provider.test_connection(cfg.model_name)
            models = []
            if ok:
                try:
                    models = self.openai_provider.list_models()
                except AIProviderError:
                    models = []
            self.connection_tested.emit(ok, msg, models)
            return ok, msg, models

        # Unconfigured: check if Ollama is available locally as a helpful diagnostic
        ok, msg = self.ollama_provider.test_connection(cfg.ollama_model)
        if ok:
            models = self.ollama_provider.list_models()
            info = f"Cloud API key not set, but local Ollama is ready ({len(models)} model(s))."
            self.connection_tested.emit(True, info, models)
            return True, info, models

        summary = "No Gemini or OpenAI API key configured and local Ollama is not running."
        self.connection_tested.emit(False, summary, [])
        return False, summary, []

    def test_provider_connection_async(self) -> None:
        """Run provider connection test on a background QThread without blocking the UI."""
        if self._conn_thread is not None and self._conn_thread.isRunning():
            return
        thread = QThread(self)
        worker = _ConnectionTestWorker(self)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.completed.connect(thread.quit)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(lambda t=thread: self._clear_conn_refs(t))
        self._conn_thread = thread
        self._conn_worker = worker
        thread.start()

    def _clear_conn_refs(self, finished_thread: QThread) -> None:
        if self._conn_thread is finished_thread:
            self._conn_thread = None
            self._conn_worker = None

    def analyze_intent(self, text: str) -> IntentAnalysis:
        """Classify a user request using IntentDetector."""
        return self.intent_detector.analyze(text)

    def _select_tools_for_request(
        self,
        intent: IntentAnalysis,
        user_text: str,
        messages: list[AIMessage],
    ) -> list[dict[str, Any]]:
        """Send full tool schemas only when desktop/action/search/memory cues exist (~3x faster chat TTFT)."""
        prior_tool_used = any(
            getattr(m, "tool_calls", None) or getattr(m, "role", "") == "tool"
            for m in messages[-4:]
        )
        if intent.requires_tool or prior_tool_used or _ACTION_TOOL_HINT_RE.search(user_text):
            return self.tool_registry.to_openai_tools()
        return []

    def start_request(
        self,
        session_id: str,
        user_text: str,
        message_id: str,
    ) -> IntentAnalysis:
        """Launch a non-blocking streaming AI request on a background QThread."""
        if self._shutting_down:
            raise RuntimeError("AIEngine is shutting down.")
        if self.is_busy and self._thread is not None:
            self.cancel_active_request()
            self._thread.quit()
            if self._thread.isRunning():
                self._retired_threads.append(self._thread)
            self._retired_threads = [t for t in self._retired_threads if t.isRunning()]
            self._thread = None
            self._worker = None

        intent = self.intent_detector.analyze(user_text)
        messages = self.context_manager.build_messages(
            session_id=session_id,
            user_text=user_text,
            intent=intent,
            include_current_user_message=True,
        )

        cfg = self.settings.ai_provider
        if cfg.provider_name == "ollama":
            primary: AIProviderInterface = self.ollama_provider
            fallback: AIProviderInterface | None = None
        elif cfg.provider_name == "openai":
            primary = self.openai_provider
            fallback = self.ollama_provider
        else:
            primary = self.gemini_provider
            fallback = self.ollama_provider

        thread = QThread(self)
        worker = _AIWorker(
            settings=self.settings,
            primary=primary,
            fallback=fallback,
            messages=messages,
            tools_schema=self._select_tools_for_request(intent, user_text, messages),
            tool_registry=self.tool_registry,
            message_id=message_id,
            gemini_provider=self.gemini_provider,
            openai_provider=self.openai_provider,
        )
        worker.moveToThread(thread)

        thread.started.connect(worker.run)
        worker.stream_started.connect(self.stream_started.emit)
        worker.stream_chunk.connect(self.stream_chunk.emit)
        worker.stream_finished.connect(self.stream_finished.emit)
        worker.stream_cancelled.connect(self.stream_cancelled.emit)
        worker.tool_execution_requested.connect(self.tool_execution_requested.emit)
        worker.notice_raised.connect(self.notice_raised.emit)
        worker.failed.connect(self.failed.emit)

        for sig in (worker.stream_finished, worker.stream_cancelled, worker.failed):
            sig.connect(thread.quit)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(lambda t=thread: self._clear_worker_refs(t))

        self._thread = thread
        self._worker = worker
        thread.start()
        return intent

    def submit_tool_result(self, request_id: str, result: ToolExecutionResult) -> None:
        """Deliver an approved/denied tool execution result back to the waiting worker."""
        if self._worker is not None:
            self._worker.submit_tool_result(request_id, result)

    def cancel_active_request(self) -> None:
        """Cancel any active AI streaming request cleanly."""
        if self._worker is not None:
            self._worker.cancel()

    def generate_response(self, prompt: str, history: list[dict[str, Any]]) -> str:
        """Synchronous ReasoningEngineBoundary helper for non-streaming callers."""
        messages = self.context_manager.build_messages(
            session_id="sync",
            user_text=prompt,
            intent=self.intent_detector.analyze(prompt),
            include_current_user_message=True,
        )
        cfg = self.settings.ai_provider
        if cfg.provider_name == "ollama":
            provider: AIProviderInterface = self.ollama_provider
            model = cfg.ollama_model
        elif cfg.provider_name == "openai":
            provider = self.openai_provider
            model = cfg.model_name
        else:
            provider = self.gemini_provider
            model = cfg.gemini_model or DEFAULT_GEMINI_MODEL
        chunks = [
            c.delta_text
            for c in provider.stream_chat(
                messages=messages,
                model=model,
                temperature=cfg.temperature,
                max_tokens=cfg.max_tokens,
                stream=False,
            )
            if c.delta_text
        ]
        return "".join(chunks).strip()

    def _clear_worker_refs(self, finished_thread: QThread | None = None) -> None:
        if finished_thread is not None and finished_thread in self._retired_threads:
            self._retired_threads.remove(finished_thread)
        if finished_thread is None or self._thread is finished_thread:
            self._thread = None
            self._worker = None

    def shutdown(self) -> None:
        """Cancel active AI requests and wait cleanly for worker thread exit."""
        self._shutting_down = True
        self.cancel_active_request()
        for thread in [self._thread, self._conn_thread, *list(self._retired_threads)]:
            if thread is not None and thread.isRunning():
                thread.quit()
                thread.wait(2500)
        self._retired_threads.clear()
