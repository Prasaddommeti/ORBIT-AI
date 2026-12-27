"""Configurable category- and scope-based permission policy engine for ORBIT AI."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

VALID_POLICY_VALUES = ("ask", "always_allow", "deny")

# 8 structured desktop permission categories (Part 7.3)
PERMISSION_CATEGORIES: tuple[tuple[str, str], ...] = (
    ("desktop_observation", "Desktop Observation (Active Window, Screenshots, System Info)"),
    ("app_launch_activation", "Application Launching & Window Activation"),
    ("keyboard_mouse_control", "Keyboard Shortcuts & Mouse Control"),
    ("text_typing_editing", "Text Typing, Editing & Draft Preparation"),
    ("clipboard_operations", "Clipboard Read, Copy & Paste Operations"),
    ("browser_navigation_tabs", "Browser Navigation, Tabs & Media Playback"),
    ("scrolling_ui_inspection", "Scrolling & UI Element Inspection"),
    ("file_reading", "File Reading & Directory Search"),
)

PERMISSION_CATEGORY_KEYS = frozenset(k for k, _ in PERMISSION_CATEGORIES)
PERMISSION_CATEGORY_LABELS: dict[str, str] = dict(PERMISSION_CATEGORIES)

DEFAULT_CATEGORY_POLICIES: dict[str, str] = {
    "desktop_observation": "ask",
    "app_launch_activation": "ask",
    "keyboard_mouse_control": "ask",
    "text_typing_editing": "ask",
    "clipboard_operations": "ask",
    "browser_navigation_tabs": "ask",
    "scrolling_ui_inspection": "ask",
    "file_reading": "ask",
}

# Safe launchers kept exported for compatibility.
SAFE_LAUNCHER_TOOLS = frozenset(
    {
        "open_chrome",
        "open_browser",
        "open_file_explorer",
        "open_vscode",
        "app_control",
        "launch_app",
    }
)

# Ordinary low-risk desktop automation tools allowed automatically when
# Trusted Automation Mode is enabled (unless explicitly denied or restricted).
TRUSTED_AUTOMATION_TOOLS = frozenset(
    SAFE_LAUNCHER_TOOLS
    | {
        "manage_window",
        "desktop_interact",
        "browser_tabs",
        "web_search",
        "youtube_control",
        "take_screenshot",
        "ui_inspect",
        "get_system_info",
        "open_path",
        "list_directory",
        "search_files",
        "read_text_file",
        "list_installed_apps",
        "open_terminal",
        "run_project",
        "clipboard_action",
        "keyboard_action",
        "prepare_email_draft",
        "whatsapp_prepare_message",
    }
)

# Sensitive / destructive / external-submission actions that can NEVER be bypassed
# via Session Permissions, Remembered Permissions, or Trusted Automation Mode.
ALWAYS_RESTRICTED_TOOLS = frozenset(
    {
        "save_memory",
        "send_email",
        "delete_file",
        "delete_files",
        "delete_folder",
        "remove_file",
        "remove_folder",
        "modify_file",
        "modify_files",
        "install_software",
        "uninstall_software",
        "change_security_settings",
        "modify_security_settings",
        "execute_command",
        "run_shell",
        "run_command",
        "send_message",
        "whatsapp_send_message",
        "git_commit",
        "git_push",
        "commit_changes",
        "push_changes",
        "publish_content",
        "share_private_data",
    }
)

CONSEQUENTIAL_CONTROL_KEYWORDS: tuple[str, ...] = (
    "continue",
    "submit",
    "send otp",
    "get otp",
    "verify otp",
    "pay now",
    "pay",
    "place order",
    "checkout",
    "purchase",
    "subscribe",
    "transfer",
    "confirm payment",
    "confirm purchase",
    "confirm",
    "send",
    "delete",
    "remove",
    "buy now",
    "buy",
    "book now",
    "proceed",
    "publish",
    "post",
    "upload",
    "install",
    "uninstall",
    "commit",
    "push",
    "share",
    "security settings",
    "windows defender",
    "firewall",
    "uac",
)


def is_consequential_control_name(control_name: str) -> bool:
    """Return True when clicking control_name triggers submission, payment, OTP, deletion, or navigation commit."""
    low = " ".join(str(control_name or "").lower().split())
    if not low:
        return False
    for kw in CONSEQUENTIAL_CONTROL_KEYWORDS:
        if low == kw or f" {kw} " in f" {low} ":
            return True
    return False

DEFAULT_TOOL_POLICIES: dict[str, str] = {
    "open_chrome": "ask",
    "open_browser": "ask",
    "open_file_explorer": "ask",
    "open_vscode": "ask",
    "get_system_info": "always_allow",
    "take_screenshot": "ask",
    "save_memory": "ask",
    "desktop_interact": "ask",
    "prepare_email_draft": "ask",
    "send_email": "ask",
    "list_installed_apps": "always_allow",
    "launch_app": "ask",
    "list_directory": "always_allow",
    "search_files": "always_allow",
    "open_path": "ask",
    "read_text_file": "ask",
    "create_directory": "ask",
    "copy_file": "ask",
    "move_file": "ask",
    "manage_window": "ask",
    "youtube_control": "ask",
    "open_terminal": "ask",
    "run_project": "ask",
    "whatsapp_prepare_message": "ask",
    "whatsapp_send_message": "ask",
    "app_control": "ask",
    "ui_inspect": "always_allow",
    "clipboard_action": "ask",
    "keyboard_action": "ask",
    "browser_tabs": "ask",
    "web_search": "ask",
}


def get_tool_category(tool_name: str, arguments: dict[str, Any] | None = None) -> str:
    """Resolve the semantic permission category for a tool invocation."""
    name = (tool_name or "").strip().lower()
    args = arguments or {}

    if name in {"get_system_info", "take_screenshot"}:
        return "desktop_observation"
    if name == "ui_inspect":
        act = str(args.get("action", "")).strip().lower()
        return "desktop_observation" if act in {"active_window", "focused_element"} else "scrolling_ui_inspection"
    if name in {"open_chrome", "open_browser", "open_file_explorer", "open_vscode", "launch_app", "app_control", "open_terminal", "run_project"}:
        return "app_launch_activation"
    if name == "manage_window":
        act = str(args.get("action", "")).strip().lower()
        if act in {"list", "get_active"}:
            return "desktop_observation"
        return "app_launch_activation"
    if name in {"keyboard_action"}:
        return "keyboard_mouse_control"
    if name == "clipboard_action":
        return "clipboard_operations"
    if name in {"browser_tabs", "youtube_control", "web_search"}:
        return "browser_navigation_tabs"
    if name in {"list_directory", "search_files", "read_text_file", "list_installed_apps", "open_path", "create_directory", "copy_file", "move_file"}:
        return "file_reading"
    if name in {"prepare_email_draft", "whatsapp_prepare_message"}:
        return "text_typing_editing"
    if name == "desktop_interact":
        act = str(args.get("action", "")).strip().lower()
        if act == "navigate":
            return "browser_navigation_tabs"
        if act == "scroll":
            return "scrolling_ui_inspection"
        if act == "type":
            return "text_typing_editing"
        if act == "focus":
            return "app_launch_activation"
        return "keyboard_mouse_control"
    return "desktop_observation"


def is_restricted_operation(tool_name: str, arguments: dict[str, Any] | None = None) -> bool:
    """Return True if an operation is genuinely sensitive/consequential and MUST always confirm."""
    name = (tool_name or "").strip().lower()
    args = arguments or {}

    if name in ALWAYS_RESTRICTED_TOOLS:
        return True
    if name != "run_project" and name.startswith(
        (
            "delete_",
            "remove_",
            "modify_",
            "install_",
            "uninstall_",
            "run_",
            "send_",
            "publish_",
            "submit_",
            "git_commit",
            "git_push",
            "commit_",
            "push_",
            "share_",
            "change_security",
            "disable_security",
        )
    ):
        return True
    if name in {"copy_file", "move_file"} and bool(args.get("overwrite", False)):
        return True
    if name == "manage_window" and str(args.get("action", "")).strip().lower() == "close":
        return True
    if name == "keyboard_action" and str(args.get("shortcut", "")).strip().lower().replace(" ", "") in {"alt+f4", "alt_f4"}:
        return True
    if name == "desktop_interact" and str(args.get("action", "")).strip().lower() == "type" and bool(args.get("press_enter", False)):
        # Submitting typed text via Enter in chat/forms counts as external submission
        return True
    if name == "desktop_interact" and str(args.get("action", "")).strip().lower() == "click":
        if is_consequential_control_name(str(args.get("control_name", ""))):
            return True
    if name == "clipboard_action" and bool(args.get("auto_submit", False)):
        return True
    return False


@dataclass(frozen=True, slots=True)
class ToolAccessDecision:
    """Evaluated execution policy for an allow-listed tool invocation."""

    allowed: bool
    needs_confirmation: bool
    reason: str = ""
    category: str = ""
    restricted: bool = False
    grant_source: str = ""  # "session" | "remembered" | "trusted_mode" | "default_read_only" | ""


class ToolPermissionPolicy:
    """Evaluates per-tool & per-category permissions across Session, Remembered, and Restricted scopes."""

    def __init__(
        self,
        trusted_desktop_mode: bool = True,
        policies: dict[str, str] | None = None,
        category_policies: dict[str, str] | None = None,
        remember_approved_permissions: bool = False,
    ) -> None:
        self.trusted_desktop_mode = bool(trusted_desktop_mode)
        self.remember_approved_permissions = bool(remember_approved_permissions)
        self._policies: dict[str, str] = dict(DEFAULT_TOOL_POLICIES)
        self._category_policies: dict[str, str] = dict(DEFAULT_CATEGORY_POLICIES)
        self._session_categories: set[str] = set()
        self._session_tools: set[str] = set()
        if policies:
            for name, val in policies.items():
                self.set_policy(name, val)
        if category_policies:
            for cat, val in category_policies.items():
                self.set_category_policy(cat, val)

    def set_trusted_desktop_mode(self, enabled: bool) -> None:
        self.trusted_desktop_mode = bool(enabled)

    def set_remember_approved_permissions(self, enabled: bool) -> None:
        self.remember_approved_permissions = bool(enabled)

    def set_policy(self, tool_name: str, policy: str) -> str:
        clean_name = tool_name.strip()
        clean_val = policy.strip().lower()
        if clean_val not in VALID_POLICY_VALUES:
            clean_val = DEFAULT_TOOL_POLICIES.get(clean_name, "ask")

        # Sensitive tools can never be globally set to "always_allow"
        if clean_name in ALWAYS_RESTRICTED_TOOLS and clean_val == "always_allow":
            clean_val = "ask"

        self._policies[clean_name] = clean_val
        return clean_val

    def get_policy(self, tool_name: str) -> str:
        return self._policies.get(tool_name, "ask")

    def set_category_policy(self, category: str, policy: str) -> str:
        clean_cat = category.strip().lower()
        clean_val = policy.strip().lower()
        if clean_val not in VALID_POLICY_VALUES:
            clean_val = DEFAULT_CATEGORY_POLICIES.get(clean_cat, "ask")
        if clean_cat in PERMISSION_CATEGORY_KEYS:
            self._category_policies[clean_cat] = clean_val
        return clean_val

    def get_category_policy(self, category: str) -> str:
        return self._category_policies.get(category.strip().lower(), "ask")

    def to_category_dict(self) -> dict[str, str]:
        return dict(self._category_policies)

    # ------------------------------------------------------------------
    # Session-scoped permission grants (in-memory unless remembered)
    # ------------------------------------------------------------------

    def grant_session_category(self, category: str) -> bool:
        clean_cat = category.strip().lower()
        if clean_cat not in PERMISSION_CATEGORY_KEYS:
            return False
        if self._category_policies.get(clean_cat) == "deny":
            return False
        self._session_categories.add(clean_cat)
        return True

    def grant_session_desktop_control(self) -> list[str]:
        """Enable session-level permissions for all safe low-risk desktop categories."""
        granted: list[str] = []
        for cat_key, _label in PERMISSION_CATEGORIES:
            if self._category_policies.get(cat_key) != "deny":
                self._session_categories.add(cat_key)
                granted.append(cat_key)
        return granted

    def grant_session_tool(self, tool_name: str) -> bool:
        clean = tool_name.strip().lower()
        if not clean or is_restricted_operation(clean):
            return False
        self._session_tools.add(clean)
        return True

    def has_session_grant(self, tool_name: str, arguments: dict[str, Any] | None = None) -> bool:
        if is_restricted_operation(tool_name, arguments):
            return False
        if tool_name.strip().lower() in self._session_tools:
            return True
        cat = get_tool_category(tool_name, arguments)
        return cat in self._session_categories

    def get_session_categories(self) -> list[str]:
        return sorted(self._session_categories)

    def clear_session_permissions(self) -> None:
        self._session_categories.clear()
        self._session_tools.clear()

    def to_dict(self) -> dict[str, str]:
        return dict(self._policies)

    def revoke_all_trusted(self) -> dict[str, str]:
        """Revoke session grants, trusted mode, and revert configurable actions back to prompt-on-use."""
        self.trusted_desktop_mode = False
        self.remember_approved_permissions = False
        self.clear_session_permissions()
        for cat_key in PERMISSION_CATEGORY_KEYS:
            self._category_policies[cat_key] = "ask"
        for tool_name in (
            "open_chrome",
            "open_browser",
            "open_file_explorer",
            "open_vscode",
            "take_screenshot",
            "save_memory",
            "desktop_interact",
            "prepare_email_draft",
            "send_email",
            "app_control",
            "clipboard_action",
            "keyboard_action",
            "browser_tabs",
            "manage_window",
            "launch_app",
            "youtube_control",
            "open_terminal",
            "whatsapp_prepare_message",
        ):
            self._policies[tool_name] = "ask"
        self._policies["get_system_info"] = "always_allow"
        return self.to_dict()

    def evaluate(
        self,
        tool_name: str,
        known_tool: bool,
        arguments: dict[str, Any] | None = None,
    ) -> ToolAccessDecision:
        """Return whether a tool may execute, ask for approval, reuse a scope, or be blocked."""
        if not known_tool:
            return ToolAccessDecision(
                allowed=False,
                needs_confirmation=False,
                reason=f"Tool '{tool_name}' is not in the authorized ORBIT AI allow-list.",
            )

        args = arguments or {}
        category = get_tool_category(tool_name, args)
        cat_label = PERMISSION_CATEGORY_LABELS.get(category, category)
        restricted = is_restricted_operation(tool_name, args)

        tool_policy = self._policies.get(tool_name, "ask")
        cat_policy = self._category_policies.get(category, "ask")

        if tool_policy == "deny":
            return ToolAccessDecision(
                allowed=False,
                needs_confirmation=False,
                reason=f"Operation '{tool_name}' is disabled by permission policy.",
                category=category,
                restricted=restricted,
            )
        if not restricted and cat_policy == "deny":
            return ToolAccessDecision(
                allowed=False,
                needs_confirmation=False,
                reason=f"Category '{cat_label}' is disabled in ORBIT AI permission settings.",
                category=category,
                restricted=restricted,
            )

        # Immutable confirmation guard for restricted operations (email send, deletes, submits, close window)
        if restricted:
            return ToolAccessDecision(
                allowed=True,
                needs_confirmation=True,
                category=category,
                restricted=True,
            )

        # Read-only window listing/active check is always permitted unless explicitly denied above
        if tool_name == "manage_window":
            w_act = str(args.get("action", "")).strip().lower()
            if w_act in {"list", "get_active"}:
                return ToolAccessDecision(
                    allowed=True,
                    needs_confirmation=False,
                    category=category,
                    grant_source="default_read_only",
                )

        # Explicit persisted tool or category allowance
        if tool_policy == "always_allow" or cat_policy == "always_allow":
            return ToolAccessDecision(
                allowed=True,
                needs_confirmation=False,
                category=category,
                grant_source="remembered",
            )

        # Active Session Permission reuse (prevents repeated prompts for approved desktop control)
        if self.has_session_grant(tool_name, args):
            return ToolAccessDecision(
                allowed=True,
                needs_confirmation=False,
                category=category,
                grant_source="session",
            )

        if self.trusted_desktop_mode and tool_name.strip().lower() in TRUSTED_AUTOMATION_TOOLS:
            return ToolAccessDecision(
                allowed=True,
                needs_confirmation=False,
                category=category,
                grant_source="trusted_mode",
            )

        return ToolAccessDecision(
            allowed=True,
            needs_confirmation=True,
            category=category,
            restricted=False,
        )
