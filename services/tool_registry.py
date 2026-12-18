"""Allow-listed tool registry with strict argument validation and permission checks."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable
from urllib.parse import urlparse

from services.logging_service import get_logger
from services.memory_manager import MemoryManager
from services.quick_actions_service import QuickActionsService


@dataclass(frozen=True, slots=True)
class ToolDefinition:
    """Registered safe tool exposed to the AI reasoning engine."""

    name: str
    description: str
    parameters_schema: dict[str, Any]
    requires_confirmation: bool
    handler: Callable[[dict[str, Any]], ToolExecutionResult]


@dataclass(frozen=True, slots=True)
class ToolExecutionResult:
    """Outcome of validating or executing an allow-listed tool."""

    success: bool
    tool_name: str
    output: str
    error: str = ""


class ToolRegistry:
    """Maintains an explicit allow-list of safe Part 4 tools (no arbitrary shell execution)."""

    def __init__(
        self,
        quick_actions: QuickActionsService,
        memory_manager: MemoryManager,
    ) -> None:
        self._quick_actions = quick_actions
        self._memory = memory_manager
        self._logger = get_logger("tool_registry")
        self._tools: dict[str, ToolDefinition] = {}
        self._register_default_tools()

    def _register_default_tools(self) -> None:
        self.register(
            ToolDefinition(
                name="get_system_info",
                description="Inspect live Windows OS, CPU cores, memory, disk usage, and uptime.",
                parameters_schema={"type": "object", "properties": {}, "additionalProperties": False},
                requires_confirmation=False,
                handler=self._handle_system_info,
            )
        )
        self.register(
            ToolDefinition(
                name="open_browser",
                description="Open a web URL in the user's default Windows browser (http/https only).",
                parameters_schema={
                    "type": "object",
                    "properties": {
                        "url": {
                            "type": "string",
                            "description": "Optional http/https URL to open (defaults to https://www.google.com).",
                        }
                    },
                    "additionalProperties": False,
                },
                requires_confirmation=True,
                handler=self._handle_open_browser,
            )
        )
        self.register(
            ToolDefinition(
                name="open_file_explorer",
                description="Open Windows File Explorer at the user's home directory.",
                parameters_schema={"type": "object", "properties": {}, "additionalProperties": False},
                requires_confirmation=True,
                handler=self._handle_open_explorer,
            )
        )
        self.register(
            ToolDefinition(
                name="take_screenshot",
                description="Capture a screenshot of the primary Windows display into ORBIT AI screenshots.",
                parameters_schema={"type": "object", "properties": {}, "additionalProperties": False},
                requires_confirmation=True,
                handler=self._handle_take_screenshot,
            )
        )
        self.register(
            ToolDefinition(
                name="save_memory",
                description="Save a non-sensitive user-approved fact or preference into ORBIT long-term memory.",
                parameters_schema={
                    "type": "object",
                    "properties": {
                        "content": {"type": "string", "description": "Fact or preference to remember."},
                        "category": {
                            "type": "string",
                            "description": "Memory category such as fact, preference, or project.",
                        },
                    },
                    "required": ["content"],
                    "additionalProperties": False,
                },
                requires_confirmation=True,
                handler=self._handle_save_memory,
            )
        )

    def register(self, definition: ToolDefinition) -> None:
        self._tools[definition.name] = definition

    def get(self, name: str) -> ToolDefinition | None:
        return self._tools.get(name)

    def list_tool_names(self) -> list[str]:
        return sorted(self._tools.keys())

    def to_openai_tools(self) -> list[dict[str, Any]]:
        """Return OpenAI-compatible function tool schemas for registered tools."""
        return [
            {
                "type": "function",
                "function": {
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": tool.parameters_schema,
                },
            }
            for tool in self._tools.values()
        ]

    def validate_call(self, name: str, arguments: dict[str, Any]) -> tuple[bool, str]:
        """Validate that a tool is allow-listed and its arguments pass security checks."""
        tool = self._tools.get(name)
        if tool is None:
            return False, f"Tool '{name}' is not in the authorized ORBIT AI allow-list."
        if not isinstance(arguments, dict):
            return False, f"Tool '{name}' arguments must be a dictionary."

        if name == "open_browser":
            url = str(arguments.get("url", "https://www.google.com")).strip() or "https://www.google.com"
            parsed = urlparse(url)
            if parsed.scheme not in {"http", "https"} or not parsed.netloc:
                return False, "open_browser only permits valid http:// or https:// URLs."
        elif name == "save_memory":
            content = str(arguments.get("content", "")).strip()
            if not content:
                return False, "save_memory requires non-empty 'content'."
            if len(content) > 500:
                return False, "save_memory content exceeds 500 characters."
        return True, ""

    def execute_tool(self, name: str, arguments: dict[str, Any]) -> ToolExecutionResult:
        """Validate and execute an authorized tool."""
        valid, err = self.validate_call(name, arguments)
        if not valid:
            self._logger.warning("Blocked invalid tool call '%s': %s", name, err)
            return ToolExecutionResult(False, name, "", err)

        tool = self._tools[name]
        try:
            return tool.handler(arguments)
        except Exception as exc:
            self._logger.error("Tool '%s' failed: %s", name, exc)
            return ToolExecutionResult(False, name, "", str(exc))

    def _handle_system_info(self, _args: dict[str, Any]) -> ToolExecutionResult:
        res = self._quick_actions.get_system_information()
        return ToolExecutionResult(res.success, "get_system_info", res.detail or res.message, "" if res.success else res.message)

    def _handle_open_browser(self, args: dict[str, Any]) -> ToolExecutionResult:
        url = str(args.get("url", "https://www.google.com")).strip() or "https://www.google.com"
        res = self._quick_actions.open_browser(url=url)
        return ToolExecutionResult(res.success, "open_browser", f"{res.message} ({url})", "" if res.success else res.message)

    def _handle_open_explorer(self, _args: dict[str, Any]) -> ToolExecutionResult:
        res = self._quick_actions.open_file_explorer()
        return ToolExecutionResult(res.success, "open_file_explorer", res.message, "" if res.success else res.message)

    def _handle_take_screenshot(self, _args: dict[str, Any]) -> ToolExecutionResult:
        res = self._quick_actions.take_screenshot()
        return ToolExecutionResult(res.success, "take_screenshot", f"{res.message} {res.detail}".strip(), "" if res.success else res.message)

    def _handle_save_memory(self, args: dict[str, Any]) -> ToolExecutionResult:
        content = str(args.get("content", "")).strip()
        category = str(args.get("category", "general")).strip() or "general"
        record = self._memory.save_memory(content=content, category=category)
        return ToolExecutionResult(
            True,
            "save_memory",
            f"Saved memory #{record.id} ([{record.category}] {record.content}).",
        )
