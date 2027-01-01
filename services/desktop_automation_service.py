"""Safe Windows UI Automation desktop & browser interaction service for ORBIT AI."""

from __future__ import annotations

import ctypes
import ctypes.wintypes
import json
import os
import re
import sys
import threading
import time
import urllib.request
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Protocol
from urllib.parse import quote, quote_plus, urlparse

from services.automation_state import AutomationState
from services.clipboard_service import ClipboardResult, ClipboardSnapshot, WindowsClipboardService
from services.logging_service import get_logger
from services.quick_actions_service import QuickActionsService
from services.windows_control_service import (
    AppDiscoveryLauncher,
    expand_app_process_hints,
    find_running_processes,
)

try:
    import uiautomation as uia
except ImportError:  # pragma: no cover - handled gracefully if missing
    uia = None  # type: ignore[assignment]


_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

ALLOWED_SHORTCUTS = frozenset(
    {
        "ctrl+l",
        "ctrl+t",
        "ctrl+w",
        "ctrl+a",
        "ctrl+c",
        "ctrl+v",
        "ctrl+x",
        "ctrl+z",
        "ctrl+y",
        "ctrl+s",
        "ctrl+f",
        "ctrl+n",
        "ctrl+r",
        "ctrl+enter",
        "f5",
        "ctrl+shift+t",
        "ctrl+shift+p",
        "tab",
        "shift+tab",
        "shift+n",
        "shift+p",
        "alt+left",
        "alt+right",
        "alt+tab",
        "alt+f4",
        "enter",
        "escape",
        "backspace",
        "delete",
        "home",
        "end",
        "insert",
        "space",
        "f",
        "j",
        "k",
        "l",
        "m",
        "left",
        "up",
        "down",
        "right",
        "pagedown",
        "pageup",
        "win",
        "win+d",
        "win+e",
        "win+v",
        "win+tab",
        "win+up",
        "win+down",
        "win+left",
        "win+right",
        "ctrl+shift+s",
        "ctrl+shift+v",
        "ctrl+o",
        "ctrl+h",
        "ctrl+tab",
        "ctrl+shift+tab",
        "ctrl+1",
        "ctrl+2",
        "ctrl+3",
        "ctrl+4",
        "ctrl+5",
        "ctrl+6",
        "ctrl+7",
        "ctrl+8",
        "ctrl+9",
    }
)

_SHORTCUT_KEY_ALIASES = {
    "control": "ctrl",
    "ctl": "ctrl",
    "windows": "win",
    "super": "win",
    "lwin": "win",
    "esc": "escape",
    "return": "enter",
    "del": "delete",
    "pgup": "pageup",
    "pgdn": "pagedown",
    "page_up": "pageup",
    "page_down": "pagedown",
    "arrowup": "up",
    "arrowdown": "down",
    "arrowleft": "left",
    "arrowright": "right",
}

_ELECTRON_OR_WEB_PROCESSES = frozenset(
    {
        "chrome.exe",
        "msedge.exe",
        "brave.exe",
        "firefox.exe",
        "opera.exe",
        "antigravity.exe",
        "code.exe",
        "obsidian.exe",
        "notion.exe",
        "whatsapp.exe",
    }
)


def normalize_shortcut(shortcut: str) -> str:
    """Normalize human-written shortcut strings (e.g. 'Ctrl Shift P' -> 'ctrl+shift+p')."""
    raw = str(shortcut or "").strip().lower()
    if not raw:
        return ""
    tokens = [t for t in re.split(r"[\s+\-]+", raw) if t]
    mapped = [_SHORTCUT_KEY_ALIASES.get(t, t) for t in tokens]
    modifiers = [m for m in ("ctrl", "alt", "shift", "win") if m in mapped]
    rest = [t for t in mapped if t not in {"ctrl", "alt", "shift", "win"}]
    return "+".join([*modifiers, *rest])

_BROWSER_CHROME_IDS = frozenset({"view_1012", "view_1011", "view_1018", "view_1001", "view_1002", "view_1003"})
_BROWSER_CHROME_NAMES = frozenset(
    {
        "address and search bar",
        "view site information",
        "sign in to chrome?",
        "search tabs",
        "open gemini in chrome",
        "clear input",
    }
)
_COMPOSER_HINT_WORDS = (
    "prompt-textarea",
    "message chatgpt",
    "ask anything",
    "message body",
    "message",
    "prompt",
    "chat",
    "ask",
    "compose",
    "body",
    "reply",
    "comment",
)
_COMPOSER_QUERY_TOKENS = frozenset(
    {"message", "prompt", "chat", "ask", "composer", "input", "textbox", "box", "editor", "textarea", "chatgpt"}
)
_FIELD_QUERY_SYNONYMS: dict[str, tuple[str, ...]] = {
    "mobile": ("mobile", "phone", "tel", "contact", "number", "cell", "10-digit", "10 digit"),
    "phone": ("phone", "mobile", "tel", "contact", "number", "cell"),
    "otp": ("otp", "verification code", "code", "pin"),
    "email": ("email", "e-mail", "mail"),
    "search": ("search", "find", "query", "look up"),
}
_CONNECTION_ERROR_MARKERS = (
    "err_connection_refused",
    "err_connection_reset",
    "err_connection_timed_out",
    "err_name_not_resolved",
    "err_address_unreachable",
    "this site can’t be reached",
    "this site can't be reached",
    "refused to connect",
    "unable to connect",
    "localhost refused to connect",
    "127.0.0.1 refused to connect",
    "server ip address could not be found",
)
_LOGIN_MARKERS = (
    "log in or sign up",
    "use your google account",
    "sign in to continue",
    "continue with google",
    "continue with microsoft",
    "create your account",
    "create an account",
    "enter your password",
    "welcome back",
    "log in",
    "sign in",
)


class ActionStatus(str, Enum):
    """Canonical verification-aware status codes eliminating false success reporting."""

    SUCCESS_VERIFIED = "SUCCESS_VERIFIED"
    ACTION_SENT_NOT_VERIFIED = "ACTION_SENT_NOT_VERIFIED"
    TARGET_NOT_FOUND = "TARGET_NOT_FOUND"
    PERMISSION_DENIED = "PERMISSION_DENIED"
    APPLICATION_NOT_AVAILABLE = "APPLICATION_NOT_AVAILABLE"
    WINDOW_NOT_ACCESSIBLE = "WINDOW_NOT_ACCESSIBLE"
    ELEMENT_NOT_FOUND = "ELEMENT_NOT_FOUND"
    ACTION_FAILED = "ACTION_FAILED"


@dataclass(frozen=True, slots=True)
class TargetDesktopContext:
    """Active external target application/window/tab/element context."""

    app_name: str = ""
    process_name: str = ""
    window_title: str = ""
    window_handle: int = 0
    tab_title: str = ""
    element_name: str = ""
    element_id: str = ""
    updated_at: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "app_name": self.app_name,
            "process_name": self.process_name,
            "window_title": self.window_title,
            "window_handle": self.window_handle,
            "tab_title": self.tab_title,
            "element_name": self.element_name,
            "element_id": self.element_id,
        }


@dataclass(frozen=True, slots=True)
class WindowSummary:
    """Visible top-level Windows application metadata."""

    handle: int
    title: str
    class_name: str = ""
    is_minimized: bool = False
    pid: int = 0
    process_name: str = ""
    is_maximized: bool = False
    width: int = 0
    height: int = 0
    is_tool_window: bool = False
    is_owned: bool = False
    is_cloaked: bool = False


@dataclass(frozen=True, slots=True)
class UIElementInfo:
    """Structured metadata describing an inspected Windows UI Automation element."""

    name: str = ""
    automation_id: str = ""
    control_type: str = ""
    bounding_rect: tuple[int, int, int, int] = (0, 0, 0, 0)
    enabled: bool = True
    visible: bool = True
    focused: bool = False
    patterns: tuple[str, ...] = ()
    parent_name: str = ""
    child_count: int = 0
    is_editable: bool = False
    value: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "automation_id": self.automation_id,
            "control_type": self.control_type,
            "bounding_rect": list(self.bounding_rect),
            "enabled": self.enabled,
            "visible": self.visible,
            "focused": self.focused,
            "patterns": list(self.patterns),
            "parent_name": self.parent_name,
            "child_count": self.child_count,
            "is_editable": self.is_editable,
        }


@dataclass(frozen=True, slots=True)
class ActiveWindowInfo:
    """Detailed active-window and focused-element diagnostic summary."""

    title: str = ""
    process_name: str = ""
    pid: int = 0
    handle: int = 0
    class_name: str = ""
    is_foreground: bool = False
    is_visible: bool = False
    is_minimized: bool = False
    is_maximized: bool = False
    focused_element: UIElementInfo | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "process_name": self.process_name,
            "pid": self.pid,
            "handle": self.handle,
            "class_name": self.class_name,
            "is_foreground": self.is_foreground,
            "is_visible": self.is_visible,
            "is_minimized": self.is_minimized,
            "is_maximized": self.is_maximized,
            "focused_element": self.focused_element.to_dict() if self.focused_element else None,
        }


@dataclass(frozen=True, slots=True)
class DesktopActionResult:
    """Structured result returned by DesktopAutomationService operations."""

    success: bool
    action: str
    message: str
    details: dict[str, Any] = field(default_factory=dict)
    status: str = ""
    automation_state: str = ""

    @property
    def resolved_status(self) -> ActionStatus:
        if self.status:
            try:
                return ActionStatus(self.status)
            except ValueError:
                pass
        raw = str(self.details.get("action_status") or "").strip()
        if raw:
            try:
                return ActionStatus(raw)
            except ValueError:
                pass
        return ActionStatus.SUCCESS_VERIFIED if self.success else ActionStatus.ACTION_FAILED

    @property
    def resolved_automation_state(self) -> AutomationState:
        raw = str(self.automation_state or self.details.get("automation_state") or "").strip().upper()
        if raw in {s.value for s in AutomationState}:
            return AutomationState(raw)
        if self.success and self.resolved_status == ActionStatus.SUCCESS_VERIFIED:
            return AutomationState.SUCCESS
        return AutomationState.FAILED


class DesktopDriverProtocol(Protocol):
    """Testable abstraction over Win32 & Windows UI Automation APIs."""

    def list_windows(self) -> list[WindowSummary]: ...
    def focus_window(self, title_query: str) -> WindowSummary | None: ...
    def get_active_window_title(self) -> str: ...
    def send_unicode_text(self, text: str) -> None: ...
    def send_shortcut(self, shortcut: str) -> None: ...
    def find_and_click(self, window_query: str, control_name: str, control_type: str = "") -> tuple[bool, str]: ...
    def find_and_type(
        self,
        window_query: str,
        text: str,
        control_name: str = "",
        control_type: str = "",
        replace_existing: bool = False,
        press_enter: bool = False,
    ) -> tuple[bool, str]: ...
    def inspect_window_texts(self, window_query: str) -> list[str]: ...


def _safe_attr(obj: Any, attr: str, default: Any = "") -> Any:
    try:
        val = getattr(obj, attr, default)
        return default if val is None else val
    except Exception:
        return default


def _is_browser_window(title: str, class_name: str = "") -> bool:
    low = f"{title} {class_name}".lower()
    return any(
        tok in low
        for tok in ("chrome", "edge", "firefox", "brave", "opera", "chrome_widgetwin", "chatgpt", "gmail", "outlook")
    )


def _detect_login_required(texts: list[str], title: str = "") -> bool:
    combined = "\n".join([title, *texts]).lower()
    return any(marker in combined for marker in _LOGIN_MARKERS)


def _text_matches_readback(expected: str, observed: str) -> bool:
    norm_exp = " ".join(expected.split()).strip().lower()
    norm_obs = " ".join(observed.split()).strip().lower()
    if not norm_exp or not norm_obs:
        return False
    probe = norm_exp[:48] if len(norm_exp) > 48 else norm_exp
    return probe in norm_obs


_YOUTUBE_AD_MARKERS = (
    "sponsored",
    "advertisement",
    "visit advertiser",
    "promoted",
    "paid promotion",
    "ad ·",
    "ad •",
)

_YOUTUBE_NAV_NAMES = frozenset(
    {
        "home",
        "shorts",
        "subscriptions",
        "you",
        "history",
        "sign in",
        "skip navigation",
        "search",
        "create",
        "notifications",
        "youtube home",
        "music",
        "movies",
        "gaming",
        "news",
        "sports",
        "podcasts",
        "courses",
        "live",
        "trending",
        "explore",
        "all",
        "videos",
        "unwatched",
        "watched",
        "recently uploaded",
        "filters",
    }
)


def _clean_youtube_query(raw_query: str) -> str:
    q = " ".join((raw_query or "").split()).strip()
    q = re.sub(r"\s+and\s+play(?:\s+it)?[.!?]*$", "", q, flags=re.I).strip()
    low = q.lower()
    prefixes = (
        "open youtube and play ",
        "open youtube & play ",
        "search for ",
        "search ",
        "find a ",
        "find an ",
        "find ",
        "play the song ",
        "play song ",
        "play music ",
        "play ",
    )
    for pref in prefixes:
        if low.startswith(pref):
            q = q[len(pref) :].strip()
            low = q.lower()
            break
    for suf in (" on youtube", " from youtube", " in youtube"):
        if low.endswith(suf):
            q = q[: -len(suf)].strip()
            low = q.lower()
            break
    return q


def _is_youtube_ad_text(text: str) -> bool:
    low = " ".join((text or "").lower().split())
    if not low:
        return False
    return any(marker in low for marker in _YOUTUBE_AD_MARKERS)


def _detect_browser_connection_error(texts: list[str], title: str = "") -> str:
    """Return a diagnostic message if Chrome shows a network/localhost connection error page."""
    combined = "\n".join([title, *texts]).lower()
    for marker in _CONNECTION_ERROR_MARKERS:
        if marker in combined:
            return f"Browser could not connect to the target URL ({marker})."
    return ""


def _detect_youtube_blocker(texts: list[str], title: str = "") -> tuple[str, str]:
    """Detect genuine YouTube blockers: ('offline' | 'auth_required' | 'unavailable' | '', message)."""
    combined = "\n".join([title, *texts]).lower()
    if any(
        tok in combined
        for tok in (
            "no internet",
            "err_internet_disconnected",
            "you're offline",
            "you are offline",
            "there is no internet connection",
            "connect to the internet",
            "dns_probe_finished",
        )
    ):
        return (
            "offline",
            "YouTube cannot load because Chrome reports no internet connection (offline).",
        )
    if any(
        tok in combined
        for tok in (
            "sign in to confirm you're not a bot",
            "sign in to confirm you are not a bot",
            "confirm you’re not a bot",
            "confirm you're not a bot",
            "sign in to confirm your age",
            "this video may be inappropriate for some users",
            "sign in to continue",
        )
    ):
        return (
            "auth_required",
            "YouTube is asking for Google sign-in or human verification before playing this video.",
        )
    if any(
        tok in combined
        for tok in (
            "video unavailable",
            "this video is unavailable",
            "this video isn't available",
            "private video",
            "video has been removed",
            "the uploader has not made this video available",
        )
    ):
        return (
            "unavailable",
            "The selected YouTube video is unavailable, private, or removed.",
        )
    return ("", "")


def _score_youtube_candidate(title: str, query: str) -> int:
    """Score a UIA HyperlinkControl candidate on YouTube search results; -1 rejects it."""
    clean = " ".join((title or "").split()).strip()
    low = clean.lower()
    if len(clean) < 4 or low in _YOUTUBE_NAV_NAMES:
        return -1
    if _is_youtube_ad_text(low):
        return -1
    # Reject timestamps-only, channel-only badges, or generic footer items
    if re.match(r"^\d+:\d{2}(?::\d{2})?$", low):
        return -1
    if low.startswith(("about press copyright", "terms privacy policy", "how youtube works")):
        return -1

    score = 10
    tokens = [t for t in re.findall(r"[a-z0-9]+", (query or "").lower()) if len(t) >= 2 and t not in {"the", "song", "music", "video", "youtube", "by"}]
    matched = sum(1 for tok in tokens if tok in low)
    if tokens and matched == 0:
        return -1
    score += matched * 25
    if any(bonus in low for bonus in ("official music video", "official video", "official audio", "lyrics", "music video")):
        score += 18
    if "shorts" in low and "shorts" not in (query or "").lower():
        score -= 15
    if len(clean) >= 12:
        score += 5
    return score


def analyze_youtube_player_snapshot(
    title: str,
    buttons: list[str],
    texts: list[str],
) -> dict[str, Any]:
    """Classify YouTube watch/search UI state from inspected UIA buttons and texts."""
    blocker_kind, blocker_msg = _detect_youtube_blocker(texts, title=title)
    btn_lows = [(" ".join(b.split()), " ".join(b.split()).lower()) for b in buttons if b and b.strip()]
    joined_texts = "\n".join([title, *buttons, *texts]).lower()

    skip_btn = ""
    pause_btn = ""
    play_btn = ""
    next_btn = ""
    prev_btn = ""
    volume_slider = ""

    for orig, low in btn_lows:
        if not skip_btn and ("skip ad" in low or low == "skip" or "skip ads" in low):
            skip_btn = orig
        if not pause_btn and (low == "pause" or low.startswith("pause (")):
            pause_btn = orig
        if not play_btn and (low == "play" or low.startswith("play (")):
            play_btn = orig
        if not next_btn and (low == "next" or low.startswith("next (")):
            next_btn = orig
        if not prev_btn and (low == "previous" or low.startswith("previous (")):
            prev_btn = orig
        if not volume_slider and "volume" in low:
            volume_slider = orig

    ad_playing = bool(skip_btn) or "sponsored ·" in joined_texts or "visit advertiser" in joined_texts
    on_watch_page = bool(pause_btn or play_btn or "subscribe" in joined_texts or "share" in joined_texts)
    if blocker_kind:
        status = blocker_kind
    elif ad_playing:
        status = "ad_playing"
    elif pause_btn:
        status = "playing"
    elif play_btn:
        status = "paused"
    elif on_watch_page:
        status = "watch_loaded"
    else:
        status = "loading"

    return {
        "status": status,
        "playing": bool(pause_btn and not ad_playing and not blocker_kind),
        "paused": bool(play_btn and not pause_btn and not ad_playing and not blocker_kind),
        "ad_playing": ad_playing,
        "blocker": blocker_kind,
        "blocker_message": blocker_msg,
        "on_watch_page": on_watch_page,
        "window_title": title,
        "pause_button": pause_btn,
        "play_button": play_btn,
        "next_button": next_btn,
        "prev_button": prev_btn,
        "skip_button": skip_btn,
        "volume_control": volume_slider,
    }


# Win32 SendInput structures for reliable Unicode typing & visible mouse input without clipboard mutation
_INPUT_MOUSE = 0
_INPUT_KEYBOARD = 1
_KEYEVENTF_UNICODE = 0x0004
_KEYEVENTF_KEYUP = 0x0002
_MOUSEEVENTF_MOVE = 0x0001
_MOUSEEVENTF_LEFTDOWN = 0x0002
_MOUSEEVENTF_LEFTUP = 0x0004
_MOUSEEVENTF_RIGHTDOWN = 0x0008
_MOUSEEVENTF_RIGHTUP = 0x0010
_MOUSEEVENTF_WHEEL = 0x0800
_MOUSEEVENTF_VIRTUALDESK = 0x4000
_MOUSEEVENTF_ABSOLUTE = 0x8000

_VK_MAP = {
    "ctrl": 0x11,
    "shift": 0x10,
    "alt": 0x12,
    "win": 0x5B,
    "lwin": 0x5B,
    "rwin": 0x5C,
    "tab": 0x09,
    "enter": 0x0D,
    "escape": 0x1B,
    "space": 0x20,
    "backspace": 0x08,
    "insert": 0x2D,
    "delete": 0x2E,
    "home": 0x24,
    "end": 0x23,
    "pageup": 0x21,
    "pagedown": 0x22,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
    **{chr(code): code for code in range(ord("A"), ord("Z") + 1)},
    **{chr(code).lower(): code for code in range(ord("A"), ord("Z") + 1)},
    **{str(d): 0x30 + d for d in range(10)},
    **{f"f{idx}": 0x70 + (idx - 1) for idx in range(1, 13)},
}

_MODIFIER_VKS = frozenset({0x10, 0x11, 0x12, 0x5B, 0x5C})
_EXTENDED_VKS = frozenset({0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E, 0x5B, 0x5C})
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_KEYEVENTF_EXTENDEDKEY = 0x0001


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", ctypes.wintypes.WORD),
        ("wScan", ctypes.wintypes.WORD),
        ("dwFlags", ctypes.wintypes.DWORD),
        ("time", ctypes.wintypes.DWORD),
        ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
    ]


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", ctypes.c_long),
        ("dy", ctypes.c_long),
        ("mouseData", ctypes.wintypes.DWORD),
        ("dwFlags", ctypes.wintypes.DWORD),
        ("time", ctypes.wintypes.DWORD),
        ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT)]


class _INPUT(ctypes.Structure):
    _fields_ = [("type", ctypes.wintypes.DWORD), ("union", _INPUT_UNION)]


_WIN32_USER32_CACHE: Any = None
_WIN32_KERNEL32_CACHE: Any = None
_WIN32_LOCK = threading.Lock()


def _get_user32() -> Any:
    """Return a Win32 user32 handle with explicit 64-bit-safe argtypes/restype."""
    global _WIN32_USER32_CACHE
    if sys.platform != "win32":
        return ctypes.windll.user32
    with _WIN32_LOCK:
        if _WIN32_USER32_CACHE is not None:
            return _WIN32_USER32_CACHE
        u = ctypes.WinDLL("user32", use_last_error=True)
        u.SendInput.argtypes = [ctypes.wintypes.UINT, ctypes.POINTER(_INPUT), ctypes.c_int]
        u.SendInput.restype = ctypes.wintypes.UINT
        u.MapVirtualKeyW.argtypes = [ctypes.wintypes.UINT, ctypes.wintypes.UINT]
        u.MapVirtualKeyW.restype = ctypes.wintypes.UINT
        u.IsWindow.argtypes = [ctypes.wintypes.HWND]
        u.IsWindow.restype = ctypes.wintypes.BOOL
        u.IsWindowVisible.argtypes = [ctypes.wintypes.HWND]
        u.IsWindowVisible.restype = ctypes.wintypes.BOOL
        u.IsIconic.argtypes = [ctypes.wintypes.HWND]
        u.IsIconic.restype = ctypes.wintypes.BOOL
        u.IsZoomed.argtypes = [ctypes.wintypes.HWND]
        u.IsZoomed.restype = ctypes.wintypes.BOOL
        u.GetForegroundWindow.argtypes = []
        u.GetForegroundWindow.restype = ctypes.wintypes.HWND
        u.SetForegroundWindow.argtypes = [ctypes.wintypes.HWND]
        u.SetForegroundWindow.restype = ctypes.wintypes.BOOL
        u.BringWindowToTop.argtypes = [ctypes.wintypes.HWND]
        u.BringWindowToTop.restype = ctypes.wintypes.BOOL
        u.ShowWindow.argtypes = [ctypes.wintypes.HWND, ctypes.c_int]
        u.ShowWindow.restype = ctypes.wintypes.BOOL
        u.SetWindowPos.argtypes = [
            ctypes.wintypes.HWND,
            ctypes.wintypes.HWND,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.wintypes.UINT,
        ]
        u.SetWindowPos.restype = ctypes.wintypes.BOOL
        u.AllowSetForegroundWindow.argtypes = [ctypes.wintypes.DWORD]
        u.AllowSetForegroundWindow.restype = ctypes.wintypes.BOOL
        u.AttachThreadInput.argtypes = [ctypes.wintypes.DWORD, ctypes.wintypes.DWORD, ctypes.wintypes.BOOL]
        u.AttachThreadInput.restype = ctypes.wintypes.BOOL
        u.SwitchToThisWindow.argtypes = [ctypes.wintypes.HWND, ctypes.wintypes.BOOL]
        u.SwitchToThisWindow.restype = None
        u.GetWindowThreadProcessId.argtypes = [ctypes.wintypes.HWND, ctypes.POINTER(ctypes.wintypes.DWORD)]
        u.GetWindowThreadProcessId.restype = ctypes.wintypes.DWORD
        u.GetWindowTextLengthW.argtypes = [ctypes.wintypes.HWND]
        u.GetWindowTextLengthW.restype = ctypes.c_int
        u.GetWindowTextW.argtypes = [ctypes.wintypes.HWND, ctypes.wintypes.LPWSTR, ctypes.c_int]
        u.GetWindowTextW.restype = ctypes.c_int
        u.GetClassNameW.argtypes = [ctypes.wintypes.HWND, ctypes.wintypes.LPWSTR, ctypes.c_int]
        u.GetClassNameW.restype = ctypes.c_int
        u.GetWindowRect.argtypes = [ctypes.wintypes.HWND, ctypes.POINTER(ctypes.wintypes.RECT)]
        u.GetWindowRect.restype = ctypes.wintypes.BOOL
        u.GetWindow.argtypes = [ctypes.wintypes.HWND, ctypes.wintypes.UINT]
        u.GetWindow.restype = ctypes.wintypes.HWND
        u.GetWindowLongW.argtypes = [ctypes.wintypes.HWND, ctypes.c_int]
        u.GetWindowLongW.restype = ctypes.c_long
        u.GetAncestor.argtypes = [ctypes.wintypes.HWND, ctypes.wintypes.UINT]
        u.GetAncestor.restype = ctypes.wintypes.HWND
        u.WindowFromPoint.argtypes = [ctypes.wintypes.POINT]
        u.WindowFromPoint.restype = ctypes.wintypes.HWND
        u.PostMessageW.argtypes = [
            ctypes.wintypes.HWND,
            ctypes.wintypes.UINT,
            ctypes.wintypes.WPARAM,
            ctypes.wintypes.LPARAM,
        ]
        u.PostMessageW.restype = ctypes.wintypes.BOOL
        u.FindWindowW.argtypes = [ctypes.wintypes.LPCWSTR, ctypes.wintypes.LPCWSTR]
        u.FindWindowW.restype = ctypes.wintypes.HWND
        u.GetSystemMetrics.argtypes = [ctypes.c_int]
        u.GetSystemMetrics.restype = ctypes.c_int
        u.GetCursorPos.argtypes = [ctypes.POINTER(ctypes.wintypes.POINT)]
        u.GetCursorPos.restype = ctypes.wintypes.BOOL
        u.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
        u.SetCursorPos.restype = ctypes.wintypes.BOOL
        _WIN32_USER32_CACHE = u
        return u


def _get_kernel32() -> Any:
    """Return a Win32 kernel32 handle with explicit 64-bit-safe argtypes/restype."""
    global _WIN32_KERNEL32_CACHE
    if sys.platform != "win32":
        return ctypes.windll.kernel32
    with _WIN32_LOCK:
        if _WIN32_KERNEL32_CACHE is not None:
            return _WIN32_KERNEL32_CACHE
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.OpenProcess.argtypes = [ctypes.wintypes.DWORD, ctypes.wintypes.BOOL, ctypes.wintypes.DWORD]
        k.OpenProcess.restype = ctypes.wintypes.HANDLE
        k.QueryFullProcessImageNameW.argtypes = [
            ctypes.wintypes.HANDLE,
            ctypes.wintypes.DWORD,
            ctypes.wintypes.LPWSTR,
            ctypes.POINTER(ctypes.wintypes.DWORD),
        ]
        k.QueryFullProcessImageNameW.restype = ctypes.wintypes.BOOL
        k.CloseHandle.argtypes = [ctypes.wintypes.HANDLE]
        k.CloseHandle.restype = ctypes.wintypes.BOOL
        k.GetCurrentThreadId.argtypes = []
        k.GetCurrentThreadId.restype = ctypes.wintypes.DWORD
        _WIN32_KERNEL32_CACHE = k
        return k


def _dispatch_inputs(inputs: Any, count: int, context: str = "input") -> int:
    """Dispatch Win32 SendInput batch and raise OSError with last error if rejected."""
    user32 = _get_user32()
    sent = int(user32.SendInput(count, inputs, ctypes.sizeof(_INPUT)))
    if sent != count:
        err = ctypes.get_last_error()
        raise OSError(f"SendInput failed during {context} (sent={sent}/{count}, winerr={err}).")
    return sent


