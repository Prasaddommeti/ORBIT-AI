"""Conversation-scoped task state machine for ORBIT AI (email, YouTube, browser, desktop)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Literal

TaskType = Literal[
    "none",
    "email_composition",
    "whatsapp_messaging",
    "youtube_playback",
    "browser_navigation",
    "desktop_automation",
]

_EMAIL_ADDRESS_RE = re.compile(r"([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})")

_CANCEL_PATTERNS = re.compile(
    r"^(?:please\s+)?(?:cancel(?:\s+(?:this|that|the\s+task|task|email|draft|command|action))?|"
    r"abort(?:\s+task)?|never\s*mind|forget\s+(?:it|that)|discard(?:\s+draft)?|"
    r"stop\s+(?:this\s+task|the\s+task|email)|exit\s+task)$",
    re.I,
)

_CONFIRM_SEND_PATTERNS = re.compile(
    r"^(?:yes(?:,?\s+(?:please|send(?:\s+it)?|go\s+ahead|confirm))?|"
    r"send\s+(?:it|now|the\s+email|that)|confirm(?:\s+send)?|go\s+ahead(?:\s+and\s+send)?|"
    r"ok(?:ay)?,?\s+send(?:\s+it)?|approve)$",
    re.I,
)

_DECLINE_SEND_PATTERNS = re.compile(
    r"^(?:no(?:,?\s+(?:don'?t\s+send(?:\s+it)?|do\s+not\s+send(?:\s+it)?|thanks|thank\s+you|keep\s+it))?|"
    r"don'?t\s+send(?:\s+it)?|do\s+not\s+send(?:\s+it)?|nope|not\s+now|leave\s+it|keep\s+(?:as\s+)?draft)$",
    re.I,
)

_EXPLICIT_TASK_SWITCH_RE = re.compile(
    r"^(?:(?:hey\s+)?orbit[,:\s]+)?(?:please\s+|can\s+you\s+|could\s+you\s+)?"
    r"(?:open\s+(?:google\s+)?chrome|open\s+(?:my\s+)?(?:default\s+)?(?:web\s+)?browser|"
    r"open\s+(?:windows\s+)?(?:file\s+)?explorer|open\s+(?:vs\s*code|vscode|visual\s+studio\s+code)|"
    r"open\s+(?:a\s+)?(?:new\s+)?(?:windows\s+)?(?:terminal|powershell)\b|"
    r"run\s+(?:the\s+)?[a-z0-9_.-]+\s+project\b|"
    r"(?:take|capture|grab)\s+(?:a\s+)?screenshot|"
    r"open\s+(?:youtube|chatgpt|gmail|google|github|whatsapp)|"
    r"open\s+youtube\s+and\s+play\b|"
    r"(?:play|find|search(?:\s+for)?)\s+.+\s+on\s+youtube(?:\s+and\s+play(?:\s+it)?)?|"
    r"(?:search\s+for|find|message)\s+.+\b(?:on|in)\s+whatsapp\b|"
    r"(?:show|get|check)\s+system\s+info(?:rmation)?)$",
    re.I,
)


def _strip_orbit_address(text: str) -> str:
    return re.sub(r"^(?:hey\s+)?orbit[,:\s]+", "", " ".join((text or "").split()).strip(), flags=re.I).strip()


def is_explicit_cancel(text: str) -> bool:
    low = " ".join((text or "").lower().split()).rstrip(".!?")
    return bool(_CANCEL_PATTERNS.match(low))


def is_explicit_confirmation(text: str) -> bool:
    low = " ".join((text or "").lower().split()).rstrip(".!?")
    return bool(_CONFIRM_SEND_PATTERNS.match(low))


def is_explicit_decline(text: str) -> bool:
    low = " ".join((text or "").lower().split()).rstrip(".!?")
    return bool(_DECLINE_SEND_PATTERNS.match(low))


def looks_like_explicit_new_task(text: str) -> bool:
    low = " ".join((text or "").lower().split()).rstrip(".!?")
    return bool(_EXPLICIT_TASK_SWITCH_RE.match(low))


def generate_email_subject(body: str) -> str:
    """Create a concise, natural subject line from the email body when none was supplied."""
    cleaned = " ".join((body or "").split()).strip()
    if not cleaned:
        return "Quick Message"
    # Strip common greeting openers at the start so the subject carries substance
    stripped = re.sub(
        r"^(?:hi|hello|hey|dear\s+[a-z0-9._-]+)[,!\s]+",
        "",
        cleaned,
        flags=re.I,
    ).strip()
    candidate = stripped or cleaned
    # Cut cleanly on sentence boundary first if reasonably long
    first_sentence = re.split(r"[.!?]+", candidate, maxsplit=1)[0].strip() or candidate
    words = first_sentence.split()
    if len(words) > 8:
        first_sentence = " ".join(words[:8]).rstrip(",;:")
    if len(first_sentence) > 56:
        first_sentence = first_sentence[:53].rsplit(" ", 1)[0].rstrip(",;:")
    if not first_sentence:
        return "Quick Message"
    return first_sentence[0].upper() + first_sentence[1:]


def parse_email_intent(text: str) -> dict[str, str] | None:
    """Detect an email composition request and extract recipient/subject/body if stated."""
    cleaned = " ".join((text or "").split()).strip()
    low = cleaned.lower()
    if not cleaned:
        return None

    has_email_keyword = bool(
        re.search(
            r"\b(?:open\s+(?:my\s+)?email|compose\s+(?:an?\s+)?email|write\s+(?:an?\s+)?email|"
            r"draft\s+(?:an?\s+)?email|send\s+(?:an?\s+)?(?:email|mail|message\s+to\s+[^@\s]+@[^@\s]+)|"
            r"email\s+to)\b",
            low,
        )
    )
    if not has_email_keyword:
        return None

    recipient = ""
    email_match = _EMAIL_ADDRESS_RE.search(cleaned)
    if email_match:
        recipient = email_match.group(1).strip().rstrip(".,;:")

    service = "outlook_web" if "outlook" in low else "gmail"
    subject = ""
    body = ""

    # Extract explicit subject if present ("subject <X>" / "with subject <X> and ...")
    subj_match = re.search(
        r"\b(?:with\s+)?subject\s+[:\-]?\s*[\"']?(.+?)[\"']?(?=\s+(?:and\s+(?:message|body|saying)|saying|message|body)\b|$)",
        cleaned,
        flags=re.I,
    )
    if subj_match:
        subject = subj_match.group(1).strip().rstrip(".,;")

    # Extract inline body only when explicitly introduced ("saying ...", "body ...", "message is ...")
    after_email = cleaned[email_match.end() :] if email_match else cleaned
    body_match = re.search(
        r"\b(?:saying|with\s+(?:the\s+)?(?:message|body)|message\s+(?:is|reading)|body\s+(?:is|:)|tell\s+(?:them|him|her))\b[:,\s]*[\"']?(.+?)[\"']?$",
        after_email,
        flags=re.I,
    )
    if body_match:
        candidate_body = body_match.group(1).strip()
        if candidate_body and candidate_body.lower() not in {"to", "please"}:
            body = candidate_body

    return {
        "recipient": recipient,
        "subject": subject,
        "body": body,
        "service": service,
    }


def parse_whatsapp_intent(text: str) -> dict[str, str] | None:
    """Detect WhatsApp search/message commands cleanly without hardcoding contact names."""
    cleaned = _strip_orbit_address(text)
    if not cleaned or "whatsapp" not in cleaned.lower():
        return None
    low = cleaned.lower().rstrip(".!?")

    contact = ""
    message = ""

    # Pattern 1: "search (for) <contact> in/on whatsapp (and send (him/her/them) a message saying <msg>)"
    m = re.match(
        r"^(?:please\s+|can\s+you\s+|could\s+you\s+)?"
        r"(?:open\s+whatsapp\s+(?:and\s+)?)?"
        r"(?:search(?:\s+for)?|find|open|chat\s+with|message|send\s+(?:a\s+)?message\s+to)\s+"
        r"(.+?)\s+(?:in|on)\s+whatsapp(?:\s+and\s+(?:send\s+(?:her|him|them)?\s*(?:a\s+message)?\s*)?(?:saying|message|text)?\s*(.+))?$",
        cleaned.rstrip(".!?"),
        flags=re.I,
    )
    if m:
        contact = m.group(1).strip()
        if m.group(2):
            message = m.group(2).strip()
    else:
        # Pattern 2: "open whatsapp and message/search for <contact> saying <msg>"
        m2 = re.match(
            r"^(?:please\s+)?open\s+whatsapp\s+(?:and\s+)?(?:search(?:\s+for)?|find|message|send\s+(?:a\s+)?message\s+to)\s+(.+?)(?:\s+saying\s+(.+))?$",
            cleaned.rstrip(".!?"),
            flags=re.I,
        )
        if m2:
            contact = m2.group(1).strip()
            if m2.group(2):
                message = m2.group(2).strip()
        elif re.match(r"^(?:please\s+)?(?:open|launch|start)\s+whatsapp$", low):
            return {"contact": "", "message": ""}

    if not contact:
        return None

    # If inline trailing "saying ..." remained inside contact
    sub = re.match(r"^(.+?)\s+(?:and\s+)?(?:send(?:\s+(?:her|him|them))?\s+(?:a\s+message\s+)?)?saying\s+(.+)$", contact, flags=re.I)
    if sub:
        contact = sub.group(1).strip()
        if not message:
            message = sub.group(2).strip()
    if message:
        message = re.sub(r"^(?:saying|that)\s+", "", message, flags=re.I).strip().strip("\"'")

    return {"contact": contact.strip("\"' "), "message": message}


def parse_terminal_or_project_intent(text: str) -> tuple[str, dict[str, str]] | None:
    """Detect terminal launch or project execution commands cleanly."""
    cleaned = _strip_orbit_address(text).rstrip(".!?")
    if not cleaned:
        return None

    m = re.match(
        r"^(?:please\s+|can\s+you\s+|could\s+you\s+)?"
        r"(?:open\s+(?:a\s+)?(?:new\s+)?(?:windows\s+)?(?:terminal|powershell)\s+(?:and|&)\s+)?"
        r"(?:run|start|launch)\s+(?:the\s+)?(.+?)(?:\s+(?:project|app|server|dev\s+server))?$",
        cleaned,
        flags=re.I,
    )
    if m:
        proj = m.group(1).strip()
        low_p = proj.lower()
        # Exclude plain apps / YouTube / Chrome handled elsewhere
        if low_p not in {"chrome", "google chrome", "browser", "file explorer", "explorer", "vs code", "vscode", "youtube", "whatsapp"} and (
            "project" in cleaned.lower() or "terminal" in cleaned.lower() or "powershell" in cleaned.lower()
        ):
            return ("run_project", {"project_name": proj})

    if re.match(
        r"^(?:please\s+|can\s+you\s+|could\s+you\s+)?(?:open|launch|start)\s+(?:a\s+)?(?:new\s+)?(?:windows\s+)?(?:terminal|powershell)$",
        cleaned,
        flags=re.I,
    ):
        return ("open_terminal", {})

    return None


def parse_youtube_intent(text: str, *, youtube_active: bool = False) -> tuple[str, str] | None:
    """Parse YouTube playback & control commands; returns (action, query) or None."""
    cleaned = _strip_orbit_address(text)
    low = cleaned.lower().rstrip(".!?")
    if not low:
        return None

    # Explicit "find/search <topic> on youtube (and play it)"
    m_find = re.match(
        r"^(?:please\s+|can\s+you\s+|could\s+you\s+)?"
        r"(?:find|search(?:\s+for)?)\s+(?:a\s+|an\s+)?(.+?)\s+(?:on|in)\s+youtube(?:\s+and\s+play(?:\s+it)?)?$",
        low,
    )
    if m_find:
        raw_q = re.sub(
            r"^(?:please\s+|can\s+you\s+|could\s+you\s+)?(?:find|search(?:\s+for)?)\s+(?:a\s+|an\s+)?",
            "",
            cleaned.rstrip(".!?"),
            flags=re.I,
        )
        raw_q = re.sub(r"\s+(?:on|in)\s+youtube(?:\s+and\s+play(?:\s+it)?)?$", "", raw_q, flags=re.I).strip()
        return ("play_song", raw_q or "music")

    # "search another video <query>" / "play another song <query>"
    m_another = re.match(
        r"^(?:please\s+)?(?:search|find|play)\s+another\s+(?:video|song|tutorial|track)\s*(.*)$",
        low,
    )
    if m_another and (youtube_active or "video" in low or "song" in low or "youtube" in low):
        tail_q = m_another.group(1).strip()
        if tail_q:
            raw_q = re.sub(
                r"^(?:please\s+)?(?:search|find|play)\s+another\s+(?:video|song|tutorial|track)\s*",
                "",
                cleaned.rstrip(".!?"),
                flags=re.I,
            ).strip()
            return ("play_song", raw_q)

    # Explicit "play ... on youtube" or "open youtube and play ..."
    m = re.match(
        r"^(?:please\s+|can\s+you\s+|could\s+you\s+)?open\s+youtube\s+(?:and|&)\s+play\s+(.+)$",
        low,
    )
    if m:
        raw_q = cleaned[m.start(1) :].strip().rstrip(".!?")
        if re.match(r"^(?:some\s+)?music$|^a\s+song$", raw_q, re.I):
            raw_q = "top music hits"
        return ("play_song", raw_q)

    m = re.match(
        r"^(?:please\s+|can\s+you\s+|could\s+you\s+)?play\s+(.+?)\s+(?:on|in|from)\s+youtube$",
        low,
    )
    if m:
        raw_q = re.sub(r"\s+(?:on|in|from)\s+youtube[.!?]*$", "", cleaned, flags=re.I)
        raw_q = re.sub(r"^(?:please\s+|can\s+you\s+|could\s+you\s+)?play\s+(?:the\s+song\s+|song\s+)?", "", raw_q, flags=re.I).strip()
        if not raw_q or raw_q.lower() in {"music", "some music", "a song", "songs"}:
            raw_q = "top music hits"
        return ("play_song", raw_q)

    # Explicit "play the song <title>" or "play song <title>" even without "on youtube"
    m = re.match(
        r"^(?:please\s+|can\s+you\s+|could\s+you\s+)?play\s+(?:the\s+)?song\s+(.+)$",
        low,
    )
    if m:
        raw_q = re.sub(
            r"^(?:please\s+|can\s+you\s+|could\s+you\s+)?play\s+(?:the\s+)?song\s+",
            "",
            cleaned.rstrip(".!?"),
            flags=re.I,
        ).strip()
        return ("play_song", raw_q or "top music hits")

    # Follow-up new song/video while YouTube is already active
    if youtube_active:
        m = re.match(r"^(?:please\s+)?(?:play|search\s+for|find)\s+(.+)$", low)
        if m:
            tail = m.group(1).strip()
            if tail in {"it", "again", "video", "song", "music"}:
                return ("resume", "")
            if not tail.startswith("with "):
                raw_q = re.sub(r"^(?:please\s+)?(?:play|search\s+for|find)\s+", "", cleaned.rstrip(".!?"), flags=re.I).strip()
                return ("play_song", raw_q)

    # Explicit playback controls
    if re.match(r"^(?:please\s+)?pause(?:\s+(?:the\s+)?(?:youtube|video|song|music|playback))?$", low):
        if youtube_active or len(low.split()) > 1:
            return ("pause", "")
    if re.match(
        r"^(?:please\s+)?(?:resume|unpause|continue(?:\s+playing)?)(?:\s+(?:the\s+)?(?:youtube|video|song|music|playback))?$",
        low,
    ):
        if youtube_active or len(low.split()) > 1 or low in {"resume", "unpause"}:
            return ("resume", "")
    if youtube_active and low == "play":
        return ("resume", "")
    if re.match(
        r"^(?:please\s+)?(?:skip\s+forward|fast\s+forward|forward(?:\s+\d+\s+seconds)?|seek\s+forward)(?:\s+on\s+youtube)?$",
        low,
    ):
        return ("skip_forward", "")
    if re.match(
        r"^(?:please\s+)?(?:skip\s+backward|skip\s+back|rewind|back(?:ward)?(?:\s+\d+\s+seconds)?|seek\s+backward)(?:\s+on\s+youtube)?$",
        low,
    ):
        return ("skip_backward", "")
    if re.match(
        r"^(?:please\s+)?scroll\s+down(?:\s+(?:through\s+)?(?:youtube(?:\s+search)?(?:\s+results)?|results|videos))?$",
        low,
    ) and (youtube_active or "youtube" in low or "results" in low or "videos" in low):
        return ("scroll_down", "")
    if re.match(
        r"^(?:please\s+)?scroll\s+up(?:\s+(?:through\s+)?(?:youtube(?:\s+search)?(?:\s+results)?|results|videos))?$",
        low,
    ) and (youtube_active or "youtube" in low or "results" in low or "videos" in low):
        return ("scroll_up", "")
    if re.match(
        r"^(?:please\s+)?(?:play\s+)?(?:the\s+)?next\s+(?:video|song|track|music)$",
        low,
    ) or (youtube_active and low in {"next", "skip", "skip this"}):
        return ("next", "")
    if re.match(
        r"^(?:please\s+)?(?:play\s+)?(?:the\s+)?previous\s+(?:video|song|track|music)$",
        low,
    ) or (youtube_active and low in {"previous", "prev", "go back"}):
        return ("previous", "")
    if re.match(
        r"^(?:please\s+)?(?:youtube\s+)?(?:volume\s+up|increase\s+(?:youtube\s+)?volume|turn\s+up\s+(?:the\s+)?volume|louder)$",
        low,
    ):
        return ("volume_up", "")
    if re.match(
        r"^(?:please\s+)?(?:youtube\s+)?(?:volume\s+down|decrease\s+(?:youtube\s+)?volume|lower\s+(?:the\s+)?volume|turn\s+down\s+(?:the\s+)?volume|quieter)$",
        low,
    ):
        return ("volume_down", "")
    if re.match(
        r"^(?:please\s+)?stop(?:\s+(?:the\s+)?(?:youtube|playback|music|song|video))$",
        low,
    ):
        if youtube_active or len(low.split()) > 1:
            return ("stop", "")

    return None


@dataclass
class TaskContext:
    """Explicit active task context preventing cross-talk between workflows and normal chat."""

    active_task: TaskType = "none"
    stage: str = ""
    recipient: str = ""
    subject: str = ""
    body: str = ""
    email_service: str = "gmail"
    draft_verified: bool = False
    whatsapp_candidates: list[str] = field(default_factory=list)
    youtube_query: str = ""
    youtube_title: str = ""
    youtube_playing: bool = False
    url: str = ""
    window_title: str = ""
    last_action: str = ""
    updated_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat(timespec="seconds"))

    def touch(self) -> None:
        self.updated_at = datetime.now(timezone.utc).isoformat(timespec="seconds")

    def reset(self) -> None:
        """Clear all active task state back to neutral idle."""
        self.active_task = "none"
        self.stage = ""
        self.recipient = ""
        self.subject = ""
        self.body = ""
        self.email_service = "gmail"
        self.draft_verified = False
        self.whatsapp_candidates.clear()
        self.youtube_query = ""
        self.youtube_title = ""
        self.youtube_playing = False
        self.url = ""
        self.window_title = ""
        self.last_action = ""
        self.touch()

    def begin_email(self, recipient: str = "", subject: str = "", body: str = "", service: str = "gmail") -> None:
        self.reset()
        self.active_task = "email_composition"
        self.recipient = recipient.strip()
        self.subject = subject.strip()
        self.body = body.strip()
        self.email_service = service or "gmail"
        if not self.recipient:
            self.stage = "awaiting_recipient"
        elif not self.body:
            self.stage = "awaiting_body"
        else:
            self.stage = "awaiting_send_confirmation"
        self.touch()

    def set_email_draft_ready(self, recipient: str, subject: str, body: str, verified: bool = True) -> None:
        self.active_task = "email_composition"
        self.recipient = recipient.strip()
        self.subject = subject.strip()
        self.body = body.strip()
        self.draft_verified = verified
        self.stage = "awaiting_send_confirmation"
        self.last_action = "prepare_email_draft"
        self.touch()

    def format_email_draft_summary(self) -> str:
        svc_label = "Outlook" if self.email_service == "outlook_web" else "Gmail"
        return (
            f"Prepared {svc_label} draft (NOT sent):\n"
            f"- To: {self.recipient}\n"
            f"- Subject: {self.subject}\n"
            f"- Message: {self.body}\n\n"
            "Would you like me to send this email? Say 'Yes, send it' to confirm or 'Cancel' to leave it as a draft."
        )

    def begin_whatsapp(
        self,
        recipient: str = "",
        body: str = "",
        candidates: list[str] | None = None,
        stage: str = "awaiting_contact",
    ) -> None:
        self.reset()
        self.active_task = "whatsapp_messaging"
        self.recipient = recipient.strip()
        self.body = body.strip()
        self.whatsapp_candidates = list(candidates or [])
        self.stage = stage
        self.last_action = "whatsapp_prepare_message"
        self.touch()

    def format_whatsapp_draft_summary(self) -> str:
        return (
            f"Prepared WhatsApp message to {self.recipient} (NOT sent):\n"
            f"- To: {self.recipient}\n"
            f"- Message: {self.body}\n\n"
            "Would you like me to send this WhatsApp message? Say 'Yes, send it' to confirm or 'Cancel' to leave it unsent."
        )

    def set_youtube_state(self, query: str = "", title: str = "", playing: bool = False, stage: str = "") -> None:
        self.active_task = "youtube_playback"
        if query:
            self.youtube_query = query
        if title:
            self.youtube_title = title
        self.youtube_playing = playing
        self.stage = stage or ("playing" if playing else "paused")
        self.last_action = "youtube_control"
        self.touch()

    def set_browser_state(self, url: str = "", window_title: str = "Chrome") -> None:
        self.active_task = "browser_navigation"
        self.url = url
        self.window_title = window_title
        self.stage = "active"
        self.last_action = "navigate"
        self.touch()

    def set_desktop_state(self, action: str, window_title: str = "") -> None:
        self.active_task = "desktop_automation"
        self.last_action = action
        self.window_title = window_title
        self.stage = "active"
        self.touch()

    def to_prompt_summary(self) -> str:
        """Render active task context cleanly for AI system prompts."""
        if self.active_task == "none":
            return ""
        if self.active_task == "email_composition":
            return (
                f"Active Task: email_composition (stage={self.stage}, "
                f"recipient={self.recipient or '<none>'}, subject={self.subject or '<auto>'}, "
                f"body_present={bool(self.body)}, verified={self.draft_verified}). "
                "CRITICAL: Never send email without explicit confirmation and never send if recipient or body is empty."
            )
        if self.active_task == "whatsapp_messaging":
            return (
                f"Active Task: whatsapp_messaging (stage={self.stage}, recipient={self.recipient or '<none>'}, "
                f"candidates={self.whatsapp_candidates}, body_present={bool(self.body)}, verified={self.draft_verified}). "
                "CRITICAL: Never send WhatsApp message without verified recipient and explicit confirmation."
            )
        if self.active_task == "youtube_playback":
            return (
                f"Active Task: youtube_playback (stage={self.stage}, "
                f"query={self.youtube_query or '<none>'}, title={self.youtube_title or '<none>'}, "
                f"playing={self.youtube_playing}). Interpret playback controls (pause, resume, next, previous, volume, stop) in this context."
            )
        return f"Active Task: {self.active_task} (stage={self.stage}, target={self.url or self.window_title or self.last_action})."
