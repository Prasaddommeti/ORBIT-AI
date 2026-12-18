"""OpenAI and OpenAI-compatible HTTP provider with SSE streaming and tool calling."""

from __future__ import annotations

import json
import os
import threading
from typing import Any, Iterator

import requests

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


def _parse_tool_arguments(raw_args: str) -> dict[str, Any]:
    if not raw_args.strip():
        return {}
    try:
        parsed = json.loads(raw_args)
        return parsed if isinstance(parsed, dict) else {}
    except json.JSONDecodeError:
        return {}


class OpenAIProvider(AIProviderInterface):
    """Connects to OpenAI or any OpenAI-compatible Chat Completions endpoint."""

    def __init__(
        self,
        credential_store: CredentialStoreInterface,
        credential_reference: str = "openai_api_key",
        endpoint_url: str = "https://api.openai.com/v1",
        timeout_sec: float = 45.0,
        session: requests.Session | None = None,
    ) -> None:
        self._credential_store = credential_store
        self._credential_reference = credential_reference
        self.endpoint_url = endpoint_url.rstrip("/") or "https://api.openai.com/v1"
        self.timeout_sec = timeout_sec
        self._session = session or requests.Session()
        self._logger = get_logger("openai_provider")

    @property
    def provider_id(self) -> str:
        return "openai"

    def resolve_api_key(self) -> str | None:
        """Resolve API key from Windows Credential Manager or environment variables."""
        stored = self._credential_store.get_secret(self._credential_reference)
        if stored and stored.strip():
            return stored.strip()
        for env_name in ("ORBIT_AI_OPENAI_API_KEY", "OPENAI_API_KEY"):
            val = os.environ.get(env_name, "").strip()
            if val:
                return val
        return None

    def key_source_label(self) -> str:
        """Describe non-secret key presence for the Settings UI."""
        stored = self._credential_store.get_secret(self._credential_reference)
        if stored and stored.strip():
            return "Stored in Windows Credential Manager"
        for env_name in ("ORBIT_AI_OPENAI_API_KEY", "OPENAI_API_KEY"):
            if os.environ.get(env_name, "").strip():
                return f"Loaded from environment variable ({env_name})"
        return "Not configured"

    def is_configured(self) -> bool:
        return bool(self.resolve_api_key())

    def _headers(self) -> dict[str, str]:
        api_key = self.resolve_api_key()
        if not api_key:
            raise AIAuthenticationError(
                "No OpenAI API key configured. Add your key in Settings -> AI Configuration or set OPENAI_API_KEY."
            )
        return {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }

    def _raise_for_status(self, response: requests.Response, model: str) -> None:
        status = response.status_code
        if 200 <= status < 300:
            return
        detail = ""
        try:
            body = response.json()
            detail = str(body.get("error", {}).get("message", "")).strip()
        except Exception:
            detail = response.text[:240].strip()

        if status in {401, 403}:
            raise AIAuthenticationError(
                f"Authentication failed ({status}). Verify your API key in Settings. {detail}".strip()
            )
        if status == 429:
            raise AIRateLimitError(f"Rate limit or quota exceeded (429). {detail}".strip())
        if status == 404:
            raise AIModelUnavailableError(f"Model or endpoint not found for '{model}' (404). {detail}".strip())
        raise AIProviderError(f"Provider returned HTTP {status}: {detail or 'Unexpected error'}")

    def list_models(self) -> list[str]:
        try:
            resp = self._session.get(
                f"{self.endpoint_url}/models",
                headers=self._headers(),
                timeout=min(12.0, self.timeout_sec),
            )
            self._raise_for_status(resp, "")
            data = resp.json().get("data", [])
            ids = sorted(str(item.get("id", "")) for item in data if item.get("id"))
            return ids[:60]
        except AIProviderError:
            raise
        except (requests.Timeout, requests.ConnectionError) as exc:
            raise AINetworkError(f"Cannot reach AI endpoint '{self.endpoint_url}': {exc}") from exc
        except Exception as exc:
            raise AIProviderError(f"Failed to list models: {exc}") from exc

    def test_connection(self, model: str) -> tuple[bool, str]:
        try:
            models = self.list_models()
            if model and models and model not in models:
                return (
                    True,
                    f"Connected to endpoint, but '{model}' was not in the returned model list ({len(models)} models).",
                )
            return True, f"OpenAI-compatible endpoint connected ({len(models)} model(s) listed)."
        except AIProviderError as exc:
            return False, str(exc)

    @staticmethod
    def _serialize_messages(messages: list[AIMessage]) -> list[dict[str, Any]]:
        payload: list[dict[str, Any]] = []
        for msg in messages:
            entry: dict[str, Any] = {"role": msg.role, "content": msg.content}
            if msg.tool_calls:
                entry["tool_calls"] = [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {
                            "name": tc.name,
                            "arguments": json.dumps(tc.arguments),
                        },
                    }
                    for tc in msg.tool_calls
                ]
            if msg.tool_call_id:
                entry["tool_call_id"] = msg.tool_call_id
            if msg.name:
                entry["name"] = msg.name
            payload.append(entry)
        return payload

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

        body: dict[str, Any] = {
            "model": model,
            "messages": self._serialize_messages(messages),
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": stream,
        }
        if tools:
            body["tools"] = tools

        try:
            resp = self._session.post(
                f"{self.endpoint_url}/chat/completions",
                headers=self._headers(),
                json=body,
                stream=stream,
                timeout=self.timeout_sec,
            )
            self._raise_for_status(resp, model)

            if not stream:
                data = resp.json()
                choice = (data.get("choices") or [{}])[0]
                msg = choice.get("message", {})
                raw_calls = msg.get("tool_calls") or []
                tool_calls = tuple(
                    AIToolCall(
                        id=str(tc.get("id", f"call_{i}")),
                        name=str(tc.get("function", {}).get("name", "")),
                        arguments=_parse_tool_arguments(str(tc.get("function", {}).get("arguments", ""))),
                    )
                    for i, tc in enumerate(raw_calls)
                )
                yield AIResponseChunk(
                    delta_text=str(msg.get("content") or ""),
                    done=True,
                    tool_calls=tool_calls,
                    finish_reason=str(choice.get("finish_reason") or "stop"),
                )
                return

            tool_acc: dict[int, dict[str, str]] = {}
            finish_reason = ""
            try:
                for raw_line in resp.iter_lines(decode_unicode=True):
                    if cancel_event is not None and cancel_event.is_set():
                        raise AIRequestCancelledError("AI response cancelled by user.")
                    if not raw_line:
                        continue
                    line = raw_line.strip()
                    if not line.startswith("data:"):
                        continue
                    payload_str = line[5:].strip()
                    if payload_str == "[DONE]":
                        break
                    try:
                        chunk_json = json.loads(payload_str)
                    except json.JSONDecodeError:
                        continue

                    choices = chunk_json.get("choices") or []
                    if not choices:
                        continue
                    choice = choices[0]
                    if choice.get("finish_reason"):
                        finish_reason = str(choice["finish_reason"])
                    delta = choice.get("delta") or {}

                    for tc_delta in delta.get("tool_calls") or []:
                        idx = int(tc_delta.get("index", 0))
                        slot = tool_acc.setdefault(idx, {"id": "", "name": "", "arguments": ""})
                        if tc_delta.get("id"):
                            slot["id"] = str(tc_delta["id"])
                        fn = tc_delta.get("function") or {}
                        if fn.get("name"):
                            slot["name"] += str(fn["name"])
                        if fn.get("arguments"):
                            slot["arguments"] += str(fn["arguments"])

                    text_piece = delta.get("content")
                    if text_piece:
                        yield AIResponseChunk(delta_text=str(text_piece), done=False)
            finally:
                resp.close()

            final_calls = tuple(
                AIToolCall(
                    id=slot["id"] or f"call_{idx}",
                    name=slot["name"],
                    arguments=_parse_tool_arguments(slot["arguments"]),
                )
                for idx, slot in sorted(tool_acc.items())
                if slot["name"]
            )
            yield AIResponseChunk(
                delta_text="",
                done=True,
                tool_calls=final_calls,
                finish_reason=finish_reason or "stop",
            )
        except AIProviderError:
            raise
        except (requests.Timeout, requests.ConnectionError) as exc:
            raise AINetworkError(f"Network error contacting AI provider: {exc}") from exc
        except ValueError as exc:
            raise AIProviderError(f"Invalid JSON response from AI provider: {exc}") from exc
