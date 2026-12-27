"""Automated regression tests for ORBIT AI Part 7.4: Live Desktop Reliability & Conversational Intelligence."""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PySide6.QtWidgets import QApplication

from config.settings import load_settings
from core.app_controller import AppController
from core.event_manager import EventManager
from database.db_manager import DatabaseManager
from services.audio_manager import AudioManager
from services.context_manager import CREATOR_PROFILE, ContextManager, get_verified_creator_summary
from services.desktop_automation_service import ActionStatus, DesktopAutomationService, WindowSummary
from services.intent_detector import IntentDetector
from services.memory_manager import MemoryManager
from services.quick_actions_service import QuickActionsService
from services.speech_to_text import (
    SpeechRecognitionResult,
    SpeechToTextService,
    correct_domain_entities,
)
from services.text_to_speech import TextToSpeechService
from services.tool_registry import ToolRegistry
from services.voice_controller import VoiceController
from services.windows_control_service import AppDiscoveryLauncher, expand_app_process_hints


class _ResearchStubDriver:
    """Deterministic driver supporting Chrome tabs, web snippets, slow scroll, and Antigravity focus."""

    def __init__(self) -> None:
        self.windows: list[WindowSummary] = [
            WindowSummary(handle=201, title="ORBIT-AI - Antigravity", process_name="Antigravity.exe", is_minimized=True),
            WindowSummary(handle=202, title="New Tab - Google Chrome", process_name="chrome.exe"),
        ]
        self.active_title = "New Tab - Google Chrome"
        self.tabs: list[dict[str, object]] = [
            {"window_handle": 202, "window_index": 1, "tab_index": 1, "title": "New Tab", "active": True, "url": ""},
        ]
        self.web_texts: list[str] = [
            "Prasad Dommeti - Software Developer",
            "QuickFixe & ORBIT AI Projects",
        ]
        self.scroll_calls: list[dict[str, object]] = []
        self.focus_calls: list[str] = []
        self.navigated_urls: list[str] = []
        self.allow_window_match = True

    def list_windows(self) -> list[WindowSummary]:
        return list(self.windows) if self.allow_window_match else []

    def focus_window(self, query: str) -> WindowSummary | None:
        self.focus_calls.append(query)
        if not self.allow_window_match:
            return None
        ql = query.lower()
        hints = expand_app_process_hints(query)
        for idx, win in enumerate(self.windows):
            t_low = win.title.lower()
            p_low = win.process_name.lower()
            if ql in t_low or ql in p_low or any(h and (h in t_low or h in p_low) for h in hints):
                updated = WindowSummary(
                    handle=win.handle,
                    title=win.title,
                    class_name=win.class_name,
                    pid=win.pid,
                    process_name=win.process_name,
                    is_minimized=False,
                    width=win.width,
                    height=win.height,
                )
                self.windows[idx] = updated
                self.active_title = updated.title
                return updated
        return None

    def get_active_window_title(self) -> str:
        return self.active_title

    def inspect_window_texts(self, _window_query: str) -> list[str]:
        return list(self.web_texts)

    def inspect_chrome_tabs(self) -> list[dict[str, object]]:
        return list(self.tabs)

    def inspect_cdp_tabs(self, port: int = 9222) -> list[dict[str, object]]:
        return []

    def send_shortcut(self, shortcut: str) -> tuple[bool, str]:
        if shortcut == "ctrl+t":
            for t in self.tabs:
                t["active"] = False
            self.tabs.append({"window_handle": 202, "window_index": 1, "tab_index": len(self.tabs) + 1, "title": "New Tab", "active": True, "url": ""})
        return True, shortcut

    def type_text(self, text: str, press_enter: bool = False) -> tuple[bool, str]:
        return self.send_unicode_text(text, press_enter=press_enter)

    def send_unicode_text(self, text: str, press_enter: bool = False) -> tuple[bool, str]:
        if text.startswith("http"):
            self.navigated_urls.append(text)
            if self.tabs:
                self.tabs[-1]["url"] = text
                self.tabs[-1]["title"] = "Prasad Dommeti - Google Search"
            self.active_title = "Prasad Dommeti - Google Search - Google Chrome"
        return True, text

    def verify_foreground(self, query: str) -> bool:
        return True

    def scroll_element(
        self,
        window_query: str = "",
        direction: str = "down",
        amount: int = 3,
        container_name: str = "",
        speed: str = "normal",
    ) -> tuple[bool, str, dict[str, object]]:
        self.scroll_calls.append(
            {"window_query": window_query, "direction": direction, "amount": amount, "speed": speed}
        )
        return (
            True,
            f"Scrolled {direction} in '{window_query}' ({speed}) and verified viewport change.",
            {"verified": True, "speed": speed, "action_status": ActionStatus.SUCCESS_VERIFIED.value},
        )


