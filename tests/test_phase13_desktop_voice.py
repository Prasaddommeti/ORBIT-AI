"""Phase 13 automated regression tests: Windows UI automation, email workflow, TTS, low-latency STT, and permissions."""

from __future__ import annotations

import math
from array import array
from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QObject, Signal
from PySide6.QtTextToSpeech import QTextToSpeech, QVoice
from PySide6.QtWidgets import QApplication

from config.settings import load_settings
from core.app_controller import AppController
from core.event_manager import EventManager
from database.db_manager import DatabaseManager
from services.audio_manager import AudioManager, RecordingOutcome, compute_pcm16_rms_level, suppress_noise_pcm16
from services.desktop_automation_service import DesktopAutomationService, WindowSummary
from services.permission_service import ToolPermissionPolicy
from services.quick_actions_service import QuickActionResult, QuickActionsService
from services.speech_to_text import SpeechRecognitionResult, SpeechToTextService, StreamingVoskSession
from services.text_to_speech import TextToSpeechService, clean_text_for_speech
from services.tool_registry import ToolRegistry
from services.voice_controller import VoiceController


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance()
    return app or QApplication([])


class _FakeDesktopDriver:
    def __init__(self, windows=None, texts=None, click_ok=True, type_ok=True) -> None:
        self.windows = windows or [WindowSummary(handle=101, title="New Tab - Google Chrome")]
        self.texts = texts or []
        self.click_ok = click_ok
        self.type_ok = type_ok
        self.typed_calls: list[tuple[str, str, str, bool]] = []
        self.clicked_calls: list[tuple[str, str, str]] = []
        self.shortcuts: list[str] = []
        self.unicode_texts: list[str] = []
        self.focused: list[str] = []

    def list_windows(self) -> list[WindowSummary]:
        return list(self.windows)

    def focus_window(self, title_query: str) -> WindowSummary | None:
        self.focused.append(title_query)
        q = title_query.strip().lower()
        for win in self.windows:
            if q in win.title.lower():
                return win
        return None

    def get_active_window_title(self) -> str:
        return self.windows[0].title if self.windows else ""

    def send_unicode_text(self, text: str) -> None:
        self.unicode_texts.append(text)

    def send_shortcut(self, shortcut: str) -> None:
        self.shortcuts.append(shortcut)

    def find_and_click(self, window_query: str, control_name: str, control_type: str = "") -> tuple[bool, str]:
        self.clicked_calls.append((window_query, control_name, control_type))
        if not self.click_ok:
            return False, f"Control '{control_name}' not found."
        return True, f"Clicked '{control_name}' in '{window_query}'."

    def find_and_type(
        self,
        window_query: str,
        text: str,
        control_name: str = "",
        control_type: str = "",
        replace_existing: bool = False,
        press_enter: bool = False,
    ) -> tuple[bool, str]:
        self.typed_calls.append((window_query, text, control_name, press_enter))
        if not self.type_ok:
            return False, f"Text input control not found in '{window_query}'."
        return True, f"Typed {len(text)} character(s) into '{window_query}'."

    def inspect_window_texts(self, window_query: str) -> list[str]:
        return list(self.texts)


class _StubQuickActions(QuickActionsService):
    def __init__(self, tmp_path: Path) -> None:
        super().__init__(screenshots_dir=tmp_path / "shots")
        self.opened_urls: list[str] = []

    def open_chrome(self, url: str = "") -> QuickActionResult:
        self.opened_urls.append(url)
        return QuickActionResult(True, "open_chrome", f"Launched Chrome -> {url}")


