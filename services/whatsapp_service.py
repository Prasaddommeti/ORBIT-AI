"""Genuine WhatsApp Desktop / WhatsApp Web automation via Windows UI Automation (Part 6)."""

from __future__ import annotations

import re
import subprocess
import sys
from dataclasses import dataclass, field
from typing import Any

from services.desktop_automation_service import DesktopAutomationService, DesktopActionResult
from services.logging_service import get_logger
from services.windows_control_service import AppDiscoveryLauncher

WHATSAPP_WEB_URL = "https://web.whatsapp.com"

_WHATSAPP_AUTH_MARKERS = (
    "scan the qr code",
    "link a device",
    "steps to log in",
    "open whatsapp on your phone",
    "use whatsapp on your computer",
    "log in with phone number",
)

_WHATSAPP_CHROME_ITEMS = frozenset(
    {
        "whatsapp",
        "chats",
        "chat",
        "calls",
        "status",
        "channels",
        "communities",
        "archived",
        "locked chats",
        "starred messages",
        "settings",
        "profile",
        "new chat",
        "menu",
        "search",
        "search or start a new chat",
        "search input textbox",
        "all",
        "unread",
        "favorites",
        "favourites",
        "groups",
        "contacts",
        "messages",
        "type a message",
        "send",
        "attach",
        "emoji",
        "voice message",
        "end-to-end encrypted",
        "ask meta ai or search",
    }
)


def detect_whatsapp_auth_required(texts: list[str], title: str = "") -> bool:
    combined = "\n".join([title, *texts]).lower()
    return any(marker in combined for marker in _WHATSAPP_AUTH_MARKERS)


def extract_whatsapp_contact_matches(candidates: list[str], query: str) -> list[str]:
    """Filter UIA list/text entries to distinct contact/chat names matching `query`."""
    clean_q = " ".join((query or "").lower().split()).strip()
    if not clean_q:
        return []
    q_tokens = [t for t in re.findall(r"[a-z0-9]+", clean_q) if len(t) >= 2]

    matches: list[str] = []
    seen_low: set[str] = set()
    for raw in candidates:
        item = " ".join((raw or "").split()).strip()
        if not item or len(item) < 2 or len(item) > 70:
            continue
        low = item.lower()
        if low in _WHATSAPP_CHROME_ITEMS or low.startswith(("search ", "typing", "http://", "https://")):
            continue
        if re.match(r"^\d{1,2}:\d{2}(?:\s*[ap]m)?$", low):
            continue
        # Strip trailing timestamp/preview fragments if a ListItem combined "Rashmi Sharma  10:30 AM  Hello"
        head_name = re.split(r"\s{2,}|\s+\d{1,2}:\d{2}\b", item, maxsplit=1)[0].strip() or item
        head_low = head_name.lower()
        if head_low in _WHATSAPP_CHROME_ITEMS:
            continue
        matched = clean_q in head_low or (q_tokens and all(tok in head_low for tok in q_tokens))
        if not matched:
            continue
        if head_low not in seen_low:
            seen_low.add(head_low)
            matches.append(head_name)
    return matches


def verify_whatsapp_chat_header(texts: list[str], recipient: str, title: str = "") -> bool:
    """Confirm the currently open WhatsApp conversation belongs to `recipient`."""
    clean_r = " ".join((recipient or "").lower().split()).strip()
    if not clean_r:
        return False
    tokens = [t for t in re.findall(r"[a-z0-9]+", clean_r) if len(t) >= 2]
    pool = [t.lower() for t in [title, *texts[:30]] if t and t.strip()]
    for entry in pool:
        if "search" in entry or "type a message" in entry:
            continue
        if clean_r in entry or (tokens and all(tok in entry for tok in tokens)):
            return True
    return False


@dataclass(frozen=True, slots=True)
class WhatsAppResult:
    """Structured outcome of WhatsApp activation, contact search, draft prep, or verified send."""

    success: bool
    action: str
    message: str
    details: dict[str, Any] = field(default_factory=dict)