class Win32UIADriver:
    """Real Windows UI Automation + Win32 ctypes desktop interaction backend."""

    def __init__(self, clipboard_service: WindowsClipboardService | None = None) -> None:
        self._logger = get_logger("win32_uia_driver")
        self._clipboard = clipboard_service or WindowsClipboardService()
        self._last_focus_diagnostics: dict[str, Any] = {}
        self._input_notifier: Callable[[float], None] | None = None

    def set_input_notifier(self, notifier: Callable[[float], None] | None) -> None:
        """Register callback invoked before ORBIT injects Win32 mouse/keyboard input."""
        self._input_notifier = notifier

    def _notify_programmatic_input(self, duration_ms: float = 280.0) -> None:
        cb = self._input_notifier
        if cb is not None:
            try:
                cb(duration_ms)
            except Exception:
                pass

    @staticmethod
    def _is_window_cloaked(hwnd: int) -> bool:
        try:
            dwmapi = ctypes.windll.dwmapi
            cloaked = ctypes.c_int(0)
            hr = dwmapi.DwmGetWindowAttribute(
                int(hwnd),
                14,  # DWMWA_CLOAKED
                ctypes.byref(cloaked),
                ctypes.sizeof(cloaked),
            )
            return hr == 0 and bool(cloaked.value)
        except Exception:
            return False

    @staticmethod
    def _get_process_name_for_pid(pid: int) -> str:
        if pid <= 0:
            return ""
        kernel32 = _get_kernel32()
        handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return ""
        try:
            buf_len = ctypes.wintypes.DWORD(512)
            buf = ctypes.create_unicode_buffer(512)
            if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(buf_len)):
                full = buf.value.strip()
                if full:
                    return os.path.basename(full)
        except Exception:
            return ""
        finally:
            kernel32.CloseHandle(handle)
        return ""

    def list_windows(self) -> list[WindowSummary]:
        results: list[WindowSummary] = []
        user32 = _get_user32()
        _GW_OWNER = 4
        _GWL_EXSTYLE = -20
        _WS_EX_TOOLWINDOW = 0x00000080

        @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.wintypes.HWND, ctypes.wintypes.LPARAM)
        def _enum_cb(hwnd: int, _lp: int) -> bool:
            if not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value.strip()
            if not title or title == "Program Manager":
                return True
            cls_buf = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(hwnd, cls_buf, 256)
            is_min = bool(user32.IsIconic(hwnd))
            is_max = bool(user32.IsZoomed(hwnd))
            pid_val = ctypes.wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_val))
            pid = int(pid_val.value)
            proc_name = self._get_process_name_for_pid(pid)
            owner = int(user32.GetWindow(hwnd, _GW_OWNER) or 0)
            ex_style = int(user32.GetWindowLongW(hwnd, _GWL_EXSTYLE) or 0)
            is_tool = bool(ex_style & _WS_EX_TOOLWINDOW)
            rect = ctypes.wintypes.RECT()
            width = 0
            height = 0
            if user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                width = max(0, int(rect.right - rect.left))
                height = max(0, int(rect.bottom - rect.top))
            cloaked = self._is_window_cloaked(int(hwnd))
            # Filter tiny Electron/Chromium background/tooltip helper windows
            if not is_min and (width == 0 or height == 0 or (is_tool and width < 140 and height < 90)):
                return True
            if (proc_name or "").lower() in _ELECTRON_OR_WEB_PROCESSES and not is_min and (width < 120 or height < 80):
                return True
            results.append(
                WindowSummary(
                    handle=int(hwnd),
                    title=title,
                    class_name=cls_buf.value,
                    is_minimized=is_min,
                    pid=pid,
                    process_name=proc_name,
                    is_maximized=is_max,
                    width=width,
                    height=height,
                    is_tool_window=is_tool,
                    is_owned=bool(owner),
                    is_cloaked=cloaked,
                )
            )
            return True

        user32.EnumWindows(_enum_cb, 0)
        return results

    def get_active_window_title(self) -> str:
        user32 = _get_user32()
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return ""
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return ""
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        return buf.value.strip()

    def _window_matches_query(self, win: WindowSummary, query: str) -> int:
        """Return match priority (>0 means match; higher is stronger)."""
        q = query.strip().lower()
        if not q:
            return 0
        title_low = win.title.lower()
        proc_low = win.process_name.lower()
        hints = expand_app_process_hints(q)

        # Avoid matching ORBIT AI's own window unless explicitly asked for orbit.
        # Never ignore real browsers/editors merely because a tab or file title mentions "ORBIT AI"!
        is_orbit_own_proc = (win.pid > 0 and win.pid == os.getpid()) or proc_low in {"orbit.exe", "orbit-ai.exe"}
        is_orbit_own_title = (
            not proc_low
            and "orbit ai" in title_low
            and not any(b in title_low for b in ("google chrome", "microsoft edge", "mozilla firefox", "brave", "opera"))
        )
        if "orbit" not in q and (is_orbit_own_proc or is_orbit_own_title):
            return 0

        if title_low == q:
            score = 100
        elif proc_low and (proc_low == q or proc_low == f"{q}.exe" or proc_low in hints):
            score = 92
        elif q in title_low:
            score = 80
        elif any(h and (h in proc_low or h in title_low) for h in hints):
            score = 70
        elif q in {"chatgpt", "gmail", "outlook", "youtube", "whatsapp"} and any(
            b in proc_low or b in title_low for b in ("chrome", "msedge", "firefox", "brave", "whatsapp")
        ):
            score = 60
        else:
            return 0

        if not win.is_owned:
            score += 8
        if not win.is_tool_window:
            score += 6
        if not win.is_cloaked:
            score += 4
        if not win.is_minimized:
            score += 3
        if win.width >= 300 and win.height >= 200:
            score += 6
        return score

    def _resolve_window(self, title_query: str) -> WindowSummary | None:
        query = title_query.strip().lower()
        if not query:
            return None
        windows = self.list_windows()
        scored: list[tuple[int, int, WindowSummary]] = []
        for win in windows:
            score = self._window_matches_query(win, query)
            if score > 0:
                area = int(win.width) * int(win.height)
                scored.append((score, area, win))
        if not scored:
            return None
        scored.sort(key=lambda pair: (pair[0], pair[1]), reverse=True)
        return scored[0][2]

    def verify_foreground(self, query_or_handle: str | int) -> bool:
        """Verify whether the current Windows foreground window matches handle or query."""
        user32 = ctypes.windll.user32
        fg = int(user32.GetForegroundWindow() or 0)
        if not fg:
            return False
        if isinstance(query_or_handle, int):
            if fg == int(query_or_handle):
                return True
            # Accept child/dialog handle belonging to the same process main window if title/process matches
            fg_pid = ctypes.wintypes.DWORD(0)
            target_pid = ctypes.wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(fg, ctypes.byref(fg_pid))
            user32.GetWindowThreadProcessId(int(query_or_handle), ctypes.byref(target_pid))
            if target_pid.value and fg_pid.value == target_pid.value:
                return True
            return False
        q = str(query_or_handle or "").strip().lower()
        if not q:
            return True
        length = user32.GetWindowTextLengthW(fg)
        title = ""
        if length > 0:
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(fg, buf, length + 1)
            title = buf.value.strip()
        pid_val = ctypes.wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(fg, ctypes.byref(pid_val))
        proc_name = self._get_process_name_for_pid(int(pid_val.value))
        fg_win = WindowSummary(
            handle=fg,
            title=title,
            pid=int(pid_val.value),
            process_name=proc_name,
        )
        return self._window_matches_query(fg_win, q) > 0

    def focus_window(self, title_query: str) -> WindowSummary | None:
        target = self._resolve_window(title_query)
        if target is None:
            self._last_focus_diagnostics = {
                "found": False,
                "query": title_query,
                "foreground_verified": False,
                "method": "none",
            }
            return None

        user32 = _get_user32()
        hwnd = int(target.handle)
        if not user32.IsWindow(hwnd):
            self._last_focus_diagnostics = {
                "found": False,
                "query": title_query,
                "handle": hwnd,
                "foreground_verified": False,
                "method": "invalid_hwnd",
            }
            return None

        was_minimized = bool(user32.IsIconic(hwnd))
        method = "already_foreground"
        if was_minimized:
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
            time.sleep(0.06)
            method = "restore_and_foreground"
        else:
            user32.ShowWindow(hwnd, 5)  # SW_SHOW

        try:
            user32.AllowSetForegroundWindow(-1)  # ASFW_ANY
        except Exception:
            pass

        user32.BringWindowToTop(hwnd)
        # SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW = 0x0002 | 0x0001 | 0x0040
        user32.SetWindowPos(hwnd, 0, 0, 0, 0, 0, 0x0043)

        fg = int(user32.GetForegroundWindow() or 0)
        if fg != hwnd:
            method = "SetForegroundWindow"
            user32.SetForegroundWindow(hwnd)
            time.sleep(0.05)

        if int(user32.GetForegroundWindow() or 0) != hwnd:
            method = "AttachThreadInput"
            fg = int(user32.GetForegroundWindow() or 0)
            cur_tid = _get_kernel32().GetCurrentThreadId()
            fg_tid = user32.GetWindowThreadProcessId(fg, None) if fg else 0
            target_tid = user32.GetWindowThreadProcessId(hwnd, None)
            attached_fg = False
            attached_target = False
            try:
                if fg_tid and fg_tid != cur_tid:
                    attached_fg = bool(user32.AttachThreadInput(fg_tid, cur_tid, True))
                if target_tid and target_tid != cur_tid:
                    attached_target = bool(user32.AttachThreadInput(target_tid, cur_tid, True))
                user32.BringWindowToTop(hwnd)
                user32.SetForegroundWindow(hwnd)
            finally:
                if attached_target:
                    user32.AttachThreadInput(target_tid, cur_tid, False)
                if attached_fg:
                    user32.AttachThreadInput(fg_tid, cur_tid, False)
            time.sleep(0.06)

        if int(user32.GetForegroundWindow() or 0) != hwnd:
            # Safe Windows foreground-lock bypass: Alt pulse + SwitchToThisWindow
            method = "SwitchToThisWindow_AltPulse"
            try:
                self._send_vk_event(0x12, is_up=False)
                self._send_vk_event(0x12, is_up=True)
            except Exception:
                pass
            try:
                user32.SwitchToThisWindow(hwnd, True)
            except Exception:
                pass
            user32.BringWindowToTop(hwnd)
            user32.SetForegroundWindow(hwnd)
            time.sleep(0.08)

        fg_after = int(user32.GetForegroundWindow() or 0)
        fg_verified = self.verify_foreground(hwnd)
        self._last_focus_diagnostics = {
            "found": True,
            "query": title_query,
            "handle": hwnd,
            "pid": target.pid,
            "process_name": target.process_name,
            "was_minimized": was_minimized,
            "method": method,
            "fg_hwnd_after": fg_after,
            "foreground_verified": fg_verified,
        }
        if not fg_verified:
            self._logger.debug("focus_window('%s') did not acquire foreground hwnd=%s (fg=%s)", title_query, hwnd, fg_after)
        return target

    def minimize_window(self, title_query: str) -> WindowSummary | None:
        target = self._resolve_window(title_query)
        if target is None:
            return None
        ctypes.windll.user32.ShowWindow(target.handle, 6)  # SW_MINIMIZE
        return target

    def maximize_window(self, title_query: str) -> WindowSummary | None:
        target = self._resolve_window(title_query)
        if target is None:
            return None
        ctypes.windll.user32.ShowWindow(target.handle, 3)  # SW_MAXIMIZE
        return target

    def restore_window(self, title_query: str) -> WindowSummary | None:
        target = self._resolve_window(title_query)
        if target is None:
            return None
        ctypes.windll.user32.ShowWindow(target.handle, 9)  # SW_RESTORE
        return target

    def close_window(self, title_query: str) -> tuple[bool, str]:
        target = self._resolve_window(title_query)
        if target is None:
            return False, f"No visible window matching '{title_query}' found."
        user32 = ctypes.windll.user32
        pid = ctypes.wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(target.handle, ctypes.byref(pid))
        if int(pid.value) == os.getpid():
            return False, "Refused to close ORBIT AI's own window via automation."
        WM_CLOSE = 0x0010
        posted = bool(user32.PostMessageW(target.handle, WM_CLOSE, 0, 0))
        if not posted:
            return False, f"Windows declined closing '{target.title}'."
        return True, f"Sent close request to window '{target.title}'."

    @staticmethod
    def get_screen_bounds() -> tuple[int, int, int, int]:
        """Return Windows virtual screen (left, top, width, height)."""
        user32 = ctypes.windll.user32
        left = int(user32.GetSystemMetrics(76))
        top = int(user32.GetSystemMetrics(77))
        width = int(user32.GetSystemMetrics(78)) or int(user32.GetSystemMetrics(0)) or 1920
        height = int(user32.GetSystemMetrics(79)) or int(user32.GetSystemMetrics(1)) or 1080
        return left, top, max(1, width), max(1, height)

    @staticmethod
    def get_cursor_pos() -> tuple[int, int]:
        pt = ctypes.wintypes.POINT()
        if ctypes.windll.user32.GetCursorPos(ctypes.byref(pt)):
            return int(pt.x), int(pt.y)
        return 0, 0

    def _is_point_on_screen(self, x: int, y: int) -> bool:
        left, top, width, height = self.get_screen_bounds()
        return left <= x < (left + width) and top <= y < (top + height)

    def _get_control_center(self, ctrl: Any) -> tuple[int, int] | None:
        if bool(_safe_attr(ctrl, "IsOffscreen", False)):
            return None
        rect = getattr(ctrl, "BoundingRectangle", None)
        if rect is None:
            return None
        try:
            left = int(getattr(rect, "left"))
            top = int(getattr(rect, "top"))
            right = int(getattr(rect, "right"))
            bottom = int(getattr(rect, "bottom"))
        except Exception:
            return None
        w = right - left
        h = bottom - top
        if w <= 1 or h <= 1:
            return None
        cx = left + (w // 2)
        cy = top + (h // 2)
        return (cx, cy) if self._is_point_on_screen(cx, cy) else None

    @staticmethod
    def _is_point_unobstructed(x: int, y: int, target_hwnd: int) -> bool:
        if not target_hwnd:
            return False
        user32 = ctypes.windll.user32
        hit = user32.WindowFromPoint(ctypes.wintypes.POINT(x, y))
        if not hit:
            return False
        GA_ROOT = 2
        root_hit = user32.GetAncestor(hit, GA_ROOT) or hit
        root_target = user32.GetAncestor(target_hwnd, GA_ROOT) or target_hwnd
        return int(root_hit) == int(root_target)

    def move_mouse_smooth(
        self,
        x: int,
        y: int,
        duration_sec: float = 0.24,
        steps: int = 16,
        cancel_event: threading.Event | None = None,
    ) -> bool:
        """Move the real Windows cursor smoothly toward (x, y) on screen."""
        if not self._is_point_on_screen(x, y):
            raise ValueError(f"Coordinates ({x}, {y}) lie outside active display bounds.")
        user32 = ctypes.windll.user32
        extra = ctypes.c_ulong(0)
        v_left, v_top, v_width, v_height = self.get_screen_bounds()
        sx, sy = self.get_cursor_pos()
        step_count = max(1, int(steps))
        step_delay = max(0.004, float(duration_sec) / step_count)
        move_flags = _MOUSEEVENTF_MOVE | _MOUSEEVENTF_ABSOLUTE | _MOUSEEVENTF_VIRTUALDESK
        for i in range(1, step_count + 1):
            if cancel_event is not None and cancel_event.is_set():
                return False
            t = i / step_count
            eased = 1.0 - ((1.0 - t) * (1.0 - t))
            nx = int(round(sx + (x - sx) * eased))
            ny = int(round(sy + (y - sy) * eased))
            abs_x = max(0, min(65535, int(((nx - v_left) * 65535) / max(1, v_width - 1))))
            abs_y = max(0, min(65535, int(((ny - v_top) * 65535) / max(1, v_height - 1))))
            inp = _INPUT(
                type=_INPUT_MOUSE,
                union=_INPUT_UNION(mi=_MOUSEINPUT(abs_x, abs_y, 0, move_flags, 0, ctypes.pointer(extra))),
            )
            self._notify_programmatic_input(max(180.0, step_delay * 1000.0 + 160.0))
            _dispatch_inputs((_INPUT * 1)(inp), 1, context="mouse move")
            user32.SetCursorPos(nx, ny)
            if cancel_event is not None:
                if cancel_event.wait(step_delay):
                    return False
            else:
                time.sleep(step_delay)
        return not (cancel_event is not None and cancel_event.is_set())

    def mouse_click(
        self,
        x: int,
        y: int,
        button: str = "left",
        double_click: bool = False,
        move_duration: float = 0.22,
        cancel_event: threading.Event | None = None,
    ) -> bool:
        """Visibly move the cursor to (x, y) and dispatch real Win32 mouse click(s)."""
        if not self.move_mouse_smooth(x, y, duration_sec=move_duration, cancel_event=cancel_event):
            return False
        user32 = ctypes.windll.user32
        extra = ctypes.c_ulong(0)
        is_right = str(button or "left").strip().lower() == "right"
        down_flag = _MOUSEEVENTF_RIGHTDOWN if is_right else _MOUSEEVENTF_LEFTDOWN
        up_flag = _MOUSEEVENTF_RIGHTUP if is_right else _MOUSEEVENTF_LEFTUP
        count = 2 if double_click else 1
        for idx in range(count):
            if cancel_event is not None and cancel_event.is_set():
                return False
            down = _INPUT(type=_INPUT_MOUSE, union=_INPUT_UNION(mi=_MOUSEINPUT(0, 0, 0, down_flag, 0, ctypes.pointer(extra))))
            up = _INPUT(type=_INPUT_MOUSE, union=_INPUT_UNION(mi=_MOUSEINPUT(0, 0, 0, up_flag, 0, ctypes.pointer(extra))))
            arr = (_INPUT * 2)(down, up)
            self._notify_programmatic_input(260.0)
            _dispatch_inputs(arr, 2, context=f"mouse {button} click")
            if count > 1 and idx == 0:
                time.sleep(0.06)
        time.sleep(0.06)
        return True

    def drag_and_drop(
        self,
        start_x: int,
        start_y: int,
        end_x: int,
        end_y: int,
        duration_sec: float = 0.42,
        cancel_event: threading.Event | None = None,
    ) -> bool:
        """Visibly move to start, hold left mouse button, drag to end, and release safely."""
        if not self._is_point_on_screen(start_x, start_y) or not self._is_point_on_screen(end_x, end_y):
            raise ValueError("Drag-and-drop coordinates lie outside active display bounds.")
        if not self.move_mouse_smooth(start_x, start_y, duration_sec=0.22, cancel_event=cancel_event):
            return False

        user32 = ctypes.windll.user32
        extra = ctypes.c_ulong(0)
        down = _INPUT(type=_INPUT_MOUSE, union=_INPUT_UNION(mi=_MOUSEINPUT(0, 0, 0, _MOUSEEVENTF_LEFTDOWN, 0, ctypes.pointer(extra))))
        up = _INPUT(type=_INPUT_MOUSE, union=_INPUT_UNION(mi=_MOUSEINPUT(0, 0, 0, _MOUSEEVENTF_LEFTUP, 0, ctypes.pointer(extra))))
        self._notify_programmatic_input(max(350.0, duration_sec * 1000.0 + 250.0))
        _dispatch_inputs((_INPUT * 1)(down), 1, context="drag start")
        try:
            time.sleep(0.06)
            completed = self.move_mouse_smooth(
                end_x,
                end_y,
                duration_sec=duration_sec,
                steps=22,
                cancel_event=cancel_event,
            )
            time.sleep(0.05)
            return completed
        finally:
            try:
                _dispatch_inputs((_INPUT * 1)(up), 1, context="drag release")
            except OSError:
                pass

    def find_taskbar_or_desktop_target(self, app_label: str) -> tuple[int, int, str] | None:
        """Locate an unobstructed visible Taskbar or Desktop UI target for app_label."""
        if uia is None:
            return None
        q = app_label.strip().lower()
        if not q:
            return None
        try:
            user32 = ctypes.windll.user32
            with uia.UIAutomationInitializerInThread():
                for cls_name, source_label in (("Shell_TrayWnd", "taskbar"), ("Progman", "desktop")):
                    hwnd = int(user32.FindWindowW(cls_name, None) or 0)
                    if not hwnd or not user32.IsWindowVisible(hwnd):
                        continue
                    root = uia.ControlFromHandle(hwnd)
                    if root is None:
                        continue
                    ctrl = self._find_matching_control(root, control_name=q, exclude_browser_chrome=False)
                    if ctrl is None:
                        continue
                    center = self._get_control_center(ctrl)
                    if center is None:
                        continue
                    if self._is_point_unobstructed(center[0], center[1], hwnd):
                        name = str(_safe_attr(ctrl, "Name", app_label)).strip() or app_label
                        return center[0], center[1], f"{source_label} icon '{name}'"
        except Exception:
            return None
        return None

    def find_control_center(self, window_query: str, control_name: str, control_type: str = "") -> tuple[int, int, str] | None:
        """Resolve on-screen center coordinates for a UIA control inside window_query."""
        if uia is None:
            return None
        try:
            with uia.UIAutomationInitializerInThread():
                win = self.focus_window(window_query)
                if win is None:
                    return None
                win_ctrl = uia.ControlFromHandle(win.handle)
                if win_ctrl is None:
                    return None
                is_browser = _is_browser_window(win.title, win.class_name)
                web_root = self._find_web_document_root(win_ctrl) if is_browser else None
                search_root = web_root if web_root is not None else win_ctrl
                target = self._find_matching_control(
                    search_root,
                    control_name=control_name,
                    control_type=control_type,
                    exclude_browser_chrome=False,
                )
                if target is None and search_root is not win_ctrl:
                    target = self._find_matching_control(
                        win_ctrl,
                        control_name=control_name,
                        control_type=control_type,
                        exclude_browser_chrome=False,
                    )
                if target is None:
                    return None
                center = self._get_control_center(target)
                if center is None:
                    return None
                desc = str(_safe_attr(target, "Name", control_name)).strip() or control_name
                return center[0], center[1], desc
        except Exception:
            return None

    def send_unicode_text(self, text: str) -> None:
        if not text:
            return
        normalized = text.replace("\r\n", "\n").replace("\r", "\n")
        extra = ctypes.c_ulong(0)
        for ch in normalized:
            if ch == "\n":
                self.send_shortcut("enter")
                continue
            if ch == "\t":
                self.send_shortcut("tab")
                continue
            # Encode to UTF-16LE so astral Unicode characters (emoji, etc.) emit valid surrogate pairs
            encoded = ch.encode("utf-16-le")
            for idx in range(0, len(encoded), 2):
                code = int.from_bytes(encoded[idx : idx + 2], "little")
                down = _INPUT(
                    type=_INPUT_KEYBOARD,
                    union=_INPUT_UNION(ki=_KEYBDINPUT(0, code, _KEYEVENTF_UNICODE, 0, ctypes.pointer(extra))),
                )
                up = _INPUT(
                    type=_INPUT_KEYBOARD,
                    union=_INPUT_UNION(
                        ki=_KEYBDINPUT(0, code, _KEYEVENTF_UNICODE | _KEYEVENTF_KEYUP, 0, ctypes.pointer(extra))
                    ),
                )
                arr = (_INPUT * 2)(down, up)
                self._notify_programmatic_input(220.0)
                _dispatch_inputs(arr, 2, context=f"unicode typing '{ch}'")
            time.sleep(0.005)

    @staticmethod
    def _send_vk_event(vk: int, *, is_up: bool = False) -> None:
        user32 = _get_user32()
        extra = ctypes.c_ulong(0)
        scan = int(user32.MapVirtualKeyW(int(vk), 0)) if sys.platform == "win32" else 0
        flags = _KEYEVENTF_EXTENDEDKEY if vk in _EXTENDED_VKS else 0
        if is_up:
            flags |= _KEYEVENTF_KEYUP
        inp = _INPUT(
            type=_INPUT_KEYBOARD,
            union=_INPUT_UNION(ki=_KEYBDINPUT(int(vk), scan, flags, 0, ctypes.pointer(extra))),
        )
        _dispatch_inputs((_INPUT * 1)(inp), 1, context=f"virtual key 0x{vk:02X}")

    def send_shortcut(
        self,
        shortcut: str,
        *,
        target_window: str = "",
        hold_delay_s: float = 0.025,
        settle_delay_s: float = 0.06,
    ) -> None:
        normalized = normalize_shortcut(shortcut)
        parts = [p for p in normalized.split("+") if p]
        vks = [_VK_MAP[p] for p in parts if p in _VK_MAP]
        if not vks or len(vks) != len(parts):
            raise ValueError(f"Unsupported keyboard shortcut: {shortcut}")

        if target_window:
            win = self.focus_window(target_window)
            if win is None:
                raise RuntimeError(f"Target window '{target_window}' was not found before shortcut '{shortcut}'.")
            if not self.verify_foreground(win.handle):
                self._logger.warning("Target window '%s' was not confirmed as foreground before '%s'.", win.title, shortcut)

        modifiers = [vk for vk in vks if vk in _MODIFIER_VKS]
        keys = [vk for vk in vks if vk not in _MODIFIER_VKS]
        if not keys and len(modifiers) == 1:
            # Bare Windows key press (e.g. "win")
            keys = modifiers
            modifiers = []

        pressed_vks: list[int] = []
        hold = max(0.005, float(hold_delay_s))
        settle = max(0.01, float(settle_delay_s))
        try:
            for mod_vk in modifiers:
                self._send_vk_event(mod_vk, is_up=False)
                pressed_vks.append(mod_vk)
                time.sleep(0.012)

            for key_vk in keys:
                self._send_vk_event(key_vk, is_up=False)
                pressed_vks.append(key_vk)
                time.sleep(hold)
                self._send_vk_event(key_vk, is_up=True)
                pressed_vks.remove(key_vk)
                time.sleep(0.01)
        finally:
            # Guarantee every held modifier/key is released even on error or interruption
            for pending_vk in reversed(pressed_vks):
                try:
                    self._send_vk_event(pending_vk, is_up=True)
                except Exception:
                    pass
        time.sleep(settle)

    def press_key(
        self,
        key: str,
        *,
        target_window: str = "",
        hold_delay_s: float = 0.025,
    ) -> None:
        self.send_shortcut(key, target_window=target_window, hold_delay_s=hold_delay_s)

    @staticmethod
    def _iter_controls(root: Any, max_depth: int = 20, max_nodes: int = 1200) -> list[Any]:
        """Bounded breadth-first traversal resilient to Chromium COM errors."""
        found: list[Any] = []
        queue: list[tuple[Any, int]] = [(root, 0)]
        while queue and len(found) < max_nodes:
            node, depth = queue.pop(0)
            found.append(node)
            if depth >= max_depth:
                continue
            try:
                child = node.GetFirstChildControl()
                while child is not None and len(found) + len(queue) < max_nodes:
                    queue.append((child, depth + 1))
                    child = child.GetNextSiblingControl()
            except Exception:
                continue
        return found

    def _find_web_document_root(self, win_ctrl: Any) -> Any | None:
        """Locate the active Chromium/browser RootWebArea DocumentControl, isolating web DOM from Chrome UI."""
        fallback_doc: Any | None = None
        for node in self._iter_controls(win_ctrl, max_depth=8, max_nodes=320):
            ctype = str(_safe_attr(node, "ControlTypeName", "")).strip()
            if ctype != "DocumentControl":
                continue
            aid = str(_safe_attr(node, "AutomationId", "")).strip()
            if aid == "RootWebArea":
                return node
            name = str(_safe_attr(node, "Name", "")).strip()
            if name and fallback_doc is None:
                fallback_doc = node
        return fallback_doc

    @staticmethod
    def _is_browser_chrome_control(ctrl: Any) -> bool:
        aid = str(_safe_attr(ctrl, "AutomationId", "")).strip().lower()
        name = str(_safe_attr(ctrl, "Name", "")).strip().lower()
        if aid in _BROWSER_CHROME_IDS or aid.startswith("view_"):
            return True
        if name in _BROWSER_CHROME_NAMES:
            return True
        return False

    def _read_control_text(self, ctrl: Any) -> str:
        """Read current text from ValuePattern, TextPattern, or child TextControls."""
        chunks: list[str] = []
        try:
            vp = ctrl.GetValuePattern()
            if vp is not None and vp.Value:
                val = str(vp.Value).strip()
                if val:
                    chunks.append(val)
        except Exception:
            pass
        try:
            tp = ctrl.GetTextPattern()
            if tp is not None:
                doc_text = str(tp.DocumentRange.GetText(4000) or "").strip()
                if doc_text and doc_text not in chunks:
                    chunks.append(doc_text)
        except Exception:
            pass
        if not chunks:
            parent_name = str(_safe_attr(ctrl, "Name", "")).strip()
            for child in self._iter_controls(ctrl, max_depth=5, max_nodes=35):
                if child is ctrl:
                    continue
                ctype = str(_safe_attr(child, "ControlTypeName", "")).strip()
                if ctype in {"TextControl", "GroupControl"}:
                    cname = str(_safe_attr(child, "Name", "")).strip()
                    if cname and cname != parent_name and cname not in chunks:
                        chunks.append(cname)
        return " ".join(chunks).strip()

    def _collect_texts(self, root: Any, max_depth: int = 16, max_nodes: int = 800) -> list[str]:
        texts: list[str] = []
        root_name = str(_safe_attr(root, "Name", "")).strip()
        if root_name:
            texts.append(root_name)
        for ctrl in self._iter_controls(root, max_depth=max_depth, max_nodes=max_nodes):
            name = str(_safe_attr(ctrl, "Name", "")).strip()
            if name and name not in texts:
                texts.append(name)
            try:
                vp = ctrl.GetValuePattern()
                if vp is not None and vp.Value:
                    val = str(vp.Value).strip()
                    if val and val not in texts:
                        texts.append(val)
            except Exception:
                pass
            try:
                tp = ctrl.GetTextPattern()
                if tp is not None:
                    doc_text = str(tp.DocumentRange.GetText(2000) or "").strip()
                    if doc_text and doc_text not in texts:
                        texts.append(doc_text)
            except Exception:
                pass
        return texts

    def _find_matching_control(
        self,
        root: Any,
        control_name: str = "",
        control_type: str = "",
        exclude_browser_chrome: bool = False,
    ) -> Any | None:
        name_q = control_name.strip().lower()
        type_q = control_type.strip().lower()
        candidates = self._iter_controls(root, max_depth=24, max_nodes=1600)
        best: Any | None = None
        best_score = -1
        for ctrl in candidates:
            if exclude_browser_chrome and self._is_browser_chrome_control(ctrl):
                continue
            c_name = str(_safe_attr(ctrl, "Name", "")).strip().lower()
            c_aid = str(_safe_attr(ctrl, "AutomationId", "")).strip().lower()
            c_help = str(_safe_attr(ctrl, "HelpText", "")).strip().lower()
            c_type = str(_safe_attr(ctrl, "ControlTypeName", "")).strip().lower()
            if type_q and type_q not in c_type:
                continue
            if not bool(_safe_attr(ctrl, "IsEnabled", True)):
                continue
            if bool(_safe_attr(ctrl, "IsOffscreen", False)):
                continue

            score = 0
            combined = f"{c_name} {c_aid} {c_help}".strip()
            if name_q:
                if name_q == c_name or name_q == c_aid:
                    score = 100
                elif name_q in combined:
                    score = 70
                else:
                    words = [w for w in re.split(r"[^a-z0-9]+", name_q) if len(w) > 1]
                    if words and all(w in combined for w in words):
                        score = 55
                if score == 0:
                    continue
            else:
                score = 20

            if any(t in c_type for t in ("button", "hyperlink", "menuitem", "tabitem", "listitem", "treeitem", "edit")):
                score += 15
            elif "textcontrol" in c_type:
                score += 5
            if score >= 115:
                return ctrl
            if score > best_score:
                best_score = score
                best = ctrl
        return best

    def _find_best_editable_control(
        self,
        search_root: Any,
        control_name: str = "",
        control_type: str = "",
        exclude_browser_chrome: bool = False,
    ) -> Any | None:
        name_q = control_name.strip().lower()
        type_q = control_type.strip().lower()
        query_words = {w for w in re.split(r"[^a-z0-9]+", name_q) if w}
        generic_composer_query = not name_q or bool(query_words & _COMPOSER_QUERY_TOKENS)

        best_score = -1
        best_ctrl: Any | None = None

        for ctrl in self._iter_controls(search_root, max_depth=24, max_nodes=1400):
            if exclude_browser_chrome and self._is_browser_chrome_control(ctrl):
                continue
            c_type = str(_safe_attr(ctrl, "ControlTypeName", "")).strip()
            c_type_low = c_type.lower()
            c_aid = str(_safe_attr(ctrl, "AutomationId", "")).strip()
            c_aid_low = c_aid.lower()
            c_name = str(_safe_attr(ctrl, "Name", "")).strip()
            c_name_low = c_name.lower()
            c_help_low = str(_safe_attr(ctrl, "HelpText", "")).strip().lower()
            c_combined = f"{c_name_low} {c_aid_low} {c_help_low}".strip()

            # Do not mistake the outer page RootWebArea container itself for an input field
            if c_aid == "RootWebArea":
                continue

            if type_q:
                if type_q not in c_type_low:
                    continue
            elif c_type not in {"EditControl", "DocumentControl", "ComboBoxControl"}:
                continue

            if not bool(_safe_attr(ctrl, "IsEnabled", True)):
                continue
            if bool(_safe_attr(ctrl, "IsOffscreen", False)):
                continue

            try:
                vp = ctrl.GetValuePattern()
                if vp is not None and bool(vp.IsReadOnly):
                    continue
            except Exception:
                pass

            score = 0
            if name_q:
                if name_q == c_name_low or name_q == c_aid_low:
                    score += 120
                elif name_q in c_combined:
                    score += 75
                elif generic_composer_query and any(
                    hint in c_aid_low or hint in c_name_low for hint in _COMPOSER_HINT_WORDS
                ):
                    score += 55
                else:
                    # Synonym-aware match (e.g. "customer login mobile number" -> "Phone" / "Enter mobile")
                    expanded: set[str] = set()
                    for tok in query_words:
                        expanded.add(tok)
                        expanded.update(_FIELD_QUERY_SYNONYMS.get(tok, ()))
                    if expanded and any(syn in c_combined for syn in expanded if len(syn) >= 3):
                        score += 65
                    else:
                        continue
            else:
                if any(hint in c_aid_low or hint in c_name_low for hint in _COMPOSER_HINT_WORDS):
                    score += 65
                elif c_type in {"EditControl", "DocumentControl"}:
                    score += 20

            if c_type == "EditControl":
                score += 12
            elif c_type == "DocumentControl":
                score += 8

            if bool(_safe_attr(ctrl, "IsKeyboardFocusable", False)):
                score += 15

            try:
                rect = ctrl.BoundingRectangle
                if rect and rect.width() >= 160 and rect.height() >= 28:
                    score += 22
            except Exception:
                pass

            if score > best_score:
                best_score = score
                best_ctrl = ctrl

        return best_ctrl

    def find_and_click(
        self,
        window_query: str,
        control_name: str,
        control_type: str = "",
        button: str = "left",
        double_click: bool = False,
        cancel_event: threading.Event | None = None,
    ) -> tuple[bool, str]:
        if uia is None:
            return False, "Windows UI Automation package ('uiautomation') is not available."
        try:
            with uia.UIAutomationInitializerInThread():
                win = self.focus_window(window_query)
                if win is None:
                    return False, f"No visible window matching '{window_query}' was found."
                win_ctrl = uia.ControlFromHandle(win.handle)
                if win_ctrl is None:
                    return False, f"Could not inspect UI Automation handle for '{win.title}'."

                is_browser = _is_browser_window(win.title, win.class_name)
                web_root = self._find_web_document_root(win_ctrl) if is_browser else None
                search_root = web_root if web_root is not None else win_ctrl
                is_youtube_home_req = control_name.strip().lower() in {"youtube home", "yt home"} or (
                    control_name.strip().lower() == "home" and "youtube" in win.title.lower()
                )

                target = self._find_matching_control(
                    search_root,
                    control_name=control_name,
                    control_type=control_type,
                    exclude_browser_chrome=is_browser,
                )
                if target is None and is_youtube_home_req and search_root is not None:
                    # Try common accessible YouTube header/sidebar Home labels inside webpage only (never Chrome toolbar)
                    for yt_home_label in ("YouTube Home", "Home"):
                        target = self._find_matching_control(
                            search_root,
                            control_name=yt_home_label,
                            control_type="",
                            exclude_browser_chrome=True,
                        )
                        if target is not None:
                            break
                if target is None and search_root is not win_ctrl and not is_youtube_home_req:
                    target = self._find_matching_control(
                        win_ctrl,
                        control_name=control_name,
                        control_type=control_type,
                        exclude_browser_chrome=False,
                    )
                if target is None:
                    return False, f"Control '{control_name}' not found inside '{win.title}'."
                target_pid = int(_safe_attr(target, "ProcessId", 0) or 0)
                if win.pid > 0 and target_pid > 0 and target_pid != win.pid:
                    # Chromium renderer sub-processes share Chrome tree; verify ancestor or non-ORBIT pid
                    if target_pid == os.getpid() and "orbit" not in window_query.lower():
                        return False, f"Refused click: located control belonged to ORBIT AI (PID {target_pid}) rather than '{win.title}'."
                label = str(_safe_attr(target, "Name", control_name)) or control_name
                center = self._get_control_center(target)
                if center is not None:
                    if not self.mouse_click(
                        center[0],
                        center[1],
                        button=button,
                        double_click=double_click,
                        cancel_event=cancel_event,
                    ):
                        return False, f"Cancelled click on '{label}'."
                    return True, f"Moved cursor and clicked '{label}' at ({center[0]}, {center[1]})."
                try:
                    inv = target.GetInvokePattern()
                    if inv is not None:
                        inv.Invoke()
                        return True, f"Invoked control '{label}'."
                except Exception:
                    pass
                target.Click()
                return True, f"Clicked control '{label}'."
        except Exception as exc:
            return False, f"UI click failed: {exc}"

    def find_and_type_detailed(
        self,
        window_query: str,
        text: str,
        control_name: str = "",
        control_type: str = "",
        replace_existing: bool = False,
        press_enter: bool = False,
    ) -> dict[str, Any]:
        """Locate an editable control, enter text safely, and verify entered content by UIA readback."""
        if uia is None:
            return {
                "success": False,
                "browser_opened": False,
                "website_loaded": False,
                "login_required": False,
                "input_located": False,
                "text_entered": False,
                "text_verified": False,
                "sent": False,
                "message": "Windows UI Automation package ('uiautomation') is not available.",
            }

        try:
            with uia.UIAutomationInitializerInThread():
                win = self.focus_window(window_query)
                if win is None:
                    return {
                        "success": False,
                        "browser_opened": False,
                        "website_loaded": False,
                        "login_required": False,
                        "input_located": False,
                        "text_entered": False,
                        "text_verified": False,
                        "sent": False,
                        "message": f"No visible window matching '{window_query}' was found.",
                    }

                is_browser = _is_browser_window(win.title, win.class_name)
                low_title = win.title.lower()
                website_loaded = (not is_browser) or (
                    "untitled" not in low_title and "new tab" not in low_title and low_title != "google chrome"
                )

                win_ctrl = uia.ControlFromHandle(win.handle)
                if win_ctrl is None:
                    return {
                        "success": False,
                        "browser_opened": True,
                        "website_loaded": website_loaded,
                        "login_required": False,
                        "input_located": False,
                        "text_entered": False,
                        "text_verified": False,
                        "sent": False,
                        "window_title": win.title,
                        "message": f"Could not access UI Automation tree for '{win.title}'.",
                    }

                web_root = self._find_web_document_root(win_ctrl) if is_browser else None
                if is_browser and web_root is None:
                    return {
                        "success": False,
                        "browser_opened": True,
                        "website_loaded": False,
                        "login_required": False,
                        "input_located": False,
                        "text_entered": False,
                        "text_verified": False,
                        "sent": False,
                        "window_title": win.title,
                        "message": f"Browser '{win.title}' web document root is still loading or inaccessible.",
                    }

                search_root = web_root if web_root is not None else win_ctrl
                selected_query = control_name.strip().lower() in {
                    "",
                    "selected",
                    "selected field",
                    "current field",
                    "focused field",
                }
                focused_target = None
                if selected_query:
                    try:
                        cand_focus = uia.GetFocusedControl()
                    except Exception:
                        cand_focus = None
                    if cand_focus is not None:
                        f_pid = int(_safe_attr(cand_focus, "ProcessId", 0) or 0)
                        f_aid = str(_safe_attr(cand_focus, "AutomationId", "")).strip()
                        f_enabled = bool(_safe_attr(cand_focus, "IsEnabled", True))
                        is_ro = False
                        try:
                            fvp = cand_focus.GetValuePattern()
                            is_ro = bool(fvp is not None and fvp.IsReadOnly)
                        except Exception:
                            is_ro = False
                        same_app = (f_pid == win.pid) or (
                            bool(win.process_name)
                            and self._get_process_name_for_pid(f_pid).lower() == win.process_name.lower()
                        )
                        if (
                            same_app
                            and f_aid != "RootWebArea"
                            and f_enabled
                            and not is_ro
                            and not (f_pid == os.getpid() and "orbit" not in window_query.lower())
                        ):
                            f_type = str(_safe_attr(cand_focus, "ControlTypeName", "")).strip()
                            f_is_editable = f_type in {"EditControl", "DocumentControl", "ComboBoxControl"}
                            if not f_is_editable:
                                try:
                                    f_is_editable = cand_focus.GetTextPattern() is not None
                                except Exception:
                                    f_is_editable = False
                            if not f_is_editable:
                                try:
                                    fvp2 = cand_focus.GetValuePattern()
                                    f_is_editable = bool(fvp2 is not None and not fvp2.IsReadOnly)
                                except Exception:
                                    f_is_editable = False
                            if f_is_editable:
                                focused_target = cand_focus

                target = focused_target if (focused_target is not None and (control_name.strip().lower() in {"selected", "selected field", "current field", "focused field"} or not is_browser)) else self._find_best_editable_control(
                    search_root,
                    control_name="" if selected_query else control_name,
                    control_type=control_type,
                    exclude_browser_chrome=is_browser,
                )
                if target is None and focused_target is not None:
                    target = focused_target

                if target is None:
                    page_texts = self._collect_texts(search_root, max_depth=14, max_nodes=450)
                    login_req = _detect_login_required(page_texts, title=win.title)
                    if login_req:
                        return {
                            "success": False,
                            "browser_opened": True,
                            "website_loaded": True,
                            "login_required": True,
                            "input_located": False,
                            "text_entered": False,
                            "text_verified": False,
                            "sent": False,
                            "window_title": win.title,
                            "message": f"Website '{win.title}' loaded, but login/authentication is required before typing. No text was entered.",
                        }
                    field_hint = f" '{control_name}'" if control_name else ""
                    return {
                        "success": False,
                        "browser_opened": True,
                        "website_loaded": website_loaded,
                        "login_required": False,
                        "input_located": False,
                        "text_entered": False,
                        "text_verified": False,
                        "sent": False,
                        "window_title": win.title,
                        "message": f"Could not find an accessible editable field{field_hint} inside '{win.title}'. No text was entered.",
                    }

                ctrl_desc = (
                    str(_safe_attr(target, "Name", "")).strip()
                    or str(_safe_attr(target, "AutomationId", "")).strip()
                    or str(_safe_attr(target, "ControlTypeName", "input")).strip()
                )
                if not bool(_safe_attr(target, "IsEnabled", True)):
                    return {
                        "success": False,
                        "failure_stage": "focus_detection",
                        "browser_opened": True,
                        "website_loaded": True,
                        "login_required": False,
                        "input_located": True,
                        "text_entered": False,
                        "text_verified": False,
                        "sent": False,
                        "control": ctrl_desc,
                        "window_title": win.title,
                        "message": f"Target element '{ctrl_desc}' in '{win.title}' is disabled and cannot accept text.",
                    }

                center = self._get_control_center(target)
                if center is not None:
                    self.mouse_click(center[0], center[1], move_duration=0.20)
                else:
                    try:
                        target.SetFocus()
                    except Exception:
                        pass
                    try:
                        target.Click()
                    except Exception:
                        pass
                time.sleep(0.08)

                prev_text = self._read_control_text(target)
                after_text = ""
                verified = False
                used_strategy = "keyboard_unicode"

                self.focus_window(window_query)
                try:
                    target.SetFocus()
                except Exception:
                    pass
                time.sleep(0.06)

                if replace_existing:
                    self.send_shortcut("ctrl+a")
                    self.send_shortcut("backspace")
                    time.sleep(0.04)
                else:
                    # Append cleanly to end of existing text if not clearing
                    try:
                        self.send_shortcut("end")
                    except Exception:
                        pass

                has_non_ascii = any(ord(ch) > 127 for ch in text)
                is_multiline = "\n" in text
                is_long = len(text) > 120
                proc_low = (win.process_name or "").lower()
                is_electron_or_web = is_browser or proc_low in _ELECTRON_OR_WEB_PROCESSES

                # Strategy 1: Snapshot-preserving Clipboard Paste for multiline / long / Unicode / Electron+Web editors
                if is_multiline or is_long or has_non_ascii or is_electron_or_web:
                    cb = getattr(self, "_clipboard", None) or WindowsClipboardService()
                    paste_res = cb.paste_clipboard_text(
                        lambda: (self.send_shortcut("ctrl+v"), True)[1],
                        text=text,
                        restore_clipboard=True,
                        readback_fn=lambda: self._read_control_text(target),
                        post_paste_delay_s=0.18,
                    )
                    after_text = self._read_control_text(target)
                    verified = _text_matches_readback(text, after_text) or paste_res.verified
                    used_strategy = "clipboard_paste"

                # Strategy 2: Visible SendInput Unicode typing (either primary for short native fields or fallback)
                if not verified:
                    if used_strategy == "clipboard_paste" and replace_existing:
                        self.send_shortcut("ctrl+a")
                        self.send_shortcut("backspace")
                    self.send_unicode_text(text)
                    time.sleep(0.18)
                    after_text = self._read_control_text(target)
                    verified = _text_matches_readback(text, after_text)
                    used_strategy = "keyboard_unicode"

                # Strategy 3: UI Automation ValuePattern fallback for widgets rejecting synthetic keys
                if not verified and (replace_existing or not prev_text.strip()):
                    try:
                        vp = target.GetValuePattern()
                        if vp is not None:
                            vp.SetValue(text)
                            time.sleep(0.16)
                            after_text = self._read_control_text(target)
                            verified = _text_matches_readback(text, after_text)
                            used_strategy = "uia_value_pattern"
                    except Exception:
                        verified = False

                # Strategy 4: Safe selection-clipboard readback fallback for custom Electron/Chromium web editors
                # (only checks what was just entered in the verified target PID; preserves prior clipboard)
                if not verified and is_electron_or_web and not after_text.strip() and len(text) <= 500:
                    try:
                        cb = getattr(self, "_clipboard", None) or WindowsClipboardService()
                        snap = cb.save_clipboard_snapshot()
                        try:
                            self.send_shortcut("ctrl+a")
                            time.sleep(0.05)
                            self.send_shortcut("ctrl+c")
                            time.sleep(0.08)
                            cb_res = cb.get_clipboard_text()
                            if cb_res.success and _text_matches_readback(text, cb_res.text):
                                after_text = cb_res.text
                                verified = True
                            self.send_shortcut("end")
                        finally:
                            cb.restore_clipboard_snapshot(snap)
                    except Exception:
                        pass

                if not verified:
                    return {
                        "success": False,
                        "action_status": ActionStatus.ACTION_SENT_NOT_VERIFIED.value,
                        "failure_stage": "result_verification",
                        "strategy": used_strategy,
                        "browser_opened": True,
                        "website_loaded": True,
                        "login_required": False,
                        "input_located": True,
                        "text_entered": True,
                        "text_verified": False,
                        "sent": False,
                        "control": ctrl_desc,
                        "window_title": win.title,
                        "message": f"Located '{ctrl_desc}' in '{win.title}' and attempted typing ({used_strategy}), but UI Automation readback could not confirm the text.",
                    }

                sent = False
                if press_enter:
                    self.send_shortcut("enter")
                    sent = True

                status_tail = "Message sent via Enter." if sent else "Message left unsent."
                return {
                    "success": True,
                    "action_status": ActionStatus.SUCCESS_VERIFIED.value,
                    "strategy": used_strategy,
                    "browser_opened": True,
                    "website_loaded": True,
                    "login_required": False,
                    "input_located": True,
                    "text_entered": True,
                    "text_verified": True,
                    "sent": sent,
                    "control": ctrl_desc,
                    "window_title": win.title,
                    "readback_preview": after_text[:160],
                    "message": (
                        f"Opened '{win.title}', located '{ctrl_desc}', entered text ({used_strategy}), "
                        f"and verified readback. {status_tail}"
                    ),
                }
        except Exception as exc:
            return {
                "success": False,
                "browser_opened": True,
                "website_loaded": False,
                "login_required": False,
                "input_located": False,
                "text_entered": False,
                "text_verified": False,
                "sent": False,
                "message": f"Desktop typing failed: {exc}",
            }

    def find_and_type(
        self,
        window_query: str,
        text: str,
        control_name: str = "",
        control_type: str = "",
        replace_existing: bool = False,
        press_enter: bool = False,
    ) -> tuple[bool, str]:
        detail = self.find_and_type_detailed(
            window_query=window_query,
            text=text,
            control_name=control_name,
            control_type=control_type,
            replace_existing=replace_existing,
            press_enter=press_enter,
        )
        return bool(detail.get("success", False)), str(detail.get("message", ""))

    def inspect_window_texts(self, window_query: str) -> list[str]:
        if uia is None:
            return []
        try:
            with uia.UIAutomationInitializerInThread():
                win = self.focus_window(window_query)
                if win is None:
                    return []
                win_ctrl = uia.ControlFromHandle(win.handle)
                if win_ctrl is None:
                    return []
                is_browser = _is_browser_window(win.title, win.class_name)
                web_root = self._find_web_document_root(win_ctrl) if is_browser else None
                scope = web_root if web_root is not None else win_ctrl
                return self._collect_texts(scope, max_depth=16, max_nodes=600)
        except Exception:
            return []

    def read_control_value(self, window_query: str, control_name: str) -> str | None:
        """Read current text from a named editable control in a visible window."""
        if uia is None:
            return None
        try:
            with uia.UIAutomationInitializerInThread():
                win = self.focus_window(window_query)
                if win is None:
                    return None
                win_ctrl = uia.ControlFromHandle(win.handle)
                if win_ctrl is None:
                    return None
                is_browser = _is_browser_window(win.title, win.class_name)
                web_root = self._find_web_document_root(win_ctrl) if is_browser else None
                scope = web_root if web_root is not None else win_ctrl
                ctrl = self._find_matching_control(
                    scope,
                    control_name=control_name,
                    exclude_browser_chrome=is_browser,
                )
                if ctrl is None:
                    return None
                return self._read_control_text(ctrl)
        except Exception:
            return None

    def _read_vertical_scroll_percent(self, ctrl: Any) -> float | None:
        if ctrl is None:
            return None
        try:
            sp = ctrl.GetScrollPattern()
            if sp is not None:
                val = getattr(sp, "VerticalScrollPercent", None)
                if val is not None:
                    return float(val)
        except Exception:
            return None
        return None

    def _capture_scroll_snapshot(self, scope: Any) -> tuple[tuple[str, int], ...]:
        """Sample visible node labels + Y coordinates so custom web/Electron containers can verify scrolling without ScrollPattern."""
        samples: list[tuple[str, int]] = []
        for node in self._iter_controls(scope, max_depth=16, max_nodes=240):
            if bool(_safe_attr(node, "IsOffscreen", False)):
                continue
            name = str(_safe_attr(node, "Name", "")).strip()[:60]
            if not name:
                continue
            rect = _safe_attr(node, "BoundingRectangle", None)
            top = 0
            if rect is not None:
                try:
                    top = int(rect.top)
                except Exception:
                    top = 0
            samples.append((name, top))
            if len(samples) >= 16:
                break
        return tuple(samples)

    def _find_scrollable_container(self, scope: Any, container_name: str = "") -> Any | None:
        query = container_name.strip().lower()
        for node in self._iter_controls(scope, max_depth=18, max_nodes=650):
            name = str(_safe_attr(node, "Name", "")).strip()
            aid = str(_safe_attr(node, "AutomationId", "")).strip()
            if query and query not in f"{name} {aid}".lower():
                continue
            try:
                sp = node.GetScrollPattern()
                if sp is not None:
                    return node
            except Exception:
                continue
        if query:
            # Web containers (e.g. ChatGPT sidebar) may omit ScrollPattern; match visual pane directly
            for node in self._iter_controls(scope, max_depth=18, max_nodes=650):
                name = str(_safe_attr(node, "Name", "")).strip()
                aid = str(_safe_attr(node, "AutomationId", "")).strip()
                if query in f"{name} {aid}".lower():
                    return node
        return None

    def scroll_window(
        self,
        window_query: str,
        direction: str = "down",
        amount: int = 3,
        container_name: str = "",
    ) -> tuple[bool, str]:
        """Scroll a window or nested container via UIA ScrollPattern, shortcuts, or SendInput wheel, verifying position change when observable."""
        ok, msg, _ = self.scroll_element(
            window_query=window_query,
            direction=direction,
            amount=amount,
            container_name=container_name,
        )
        return ok, msg

    def scroll_element(
        self,
        window_query: str = "",
        direction: str = "down",
        amount: int = 3,
        container_name: str = "",
        speed: str = "normal",
        step_delay_s: float | None = None,
    ) -> tuple[bool, str, dict[str, Any]]:
        """Scroll an active/targeted window or scrollable UIA container with position + viewport-delta verification."""
        dir_norm = direction.strip().lower().replace("-", "_").replace(" ", "_")
        if dir_norm not in {"up", "down", "top", "bottom", "page_up", "page_down"}:
            return False, f"Unsupported scroll direction '{direction}'.", {"verified": False, "action_status": ActionStatus.ACTION_FAILED.value}

        speed_norm = str(speed or "normal").strip().lower()
        if step_delay_s is not None:
            delay_s = max(0.01, min(0.6, float(step_delay_s)))
        elif speed_norm == "slow":
            delay_s = 0.15
        elif speed_norm == "fast":
            delay_s = 0.015
        else:
            speed_norm = "normal"
            delay_s = 0.03

        win = self.focus_window(window_query) if window_query else self._resolve_window(self.get_active_window_title())
        if win is None and not window_query:
            active_wins = self.list_windows()
            fg_hwnd = int(ctypes.windll.user32.GetForegroundWindow() or 0)
            win = next((w for w in active_wins if w.handle == fg_hwnd), None)
        if win is None:
            return (
                False,
                f"Window '{window_query or 'active'}' not found for scrolling.",
                {"verified": False, "action_status": ActionStatus.WINDOW_NOT_ACCESSIBLE.value},
            )

        steps = max(1, min(20, int(amount)))
        container = None
        before_pct: float | None = None
        after_pct: float | None = None
        before_snap: tuple[tuple[str, int], ...] = ()
        after_snap: tuple[tuple[str, int], ...] = ()

        try:
            if uia is not None:
                with uia.UIAutomationInitializerInThread():
                    win_ctrl = uia.ControlFromHandle(win.handle)
                    if win_ctrl is not None:
                        web_root = self._find_web_document_root(win_ctrl) if _is_browser_window(win.title, win.class_name) else None
                        scope = web_root if web_root is not None else win_ctrl
                        before_snap = self._capture_scroll_snapshot(scope)
                        container = self._find_scrollable_container(scope, container_name=container_name)
                        if container is not None:
                            before_pct = self._read_vertical_scroll_percent(container)
                            center = self._get_control_center(container)
                            if center is not None and self._is_point_on_screen(*center):
                                self.move_mouse_smooth(center[0], center[1], duration_sec=0.14)
                            try:
                                sp = container.GetScrollPattern()
                                if sp is not None and dir_norm in {"top", "bottom"}:
                                    sp.SetScrollPercent(-1.0, 0.0 if dir_norm == "top" else 100.0)
                                    time.sleep(0.14)
                                    after_pct = self._read_vertical_scroll_percent(container)
                                    after_snap = self._capture_scroll_snapshot(scope)
                                    verified = bool(
                                        (
                                            before_pct is not None
                                            and after_pct is not None
                                            and (
                                                after_pct != before_pct
                                                or (dir_norm == "top" and after_pct <= 1.0)
                                                or (dir_norm == "bottom" and after_pct >= 99.0)
                                            )
                                        )
                                        or (before_snap and after_snap and after_snap != before_snap)
                                    )
                                    return (
                                        True,
                                        (
                                            f"Scrolled '{win.title}' to {dir_norm} and verified position change."
                                            if verified
                                            else f"I attempted to scroll '{win.title}' to {dir_norm}, but I couldn't verify a scroll-position change."
                                        ),
                                        {
                                            "window_title": win.title,
                                            "direction": dir_norm,
                                            "container": container_name or str(_safe_attr(container, "Name", "")),
                                            "before_percent": before_pct,
                                            "after_percent": after_pct,
                                            "verified": verified,
                                            "action_status": (
                                                ActionStatus.SUCCESS_VERIFIED.value
                                                if verified
                                                else ActionStatus.ACTION_SENT_NOT_VERIFIED.value
                                            ),
                                        },
                                    )
                            except Exception:
                                pass

            if container is None:
                rect = ctypes.wintypes.RECT()
                if ctypes.windll.user32.GetWindowRect(win.handle, ctypes.byref(rect)):
                    cx = (rect.left + rect.right) // 2
                    cy = (rect.top + rect.bottom) // 2
                    if self._is_point_on_screen(cx, cy):
                        self.move_mouse_smooth(cx, cy, duration_sec=0.14)

            if dir_norm in {"top", "bottom"}:
                self.send_shortcut("home" if dir_norm == "top" else "end")
            elif dir_norm in {"page_up", "page_down"}:
                for _ in range(steps):
                    self.send_shortcut("pageup" if dir_norm == "page_up" else "pagedown")
                    time.sleep(max(0.05, delay_s))
            else:
                wheel_delta = 120 if dir_norm == "up" else -120
                extra = ctypes.c_ulong(0)
                for _ in range(steps):
                    evt = _INPUT(
                        type=_INPUT_MOUSE,
                        union=_INPUT_UNION(
                            mi=_MOUSEINPUT(
                                0,
                                0,
                                ctypes.wintypes.DWORD(wheel_delta & 0xFFFFFFFF),
                                _MOUSEEVENTF_WHEEL,
                                0,
                                ctypes.pointer(extra),
                            )
                        ),
                    )
                    _dispatch_inputs((_INPUT * 1)(evt), 1, context="mouse wheel scroll")
                    time.sleep(delay_s)

            time.sleep(0.14)
            if uia is not None:
                with uia.UIAutomationInitializerInThread():
                    win_ctrl = uia.ControlFromHandle(win.handle)
                    if win_ctrl is not None:
                        web_root = self._find_web_document_root(win_ctrl) if _is_browser_window(win.title, win.class_name) else None
                        scope = web_root if web_root is not None else win_ctrl
                        after_snap = self._capture_scroll_snapshot(scope)
                        if container is not None:
                            refetched = self._find_scrollable_container(scope, container_name=container_name)
                            after_pct = self._read_vertical_scroll_percent(refetched)

            pct_changed = bool(before_pct is not None and after_pct is not None and after_pct != before_pct)
            snap_changed = bool(before_snap and after_snap and after_snap != before_snap)
            verified = pct_changed or snap_changed
            return (
                True,
                (
                    f"Scrolled {dir_norm.replace('_', ' ')} in '{win.title}' and verified viewport change."
                    if verified
                    else f"I sent scroll {dir_norm.replace('_', ' ')} to '{win.title}', but couldn't verify whether the position moved."
                ),
                {
                    "window_title": win.title,
                    "direction": dir_norm,
                    "container": container_name,
                    "before_percent": before_pct,
                    "after_percent": after_pct,
                    "viewport_changed": snap_changed,
                    "verified": verified,
                    "action_status": (
                        ActionStatus.SUCCESS_VERIFIED.value
                        if verified
                        else ActionStatus.ACTION_SENT_NOT_VERIFIED.value
                    ),
                },
            )
        except Exception as exc:
            return False, f"Scroll failed in '{win.title}': {exc}", {"verified": False, "action_status": ActionStatus.ACTION_FAILED.value}

    def scroll_page(self, direction: str = "down", amount: int = 1, window_query: str = "") -> tuple[bool, str, dict[str, Any]]:
        """Scroll an active page or window using page-sized/directional scrolling."""
        d = direction.strip().lower()
        if d == "up":
            d = "page_up"
        elif d == "down":
            d = "page_down"
        return self.scroll_element(window_query=window_query, direction=d, amount=amount)

    def inspect_youtube_player_state(self, window_query: str = "Chrome") -> dict[str, Any]:
        """Inspect active Chrome YouTube page via UIA buttons, labels, and window title."""
        if uia is None:
            return {
                "status": "unknown",
                "playing": False,
                "paused": False,
                "ad_playing": False,
                "blocker": "",
                "blocker_message": "",
                "on_watch_page": False,
                "window_title": "",
            }
        try:
            with uia.UIAutomationInitializerInThread():
                win = self.focus_window(window_query)
                if win is None:
                    return {
                        "status": "no_window",
                        "playing": False,
                        "paused": False,
                        "ad_playing": False,
                        "blocker": "",
                        "blocker_message": "",
                        "on_watch_page": False,
                        "window_title": "",
                    }
                win_ctrl = uia.ControlFromHandle(win.handle)
                if win_ctrl is None:
                    return analyze_youtube_player_snapshot(win.title, [], [])
                web_root = self._find_web_document_root(win_ctrl)
                scope = web_root if web_root is not None else win_ctrl
                buttons: list[str] = []
                texts: list[str] = []
                for ctrl in self._iter_controls(scope, max_depth=16, max_nodes=650):
                    ctype = str(_safe_attr(ctrl, "ControlTypeName", "")).strip()
                    name = str(_safe_attr(ctrl, "Name", "")).strip()
                    if not name:
                        continue
                    if ctype in {"ButtonControl", "SliderControl"}:
                        buttons.append(name)
                    else:
                        texts.append(name)
                return analyze_youtube_player_snapshot(win.title, buttons, texts)
        except Exception:
            return {
                "status": "unknown",
                "playing": False,
                "paused": False,
                "ad_playing": False,
                "blocker": "",
                "blocker_message": "",
                "on_watch_page": False,
                "window_title": "",
            }

    def find_and_click_youtube_video(
        self,
        query: str,
        window_query: str = "Chrome",
    ) -> tuple[bool, str, dict[str, Any]]:
        """Locate the top relevant non-ad YouTube video result in Chrome and visibly click it."""
        if uia is None:
            return False, "Windows UI Automation ('uiautomation') is not available.", {}
        try:
            with uia.UIAutomationInitializerInThread():
                win = self.focus_window(window_query)
                if win is None:
                    return False, f"No visible '{window_query}' window found.", {}
                win_ctrl = uia.ControlFromHandle(win.handle)
                if win_ctrl is None:
                    return False, f"Could not access Chrome UI Automation tree for '{win.title}'.", {}
                web_root = self._find_web_document_root(win_ctrl)
                scope = web_root if web_root is not None else win_ctrl

                texts = self._collect_texts(scope, max_depth=15, max_nodes=550)
                blocker_kind, blocker_msg = _detect_youtube_blocker(texts, title=win.title)
                if blocker_kind:
                    return False, blocker_msg, {"blocker": blocker_kind, "window_title": win.title}

                win_rect = _safe_attr(win_ctrl, "BoundingRectangle", None)
                min_y = int(getattr(win_rect, "top", 0)) + 115 if win_rect is not None else 115

                ad_rects: list[tuple[int, int, int, int]] = []
                candidates: list[tuple[int, str, tuple[int, int], tuple[int, int, int, int]]] = []
                for ctrl in self._iter_controls(scope, max_depth=16, max_nodes=700):
                    ctype = str(_safe_attr(ctrl, "ControlTypeName", "")).strip()
                    name = " ".join(str(_safe_attr(ctrl, "Name", "")).split()).strip()
                    rect = _safe_attr(ctrl, "BoundingRectangle", None)
                    if rect is None or not name:
                        continue
                    w = int(getattr(rect, "width", lambda: 0)())
                    h = int(getattr(rect, "height", lambda: 0)())
                    left = int(getattr(rect, "left", 0))
                    top = int(getattr(rect, "top", 0))
                    right = int(getattr(rect, "right", left + w))
                    bottom = int(getattr(rect, "bottom", top + h))

                    if _is_youtube_ad_text(name) and w > 0 and h > 0:
                        ad_rects.append((left, top - 160, right + 450, bottom + 240))
                        continue

                    if ctype != "HyperlinkControl" or w < 80 or h < 18 or top < min_y:
                        continue
                    score = _score_youtube_candidate(name, query)
                    if score < 0:
                        continue
                    cx = left + min(max(w // 3, 20), max(w - 10, 20))
                    cy = top + h // 2
                    candidates.append((score, name, (cx, cy), (left, top, right, bottom)))

                filtered: list[tuple[int, str, tuple[int, int]]] = []
                for score, name, center, (l, t, r, b) in candidates:
                    in_ad_zone = any(
                        (center[0] >= al and center[0] <= ar and center[1] >= at and center[1] <= ab)
                        or (l >= al and t >= at and b <= ab and l <= ar)
                        for al, at, ar, ab in ad_rects
                    )
                    if not in_ad_zone:
                        filtered.append((score, name, center))

                if not filtered:
                    return (
                        False,
                        f"Could not find a playable YouTube search result for '{query}' in Chrome UIA.",
                        {"window_title": win.title, "candidate_count": len(candidates)},
                    )

                filtered.sort(key=lambda item: item[0], reverse=True)
                best_score, best_title, (cx, cy) = filtered[0]
                self.move_mouse_smooth(cx, cy)
                self.mouse_click(cx, cy)
                return (
                    True,
                    best_title,
                    {"title": best_title, "score": best_score, "clicked_pos": (cx, cy), "window_title": win.title},
                )
        except Exception as exc:
            return False, f"Failed locating YouTube video result: {exc}", {}

    def adjust_youtube_volume(self, direction: str, window_query: str = "Chrome") -> tuple[bool, str]:
        """Visibly adjust YouTube volume via the player's Volume slider or Up/Down arrow keys."""
        if uia is None:
            return False, "Windows UI Automation ('uiautomation') is not available."
        up = direction.strip().lower() == "up"
        try:
            with uia.UIAutomationInitializerInThread():
                win = self.focus_window(window_query)
                if win is None:
                    return False, f"No visible '{window_query}' window found."
                win_ctrl = uia.ControlFromHandle(win.handle)
                web_root = self._find_web_document_root(win_ctrl) if win_ctrl is not None else None
                scope = web_root if web_root is not None else win_ctrl
                if scope is not None:
                    for ctrl in self._iter_controls(scope, max_depth=16, max_nodes=600):
                        ctype = str(_safe_attr(ctrl, "ControlTypeName", "")).strip()
                        name = str(_safe_attr(ctrl, "Name", "")).strip().lower()
                        if ctype == "SliderControl" and "volume" in name:
                            rect = _safe_attr(ctrl, "BoundingRectangle", None)
                            if rect is not None and int(getattr(rect, "width", lambda: 0)()) > 10:
                                w = int(rect.width())
                                h = int(rect.height())
                                # Move visibly along the slider and nudge with keyboard arrows
                                target_x = int(rect.left + w * (0.8 if up else 0.3))
                                target_y = int(rect.top + h // 2)
                                self.move_mouse_smooth(target_x, target_y)
                                self.mouse_click(target_x, target_y)
                                self.send_shortcut("up" if up else "down")
                                return True, f"Adjusted YouTube volume {'up' if up else 'down'}."
                # Fallback: focus Chrome and send player volume key twice
                self.send_shortcut("up" if up else "down")
                self.send_shortcut("up" if up else "down")
                return True, f"Sent YouTube volume {'up' if up else 'down'} control to Chrome."
        except Exception as exc:
            return False, f"Could not adjust YouTube volume: {exc}"

    @staticmethod
    def _extract_patterns(ctrl: Any) -> tuple[str, ...]:
        pattern_checks = (
            ("ValuePattern", "GetValuePattern"),
            ("InvokePattern", "GetInvokePattern"),
            ("TextPattern", "GetTextPattern"),
            ("ScrollPattern", "GetScrollPattern"),
            ("SelectionItemPattern", "GetSelectionItemPattern"),
            ("TogglePattern", "GetTogglePattern"),
            ("ExpandCollapsePattern", "GetExpandCollapsePattern"),
        )
        supported: list[str] = []
        for label, getter_name in pattern_checks:
            getter = getattr(ctrl, getter_name, None)
            if callable(getter):
                try:
                    if getter() is not None:
                        supported.append(label)
                except Exception:
                    continue
        return tuple(supported)

    def _control_to_info(
        self,
        ctrl: Any,
        *,
        parent_name: str = "",
        child_count: int = 0,
        focused: bool = False,
    ) -> UIElementInfo:
        ctype = str(_safe_attr(ctrl, "ControlTypeName", "")).strip()
        name = str(_safe_attr(ctrl, "Name", "")).strip()
        aid = str(_safe_attr(ctrl, "AutomationId", "")).strip()
        enabled = bool(_safe_attr(ctrl, "IsEnabled", True))
        offscreen = bool(_safe_attr(ctrl, "IsOffscreen", False))
        has_focus = bool(focused or _safe_attr(ctrl, "HasKeyboardFocus", False))
        rect = _safe_attr(ctrl, "BoundingRectangle", None)
        bounds = (0, 0, 0, 0)
        if rect is not None:
            try:
                bounds = (int(rect.left), int(rect.top), int(rect.right), int(rect.bottom))
            except Exception:
                bounds = (0, 0, 0, 0)
        patterns = self._extract_patterns(ctrl)
        is_readonly = False
        try:
            vp = ctrl.GetValuePattern()
            if vp is not None:
                is_readonly = bool(getattr(vp, "IsReadOnly", False))
        except Exception:
            pass
        is_editable = bool(
            enabled
            and not is_readonly
            and (
                ctype in {"EditControl", "DocumentControl", "ComboBoxControl"}
                or "ValuePattern" in patterns
                or "TextPattern" in patterns
            )
            and ctype not in {"ButtonControl", "MenuItemControl", "TabItemControl", "LinkControl"}
        )
        if not parent_name:
            try:
                parent = ctrl.GetParentControl()
                if parent is not None:
                    parent_name = str(_safe_attr(parent, "Name", "")).strip()
            except Exception:
                parent_name = ""
        if child_count == 0:
            try:
                ch = ctrl.GetFirstChildControl()
                cnt = 0
                while ch is not None and cnt < 50:
                    cnt += 1
                    ch = ch.GetNextSiblingControl()
                child_count = cnt
            except Exception:
                child_count = 0
        val_text = ""
        if "ValuePattern" in patterns:
            val_text = self._read_control_text(ctrl)[:120]
        return UIElementInfo(
            name=name,
            automation_id=aid,
            control_type=ctype,
            bounding_rect=bounds,
            enabled=enabled,
            visible=not offscreen,
            focused=has_focus,
            patterns=patterns,
            parent_name=parent_name,
            child_count=child_count,
            is_editable=is_editable,
            value=val_text,
        )

    def get_focused_element(self) -> UIElementInfo | None:
        if uia is None:
            return None
        try:
            with uia.UIAutomationInitializerInThread():
                focused = uia.GetFocusedControl()
                if focused is None:
                    return None
                return self._control_to_info(focused, focused=True)
        except Exception:
            return None

    def inspect_active_window(self) -> ActiveWindowInfo:
        user32 = ctypes.windll.user32
        fg = int(user32.GetForegroundWindow() or 0)
        if not fg:
            return ActiveWindowInfo(is_foreground=False)
        length = user32.GetWindowTextLengthW(fg)
        title = ""
        if length > 0:
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(fg, buf, length + 1)
            title = buf.value.strip()
        cls_buf = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(fg, cls_buf, 256)
        pid_val = ctypes.wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(fg, ctypes.byref(pid_val))
        pid = int(pid_val.value)
        proc_name = self._get_process_name_for_pid(pid)
        focused = self.get_focused_element()
        return ActiveWindowInfo(
            title=title,
            process_name=proc_name,
            pid=pid,
            handle=fg,
            class_name=cls_buf.value,
            is_foreground=True,
            is_visible=bool(user32.IsWindowVisible(fg)),
            is_minimized=bool(user32.IsIconic(fg)),
            is_maximized=bool(user32.IsZoomed(fg)),
            focused_element=focused,
        )

    def enumerate_ui_elements(
        self,
        window_query: str = "",
        *,
        control_type: str = "",
        name_filter: str = "",
        include_offscreen: bool = False,
        offset: int = 0,
        limit: int = 60,
        max_nodes: int = 450,
    ) -> dict[str, Any]:
        """Inspect paginated UI Automation elements inside a target or foreground window."""
        if uia is None:
            return {"success": False, "elements": [], "total": 0, "message": "Windows UI Automation ('uiautomation') is unavailable."}

        win = self._resolve_window(window_query) if window_query else None
        if not window_query:
            fg = int(ctypes.windll.user32.GetForegroundWindow() or 0)
            if fg:
                all_wins = self.list_windows()
                win = next((w for w in all_wins if w.handle == fg), None)
        if win is None:
            return {"success": False, "elements": [], "total": 0, "message": f"No visible window matched '{window_query or 'active'}'."}

        ct_low = control_type.strip().lower()
        nf_low = name_filter.strip().lower()
        try:
            with uia.UIAutomationInitializerInThread():
                win_ctrl = uia.ControlFromHandle(win.handle)
                if win_ctrl is None:
                    return {"success": False, "elements": [], "total": 0, "message": f"Could not access UI tree for '{win.title}'."}

                is_browser = _is_browser_window(win.title, win.class_name) or (win.process_name.lower() in _ELECTRON_OR_WEB_PROCESSES)
                web_root = self._find_web_document_root(win_ctrl) if is_browser else None
                scope = web_root if web_root is not None else win_ctrl

                collected: list[UIElementInfo] = []
                queue: list[tuple[Any, str, int]] = [(scope, win.title, 0)]
                visited = 0
                while queue and visited < max_nodes:
                    node, p_name, depth = queue.pop(0)
                    visited += 1
                    children: list[Any] = []
                    if depth < 14:
                        try:
                            ch = node.GetFirstChildControl()
                            while ch is not None and visited + len(queue) + len(children) < max_nodes:
                                children.append(ch)
                                ch = ch.GetNextSiblingControl()
                        except Exception:
                            children = []

                    info = self._control_to_info(node, parent_name=p_name, child_count=len(children))
                    node_label = info.name or info.automation_id or info.control_type or p_name
                    for ch in children:
                        queue.append((ch, node_label, depth + 1))

                    if not include_offscreen and not info.visible:
                        continue
                    if ct_low and ct_low not in info.control_type.lower():
                        continue
                    if nf_low and nf_low not in f"{info.name} {info.automation_id}".lower():
                        continue
                    if not (info.name or info.automation_id or info.is_editable):
                        continue
                    collected.append(info)

                start = max(0, int(offset))
                end = start + max(1, min(200, int(limit)))
                page_items = collected[start:end]
                accessibility_hint = ""
                if is_browser and web_root is None:
                    accessibility_hint = (
                        "Browser/Electron document root was not exposed yet; "
                        "Chromium accessibility may still be initializing."
                    )
                return {
                    "success": True,
                    "window_title": win.title,
                    "process_name": win.process_name,
                    "total": len(collected),
                    "offset": start,
                    "limit": end - start,
                    "has_more": end < len(collected),
                    "elements": [el.to_dict() for el in page_items],
                    "accessibility_hint": accessibility_hint,
                    "message": f"Inspected {len(page_items)} of {len(collected)} UI elements in '{win.title}'.",
                }
        except Exception as exc:
            return {"success": False, "elements": [], "total": 0, "message": f"UI element inspection failed: {exc}"}

    def find_element(
        self,
        window_query: str = "",
        *,
        name: str = "",
        automation_id: str = "",
        control_type: str = "",
    ) -> UIElementInfo | None:
        res = self.enumerate_ui_elements(
            window_query=window_query,
            control_type=control_type,
            name_filter=name or automation_id,
            limit=40,
        )
        if not res.get("success"):
            return None
        aid_low = automation_id.strip().lower()
        name_low = name.strip().lower()
        for raw in res.get("elements", []):
            if aid_low and aid_low != str(raw.get("automation_id", "")).lower():
                continue
            if name_low and name_low not in str(raw.get("name", "")).lower():
                continue
            return UIElementInfo(
                name=raw["name"],
                automation_id=raw["automation_id"],
                control_type=raw["control_type"],
                bounding_rect=tuple(raw["bounding_rect"]),  # type: ignore[arg-type]
                enabled=bool(raw["enabled"]),
                visible=bool(raw["visible"]),
                focused=bool(raw["focused"]),
                patterns=tuple(raw["patterns"]),
                parent_name=raw["parent_name"],
                child_count=int(raw["child_count"]),
                is_editable=bool(raw["is_editable"]),
            )
        return None

    def click_element(self, window_query: str, name: str, control_type: str = "") -> tuple[bool, str]:
        return self.find_and_click(window_query=window_query, control_name=name, control_type=control_type)

    def read_element_text(self, window_query: str, name: str = "", control_type: str = "") -> str | None:
        return self.read_control_value(window_query=window_query, control_name=name)

    @staticmethod
    def inspect_cdp_tabs(port: int = 9222, timeout_s: float = 0.25) -> list[dict[str, Any]]:
        """Optionally query Chrome DevTools Protocol /json/list if a debugging port is open."""
        url = f"http://127.0.0.1:{int(port)}/json/list"
        try:
            req = urllib.request.Request(url, headers={"Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=timeout_s) as resp:
                raw = resp.read().decode("utf-8", errors="ignore")
            items = json.loads(raw)
            if not isinstance(items, list):
                return []
            tabs: list[dict[str, Any]] = []
            for item in items:
                if not isinstance(item, dict) or item.get("type") != "page":
                    continue
                tabs.append(
                    {
                        "id": str(item.get("id") or ""),
                        "title": str(item.get("title") or "").strip(),
                        "url": str(item.get("url") or "").strip(),
                        "source": "cdp",
                    }
                )
            return tabs
        except Exception:
            return []

    def get_browser_url(self, window_query: str = "Chrome") -> str:
        """Read the active browser address bar URL via UI Automation ValuePattern if available."""
        if uia is None:
            return ""
        try:
            with uia.UIAutomationInitializerInThread():
                win = self._resolve_window(window_query)
                if win is None:
                    return ""
                win_ctrl = uia.ControlFromHandle(win.handle)
                if win_ctrl is None:
                    return ""
                fallback_url = ""
                for ctrl in self._iter_controls(win_ctrl, max_depth=16, max_nodes=700):
                    ctype = str(_safe_attr(ctrl, "ControlTypeName", "")).strip()
                    if ctype != "EditControl":
                        continue
                    name = str(_safe_attr(ctrl, "Name", "")).strip().lower()
                    aid = str(_safe_attr(ctrl, "AutomationId", "")).strip().lower()
                    val = ""
                    try:
                        vp = ctrl.GetValuePattern()
                        if vp is not None and vp.Value:
                            val = str(vp.Value).strip()
                    except Exception:
                        continue
                    if not val:
                        continue
                    if "address" in name or "search bar" in name or aid in {"view_1012", "addressfield"}:
                        return val
                    if not fallback_url and val.lower().startswith(("http://", "https://", "127.0.0.1", "localhost")):
                        fallback_url = val
                return fallback_url
        except Exception:
            return ""
        return ""

    def inspect_chrome_tabs(self) -> list[dict[str, Any]]:
        """Enumerate Chrome tabs per browser window using UIA TabItemControl + optional CDP URLs."""
        cdp_tabs = self.inspect_cdp_tabs()
        cdp_by_title = {t["title"].lower(): t["url"] for t in cdp_tabs if t.get("title")}
        chrome_wins = [
            w
            for w in self.list_windows()
            if (w.process_name or "").lower() == "chrome.exe" or "google chrome" in w.title.lower()
        ]
        discovered: list[dict[str, Any]] = []
        if uia is not None and chrome_wins:
            try:
                with uia.UIAutomationInitializerInThread():
                    for w_idx, win in enumerate(chrome_wins):
                        win_ctrl = uia.ControlFromHandle(win.handle)
                        if win_ctrl is None:
                            continue
                        tab_idx = 0
                        for node in self._iter_controls(win_ctrl, max_depth=10, max_nodes=350):
                            ctype = str(_safe_attr(node, "ControlTypeName", "")).strip()
                            if ctype != "TabItemControl":
                                continue
                            name = str(_safe_attr(node, "Name", "")).strip()
                            if not name:
                                continue
                            tab_idx += 1
                            is_selected = False
                            try:
                                sip = node.GetSelectionItemPattern()
                                if sip is not None:
                                    is_selected = bool(getattr(sip, "IsSelected", False))
                            except Exception:
                                is_selected = False
                            if not is_selected and name.lower() in win.title.lower():
                                is_selected = True
                            matched_url = cdp_by_title.get(name.lower(), "")
                            if not matched_url:
                                for c_title, c_url in cdp_by_title.items():
                                    if name.lower() in c_title or c_title in name.lower():
                                        matched_url = c_url
                                        break
                            discovered.append(
                                {
                                    "window_index": w_idx + 1,
                                    "window_handle": win.handle,
                                    "window_title": win.title,
                                    "tab_index": tab_idx,
                                    "title": name,
                                    "url": matched_url,
                                    "active": is_selected,
                                    "source": "uia+cdp" if matched_url else "uia",
                                }
                            )
            except Exception:
                pass
        if not discovered and cdp_tabs:
            for idx, tab in enumerate(cdp_tabs, start=1):
                discovered.append(
                    {
                        "window_index": 1,
                        "window_handle": 0,
                        "window_title": tab["title"],
                        "tab_index": idx,
                        "title": tab["title"],
                        "url": tab["url"],
                        "active": idx == 1,
                        "source": "cdp",
                    }
                )
        return discovered

    def inspect_browser_semantics(self, window_query: str = "Chrome") -> dict[str, Any]:
        """Inspect deep web UI elements categorized by sidebar, composer, buttons, links, and scrollables."""
        res = self.enumerate_ui_elements(
            window_query=window_query,
            include_offscreen=False,
            offset=0,
            limit=200,
            max_nodes=1500,
        )
        if not res.get("success"):
            return res
        elements = res.get("elements", [])
        categories: dict[str, list[dict[str, Any]]] = {
            "sidebar": [],
            "recents": [],
            "composer": [],
            "buttons": [],
            "links": [],
            "inputs": [],
            "scrollable_containers": [],
        }
        for el in elements:
            name_low = str(el.get("name") or "").lower()
            aid_low = str(el.get("automation_id") or "").lower()
            ctype = str(el.get("control_type") or "")
            patterns = el.get("patterns") or []
            if "sidebar" in name_low or "sidebar" in aid_low:
                categories["sidebar"].append(el)
            if "recent" in name_low or "your chats" in name_low or "history" in aid_low:
                categories["recents"].append(el)
            if el.get("is_editable") and any(k in f"{name_low} {aid_low}" for k in _COMPOSER_QUERY_TOKENS):
                categories["composer"].append(el)
            if "ScrollPattern" in patterns:
                categories["scrollable_containers"].append(el)
            if ctype == "ButtonControl":
                categories["buttons"].append(el)
            elif ctype in {"HyperlinkControl", "LinkControl"}:
                categories["links"].append(el)
            elif el.get("is_editable"):
                categories["inputs"].append(el)
        res["categories"] = categories
        return res


class DesktopAutomationService:
    """High-level safe desktop interaction and email composition workflows."""

    def __init__(
        self,
        quick_actions: QuickActionsService,
        driver: DesktopDriverProtocol | None = None,
        preferred_email_service: str = "gmail",
        clipboard_service: WindowsClipboardService | None = None,
        app_launcher: AppDiscoveryLauncher | None = None,
    ) -> None:
        self._quick_actions = quick_actions
        self._clipboard = clipboard_service or WindowsClipboardService()
        self._app_launcher = app_launcher or AppDiscoveryLauncher()
        self._driver: DesktopDriverProtocol = driver or Win32UIADriver(clipboard_service=self._clipboard)
        self.preferred_email_service = preferred_email_service or "gmail"
        self._cancel_event = threading.Event()
        self._logger = get_logger("desktop_automation")
        self._target_context = TargetDesktopContext()
        self._automation_state_lock = threading.RLock()
        self._automation_state = AutomationState.IDLE
        self._state_listener: Callable[[str, str], None] | None = None

    @property
    def automation_state(self) -> AutomationState:
        """Return canonical automation state: IDLE, EXECUTING, SUCCESS, or FAILED."""
        with self._automation_state_lock:
            return self._automation_state

    def set_state_listener(self, listener: Callable[[str, str], None] | None) -> None:
        """Register an optional listener notified on (state_value, detail) transitions."""
        with self._automation_state_lock:
            self._state_listener = listener

    def set_automation_state(self, state: AutomationState, detail: str = "") -> None:
        """Transition canonical automation state safely and notify optional listener."""
        with self._automation_state_lock:
            self._automation_state = state
            listener = self._state_listener
        if listener is not None:
            try:
                listener(state.value, detail)
            except Exception:
                pass

    def reset_automation_state(self) -> None:
        """Return automation state back to IDLE."""
        self.set_automation_state(AutomationState.IDLE, "Ready.")

    def _finalize_automation_result(self, result: DesktopActionResult) -> DesktopActionResult:
        """Attach canonical automation_state (SUCCESS only when verified, else FAILED)."""
        final_state = (
            AutomationState.SUCCESS
            if (result.success and result.resolved_status == ActionStatus.SUCCESS_VERIFIED)
            else AutomationState.FAILED
        )
        self.set_automation_state(final_state, result.message)
        details = dict(result.details or {})
        details["automation_state"] = final_state.value
        return DesktopActionResult(
            success=result.success,
            action=result.action,
            message=result.message,
            details=details,
            status=result.status or result.resolved_status.value,
            automation_state=final_state.value,
        )

    def get_target_context(self) -> TargetDesktopContext:
        """Return the currently pinned external target application/window/tab/element context."""
        return self._target_context

    def clear_target_context(self) -> None:
        self._target_context = TargetDesktopContext()

    @staticmethod
    def _is_orbit_window_name(title_or_proc: str) -> bool:
        low = str(title_or_proc or "").strip().lower()
        return "orbit ai" in low or low == "orbit.exe"

    def _update_target_context(
        self,
        win: WindowSummary | None,
        *,
        app_name: str = "",
        tab_title: str = "",
        element_name: str = "",
        element_id: str = "",
    ) -> None:
        if win is None:
            return
        if self._is_orbit_window_name(win.title) or self._is_orbit_window_name(getattr(win, "process_name", "")):
            return
        self._target_context = TargetDesktopContext(
            app_name=app_name or getattr(win, "process_name", "") or self._target_context.app_name,
            process_name=getattr(win, "process_name", "") or self._target_context.process_name,
            window_title=win.title,
            window_handle=int(win.handle),
            tab_title=tab_title or self._target_context.tab_title,
            element_name=element_name or self._target_context.element_name,
            element_id=element_id or self._target_context.element_id,
            updated_at=time.monotonic(),
        )

    def _resolve_effective_window(self, window_title: str = "") -> str:
        """Resolve an explicit, pinned-context, or active foreground external window without falling back to ORBIT AI."""
        explicit = str(window_title or "").strip()
        if explicit:
            return explicit

        # Reuse pinned external target context if still open
        pinned = self._target_context.window_title.strip()
        if pinned:
            wins = self._driver.list_windows()
            if any(
                w.handle == self._target_context.window_handle or pinned.lower() in w.title.lower()
                for w in wins
                if not self._is_orbit_window_name(w.title)
            ):
                return pinned
            self._target_context = TargetDesktopContext()

        active = self._driver.get_active_window_title().strip()
        if active and not self._is_orbit_window_name(active):
            return active

        # Never silently target ORBIT AI's own window or guess an unrelated background app
        return ""

    def cancel(self) -> None:
        """Signal any in-progress browser loading or UIA retry wait to stop immediately."""
        self._cancel_event.set()

    def reset_cancel(self) -> None:
        self._cancel_event.clear()

    def _sleep_cancelable(self, seconds: float) -> bool:
        """Wait briefly using cancel_event.wait for instant interruption wakeup."""
        if seconds <= 0.0:
            return self._cancel_event.is_set()
        return self._cancel_event.wait(timeout=seconds)

    def list_visible_windows(self) -> list[WindowSummary]:
        return self._driver.list_windows()

    def manage_window(self, action: str, window_title: str = "") -> DesktopActionResult:
        """List, inspect active, switch/focus, minimize, maximize, restore, or close a Windows window."""
        self.reset_cancel()
        act = str(action or "").strip().lower()
        query = str(window_title or "").strip()

        if act == "list":
            wins = self._driver.list_windows()
            labels = [f"{w.title}{' [Minimized]' if w.is_minimized else ''}" for w in wins]
            summary = (
                f"Open windows ({len(labels)}):\n" + "\n".join(f"- {lbl}" for lbl in labels)
                if labels
                else "No visible desktop windows reported."
            )
            return DesktopActionResult(True, "list", summary, {"count": len(labels), "windows": labels})

        if act == "get_active":
            active = self._driver.get_active_window_title()
            if not active:
                return DesktopActionResult(True, "get_active", "No active foreground window detected.", {"title": ""})
            return DesktopActionResult(True, "get_active", f"Active window: {active}", {"title": active})

        if not query:
            return DesktopActionResult(False, act, f"window_title is required for action '{act}'.")

        if act == "focus":
            win = self._driver.focus_window(query)
            if win is None:
                return DesktopActionResult(False, "focus", f"No visible window matching '{query}' found.")
            return DesktopActionResult(True, "focus", f"Switched focus to '{win.title}'.", {"title": win.title})

        if act in {"minimize", "maximize", "restore"}:
            method_name = f"{act}_window"
            handler = getattr(self._driver, method_name, None)
            if handler is None:
                return DesktopActionResult(False, act, f"Window driver does not support '{act}'.")
            win = handler(query)
            if win is None:
                return DesktopActionResult(False, act, f"No visible window matching '{query}' found.")
            past = {"minimize": "Minimized", "maximize": "Maximized", "restore": "Restored"}[act]
            return DesktopActionResult(True, act, f"{past} window '{win.title}'.", {"title": win.title})

        if act == "close":
            close_fn = getattr(self._driver, "close_window", None)
            if close_fn is None:
                return DesktopActionResult(False, "close", "Window driver does not support 'close'.")
            ok, msg = close_fn(query)
            return DesktopActionResult(ok, "close", msg, {"window_title": query})

        return DesktopActionResult(False, act, f"Unsupported window action '{action}'.")

    def open_chrome_visibly(self, url: str = "") -> DesktopActionResult:
        """Open Google Chrome visibly (clicking unobstructed shortcut if present, else verified launch + focus)."""
        self.reset_cancel()
        if url.strip():
            return self.navigate_browser(url.strip(), use_chrome=True, wait_for_load=True)

        existing = [w for w in self._driver.list_windows() if "chrome" in w.title.lower()]
        if existing:
            focused = self._driver.focus_window("Chrome")
            title = focused.title if focused else existing[0].title
            return DesktopActionResult(
                True,
                "open_chrome",
                f"Focused existing Google Chrome window ('{title}').",
                {"browser_opened": True, "window_title": title, "method": "focus_existing"},
            )

        clicked_desc = ""
        find_shortcut = getattr(self._driver, "find_taskbar_or_desktop_target", None)
        mouse_click = getattr(self._driver, "mouse_click", None)
        if find_shortcut is not None and mouse_click is not None:
            target = find_shortcut("Google Chrome")
            if target is not None:
                cx, cy, desc = target
                is_double = "desktop" in desc.lower()
                if mouse_click(cx, cy, double_click=is_double, cancel_event=self._cancel_event):
                    clicked_desc = desc
                elif self._cancel_event.is_set():
                    return DesktopActionResult(False, "open_chrome", "Cancelled opening Google Chrome.")

        if not clicked_desc:
            res = self._quick_actions.open_chrome()
            if not res.success:
                return DesktopActionResult(False, "open_chrome", res.message, {"browser_opened": False})

        # Wait briefly for Chrome window to become visible & bring to foreground (stays within <1s snappy response)
        deadline = time.monotonic() + 0.75
        chrome_title = ""
        while time.monotonic() < deadline:
            if self._cancel_event.is_set():
                return DesktopActionResult(False, "open_chrome", "Cancelled opening Google Chrome.", {"cancelled": True})
            focused = self._driver.focus_window("Chrome")
            if focused is not None:
                chrome_title = focused.title
                break
            if not hasattr(self._driver, "mouse_click"):
                break
            if self._sleep_cancelable(0.20):
                return DesktopActionResult(False, "open_chrome", "Cancelled opening Google Chrome.", {"cancelled": True})

        if clicked_desc:
            msg = (
                f"Moved cursor to {clicked_desc}, clicked, and verified Chrome window '{chrome_title or 'Google Chrome'}'."
            )
            return DesktopActionResult(
                True,
                "open_chrome",
                msg,
                {"browser_opened": True, "window_title": chrome_title, "method": f"cursor_click:{clicked_desc}"},
            )
        suffix = f" Window '{chrome_title}' is visible." if chrome_title else ""
        return DesktopActionResult(
            True,
            "open_chrome",
            f"Launched Google Chrome via verified executable.{suffix}",
            {"browser_opened": True, "window_title": chrome_title, "method": "verified_executable"},
        )

    def navigate_browser(
        self,
        url: str,
        use_chrome: bool = True,
        wait_for_load: bool = True,
        timeout_sec: float = 10.0,
    ) -> DesktopActionResult:
        self.reset_cancel()
        self.set_automation_state(AutomationState.EXECUTING, f"Navigating browser to {url.strip()}...")
        clean_url = url.strip()
        parsed = urlparse(clean_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            return self._finalize_automation_result(
                DesktopActionResult(
                    False,
                    "navigate",
                    "Only valid http:// or https:// URLs are permitted.",
                    {"browser_opened": False, "website_loaded": False},
                )
            )

        has_visible_mouse = hasattr(self._driver, "mouse_click") and hasattr(self._driver, "find_control_center")
        used_visible_bar = False
        if use_chrome and has_visible_mouse:
            chrome_win = self._driver.focus_window("Chrome")
            if chrome_win is None:
                opened = self.open_chrome_visibly()
                if not opened.success:
                    return DesktopActionResult(
                        False,
                        "navigate",
                        opened.message,
                        {"browser_opened": False, "website_loaded": False, "url": clean_url},
                    )
                chrome_win = self._driver.focus_window("Chrome")

            if chrome_win is not None and not self._cancel_event.is_set():
                addr_center = self._driver.find_control_center("Chrome", "Address and search bar", "Edit")  # type: ignore[attr-defined]
                if addr_center is not None:
                    cx, cy, _desc = addr_center
                    used_visible_bar = bool(
                        self._driver.mouse_click(cx, cy, move_duration=0.22, cancel_event=self._cancel_event)  # type: ignore[attr-defined]
                    )
                else:
                    self._driver.send_shortcut("ctrl+l")
                    used_visible_bar = True
                if self._cancel_event.is_set():
                    return DesktopActionResult(
                        False,
                        "navigate",
                        f"Cancelled navigation to {clean_url}.",
                        {"browser_opened": True, "website_loaded": False, "cancelled": True, "url": clean_url},
                    )
                if used_visible_bar:
                    self._driver.send_shortcut("ctrl+a")
                    self._driver.send_unicode_text(clean_url)
                    self._driver.send_shortcut("enter")
                    time.sleep(0.25)

        if not used_visible_bar:
            res = self._quick_actions.open_chrome(clean_url) if use_chrome else self._quick_actions.open_browser(clean_url)
            if not res.success:
                return DesktopActionResult(
                    False,
                    "navigate",
                    res.message,
                    {"browser_opened": False, "website_loaded": False, "url": clean_url},
                )

        if not wait_for_load or self._cancel_event.is_set():
            return DesktopActionResult(
                not self._cancel_event.is_set(),
                "navigate",
                "Navigation cancelled by user." if self._cancel_event.is_set() else f"Navigated Chrome to {clean_url}.",
                {
                    "browser_opened": True,
                    "website_loaded": False,
                    "url": clean_url,
                    "cancelled": self._cancel_event.is_set(),
                },
            )

        raw_host = (parsed.hostname or "").lower()
        raw_port = str(parsed.port) if parsed.port else ""
        host_tokens = [
            tok
            for tok in re.split(r"[^a-z0-9]+", parsed.netloc.lower())
            if tok and len(tok) >= 3 and tok not in {"www", "com", "org", "net", "ai", "io"}
        ]
        # Preserve exact IP/localhost matching without letting single-digit octets ('0','1') false-match titles
        if raw_host and raw_host not in host_tokens:
            host_tokens.append(raw_host)
        loaded_title = ""
        observed_url = ""
        website_loaded = False
        login_required = False
        connection_error = ""
        direct_fallback_sent = not used_visible_bar
        nav_started_mono = time.monotonic()
        deadline = nav_started_mono + max(0.5, float(timeout_sec))
        get_url_fn = getattr(self._driver, "get_browser_url", None)

        while True:
            if self._cancel_event.is_set():
                return self._finalize_automation_result(
                    DesktopActionResult(
                        False,
                        "navigate",
                        f"Cancelled while waiting for {clean_url} to load.",
                        {"browser_opened": True, "website_loaded": False, "cancelled": True, "url": clean_url, "action_status": ActionStatus.ACTION_FAILED.value},
                        status=ActionStatus.ACTION_FAILED.value,
                    )
                )

            if callable(get_url_fn):
                try:
                    observed_url = str(get_url_fn("Chrome") or "").strip()
                except Exception:
                    observed_url = ""

            obs_low = observed_url.lower()
            if obs_low and not obs_low.startswith(("http://", "https://")):
                obs_low = f"http://{obs_low}"
            url_matched = bool(
                obs_low
                and raw_host
                and raw_host in obs_low
                and (not raw_port or f":{raw_port}" in obs_low)
            )

            windows = self._driver.list_windows()
            _REAL_BROWSER_PROCS = {"chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "opera.exe"}
            browser_wins = [
                w
                for w in windows
                if (
                    (getattr(w, "process_name", "") or "").lower() in _REAL_BROWSER_PROCS
                    or (
                        not (getattr(w, "process_name", "") or "")
                        and any(b in w.title.lower() for b in ("google chrome", "microsoft edge", "mozilla firefox", "brave", "opera"))
                    )
                    or (
                        not (getattr(w, "process_name", "") or "")
                        and _is_browser_window(w.title, w.class_name)
                        and "antigravity" not in w.title.lower()
                        and "orbit ai" not in w.title.lower()
                    )
                )
            ]
            matched: WindowSummary | None = None
            for win in browser_wins:
                low_t = re.sub(r"\s*[-–—]\s*(?:google\s+chrome|microsoft\s+edge)$", "", win.title.lower()).strip()
                if any(tok in low_t for tok in host_tokens):
                    matched = win
                    break
            if matched is None and browser_wins:
                matched = browser_wins[0]

            if matched is not None:
                loaded_title = matched.title
                low_t = loaded_title.lower()
                page_title = re.sub(r"\s*[-–—]\s*(?:google\s+chrome|microsoft\s+edge)$", "", low_t).strip()
                host_matched = url_matched or (any(tok in page_title for tok in host_tokens) if host_tokens else False)
                placeholder_page = page_title in {"", "untitled", "new tab", "chrome"} or (
                    page_title == "google" and "google" not in host_tokens
                )
                is_local_target = raw_host in {"localhost", "127.0.0.1"}
                # Always inspect active browser page for network/localhost refusal errors immediately
                if is_local_target or not placeholder_page:
                    probe_texts = self._driver.inspect_window_texts(loaded_title)
                    connection_error = _detect_browser_connection_error(probe_texts, title=loaded_title)
                    if connection_error:
                        return self._finalize_automation_result(
                            DesktopActionResult(
                                False,
                                "navigate",
                                f"Opened Chrome and navigated to {clean_url}, but the page failed to load: {connection_error}",
                                {
                                    "browser_opened": True,
                                    "website_loaded": False,
                                    "connection_error": True,
                                    "window_title": loaded_title,
                                    "observed_url": observed_url,
                                    "url": clean_url,
                                    "action_status": ActionStatus.ACTION_FAILED.value,
                                },
                                status=ActionStatus.ACTION_FAILED.value,
                            )
                        )
                else:
                    probe_texts = []

                is_settled = host_matched or (
                    not placeholder_page
                    and "loading" not in page_title
                    and not is_local_target
                    and "google" not in host_tokens
                    and not any(t in clean_url.lower() for t in ("youtube", "gmail", "chatgpt", "github"))
                )
                if is_settled:
                    texts = probe_texts if probe_texts else self._driver.inspect_window_texts(loaded_title)
                    connection_error = _detect_browser_connection_error(texts, title=loaded_title)
                    if connection_error:
                        return self._finalize_automation_result(
                            DesktopActionResult(
                                False,
                                "navigate",
                                f"Opened Chrome and navigated to {clean_url}, but the page failed to load: {connection_error}",
                                {
                                    "browser_opened": True,
                                    "website_loaded": False,
                                    "connection_error": True,
                                    "window_title": loaded_title,
                                    "observed_url": observed_url,
                                    "url": clean_url,
                                    "action_status": ActionStatus.ACTION_FAILED.value,
                                },
                                status=ActionStatus.ACTION_FAILED.value,
                            )
                        )
                    login_required = _detect_login_required(texts, title=loaded_title)
                    if host_matched or login_required:
                        website_loaded = True
                        break

            if (
                not direct_fallback_sent
                and use_chrome
                and (time.monotonic() - nav_started_mono) >= min(1.2, max(0.3, float(timeout_sec) * 0.4))
            ):
                direct_fallback_sent = True
                self._quick_actions.open_chrome(clean_url)

            if time.monotonic() >= deadline:
                break
            if self._sleep_cancelable(0.35):
                return self._finalize_automation_result(
                    DesktopActionResult(
                        False,
                        "navigate",
                        f"Cancelled while waiting for {clean_url} to load.",
                        {"browser_opened": True, "website_loaded": False, "cancelled": True, "url": clean_url, "action_status": ActionStatus.ACTION_FAILED.value},
                        status=ActionStatus.ACTION_FAILED.value,
                    )
                )

        stage_msg = (
            f"Opened Google Chrome and loaded '{loaded_title}'"
            + (f" ({observed_url})." if observed_url else ".")
            if website_loaded and loaded_title
            else f"Launched Chrome for {clean_url} (page load not yet verified)."
        )
        if login_required:
            stage_msg += " Website appears to require login/authentication."
        st = ActionStatus.SUCCESS_VERIFIED if website_loaded else ActionStatus.ACTION_SENT_NOT_VERIFIED
        return self._finalize_automation_result(
            DesktopActionResult(
                True,
                "navigate",
                stage_msg,
                {
                    "browser_opened": True,
                    "website_loaded": website_loaded,
                    "login_required": login_required,
                    "window_title": loaded_title,
                    "observed_url": observed_url,
                    "url": clean_url,
                    "action_status": st.value,
                },
                status=st.value,
            )
        )

    def interact(
        self,
        window_title: str,
        action: str,
        text: str = "",
        control_name: str = "",
        control_type: str = "",
        target_control_name: str = "",
        shortcut: str = "",
        url: str = "",
        direction: str = "down",
        amount: int = 3,
        button: str = "left",
        double_click: bool = False,
        start_x: int | None = None,
        start_y: int | None = None,
        end_x: int | None = None,
        end_y: int | None = None,
        press_enter: bool = False,
        replace_existing: bool = False,
        speed: str = "normal",
        timeout_sec: float = 8.0,
    ) -> DesktopActionResult:
        self.reset_cancel()
        act = action.strip().lower()
        self.set_automation_state(AutomationState.EXECUTING, f"Executing desktop action '{act}'...")
        if act == "navigate":
            target_url = url or text
            use_chrome = "edge" not in window_title.lower() and "firefox" not in window_title.lower()
            return self.navigate_browser(target_url, use_chrome=use_chrome, timeout_sec=timeout_sec)

        if act == "refresh":
            return self.manage_browser_tabs("refresh", timeout_sec=timeout_sec)

        if act == "focus":
            effective = self._resolve_effective_window(window_title)
            if not effective:
                return DesktopActionResult(
                    False,
                    "focus",
                    "No external target window specified or active.",
                    {"action_status": ActionStatus.TARGET_NOT_FOUND.value},
                    status=ActionStatus.TARGET_NOT_FOUND.value,
                )
            win = self._driver.focus_window(effective)
            if win is None:
                return DesktopActionResult(
                    False,
                    "focus",
                    f"No visible window matching '{effective}' found.",
                    {"action_status": ActionStatus.WINDOW_NOT_ACCESSIBLE.value},
                    status=ActionStatus.WINDOW_NOT_ACCESSIBLE.value,
                )
            self._update_target_context(win, app_name=effective)
            fg_ok = self._verify_window_foreground(effective, win)
            return DesktopActionResult(
                fg_ok,
                "focus",
                f"Focused window '{win.title}'." if fg_ok else f"I attempted to focus '{win.title}', but I couldn't verify foreground activation.",
                {
                    "title": win.title,
                    "foreground_verified": fg_ok,
                    "action_status": ActionStatus.SUCCESS_VERIFIED.value if fg_ok else ActionStatus.ACTION_SENT_NOT_VERIFIED.value,
                },
                status=ActionStatus.SUCCESS_VERIFIED.value if fg_ok else ActionStatus.ACTION_SENT_NOT_VERIFIED.value,
            )

        if act == "click":
            if not control_name.strip():
                return DesktopActionResult(
                    False,
                    "click",
                    "Control name is required for UI click.",
                    {"action_status": ActionStatus.ACTION_FAILED.value},
                    status=ActionStatus.ACTION_FAILED.value,
                )
            effective = self._resolve_effective_window(window_title)
            if not effective:
                return DesktopActionResult(
                    False,
                    "click",
                    "No external target window is currently selected for clicking.",
                    {"action_status": ActionStatus.TARGET_NOT_FOUND.value},
                    status=ActionStatus.TARGET_NOT_FOUND.value,
                )
            win = self._driver.focus_window(effective)
            if win is None:
                return DesktopActionResult(
                    False,
                    "click",
                    f"Target application window '{effective}' is not available or accessible.",
                    {"action_status": ActionStatus.WINDOW_NOT_ACCESSIBLE.value},
                    status=ActionStatus.WINDOW_NOT_ACCESSIBLE.value,
                )
            self._update_target_context(win, app_name=effective, element_name=control_name)
            find_click = self._driver.find_and_click
            try:
                ok, msg = find_click(
                    win.title,
                    control_name=control_name,
                    control_type=control_type,
                    button=button,
                    double_click=double_click,
                    cancel_event=self._cancel_event,
                )
            except TypeError:
                ok, msg = find_click(win.title, control_name=control_name, control_type=control_type)
            if not ok and ("recent" in control_name.lower() or "sidebar" in control_name.lower()) and _is_browser_window(win.title, getattr(win, "class_name", "")):
                cg_res = self.interact_chatgpt_ui(control_name, window_title=win.title)
                if cg_res.success or cg_res.resolved_status == ActionStatus.ACTION_SENT_NOT_VERIFIED:
                    return cg_res
            status_val = ActionStatus.SUCCESS_VERIFIED.value if ok else ActionStatus.ELEMENT_NOT_FOUND.value
            return DesktopActionResult(
                ok,
                "click",
                msg,
                {"window_title": win.title, "control": control_name, "action_status": status_val},
                status=status_val,
            )

        if act == "drag":
            drag_fn = getattr(self._driver, "drag_and_drop", None)
            if drag_fn is None:
                return DesktopActionResult(False, "drag", "Current desktop driver does not support visible mouse drag-and-drop.")
            sx, sy, ex, ey = start_x, start_y, end_x, end_y
            src_label, dst_label = "start", "destination"
            if (sx is None or sy is None or ex is None or ey is None) and control_name.strip() and target_control_name.strip():
                find_center = getattr(self._driver, "find_control_center", None)
                if find_center is not None:
                    c1 = find_center(window_title, control_name, control_type)
                    c2 = find_center(window_title, target_control_name, "")
                    if c1 is None:
                        return DesktopActionResult(False, "drag", f"Could not locate source control '{control_name}' in '{window_title}'.")
                    if c2 is None:
                        return DesktopActionResult(False, "drag", f"Could not locate target control '{target_control_name}' in '{window_title}'.")
                    sx, sy, src_label = c1
                    ex, ey, dst_label = c2
            if sx is None or sy is None or ex is None or ey is None:
                return DesktopActionResult(
                    False,
                    "drag",
                    "Drag requires either (control_name + target_control_name) or valid (start_x, start_y, end_x, end_y).",
                )
            self._driver.focus_window(window_title)
            try:
                completed = bool(drag_fn(int(sx), int(sy), int(ex), int(ey), cancel_event=self._cancel_event))
            except ValueError as exc:
                return DesktopActionResult(False, "drag", str(exc))
            if not completed:
                return DesktopActionResult(False, "drag", "Drag-and-drop cancelled before completion.", {"cancelled": True})
            return DesktopActionResult(
                True,
                "drag",
                f"Dragged visibly from {src_label} ({sx}, {sy}) to {dst_label} ({ex}, {ey}) in '{window_title}'.",
                {"start": (int(sx), int(sy)), "end": (int(ex), int(ey))},
            )

        if act == "type":
            if not text:
                return DesktopActionResult(
                    False,
                    "type",
                    "Text to type cannot be empty.",
                    {"action_status": ActionStatus.ACTION_FAILED.value},
                    status=ActionStatus.ACTION_FAILED.value,
                )

            effective_win = self._resolve_effective_window(window_title) or str(self._driver.get_active_window_title() or "")
            if not effective_win:
                return DesktopActionResult(
                    False,
                    "type",
                    "No active external target window is selected for typing.",
                    {"action_status": ActionStatus.TARGET_NOT_FOUND.value},
                    status=ActionStatus.TARGET_NOT_FOUND.value,
                )

            deadline = time.monotonic() + max(0.2, float(timeout_sec))
            last_detail: dict[str, Any] = {}
            while True:
                if self._cancel_event.is_set():
                    return DesktopActionResult(
                        False,
                        "type",
                        "Typing cancelled by user before completion.",
                        {"cancelled": True, "sent": False, "action_status": ActionStatus.ACTION_FAILED.value},
                        status=ActionStatus.ACTION_FAILED.value,
                    )

                if hasattr(self._driver, "find_and_type_detailed"):
                    detail = self._driver.find_and_type_detailed(  # type: ignore[attr-defined]
                        window_query=effective_win,
                        text=text,
                        control_name=control_name,
                        control_type=control_type,
                        replace_existing=replace_existing,
                        press_enter=press_enter,
                    )
                else:
                    ok, msg = self._driver.find_and_type(
                        window_query=effective_win,
                        text=text,
                        control_name=control_name,
                        control_type=control_type,
                        replace_existing=replace_existing,
                        press_enter=press_enter,
                    )
                    detail = {
                        "success": ok,
                        "browser_opened": True,
                        "website_loaded": ok,
                        "login_required": False,
                        "input_located": ok,
                        "text_entered": ok,
                        "text_verified": ok,
                        "sent": bool(ok and press_enter),
                        "window_title": effective_win,
                        "action_status": ActionStatus.SUCCESS_VERIFIED.value if ok else ActionStatus.ELEMENT_NOT_FOUND.value,
                        "message": msg,
                    }

                last_detail = detail
                if detail.get("success"):
                    st_ok = str(detail.get("action_status") or ActionStatus.SUCCESS_VERIFIED.value)
                    return self._finalize_automation_result(
                        DesktopActionResult(True, "type", str(detail.get("message", "")), detail, status=st_ok)
                    )

                # Stop retrying immediately if we already reached a clear login wall or failed readback after typing
                if detail.get("login_required") or detail.get("text_entered"):
                    st_fail = str(
                        detail.get("action_status")
                        or (ActionStatus.ACTION_SENT_NOT_VERIFIED.value if detail.get("text_entered") else ActionStatus.ACTION_FAILED.value)
                    )
                    return self._finalize_automation_result(
                        DesktopActionResult(False, "type", str(detail.get("message", "")), detail, status=st_fail)
                    )

                # If window exists on a stub driver without loading state, only retry if time remains
                if time.monotonic() >= deadline or not _is_browser_window(effective_win, str(detail.get("window_title", ""))):
                    break

                if self._sleep_cancelable(0.45):
                    return self._finalize_automation_result(
                        DesktopActionResult(
                            False,
                            "type",
                            "Typing cancelled by user.",
                            {"cancelled": True, "sent": False, "action_status": ActionStatus.ACTION_FAILED.value},
                            status=ActionStatus.ACTION_FAILED.value,
                        )
                    )

            st_final = str(
                last_detail.get("action_status")
                or (ActionStatus.ELEMENT_NOT_FOUND.value if last_detail.get("website_loaded", True) else ActionStatus.WINDOW_NOT_ACCESSIBLE.value)
            )
            return self._finalize_automation_result(
                DesktopActionResult(
                    False,
                    "type",
                    str(last_detail.get("message", f"Could not enter text into '{effective_win}'.")),
                    last_detail,
                    status=st_final,
                )
            )

        if act == "shortcut":
            norm = normalize_shortcut(shortcut)
            if norm not in ALLOWED_SHORTCUTS:
                return DesktopActionResult(
                    False,
                    "shortcut",
                    f"Keyboard shortcut '{shortcut}' is not in the safe UI allow-list.",
                    {"failure_stage": "validation", "shortcut": shortcut},
                )
            res = self.press_shortcut(norm, window_title=window_title)
            return res

        if act == "scroll":
            dir_norm = direction.strip().lower().replace("-", "_").replace(" ", "_")
            if dir_norm not in {"up", "down", "top", "bottom", "page_up", "page_down"}:
                return DesktopActionResult(
                    False,
                    "scroll",
                    f"Unsupported scroll direction '{direction}'. Use 'up', 'down', 'top', 'bottom', 'page_up', or 'page_down'.",
                )
            return self.scroll_element(
                window_title=window_title,
                direction=dir_norm,
                amount=amount,
                container_name=control_name,
                speed=speed,
            )

        return DesktopActionResult(False, act, f"Unsupported desktop action '{action}'.")

    def prepare_email_draft(
        self,
        recipient: str,
        body: str,
        subject: str = "",
        service: str = "",
    ) -> DesktopActionResult:
        """Open webmail compose prefilled with draft content, verify fields via UIA, and NEVER send."""
        clean_to = recipient.strip()
        clean_body = body.strip()
        clean_subject = subject.strip()
        if not _EMAIL_RE.match(clean_to):
            return DesktopActionResult(False, "prepare_email_draft", f"Invalid recipient email address: '{recipient}'.")
        if not clean_body:
            return DesktopActionResult(False, "prepare_email_draft", "Email draft body cannot be empty.")

        svc = (service or self.preferred_email_service or "gmail").strip().lower()
        if svc in {"outlook", "outlook_web"}:
            compose_url = (
                "https://outlook.live.com/mail/0/deeplink/compose"
                f"?to={quote(clean_to)}&subject={quote(clean_subject)}&body={quote(clean_body)}"
            )
            expected_window = "Outlook"
        else:
            svc = "gmail"
            compose_url = (
                "https://mail.google.com/mail/?view=cm&fs=1"
                f"&to={quote(clean_to)}&su={quote(clean_subject)}&body={quote(clean_body)}"
            )
            expected_window = "Gmail"

        nav = self.navigate_browser(compose_url, use_chrome=True, wait_for_load=True, timeout_sec=8.0)
        if not nav.success:
            return DesktopActionResult(False, "prepare_email_draft", nav.message)

        texts: list[str] = []
        active_title = ""
        for _ in range(6):
            if self._cancel_event.is_set():
                return DesktopActionResult(False, "prepare_email_draft", "Email draft preparation cancelled.")
            active_title = self._driver.get_active_window_title()
            texts = self._driver.inspect_window_texts("Chrome")
            joined = "\n".join([active_title, *texts]).lower()
            if _detect_login_required(texts, title=active_title) and clean_to.lower() not in joined:
                return DesktopActionResult(
                    False,
                    "prepare_email_draft",
                    f"Opened {expected_window}, but browser sign-in/authentication is required first. "
                    "Please log in to your account in Chrome before preparing drafts.",
                    {"auth_required": True, "window_title": active_title},
                )
            if clean_to.lower() in joined or "compose" in joined or "new message" in joined or "message body" in joined:
                break
            if self._sleep_cancelable(0.35):
                return DesktopActionResult(False, "prepare_email_draft", "Email draft preparation cancelled.")

        joined_all = "\n".join([active_title, *texts]).lower()
        recipient_verified = clean_to.lower() in joined_all
        body_snippet = clean_body.splitlines()[0].strip().lower()[:24]
        body_verified = bool(body_snippet and body_snippet in joined_all)

        if not recipient_verified:
            to_ok, _ = self._driver.find_and_type("Chrome", clean_to, control_name="To", press_enter=True)
            if to_ok:
                recipient_verified = True
        if clean_subject and clean_subject.lower() not in joined_all:
            self._driver.find_and_type("Chrome", clean_subject, control_name="Subject")
        if not body_verified:
            b_ok, _ = self._driver.find_and_type("Chrome", clean_body, control_name="Message Body")
            if b_ok:
                body_verified = True

        if not recipient_verified:
            return DesktopActionResult(
                False,
                "prepare_email_draft",
                f"Opened {expected_window} compose tab, but could not verify recipient '{clean_to}' in Chrome's "
                "UI Automation controls (confirm login and Chrome focus).",
                {"recipient": clean_to, "verified": False, "window_title": active_title},
            )

        return DesktopActionResult(
            True,
            "prepare_email_draft",
            f"Prepared {expected_window} draft to {clean_to} (recipient and draft verified; NOT sent). "
            "Ask explicitly if you want ORBIT to send it.",
            {
                "service": svc,
                "recipient": clean_to,
                "subject": clean_subject,
                "body": clean_body,
                "recipient_verified": recipient_verified,
                "body_verified": body_verified,
                "sent": False,
            },
        )

    def send_email_draft(self, recipient: str) -> DesktopActionResult:
        """Click the Compose Send button ONLY after explicit user confirmation."""
        clean_to = recipient.strip()
        if not _EMAIL_RE.match(clean_to):
            return DesktopActionResult(False, "send_email", f"Invalid recipient email address: '{recipient}'.")

        texts = self._driver.inspect_window_texts("Chrome")
        joined = "\n".join(texts).lower()
        if clean_to.lower() not in joined:
            return DesktopActionResult(
                False,
                "send_email",
                f"Refused to send: could not verify recipient '{clean_to}' in an open Chrome compose window.",
            )

        ok, msg = self._driver.find_and_click("Chrome", control_name="Send", control_type="Button")
        if not ok:
            return DesktopActionResult(False, "send_email", f"Could not trigger Send button via UI Automation: {msg}")
        return DesktopActionResult(
            True,
            "send_email",
            f"Confirmed and clicked Send for email draft to {clean_to}.",
            {"recipient": clean_to, "sent": True},
        )

    def _inspect_player(self) -> dict[str, Any]:
        fn = getattr(self._driver, "inspect_youtube_player_state", None)
        if callable(fn):
            try:
                res = fn("Chrome")
                if isinstance(res, dict):
                    return res
            except Exception:
                pass
        texts = self._driver.inspect_window_texts("Chrome")
        title = self._driver.get_active_window_title()
        return analyze_youtube_player_snapshot(title, texts, texts)

    def play_youtube_song(self, query: str, timeout_sec: float = 12.0) -> DesktopActionResult:
        """Open Chrome, search YouTube, visibly click a non-ad result, and verify real playback."""
        self.reset_cancel()
        clean_query = _clean_youtube_query(query) or "music"
        search_url = f"https://www.youtube.com/results?search_query={quote_plus(clean_query)}"

        nav = self.navigate_browser(
            search_url,
            use_chrome=True,
            wait_for_load=True,
            timeout_sec=min(max(timeout_sec, 6.0), 12.0),
        )
        if not nav.success:
            return DesktopActionResult(False, "play_youtube_song", nav.message, {"query": clean_query})

        if self._cancel_event.is_set():
            return DesktopActionResult(False, "play_youtube_song", "YouTube playback cancelled by user.")

        # Check early offline / sign-in blockers before searching DOM/UIA
        state = self._inspect_player()
        if state.get("blocker"):
            return DesktopActionResult(
                False,
                "play_youtube_song",
                str(state.get("blocker_message") or "YouTube blocked playback."),
                {"query": clean_query, **state},
            )

        # Wait up to 4.5s for search result links to populate and click top non-ad music video
        clicked_title = ""
        click_meta: dict[str, Any] = {}
        click_err = ""
        click_deadline = time.monotonic() + 4.5
        while time.monotonic() < click_deadline:
            if self._cancel_event.is_set():
                return DesktopActionResult(False, "play_youtube_song", "YouTube playback cancelled by user.")
            click_fn = getattr(self._driver, "find_and_click_youtube_video", None)
            if callable(click_fn):
                ok, info, meta = click_fn(clean_query, window_query="Chrome")
                if ok:
                    clicked_title = info
                    click_meta = dict(meta or {})
                    break
                if isinstance(meta, dict) and meta.get("blocker"):
                    return DesktopActionResult(
                        False,
                        "play_youtube_song",
                        info,
                        {"query": clean_query, **meta},
                    )
                click_err = info
            else:
                ok, info = self._driver.find_and_click("Chrome", control_name=clean_query, control_type="Link")
                if ok:
                    clicked_title = clean_query
                    break
                click_err = info
            if self._sleep_cancelable(0.45):
                return DesktopActionResult(False, "play_youtube_song", "YouTube playback cancelled by user.")

        if not clicked_title:
            return DesktopActionResult(
                False,
                "play_youtube_song",
                click_err or f"Opened YouTube search for '{clean_query}', but could not locate a playable video result.",
                {"query": clean_query, "playing": False, "search_loaded": True},
            )

        # Wait for watch page to load and verify actual playback state (skip skippable ad or press Play if paused)
        verify_deadline = time.monotonic() + 7.0
        last_state: dict[str, Any] = {}
        attempted_resume = False
        while time.monotonic() < verify_deadline:
            if self._cancel_event.is_set():
                return DesktopActionResult(False, "play_youtube_song", "YouTube playback cancelled by user.")
            if self._sleep_cancelable(0.55):
                return DesktopActionResult(False, "play_youtube_song", "YouTube playback cancelled by user.")
            last_state = self._inspect_player()
            if last_state.get("blocker"):
                return DesktopActionResult(
                    False,
                    "play_youtube_song",
                    str(last_state.get("blocker_message") or "YouTube blocked video playback."),
                    {"query": clean_query, "clicked_title": clicked_title, **last_state},
                )
            if last_state.get("ad_playing") and last_state.get("skip_button"):
                self._driver.find_and_click("Chrome", control_name=str(last_state["skip_button"]), control_type="Button")
                continue
            if last_state.get("playing"):
                title_now = str(last_state.get("window_title") or clicked_title).removesuffix(" - Google Chrome")
                return DesktopActionResult(
                    True,
                    "play_youtube_song",
                    f"Opened Chrome, selected '{clicked_title}', and verified YouTube playback started ({title_now}).",
                    {
                        "query": clean_query,
                        "video_title": clicked_title,
                        "window_title": title_now,
                        "playing": True,
                        "paused": False,
                        **click_meta,
                    },
                )
            if last_state.get("paused") and not attempted_resume:
                attempted_resume = True
                play_btn = str(last_state.get("play_button") or "Play")
                ok_play, _ = self._driver.find_and_click("Chrome", control_name=play_btn, control_type="Button")
                if not ok_play:
                    self._driver.send_shortcut("k")

        if last_state.get("ad_playing"):
            return DesktopActionResult(
                False,
                "play_youtube_song",
                f"Selected '{clicked_title}' on YouTube, but a pre-roll advertisement is currently playing before the song.",
                {"query": clean_query, "video_title": clicked_title, "playing": False, **last_state},
            )
        if last_state.get("paused"):
            return DesktopActionResult(
                False,
                "play_youtube_song",
                f"Opened '{clicked_title}' on YouTube, but Chrome kept the player paused (autoplay/interaction may be required).",
                {"query": clean_query, "video_title": clicked_title, "playing": False, **last_state},
            )
        return DesktopActionResult(
            False,
            "play_youtube_song",
            f"Clicked '{clicked_title}' on YouTube, but could not verify active playback yet.",
            {"query": clean_query, "video_title": clicked_title, "playing": False, **last_state},
        )

    def control_youtube_playback(self, action: str, query: str = "") -> DesktopActionResult:
        """Control YouTube playback visibly in Chrome: play_song, pause, resume, next, previous, volume_up, volume_down, stop."""
        self.reset_cancel()
        act = action.strip().lower()
        if act == "play_song":
            return self.play_youtube_song(query)

        win = self._driver.focus_window("Chrome")
        if win is None:
            return DesktopActionResult(
                False,
                "youtube_control",
                "Chrome with an active YouTube tab is not open.",
                {"action": act},
            )

        state = self._inspect_player()
        if state.get("blocker"):
            return DesktopActionResult(
                False,
                "youtube_control",
                str(state.get("blocker_message") or "YouTube is currently blocked."),
                {"action": act, **state},
            )

        if act in {"pause", "stop"}:
            if state.get("paused") and not state.get("playing"):
                return DesktopActionResult(
                    True,
                    "youtube_control",
                    "YouTube playback is already paused.",
                    {"action": act, "playing": False, "paused": True, "window_title": win.title},
                )
            pause_name = str(state.get("pause_button") or "Pause")
            ok, _ = self._driver.find_and_click("Chrome", control_name=pause_name, control_type="Button")
            if not ok:
                self._driver.send_shortcut("k")
            self._sleep_cancelable(0.35)
            after = self._inspect_player()
            paused_now = bool(after.get("paused") or not after.get("playing"))
            if paused_now:
                return DesktopActionResult(
                    True,
                    "youtube_control",
                    "Paused YouTube playback." if act == "pause" else "Stopped YouTube playback.",
                    {"action": act, "playing": False, "paused": True, "window_title": after.get("window_title", win.title)},
                )
            return DesktopActionResult(
                False,
                "youtube_control",
                "Triggered pause, but YouTube still appears to be playing.",
                {"action": act, **after},
            )

        if act == "resume":
            if state.get("playing") and not state.get("paused"):
                return DesktopActionResult(
                    True,
                    "youtube_control",
                    "YouTube video is already playing.",
                    {"action": act, "playing": True, "paused": False, "window_title": win.title},
                )
            play_name = str(state.get("play_button") or "Play")
            ok, _ = self._driver.find_and_click("Chrome", control_name=play_name, control_type="Button")
            if not ok:
                self._driver.send_shortcut("k")
            self._sleep_cancelable(0.45)
            after = self._inspect_player()
            if after.get("blocker"):
                return DesktopActionResult(
                    False,
                    "youtube_control",
                    str(after.get("blocker_message") or "YouTube blocked playback."),
                    {"action": act, **after},
                )
            if after.get("playing") or (
                ok and not after.get("paused") and not after.get("play_button") and not after.get("pause_button")
            ):
                return DesktopActionResult(
                    True,
                    "youtube_control",
                    "Resumed YouTube playback.",
                    {"action": act, "playing": True, "paused": False, "window_title": after.get("window_title", win.title)},
                )
            return DesktopActionResult(
                False,
                "youtube_control",
                "Could not confirm YouTube resumed playback.",
                {"action": act, **after},
            )

        if act == "next":
            next_name = str(state.get("next_button") or "Next")
            ok, _ = self._driver.find_and_click("Chrome", control_name=next_name, control_type="Button")
            if not ok:
                self._driver.send_shortcut("shift+n")
            self._sleep_cancelable(0.75)
            after = self._inspect_player()
            if after.get("blocker"):
                return DesktopActionResult(
                    False,
                    "youtube_control",
                    str(after.get("blocker_message") or "Next video is blocked."),
                    {"action": act, **after},
                )
            return DesktopActionResult(
                True,
                "youtube_control",
                f"Switched to the next YouTube video ({after.get('window_title', win.title)}).",
                {"action": act, "playing": bool(after.get("playing", False)), "window_title": after.get("window_title", win.title)},
            )

        if act == "previous":
            prev_name = str(state.get("prev_button") or "Previous")
            ok, _ = self._driver.find_and_click("Chrome", control_name=prev_name, control_type="Button")
            if not ok:
                self._driver.send_shortcut("alt+left")
            self._sleep_cancelable(0.75)
            after = self._inspect_player()
            if after.get("blocker"):
                return DesktopActionResult(
                    False,
                    "youtube_control",
                    str(after.get("blocker_message") or "Previous video is blocked."),
                    {"action": act, **after},
                )
            return DesktopActionResult(
                True,
                "youtube_control",
                f"Navigated to the previous YouTube video ({after.get('window_title', win.title)}).",
                {"action": act, "playing": bool(after.get("playing", False)), "window_title": after.get("window_title", win.title)},
            )

        if act in {"volume_up", "volume_down"}:
            direction = "up" if act == "volume_up" else "down"
            adj_fn = getattr(self._driver, "adjust_youtube_volume", None)
            if callable(adj_fn):
                ok, msg = adj_fn(direction, window_query="Chrome")
            else:
                self._driver.send_shortcut(direction)
                ok, msg = True, f"Sent YouTube volume {direction} command."
            return DesktopActionResult(ok, "youtube_control", msg, {"action": act})

        if act == "skip_forward":
            self._driver.send_shortcut("l")
            return DesktopActionResult(True, "youtube_control", "Skipped forward 10 seconds on YouTube.", {"action": act})

        if act == "skip_backward":
            self._driver.send_shortcut("j")
            return DesktopActionResult(True, "youtube_control", "Skipped backward 10 seconds on YouTube.", {"action": act})

        if act in {"scroll_down", "scroll_up"}:
            dir_norm = "up" if act == "scroll_up" else "down"
            scroll_fn = getattr(self._driver, "scroll_window", None)
            if callable(scroll_fn):
                ok, msg = scroll_fn("Chrome", direction=dir_norm, amount=4)
            else:
                self._driver.send_shortcut("pageup" if dir_norm == "up" else "pagedown")
                ok, msg = True, f"Scrolled {dir_norm} on YouTube."
            return DesktopActionResult(ok, "youtube_control", msg, {"action": act})

        return DesktopActionResult(False, "youtube_control", f"Unsupported YouTube control action '{action}'.")

    # ------------------------------------------------------------------
    # Universal Windows Desktop Automation API (Part 7.2)
    # ------------------------------------------------------------------

    @property
    def clipboard(self) -> WindowsClipboardService:
        """Return the underlying clipboard service."""
        return self._clipboard

    def inspect_active_window(self) -> DesktopActionResult:
        """Inspect the active foreground application, process, PID, window flags, and focused element."""
        inspect_fn = getattr(self._driver, "inspect_active_window", None)
        if callable(inspect_fn):
            info = inspect_fn()
            if isinstance(info, ActiveWindowInfo):
                data = info.to_dict()
            elif isinstance(info, dict):
                data = dict(info)
            else:
                data = {"title": str(info or "")}
        else:
            title = self._driver.get_active_window_title()
            focused = self.get_focused_element().details.get("element")
            data = {
                "title": title,
                "process_name": "",
                "pid": 0,
                "handle": 0,
                "class_name": "",
                "is_foreground": bool(title),
                "is_visible": bool(title),
                "is_minimized": False,
                "is_maximized": False,
                "focused_element": focused,
            }

        title = str(data.get("title") or "").strip()
        proc = str(data.get("process_name") or "").strip()
        pid = data.get("pid") or 0
        fe = data.get("focused_element")
        if not title and not proc:
            return DesktopActionResult(
                False,
                "inspect_active_window",
                "No active foreground application window was detected.",
                {"failure_stage": "focus_detection", **data},
            )

        proc_part = f" ({proc}, PID {pid})" if proc else ""
        focus_part = ""
        if isinstance(fe, dict) and (fe.get("name") or fe.get("control_type")):
            focus_part = f" Focused element: {fe.get('name') or fe.get('automation_id') or fe.get('control_type')} [{fe.get('control_type') or 'Control'}], editable={bool(fe.get('is_editable'))}."
        return DesktopActionResult(
            True,
            "inspect_active_window",
            f"Active application: '{title}'{proc_part}.{focus_part}",
            data,
        )

    def find_application(self, app_name: str) -> DesktopActionResult:
        """Discover whether an application is currently running, has a visible window, or is installed."""
        query = str(app_name or "").strip()
        if not query:
            return DesktopActionResult(False, "find_application", "Application name cannot be empty.")

        wins = self._driver.list_windows()
        hints = expand_app_process_hints(query)
        matched_win: WindowSummary | None = None
        for win in wins:
            t_low = win.title.lower()
            p_low = getattr(win, "process_name", "").lower()
            if "orbit" not in query.lower() and "orbit ai" in t_low:
                continue
            if query.lower() in t_low or (p_low and any(h == p_low or h in p_low for h in hints)):
                matched_win = win
                break

        running_procs = find_running_processes(query)
        entry = self._app_launcher.resolve_app(query)
        found = bool(matched_win or running_procs or entry)
        details = {
            "query": query,
            "running": bool(running_procs or matched_win),
            "processes": running_procs,
            "window_title": matched_win.title if matched_win else "",
            "window_handle": matched_win.handle if matched_win else 0,
            "process_name": (matched_win.process_name if matched_win and matched_win.process_name else (running_procs[0]["process_name"] if running_procs else "")),
            "installed_path": entry.target_path if entry else "",
            "installed_name": entry.name if entry else "",
        }
        if not found:
            return DesktopActionResult(False, "find_application", f"Could not find installed or running application '{query}'.", details)

        status_bits: list[str] = []
        if running_procs:
            status_bits.append(f"running ({len(running_procs)} process(es))")
        if matched_win:
            status_bits.append(f"window '{matched_win.title}'")
        if entry:
            status_bits.append(f"installed at '{entry.target_path}'")
        return DesktopActionResult(True, "find_application", f"Found '{query}': {', '.join(status_bits)}.", details)

    def _verify_window_foreground(self, query: str, win: WindowSummary | None) -> bool:
        if win is None:
            return False
        verify_fn = getattr(self._driver, "verify_foreground", None)
        if callable(verify_fn):
            try:
                return bool(verify_fn(win.handle))
            except Exception:
                pass
        active = self._driver.get_active_window_title().strip().lower()
        return bool(active and (win.title.lower() in active or query.strip().lower() in active))

    def activate_application(self, app_name: str) -> DesktopActionResult:
        """Bring an already-running application window to the foreground without launching duplicates."""
        query = str(app_name or "").strip()
        if not query:
            return DesktopActionResult(
                False,
                "activate_application",
                "Application name is required.",
                {"action_status": ActionStatus.TARGET_NOT_FOUND.value},
                status=ActionStatus.TARGET_NOT_FOUND.value,
            )

        win = self._driver.focus_window(query)
        diag = dict(getattr(self._driver, "_last_focus_diagnostics", {}) or {})
        if win is None:
            running = find_running_processes(query)
            if running:
                return DesktopActionResult(
                    False,
                    "activate_application",
                    f"Process '{running[0]['process_name']}' is running (PID {running[0]['pid']}), "
                    f"but no accessible desktop window for '{query}' could be brought to the foreground.",
                    {
                        "failure_stage": "focus_detection",
                        "action_status": ActionStatus.WINDOW_NOT_ACCESSIBLE.value,
                        "running": True,
                        "duplicate_launch_prevented": True,
                        "processes": running,
                        "diagnostics": diag,
                    },
                    status=ActionStatus.WINDOW_NOT_ACCESSIBLE.value,
                )
            return DesktopActionResult(
                False,
                "activate_application",
                f"Application '{query}' is not currently running or has no open window.",
                {
                    "failure_stage": "element_discovery",
                    "action_status": ActionStatus.APPLICATION_NOT_AVAILABLE.value,
                    "running": False,
                },
                status=ActionStatus.APPLICATION_NOT_AVAILABLE.value,
            )

        fg_verified = self._verify_window_foreground(query, win)
        self._update_target_context(win, app_name=query)
        status_code = ActionStatus.SUCCESS_VERIFIED if fg_verified else ActionStatus.ACTION_SENT_NOT_VERIFIED
        msg = (
            f"Activated '{win.title}' and verified it is in the foreground."
            if fg_verified
            else f"I attempted to activate '{win.title}', but I couldn't verify it reached the foreground."
        )
        return DesktopActionResult(
            fg_verified,
            "activate_application",
            msg,
            {
                "window_title": win.title,
                "handle": win.handle,
                "pid": getattr(win, "pid", 0),
                "process_name": getattr(win, "process_name", ""),
                "foreground_verified": fg_verified,
                "duplicate_launch_prevented": True,
                "diagnostics": diag,
                "action_status": status_code.value,
            },
            status=status_code.value,
        )

    def launch_application(self, app_name: str, timeout_sec: float = 12.0) -> DesktopActionResult:
        """Activate an existing application if already running; otherwise launch dynamically and verify startup."""
        self.reset_cancel()
        self.set_automation_state(AutomationState.EXECUTING, f"Launching application '{app_name}'...")
        query = str(app_name or "").strip()
        if not query:
            return DesktopActionResult(False, "launch_application", "Application name cannot be empty.")

        # 1. Check for existing window first to prevent duplicate instances
        existing = self._driver.focus_window(query)
        if existing is not None:
            self._update_target_context(existing, app_name=query)
            fg_ok = self._verify_window_foreground(query, existing)
            st = ActionStatus.SUCCESS_VERIFIED if fg_ok else ActionStatus.ACTION_SENT_NOT_VERIFIED
            return DesktopActionResult(
                fg_ok,
                "launch_application",
                (
                    f"'{existing.title}' is already open; brought its existing window to the foreground."
                    if fg_ok
                    else f"Found existing '{existing.title}', but couldn't verify it reached the foreground."
                ),
                {
                    "already_running": True,
                    "launched_new": False,
                    "window_title": existing.title,
                    "process_name": getattr(existing, "process_name", ""),
                    "foreground_verified": fg_ok,
                    "action_status": st.value,
                },
                status=st.value,
            )

        # 2. Check running processes even if window is hidden/minimized in another frame
        running_before = find_running_processes(query)
        if running_before:
            # Give UIA one more chance after brief wait; do NOT spawn a duplicate process!
            win_retry = self._driver.focus_window(query)
            if win_retry is not None:
                self._update_target_context(win_retry, app_name=query)
                fg_ok = self._verify_window_foreground(query, win_retry)
                st = ActionStatus.SUCCESS_VERIFIED if fg_ok else ActionStatus.ACTION_SENT_NOT_VERIFIED
                return DesktopActionResult(
                    fg_ok,
                    "launch_application",
                    (
                        f"Activated running '{win_retry.title}' without starting a duplicate instance."
                        if fg_ok
                        else f"Found running '{win_retry.title}', but couldn't verify it reached the foreground."
                    ),
                    {
                        "already_running": True,
                        "launched_new": False,
                        "duplicate_launch_prevented": True,
                        "window_title": win_retry.title,
                        "process_name": getattr(win_retry, "process_name", ""),
                        "foreground_verified": fg_ok,
                        "action_status": st.value,
                    },
                    status=st.value,
                )
            return DesktopActionResult(
                False,
                "launch_application",
                f"'{running_before[0]['process_name']}' is already running (PID {running_before[0]['pid']}), "
                f"so ORBIT did not start a duplicate instance, but its window could not be brought to the foreground.",
                {
                    "already_running": True,
                    "launched_new": False,
                    "duplicate_launch_prevented": True,
                    "failure_stage": "focus_detection",
                    "processes": running_before,
                    "action_status": ActionStatus.WINDOW_NOT_ACCESSIBLE.value,
                },
                status=ActionStatus.WINDOW_NOT_ACCESSIBLE.value,
            )

        # 3. Discover dynamically installed application and launch safely
        launch_res = self._app_launcher.launch(query)
        launch_data = dict(getattr(launch_res, "data", None) or getattr(launch_res, "details", None) or {})
        if not launch_res.success:
            return DesktopActionResult(
                False,
                "launch_application",
                launch_res.message,
                {"failure_stage": "element_discovery", "action_status": ActionStatus.APPLICATION_NOT_AVAILABLE.value, **launch_data},
                status=ActionStatus.APPLICATION_NOT_AVAILABLE.value,
            )

        # 4. Wait for process/window to appear and focus it
        deadline = time.monotonic() + max(1.0, float(timeout_sec))
        activated_win: WindowSummary | None = None
        while time.monotonic() <= deadline:
            if self._cancel_event.is_set():
                return DesktopActionResult(False, "launch_application", f"Cancelled waiting for '{query}' to open.", {"action_status": ActionStatus.ACTION_FAILED.value}, status=ActionStatus.ACTION_FAILED.value)
            activated_win = self._driver.focus_window(query)
            if activated_win is not None:
                break
            if self._sleep_cancelable(0.35):
                return DesktopActionResult(False, "launch_application", f"Cancelled waiting for '{query}' to open.", {"action_status": ActionStatus.ACTION_FAILED.value}, status=ActionStatus.ACTION_FAILED.value)

        running_after = find_running_processes(query)
        if activated_win is not None:
            self._update_target_context(activated_win, app_name=query)
            fg_ok = self._verify_window_foreground(query, activated_win)
            st = ActionStatus.SUCCESS_VERIFIED if fg_ok else ActionStatus.ACTION_SENT_NOT_VERIFIED
            return self._finalize_automation_result(
                DesktopActionResult(
                    True,
                    "launch_application",
                    (
                        f"Opened '{activated_win.title}' and verified it is active."
                        if fg_ok
                        else f"Opened '{activated_win.title}', but couldn't confirm it is in the foreground."
                    ),
                    {
                        "already_running": False,
                        "launched_new": True,
                        "window_title": activated_win.title,
                        "process_name": getattr(activated_win, "process_name", ""),
                        "foreground_verified": fg_ok,
                        "target_path": launch_data.get("target", ""),
                        "action_status": st.value,
                    },
                    status=st.value,
                )
            )

        if running_after:
            return DesktopActionResult(
                True,
                "launch_application",
                f"Launched '{query}' (process {running_after[0]['process_name']} running), though its window was not yet foreground-verified.",
                {
                    "already_running": False,
                    "launched_new": True,
                    "process_verified": True,
                    "foreground_verified": False,
                    "processes": running_after,
                    "target_path": launch_data.get("target", ""),
                    "action_status": ActionStatus.ACTION_SENT_NOT_VERIFIED.value,
                },
                status=ActionStatus.ACTION_SENT_NOT_VERIFIED.value,
            )

        return DesktopActionResult(
            False,
            "launch_application",
            f"Attempted to launch '{query}', but neither a running process nor an application window could be verified.",
            {"failure_stage": "result_verification", **launch_data},
        )

    def get_focused_element(self) -> DesktopActionResult:
        """Inspect the currently focused Windows UI Automation control."""
        fn = getattr(self._driver, "get_focused_element", None)
        if not callable(fn):
            return DesktopActionResult(
                False,
                "get_focused_element",
                "Current desktop driver does not support focused-element UI inspection.",
                {"failure_stage": "focus_detection", "element": None},
            )
        el = fn()
        if el is None:
            return DesktopActionResult(
                False,
                "get_focused_element",
                "No focused UI control was detected in the active window.",
                {"failure_stage": "focus_detection", "element": None},
            )
        data = el.to_dict() if isinstance(el, UIElementInfo) else dict(el)
        label = data.get("name") or data.get("automation_id") or data.get("control_type") or "control"
        return DesktopActionResult(
            True,
            "get_focused_element",
            f"Focused element: '{label}' ({data.get('control_type', 'Unknown')}, editable={data.get('is_editable')}).",
            {"element": data},
        )

    def enumerate_ui_elements(
        self,
        window_query: str = "",
        *,
        control_type: str = "",
        name_filter: str = "",
        include_offscreen: bool = False,
        offset: int = 0,
        limit: int = 60,
    ) -> DesktopActionResult:
        """Enumerate UI Automation elements cleanly with pagination and metadata."""
        fn = getattr(self._driver, "enumerate_ui_elements", None)
        if callable(fn):
            res = fn(
                window_query=window_query,
                control_type=control_type,
                name_filter=name_filter,
                include_offscreen=include_offscreen,
                offset=offset,
                limit=limit,
            )
            return DesktopActionResult(
                bool(res.get("success")),
                "enumerate_ui_elements",
                str(res.get("message") or ""),
                res,
            )

        texts = self._driver.inspect_window_texts(window_query)
        elements = [
            UIElementInfo(name=t, control_type="TextControl").to_dict()
            for t in texts[offset : offset + limit]
        ]
        return DesktopActionResult(
            bool(texts),
            "enumerate_ui_elements",
            f"Collected {len(elements)} text elements from '{window_query or 'active'}'.",
            {"success": bool(texts), "total": len(texts), "offset": offset, "limit": limit, "elements": elements},
        )

    def find_element(
        self,
        window_query: str = "",
        *,
        name: str = "",
        automation_id: str = "",
        control_type: str = "",
    ) -> DesktopActionResult:
        """Locate a specific UI Automation element by name, automation ID, or control type."""
        fn = getattr(self._driver, "find_element", None)
        if callable(fn):
            el = fn(
                window_query=window_query,
                name=name,
                automation_id=automation_id,
                control_type=control_type,
            )
            if el is None:
                return DesktopActionResult(
                    False,
                    "find_element",
                    f"Element '{name or automation_id or control_type}' not found in '{window_query or 'active'}'.",
                    {"failure_stage": "element_discovery", "element": None},
                )
            data = el.to_dict() if isinstance(el, UIElementInfo) else dict(el)
            return DesktopActionResult(
                True,
                "find_element",
                f"Found element '{data.get('name') or data.get('automation_id')}' ({data.get('control_type')}).",
                {"element": data},
            )

        enum_res = self.enumerate_ui_elements(
            window_query=window_query,
            control_type=control_type,
            name_filter=name or automation_id,
            limit=20,
        )
        items = enum_res.details.get("elements", [])
        if not items:
            return DesktopActionResult(False, "find_element", f"Element not found in '{window_query}'.", {"failure_stage": "element_discovery"})
        return DesktopActionResult(True, "find_element", f"Found matching element '{items[0].get('name', '')}'.", {"element": items[0]})

    def click_element(self, window_query: str, name: str, control_type: str = "") -> DesktopActionResult:
        """Visibly click a specific named UI element."""
        return self.interact(window_title=window_query, action="click", control_name=name, control_type=control_type)

    def type_text(
        self,
        text: str,
        *,
        window_title: str = "",
        replace_existing: bool = False,
        append: bool = False,
        press_enter: bool = False,
        strategy: str = "auto",
    ) -> DesktopActionResult:
        """Type text into the currently focused editable control (or target window)."""
        target_win = window_title.strip() or self._driver.get_active_window_title()
        if not target_win:
            return DesktopActionResult(
                False,
                "type_text",
                "No target or active foreground window was detected before typing.",
                {"failure_stage": "focus_detection"},
            )
        if strategy == "clipboard":
            return self.paste_clipboard_text(
                window_title=target_win,
                text=text,
                restore_clipboard=True,
                auto_submit=press_enter,
            )
        return self.interact(
            window_title=target_win,
            action="type",
            text=text,
            replace_existing=bool(replace_existing and not append),
            press_enter=press_enter,
        )

    def type_into_element(
        self,
        window_title: str,
        text: str,
        *,
        control_name: str = "",
        control_type: str = "",
        replace_existing: bool = False,
        append: bool = False,
        press_enter: bool = False,
    ) -> DesktopActionResult:
        """Focus an explicit UI element and enter text with UIA readback verification."""
        return self.interact(
            window_title=window_title,
            action="type",
            text=text,
            control_name=control_name,
            control_type=control_type,
            replace_existing=bool(replace_existing and not append),
            press_enter=press_enter,
        )

    def replace_element_text(
        self,
        window_title: str,
        text: str,
        *,
        control_name: str = "",
        control_type: str = "",
        press_enter: bool = False,
    ) -> DesktopActionResult:
        """Select existing content in a control, clear it, enter new text, and verify readback."""
        return self.type_into_element(
            window_title=window_title,
            text=text,
            control_name=control_name,
            control_type=control_type,
            replace_existing=True,
            append=False,
            press_enter=press_enter,
        )

    def read_element_text(
        self,
        window_title: str,
        *,
        control_name: str = "",
        control_type: str = "",
    ) -> DesktopActionResult:
        """Read text from a specific UI control or window without fabricating content."""
        reader = getattr(self._driver, "read_control_value", None)
        if callable(reader):
            val = reader(window_query=window_title, control_name=control_name)
            if val is not None:
                return DesktopActionResult(
                    True,
                    "read_element_text",
                    f"Read {len(val)} character(s) from '{control_name or window_title}'.",
                    {"text": val, "length": len(val)},
                )
        texts = self._driver.inspect_window_texts(window_title)
        if not texts:
            return DesktopActionResult(
                False,
                "read_element_text",
                f"Could not read text from '{control_name or window_title}'.",
                {"failure_stage": "element_discovery", "text": ""},
            )
        combined = "\n".join(texts[:25])
        return DesktopActionResult(True, "read_element_text", f"Read text from '{window_title}'.", {"text": combined, "length": len(combined)})

    def get_clipboard_text(self) -> DesktopActionResult:
        """Read current text from the Windows clipboard."""
        res = self._clipboard.get_clipboard_text()
        return DesktopActionResult(
            res.success,
            "get_clipboard_text",
            res.message,
            {
                "text": res.text,
                "length": len(res.text),
                "verified": res.verified,
                "failure_stage": "" if res.success else res.stage,
            },
        )

    def set_clipboard_text(self, text: str, *, verify: bool = True) -> DesktopActionResult:
        """Write text safely to the Windows clipboard and verify readback."""
        res = self._clipboard.set_clipboard_text(text, verify=verify)
        return DesktopActionResult(
            res.success,
            "set_clipboard_text",
            res.message,
            {
                "length": len(res.text),
                "clipboard_updated": res.clipboard_updated,
                "verified": res.verified,
                "failure_stage": "" if res.success else res.stage,
            },
        )

    def copy_selected_text(self, window_title: str = "") -> DesktopActionResult:
        """Focus target (or active) window, send Ctrl+C safely, and verify clipboard update."""
        target = window_title.strip() or self._driver.get_active_window_title()
        if not target:
            return DesktopActionResult(
                False,
                "copy_selected_text",
                "No target or active foreground window was found before copying.",
                {"failure_stage": "focus_detection", "shortcut_executed": False, "clipboard_updated": False, "verified": False},
            )
        win = self._driver.focus_window(target)
        if win is None:
            return DesktopActionResult(
                False,
                "copy_selected_text",
                f"Window '{target}' was not found.",
                {"failure_stage": "focus_detection", "shortcut_executed": False, "clipboard_updated": False, "verified": False},
            )

        res = self._clipboard.copy_selected_text(lambda: (self._driver.send_shortcut("ctrl+c"), True)[1])
        return DesktopActionResult(
            res.success,
            "copy_selected_text",
            res.message,
            {
                "window_title": win.title,
                "text": res.text,
                "length": len(res.text),
                "shortcut_executed": res.shortcut_executed,
                "clipboard_updated": res.clipboard_updated,
                "verified": res.verified,
                "failure_stage": "" if res.success else res.stage,
            },
        )

    def copy_element_text(
        self,
        window_title: str,
        control_name: str = "",
        control_type: str = "",
    ) -> DesktopActionResult:
        """Focus a specific UI element, select its content, and copy it safely."""
        win = self._driver.focus_window(window_title)
        if win is None:
            return DesktopActionResult(
                False,
                "copy_element_text",
                f"Window '{window_title}' was not found.",
                {"failure_stage": "focus_detection"},
            )

        def _focus_el() -> bool:
            if not control_name:
                return True
            ok, _ = self._driver.find_and_click(win.title, control_name=control_name, control_type=control_type)
            return ok

        def _select_all() -> bool:
            self._driver.send_shortcut("ctrl+a")
            return True

        def _copy() -> bool:
            self._driver.send_shortcut("ctrl+c")
            return True

        reader = getattr(self._driver, "read_control_value", None)
        readback_fn = (lambda: reader(win.title, control_name) or "") if callable(reader) else None
        res = self._clipboard.copy_element_text(_focus_el, _select_all, _copy, readback_fn=readback_fn)
        return DesktopActionResult(
            res.success,
            "copy_element_text",
            res.message,
            {
                "window_title": win.title,
                "control": control_name,
                "text": res.text,
                "length": len(res.text),
                "shortcut_executed": res.shortcut_executed,
                "clipboard_updated": res.clipboard_updated,
                "verified": res.verified,
                "failure_stage": "" if res.success else res.stage,
            },
        )

    def paste_clipboard_text(
        self,
        window_title: str = "",
        *,
        text: str | None = None,
        control_name: str = "",
        control_type: str = "",
        restore_clipboard: bool = False,
        auto_submit: bool = False,
    ) -> DesktopActionResult:
        """Focus the target window/control and paste text safely via Ctrl+V without auto-submitting."""
        if auto_submit:
            self._logger.warning("paste_clipboard_text called with auto_submit=True; blocked by safety default.")
            return DesktopActionResult(
                False,
                "paste_clipboard_text",
                "Auto-submitting pasted text is disabled unless explicitly confirmed by the user.",
                {"failure_stage": "validation", "submitted": False},
            )

        target = window_title.strip() or self._driver.get_active_window_title()
        if not target:
            return DesktopActionResult(
                False,
                "paste_clipboard_text",
                "No target or active foreground window was found before pasting.",
                {"failure_stage": "focus_detection", "shortcut_executed": False, "verified": False},
            )

        win = self._driver.focus_window(target)
        if win is None:
            return DesktopActionResult(
                False,
                "paste_clipboard_text",
                f"Target window '{target}' was not found.",
                {"failure_stage": "focus_detection", "shortcut_executed": False, "verified": False},
            )

        if control_name:
            ok, msg = self._driver.find_and_click(win.title, control_name=control_name, control_type=control_type)
            if not ok:
                return DesktopActionResult(
                    False,
                    "paste_clipboard_text",
                    f"Could not locate target field '{control_name}' in '{win.title}': {msg}",
                    {"failure_stage": "element_discovery", "window_title": win.title},
                )

        reader = getattr(self._driver, "read_control_value", None)
        readback_fn = (lambda: reader(win.title, control_name) or "") if callable(reader) else None

        def _paste() -> bool:
            self._driver.focus_window(win.title)
            self._driver.send_shortcut("ctrl+v")
            return True

        res = self._clipboard.paste_clipboard_text(
            _paste,
            text=text,
            restore_clipboard=restore_clipboard,
            readback_fn=readback_fn,
        )
        return DesktopActionResult(
            res.success,
            "paste_clipboard_text",
            f"{res.message} Target '{win.title}' left unsubmitted." if res.success else res.message,
            {
                "window_title": win.title,
                "control": control_name,
                "shortcut_executed": res.shortcut_executed,
                "clipboard_updated": res.clipboard_updated,
                "verified": res.verified,
                "submitted": False,
                "failure_stage": "" if res.success else res.stage,
                **res.details,
            },
        )

    def verify_clipboard_content(self, expected_text: str | None = None, *, contains: str | None = None) -> DesktopActionResult:
        """Verify current clipboard content against expected text."""
        res = self._clipboard.verify_clipboard_content(expected_text=expected_text, contains=contains)
        return DesktopActionResult(
            res.success,
            "verify_clipboard_content",
            res.message,
            {
                "verified": res.verified,
                "length": len(res.text),
                "failure_stage": "" if res.success else res.stage,
            },
        )

    def press_key(self, key: str, *, window_title: str = "", hold_delay_s: float = 0.025) -> DesktopActionResult:
        """Press a single validated keyboard key against a focused/verified target window."""
        return self.press_shortcut(key, window_title=window_title, hold_delay_s=hold_delay_s)

    def press_shortcut(
        self,
        shortcut: str,
        *,
        window_title: str = "",
        hold_delay_s: float = 0.025,
    ) -> DesktopActionResult:
        """Execute an allow-listed keyboard shortcut safely with modifier cleanup, target context, and verification."""
        norm = normalize_shortcut(shortcut)
        self.set_automation_state(AutomationState.EXECUTING, f"Sending shortcut '{norm or shortcut}'...")
        if not norm or norm not in ALLOWED_SHORTCUTS:
            return self._finalize_automation_result(
                DesktopActionResult(
                    False,
                    "press_shortcut",
                    f"Keyboard shortcut '{shortcut}' is not supported or not in the safe allow-list.",
                    {"failure_stage": "validation", "shortcut": shortcut, "action_status": ActionStatus.ACTION_FAILED.value},
                    status=ActionStatus.ACTION_FAILED.value,
                )
            )

        is_global = norm.startswith("win") or norm == "alt+tab"
        target = self._resolve_effective_window(window_title)
        win: WindowSummary | None = None
        if not is_global:
            if not target:
                return DesktopActionResult(
                    False,
                    "press_shortcut",
                    f"Cannot send shortcut '{norm}': no external target or active window was detected.",
                    {"failure_stage": "focus_detection", "shortcut": norm, "action_status": ActionStatus.TARGET_NOT_FOUND.value},
                    status=ActionStatus.TARGET_NOT_FOUND.value,
                )
            win = self._driver.focus_window(target)
            if win is None:
                return DesktopActionResult(
                    False,
                    "press_shortcut",
                    f"Target window '{target}' was not found for shortcut '{norm}'.",
                    {"failure_stage": "focus_detection", "shortcut": norm, "action_status": ActionStatus.WINDOW_NOT_ACCESSIBLE.value},
                    status=ActionStatus.WINDOW_NOT_ACCESSIBLE.value,
                )
            self._update_target_context(win, app_name=target)

        try:
            if hasattr(self._driver, "send_shortcut"):
                try:
                    self._driver.send_shortcut(
                        norm,
                        target_window="" if is_global else (win.title if win else target),
                        hold_delay_s=hold_delay_s,
                    )
                except TypeError:
                    self._driver.send_shortcut(norm)
        except Exception as exc:
            self._logger.warning("Shortcut '%s' failed: %s", norm, exc)
            return DesktopActionResult(
                False,
                "press_shortcut",
                f"Shortcut '{norm}' execution failed: {exc}",
                {"failure_stage": "keyboard_dispatch", "shortcut": norm, "action_status": ActionStatus.ACTION_FAILED.value},
                status=ActionStatus.ACTION_FAILED.value,
            )

        if norm == "win+v":
            time.sleep(0.22)
            active_now = self._driver.get_active_window_title().strip()
            wins_now = self._driver.list_windows()
            cb_hist_open = any(
                any(k in f"{w.title} {getattr(w, 'process_name', '')}".lower() for k in ("clipboard", "textinputhost", "windows input experience"))
                for w in wins_now
            ) or any(k in active_now.lower() for k in ("clipboard", "windows input experience"))
            status_code = ActionStatus.SUCCESS_VERIFIED if cb_hist_open else ActionStatus.ACTION_SENT_NOT_VERIFIED
            msg = (
                "Pressed Win+V and confirmed Windows Clipboard History opened."
                if cb_hist_open
                else "I sent Win+V to Windows, but I couldn't verify whether Clipboard History opened (check Windows Settings -> Clipboard history)."
            )
            self._logger.info("Executed global shortcut 'win+v' (clipboard_history_opened=%s).", cb_hist_open)
            return DesktopActionResult(
                cb_hist_open,
                "press_shortcut",
                msg,
                {
                    "shortcut": norm,
                    "shortcut_executed": True,
                    "clipboard_history_opened": cb_hist_open,
                    "action_status": status_code.value,
                },
                status=status_code.value,
            )

        fg_ok = True if is_global else self._verify_window_foreground(target, win)
        target_label = win.title if win else (target or "desktop")
        status_code = ActionStatus.SUCCESS_VERIFIED if fg_ok else ActionStatus.ACTION_SENT_NOT_VERIFIED
        self._logger.info("Executed shortcut '%s' targeting '%s' (foreground_verified=%s).", norm, target_label, fg_ok)
        return self._finalize_automation_result(
            DesktopActionResult(
                fg_ok,
                "press_shortcut",
                (
                    f"Pressed shortcut '{norm}' in '{target_label}'."
                    if fg_ok
                    else f"I sent shortcut '{norm}' to '{target_label}', but I couldn't verify foreground focus."
                ),
                {
                    "shortcut": norm,
                    "window_title": target_label,
                    "foreground_verified": fg_ok,
                    "executed": True,
                    "action_status": status_code.value,
                },
                status=status_code.value,
            )
        )

    def scroll_element(
        self,
        window_title: str = "",
        *,
        direction: str = "down",
        amount: int = 3,
        container_name: str = "",
        speed: str = "normal",
    ) -> DesktopActionResult:
        """Scroll an application window or specific UI container with position-change verification."""
        dir_norm = direction.strip().lower().replace("-", "_").replace(" ", "_")
        if dir_norm not in {"up", "down", "top", "bottom", "page_up", "page_down"}:
            return DesktopActionResult(
                False,
                "scroll_element",
                f"Unsupported scroll direction '{direction}'.",
                {"failure_stage": "validation", "action_status": ActionStatus.ACTION_FAILED.value},
                status=ActionStatus.ACTION_FAILED.value,
            )

        target = self._resolve_effective_window(window_title)
        if not target:
            return DesktopActionResult(
                False,
                "scroll_element",
                "No target window is currently active or selected for scrolling.",
                {"failure_stage": "focus_detection", "action_status": ActionStatus.TARGET_NOT_FOUND.value},
                status=ActionStatus.TARGET_NOT_FOUND.value,
            )

        speed_norm = str(speed or "normal").strip().lower()
        if speed_norm not in {"slow", "normal", "fast"}:
            speed_norm = "normal"

        scroll_el_fn = getattr(self._driver, "scroll_element", None)
        if callable(scroll_el_fn):
            try:
                ok, msg, details = scroll_el_fn(
                    window_query=target,
                    direction=dir_norm,
                    amount=amount,
                    container_name=container_name,
                    speed=speed_norm,
                )
            except TypeError:
                ok, msg, details = scroll_el_fn(
                    window_query=target,
                    direction=dir_norm,
                    amount=amount,
                    container_name=container_name,
                )
            verified = bool(details.get("verified"))
            raw_st = str(details.get("action_status") or "")
            if not raw_st:
                raw_st = (
                    ActionStatus.SUCCESS_VERIFIED.value
                    if (ok and verified)
                    else (ActionStatus.ACTION_SENT_NOT_VERIFIED.value if ok else ActionStatus.WINDOW_NOT_ACCESSIBLE.value)
                )
            return DesktopActionResult(ok, "scroll_element", msg, {**details, "speed": speed_norm, "action_status": raw_st}, status=raw_st)

        scroll_win_fn = getattr(self._driver, "scroll_window", None)
        if callable(scroll_win_fn) and dir_norm in {"up", "down"}:
            ok, msg = scroll_win_fn(target, direction=dir_norm, amount=amount)
            st = ActionStatus.ACTION_SENT_NOT_VERIFIED.value if ok else ActionStatus.WINDOW_NOT_ACCESSIBLE.value
            return DesktopActionResult(ok, "scroll_element", msg, {"direction": dir_norm, "amount": amount, "verified": False, "action_status": st}, status=st)

        win = self._driver.focus_window(target)
        if win is None:
            return DesktopActionResult(
                False,
                "scroll_element",
                f"Window '{target}' not found.",
                {"failure_stage": "focus_detection", "action_status": ActionStatus.WINDOW_NOT_ACCESSIBLE.value},
                status=ActionStatus.WINDOW_NOT_ACCESSIBLE.value,
            )
        self._update_target_context(win, app_name=target)
        shortcut_map = {
            "top": "home",
            "bottom": "end",
            "page_up": "pageup",
            "up": "pageup",
            "page_down": "pagedown",
            "down": "pagedown",
        }
        self._driver.send_shortcut(shortcut_map[dir_norm])
        return DesktopActionResult(
            True,
            "scroll_element",
            f"Sent scroll {dir_norm.replace('_', ' ')} to '{win.title}' (position change not observed on basic driver).",
            {"direction": dir_norm, "amount": amount, "verified": False, "action_status": ActionStatus.ACTION_SENT_NOT_VERIFIED.value},
            status=ActionStatus.ACTION_SENT_NOT_VERIFIED.value,
        )

    def scroll_page(self, direction: str = "down", *, amount: int = 1, window_title: str = "") -> DesktopActionResult:
        """Scroll a webpage or document window cleanly by page/section or to top/bottom."""
        dir_norm = direction.strip().lower().replace("-", "_").replace(" ", "_")
        if dir_norm == "up":
            dir_norm = "page_up"
        elif dir_norm == "down":
            dir_norm = "page_down"
        return self.scroll_element(window_title=window_title, direction=dir_norm, amount=amount)

    def verify_action(
        self,
        action_result: DesktopActionResult,
        *,
        expected_window: str = "",
        expected_text: str = "",
    ) -> DesktopActionResult:
        """Independently cross-check whether an action produced the intended desktop state."""
        if not action_result.success:
            return DesktopActionResult(
                False,
                "verify_action",
                f"Action '{action_result.action}' reported failure: {action_result.message}",
                {"verified": False, "source_action": action_result.action},
            )

        checks: dict[str, Any] = {"source_action": action_result.action, "verified": True}
        if expected_window:
            active = self.inspect_active_window()
            title = str(active.details.get("title") or "")
            proc = str(active.details.get("process_name") or "")
            matched = expected_window.lower() in f"{title} {proc}".lower()
            checks["window_matched"] = matched
            checks["active_window"] = title
            if not matched:
                checks["verified"] = False
                return DesktopActionResult(
                    False,
                    "verify_action",
                    f"Expected window '{expected_window}', but active window is '{title or 'none'}'.",
                    checks,
                )

        if expected_text:
            cb_res = self._clipboard.verify_clipboard_content(contains=expected_text)
            if not cb_res.verified and expected_window:
                read_res = self.read_element_text(expected_window)
                text_matched = expected_text in str(read_res.details.get("text") or "")
            else:
                text_matched = cb_res.verified
            checks["text_matched"] = text_matched
            if not text_matched:
                checks["verified"] = False
                return DesktopActionResult(
                    False,
                    "verify_action",
                    f"Action '{action_result.action}' succeeded, but expected text was not confirmed during verification.",
                    checks,
                )

        return DesktopActionResult(True, "verify_action", f"Verified '{action_result.action}' outcome.", checks)

    # ------------------------------------------------------------------
    # Browser Tab/Window Management & Deep Browser/ChatGPT UI (Part 7.3)
    # ------------------------------------------------------------------

    def _get_chrome_tabs(self) -> list[dict[str, Any]]:
        inspect_fn = getattr(self._driver, "inspect_chrome_tabs", None)
        if callable(inspect_fn):
            try:
                return list(inspect_fn() or [])
            except Exception:
                return []
        return []

    def _get_chrome_windows(self) -> list[WindowSummary]:
        return [
            w
            for w in self._driver.list_windows()
            if (getattr(w, "process_name", "") or "").lower() == "chrome.exe" or "chrome" in w.title.lower()
        ]

    def manage_browser_tabs(
        self,
        action: str,
        *,
        url: str = "",
        tab_query: str = "",
        tab_index: int | None = None,
        timeout_sec: float = 8.0,
    ) -> DesktopActionResult:
        """Accurate Chrome tab and window management distinguishing tabs vs separate windows."""
        self.reset_cancel()
        act = str(action or "").strip().lower()

        if act == "list_tabs":
            tabs = self._get_chrome_tabs()
            chrome_wins = self._get_chrome_windows()
            if tabs:
                lines = [
                    f"- [Win {t.get('window_index', 1)} Tab {t.get('tab_index', i)}] {t.get('title', '')}"
                    + (" [Active]" if t.get("active") else "")
                    + (f" ({t.get('url')})" if t.get("url") else "")
                    for i, t in enumerate(tabs, start=1)
                ]
                return DesktopActionResult(
                    True,
                    "browser_tabs",
                    f"Open Chrome tabs ({len(tabs)}):\n" + "\n".join(lines),
                    {"tabs": tabs, "count": len(tabs), "window_count": len(chrome_wins), "action_status": ActionStatus.SUCCESS_VERIFIED.value},
                    status=ActionStatus.SUCCESS_VERIFIED.value,
                )
            if chrome_wins:
                titles = [w.title for w in chrome_wins]
                return DesktopActionResult(
                    True,
                    "browser_tabs",
                    f"Chrome is open ({len(chrome_wins)} window(s)): " + "; ".join(titles) + ". Detailed background tabs were not exposed by UIA/CDP.",
                    {"tabs": [], "windows": titles, "window_count": len(chrome_wins), "action_status": ActionStatus.ACTION_SENT_NOT_VERIFIED.value},
                    status=ActionStatus.ACTION_SENT_NOT_VERIFIED.value,
                )
            return DesktopActionResult(
                False,
                "browser_tabs",
                "Google Chrome is not currently open.",
                {"tabs": [], "count": 0, "action_status": ActionStatus.APPLICATION_NOT_AVAILABLE.value},
                status=ActionStatus.APPLICATION_NOT_AVAILABLE.value,
            )

        if act in {"open_new_tab", "open_new_window"}:
            clean_url = str(url or "").strip()
            if clean_url:
                if "://" not in clean_url:
                    clean_url = f"https://{clean_url}"
                parsed = urlparse(clean_url)
                if parsed.scheme not in {"http", "https"} or not parsed.netloc:
                    return DesktopActionResult(False, "browser_tabs", f"Invalid browser URL '{url}'.", {"action_status": ActionStatus.ACTION_FAILED.value}, status=ActionStatus.ACTION_FAILED.value)
                host_tokens = [tok for tok in re.split(r"[^a-z0-9]+", parsed.netloc.lower()) if tok not in {"www", "com", "org", "net", "ai", "io"}]
            else:
                host_tokens = []

            chrome_before = self._get_chrome_windows()
            tabs_before = self._get_chrome_tabs()

            if not chrome_before:
                if not clean_url:
                    opened = self.open_chrome_visibly()
                    if not opened.success:
                        return DesktopActionResult(
                            False,
                            "browser_tabs",
                            opened.message,
                            {"browser_opened": False, "action_status": ActionStatus.APPLICATION_NOT_AVAILABLE.value},
                            status=ActionStatus.APPLICATION_NOT_AVAILABLE.value,
                        )
                    win = self._driver.focus_window("Google Chrome") or self._driver.focus_window("Chrome")
                    if win is not None:
                        self._update_target_context(win, app_name="Chrome")
                    return DesktopActionResult(
                        True,
                        "browser_tabs",
                        "Opened Google Chrome with a new tab. Ready for your next instruction.",
                        {"browser_scope": "opened_new_tab_same_window", "waiting_for_instruction": True, "action_status": ActionStatus.SUCCESS_VERIFIED.value},
                        status=ActionStatus.SUCCESS_VERIFIED.value,
                    )
                # Chrome not running yet -> launch cleanly first
                nav = self.navigate_browser(clean_url, use_chrome=True, wait_for_load=True, timeout_sec=timeout_sec)
                mode = "opened_new_window" if act == "open_new_window" else "opened_new_tab_same_window"
                st = ActionStatus.SUCCESS_VERIFIED if (nav.success and nav.details.get("website_loaded")) else (ActionStatus.ACTION_SENT_NOT_VERIFIED if nav.success else nav.resolved_status)
                return DesktopActionResult(
                    nav.success,
                    "browser_tabs",
                    nav.message,
                    {**nav.details, "browser_scope": mode, "action_status": st.value},
                    status=st.value,
                )

            win = self._driver.focus_window("Google Chrome") or self._driver.focus_window("Chrome")
            if win is None:
                return DesktopActionResult(
                    False,
                    "browser_tabs",
                    "Google Chrome window is running but could not be brought to the foreground.",
                    {"action_status": ActionStatus.WINDOW_NOT_ACCESSIBLE.value},
                    status=ActionStatus.WINDOW_NOT_ACCESSIBLE.value,
                )
            self._update_target_context(win, app_name="Chrome")

            before_handles = {w.handle for w in chrome_before}
            before_count = len(tabs_before)
            shortcut_used = "ctrl+n" if act == "open_new_window" else "ctrl+t"
            self._driver.send_shortcut(shortcut_used)
            time.sleep(0.25)

            if act == "open_new_window":
                chrome_mid = self._get_chrome_windows()
                new_wins = [w for w in chrome_mid if w.handle not in before_handles]
                if not new_wins and len(chrome_mid) <= len(chrome_before):
                    # Try navigating URL only AFTER confirming separate window; never overwrite existing tab falsely!
                    return DesktopActionResult(
                        False,
                        "browser_tabs",
                        f"I sent {shortcut_used.upper()} to Chrome, but I couldn't verify a separate Chrome window opened.",
                        {"browser_scope": "separate_window_unconfirmed", "action_status": ActionStatus.ACTION_SENT_NOT_VERIFIED.value},
                        status=ActionStatus.ACTION_SENT_NOT_VERIFIED.value,
                    )
                if new_wins:
                    self._driver.focus_window(new_wins[0].title)
            else:
                # Verify new tab count actually increased OR active tab changed to "New Tab" before typing URL
                tabs_mid = self._get_chrome_tabs()
                active_mid = self._driver.get_active_window_title().lower()
                tab_opened = (len(tabs_mid) > before_count) or ("new tab" in active_mid) or (before_count == 0)
                if not tab_opened:
                    return DesktopActionResult(
                        False,
                        "browser_tabs",
                        "I sent Ctrl+T to Chrome, but I couldn't verify a new tab opened (current tab was preserved).",
                        {"browser_scope": "new_tab_unconfirmed", "action_status": ActionStatus.ACTION_SENT_NOT_VERIFIED.value},
                        status=ActionStatus.ACTION_SENT_NOT_VERIFIED.value,
                    )

            if not clean_url:
                tabs_after_blank = self._get_chrome_tabs()
                chrome_after_blank = self._get_chrome_windows()
                scope = "opened_new_window" if act == "open_new_window" else "opened_new_tab_same_window"
                label = "separate Chrome window" if act == "open_new_window" else "new Chrome tab"
                active_t = self._driver.get_active_window_title()
                self._update_target_context(win, app_name="Chrome", tab_title=active_t)
                return DesktopActionResult(
                    True,
                    "browser_tabs",
                    f"Opened a {label}. Ready for your next instruction.",
                    {
                        "browser_scope": scope,
                        "waiting_for_instruction": True,
                        "tab_title": active_t,
                        "tabs_before": before_count,
                        "tabs_after": len(tabs_after_blank),
                        "windows_before": len(chrome_before),
                        "windows_after": len(chrome_after_blank),
                        "action_status": ActionStatus.SUCCESS_VERIFIED.value,
                    },
                    status=ActionStatus.SUCCESS_VERIFIED.value,
                )

            # Focus address bar explicitly via Ctrl+L, type URL, press Enter
            self._driver.send_shortcut("ctrl+l")
            time.sleep(0.08)
            self._driver.send_unicode_text(clean_url)
            self._driver.send_shortcut("enter")

            deadline = time.monotonic() + max(1.0, float(timeout_sec))
            matched_title = ""
            conn_err = ""
            while time.monotonic() <= deadline:
                if self._cancel_event.is_set():
                    return DesktopActionResult(False, "browser_tabs", "Tab navigation cancelled.", {"action_status": ActionStatus.ACTION_FAILED.value}, status=ActionStatus.ACTION_FAILED.value)
                active_title = self._driver.get_active_window_title()
                tabs_now = self._get_chrome_tabs()
                chrome_now = self._get_chrome_windows()
                win_texts = self._driver.inspect_window_texts("Chrome")
                conn_err = _detect_browser_connection_error(win_texts, title=active_title)
                if conn_err:
                    return DesktopActionResult(
                        False,
                        "browser_tabs",
                        f"Opened a new tab to {clean_url}, but the page failed to load: {conn_err}",
                        {"browser_scope": "opened_new_tab_same_window", "url": clean_url, "connection_error": True, "action_status": ActionStatus.ACTION_FAILED.value},
                        status=ActionStatus.ACTION_FAILED.value,
                    )
                if any(tok in active_title.lower() for tok in host_tokens):
                    matched_title = active_title
                    break
                if any(any(tok in str(t.get("title", "")).lower() or tok in str(t.get("url", "")).lower() for tok in host_tokens) for t in tabs_now):
                    matched_title = next(
                        str(t.get("title") or active_title)
                        for t in tabs_now
                        if any(tok in str(t.get("title", "")).lower() or tok in str(t.get("url", "")).lower() for tok in host_tokens)
                    )
                    break
                if len(chrome_now) > len(chrome_before) and act == "open_new_window":
                    matched_title = chrome_now[-1].title
                if self._sleep_cancelable(0.35):
                    break

            tabs_after = self._get_chrome_tabs()
            chrome_after = self._get_chrome_windows()
            if act == "open_new_window":
                verified = bool(matched_title) and (len(chrome_after) > len(chrome_before) or any(w.handle not in before_handles for w in chrome_after))
                scope = "opened_new_window"
                label = "separate Chrome window"
            else:
                count_ok = (len(tabs_after) > before_count) if (tabs_before or tabs_after) else True
                verified = bool(matched_title) and count_ok
                scope = "opened_new_tab_same_window"
                label = "new Chrome tab"

            if verified:
                win_after = self._driver.focus_window(matched_title) or win
                self._update_target_context(win_after, app_name="Chrome", tab_title=matched_title)
                return DesktopActionResult(
                    True,
                    "browser_tabs",
                    f"Opened {clean_url} in a {label} ('{matched_title}') and verified it loaded.",
                    {
                        "browser_scope": scope,
                        "url": clean_url,
                        "tab_title": matched_title,
                        "tabs_before": before_count,
                        "tabs_after": len(tabs_after),
                        "windows_before": len(chrome_before),
                        "windows_after": len(chrome_after),
                        "action_status": ActionStatus.SUCCESS_VERIFIED.value,
                    },
                    status=ActionStatus.SUCCESS_VERIFIED.value,
                )

            return DesktopActionResult(
                False,
                "browser_tabs",
                f"I attempted to open {clean_url} in a {label}, but I couldn't verify the result.",
                {
                    "browser_scope": scope,
                    "url": clean_url,
                    "tab_title": matched_title,
                    "tabs_before": before_count,
                    "tabs_after": len(tabs_after),
                    "windows_before": len(chrome_before),
                    "windows_after": len(chrome_after),
                    "action_status": ActionStatus.ACTION_SENT_NOT_VERIFIED.value,
                },
                status=ActionStatus.ACTION_SENT_NOT_VERIFIED.value,
            )

        # Tab navigation inside existing Chrome windows
        win = self._driver.focus_window("Google Chrome") or self._driver.focus_window("Chrome")
        if win is None:
            return DesktopActionResult(
                False,
                "browser_tabs",
                "Google Chrome is not open or accessible.",
                {"action_status": ActionStatus.WINDOW_NOT_ACCESSIBLE.value},
                status=ActionStatus.WINDOW_NOT_ACCESSIBLE.value,
            )
        self._update_target_context(win, app_name="Chrome")

        before_active_title = self._driver.get_active_window_title()
        tabs_before = self._get_chrome_tabs()

        if act == "refresh":
            fg_ok = self._verify_window_foreground("Chrome", win)
            self._driver.send_shortcut("ctrl+r")
            time.sleep(0.35)
            after_title = self._driver.get_active_window_title() or before_active_title
            page_texts = self._driver.inspect_window_texts("Chrome")
            conn_err = _detect_browser_connection_error(page_texts, title=after_title)
            if conn_err:
                return DesktopActionResult(
                    False,
                    "browser_tabs",
                    f"Refreshed the active Chrome tab ('{after_title}'), but the page failed to load: {conn_err}",
                    {
                        "tab_title": after_title,
                        "browser_scope": "existing_tab",
                        "connection_error": True,
                        "action_status": ActionStatus.ACTION_FAILED.value,
                    },
                    status=ActionStatus.ACTION_FAILED.value,
                )
            verified = fg_ok and bool(after_title) and "chrome" in win.title.lower()
            st = ActionStatus.SUCCESS_VERIFIED if verified else ActionStatus.ACTION_SENT_NOT_VERIFIED
            self._update_target_context(win, app_name="Chrome", tab_title=after_title)
            return DesktopActionResult(
                verified,
                "browser_tabs",
                (
                    f"Refreshed the active Chrome tab ('{after_title}') cleanly."
                    if verified
                    else f"Sent refresh (Ctrl+R) to Chrome, but could not verify foreground completion ('{after_title}')."
                ),
                {"tab_title": after_title, "browser_scope": "existing_tab", "action_status": st.value},
                status=st.value,
            )

        if act == "next_tab":
            self._driver.send_shortcut("ctrl+tab")
            time.sleep(0.18)
            after_title = self._driver.get_active_window_title()
            changed = bool(after_title and (after_title != before_active_title or len(tabs_before) <= 1))
            st = ActionStatus.SUCCESS_VERIFIED if (after_title and after_title != before_active_title) else ActionStatus.ACTION_SENT_NOT_VERIFIED
            self._update_target_context(self._driver.focus_window("Chrome"), app_name="Chrome", tab_title=after_title)
            return DesktopActionResult(
                st == ActionStatus.SUCCESS_VERIFIED or changed,
                "browser_tabs",
                (
                    f"Switched to the next Chrome tab ('{after_title}')."
                    if st == ActionStatus.SUCCESS_VERIFIED
                    else f"I sent Ctrl+Tab to Chrome, but couldn't confirm a tab change ('{after_title}')."
                ),
                {"tab_title": after_title, "browser_scope": "existing_tab", "action_status": st.value},
                status=st.value,
            )

        if act == "previous_tab":
            self._driver.send_shortcut("ctrl+shift+tab")
            time.sleep(0.18)
            after_title = self._driver.get_active_window_title()
            st = ActionStatus.SUCCESS_VERIFIED if (after_title and after_title != before_active_title) else ActionStatus.ACTION_SENT_NOT_VERIFIED
            self._update_target_context(self._driver.focus_window("Chrome"), app_name="Chrome", tab_title=after_title)
            return DesktopActionResult(
                st == ActionStatus.SUCCESS_VERIFIED,
                "browser_tabs",
                (
                    f"Switched to the previous Chrome tab ('{after_title}')."
                    if st == ActionStatus.SUCCESS_VERIFIED
                    else f"I sent Ctrl+Shift+Tab to Chrome, but couldn't confirm a tab change ('{after_title}')."
                ),
                {"tab_title": after_title, "browser_scope": "existing_tab", "action_status": st.value},
                status=st.value,
            )

        if act == "close_tab":
            self._driver.send_shortcut("ctrl+w")
            time.sleep(0.20)
            tabs_after = self._get_chrome_tabs()
            after_title = self._driver.get_active_window_title()
            closed_ok = (len(tabs_after) < len(tabs_before)) if (tabs_before or tabs_after) else (after_title != before_active_title)
            st = ActionStatus.SUCCESS_VERIFIED if closed_ok else ActionStatus.ACTION_SENT_NOT_VERIFIED
            return DesktopActionResult(
                closed_ok,
                "browser_tabs",
                (
                    f"Closed the active Chrome tab; remaining active tab is '{after_title}'."
                    if closed_ok
                    else "I sent Ctrl+W to close the active tab, but couldn't verify the tab closed."
                ),
                {"before_count": len(tabs_before), "after_count": len(tabs_after), "tab_title": after_title, "action_status": st.value},
                status=st.value,
            )

        if act == "restore_tab":
            self._driver.send_shortcut("ctrl+shift+t")
            time.sleep(0.25)
            tabs_after = self._get_chrome_tabs()
            after_title = self._driver.get_active_window_title()
            restored_ok = (len(tabs_after) > len(tabs_before)) if (tabs_before or tabs_after) else (after_title != before_active_title)
            st = ActionStatus.SUCCESS_VERIFIED if restored_ok else ActionStatus.ACTION_SENT_NOT_VERIFIED
            return DesktopActionResult(
                restored_ok,
                "browser_tabs",
                (
                    f"Restored the closed Chrome tab ('{after_title}')."
                    if restored_ok
                    else "I sent Ctrl+Shift+T to Chrome, but couldn't verify a closed tab was restored."
                ),
                {"before_count": len(tabs_before), "after_count": len(tabs_after), "tab_title": after_title, "action_status": st.value},
                status=st.value,
            )

        if act in {"switch_tab", "back_to_tab"}:
            if tab_index is not None:
                idx = max(1, min(9, int(tab_index)))
                self._driver.send_shortcut(f"ctrl+{idx}")
                time.sleep(0.18)
                after_title = self._driver.get_active_window_title()
                tabs_after = self._get_chrome_tabs()
                active_tab_entry = next((t for t in tabs_after if t.get("active")), None)
                verified = bool(active_tab_entry and (int(active_tab_entry.get("tab_index", 0)) == idx or idx == 9)) or (after_title != before_active_title and bool(after_title))
                st = ActionStatus.SUCCESS_VERIFIED if verified else ActionStatus.ACTION_SENT_NOT_VERIFIED
                self._update_target_context(win, app_name="Chrome", tab_title=after_title)
                return DesktopActionResult(
                    verified,
                    "browser_tabs",
                    (
                        f"Switched to Chrome tab #{idx} ('{after_title}')."
                        if verified
                        else f"I sent Ctrl+{idx} to Chrome, but couldn't verify tab #{idx} became active."
                    ),
                    {"tab_index": idx, "tab_title": after_title, "browser_scope": "existing_tab", "action_status": st.value},
                    status=st.value,
                )

            q = str(tab_query or "").strip().lower()
            if not q:
                return DesktopActionResult(False, "browser_tabs", "Provide a tab name or tab index to switch to.", {"action_status": ActionStatus.ACTION_FAILED.value}, status=ActionStatus.ACTION_FAILED.value)

            match = next(
                (t for t in tabs_before if q in str(t.get("title", "")).lower() or q in str(t.get("url", "")).lower()),
                None,
            )
            if match is not None:
                win_h = int(match.get("window_handle") or 0)
                w_title = str(match.get("window_title") or "Chrome")
                t_num = int(match.get("tab_index") or 1)
                if win_h:
                    self._driver.focus_window(w_title)
                if 1 <= t_num <= 8:
                    self._driver.send_shortcut(f"ctrl+{t_num}")
                else:
                    ok, _ = self._driver.find_and_click(w_title, control_name=str(match.get("title") or q), control_type="TabItemControl")
                    if not ok:
                        return DesktopActionResult(False, "browser_tabs", f"Found tab '{match.get('title')}' but couldn't switch to it.", {"action_status": ActionStatus.ACTION_SENT_NOT_VERIFIED.value}, status=ActionStatus.ACTION_SENT_NOT_VERIFIED.value)
                time.sleep(0.18)
                after_title = self._driver.get_active_window_title()
                verified = q in after_title.lower() or str(match.get("title", "")).lower() in after_title.lower()
                st = ActionStatus.SUCCESS_VERIFIED if verified else ActionStatus.ACTION_SENT_NOT_VERIFIED
                self._update_target_context(self._driver.focus_window(w_title), app_name="Chrome", tab_title=after_title)
                return DesktopActionResult(
                    verified,
                    "browser_tabs",
                    (
                        f"Switched back to the '{match.get('title')}' tab in Chrome."
                        if verified
                        else f"I attempted to switch to the '{tab_query}' tab, but couldn't verify it became active."
                    ),
                    {"tab_query": tab_query, "tab_title": after_title, "browser_scope": "existing_tab", "action_status": st.value},
                    status=st.value,
                )

            # Scan Ctrl+1..8 or report not found cleanly
            return DesktopActionResult(
                False,
                "browser_tabs",
                f"Could not find an open Chrome tab matching '{tab_query}'.",
                {"tab_query": tab_query, "tabs_checked": len(tabs_before), "action_status": ActionStatus.ELEMENT_NOT_FOUND.value},
                status=ActionStatus.ELEMENT_NOT_FOUND.value,
            )

        return DesktopActionResult(False, "browser_tabs", f"Unsupported browser_tabs action '{action}'.", {"action_status": ActionStatus.ACTION_FAILED.value}, status=ActionStatus.ACTION_FAILED.value)

    def inspect_browser_semantics(self, window_query: str = "Chrome") -> DesktopActionResult:
        """Inspect categorized browser DOM/UIA elements (sidebar, Recents, composer, buttons, scrollables)."""
        fn = getattr(self._driver, "inspect_browser_semantics", None)
        if not callable(fn):
            return self.enumerate_ui_elements(window_query=window_query, limit=120)
        res = fn(window_query=window_query)
        ok = bool(res.get("success"))
        st = ActionStatus.SUCCESS_VERIFIED if ok else ActionStatus.ELEMENT_NOT_FOUND
        return DesktopActionResult(
            ok,
            "inspect_browser_semantics",
            str(res.get("message") or ""),
            {**res, "action_status": st.value},
            status=st.value,
        )

    def interact_chatgpt_ui(self, target_name: str, *, window_title: str = "Chrome") -> DesktopActionResult:
        """Interact reliably with ChatGPT UI controls (Recents, sidebar toggle, conversation items) and verify result."""
        self.reset_cancel()
        target_q = str(target_name or "").strip()
        if not target_q:
            return DesktopActionResult(False, "chatgpt_ui", "Target ChatGPT control name is required.", {"action_status": ActionStatus.ACTION_FAILED.value}, status=ActionStatus.ACTION_FAILED.value)

        win = self._driver.focus_window(window_title) or self._driver.focus_window("ChatGPT")
        if win is None:
            return DesktopActionResult(
                False,
                "chatgpt_ui",
                "ChatGPT / Chrome window is not open or accessible.",
                {"action_status": ActionStatus.WINDOW_NOT_ACCESSIBLE.value},
                status=ActionStatus.WINDOW_NOT_ACCESSIBLE.value,
            )
        self._update_target_context(win, app_name="Chrome", tab_title=win.title)

        before_texts = list(self._driver.inspect_window_texts(win.title))
        # Direct click attempt first
        ok, msg = self._driver.find_and_click(win.title, control_name=target_q)
        if not ok and ("recent" in target_q.lower() or "chat" in target_q.lower() or "history" in target_q.lower()):
            # Sidebar may be collapsed -> try expanding sidebar toggle first
            for toggle_label in ("Open sidebar", "Toggle sidebar", "Sidebar", "Close sidebar"):
                t_ok, _ = self._driver.find_and_click(win.title, control_name=toggle_label)
                if t_ok:
                    time.sleep(0.28)
                    ok, msg = self._driver.find_and_click(win.title, control_name=target_q)
                    if ok:
                        break
                    # Check if Recents text/section became visible directly by opening sidebar
                    after_open_texts = list(self._driver.inspect_window_texts(win.title))
                    if any("recent" in t.lower() or "your chats" in t.lower() for t in after_open_texts):
                        self._update_target_context(win, app_name="Chrome", element_name=toggle_label)
                        return DesktopActionResult(
                            True,
                            "chatgpt_ui",
                            f"Opened the ChatGPT sidebar and verified '{target_q}' is now visible.",
                            {"window_title": win.title, "sidebar_opened": True, "action_status": ActionStatus.SUCCESS_VERIFIED.value},
                            status=ActionStatus.SUCCESS_VERIFIED.value,
                        )

        if not ok:
            return DesktopActionResult(
                False,
                "chatgpt_ui",
                f"Could not find an accessible ChatGPT control matching '{target_q}' in '{win.title}'.",
                {"window_title": win.title, "control": target_q, "action_status": ActionStatus.ELEMENT_NOT_FOUND.value},
                status=ActionStatus.ELEMENT_NOT_FOUND.value,
            )

        time.sleep(0.25)
        after_texts = list(self._driver.inspect_window_texts(win.title))
        after_title = self._driver.get_active_window_title()
        state_changed = (after_texts != before_texts) or (after_title != win.title) or any(target_q.lower() in t.lower() for t in after_texts)
        st = ActionStatus.SUCCESS_VERIFIED if state_changed else ActionStatus.ACTION_SENT_NOT_VERIFIED
        self._update_target_context(win, app_name="Chrome", element_name=target_q)
        return DesktopActionResult(
            state_changed,
            "chatgpt_ui",
            (
                f"Clicked '{target_q}' in ChatGPT and verified the UI updated."
                if state_changed
                else f"I clicked '{target_q}' in ChatGPT, but couldn't verify whether the view changed."
            ),
            {"window_title": win.title, "control": target_q, "verified": state_changed, "action_status": st.value},
            status=st.value,
        )

    def research_web(
        self,
        query: str,
        *,
        use_chrome: bool = True,
        timeout_sec: float = 10.0,
    ) -> DesktopActionResult:
        """Open a Google Search query in Chrome, inspect visible UIA snippets, and separate verified vs unverified facts."""
        self.reset_cancel()
        clean_query = " ".join(str(query or "").strip().split())
        if not clean_query:
            return DesktopActionResult(
                False,
                "web_search",
                "Search query cannot be empty.",
                {"action_status": ActionStatus.ACTION_FAILED.value},
                status=ActionStatus.ACTION_FAILED.value,
            )

        search_url = f"https://www.google.com/search?q={quote(clean_query)}"
        if use_chrome and self._get_chrome_windows():
            nav_res = self.manage_browser_tabs("open_new_tab", url=search_url, timeout_sec=timeout_sec)
        else:
            nav_res = self.navigate_browser(search_url, use_chrome=use_chrome, wait_for_load=True, timeout_sec=timeout_sec)

        if not nav_res.success:
            st = nav_res.resolved_status
            return DesktopActionResult(
                False,
                "web_search",
                nav_res.message,
                {
                    **dict(nav_res.details or {}),
                    "query": clean_query,
                    "url": search_url,
                    "browser_opened": False,
                    "verified_facts": "",
                    "web_snippets": [],
                    "action_status": st.value,
                },
                status=st.value,
            )

        texts = list(self._driver.inspect_window_texts("Chrome") or [])
        if not texts and not self._sleep_cancelable(0.35):
            texts = list(self._driver.inspect_window_texts("Chrome") or [])

        active_title = str(self._driver.get_active_window_title() or "")
        chrome_ui_noise = {
            "address and search bar",
            "new tab",
            "back",
            "forward",
            "reload",
            "bookmarks",
            "extensions",
            "chrome",
            "google",
            "search",
            "skip to main content",
            "accessibility help",
        }
        snippets: list[str] = []
        seen_lower: set[str] = set()
        for raw in texts:
            line = " ".join(str(raw or "").split()).strip()
            low = line.lower()
            if (
                len(line) < 12
                or low in chrome_ui_noise
                or low.startswith("http://")
                or low.startswith("https://")
                or low in seen_lower
            ):
                continue
            seen_lower.add(low)
            snippets.append(line)
            if len(snippets) >= 6:
                break

        joined_low = "\n".join([active_title, *texts]).lower()
        captcha_detected = any(
            marker in joined_low
            for marker in ("unusual traffic", "i'm not a robot", "recaptcha", "verify you are human")
        )

        ql = clean_query.lower()
        verified_facts = ""
        if any(k in ql for k in ("prasad", "dommeti", "orbit", "quickfixe", "aadhya")):
            try:
                from services.context_manager import get_verified_creator_summary
                verified_facts = get_verified_creator_summary()
            except Exception:
                verified_facts = ""

        if captcha_detected or not snippets:
            status_code = ActionStatus.ACTION_SENT_NOT_VERIFIED
        else:
            status_code = ActionStatus.SUCCESS_VERIFIED

        parts: list[str] = [f"Opened Google search in Chrome for '{clean_query}' ({search_url})."]
        if captcha_detected:
            parts.append("Web results are currently blocked by a browser verification/CAPTCHA prompt; I did not bypass it.")
        elif snippets:
            parts.append(
                "Live web snippets (unverified external results):\n"
                + "\n".join(f"- {s}" for s in snippets)
            )
        else:
            parts.append(
                "Search tab opened, but visible result snippets were not readable through Windows UI Automation."
            )

        if verified_facts:
            parts.append(f"Verified project owner facts:\n{verified_facts}")
        else:
            parts.append("Note: External search results have not been independently verified.")

        return DesktopActionResult(
            True,
            "web_search",
            "\n\n".join(parts),
            {
                "query": clean_query,
                "url": search_url,
                "window_title": active_title,
                "browser_opened": True,
                "captcha_detected": captcha_detected,
                "web_snippets": snippets,
                "verified_facts": verified_facts,
                "action_status": status_code.value,
            },
            status=status_code.value,
        )
