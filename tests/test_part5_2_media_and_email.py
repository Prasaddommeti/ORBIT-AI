"""Regression tests for ORBIT AI Part 5.2: YouTube Playback, Context-Aware Email & TaskContext."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from config.settings import load_settings
from core.app_controller import AppController
from core.event_manager import EventManager
from core.task_context import (
    TaskContext,
    generate_email_subject,
    parse_email_intent,
    parse_youtube_intent,
)
from database.db_manager import DatabaseManager
from services.desktop_automation_service import (
    DesktopAutomationService,
    WindowSummary,
    _is_youtube_ad_text,
    _score_youtube_candidate,
    analyze_youtube_player_snapshot,
)
from services.intent_detector import IntentDetector, IntentType
from services.quick_actions_service import QuickActionResult, QuickActionsService


def _ensure_qt() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


class _StubSecretStore:
    def save_secret(self, name: str, value: str) -> None:
        pass

    def get_secret(self, name: str) -> str | None:
        return None

    def delete_secret(self, name: str) -> None:
        pass


class _StubQuickActions(QuickActionsService):
    def __init__(self, tmp_path: Path) -> None:
        super().__init__(screenshots_dir=tmp_path / "screenshots")

    def open_chrome(self, url: str = "") -> QuickActionResult:
        return QuickActionResult(True, "open_chrome", "Opened Chrome cleanly.")


class _YouTubeMockDriver:
    """In-memory mock desktop driver simulating Chrome UIA YouTube & Gmail states."""

    def __init__(self, states: list[dict[str, Any]] | None = None) -> None:
        self.windows = [WindowSummary(handle=101, title="New Tab - Google Chrome", class_name="Chrome_WidgetWin_1")]
        self.navigated_urls: list[str] = []
        self.clicked_videos: list[str] = []
        self.clicked_controls: list[str] = []
        self.shortcuts: list[str] = []
        self.volume_changes: list[str] = []
        self.draft_requests: list[str] = []
        self._states = list(states or [])
        self._state_idx = 0
        self.fail_find_video = False
        self.email_texts: list[str] = ["To: user@example.com", "Compose", "Message Body", "Send"]

    def list_windows(self) -> list[WindowSummary]:
        return list(self.windows)

    def focus_window(self, title_query: str) -> WindowSummary | None:
        for w in self.windows:
            if title_query.lower() in w.title.lower() or "chrome" in title_query.lower():
                return w
        return None

    def get_active_window_title(self) -> str:
        return self.windows[0].title if self.windows else ""

    def send_unicode_text(self, text: str) -> None:
        if text.startswith("http"):
            self.navigated_urls.append(text)
            if "results?search_query=" in text:
                self.windows[0] = WindowSummary(101, "Believer - YouTube - Google Chrome", "Chrome_WidgetWin_1")
            elif "mail.google.com" in text:
                self.windows[0] = WindowSummary(101, "Inbox - Gmail - Google Chrome", "Chrome_WidgetWin_1")

    def send_shortcut(self, shortcut: str) -> None:
        self.shortcuts.append(shortcut)

    def find_control_center(
        self, window_query: str, control_name: str, control_type: str = ""
    ) -> tuple[int, int, str] | None:
        if "address" in control_name.lower():
            return (300, 62, "Edit: Address and search bar")
        return None

    def move_mouse_smooth(self, x: int, y: int, duration_sec: float = 0.25, cancel_event: Any = None) -> bool:
        return True

    def mouse_click(
        self, x: int, y: int, button: str = "left", double_click: bool = False, move_duration: float = 0.22, cancel_event: Any = None
    ) -> bool:
        return True

    def find_and_click(self, window_query: str, control_name: str, control_type: str = "") -> tuple[bool, str]:
        self.clicked_controls.append(f"{control_type}:{control_name}")
        return True, f"Clicked {control_name}"

    def find_and_type(
        self,
        window_query: str,
        text: str,
        control_name: str = "",
        control_type: str = "",
        replace_existing: bool = False,
        press_enter: bool = False,
    ) -> tuple[bool, str]:
        self.draft_requests.append(f"{control_name}={text}")
        return True, "Typed"

    def inspect_window_texts(self, window_query: str) -> list[str]:
        return list(self.email_texts)

    def find_and_click_youtube_video(self, query: str, window_query: str = "Chrome") -> tuple[bool, str, dict[str, Any]]:
        if self.fail_find_video:
            return False, f"Could not find a playable YouTube search result for '{query}'.", {}
        title = f"{query} - Imagine Dragons (Official Music Video)"
        self.clicked_videos.append(title)
        self.windows[0] = WindowSummary(101, f"{title} - YouTube - Google Chrome", "Chrome_WidgetWin_1")
        return True, title, {"title": title, "score": 85, "clicked_pos": (520, 390)}

    def inspect_youtube_player_state(self, window_query: str = "Chrome") -> dict[str, Any]:
        if not self._states:
            return {
                "status": "playing",
                "playing": True,
                "paused": False,
                "ad_playing": False,
                "blocker": "",
                "blocker_message": "",
                "on_watch_page": True,
                "window_title": self.get_active_window_title(),
                "pause_button": "Pause (k)",
                "play_button": "",
                "next_button": "Next (SHIFT+n)",
                "prev_button": "Previous (SHIFT+p)",
                "skip_button": "",
            }
        idx = min(self._state_idx, len(self._states) - 1)
        self._state_idx += 1
        return dict(self._states[idx])

    def adjust_youtube_volume(self, direction: str, window_query: str = "Chrome") -> tuple[bool, str]:
        self.volume_changes.append(direction)
        return True, f"Adjusted YouTube volume {direction}."


def _build_controller(tmp_path: Path, monkeypatch, approval_result: bool = True) -> tuple[AppController, _YouTubeMockDriver, list[tuple[str, dict]]]:
    _ensure_qt()
    monkeypatch.setenv("ORBIT_AI_DATA_DIR", str(tmp_path / "app_data"))
    monkeypatch.setenv("ORBIT_AI_CREDENTIAL_NAMESPACE", f"ORBIT-AI-TEST-{tmp_path.name}")
    monkeypatch.setattr("services.desktop_automation_service.time.sleep", lambda _s: None)
    settings = load_settings()
    settings.voice_input_enabled = False
    settings.voice_output_enabled = False
    settings.wake_word_enabled = False
    db = DatabaseManager(settings.db_path)
    events = EventManager()
    approvals: list[tuple[str, dict]] = []

    def _approve(tool_name: str, args: dict) -> bool:
        approvals.append((tool_name, dict(args)))
        return approval_result

    controller = AppController(
        settings=settings,
        db_manager=db,
        event_manager=events,
        credential_store=_StubSecretStore(),
        approval_handler=_approve,
    )
    driver = _YouTubeMockDriver()
    auto_svc = DesktopAutomationService(_StubQuickActions(tmp_path), driver=driver)
    controller.desktop_automation = auto_svc
    controller.tool_registry.desktop_automation = auto_svc
    controller.initialize()
    return controller, driver, approvals


def test_youtube_ad_filtering_and_candidate_scoring() -> None:
    assert _is_youtube_ad_text("Sponsored · Buy Guitar Lessons Now") is True
    assert _is_youtube_ad_text("Visit advertiser website") is True
    assert _is_youtube_ad_text("Imagine Dragons - Believer (Official Music Video)") is False

    assert _score_youtube_candidate("Home", "Believer") == -1
    assert _score_youtube_candidate("Sponsored · Guitar Ad Believer", "Believer") == -1
    official = _score_youtube_candidate("Imagine Dragons - Believer (Official Music Video)", "Believer Imagine Dragons")
    unrelated = _score_youtube_candidate("Cooking Pasta Tutorial", "Believer Imagine Dragons")
    assert official > 50
    assert unrelated == -1


def test_youtube_player_snapshot_classification() -> None:
    playing = analyze_youtube_player_snapshot(
        "Believer - YouTube - Google Chrome",
        ["Pause (k)", "Next (SHIFT+n)", "Volume"],
        ["Subscribe", "Share"],
    )
    assert playing["status"] == "playing"
    assert playing["playing"] is True

    paused = analyze_youtube_player_snapshot(
        "Believer - YouTube - Google Chrome",
        ["Play (k)"],
        ["Subscribe"],
    )
    assert paused["status"] == "paused"
    assert paused["paused"] is True

    ad = analyze_youtube_player_snapshot(
        "Believer - YouTube - Google Chrome",
        ["Skip Ad", "Pause (k)"],
        ["Sponsored · Brand"],
    )
    assert ad["ad_playing"] is True
    assert ad["playing"] is False
    assert ad["skip_button"] == "Skip Ad"

    auth = analyze_youtube_player_snapshot(
        "YouTube",
        [],
        ["Sign in to confirm you're not a bot"],
    )
    assert auth["blocker"] == "auth_required"

    unavail = analyze_youtube_player_snapshot(
        "YouTube",
        [],
        ["Video unavailable", "This video is unavailable."],
    )
    assert unavail["blocker"] == "unavailable"


def test_play_youtube_song_skips_ad_resumes_and_verifies_playback(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("services.desktop_automation_service.time.sleep", lambda _s: None)
    states = [
        # Early search blocker check
        {"status": "loading", "playing": False, "paused": False, "blocker": "", "blocker_message": ""},
        # Pre-roll ad with Skip Ad button
        {"status": "ad_playing", "playing": False, "paused": False, "ad_playing": True, "skip_button": "Skip Ad", "blocker": ""},
        # Video paused by autoplay gate -> service clicks Play
        {"status": "paused", "playing": False, "paused": True, "ad_playing": False, "play_button": "Play (k)", "blocker": ""},
        # Confirmed playing!
        {
            "status": "playing",
            "playing": True,
            "paused": False,
            "ad_playing": False,
            "pause_button": "Pause (k)",
            "blocker": "",
            "window_title": "Imagine Dragons - Believer (Official Music Video) - YouTube - Google Chrome",
        },
    ]
    driver = _YouTubeMockDriver(states=states)
    svc = DesktopAutomationService(_StubQuickActions(tmp_path), driver=driver)

    res = svc.play_youtube_song("Play the song Believer by Imagine Dragons")
    assert res.success is True
    assert res.details["playing"] is True
    assert driver.clicked_videos
    assert "Button:Skip Ad" in driver.clicked_controls
    assert "Button:Play (k)" in driver.clicked_controls
    assert "verified YouTube playback started" in res.message


def test_play_youtube_song_honest_failure_for_unavailable_and_signin(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("services.desktop_automation_service.time.sleep", lambda _s: None)
    unavail_driver = _YouTubeMockDriver(
        states=[
            {"status": "loading", "playing": False, "blocker": ""},
            {"status": "unavailable", "playing": False, "blocker": "unavailable", "blocker_message": "The selected YouTube video is unavailable, private, or removed."},
        ]
    )
    svc_u = DesktopAutomationService(_StubQuickActions(tmp_path), driver=unavail_driver)
    res_u = svc_u.play_youtube_song("Rare Private Track")
    assert res_u.success is False
    assert "unavailable" in res_u.message.lower()

    auth_driver = _YouTubeMockDriver(
        states=[
            {"status": "auth_required", "playing": False, "blocker": "auth_required", "blocker_message": "YouTube is asking for Google sign-in or human verification before playing this video."}
        ]
    )
    svc_a = DesktopAutomationService(_StubQuickActions(tmp_path), driver=auth_driver)
    res_a = svc_a.play_youtube_song("Believer")
    assert res_a.success is False
    assert "sign-in" in res_a.message.lower() or "verification" in res_a.message.lower()


def test_youtube_media_controls_pause_resume_next_previous_volume_stop(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("services.desktop_automation_service.time.sleep", lambda _s: None)
    driver = _YouTubeMockDriver(
        states=[
            {"status": "playing", "playing": True, "paused": False, "pause_button": "Pause (k)", "blocker": ""},
            {"status": "paused", "playing": False, "paused": True, "play_button": "Play (k)", "blocker": ""},
            {"status": "paused", "playing": False, "paused": True, "play_button": "Play (k)", "blocker": ""},
            {"status": "playing", "playing": True, "paused": False, "pause_button": "Pause (k)", "blocker": ""},
            {"status": "playing", "playing": True, "paused": False, "next_button": "Next (SHIFT+n)", "blocker": ""},
            {"status": "playing", "playing": True, "paused": False, "window_title": "Next Song - YouTube", "blocker": ""},
            {"status": "playing", "playing": True, "paused": False, "prev_button": "Previous (SHIFT+p)", "blocker": ""},
            {"status": "playing", "playing": True, "paused": False, "window_title": "Prev Song - YouTube", "blocker": ""},
            {"status": "playing", "playing": True, "paused": False, "blocker": ""},
            {"status": "playing", "playing": True, "paused": False, "pause_button": "Pause (k)", "blocker": ""},
            {"status": "paused", "playing": False, "paused": True, "play_button": "Play (k)", "blocker": ""},
        ]
    )
    svc = DesktopAutomationService(_StubQuickActions(tmp_path), driver=driver)

    assert svc.control_youtube_playback("pause").success is True
    assert svc.control_youtube_playback("resume").success is True
    assert svc.control_youtube_playback("next").success is True
    assert svc.control_youtube_playback("previous").success is True
    assert svc.control_youtube_playback("volume_up").success is True
    assert svc.control_youtube_playback("volume_down").success is True
    assert driver.volume_changes == ["up", "down"]
    assert svc.control_youtube_playback("stop").success is True


def test_context_aware_email_dictation_and_confirmation_flow(tmp_path: Path, monkeypatch) -> None:
    controller, driver, approvals = _build_controller(tmp_path, monkeypatch, approval_result=True)
    # Allow prepare_email_draft smoothly while keeping send_email restricted (always requires confirmation)
    controller.permission_policy.set_policy("prepare_email_draft", "always_allow")

    # Turn 1: User starts email flow with recipient only
    assert controller.submit_command("Open email and send a message to user@example.com.") is True
    hist = controller.db_manager.get_conversation_history(session_id=controller.session_id, limit=10)
    assert controller.task_context.active_task == "email_composition"
    assert controller.task_context.stage == "awaiting_body"
    assert controller.task_context.recipient == "user@example.com"
    assert "What message would you like to send" in hist[-1]["content"]
    assert driver.clicked_controls == []  # Never sent or even composed yet

    # Turn 2: Dictated sentence containing word "play" MUST be treated as email body, not chat or YouTube
    body_sentence = "Hello, I wanted you to play with me, so are you coming tomorrow?"
    assert controller.submit_command(body_sentence) is True
    hist = controller.db_manager.get_conversation_history(session_id=controller.session_id, limit=10)
    last_reply = hist[-1]["content"]
    assert controller.task_context.stage == "awaiting_send_confirmation"
    assert controller.task_context.body == body_sentence
    assert controller.task_context.subject == generate_email_subject(body_sentence)
    assert "Prepared Gmail draft (NOT sent)" in last_reply
    assert "user@example.com" in last_reply
    assert body_sentence in last_reply
    assert any("view=cm" in u and "user%40example.com" in u for u in driver.navigated_urls)
    assert "Button:Send" not in driver.clicked_controls

    # Turn 3: Explicit confirmation required before clicking Send
    assert controller.submit_command("Yes, send it") is True
    assert any(tool == "send_email" for tool, _ in approvals)
    assert "Button:Send" in driver.clicked_controls
    assert controller.task_context.active_task == "none"

    controller.shutdown()


def test_email_decline_cancellation_and_missing_fields_guard(tmp_path: Path, monkeypatch) -> None:
    controller, driver, approvals = _build_controller(tmp_path, monkeypatch, approval_result=True)
    controller.permission_policy.set_policy("prepare_email_draft", "always_allow")

    # Refuse Live send_email when recipient/body missing
    controller.gemini_live._is_active = False
    submitted_errors: list[dict] = []
    controller.gemini_live.submit_tool_result = lambda cid, payload: submitted_errors.append(payload)  # type: ignore[assignment]
    controller.task_context.begin_email(recipient="user@example.com", body="")
    controller._on_live_tool_requested("call-1", "send_email", {"recipient": "user@example.com"})
    assert submitted_errors and submitted_errors[-1]["success"] is False
    assert "missing" in submitted_errors[-1]["error"].lower() or "required" in submitted_errors[-1]["error"].lower()

    # Decline sending after draft prepared -> stays unsent & resets context
    controller.submit_command("Open email and send a message to user@example.com.")
    controller.submit_command("Hello, testing context reset.")
    assert controller.task_context.stage == "awaiting_send_confirmation"
    controller.submit_command("No, don't send it")
    assert "Button:Send" not in driver.clicked_controls
    assert controller.task_context.active_task == "none"

    # Explicit Cancel mid-composition clears task cleanly
    controller.submit_command("Compose an email to user@example.com")
    assert controller.task_context.active_task == "email_composition"
    controller.submit_command("Cancel")
    assert controller.task_context.active_task == "none"

    # Clear Chat resets active task context too
    controller.task_context.set_youtube_state(query="Believer", title="Believer", playing=True)
    controller.start_new_conversation()
    assert controller.task_context.active_task == "none"
    assert controller.task_context.youtube_playing is False

    controller.shutdown()


def test_youtube_task_context_followups_and_live_system_prompt(tmp_path: Path, monkeypatch) -> None:
    controller, driver, approvals = _build_controller(tmp_path, monkeypatch, approval_result=True)
    controller.permission_policy.set_policy("youtube_control", "always_allow")

    assert controller.submit_command("Play Believer on YouTube") is True
    assert controller.task_context.active_task == "youtube_playback"
    assert controller.task_context.youtube_playing is True
    assert "Imagine Dragons" in (driver.clicked_videos[0] if driver.clicked_videos else "")

    # Follow-up "Pause" in active youtube_playback context
    controller._last_submitted_norm = ""
    driver._states = [
        {"status": "playing", "playing": True, "paused": False, "pause_button": "Pause (k)", "blocker": ""},
        {"status": "paused", "playing": False, "paused": True, "play_button": "Play (k)", "blocker": ""},
    ]
    assert controller.submit_command("Pause") is True
    assert controller.task_context.youtube_playing is False
    assert controller.task_context.stage == "paused"

    # Gemini Live system instruction reflects active TaskContext & rules cleanly
    prompt = controller._build_live_system_instruction()
    assert "youtube_control" in prompt
    assert "prepare_email_draft" in prompt

    # Intent detector maps media & email phrases cleanly
    detector = IntentDetector()
    yt_intent = detector.analyze("Play the song Believer by Imagine Dragons")
    assert yt_intent.intent == IntentType.DESKTOP_ACTION
    assert "youtube_control" in yt_intent.suggested_tools
    assert parse_youtube_intent("Play Believer on YouTube") == ("play_song", "Believer")
    assert parse_youtube_intent("pause", youtube_active=True) == ("pause", "")
    assert parse_email_intent("Open email and send a message to user@example.com") == {
        "recipient": "user@example.com",
        "subject": "",
        "body": "",
        "service": "gmail",
    }

    controller.shutdown()