class WhatsAppAutomationService:
    """Genuine UIA WhatsApp Desktop / WhatsApp Web contact search and confirmation-gated messaging."""

    def __init__(
        self,
        desktop_automation: DesktopAutomationService,
        app_launcher: AppDiscoveryLauncher | None = None,
    ) -> None:
        self._desktop = desktop_automation
        self._app_launcher = app_launcher or AppDiscoveryLauncher()
        self._logger = get_logger("whatsapp_automation")

    @property
    def _driver(self) -> Any:
        return self._desktop._driver

    def _try_launch_store_whatsapp(self) -> bool:
        """Discover installed Microsoft Store WhatsApp AUMID safely and launch via shell:AppsFolder."""
        try:
            proc = subprocess.run(
                [
                    "powershell",
                    "-NoProfile",
                    "-Command",
                    "(Get-StartApps -Name 'WhatsApp' | Select-Object -First 1 -ExpandProperty AppID)",
                ],
                capture_output=True,
                text=True,
                timeout=3.0,
            )
            aumid = (proc.stdout or "").strip()
            if aumid and re.match(r"^[A-Za-z0-9._!+-]+$", aumid):
                subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{aumid}"])
                self._logger.info("Launched Store WhatsApp via shell:AppsFolder\\%s.", aumid)
                return True
        except Exception as exc:
            self._logger.debug("Store WhatsApp check failed: %s", exc)
        return False

    def _find_whatsapp_window(self) -> str:
        """Return matching visible WhatsApp Desktop or WhatsApp Web window query/title, or empty string."""
        for win in self._driver.list_windows():
            low = win.title.lower()
            if "whatsapp" in low:
                return win.title
        return ""

    def ensure_whatsapp_open(self) -> WhatsAppResult:
        """Activate an open WhatsApp window, launch WhatsApp Desktop, or open WhatsApp Web in Chrome."""
        existing = self._find_whatsapp_window()
        if existing:
            self._driver.focus_window(existing)
            texts = self._driver.inspect_window_texts(existing)
            if detect_whatsapp_auth_required(texts, title=existing):
                return WhatsAppResult(
                    False,
                    "open_whatsapp",
                    "WhatsApp is open, but requires signing in / scanning the QR code on your phone first.",
                    {"auth_required": True, "window_title": existing},
                )
            return WhatsAppResult(True, "open_whatsapp", f"Focused '{existing}'.", {"window_title": existing})

        # Try native WhatsApp Desktop if installed (Win32 path or Microsoft Store UWP AUMID)
        desktop_try = self._app_launcher.launch("whatsapp")
        launched_desktop = bool(desktop_try.success)
        if not launched_desktop and sys.platform == "win32":
            launched_desktop = self._try_launch_store_whatsapp()
        if launched_desktop:
            self._desktop._sleep_cancelable(1.6)
            opened = self._find_whatsapp_window()
            if opened:
                self._driver.focus_window(opened)
                texts = self._driver.inspect_window_texts(opened)
                if detect_whatsapp_auth_required(texts, title=opened):
                    return WhatsAppResult(
                        False,
                        "open_whatsapp",
                        "Opened WhatsApp Desktop, but sign-in / phone device linking is required first.",
                        {"auth_required": True, "window_title": opened},
                    )
                return WhatsAppResult(
                    True,
                    "open_whatsapp",
                    f"Opened WhatsApp Desktop ('{opened}').",
                    {"window_title": opened, "mode": "desktop"},
                )

        # Fallback: Open WhatsApp Web visibly in Google Chrome
        nav = self._desktop.navigate_browser(WHATSAPP_WEB_URL, use_chrome=True, wait_for_load=True, timeout_sec=10.0)
        if not nav.success:
            return WhatsAppResult(False, "open_whatsapp", nav.message)
        win_title = str(nav.details.get("window_title") or "WhatsApp")
        texts = self._driver.inspect_window_texts(win_title)
        if detect_whatsapp_auth_required(texts, title=win_title):
            return WhatsAppResult(
                False,
                "open_whatsapp",
                "Opened WhatsApp Web in Chrome, but you need to scan the QR code / link your device before messaging.",
                {"auth_required": True, "window_title": win_title, "mode": "web"},
            )
        return WhatsAppResult(
            True,
            "open_whatsapp",
            f"Opened WhatsApp Web ('{win_title}').",
            {"window_title": win_title, "mode": "web"},
        )

    def _enter_search_query(self, win_title: str, query: str) -> tuple[bool, str]:
        for search_hint in ("Search or start a new chat", "Search input textbox", "Search", "Ask Meta AI or search"):
            ok, msg = self._driver.find_and_type(
                win_title,
                query,
                control_name=search_hint,
                replace_existing=True,
                press_enter=False,
            )
            if ok:
                return True, msg
        # Secondary UIA focus via standard Ctrl+F inside WhatsApp window, then re-read
        self._driver.focus_window(win_title)
        self._driver.send_shortcut("ctrl+f")
        self._desktop._sleep_cancelable(0.25)
        self._driver.send_shortcut("ctrl+a")
        self._driver.send_unicode_text(query)
        return True, "Entered search query via WhatsApp search shortcut."

    def search_and_prepare_message(
        self,
        contact_name: str,
        message_text: str = "",
        selected_contact: str = "",
    ) -> WhatsAppResult:
        """Search contact/chat in WhatsApp, handle duplicates honestly, enter draft WITHOUT sending."""
        clean_contact = " ".join((selected_contact or contact_name or "").split()).strip()
        if not clean_contact:
            return WhatsAppResult(False, "whatsapp_prepare_message", "A contact name is required.")

        opened = self.ensure_whatsapp_open()
        if not opened.success:
            return WhatsAppResult(False, "whatsapp_prepare_message", opened.message, opened.details)
        win_title = str(opened.details.get("window_title") or "WhatsApp")

        self._enter_search_query(win_title, clean_contact)
        self._desktop._sleep_cancelable(0.85)

        texts = self._driver.inspect_window_texts(win_title)
        if detect_whatsapp_auth_required(texts, title=win_title):
            return WhatsAppResult(
                False,
                "whatsapp_prepare_message",
                "WhatsApp requires QR code / device authentication before searching contacts.",
                {"auth_required": True, "window_title": win_title},
            )

        matches = extract_whatsapp_contact_matches(texts, clean_contact)
        if not matches:
            return WhatsAppResult(
                False,
                "whatsapp_prepare_message",
                f"Searched WhatsApp for '{clean_contact}', but no matching contact or conversation was found.",
                {"contact": clean_contact, "matches": [], "window_title": win_title},
            )

        # Duplicate / ambiguous contact handling (unless an exact full name match uniquely wins or user already chose)
        exact_ci = [m for m in matches if m.lower() == clean_contact.lower()]
        if not selected_contact and len(matches) > 1 and len(exact_ci) != 1:
            choices_str = ", ".join(f"'{m}'" for m in matches[:5])
            return WhatsAppResult(
                False,
                "whatsapp_prepare_message",
                f"Multiple WhatsApp contacts matched '{clean_contact}': {choices_str}. Please tell me which contact to select.",
                {
                    "ambiguous": True,
                    "contact": clean_contact,
                    "candidates": matches[:6],
                    "pending_message": message_text.strip(),
                    "window_title": win_title,
                },
            )

        chosen = exact_ci[0] if len(exact_ci) == 1 else matches[0]
        clicked_ok, click_msg = self._driver.find_and_click(win_title, control_name=chosen)
        if not clicked_ok:
            # Try clicking first list item / pressing Enter on top search result
            self._driver.focus_window(win_title)
            self._driver.send_shortcut("enter")
        self._desktop._sleep_cancelable(0.55)

        chat_texts = self._driver.inspect_window_texts(win_title)
        if not verify_whatsapp_chat_header(chat_texts, chosen, title=self._driver.get_active_window_title()):
            return WhatsAppResult(
                False,
                "whatsapp_prepare_message",
                f"Could not verify that the open WhatsApp conversation belongs to '{chosen}'. Message was NOT entered.",
                {"recipient": chosen, "verified_chat": False, "window_title": win_title},
            )

        clean_msg = (message_text or "").strip()
        if not clean_msg:
            return WhatsAppResult(
                True,
                "whatsapp_prepare_message",
                f"Opened verified WhatsApp conversation with '{chosen}'. What message would you like to send?",
                {"recipient": chosen, "verified_chat": True, "awaiting_body": True, "sent": False, "window_title": win_title},
            )

        typed_ok = False
        type_detail = ""
        for box_hint in ("Type a message", f"Type a message to {chosen}", "Message"):
            res: DesktopActionResult = self._desktop.interact(
                window_title=win_title,
                action="type",
                text=clean_msg,
                control_name=box_hint,
                press_enter=False,
                timeout_sec=4.0,
            )
            if res.success:
                typed_ok = True
                type_detail = res.message
                break
            if res.details.get("login_required"):
                return WhatsAppResult(False, "whatsapp_prepare_message", res.message, res.details)

        if not typed_ok:
            return WhatsAppResult(
                False,
                "whatsapp_prepare_message",
                f"Opened WhatsApp chat for '{chosen}', but could not locate or verify the message composer box.",
                {"recipient": chosen, "verified_chat": True, "draft_entered": False, "sent": False},
            )

        self._logger.info("Prepared un-sent WhatsApp draft for '%s' (%s).", chosen, type_detail)
        return WhatsAppResult(
            True,
            "whatsapp_prepare_message",
            f"Prepared WhatsApp message to {chosen} (NOT sent):\n- To: {chosen}\n- Message: {clean_msg}\n\n"
            "Say 'Yes, send it' to confirm sending or 'Cancel' to leave it unsent.",
            {
                "recipient": chosen,
                "message": clean_msg,
                "verified_chat": True,
                "draft_entered": True,
                "sent": False,
                "window_title": win_title,
            },
        )

    def send_prepared_message(self, recipient: str, expected_message: str) -> WhatsAppResult:
        """Click WhatsApp Send ONLY after confirming the open chat and draft match user approval."""
        clean_r = " ".join((recipient or "").split()).strip()
        clean_m = (expected_message or "").strip()
        if not clean_r or not clean_m:
            return WhatsAppResult(
                False,
                "whatsapp_send_message",
                "Refused to send WhatsApp message: verified recipient and message text are both required.",
            )

        win_title = self._find_whatsapp_window()
        if not win_title:
            return WhatsAppResult(
                False,
                "whatsapp_send_message",
                f"Refused to send: no open WhatsApp window found for '{clean_r}'.",
            )

        self._driver.focus_window(win_title)
        texts = self._driver.inspect_window_texts(win_title)
        if not verify_whatsapp_chat_header(texts, clean_r, title=self._driver.get_active_window_title()):
            return WhatsAppResult(
                False,
                "whatsapp_send_message",
                f"Refused to send: active WhatsApp conversation does not match verified recipient '{clean_r}'.",
            )

        clicked, click_msg = self._driver.find_and_click(win_title, control_name="Send", control_type="Button")
        if not clicked:
            # Focus composer and press Enter when Send button isn't named explicitly
            ok_type, _ = self._driver.find_and_type(
                win_title,
                "",
                control_name="Type a message",
                press_enter=True,
            )
            if not ok_type:
                self._driver.send_shortcut("enter")
        self._desktop._sleep_cancelable(0.55)

        after_texts = self._driver.inspect_window_texts(win_title)
        joined_after = "\n".join(after_texts).lower()
        msg_probe = " ".join(clean_m.lower().split())[:36]
        read_val_fn = getattr(self._driver, "read_control_value", None)
        composer_val = None
        if callable(read_val_fn):
            composer_val = read_val_fn(win_title, "Type a message")
        composer_still_unsent = bool(
            composer_val is not None and msg_probe and msg_probe in " ".join(composer_val.lower().split())
        )
        if msg_probe and msg_probe in joined_after and not composer_still_unsent:
            return WhatsAppResult(
                True,
                "whatsapp_send_message",
                f"Sent WhatsApp message to {clean_r} and verified it appeared in the conversation: \"{clean_m}\".",
                {"recipient": clean_r, "message": clean_m, "sent": True, "verified": True},
            )

        return WhatsAppResult(
            False,
            "whatsapp_send_message",
            f"Triggered send in WhatsApp for '{clean_r}', but could not verify the sent message in the conversation transcript ({click_msg}).",
            {"recipient": clean_r, "message": clean_m, "sent": False, "verified": False},
        )
