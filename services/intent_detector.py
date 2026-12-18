"""Structured intent detection for ORBIT AI requests."""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum


class IntentType(str, Enum):
    """Canonical request categories for routing reasoning and allow-listed tools."""

    GENERAL_QUESTION = "GENERAL_QUESTION"
    CONVERSATION = "CONVERSATION"
    INFORMATION_REQUEST = "INFORMATION_REQUEST"
    DESKTOP_ACTION = "DESKTOP_ACTION"
    SYSTEM_QUERY = "SYSTEM_QUERY"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True, slots=True)
class IntentAnalysis:
    """Result of IntentDetector.analyze()."""

    intent: IntentType
    confidence: float
    requires_tool: bool
    suggested_tools: tuple[str, ...]
    reason: str


class IntentDetector:
    """Lightweight deterministic classifier guiding AI tool selection and safety."""

    _SYSTEM_PATTERNS = (
        re.compile(r"\b(system info|system health|cpu|ram|memory usage|disk space|uptime|os version)\b", re.I),
    )
    _DESKTOP_PATTERNS = (
        (re.compile(r"\b(open|launch|start)\b.*\b(browser|chrome|edge|website|url)\b", re.I), "open_browser"),
        (re.compile(r"\b(open|show|launch)\b.*\b(explorer|files|folder|directory)\b", re.I), "open_file_explorer"),
        (re.compile(r"\b(take|capture|grab)\b.*\b(screenshot|screen)\b", re.I), "take_screenshot"),
    )
    _MEMORY_PATTERN = re.compile(
        r"\b(remember that|remember my|save that|don't forget|keep in mind)\b",
        re.I,
    )
    _QUESTION_PREFIXES = ("what", "why", "how", "when", "where", "who", "which", "can you", "could you", "explain")
    _GREETING_PATTERN = re.compile(r"^(hi|hello|hey|good morning|good evening|thanks|thank you)\b", re.I)

    def analyze(self, text: str) -> IntentAnalysis:
        """Classify user text into a structured IntentType."""
        cleaned = text.strip()
        if not cleaned:
            return IntentAnalysis(IntentType.UNKNOWN, 0.0, False, (), "Empty input")

        for pattern, tool_name in self._DESKTOP_PATTERNS:
            if pattern.search(cleaned):
                return IntentAnalysis(
                    intent=IntentType.DESKTOP_ACTION,
                    confidence=0.88,
                    requires_tool=True,
                    suggested_tools=(tool_name,),
                    reason=f"Matched safe desktop action '{tool_name}'",
                )

        if any(p.search(cleaned) for p in self._SYSTEM_PATTERNS):
            return IntentAnalysis(
                intent=IntentType.SYSTEM_QUERY,
                confidence=0.86,
                requires_tool=True,
                suggested_tools=("get_system_info",),
                reason="Requested live Windows system telemetry",
            )

        if self._MEMORY_PATTERN.search(cleaned):
            return IntentAnalysis(
                intent=IntentType.INFORMATION_REQUEST,
                confidence=0.82,
                requires_tool=True,
                suggested_tools=("save_memory",),
                reason="User expressed a fact or preference to remember",
            )

        lowered = cleaned.lower()
        if self._GREETING_PATTERN.match(cleaned) and len(cleaned.split()) <= 6:
            return IntentAnalysis(
                intent=IntentType.CONVERSATION,
                confidence=0.9,
                requires_tool=False,
                suggested_tools=(),
                reason="Conversational greeting or acknowledgment",
            )

        if cleaned.endswith("?") or lowered.startswith(self._QUESTION_PREFIXES):
            return IntentAnalysis(
                intent=IntentType.GENERAL_QUESTION,
                confidence=0.8,
                requires_tool=False,
                suggested_tools=(),
                reason="Question or explanation request",
            )

        return IntentAnalysis(
            intent=IntentType.CONVERSATION,
            confidence=0.65,
            requires_tool=False,
            suggested_tools=(),
            reason="General multi-turn conversation",
        )
