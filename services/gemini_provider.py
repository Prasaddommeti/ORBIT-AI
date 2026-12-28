"""Google Gemini AI provider implemented using the official google-genai SDK."""

from __future__ import annotations

import os
import threading
import time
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
from services.security_service import CredentialStoreInterface, sanitize_log_message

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
        self._client_lock = threading.RLock()
        self._cached_client: Any = None
        self._cached_api_key: str = ""
        self.last_verified_model: str = ""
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
            self.reset_client_cache()
            raise AIAuthenticationError(
                "No Gemini API key configured. Add your key in Settings -> AI Configuration or set GEMINI_API_KEY."
            )
        with self._client_lock:
            if self._cached_client is not None and self._cached_api_key == api_key:
                return self._cached_client
            if self._client_factory is not None:
                client = self._client_factory(api_key)
            else:
                client = genai.Client(api_key=api_key)
            self._cached_client = client
            self._cached_api_key = api_key
            return client

    def reset_client_cache(self) -> None:
        """Clear cached Gemini SDK client and key cache (e.g. after API key rotation)."""
        with self._client_lock:
            self._cached_client = None
            self._cached_api_key = ""

    def warmup(self, model: str = DEFAULT_GEMINI_MODEL) -> bool:
        """Pre-resolve credentials, SDK client, and :generateContent TLS route off the UI thread."""
        if not self.is_configured():
            return False
        t0 = time.perf_counter()
        target = self._normalize_model_name(model or DEFAULT_GEMINI_MODEL)
        try:
            client = self._build_client()
            if self._client_factory is None:
                client.models.generate_content(
                    model=target,
                    contents=".",
                    config=self._build_config(
                        system_instruction=None,
                        temperature=0.0,
                        max_tokens=1,
                        tools=None,
                        model=target,
                        fast_mode=True,
                    ),
                )
            self._logger.debug("[TIMING] gemini_warmup_ms=%.1f model=%s", (time.perf_counter() - t0) * 1000.0, target)
            return True
        except Exception as exc:
            self._logger.debug("Gemini warmup skipped/failed cleanly: %s", exc)
            return False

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
            msg = sanitize_log_message(str(getattr(exc, "message", "") or exc))
            lowered = msg.lower()
            if "expired" in lowered and "key" in lowered:
                return AIAuthenticationError(
                    "Your Gemini API key has expired. Create a new key at https://aistudio.google.com/app/apikey and save it in Settings."
                )
            if (
                code in {401, 403}
                or "api key not valid" in lowered
                or "api_key_invalid" in lowered
                or "invalid api key" in lowered
                or "permission" in lowered
            ):
                return AIAuthenticationError(
                    f"Gemini API key rejected ({code or 'auth error'}). Please double-check your key at https://aistudio.google.com/app/apikey. Details: {msg}"
                )
            if code == 429 or "quota" in lowered or "rate limit" in lowered:
                return AIRateLimitError(f"Gemini rate limit or quota exceeded: {msg}")
            if code == 404 or "not found" in lowered or "no longer available" in lowered:
                return AIModelUnavailableError(f"Gemini model '{model}' unavailable: {msg}")
            if code in {500, 502, 503, 504}:
                return AINetworkError(f"Gemini service temporarily unavailable ({code}): {msg}")
            if code == 400:
                return AIProviderError(f"Gemini invalid request (400): {msg}")
            return AIProviderError(f"Gemini API error ({code}): {msg}")

        msg_str = sanitize_log_message(str(exc))
        lowered = msg_str.lower()
        if "expired" in lowered and "key" in lowered:
            return AIAuthenticationError(
                "Your Gemini API key has expired. Create a new key at https://aistudio.google.com/app/apikey."
            )
        if any(tok in lowered for tok in ("api_key_invalid", "api key not valid", "invalid api key")):
            return AIAuthenticationError(
                f"Gemini API key is invalid. Please double-check your key at https://aistudio.google.com/app/apikey. Details: {msg_str}"
            )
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

    @staticmethod
    def _pick_fallback_model(target: str, available_models: list[str]) -> str:
        """Choose the best available Gemini chat model if the configured default is unavailable."""
        if not available_models:
            return target
        if target in available_models:
            return target
        for rec in RECOMMENDED_GEMINI_MODELS:
            if rec in available_models:
                return rec
        for name in available_models:
            if "flash" in name.lower():
                return name
        return available_models[0]

    def test_connection(self, model: str) -> tuple[bool, str]:
        """Verify Gemini authentication and target model availability with smart model fallback."""
        target = self._normalize_model_name(model or DEFAULT_GEMINI_MODEL)
        self.last_verified_model = ""
        try:
            models = self.list_models()
        except Exception as exc:
            mapped = self._map_exception(exc, target)
            return False, str(mapped)

        chosen = self._pick_fallback_model(target, models)
        candidates = [chosen]
        for alt in models:
            if alt != chosen and len(candidates) < 2:
                candidates.append(alt)

        client = self._build_client()
        last_err: AIProviderError | None = None
        for candidate in candidates:
            try:
                client.models.generate_content(
                    model=candidate,
                    contents="Reply with OK.",
                    config=self._build_config(
                        system_instruction=None,
                        temperature=0.0,
                        max_tokens=16,
                        tools=None,
                    ),
                )
                self.last_verified_model = candidate
                if candidate != target:
                    return (
                        True,
                        f"Google Gemini connected using available model '{candidate}' "
                        f"('{target}' was unavailable for this key; {len(models)} chat models available).",
                    )
                return True, f"Google Gemini connected using '{candidate}' ({len(models)} chat models available)."
            except Exception as exc:
                mapped = self._map_exception(exc, candidate)
                last_err = mapped
                if not isinstance(mapped, AIModelUnavailableError):
                    return False, str(mapped)
        return False, str(last_err or AIProviderError("Gemini connection test failed."))

    @staticmethod
    def _build_config(
        system_instruction: str | None,
        temperature: float,
        max_tokens: int,
        tools: list[dict[str, Any]] | None,
        model: str = "",
        fast_mode: bool = False,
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

        thinking_cfg = None
        if fast_mode and hasattr(genai_types, "ThinkingConfig"):
            low_model = (model or "").lower()
            try:
                if "gemini-3" in low_model:
                    thinking_cfg = genai_types.ThinkingConfig(thinking_level="MINIMAL")
                elif "gemini-2.5" in low_model and "pro" not in low_model:
                    thinking_cfg = genai_types.ThinkingConfig(thinking_budget=0)
            except Exception:
                thinking_cfg = None

        cfg_kwargs: dict[str, Any] = {
            "system_instruction": system_instruction or None,
            "temperature": temperature,
            "max_output_tokens": max_tokens,
            "tools": gemini_tools,
        }
        if thinking_cfg is not None:
            cfg_kwargs["thinking_config"] = thinking_cfg
        return genai_types.GenerateContentConfig(**cfg_kwargs)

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
                user_parts: list[Any] = [genai_types.Part.from_text(text=msg.content)]
                for img_bytes, mime_type in msg.images:
                    if img_bytes:
                        user_parts.append(
                            genai_types.Part.from_bytes(
                                data=img_bytes,
                                mime_type=mime_type or "image/jpeg",
                            )
                        )
                contents.append(
                    genai_types.Content(
                        role="user",
                        parts=user_parts,
                    )
                )
            elif msg.role == "assistant":
                if msg.provider_payload is not None:
                    if isinstance(msg.provider_payload, genai_types.Content):
                        contents.append(msg.provider_payload)
                        continue
                    raw_parts = getattr(msg.provider_payload, "parts", None)
                    if raw_parts:
                        contents.append(genai_types.Content(role="model", parts=list(raw_parts)))
                        continue
                    if isinstance(msg.provider_payload, (list, tuple)):
                        contents.append(genai_types.Content(role="model", parts=list(msg.provider_payload)))
                        continue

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
                fr_kwargs: dict[str, Any] = {
                    "name": msg.name or "tool",
                    "response": {"result": msg.content},
                }
                # Only forward genuine provider-assigned IDs (skip local fallback synthetic IDs)
                if msg.tool_call_id and not msg.tool_call_id.startswith("gemini_call_"):
                    fr_kwargs["id"] = msg.tool_call_id
                contents.append(
                    genai_types.Content(
                        role="user",
                        parts=[genai_types.Part.from_function_response(**fr_kwargs)],
                    )
                )

        system_instruction = "\n\n".join(system_parts) if system_parts else None
        return system_instruction, contents

    @staticmethod
    def _extract_response_parts(response: Any) -> tuple[str, tuple[AIToolCall, ...], list[Any]]:
        raw_parts: list[Any] = []
        candidates = getattr(response, "candidates", None) or []
        if candidates:
            content = getattr(candidates[0], "content", None)
            cand_parts = getattr(content, "parts", None) or []
            if cand_parts:
                raw_parts.extend(cand_parts)

        if raw_parts:
            text_pieces = [
                str(getattr(part, "text", ""))
                for part in raw_parts
                if getattr(part, "text", None) and not bool(getattr(part, "thought", False))
            ]
            text = "".join(text_pieces)
        else:
            try:
                text = str(getattr(response, "text", "") or "")
            except Exception:
                text = ""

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
                fc_id = getattr(fc, "id", None)
                calls.append(
                    AIToolCall(
                        id=str(fc_id) if fc_id else f"gemini_call_{idx}",
                        name=name,
                        arguments=args,
                    )
                )

        # Fallback: extract function calls directly from preserved candidate parts if response.function_calls omitted
        if not calls and raw_parts:
            for idx, part in enumerate(raw_parts):
                fc = getattr(part, "function_call", None)
                if fc is None:
                    continue
                name = str(getattr(fc, "name", "") or "")
                args = getattr(fc, "args", None) or {}
                if not isinstance(args, dict):
                    try:
                        args = dict(args)
                    except Exception:
                        args = {}
                if name:
                    fc_id = getattr(fc, "id", None)
                    calls.append(
                        AIToolCall(
                            id=str(fc_id) if fc_id else f"gemini_call_{idx}",
                            name=name,
                            arguments=args,
                        )
                    )
        return text, tuple(calls), raw_parts

    @staticmethod
    def _build_provider_payload(raw_parts: list[Any]) -> Any:
        if not raw_parts:
            return None
        if genai_types is not None:
            return genai_types.Content(role="model", parts=list(raw_parts))
        return tuple(raw_parts)

    @staticmethod
    def _should_retry(exc: AIProviderError) -> bool:
        return isinstance(exc, (AINetworkError, AIRateLimitError))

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
        t_req0 = time.perf_counter()
        client = self._build_client()
        system_instruction, contents = self._convert_messages(messages)
        fast_mode = True
        config = self._build_config(
            system_instruction,
            temperature,
            max_tokens,
            tools,
            model=target_model,
            fast_mode=fast_mode,
        )

        max_retries = 2
        backoff_delays = (0.6, 1.2)

        for attempt in range(max_retries + 1):
            emitted_any = False
            t_first_tok: float | None = None
            try:
                if not stream:
                    resp = client.models.generate_content(
                        model=target_model,
                        contents=contents,
                        config=config,
                    )
                    if cancel_event is not None and cancel_event.is_set():
                        raise AIRequestCancelledError("AI request cancelled.")
                    text, calls, raw_parts = self._extract_response_parts(resp)
                    self._logger.info(
                        "[TIMING] gemini_total_ms=%.1f model=%s stream=False",
                        (time.perf_counter() - t_req0) * 1000.0,
                        target_model,
                    )
                    yield AIResponseChunk(
                        delta_text=text,
                        done=True,
                        tool_calls=calls,
                        finish_reason="stop",
                        provider_payload=self._build_provider_payload(raw_parts),
                    )
                    return

                collected_calls: list[AIToolCall] = []
                collected_raw_parts: list[Any] = []
                stream_iter = client.models.generate_content_stream(
                    model=target_model,
                    contents=contents,
                    config=config,
                )
                try:
                    for chunk in stream_iter:
                        if cancel_event is not None and cancel_event.is_set():
                            raise AIRequestCancelledError("AI response cancelled by user.")
                        piece, chunk_calls, chunk_parts = self._extract_response_parts(chunk)
                        if chunk_parts:
                            collected_raw_parts.extend(chunk_parts)
                        if chunk_calls:
                            collected_calls.extend(chunk_calls)
                        if piece:
                            if not emitted_any:
                                t_first_tok = (time.perf_counter() - t_req0) * 1000.0
                            emitted_any = True
                            yield AIResponseChunk(delta_text=piece, done=False)
                finally:
                    close_fn = getattr(stream_iter, "close", None)
                    if callable(close_fn):
                        close_fn()

                self._logger.info(
                    "[TIMING] gemini_first_token_ms=%.1f gemini_total_ms=%.1f model=%s tools=%d",
                    t_first_tok if t_first_tok is not None else -1.0,
                    (time.perf_counter() - t_req0) * 1000.0,
                    target_model,
                    len(tools) if tools else 0,
                )
                yield AIResponseChunk(
                    delta_text="",
                    done=True,
                    tool_calls=tuple(collected_calls),
                    finish_reason="stop",
                    provider_payload=self._build_provider_payload(collected_raw_parts),
                )
                return
            except Exception as exc:
                mapped = self._map_exception(exc, target_model)
                if (
                    fast_mode
                    and not emitted_any
                    and "400" in str(mapped)
                    and "invalid" in str(mapped).lower()
                ):
                    fast_mode = False
                    config = self._build_config(
                        system_instruction,
                        temperature,
                        max_tokens,
                        tools,
                        model=target_model,
                        fast_mode=False,
                    )
                    continue
                if (
                    not emitted_any
                    and attempt < max_retries
                    and self._should_retry(mapped)
                    and (cancel_event is None or not cancel_event.is_set())
                ):
                    delay = backoff_delays[attempt]
                    self._logger.warning(
                        "Transient Gemini error on attempt %d/%d (%s); retrying in %.1fs...",
                        attempt + 1,
                        max_retries + 1,
                        mapped,
                        delay,
                    )
                    if cancel_event is not None:
                        if cancel_event.wait(delay):
                            raise AIRequestCancelledError("AI request cancelled during retry.")
                    else:
                        time.sleep(delay)
                    continue
                raise mapped from exc