def test_antigravity_aliases_process_first_and_never_false_missing(tmp_path: Path) -> None:
    hints = expand_app_process_hints("Anti-Gravity")
    assert "antigravity.exe" in hints
    hints_google = expand_app_process_hints("Google Antigravity")
    assert "antigravity.exe" in hints_google

    launcher = AppDiscoveryLauncher(scan_system=False)
    driver = _ResearchStubDriver()
    qa = QuickActionsService(tmp_path)
    auto = DesktopAutomationService(qa, driver=driver, app_launcher=launcher)
    db = DatabaseManager(tmp_path / "db.sqlite")
    db.initialize()
    reg = ToolRegistry(qa, MemoryManager(db), desktop_automation=auto, app_launcher=launcher)
    fake_proc = [{"pid": 999, "process_name": "Antigravity.exe"}]

    # Case 1: Antigravity running & window accessible -> restores minimized window, NEVER launches duplicate, NEVER claims missing
    with patch("services.desktop_automation_service.find_running_processes", return_value=fake_proc), patch(
        "services.windows_control_service.find_running_processes", return_value=fake_proc
    ):
        res = reg.execute_tool("launch_app", {"app_name": "Anti-Gravity"})
        assert res.success is True
        assert res.details["action_status"] == ActionStatus.SUCCESS_VERIFIED.value
        assert res.details["already_running"] is True
        assert res.details["launched_new"] is False
        assert "not installed" not in res.output.lower()

    # Case 2: Antigravity.exe running in another desktop / UIA enumeration returns 0 windows -> MUST NOT say "not installed"
    driver.allow_window_match = False
    with patch("services.desktop_automation_service.find_running_processes", return_value=fake_proc), patch(
        "services.windows_control_service.find_running_processes", return_value=fake_proc
    ):
        res2 = reg.execute_tool("launch_app", {"app_name": "Google Antigravity"})
        assert res2.success is False
        assert res2.details["action_status"] == ActionStatus.WINDOW_NOT_ACCESSIBLE.value
        assert "not installed" not in res2.error.lower()
        assert "already running" in res2.error.lower()


def test_creator_profile_and_multi_turn_pronoun_context(tmp_path: Path) -> None:
    settings = load_settings(tmp_path)
    settings.ai_provider.provider_name = "gemini"
    db = DatabaseManager(settings.db_path)
    db.initialize()
    ctx = ContextManager(settings, db, MemoryManager(db))
    sys_prompt = ctx.build_system_prompt()

    assert CREATOR_PROFILE["name"] == "Prasad Dommeti"
    assert "Prasad Dommeti" in sys_prompt
    assert "QuickFixe" in sys_prompt
    assert "Aadhya's Kitchen" in sys_prompt
    assert "Google Gemini" in sys_prompt
    assert "Do NOT invent educational qualifications" in sys_prompt
    assert "SUCCESS_VERIFIED" in sys_prompt

    summary = get_verified_creator_summary("Google Gemini")
    assert "QuickFixe" in summary and "Aadhya's Kitchen" in summary

    # Simulate multi-turn conversation ("Who created you?" -> "Tell me more about him." -> "What other projects has he developed?")
    sid = "part74-session"
    db.add_conversation_message(sid, "user", "Who created you?")
    db.add_conversation_message(
        sid,
        "assistant",
        "I was created and developed by Prasad Dommeti. I use Google Gemini as my AI engine.",
    )
    db.add_conversation_message(sid, "user", "Tell me more about him.")
    db.add_conversation_message(
        sid,
        "assistant",
        "Prasad Dommeti created ORBIT AI and also works on QuickFixe and Aadhya's Kitchen.",
    )

    msgs = ctx.build_messages(sid, "What other projects has he developed?")
    contents = [m.content for m in msgs]
    assert msgs[0].role == "system"
    assert "Who created you?" in contents
    assert "Tell me more about him." in contents
    assert msgs[-1].content == "What other projects has he developed?"

    ctrl = AppController(settings=settings, db_manager=db, event_manager=EventManager())
    ctrl._session_id = sid
    live_instr = ctrl._build_live_system_instruction()
    assert "Who created you?" in live_instr
    assert "QuickFixe" in live_instr
    assert "action_status" in live_instr
    ctrl.shutdown()


