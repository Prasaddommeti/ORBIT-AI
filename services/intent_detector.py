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
        (
            re.compile(
                r"\b(?:whatsapp)\b|\b(?:search\s+for|find|message)\b.+\b(?:on|in)\s+whatsapp\b",
                re.I,
            ),
            "whatsapp_prepare_message",
        ),
        (
            re.compile(
                r"\b(?:open\s+(?:a\s+)?(?:new\s+)?terminal|launch\s+(?:windows\s+)?terminal|open\s+powershell)\b.*\b(?:run|start)\b|\brun\s+(?:the\s+)?[a-z0-9_.-]+\s+project\b",
                re.I,
            ),
            "run_project",
        ),
        (
            re.compile(r"\b(?:open|launch|start)\s+(?:a\s+)?(?:new\s+)?(?:windows\s+)?(?:terminal|powershell)\b", re.I),
            "open_terminal",
        ),
        (
            re.compile(
                r"\b(play|find|search)\b.*\b(on\s+youtube|song|music|track|tutorial|video)\b|\b(open\s+youtube\s+and\s+play)\b|"
                r"\b(pause|resume|next\s+video|previous\s+video|stop\s+playback|volume\s+up|volume\s+down|skip\s+forward|skip\s+backward)\b",
                re.I,
            ),
            "youtube_control",
        ),
        (
            re.compile(r"\b(send|compose|write|draft)\b.*\b(email|mail)\b|\bsend\s+it\b", re.I),
            "prepare_email_draft",
        ),
        (
            re.compile(r"\b(type|enter|write|fill|click|drag|drop|press|compose|send|scroll)\b.*\b(chrome|chatgpt|gmail|notepad|whatsapp|youtube|website|page|box|field|email|message|window)\b|\b(chatgpt|gmail|notepad|whatsapp|youtube)\b.*\b(type|write|enter|send|draft|scroll)\b", re.I),
            "desktop_interact",
        ),
        (
            re.compile(r"\b(open|launch|go to|visit|navigate to)\b.*\b(youtube|gmail|chatgpt|github|google|website|https?://|[a-z0-9-]+\.(?:com|org|net|ai|io))\b", re.I),
            "desktop_interact",
        ),
        (
            re.compile(
                r"\b(?:open|create)\s+(?:a\s+)?new\s+(?:chrome\s+|browser\s+)?(?:tab|window)\b|"
                r"\b(?:refresh|reload)\s+(?:the\s+)?(?:current\s+)?(?:page|tab|browser|chrome)\b|"
                r"\b(?:in\s+(?:a|another)\s+(?:new\s+tab|separate\s+(?:chrome\s+)?window)|"
                r"(?:next|previous|second|third|fourth|fifth|first|last)\s+(?:chrome\s+)?tab|"
                r"close\s+(?:only\s+)?(?:the\s+)?(?:active|current)\s+tab|"
                r"(?:all|list|show|tell\s+me)\s+(?:all\s+)?(?:currently\s+)?open\s+chrome\s+tabs|"
                r"(?:go\s+back\s+to|switch\s+to)\s+.+\btab\b|"
                r"keep\s+(?:the\s+)?current\s+tab\s+open)\b",
                re.I,
            ),
            "browser_tabs",
        ),
        (
            re.compile(
                r"^(?:please\s+)?scroll\s+(?:the\s+)?(?:page|sidebar|window|chatgpt|chrome|antigravity)?\s*(?:up|down|to\s+top|to\s+bottom|top|bottom|page\s+up|page\s+down)\b|"
                r"\bclick\s+(?:the\s+)?recents\b|\bclick\s+.+\bin\s+(?:antigravity|chrome|chatgpt)\b",
                re.I,
            ),
            "desktop_interact",
        ),
        (
            re.compile(
                r"\b(?:which|what)\s+(?:application|app|program|window)\s+is\s+(?:currently\s+)?(?:active|open|in\s+focus)\b|"
                r"\bfocused\s+(?:element|field|input|control)\b|\b(?:inspect|list|show)\s+(?:all\s+)?(?:ui\s+elements|buttons|controls)\b",
                re.I,
            ),
            "ui_inspect",
        ),
        (
            re.compile(
                r"\bpaste\b.*\binto\b|\bpaste\s+(?:clipboard|this\s+prompt|text)\b|\bcopy\s+(?:the\s+)?selected\b|\bcopy\s+from\s+(?:clipboard|element)\b",
                re.I,
            ),
            "clipboard_action",
        ),
        (
            re.compile(
                r"\b(?:press|hit|send)\s+(?:ctrl|control|alt|shift|win|escape|enter|tab|backspace|delete|home|end|page\s*up|page\s*down)\b|"
                r"\bselect\s+all(?:\s+text)?\b|\bsave\s+(?:the\s+)?(?:current\s+)?file\b",
                re.I,
            ),
            "keyboard_action",
        ),
        (
            re.compile(
                r"\b(?:search\s+(?:the\s+web\s+|on\s+google\s+|google\s+)?for|look\s+up|google)\s+.+",
                re.I,
            ),
            "web_search",
        ),
        (
            re.compile(
                r"\b(?:open|launch|start|switch\s+to|activate|focus|bring\s+up)\s+(?:google\s+antigravity|anti[-\s]?gravity|antigravity|google\s+chrome|chrome|microsoft\s+edge|edge|whatsapp|vs\s*code|windows\s+terminal|powershell)\b",
                re.I,
            ),
            "app_control",
        ),
        (
            re.compile(r"\b(open|launch|start)\b.*\b(chrome|google chrome)\b", re.I),
            "open_chrome",
        ),
        (re.compile(r"\b(open|launch|start)\b.*\b(browser|edge|website|url)\b", re.I), "open_browser"),
        (re.compile(r"\b(open|show|launch)\b.*\b(explorer|files|folder|directory)\b", re.I), "open_file_explorer"),
        (re.compile(r"\b(open|launch|start)\b.*\b(vs\s*code|vscode|visual studio code)\b", re.I), "open_vscode"),
        (re.compile(r"\b(take|capture|grab)\b.*\b(screenshot|screen)\b", re.I), "take_screenshot"),
        (re.compile(r"\b(list|show)\b.*\b(installed\s+apps|applications|programs)\b", re.I), "list_installed_apps"),
        (re.compile(r"\b(minimize|maximize|restore|close|switch to|focus)\b.*\bwindow\b|\b(list|show|what)\b.*\bopen windows\b|\bactive window\b", re.I), "manage_window"),
        (re.compile(r"\b(list|show)\b.*\b(files|folder|directory|desktop|documents|downloads)\b", re.I), "list_directory"),
        (re.compile(r"\b(search|find)\b.*\b(file|files|folder|document)\b", re.I), "search_files"),
        (re.compile(r"\b(read|show contents|open)\b.*\b(text file|\.txt|\.md|\.json|\.csv|\.py|\.log)\b", re.I), "read_text_file"),
        (re.compile(r"\b(create|make)\b.*\b(folder|directory)\b", re.I), "create_directory"),
        (re.compile(r"\b(copy)\b.*\b(file|document)\b", re.I), "copy_file"),
        (re.compile(r"\b(move|rename)\b.*\b(file|document)\b", re.I), "move_file"),
        (re.compile(r"^(?:please\s+|can\s+you\s+|could\s+you\s+)?(?:open|launch|start)\s+[a-z0-9]", re.I), "launch_app"),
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

        from services.speech_to_text import is_unclear_or_non_command_speech

        is_unclear, reason = is_unclear_or_non_command_speech(cleaned)
        if is_unclear:
            return IntentAnalysis(
                intent=IntentType.UNKNOWN,
                confidence=0.15,
                requires_tool=False,
                suggested_tools=(),
                reason=reason or "Unclear speech input — ask user to repeat clearly",
            )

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