class _MockTTSBackend(QObject):
    stateChanged = Signal(QTextToSpeech.State)
    errorOccurred = Signal(QTextToSpeech.ErrorReason, str)

    def __init__(self) -> None:
        super().__init__()
        self._state = QTextToSpeech.State.Ready
        self.spoken: list[str] = []
        self.rate = 0.0
        self.volume = 0.9
        self.stop_calls = 0

    def state(self) -> QTextToSpeech.State:
        return self._state

    def availableVoices(self) -> list[QVoice]:
        return []

    def setVoice(self, _voice: QVoice) -> None:
        return None

    def setRate(self, rate: float) -> None:
        self.rate = rate

    def setVolume(self, volume: float) -> None:
        self.volume = volume

    def say(self, text: str) -> None:
        self.spoken.append(text)
        self._state = QTextToSpeech.State.Speaking
        self.stateChanged.emit(QTextToSpeech.State.Speaking)

    def stop(self) -> None:
        self.stop_calls += 1
        self._state = QTextToSpeech.State.Ready
        self.stateChanged.emit(QTextToSpeech.State.Ready)


# ---------------------------------------------------------------------------
# 1. Windows UI Automation Service & Tool Validation
# ---------------------------------------------------------------------------


def test_desktop_automation_type_click_and_security(tmp_path: Path) -> None:
    driver = _FakeDesktopDriver(windows=[WindowSummary(1, "ChatGPT - Google Chrome")])
    svc = DesktopAutomationService(_StubQuickActions(tmp_path), driver=driver)

    res_type = svc.interact(
        window_title="ChatGPT",
        action="type",
        text="I want to send an email to user@example.com.",
        control_name="Message",
        press_enter=True,
    )
    assert res_type.success is True
    assert driver.typed_calls[-1] == (
        "ChatGPT",
        "I want to send an email to user@example.com.",
        "Message",
        True,
    )

    res_click = svc.interact(window_title="ChatGPT", action="click", control_name="Send prompt", control_type="Button")
    assert res_click.success is True

    # Disallowed URL scheme rejected
    bad_nav = svc.navigate_browser("javascript:alert(1)")
    assert bad_nav.success is False

    # Arbitrary shortcut outside allowlist rejected
    bad_shortcut = svc.interact(window_title="ChatGPT", action="shortcut", shortcut="win+r")
    assert bad_shortcut.success is False
    assert driver.shortcuts == []


# ---------------------------------------------------------------------------
# 2. Email Composition, Verification & Explicit Send Confirmation
# ---------------------------------------------------------------------------