def test_stt_confidence_aware_entity_correction_and_multilingual(tmp_path: Path) -> None:
    # 1. Clear Indian-English / phonetic entity normalization when confident
    c1 = correct_domain_entities("open anti gravity", avg_confidence=0.92)
    assert c1.needs_clarification is False
    assert c1.corrected_text == "open Antigravity"

    c2 = correct_domain_entities("search for prasad dometti", avg_confidence=0.88)
    assert c2.needs_clarification is False
    assert c2.corrected_text == "search for Prasad Dommeti"

    c3 = correct_domain_entities("ask google gemeni about quick fix e and aadhya kitchen", avg_confidence=0.90)
    assert c3.needs_clarification is False
    assert "Google Gemini" in c3.corrected_text
    assert "QuickFixe" in c3.corrected_text
    assert "Aadhya's Kitchen" in c3.corrected_text

    # 2. Ambiguous or low-confidence speech MUST ask clarification instead of silent replacement
    low_word = correct_domain_entities(
        "search for prasad dometti",
        word_confidences={"prasad": 0.41, "dometti": 0.39},
        avg_confidence=0.40,
    )
    assert low_word.needs_clarification is True
    assert low_word.corrected_text == "search for prasad dometti"
    assert "Did you mean Prasad Dommeti" in low_word.clarification_prompt

    ambig = correct_domain_entities("open anti cavity", avg_confidence=0.85)
    assert ambig.needs_clarification is True
    assert "Antigravity" in ambig.clarification_prompt
    assert ambig.corrected_text == "open anti cavity"

    # 3. Offline Vosk word-confidence extraction + multilingual model discovery (en-IN, hi-IN, te-IN)
    models_dir = tmp_path / "models"
    for folder in ("vosk-model-small-en-in-0.4", "vosk-model-small-hi-0.22", "vosk-model-small-te-0.1"):
        (models_dir / folder / "conf").mkdir(parents=True)
        (models_dir / folder / "conf" / "model.conf").write_text("cfg", encoding="utf-8")
    stt = SpeechToTextService(models_dir)
    assert stt.find_offline_model_dir("en-IN").name == "vosk-model-small-en-in-0.4"  # type: ignore[union-attr]
    assert stt.find_offline_model_dir("hi-IN").name == "vosk-model-small-hi-0.22"  # type: ignore[union-attr]
    assert stt.find_offline_model_dir("te-IN").name == "vosk-model-small-te-0.1"  # type: ignore[union-attr]

    # Mock Vosk recognizer returning low-confidence word array
    class _FakeKaldi:
        def __init__(self, _model: object, _sr: float) -> None:
            self.words_enabled = False

        def SetWords(self, flag: bool) -> None:
            self.words_enabled = bool(flag)

        def AcceptWaveform(self, _chunk: bytes) -> bool:
            return False

        def FinalResult(self) -> str:
            return json.dumps(
                {
                    "text": "search for prasad dometti",
                    "result": [
                        {"word": "search", "conf": 0.95},
                        {"word": "for", "conf": 0.92},
                        {"word": "prasad", "conf": 0.42},
                        {"word": "dometti", "conf": 0.40},
                    ],
                }
            )

    fake_vosk = types.SimpleNamespace(SetLogLevel=lambda _lvl: None, Model=lambda _p: object(), KaldiRecognizer=_FakeKaldi)
    with patch("services.speech_to_text.vosk", fake_vosk):
        res_vosk = stt.transcribe(b"\x01\x00" * 4000, provider="offline_vosk", language="en-IN")
        assert res_vosk.success is True
        assert res_vosk.needs_clarification is True
        assert res_vosk.confidence is not None and res_vosk.confidence < 0.70

    # 4. Online Google STT passes hi-IN / te-IN language tag cleanly
    seen_langs: list[str] = []

    class _FakeRecognizer:
        def recognize_google(self, _audio: object, key: object = None, language: str = "en-US") -> str:
            seen_langs.append(language)
            return "namaste"

    fake_sr = types.SimpleNamespace(
        Recognizer=_FakeRecognizer,
        AudioData=lambda data, sr_rate, width: (data, sr_rate, width),
        UnknownValueError=Exception,
        RequestError=RuntimeError,
    )
    with patch("services.speech_to_text.sr", fake_sr):
        res_hi = stt.transcribe(b"\x01\x00" * 1600, provider="online_google", language="hi-IN")
        res_te = stt.transcribe(b"\x01\x00" * 1600, provider="online_google", language="te-IN")
        assert res_hi.success is True and res_hi.language == "hi-IN"
        assert res_te.success is True and res_te.language == "te-IN"
        assert seen_langs == ["hi-IN", "te-IN"]

    # 5. VoiceController never auto-executes when needs_clarification=True
    app = QApplication.instance() or QApplication([])
    settings = load_settings(tmp_path)
    vc = VoiceController(settings, AudioManager(), stt, TextToSpeechService())
    dispatched: list[str] = []
    input_filled: list[str] = []
    notes: list[str] = []
    vc.continuous_utterance_ready.connect(dispatched.append)
    vc.recognized_for_input.connect(input_filled.append)
    vc.notification_requested.connect(lambda _lvl, msg: notes.append(msg))
    vc._voice_mode = True
    vc._on_capture_finished(
        SpeechRecognitionResult(
            True,
            "open anti cavity",
            "offline_vosk",
            needs_clarification=True,
            clarification_prompt="Did you mean Antigravity? Please confirm or repeat clearly.",
        ),
        False,
        False,
    )
    app.processEvents()
    assert dispatched == []
    assert input_filled == ["open anti cavity"]
    assert any("Antigravity" in n for n in notes)
    vc.shutdown()


