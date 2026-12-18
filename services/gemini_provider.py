"""Google Gemini AI provider implemented using the official google-genai SDK."""

from __future__ import annotations

import os
import threading
from typing import Any, Callable, Iterator

from services.ai_provider import (
    AIAuthenticationError,
    AIMessage,
    AIModelUnavailableError,
    AINetworkError,
    AIProviderError,
    AIProviderInterface,
    AIRateLimitError,
    AIRequestCancelledError,
    AIResponseChunk,
    AIToolCall,
)
from services.logging_service import get_logger
from services.security_service import CredentialStoreInterface

try:
    from google import genai
    from google.genai import errors as genai_errors
    from google.genai import types as genai_types
except ImportError:  # pragma: no cover - handled gracefully if SDK missing
    genai = None  # type: ignore[assignment]
    genai_errors = None  # type: ignore[assignment]
    genai_types = None  # type: ignore[assignment]


DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"
RECOMMENDED_GEMINI_MODELS = (
    "gemini-3.5-flash-lite",
    "gemini-3.5-flash",
    "gemini-3.6-flash",
    "gemini-3.7-flash",
    "gemini-3.8-flash",
    "gemini-2.5-pro",
    "gemini-4-hydrogen",
)


class GeminiProvider(AIProviderInterface):
    """Connects to Google Gemini models via the official google-genai SDK."""

    def __init__(
        self,
        credential_store: CredentialStoreInterface,
        credential_reference: str = "gemini_api_key",
        client_factory: Callable[[str], Any] | None = None,
    ) -> None:
        self._credential_store = credential_store
        self._credential_reference = credential_reference
        self._client_factory = client_factory
        self._logger = get_logger("gemini_provider")

    @property
    def provider_id(self) -> str:
        return "gemini"

    def resolve_api_key(self) -> str | None:
        """Resolve Gemini API key from Windows Credential Manager or environment variables."""
        stored = self._credential_store.get_secret(self._credential_reference)
        if stored and stored.strip():
            return stored.strip()
        for env_name in ("ORBIT_AI_GEMINI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"):
            val = os.environ.get(env_name, "").strip()
            if val:
                return val
        return None

    def key_source_label(self) -> str:
        """Describe non-secret Gemini key status for Settings UI."""
        stored = self._credential_store.get_secret(self._credential_reference)
        if stored and stored.strip():
            return "Stored in Windows Credential Manager"
        for env_name in ("ORBIT_AI_GEMINI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"):
            if os.environ.get(env_name, "").strip():
                return f"Loaded from environment variable ({env_name})"
        return "Not configured"

    def is_configured(self) -> bool:
        return genai is not None and bool(self.resolve_api_key())

    def _build_client(self) -> Any:
        if genai is None and self._client_factory is None:
            raise AIProviderError("The 'google-genai' package is not installed.")
        api_key = self.resolve_api_key()
        if not api_key:
            raise AIAuthenticationError(
                "No Gemini API key configured. Add your key in Settings -> AI Configuration or set GEMINI_API_KEY."
            )
        if self._client_factory is not None:
            return self._client_factory(api_key)
        return genai.Client(api_key=api_key)

    @staticmethod
    def _normalize_model_name(name: str) -> str:
        clean = name.strip()
        if clean.startswith("models/"):
            return clean[7:]
        return clean

    def _map_exception(self, exc: Exception, model: str = "") -> AIProviderError:
        if isinstance(exc, AIProviderError):
            return exc
        if genai_errors is not None and isinstance(exc, genai_errors.APIError):
            code = getattr(exc, "code", None)
            msg = str(getattr(exc, "message", "") or exc)
            lowered = msg.lower()
            if code in {401, 403} or "api key not valid" in lowered or "permission" in lowered:
                return AIAuthenticationError(f"Gemini authentication failed: {msg}")
            if code == 429 or "quota" in lowered or "rate limit" in lowered:
                return AIRateLimitError(f"Gemini rate limit or quota exceeded: {msg}")
            if code == 404 or "not found" in lowered or "no longer available" in lowered:
                return AIModelUnavailableError(f"Gemini model '{model}' unavailable: {msg}")
            if code in {500, 502, 503, 504}:
                return AINetworkError(f"Gemini service temporarily unavailable ({code}): {msg}")
            return AIProviderError(f"Gemini API error ({code}): {msg}")

        msg_str = str(exc)
        lowered = msg_str.lower()
        if any(tok in lowered for tok in ("connect", "timeout", "dns", "network", "ssl", "eof")):
            return AINetworkError(f"Network error contacting Google Gemini: {msg_str}")
        return AIProviderError(f"Gemini request failed: {msg_str}")

    def list_models(self) -> list[str]:
        """Query supported Gemini models from the Gemini API."""
        client = self._build_client()
        try:
            raw_models = list(client.models.list())
        except Exception as exc:
            raise self._map_exception(exc) from exc

        names: list[str] = []
        for item in raw_models:
            raw_name = str(getattr(item, "name", "") or "")
            short = self._normalize_model_name(raw_name)
            lowered = short.lower()
            if not lowered.startswith("gemini"):
                continue
            if "embedding" in lowered or "image" in lowered or "banana" in lowered:
                continue
            names.append(short)
        # Keep deterministic unique order with recommended models first when present
        ordered: list[str] = [m for m in RECOMMENDED_GEMINI_MODELS if m in names]
        for name in names:
            if name not in ordered:
                ordered.append(name)
        return ordered

    def test_connection(self, model: str) -> tuple[bool, str]:
        """Verify Gemini authentication and target model availability."""
        target = self._normalize_model_name(model or DEFAULT_GEMINI_MODEL)
        try:
            models = self.list_models()
            client = self._build_client()
            client.models.generate_content(
                model=target,
                contents="Reply with OK.",
                config=self._build_config(
                    system_instruction=None,
                    temperature=0.0,
                    max_tokens=16,
                    tools=None,
                ),
            )
            return True, f"Google Gemini connected using '{target}' ({len(models)} chat models available)."
        except Exception as exc:
            mapped = self._map_exception(exc, target)
            return False, str(mapped)

    @staticmethod
    def _build_config(
        system_instruction: str | None,
        temperature: float,
        max_tokens: int,
        tools: list[dict[str, Any]] | None,
    ) -> Any:
        if genai_types is None:
            cfg: dict[str, Any] = {
                "temperature": temperature,
                "max_output_tokens": max_tokens,
            }
            if system_instruction:
                cfg["system_instruction"] = system_instruction
            return cfg

        gemini_tools = None
        if tools:
            declarations = []
            for tool in tools:
                fn = tool.get("function") or {}
                if fn.get("name"):
                    declarations.append(
                        genai_types.FunctionDeclaration(
                            name=str(fn["name"]),
                            description=str(fn.get("description", "")),
                            parameters_json_schema=fn.get("parameters") or {"type": "object", "properties": {}},
                        )
                    )
            if declarations:
                gemini_tools = [genai_types.Tool(function_declarations=declarations)]

        return genai_types.GenerateContentConfig(
            system_instruction=system_instruction or None,
            temperature=temperature,
            max_output_tokens=max_tokens,
            tools=gemini_tools,
        )

    @staticmethod
    def _convert_messages(messages: list[AIMessage]) -> tuple[str | None, list[Any]]:
        system_parts: list[str] = []
        contents: list[Any] = []

        for msg in messages:
            if msg.role == "system":
                if msg.content.strip():
                    system_parts.append(msg.content.strip())
                continue

            if genai_types is None:
                role = "model" if msg.role == "assistant" else "user"
                contents.append({"role": role, "parts": [{"text": msg.content}]})
                continue

            if msg.role == "user":
                contents.append(
                    genai_types.Content(
                        role="user",
                        parts=[genai_types.Part.from_text(text=msg.content)],
                    )
                )
            elif msg.role == "assistant":
                parts: list[Any] = []
                if msg.content:
                    parts.append(genai_types.Part.from_text(text=msg.content))
                for tc in msg.tool_calls:
                    parts.append(
                        genai_types.Part.from_function_call(
                            name=tc.name,
                            args=dict(tc.arguments),
                        )
                    )
                if parts:
                    contents.append(genai_types.Content(role="model", parts=parts))
            elif msg.role == "tool":
                contents.append(
                    genai_types.Content(
                        role="user",
                        parts=[
                            genai_types.Part.from_function_response(
                                name=msg.name or "tool",
                                response={"result": msg.content},
                            )
                        ],
                    )
                )

        system_instruction = "\n\n".join(system_parts) if system_parts else None
        return system_instruction, contents

    @staticmethod
    def _extract_response_parts(response: Any) -> tuple[str, tuple[AIToolCall, ...]]:
        text = str(getattr(response, "text", "") or "")
        calls: list[AIToolCall] = []
        raw_calls = getattr(response, "function_calls", None) or []
        for idx, fc in enumerate(raw_calls):
            name = str(getattr(fc, "name", "") or "")
            args = getattr(fc, "args", None) or {}
            if not isinstance(args, dict):
                try:
                    args = dict(args)
                except Exception:
                    args = {}
            if name:
                calls.append(
                    AIToolCall(
                        id=str(getattr(fc, "id", "") or f"gemini_call_{idx}"),
                        name=name,
                        arguments=args,
                    )
                )
        return text, tuple(calls)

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
        if cancel_event is not None and cancel_event.is_set():
            raise AIRequestCancelledError("AI request cancelled.")

        target_model = self._normalize_model_name(model or DEFAULT_GEMINI_MODEL)
        client = self._build_client()
        system_instruction, contents = self._convert_messages(messages)
        config = self._build_config(system_instruction, temperature, max_tokens, tools)

        try:
            if not stream:
                resp = client.models.generate_content(
                    model=target_model,
                    contents=contents,
                    config=config,
                )
                if cancel_event is not None and cancel_event.is_set():
                    raise AIRequestCancelledError("AI request cancelled.")
                text, calls = self._extract_response_parts(resp)
                yield AIResponseChunk(
                    delta_text=text,
                    done=True,
                    tool_calls=calls,
                    finish_reason="stop",
                )
                return

            collected_calls: list[AIToolCall] = []
            stream_iter = client.models.generate_content_stream(
                model=target_model,
                contents=contents,
                config=config,
            )
            try:
                for chunk in stream_iter:
                    if cancel_event is not None and cancel_event.is_set():
                        raise AIRequestCancelledError("AI response cancelled by user.")
                    piece, chunk_calls = self._extract_response_parts(chunk)
                    if chunk_calls:
                        collected_calls.extend(chunk_calls)
                    if piece:
                        yield AIResponseChunk(delta_text=piece, done=False)
            finally:
                close_fn = getattr(stream_iter, "close", None)
                if callable(close_fn):
                    close_fn()

            yield AIResponseChunk(
                delta_text="",
                done=True,
                tool_calls=tuple(collected_calls),
                finish_reason="stop",
            )
        except Exception as exc:
            raise self._map_exception(exc, target_model) from exc