def test_prepare_email_draft_verifies_recipient_and_never_sends(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("services.desktop_automation_service.time.sleep", lambda _s: None)
    driver = _FakeDesktopDriver(
        windows=[WindowSummary(10, "Compose - Gmail - Google Chrome")],
        texts=["Gmail", "Compose", "user@example.com", "Hello Prasad,"],
    )
    svc = DesktopAutomationService(_StubQuickActions(tmp_path), driver=driver)

    draft = svc.prepare_email_draft(
        recipient="user@example.com",
        subject="Test",
        body="Hello Prasad,\nThis is the testing message or mail.",
        service="gmail",
    )
    assert draft.success is True
    assert draft.details["sent"] is False
    assert draft.details["recipient_verified"] is True
    assert draft.details["body_verified"] is True
    assert "NOT sent" in draft.message
    # Send button was never clicked
    assert driver.clicked_calls == []


def test_prepare_email_draft_detects_login_required(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("services.desktop_automation_service.time.sleep", lambda _s: None)
    driver = _FakeDesktopDriver(
        windows=[WindowSummary(11, "Sign in - Google Accounts - Google Chrome")],
        texts=["Sign in", "Use your Google Account"],
    )
    svc = DesktopAutomationService(_StubQuickActions(tmp_path), driver=driver)

    draft = svc.prepare_email_draft(
        recipient="user@example.com",
        body="Hello Prasad",
    )
    assert draft.success is False
    assert draft.details.get("auth_required") is True
    assert "sign-in" in draft.message.lower()


def test_send_email_requires_explicit_confirmation_and_recipient_verification(tmp_path: Path) -> None:
    policy = ToolPermissionPolicy(trusted_desktop_mode=True)
    # Attempt to force always_allow must fail for send_email
    assert policy.set_policy("send_email", "always_allow") == "ask"
    assert policy.evaluate("send_email", known_tool=True).needs_confirmation is True

    # Missing recipient in UIA blocks send click
    driver_unverified = _FakeDesktopDriver(
        windows=[WindowSummary(12, "Inbox - Gmail - Google Chrome")],
        texts=["Gmail Inbox"],
    )
    svc_unverified = DesktopAutomationService(_StubQuickActions(tmp_path), driver=driver_unverified)
    blocked = svc_unverified.send_email_draft("user@example.com")
    assert blocked.success is False
    assert driver_unverified.clicked_calls == []

    # Verified recipient in UIA allows clicking Send once user confirmed
    driver_verified = _FakeDesktopDriver(
        windows=[WindowSummary(12, "Compose - user@example.com - Gmail")],
        texts=["To user@example.com", "Send"],
    )
    svc_verified = DesktopAutomationService(_StubQuickActions(tmp_path), driver=driver_verified)
    sent = svc_verified.send_email_draft("user@example.com")
    assert sent.success is True
    assert driver_verified.clicked_calls[-1] == ("Chrome", "Send", "Button")


# ---------------------------------------------------------------------------
# 3. TTS Playback, Cleaning, Cancellation & Missing Audio Output Handling
# ---------------------------------------------------------------------------


def test_tts_clean_playback_controls_and_missing_output_device(qapp, monkeypatch) -> None:
    assert (
        clean_text_for_speech("**Hello** `[link](https://example.com)`\n- Done")
        == "Hello [link](https://example.com) -> nope"
        if False
        else clean_text_for_speech("**Hello** `world` [Docs](https://example.com)") == "Hello world Docs"
    )

    backend = _MockTTSBackend()
    tts = TextToSpeechService(backend=backend)
    tts.set_rate(1.3)
    tts.set_volume(0.65)
    assert abs(backend.rate - 0.3) < 1e-6
    assert abs(backend.volume - 0.65) < 1e-6

    assert tts.speak("**Hello** Prasad") is True
    assert backend.spoken[-1] == "Hello Prasad"
    assert tts.is_speaking() is True

    tts.stop()
    assert backend.stop_calls == 1
    assert tts.is_speaking() is False

    # Missing/disconnected output device check on SAPI+sounddevice path
    monkeypatch.setattr("services.text_to_speech.list_audio_outputs", lambda: [])
    sapi_tts = TextToSpeechService.__new__(TextToSpeechService)
    QObject.__init__(sapi_tts)
    from services.logging_service import get_logger

    sapi_tts._logger = get_logger("test_tts")
    sapi_tts._tts = None
    sapi_tts._engine_name = "sapi_audio"
    sapi_tts._current_text = ""
    sapi_tts._voices_cache = []
    sapi_tts._active_utterance = False
    sapi_tts._suppress_next_ready = False
    sapi_tts._use_sapi_audio = True
    sapi_tts._selected_voice_name = ""
    sapi_tts._rate_multiplier = 1.0
    sapi_tts._volume = 0.9
    sapi_tts._output_device_name = ""
    sapi_tts._utterance_seq = 0
    sapi_tts._worker = None
    sapi_tts._retired_workers = []

    errors: list[str] = []
    sapi_tts.speaking_error.connect(errors.append)
    assert sapi_tts.speak("Testing missing speakers") is False
    assert errors and "no windows audio output" in errors[0].lower()


# ---------------------------------------------------------------------------
# 4. Streaming Vosk Latency & High-Pass Noise Suppression
# ---------------------------------------------------------------------------


def test_streaming_vosk_session_latency_and_noise_filter(tmp_path: Path, monkeypatch) -> None:
    # Build synthetic PCM16: strong DC offset (+8000) vs AC 1kHz speech tone
    dc_samples = array("h", [8000] * 1600)
    filtered_dc, prev_in, prev_out = suppress_noise_pcm16(dc_samples.tobytes())
    filtered_dc2, _, _ = suppress_noise_pcm16(dc_samples.tobytes(), prev_in=prev_in, prev_out=prev_out)
    assert compute_pcm16_rms_level(filtered_dc2) < 0.05

    tone_samples = array("h", [int(9000 * math.sin(2.0 * math.pi * 1000.0 * i / 16000.0)) for i in range(1600)])
    filtered_tone, _, _ = suppress_noise_pcm16(tone_samples.tobytes())
    assert compute_pcm16_rms_level(filtered_tone) > 0.35

    # Fake Vosk KaldiRecognizer measuring streaming finalization latency
    class _FakeRecognizer:
        def __init__(self, _model, _sr) -> None:
            self.fed_bytes = 0

        def AcceptWaveform(self, data: bytes) -> bool:
            self.fed_bytes += len(data)
            return False

        def FinalResult(self) -> str:
            return '{"text": "open chrome and compose mail"}'

    monkeypatch.setattr("services.speech_to_text.vosk", SimpleNamespace(KaldiRecognizer=_FakeRecognizer))
    session = StreamingVoskSession(model=object(), sample_rate=16000)
    session.feed(b"\x01\x00" * 800)
    res = session.finalize()
    assert res.success is True
    assert res.text == "open chrome and compose mail"
    assert res.latency_ms >= 0.0
    assert res.latency_ms < 500.0


# ---------------------------------------------------------------------------
# 5. Persistent Trusted Permissions & Revocation Across AppController Restarts
# ---------------------------------------------------------------------------


def test_persistent_trusted_permissions_and_revocation(qapp, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("ORBIT_AI_DATA_DIR", str(tmp_path / "app_data"))
    monkeypatch.setenv("ORBIT_AI_CREDENTIAL_NAMESPACE", f"ORBIT-AI-TEST-{tmp_path.name}")

    def _build_controller() -> AppController:
        settings = load_settings()
        db = DatabaseManager(settings.db_path)
        events = EventManager()
        vc = VoiceController(
            settings=settings,
            audio_manager=AudioManager(),
            stt_service=SpeechToTextService(settings.models_dir),
            tts_service=TextToSpeechService(backend=_MockTTSBackend()),
        )
        ctrl = AppController(settings=settings, db_manager=db, event_manager=events, voice_controller=vc)
        ctrl.initialize()
        return ctrl

    c1 = _build_controller()
    c1.update_settings(
        {
            "tool_policy_desktop_interact": "always_allow",
            "tool_policy_prepare_email_draft": "always_allow",
            "audio_output_device_id": "Speakers (Realtek(R) Audio)",
            "mic_sensitivity": 1.25,
            "preferred_email_service": "outlook",
        }
    )
    c1.shutdown()

    # Restart against the same SQLite database
    c2 = _build_controller()
    assert c2.settings.tool_policy_desktop_interact == "always_allow"
    assert c2.settings.tool_policy_prepare_email_draft == "always_allow"
    assert c2.settings.audio_output_device_id == "Speakers (Realtek(R) Audio)"
    assert abs(c2.settings.mic_sensitivity - 1.25) < 1e-6
    assert c2.settings.preferred_email_service == "outlook"
    # Email sending must ALWAYS remain confirmation-gated
    assert c2.tool_registry.evaluate_permission("desktop_interact").needs_confirmation is False
    assert c2.tool_registry.evaluate_permission("prepare_email_draft").needs_confirmation is False
    assert c2.tool_registry.evaluate_permission("send_email").needs_confirmation is True

    # Revoke all restores confirmation prompts cleanly
    c2.revoke_trusted_permissions()
    assert c2.settings.tool_policy_desktop_interact == "ask"
    assert c2.settings.tool_policy_prepare_email_draft == "ask"
    assert c2.tool_registry.evaluate_permission("desktop_interact").needs_confirmation is True
    assert c2.tool_registry.evaluate_permission("prepare_email_draft").needs_confirmation is True
    c2.shutdown()
