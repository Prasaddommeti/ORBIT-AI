"""Local Ollama AI provider with model verification and NDJSON streaming."""

from __future__ import annotations

import json
import threading
from typing import Any, Iterator

import requests

from services.ai_provider import (
    AIMessage,
    AIModelUnavailableError,
    AINetworkError,
    AIProviderError,
    AIProviderInterface,
    AIRequestCancelledError,
    AIResponseChunk,
    AIToolCall,
)
from services.logging_service import get_logger


class OllamaProvider(AIProviderInterface):
    """Connects to a locally running Ollama server without downloading models automatically."""

    def __init__(
        self,
        endpoint_url: str = "http://127.0.0.1:11434",
        timeout_sec: float = 60.0,
        session: requests.Session | None = None,
    ) -> None:
        self.endpoint_url = endpoint_url.rstrip("/") or "http://127.0.0.1:11434"
        self.timeout_sec = timeout_sec
        self._session = session or requests.Session()
        self._logger = get_logger("ollama_provider")

    @property
    def provider_id(self) -> str:
        return "ollama"

    def is_configured(self) -> bool:
        try:
            return len(self.list_models()) > 0
        except AIProviderError:
            return False

    def list_models(self) -> list[str]:
        try:
            resp = self._session.get(f"{self.endpoint_url}/api/tags", timeout=3.0)
            if resp.status_code >= 400:
                raise AIProviderError(f"Ollama returned HTTP {resp.status_code}.")
            models = resp.json().get("models") or []
            return [str(m.get("name", "")).strip() for m in models if m.get("name")]
        except AIProviderError:
            raise
        except (requests.Timeout, requests.ConnectionError) as exc:
            raise AINetworkError(
                f"Local Ollama server is not reachable at {self.endpoint_url}."
            ) from exc
        except Exception as exc:
            raise AIProviderError(f"Failed to query Ollama models: {exc}") from exc

    def test_connection(self, model: str) -> tuple[bool, str]:
        try:
            models = self.list_models()
        except AIProviderError as exc:
            return False, str(exc)

        if not models:
            return False, "Ollama is running, but no local models are installed yet."
        if model and model not in models and not any(m.startswith(f"{model}:") for m in models):
            return (
                False,
                f"Ollama is running, but model '{model}' is not installed. Installed: {', '.join(models[:5])}",
            )
        return True, f"Ollama connected ({len(models)} local model(s) installed)."

    @staticmethod
    def _serialize_messages(messages: list[AIMessage]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for msg in messages:
            role = "user" if msg.role == "tool" else msg.role
            content = msg.content
            if msg.role == "tool" and msg.name:
                content = f"[Tool '{msg.name}' result]: {msg.content}"
            out.append({"role": role, "content": content})
        return out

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

        installed = self.list_models()
        if not installed:
            raise AIModelUnavailableError(
                "No local Ollama models are installed. Install one via 'ollama pull llama3.2' first."
            )
        if model and model not in installed and not any(m.startswith(f"{model}:") for m in installed):
            raise AIModelUnavailableError(
                f"Ollama model '{model}' is not installed locally. Available: {', '.join(installed[:5])}"
            )

        body: dict[str, Any] = {
            "model": model,
            "messages": self._serialize_messages(messages),
            "stream": stream,
            "options": {
                "temperature": temperature,
                "num_predict": max_tokens,
            },
        }
        if tools:
            body["tools"] = tools

        try:
            resp = self._session.post(
                f"{self.endpoint_url}/api/chat",
                json=body,
                stream=stream,
                timeout=self.timeout_sec,
            )
            # Some local Ollama models do not support tool schemas; retry cleanly without tools.
            if resp.status_code == 400 and tools:
                resp.close()
                body.pop("tools", None)
                resp = self._session.post(
                    f"{self.endpoint_url}/api/chat",
                    json=body,
                    stream=stream,
                    timeout=self.timeout_sec,
                )

            if resp.status_code == 404:
                raise AIModelUnavailableError(f"Ollama model '{model}' was not found.")
            if resp.status_code >= 400:
                raise AIProviderError(f"Ollama error ({resp.status_code}): {resp.text[:200]}")

            if not stream:
                data = resp.json()
                msg = data.get("message") or {}
                calls = self._extract_tool_calls(msg)
                yield AIResponseChunk(
                    delta_text=str(msg.get("content") or ""),
                    done=True,
                    tool_calls=calls,
                    finish_reason="stop",
                )
                return

            collected_calls: list[AIToolCall] = []
            try:
                for raw_line in resp.iter_lines(decode_unicode=True):
                    if cancel_event is not None and cancel_event.is_set():
                        raise AIRequestCancelledError("AI response cancelled by user.")
                    if not raw_line:
                        continue
                    try:
                        chunk_json = json.loads(raw_line)
                    except json.JSONDecodeError:
                        continue
                    msg = chunk_json.get("message") or {}
                    text_piece = msg.get("content")
                    if msg.get("tool_calls"):
                        collected_calls.extend(self._extract_tool_calls(msg))
                    if text_piece:
                        yield AIResponseChunk(delta_text=str(text_piece), done=False)
                    if chunk_json.get("done"):
                        break
            finally:
                resp.close()

            yield AIResponseChunk(
                delta_text="",
                done=True,
                tool_calls=tuple(collected_calls),
                finish_reason="stop",
            )
        except AIProviderError:
            raise
        except (requests.Timeout, requests.ConnectionError) as exc:
            raise AINetworkError(f"Lost connection to local Ollama server: {exc}") from exc

    @staticmethod
    def _extract_tool_calls(msg: dict[str, Any]) -> tuple[AIToolCall, ...]:
        out: list[AIToolCall] = []
        for idx, tc in enumerate(msg.get("tool_calls") or []):
            fn = tc.get("function") or {}
            args = fn.get("arguments") or {}
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except json.JSONDecodeError:
                    args = {}
            if fn.get("name"):
                out.append(
                    AIToolCall(
                        id=str(tc.get("id") or f"ollama_call_{idx}"),
                        name=str(fn["name"]),
                        arguments=args if isinstance(args, dict) else {},
                    )
                )
        return tuple(out)