def test_web_research_search_for_creator_and_distinguish_facts(tmp_path: Path) -> None:
    detector = IntentDetector()
    intent = detector.analyze("Search for Prasad Dommeti.")
    assert "web_search" in intent.suggested_tools

    driver = _ResearchStubDriver()
    qa = QuickActionsService(tmp_path)
    auto = DesktopAutomationService(qa, driver=driver)
    db = DatabaseManager(tmp_path / "db_web.sqlite")
    db.initialize()
    reg = ToolRegistry(qa, MemoryManager(db), desktop_automation=auto)
    res = reg.execute_tool("web_search", {"query": "Prasad Dommeti"})
    assert res.success is True
    assert res.details["action_status"] == ActionStatus.SUCCESS_VERIFIED.value
    assert res.details["browser_opened"] is True
    assert "Prasad%20Dommeti" in res.details["url"]
    assert "unverified external results" in res.output.lower()
    assert "verified project owner facts" in res.output.lower()
    assert "QuickFixe" in res.output

    # Unreadable browser snippets -> honest ACTION_SENT_NOT_VERIFIED, still preserves verified creator summary
    driver.web_texts = []
    res_no_snip = reg.execute_tool("web_search", {"query": "Prasad Dommeti"})
    assert res_no_snip.success is True
    assert res_no_snip.details["action_status"] == ActionStatus.ACTION_SENT_NOT_VERIFIED.value
    assert "not readable" in res_no_snip.output.lower()
    assert "QuickFixe" in res_no_snip.output

    # Honest failure if Chrome unavailable
    with patch.object(auto, "navigate_browser", return_value=SimpleNamespace(success=False, message="Chrome failed.", details={}, resolved_status=ActionStatus.APPLICATION_NOT_AVAILABLE)), patch.object(auto, "_get_chrome_windows", return_value=[]):
        res_fail = reg.execute_tool("web_search", {"query": "Prasad Dommeti"})
        assert res_fail.success is False
        assert res_fail.details["action_status"] == ActionStatus.APPLICATION_NOT_AVAILABLE.value


def test_slow_scrolling_chrome_tabs_and_honest_action_status(tmp_path: Path) -> None:
    driver = _ResearchStubDriver()
    qa = QuickActionsService(tmp_path)
    auto = DesktopAutomationService(qa, driver=driver)
    db = DatabaseManager(tmp_path / "db_scroll.sqlite")
    db.initialize()
    reg = ToolRegistry(qa, MemoryManager(db), desktop_automation=auto)
    ok, err = reg.validate_call(
        "desktop_interact",
        {"window_title": "Chrome", "action": "scroll", "direction": "down", "speed": "slow", "amount": 2},
    )
    assert ok is True and err == ""

    res_scroll = reg.execute_tool(
        "desktop_interact",
        {"window_title": "Chrome", "action": "scroll", "direction": "down", "speed": "slow", "amount": 2},
    )
    assert res_scroll.success is True
    assert res_scroll.details["speed"] == "slow"
    assert res_scroll.details["action_status"] == ActionStatus.SUCCESS_VERIFIED.value
    assert driver.scroll_calls[-1]["speed"] == "slow"

    # Chrome tab listing & missing tab honest reporting
    res_tabs = reg.execute_tool("browser_tabs", {"action": "list_tabs"})
    assert res_tabs.success is True
    assert res_tabs.details["action_status"] == ActionStatus.SUCCESS_VERIFIED.value

    res_missing_tab = reg.execute_tool("browser_tabs", {"action": "switch_tab", "tab_query": "NonExistentTab"})
    assert res_missing_tab.success is False
    assert res_missing_tab.details["action_status"] != ActionStatus.SUCCESS_VERIFIED.value

    # AppController local command routing
    app = QApplication.instance() or QApplication([])
    settings = load_settings(tmp_path)
    ctrl = AppController(settings=settings, db_manager=db, event_manager=EventManager())
    assert ctrl._try_match_local_command("scroll slowly down") == (
        "desktop_interact",
        {"window_title": "", "action": "scroll", "direction": "down", "speed": "slow", "amount": 3},
    )
    assert ctrl._try_match_local_command("Search for Prasad Dommeti.") == (
        "web_search",
        {"query": "Prasad Dommeti"},
    )
    assert ctrl._try_match_local_command("switch to Google Antigravity") == (
        "app_control",
        {"action": "activate", "app_name": "Antigravity"},
    )
    app.processEvents()
    ctrl.shutdown()
