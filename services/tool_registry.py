"""Allow-listed tool registry with strict argument validation and permission checks."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable
from urllib.parse import urlparse

from services.desktop_automation_service import DesktopAutomationService
from services.logging_service import get_logger
from services.memory_manager import MemoryManager
from services.permission_service import ToolAccessDecision, ToolPermissionPolicy
from services.quick_actions_service import QuickActionsService
from services.terminal_project_service import TerminalProjectService
from services.whatsapp_service import WhatsAppAutomationService
from services.windows_control_service import AppDiscoveryLauncher, SafeFileManager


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
    details: dict[str, Any] = field(default_factory=dict)


class ToolRegistry:
    """Maintains an explicit allow-list of safe Part 4 tools (no arbitrary shell execution)."""

    def __init__(
        self,
        quick_actions: QuickActionsService,
        memory_manager: MemoryManager,
        permission_policy: ToolPermissionPolicy | None = None,
        desktop_automation: DesktopAutomationService | None = None,
        app_launcher: AppDiscoveryLauncher | None = None,
        file_manager: SafeFileManager | None = None,
        terminal_project: TerminalProjectService | None = None,
        whatsapp_service: WhatsAppAutomationService | None = None,
    ) -> None:
        self._quick_actions = quick_actions
        self._memory = memory_manager
        self.permission_policy = permission_policy or ToolPermissionPolicy()
        self.desktop_automation = desktop_automation or DesktopAutomationService(quick_actions)
        self.app_launcher = app_launcher or AppDiscoveryLauncher()
        self.file_manager = file_manager or SafeFileManager()
        self.terminal_project = terminal_project or TerminalProjectService(file_manager=self.file_manager)
        self.whatsapp_service = whatsapp_service or WhatsAppAutomationService(
            desktop_automation=self.desktop_automation,
            app_launcher=self.app_launcher,
        )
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
                name="open_chrome",
                description="Launch Google Chrome explicitly (fails cleanly if Chrome is not installed).",
                parameters_schema={
                    "type": "object",
                    "properties": {
                        "url": {
                            "type": "string",
                            "description": "Optional http/https URL to open in Google Chrome.",
                        }
                    },
                    "additionalProperties": False,
                },
                requires_confirmation=True,
                handler=self._handle_open_chrome,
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
                name="open_vscode",
                description="Launch Visual Studio Code if installed on the user's Windows PC.",
                parameters_schema={"type": "object", "properties": {}, "additionalProperties": False},
                requires_confirmation=True,
                handler=self._handle_open_vscode,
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
        self.register(
            ToolDefinition(
                name="desktop_interact",
                description=(
                    "Visibly interact with a Windows application or Chrome webpage on screen: "
                    "focus a window, navigate Chrome to an http/https URL (clicks address bar and types URL visibly), "
                    "move mouse and click a named control (supports left/right/double-click), drag-and-drop between controls "
                    "or screen coordinates, enter text via real keyboard input with UIA readback verification, or send an "
                    "allow-listed shortcut. Keep press_enter=False unless user explicitly requests sending."
                ),
                parameters_schema={
                    "type": "object",
                    "properties": {
                        "window_title": {
                            "type": "string",
                            "description": "Substring of visible target window title (e.g. 'Chrome', 'ChatGPT', 'Gmail', 'Notepad').",
                        },
                        "action": {
                            "type": "string",
                            "enum": ["focus", "navigate", "click", "drag", "type", "shortcut", "scroll", "refresh"],
                            "description": "Visible operation to perform safely via UI Automation & real input.",
                        },
                        "text": {"type": "string", "description": "Text to type into the field when action is 'type'."},
                        "direction": {
                            "type": "string",
                            "enum": ["up", "down", "top", "bottom", "page_up", "page_down"],
                            "description": "Scroll direction when action is 'scroll' (default 'down').",
                        },
                        "amount": {
                            "type": "integer",
                            "description": "Number of scroll wheel notches when action is 'scroll' (default 3).",
                        },
                        "speed": {
                            "type": "string",
                            "enum": ["slow", "normal", "fast"],
                            "description": "Scroll speed when action is 'scroll' ('slow' for gradual reading, default 'normal').",
                        },
                        "control_name": {
                            "type": "string",
                            "description": "Accessible control name or ID (source control for 'drag'; omit or 'Message ChatGPT' for web composers).",
                        },
                        "target_control_name": {
                            "type": "string",
                            "description": "Destination accessible control name when action is 'drag'.",
                        },
                        "control_type": {
                            "type": "string",
                            "description": "Optional UIA control type filter (e.g. 'Button', 'Edit', 'Document').",
                        },
                        "button": {
                            "type": "string",
                            "enum": ["left", "right"],
                            "description": "Mouse button when action is 'click' (default 'left').",
                        },
                        "double_click": {
                            "type": "boolean",
                            "description": "Perform double-click when action is 'click'.",
                        },
                        "start_x": {"type": "integer", "description": "Start screen X coordinate for 'drag'."},
                        "start_y": {"type": "integer", "description": "Start screen Y coordinate for 'drag'."},
                        "end_x": {"type": "integer", "description": "End screen X coordinate for 'drag'."},
                        "end_y": {"type": "integer", "description": "End screen Y coordinate for 'drag'."},
                        "url": {"type": "string", "description": "Target http/https URL when action is 'navigate'."},
                        "shortcut": {
                            "type": "string",
                            "description": "Allowed UI shortcut when action is 'shortcut' (e.g. 'ctrl+l', 'tab', 'enter').",
                        },
                        "press_enter": {"type": "boolean", "description": "Press Enter after verified typing (default False; keep False unless sending)."},
                        "replace_existing": {"type": "boolean", "description": "Clear existing text before typing."},
                        "timeout_sec": {"type": "number", "description": "Optional wait timeout in seconds (default 8.0, max 15.0)."},
                    },
                    "required": ["window_title", "action"],
                    "additionalProperties": False,
                },
                requires_confirmation=True,
                handler=self._handle_desktop_interact,
            )
        )
        self.register(
            ToolDefinition(
                name="prepare_email_draft",
                description=(
                    "Open Gmail (or user-selected webmail) compose view in Chrome, fill recipient, subject, "
                    "and body, verify fields via UI Automation, and leave unsent as a draft (never sends automatically)."
                ),
                parameters_schema={
                    "type": "object",
                    "properties": {
                        "recipient": {"type": "string", "description": "Recipient email address."},
                        "subject": {"type": "string", "description": "Optional email subject."},
                        "body": {"type": "string", "description": "Email draft message body."},
                        "service": {
                            "type": "string",
                            "enum": ["gmail", "outlook_web"],
                            "description": "Email web service (defaults to gmail).",
                        },
                    },
                    "required": ["recipient", "body"],
                    "additionalProperties": False,
                },
                requires_confirmation=True,
                handler=self._handle_prepare_email_draft,
            )
        )
        self.register(
            ToolDefinition(
                name="send_email",
                description=(
                    "Send an already prepared and verified email draft in Chrome. ALWAYS requires explicit user confirmation."
                ),
                parameters_schema={
                    "type": "object",
                    "properties": {
                        "recipient": {"type": "string", "description": "Verified recipient email address to send to."}
                    },
                    "required": ["recipient"],
                    "additionalProperties": False,
                },
                requires_confirmation=True,
                handler=self._handle_send_email,
            )
        )
        self.register(
            ToolDefinition(
                name="youtube_control",
                description=(
                    "Open Chrome, search YouTube for a song/music video, visibly click a non-ad result, "
                    "verify active playback, or control playback (pause, resume, next, previous, volume_up, volume_down, stop)."
                ),
                parameters_schema={
                    "type": "object",
                    "properties": {
                        "action": {
                            "type": "string",
                            "enum": [
                                "play_song",
                                "pause",
                                "resume",
                                "next",
                                "previous",
                                "skip_forward",
                                "skip_backward",
                                "volume_up",
                                "volume_down",
                                "scroll_down",
                                "scroll_up",
                                "stop",
                            ],
                            "description": "YouTube playback operation to perform.",
                        },
                        "query": {
                            "type": "string",
                            "description": "Song, video, or tutorial topic when action is 'play_song'.",
                        },
                    },
                    "required": ["action"],
                    "additionalProperties": False,
                },
                requires_confirmation=True,
                handler=self._handle_youtube_control,
            )
        )
        self.register(
            ToolDefinition(
                name="open_terminal",
                description="Open a new visible Windows Terminal or PowerShell window safely in an optional user directory.",
                parameters_schema={
                    "type": "object",
                    "properties": {
                        "directory": {"type": "string", "description": "Optional permitted working directory."},
                        "title": {"type": "string", "description": "Optional terminal tab/window title."},
                    },
                    "additionalProperties": False,
                },
                requires_confirmation=True,
                handler=self._handle_open_terminal,
            )
        )
        self.register(
            ToolDefinition(
                name="execute_command",
                description=(
                    "Execute a PowerShell or CMD command with strict confirmation gating, timeout enforcement, "
                    "and actual stdout/stderr/exit-code output capture. Destructive system commands are blocked."
                ),
                parameters_schema={
                    "type": "object",
                    "properties": {
                        "command": {"type": "string", "description": "Command text to execute."},
                        "shell": {
                            "type": "string",
                            "enum": ["powershell", "cmd"],
                            "description": "Shell interpreter (default 'powershell').",
                        },
                        "cwd": {"type": "string", "description": "Optional existing working directory."},
                        "timeout_sec": {
                            "type": "number",
                            "minimum": 0.5,
                            "maximum": 120.0,
                            "description": "Execution timeout in seconds (default 30.0).",
                        },
                    },
                    "required": ["command"],
                    "additionalProperties": False,
                },
                requires_confirmation=True,
                handler=self._handle_execute_command,
            )
        )
        self.register(
            ToolDefinition(
                name="run_project",
                description=(
                    "Locate a local project dynamically by name, inspect its package/Python startup config, "
                    "open a new visible Windows Terminal/PowerShell running the dev command, and verify startup."
                ),
                parameters_schema={
                    "type": "object",
                    "properties": {
                        "project_name": {"type": "string", "description": "Project folder or name (e.g. 'QuickFixe')."},
                    },
                    "required": ["project_name"],
                    "additionalProperties": False,
                },
                requires_confirmation=True,
                handler=self._handle_run_project,
            )
        )
        self.register(
            ToolDefinition(
                name="whatsapp_prepare_message",
                description=(
                    "Open/activate WhatsApp Desktop or Web, search a contact, resolve duplicates safely, "
                    "enter the draft message without sending, and ask confirmation."
                ),
                parameters_schema={
                    "type": "object",
                    "properties": {
                        "contact_name": {"type": "string", "description": "WhatsApp contact or conversation name to search."},
                        "message": {"type": "string", "description": "Optional message draft to enter without sending."},
                        "selected_contact": {"type": "string", "description": "Exact contact name chosen when disambiguating duplicates."},
                    },
                    "required": ["contact_name"],
                    "additionalProperties": False,
                },
                requires_confirmation=True,
                handler=self._handle_whatsapp_prepare_message,
            )
        )
        self.register(
            ToolDefinition(
                name="whatsapp_send_message",
                description=(
                    "Send an already verified WhatsApp draft message. ALWAYS requires explicit user confirmation "
                    "and an open verified chat matching the recipient."
                ),
                parameters_schema={
                    "type": "object",
                    "properties": {
                        "recipient": {"type": "string", "description": "Verified WhatsApp contact name."},
                        "message": {"type": "string", "description": "Exact approved message text to send."},
                    },
                    "required": ["recipient", "message"],
                    "additionalProperties": False,
                },
                requires_confirmation=True,
                handler=self._handle_whatsapp_send_message,
            )
        )
        self.register(
            ToolDefinition(
                name="list_installed_apps",
                description="Discover verified installed Windows applications (optional search query).",
                parameters_schema={
                    "type": "object",
                    "properties": {"query": {"type": "string", "description": "Optional app name filter."}},
                    "additionalProperties": False,
                },
                requires_confirmation=False,
                handler=self._handle_list_installed_apps,
            )
        )
        self.register(
            ToolDefinition(
                name="launch_app",
                description="Safely launch an installed Windows application by natural-language name (e.g. 'Calculator', 'Notepad', 'Edge', 'Spotify').",
                parameters_schema={
                    "type": "object",
                    "properties": {"app_name": {"type": "string", "description": "Installed application name to launch."}},
                    "required": ["app_name"],
                    "additionalProperties": False,
                },
                requires_confirmation=True,
                handler=self._handle_launch_app,
            )
        )
        self.register(
            ToolDefinition(
                name="list_directory",
                description="List files and subfolders inside a permitted Windows user directory (e.g. 'Desktop', 'Documents', 'Downloads').",
                parameters_schema={
                    "type": "object",
                    "properties": {
                        "path": {"type": "string", "description": "Folder name or user path (defaults to 'Desktop')."},
                        "limit": {"type": "integer", "description": "Maximum entries to list (default 80)."},
                    },
                    "additionalProperties": False,
                },
                requires_confirmation=False,
                handler=self._handle_list_directory,
            )
        )
        self.register(
            ToolDefinition(
                name="search_files",
                description="Search for files or folders by name inside permitted user directories.",
                parameters_schema={
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "Filename substring to search for."},
                        "root_path": {"type": "string", "description": "Root user folder (defaults to 'Documents')."},
                        "max_results": {"type": "integer", "description": "Maximum matches to return (default 25)."},
                    },
                    "required": ["query"],
                    "additionalProperties": False,
                },
                requires_confirmation=False,
                handler=self._handle_search_files,
            )
        )
        self.register(
            ToolDefinition(
                name="open_path",
                description="Open a permitted user folder or safe non-executable document file in its default Windows app.",
                parameters_schema={
                    "type": "object",
                    "properties": {"path": {"type": "string", "description": "Permitted folder or document path to open."}},
                    "required": ["path"],
                    "additionalProperties": False,
                },
                requires_confirmation=True,
                handler=self._handle_open_path,
            )
        )
        self.register(
            ToolDefinition(
                name="read_text_file",
                description="Read a supported plain-text file (.txt, .md, .json, .csv, .log, .py, etc.) inside permitted user directories.",
                parameters_schema={
                    "type": "object",
                    "properties": {
                        "path": {"type": "string", "description": "Permitted text file path."},
                        "max_chars": {"type": "integer", "description": "Maximum characters to return (default 4000)."},
                    },
                    "required": ["path"],
                    "additionalProperties": False,
                },
                requires_confirmation=True,
                handler=self._handle_read_text_file,
            )
        )
        self.register(
            ToolDefinition(
                name="create_directory",
                description="Create a new folder inside a permitted user directory.",
                parameters_schema={
                    "type": "object",
                    "properties": {"path": {"type": "string", "description": "Folder path to create under user directories."}},
                    "required": ["path"],
                    "additionalProperties": False,
                },
                requires_confirmation=True,
                handler=self._handle_create_directory,
            )
        )
        self.register(
            ToolDefinition(
                name="copy_file",
                description="Copy a file within permitted user directories (requires overwrite=True + confirmation if destination exists).",
                parameters_schema={
                    "type": "object",
                    "properties": {
                        "source": {"type": "string", "description": "Source file path."},
                        "destination": {"type": "string", "description": "Destination file or folder path."},
                        "overwrite": {"type": "boolean", "description": "Set True only after user approves overwriting an existing target."},
                    },
                    "required": ["source", "destination"],
                    "additionalProperties": False,
                },
                requires_confirmation=True,
                handler=self._handle_copy_file,
            )
        )
        self.register(
            ToolDefinition(
                name="move_file",
                description="Move or rename a file within permitted user directories (requires overwrite=True + confirmation if destination exists).",
                parameters_schema={
                    "type": "object",
                    "properties": {
                        "source": {"type": "string", "description": "Source file path."},
                        "destination": {"type": "string", "description": "Destination file or folder path."},
                        "overwrite": {"type": "boolean", "description": "Set True only after user approves overwriting an existing target."},
                    },
                    "required": ["source", "destination"],
                    "additionalProperties": False,
                },
                requires_confirmation=True,
                handler=self._handle_move_file,
            )
        )
        self.register(
            ToolDefinition(
                name="app_control",
                description=(
                    "Find, activate without duplicate launches, or launch Windows desktop applications "
                    "(e.g. Antigravity, Google Chrome, Microsoft Edge, Windows Terminal, PowerShell, File Explorer, WhatsApp)."
                ),
                parameters_schema={
                    "type": "object",
                    "properties": {
                        "action": {
                            "type": "string",
                            "enum": ["find", "activate", "launch"],
                            "description": "Whether to check app status ('find'), bring running window to front ('activate'), or open/activate ('launch').",
                        },
                        "app_name": {
                            "type": "string",
                            "description": "Application name (e.g. 'Antigravity', 'Chrome', 'Windows Terminal').",
                        },
                        "timeout_sec": {
                            "type": "number",
                            "minimum": 1,
                            "maximum": 30,
                            "description": "Max seconds to wait for app startup/activation.",
                        },
                    },
                    "required": ["action", "app_name"],
                    "additionalProperties": False,
                },
                requires_confirmation=True,
                handler=self._handle_app_control,
            )
        )
        self.register(
            ToolDefinition(
                name="ui_inspect",
                description=(
                    "Inspect the active foreground application, focused input element, paginated UI elements, "
                    "find specific controls, or read element text via Windows UI Automation."
                ),
                parameters_schema={
                    "type": "object",
                    "properties": {
                        "action": {
                            "type": "string",
                            "enum": ["active_window", "focused_element", "enumerate", "find", "read", "browser_semantics"],
                            "description": "Inspection action to execute.",
                        },
                        "window_title": {"type": "string", "description": "Optional target window title or app name."},
                        "name": {"type": "string", "description": "Element name or label filter."},
                        "automation_id": {"type": "string", "description": "Exact UI AutomationId filter."},
                        "control_type": {"type": "string", "description": "UIA ControlType filter (e.g. EditControl, ButtonControl)."},
                        "include_offscreen": {"type": "boolean", "description": "Include offscreen elements."},
                        "offset": {"type": "integer", "minimum": 0, "description": "Pagination offset."},
                        "limit": {"type": "integer", "minimum": 1, "maximum": 200, "description": "Pagination limit."},
                    },
                    "required": ["action"],
                    "additionalProperties": False,
                },
                requires_confirmation=False,
                handler=self._handle_ui_inspect,
            )
        )
        self.register(
            ToolDefinition(
                name="clipboard_action",
                description=(
                    "Read/set Windows clipboard, copy selected text or element text via Ctrl+C, "
                    "paste safely into target windows without auto-submitting, or verify clipboard content."
                ),
                parameters_schema={
                    "type": "object",
                    "properties": {
                        "action": {
                            "type": "string",
                            "enum": ["get", "set", "copy_selected", "copy_element", "paste", "verify"],
                            "description": "Clipboard operation.",
                        },
                        "window_title": {"type": "string", "description": "Target window title or app (e.g. 'Antigravity', 'Chrome')."},
                        "text": {"type": "string", "description": "Text to set, paste, or verify against."},
                        "control_name": {"type": "string", "description": "Optional UI element label for copy_element/paste."},
                        "control_type": {"type": "string", "description": "Optional UIA ControlType."},
                        "restore_clipboard": {"type": "boolean", "description": "Restore previous clipboard after temporary paste."},
                    },
                    "required": ["action"],
                    "additionalProperties": False,
                },
                requires_confirmation=True,
                handler=self._handle_clipboard_action,
            )
        )
        self.register(
            ToolDefinition(
                name="keyboard_action",
                description=(
                    "Execute validated Windows keyboard keys and shortcuts (e.g. win+v, ctrl+shift+s, ctrl+shift+p, "
                    "ctrl+tab, ctrl+shift+tab, ctrl+1..ctrl+9, ctrl+t, ctrl+w, ctrl+c, ctrl+v, ctrl+a, ctrl+s, "
                    "alt+tab, enter, escape, home, end, pageup, pagedown) with modifier cleanup and focus verification."
                ),
                parameters_schema={
                    "type": "object",
                    "properties": {
                        "shortcut": {"type": "string", "description": "Key or shortcut combination (e.g. 'win+v', 'ctrl+shift+s', 'ctrl+shift+p')."},
                        "window_title": {"type": "string", "description": "Target window to focus/verify before sending shortcut."},
                        "hold_delay_s": {"type": "number", "minimum": 0.005, "maximum": 0.5, "description": "Key hold duration in seconds."},
                    },
                    "required": ["shortcut"],
                    "additionalProperties": False,
                },
                requires_confirmation=True,
                handler=self._handle_keyboard_action,
            )
        )
        self.register(
            ToolDefinition(
                name="browser_tabs",
                description=(
                    "Accurate Google Chrome tab and window management: list open tabs, open URL in a NEW tab (Ctrl+T), "
                    "open URL in a SEPARATE Chrome window (Ctrl+N), switch to tab index 1..9 or by name/site, "
                    "next tab (Ctrl+Tab), previous tab (Ctrl+Shift+Tab), close active tab (Ctrl+W), or restore tab (Ctrl+Shift+T)."
                ),
                parameters_schema={
                    "type": "object",
                    "properties": {
                        "action": {
                            "type": "string",
                            "enum": [
                                "list_tabs",
                                "open_new_tab",
                                "open_new_window",
                                "switch_tab",
                                "back_to_tab",
                                "next_tab",
                                "previous_tab",
                                "close_tab",
                                "restore_tab",
                                "refresh",
                            ],
                            "description": "Browser tab/window action.",
                        },
                        "url": {"type": "string", "description": "Target URL or website when opening a new tab or separate window."},
                        "tab_query": {"type": "string", "description": "Tab title or site keyword to switch back to (e.g. 'ChatGPT')."},
                        "tab_index": {"type": "integer", "minimum": 1, "maximum": 9, "description": "1-based Chrome tab index (1-8; 9=last tab)."},
                        "timeout_sec": {"type": "number", "minimum": 1, "maximum": 20, "description": "Wait timeout in seconds."},
                    },
                    "required": ["action"],
                    "additionalProperties": False,
                },
                requires_confirmation=True,
                handler=self._handle_browser_tabs,
            )
        )
        self.register(
            ToolDefinition(
                name="manage_window",
                description=(
                    "Manage open Windows desktop windows: list open windows, get active window, focus/switch, "
                    "minimize, maximize, restore, or close a window (closing always requires explicit confirmation)."
                ),
                parameters_schema={
                    "type": "object",
                    "properties": {
                        "action": {
                            "type": "string",
                            "enum": ["list", "get_active", "focus", "minimize", "maximize", "restore", "close"],
                            "description": "Window management action.",
                        },
                        "window_title": {
                            "type": "string",
                            "description": "Substring of target window title (required for focus/minimize/maximize/restore/close).",
                        },
                    },
                    "required": ["action"],
                    "additionalProperties": False,
                },
                requires_confirmation=True,
                handler=self._handle_manage_window,
            )
        )
        self.register(
            ToolDefinition(
                name="web_search",
                description=(
                    "Open a Google Search query in Chrome, inspect visible search results safely via UIA, "
                    "and report relevant results clearly distinguishing verified facts from unverified web snippets."
                ),
                parameters_schema={
                    "type": "object",
                    "properties": {
                        "query": {
                            "type": "string",
                            "description": "The web search query (e.g. 'Prasad Dommeti').",
                        },
                        "timeout_sec": {
                            "type": "number",
                            "minimum": 2,
                            "maximum": 20,
                            "description": "Wait timeout in seconds (default 10.0).",
                        },
                    },
                    "required": ["query"],
                    "additionalProperties": False,
                },
                requires_confirmation=True,
                handler=self._handle_web_search,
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

    def evaluate_permission(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
    ) -> ToolAccessDecision:
        """Evaluate user permission policy and safety boundaries for a tool."""
        return self.permission_policy.evaluate(name, known_tool=name in self._tools, arguments=arguments)

    def validate_call(self, name: str, arguments: dict[str, Any]) -> tuple[bool, str]:
        """Validate that a tool is allow-listed and its arguments pass security checks."""
        tool = self._tools.get(name)
        if tool is None:
            return False, f"Tool '{name}' is not in the authorized ORBIT AI allow-list."
        if not isinstance(arguments, dict):
            return False, f"Tool '{name}' arguments must be a dictionary."
        decision = self.evaluate_permission(name, arguments=arguments)
        if not decision.allowed:
            return False, decision.reason

        if name == "open_browser":
            url = str(arguments.get("url", "https://www.google.com")).strip() or "https://www.google.com"
            parsed = urlparse(url)
            if parsed.scheme not in {"http", "https"} or not parsed.netloc:
                return False, "open_browser only permits valid http:// or https:// URLs."
        elif name == "open_chrome":
            url = str(arguments.get("url", "")).strip()
            if url:
                parsed = urlparse(url)
                if parsed.scheme not in {"http", "https"} or not parsed.netloc:
                    return False, "open_chrome only permits valid http:// or https:// URLs."
        elif name == "save_memory":
            content = str(arguments.get("content", "")).strip()
            if not content:
                return False, "save_memory requires non-empty 'content'."
            if len(content) > 500:
                return False, "save_memory content exceeds 500 characters."
        elif name == "desktop_interact":
            win_title = str(arguments.get("window_title", "")).strip()
            act = str(arguments.get("action", "")).strip().lower()
            if act not in {"focus", "navigate", "click", "drag", "type", "shortcut", "scroll", "refresh"}:
                return False, f"Unsupported desktop_interact action '{act}'."
            if not win_title and act not in {"scroll", "shortcut", "click", "type", "refresh"}:
                return False, f"desktop_interact action '{act}' requires non-empty 'window_title'."
            if act == "navigate":
                url = str(arguments.get("url") or arguments.get("text") or "").strip()
                parsed = urlparse(url)
                if parsed.scheme not in {"http", "https"} or not parsed.netloc:
                    return False, "desktop_interact navigate requires a valid http:// or https:// URL."
            elif act == "type" and not str(arguments.get("text", "")):
                return False, "desktop_interact type requires non-empty 'text'."
            elif act == "click" and not str(arguments.get("control_name", "")).strip():
                return False, "desktop_interact click requires 'control_name'."
            elif act == "drag":
                has_controls = bool(str(arguments.get("control_name", "")).strip() and str(arguments.get("target_control_name", "")).strip())
                has_coords = all(arguments.get(k) is not None for k in ("start_x", "start_y", "end_x", "end_y"))
                if not (has_controls or has_coords):
                    return False, "desktop_interact drag requires control_name+target_control_name or start/end coordinates."
        elif name in {"prepare_email_draft", "send_email"}:
            recipient = str(arguments.get("recipient", "")).strip()
            if "@" not in recipient or "." not in recipient.split("@")[-1]:
                return False, f"{name} requires a valid email recipient address."
            if name == "prepare_email_draft" and not str(arguments.get("body", "")).strip():
                return False, "prepare_email_draft requires non-empty 'body'."
        elif name == "launch_app":
            if not str(arguments.get("app_name", "")).strip():
                return False, "launch_app requires non-empty 'app_name'."
        elif name == "search_files":
            if not str(arguments.get("query", "")).strip():
                return False, "search_files requires non-empty 'query'."
        elif name in {"open_path", "read_text_file", "create_directory"}:
            if not str(arguments.get("path", "")).strip():
                return False, f"{name} requires non-empty 'path'."
        elif name in {"copy_file", "move_file"}:
            if not str(arguments.get("source", "")).strip() or not str(arguments.get("destination", "")).strip():
                return False, f"{name} requires non-empty 'source' and 'destination'."
        elif name == "manage_window":
            act = str(arguments.get("action", "")).strip().lower()
            if act not in {"list", "get_active", "focus", "minimize", "maximize", "restore", "close"}:
                return False, f"Unsupported manage_window action '{act}'."
            if act not in {"list", "get_active"} and not str(arguments.get("window_title", "")).strip():
                return False, f"manage_window action '{act}' requires non-empty 'window_title'."
        elif name == "youtube_control":
            act = str(arguments.get("action", "")).strip().lower()
            valid_yt = {
                "play_song",
                "pause",
                "resume",
                "next",
                "previous",
                "skip_forward",
                "skip_backward",
                "volume_up",
                "volume_down",
                "scroll_down",
                "scroll_up",
                "stop",
            }
            if act not in valid_yt:
                return False, f"Unsupported youtube_control action '{act}'."
            if act == "play_song" and not str(arguments.get("query", "")).strip():
                return False, "youtube_control action 'play_song' requires a non-empty song/topic 'query'."
        elif name == "run_project":
            if not str(arguments.get("project_name", "")).strip():
                return False, "run_project requires non-empty 'project_name'."
        elif name == "execute_command":
            if not str(arguments.get("command", "")).strip():
                return False, "execute_command requires non-empty 'command'."
        elif name == "whatsapp_prepare_message":
            if not str(arguments.get("contact_name", "")).strip():
                return False, "whatsapp_prepare_message requires non-empty 'contact_name'."
        elif name == "whatsapp_send_message":
            if not str(arguments.get("recipient", "")).strip() or not str(arguments.get("message", "")).strip():
                return False, "whatsapp_send_message requires non-empty verified 'recipient' and 'message'."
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

    def _handle_open_chrome(self, args: dict[str, Any]) -> ToolExecutionResult:
        url = str(args.get("url", "")).strip()
        res = self.desktop_automation.open_chrome_visibly(url=url)
        details = dict(res.details or {})
        details.setdefault("action_status", res.resolved_status.value)
        return ToolExecutionResult(res.success, "open_chrome", res.message, "" if res.success else res.message, details)

    def _handle_open_browser(self, args: dict[str, Any]) -> ToolExecutionResult:
        url = str(args.get("url", "https://www.google.com")).strip() or "https://www.google.com"
        res = self._quick_actions.open_browser(url=url)
        return ToolExecutionResult(res.success, "open_browser", f"{res.message} ({url})", "" if res.success else res.message)

    def _handle_open_explorer(self, _args: dict[str, Any]) -> ToolExecutionResult:
        res = self._quick_actions.open_file_explorer()
        return ToolExecutionResult(res.success, "open_file_explorer", res.message, "" if res.success else res.message)

    def _handle_open_vscode(self, _args: dict[str, Any]) -> ToolExecutionResult:
        res = self._quick_actions.open_vscode()
        return ToolExecutionResult(res.success, "open_vscode", f"{res.message} {res.detail}".strip(), "" if res.success else res.message)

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

    def _handle_desktop_interact(self, args: dict[str, Any]) -> ToolExecutionResult:
        raw_timeout = args.get("timeout_sec", 8.0)
        try:
            timeout_sec = max(0.5, min(15.0, float(raw_timeout)))
        except (TypeError, ValueError):
            timeout_sec = 8.0
        res = self.desktop_automation.interact(
            window_title=str(args.get("window_title", "")),
            action=str(args.get("action", "")),
            text=str(args.get("text", "")),
            control_name=str(args.get("control_name", "")),
            control_type=str(args.get("control_type", "")),
            target_control_name=str(args.get("target_control_name", "")),
            shortcut=str(args.get("shortcut", "")),
            url=str(args.get("url", "")),
            direction=str(args.get("direction", "down") or "down"),
            amount=int(args.get("amount", 3) or 3),
            speed=str(args.get("speed", "normal") or "normal"),
            button=str(args.get("button", "left") or "left"),
            double_click=bool(args.get("double_click", False)),
            start_x=args.get("start_x"),
            start_y=args.get("start_y"),
            end_x=args.get("end_x"),
            end_y=args.get("end_y"),
            press_enter=bool(args.get("press_enter", False)),
            replace_existing=bool(args.get("replace_existing", False)),
            timeout_sec=timeout_sec,
        )
        details = dict(res.details or {})
        details.setdefault("action_status", res.resolved_status.value)
        return ToolExecutionResult(res.success, "desktop_interact", res.message, "" if res.success else res.message, details)

    def _handle_prepare_email_draft(self, args: dict[str, Any]) -> ToolExecutionResult:
        res = self.desktop_automation.prepare_email_draft(
            recipient=str(args.get("recipient", "")),
            subject=str(args.get("subject", "")),
            body=str(args.get("body", "")),
            service=str(args.get("service", "gmail")),
        )
        return ToolExecutionResult(res.success, "prepare_email_draft", res.message, "" if res.success else res.message)

    def _handle_send_email(self, args: dict[str, Any]) -> ToolExecutionResult:
        res = self.desktop_automation.send_email_draft(recipient=str(args.get("recipient", "")))
        return ToolExecutionResult(res.success, "send_email", res.message, "" if res.success else res.message)

    def _handle_list_installed_apps(self, args: dict[str, Any]) -> ToolExecutionResult:
        res = self.app_launcher.list_apps(query=str(args.get("query", "")))
        return ToolExecutionResult(res.success, "list_installed_apps", res.message, "" if res.success else res.message)

    def _handle_launch_app(self, args: dict[str, Any]) -> ToolExecutionResult:
        app_name = str(args.get("app_name", "")).strip()
        if not app_name:
            return ToolExecutionResult(
                False,
                "launch_app",
                "",
                "Application name cannot be empty.",
                {"action_status": "ACTION_FAILED"},
            )

        from services.windows_control_service import find_running_processes

        running = find_running_processes(app_name)
        matching_win = None
        if self.desktop_automation is not None:
            find_win_fn = getattr(self.desktop_automation, "_find_matching_windows", None)
            if callable(find_win_fn):
                try:
                    wins = find_win_fn(app_name)
                    if wins:
                        matching_win = wins[0]
                except Exception:
                    matching_win = None

            if running or matching_win is not None or getattr(self.desktop_automation, "_app_launcher", None) is self.app_launcher:
                d_res = self.desktop_automation.launch_application(app_name)
                details = dict(d_res.details or {})
                details.setdefault("action_status", d_res.resolved_status.value)
                return ToolExecutionResult(d_res.success, "launch_app", d_res.message, "" if d_res.success else d_res.message, details)

        res = self.app_launcher.launch(app_name=app_name)
        if not res.success and (running or matching_win is not None) and self.desktop_automation is not None:
            d_res = self.desktop_automation.launch_application(app_name)
            details = dict(d_res.details or {})
            details.setdefault("action_status", d_res.resolved_status.value)
            return ToolExecutionResult(d_res.success, "launch_app", d_res.message, "" if d_res.success else d_res.message, details)

        status_val = "SUCCESS_VERIFIED" if res.success else "APPLICATION_NOT_AVAILABLE"
        details = dict(res.data or {})
        details.setdefault("action_status", status_val)
        return ToolExecutionResult(res.success, "launch_app", res.message, "" if res.success else res.message, details)

    def _handle_web_search(self, args: dict[str, Any]) -> ToolExecutionResult:
        if not self.desktop_automation:
            return ToolExecutionResult(
                False,
                "web_search",
                "",
                "Desktop automation service is not configured.",
                {"action_status": "ACTION_FAILED"},
            )
        raw_timeout = args.get("timeout_sec", 10.0)
        try:
            timeout_sec = max(2.0, min(20.0, float(raw_timeout)))
        except (TypeError, ValueError):
            timeout_sec = 10.0
        res = self.desktop_automation.research_web(
            query=str(args.get("query", "")),
            timeout_sec=timeout_sec,
        )
        details = dict(res.details or {})
        details.setdefault("action_status", res.resolved_status.value)
        return ToolExecutionResult(res.success, "web_search", res.message, "" if res.success else res.message, details)

    def _handle_list_directory(self, args: dict[str, Any]) -> ToolExecutionResult:
        raw_lim = args.get("limit", 80)
        limit = int(raw_lim) if isinstance(raw_lim, int) else 80
        res = self.file_manager.list_directory(path=str(args.get("path", "Desktop") or "Desktop"), limit=limit)
        return ToolExecutionResult(res.success, "list_directory", res.message, "" if res.success else res.message)

    def _handle_search_files(self, args: dict[str, Any]) -> ToolExecutionResult:
        raw_max = args.get("max_results", 25)
        max_res = int(raw_max) if isinstance(raw_max, int) else 25
        res = self.file_manager.search_files(
            query=str(args.get("query", "")),
            root_path=str(args.get("root_path", "Documents") or "Documents"),
            max_results=max_res,
        )
        return ToolExecutionResult(res.success, "search_files", res.message, "" if res.success else res.message)

    def _handle_open_path(self, args: dict[str, Any]) -> ToolExecutionResult:
        res = self.file_manager.open_path(path=str(args.get("path", "")))
        return ToolExecutionResult(res.success, "open_path", res.message, "" if res.success else res.message)

    def _handle_read_text_file(self, args: dict[str, Any]) -> ToolExecutionResult:
        raw_chars = args.get("max_chars", 4000)
        max_chars = int(raw_chars) if isinstance(raw_chars, int) else 4000
        res = self.file_manager.read_text_file(path=str(args.get("path", "")), max_chars=max_chars)
        return ToolExecutionResult(res.success, "read_text_file", res.message, "" if res.success else res.message)

    def _handle_create_directory(self, args: dict[str, Any]) -> ToolExecutionResult:
        res = self.file_manager.create_directory(path=str(args.get("path", "")))
        return ToolExecutionResult(res.success, "create_directory", res.message, "" if res.success else res.message)

    def _handle_copy_file(self, args: dict[str, Any]) -> ToolExecutionResult:
        res = self.file_manager.copy_file(
            source=str(args.get("source", "")),
            destination=str(args.get("destination", "")),
            overwrite=bool(args.get("overwrite", False)),
        )
        return ToolExecutionResult(res.success, "copy_file", res.message, "" if res.success else res.message)

    def _handle_move_file(self, args: dict[str, Any]) -> ToolExecutionResult:
        res = self.file_manager.move_file(
            source=str(args.get("source", "")),
            destination=str(args.get("destination", "")),
            overwrite=bool(args.get("overwrite", False)),
        )
        return ToolExecutionResult(res.success, "move_file", res.message, "" if res.success else res.message)

    def _handle_manage_window(self, args: dict[str, Any]) -> ToolExecutionResult:
        res = self.desktop_automation.manage_window(
            action=str(args.get("action", "")),
            window_title=str(args.get("window_title", "")),
        )
        return ToolExecutionResult(res.success, "manage_window", res.message, "" if res.success else res.message)

    def _handle_youtube_control(self, args: dict[str, Any]) -> ToolExecutionResult:
        res = self.desktop_automation.control_youtube_playback(
            action=str(args.get("action", "")),
            query=str(args.get("query", "")),
        )
        return ToolExecutionResult(res.success, "youtube_control", res.message, "" if res.success else res.message)

    def _handle_open_terminal(self, args: dict[str, Any]) -> ToolExecutionResult:
        res = self.terminal_project.open_terminal(
            directory=str(args.get("directory", "")),
            title=str(args.get("title", "ORBIT Terminal") or "ORBIT Terminal"),
        )
        return ToolExecutionResult(res.success, "open_terminal", res.message, "" if res.success else res.message)

    def _handle_execute_command(self, args: dict[str, Any]) -> ToolExecutionResult:
        raw_timeout = args.get("timeout_sec", 30.0)
        try:
            timeout_sec = max(0.5, min(120.0, float(raw_timeout)))
        except (TypeError, ValueError):
            timeout_sec = 30.0
        res = self.terminal_project.execute_command(
            command=str(args.get("command", "")),
            shell=str(args.get("shell", "powershell") or "powershell"),
            cwd=str(args.get("cwd", "")),
            timeout_sec=timeout_sec,
        )
        details = dict(res.details or {})
        details.setdefault("automation_state", res.resolved_automation_state.value)
        return ToolExecutionResult(
            res.success,
            "execute_command",
            res.message,
            "" if res.success else res.message,
            details,
        )

    def _handle_run_project(self, args: dict[str, Any]) -> ToolExecutionResult:
        res = self.terminal_project.run_project(project_name=str(args.get("project_name", "")))
        details = dict(res.details or {})
        details.setdefault("action_status", "SUCCESS_VERIFIED" if res.success and details.get("http_verified") else ("ACTION_SENT_NOT_VERIFIED" if res.success else "ACTION_FAILED"))
        return ToolExecutionResult(res.success, "run_project", res.message, "" if res.success else res.message, details)

    def _handle_whatsapp_prepare_message(self, args: dict[str, Any]) -> ToolExecutionResult:
        res = self.whatsapp_service.search_and_prepare_message(
            contact_name=str(args.get("contact_name", "")),
            message_text=str(args.get("message", "")),
            selected_contact=str(args.get("selected_contact", "")),
        )
        return ToolExecutionResult(res.success, "whatsapp_prepare_message", res.message, "" if res.success else res.message, dict(res.details))

    def _handle_whatsapp_send_message(self, args: dict[str, Any]) -> ToolExecutionResult:
        res = self.whatsapp_service.send_prepared_message(
            recipient=str(args.get("recipient", "")),
            expected_message=str(args.get("message", "")),
        )
        return ToolExecutionResult(res.success, "whatsapp_send_message", res.message, "" if res.success else res.message, dict(res.details))

    def _handle_app_control(self, args: dict[str, Any]) -> ToolExecutionResult:
        if not self.desktop_automation:
            return ToolExecutionResult(False, "app_control", "", "Desktop automation service is not configured.")
        action = str(args.get("action", "")).strip().lower()
        app_name = str(args.get("app_name", "")).strip()
        timeout_sec = float(args.get("timeout_sec", 12.0) or 12.0)
        if action == "find":
            res = self.desktop_automation.find_application(app_name)
        elif action == "activate":
            res = self.desktop_automation.activate_application(app_name)
        elif action == "launch":
            res = self.desktop_automation.launch_application(app_name, timeout_sec=timeout_sec)
        else:
            return ToolExecutionResult(False, "app_control", "", f"Unsupported app_control action '{action}'.")
        return ToolExecutionResult(res.success, "app_control", res.message, "" if res.success else res.message, dict(res.details))

    def _handle_ui_inspect(self, args: dict[str, Any]) -> ToolExecutionResult:
        if not self.desktop_automation:
            return ToolExecutionResult(False, "ui_inspect", "", "Desktop automation service is not configured.")
        action = str(args.get("action", "")).strip().lower()
        win = str(args.get("window_title", "")).strip()
        name = str(args.get("name", "")).strip()
        aid = str(args.get("automation_id", "")).strip()
        ctype = str(args.get("control_type", "")).strip()
        if action == "active_window":
            res = self.desktop_automation.inspect_active_window()
        elif action == "focused_element":
            res = self.desktop_automation.get_focused_element()
        elif action == "enumerate":
            res = self.desktop_automation.enumerate_ui_elements(
                window_query=win,
                control_type=ctype,
                name_filter=name or aid,
                include_offscreen=bool(args.get("include_offscreen", False)),
                offset=int(args.get("offset", 0) or 0),
                limit=int(args.get("limit", 60) or 60),
            )
        elif action == "find":
            res = self.desktop_automation.find_element(
                window_query=win,
                name=name,
                automation_id=aid,
                control_type=ctype,
            )
        elif action == "read":
            res = self.desktop_automation.read_element_text(
                window_title=win,
                control_name=name or aid,
                control_type=ctype,
            )
        elif action == "browser_semantics":
            res = self.desktop_automation.inspect_browser_semantics(window_query=win or "Chrome")
        else:
            return ToolExecutionResult(False, "ui_inspect", "", f"Unsupported ui_inspect action '{action}'.")
        details = dict(res.details or {})
        details.setdefault("action_status", res.resolved_status.value)
        return ToolExecutionResult(res.success, "ui_inspect", res.message, "" if res.success else res.message, details)

    def _handle_clipboard_action(self, args: dict[str, Any]) -> ToolExecutionResult:
        if not self.desktop_automation:
            return ToolExecutionResult(False, "clipboard_action", "", "Desktop automation service is not configured.")
        action = str(args.get("action", "")).strip().lower()
        win = str(args.get("window_title", "")).strip()
        text = args.get("text")
        cname = str(args.get("control_name", "")).strip()
        ctype = str(args.get("control_type", "")).strip()
        restore = bool(args.get("restore_clipboard", False))

        if action == "get":
            res = self.desktop_automation.get_clipboard_text()
        elif action == "set":
            res = self.desktop_automation.set_clipboard_text(str(text or ""))
        elif action == "copy_selected":
            res = self.desktop_automation.copy_selected_text(window_title=win)
        elif action == "copy_element":
            res = self.desktop_automation.copy_element_text(window_title=win, control_name=cname, control_type=ctype)
        elif action == "paste":
            res = self.desktop_automation.paste_clipboard_text(
                window_title=win,
                text=str(text) if text is not None else None,
                control_name=cname,
                control_type=ctype,
                restore_clipboard=restore,
                auto_submit=False,
            )
        elif action == "verify":
            res = self.desktop_automation.verify_clipboard_content(expected_text=str(text) if text is not None else None)
        else:
            return ToolExecutionResult(False, "clipboard_action", "", f"Unsupported clipboard_action '{action}'.")
        return ToolExecutionResult(res.success, "clipboard_action", res.message, "" if res.success else res.message, dict(res.details))

    def _handle_keyboard_action(self, args: dict[str, Any]) -> ToolExecutionResult:
        if not self.desktop_automation:
            return ToolExecutionResult(False, "keyboard_action", "", "Desktop automation service is not configured.")
        shortcut = str(args.get("shortcut", "")).strip()
        win = str(args.get("window_title", "")).strip()
        hold = float(args.get("hold_delay_s", 0.025) or 0.025)
        res = self.desktop_automation.press_shortcut(shortcut, window_title=win, hold_delay_s=hold)
        details = dict(res.details or {})
        details.setdefault("action_status", res.resolved_status.value)
        return ToolExecutionResult(res.success, "keyboard_action", res.message, "" if res.success else res.message, details)

    def _handle_browser_tabs(self, args: dict[str, Any]) -> ToolExecutionResult:
        if not self.desktop_automation:
            return ToolExecutionResult(False, "browser_tabs", "", "Desktop automation service is not configured.")
        res = self.desktop_automation.manage_browser_tabs(
            action=str(args.get("action", "")),
            url=str(args.get("url", "")),
            tab_query=str(args.get("tab_query", "")),
            tab_index=args.get("tab_index"),
            timeout_sec=float(args.get("timeout_sec", 8.0) or 8.0),
        )
        details = dict(res.details or {})
        details.setdefault("action_status", res.resolved_status.value)
        return ToolExecutionResult(res.success, "browser_tabs", res.message, "" if res.success else res.message, details)
