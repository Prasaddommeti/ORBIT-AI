"""Automated tests for ORBIT AI Part 9: Always-Available 'Hey ORBIT' Wake Word, Lifecycle & Recovery."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QObject, Signal
from PySide6.QtTextToSpeech import QTextToSpeech
from PySide6.QtWidgets import QApplication, QPushButton

from config.settings import load_settings
from core.app_controller import AppController
from core.event_manager import EventManager
from core.state import AppState
from database.db_manager import DatabaseManager
from services.audio_manager import AudioDeviceInfo, AudioManager, RecordingOutcome
from services.audio_state import AudioPhase
from services.quick_actions_service import QuickActionResult, QuickActionsService
from services.security_service import CredentialStoreInterface
from services.speech_to_text import SpeechRecognitionResult, SpeechToTextService, correct_domain_entities
from services.text_to_speech import TextToSpeechService
from services.voice_controller import VoiceController
from services.wake_word_service import WakeWordMatcher, WakeWordService
from ui.main_window import MainWindow


class _DummyTTSBackend(QObject):
    stateChanged = Signal(QTextToSpeech.State)
    errorOccurred = Signal(QTextToSpeech.ErrorReason, str)

    def __init__(self) -> None:
        super().__init__()
        self._state = QTextToSpeech.State.Ready
        self.spoken: list[str] = []
        self.stop_calls = 0

    def state(self) -> QTextToSpeech.State:
        return self._state

    def availableVoices(self) -> list:  # noqa: N802
        return []

    def setVoice(self, _v) -> None:  # noqa: N802
        return None

    def setRate(self, _r: float) -> None:  # noqa: N802
        return None

    def setVolume(self, _v: float) -> None:  # noqa: N802
        return None

    def say(self, text: str) -> None:
        self.spoken.append(text)
        self._state = QTextToSpeech.State.Speaking
        self.stateChanged.emit(self._state)

    def finish(self) -> None:
        self._state = QTextToSpeech.State.Ready
        self.stateChanged.emit(self._state)

    def stop(self) -> None:
        self.stop_calls += 1
        self._state = QTextToSpeech.State.Ready
        self.stateChanged.emit(self._state)


class _StubWakeWordService(WakeWordService):
    def __init__(self, audio_mgr: AudioManager, stt: SpeechToTextService) -> None:
        super().__init__(audio_mgr, stt)
        self.available = True
        self.running = False
        self.start_calls = 0
        self.stop_calls = 0
        self.last_paused = False

    @property
    def is_available(self) -> bool:
        return self.available

    @property
    def is_active(self) -> bool:
        return self.running

    def start(self, device_id: str = "") -> bool:
        if self.running:
            return True
        if not self.available:
            return False
        self.start_calls += 1
        self.running = True
        self._paused = False
        self.status_changed.emit("wake_standby", "Standby — Say 'Hey ORBIT' or click Start Talking")
        return True

    def stop(self, paused: bool = False) -> None:
        self.stop_calls += 1
        self.last_paused = paused
        self._paused = paused
        self.running = False


class _ToggleAudioManager(AudioManager):
    def __init__(self, devices_present: bool = True) -> None:
        super().__init__()
        self.devices_present = devices_present
        self.record_calls = 0

    def list_input_devices(self) -> list[AudioDeviceInfo]:
        if not self.devices_present:
            return []
        return [AudioDeviceInfo(0, "Mock Mic", 1, 16000.0, True)]

    def resolve_device(self, device_id: str = "") -> tuple[int | None, str]:
        return 0, device_id or "Mock Mic"

    def record_utterance(self, **_kwargs) -> RecordingOutcome:
        self.record_calls += 1
        return RecordingOutcome(b"\x02\x00" * 1600, 16000, 0.2, 0.45, cancelled=False, reason="completed")


class _StubSTT(SpeechToTextService):
    def __init__(self, models_dir: Path, next_text: str = "what time is it") -> None:
        super().__init__(models_dir)
        self.next_text = next_text

    def is_offline_model_available(self) -> bool:
        return True

    def transcribe(
        self,
        pcm_bytes: bytes,
        sample_rate: int = 16000,
        provider: str = "offline_vosk",
        language: str = "en-IN",
    ) -> SpeechRecognitionResult:
        corr = correct_domain_entities(self.next_text, expected_language=language)
        return SpeechRecognitionResult(
            True,
            corr.corrected_text,
            provider,
            latency_ms=12.0,
            language=language,
            needs_clarification=corr.needs_clarification,
            clarification_prompt=corr.clarification_prompt,
            raw_text=self.next_text,
        )


class _StubQuickActions(QuickActionsService):
    def open_chrome(self, url: str = "") -> QuickActionResult:
        return QuickActionResult(True, "open_chrome", f"Opened Chrome {url}".strip())


def test_part9_auto_wake_startup_and_consecutive_lifecycle_standby_to_standby(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    # Simulate an existing pre-Part-9 DB with wake_word_enabled="false"
    settings0 = load_settings(data_dir=tmp_path)
    db0 = DatabaseManager(settings0.db_path)
    db0.initialize()
    db0.set_setting("wake_word_enabled", "false")

    settings = load_settings(data_dir=tmp_path)
    settings.voice_input_enabled = True
    settings.voice_output_enabled = True
    settings.playback_tail_delay_ms = 160

    backend = _DummyTTSBackend()
    tts = TextToSpeechService(backend=backend)
    audio = _ToggleAudioManager()
    stt = _StubSTT(settings.models_dir, next_text="what time is it")
    wake_svc = _StubWakeWordService(audio, stt)
    vc = VoiceController(settings, audio_manager=audio, stt_service=stt, tts_service=tts, wake_word_service=wake_svc)

    ctrl = AppController(
        settings=settings,
        db_manager=DatabaseManager(settings.db_path),
        event_manager=EventManager(),
        voice_controller=vc,
        quick_actions=_StubQuickActions(tmp_path / "shots"),
    )
    win = MainWindow(ctrl)
    phases: list[str] = []
    vc.voice_status_changed.connect(lambda p, _d: phases.append(p))

    ctrl.initialize()
    try:
        # 1. Auto-starts Hey ORBIT wake word on launch WITHOUT Start Talking click & upgrades old DB once
        assert ctrl.settings.wake_word_enabled is True
        assert ctrl.db_manager.get_setting("wake_word_migrated_v9") == "true"
        assert wake_svc.is_active is True
        assert vc.is_listening is False
        assert vc.audio_state.phase == AudioPhase.WAKE_STANDBY

        # 2. Simplified UI keeps exact controls + shows Standby badge cleanly
        for cmd in (win.dashboard_command, win.full_command):
            labels = sorted(b.text() for b in cmd.findChildren(QPushButton))
            assert labels == ["Clear", "Send", "Start Talking", "Stop"]
            assert cmd.mic_status_label.text() == "Standby"

        # 3. Say "Hey ORBIT" ONLY ONCE -> enters continuous conversation & auto-listens after response!
        wake_svc.wake_detected.emit()
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and len(backend.spoken) < 1:
            app.processEvents()
            time.sleep(0.01)

        assert vc.voice_mode_enabled is True
        assert "wake_detected" in phases
        assert "listening" in phases
        assert "processing" in phases
        assert "speaking" in phases
        # While speaking: wake listener paused, mic gated, duplicate start blocked
        assert wake_svc.is_active is False
        assert vc.start_listening() is False
        assert ctrl.start_talking() is False
        assert vc.audio_state.should_gate_mic_audio() == (True, False)

        # Finish turn 1 speech + tail -> automatically resumes LISTENING WITHOUT saying "Hey ORBIT" again!
        stt.next_text = "what is today's date"
        backend.finish()
        tts._active_utterance = False
        vc._on_tts_finished()
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and len(backend.spoken) < 2:
            app.processEvents()
            time.sleep(0.01)
        assert len(backend.spoken) == 2
        assert audio.record_calls >= 2
        assert vc.voice_mode_enabled is True

        # 4. Saying "Goodbye ORBIT" ends continuous listening & restores standby cleanly
        stt.next_text = "Goodbye ORBIT"
        backend.finish()
        tts._active_utterance = False
        vc._on_tts_finished()
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and len(backend.spoken) < 3:
            app.processEvents()
            time.sleep(0.01)
        assert vc.voice_mode_enabled is False
        backend.finish()
        tts._active_utterance = False
        vc._on_tts_finished()
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and not wake_svc.is_active:
            app.processEvents()
            time.sleep(0.02)
        assert wake_svc.is_active is True
        assert vc.audio_state.phase == AudioPhase.WAKE_STANDBY

        # 5. Saying "Stop Listening" also exits continuous mode, and Stop halts active TTS mid-flight
        stt.next_text = "what time is it"
        wake_svc.wake_detected.emit()
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and len(backend.spoken) < 4:
            app.processEvents()
            time.sleep(0.01)
        assert len(backend.spoken) == 4
        assert vc.is_speaking is True

        ctrl.stop_voice_and_ai()
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and not wake_svc.is_active:
            app.processEvents()
            time.sleep(0.02)
        assert backend.stop_calls >= 1
        assert wake_svc.is_active is True
        assert vc.voice_mode_enabled is False

        # Re-wake once and exit via spoken "Stop Listening"
        stt.next_text = "Stop Listening"
        wake_svc.wake_detected.emit()
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and len(backend.spoken) < 5:
            app.processEvents()
            time.sleep(0.01)
        assert vc.voice_mode_enabled is False
        backend.finish()
        tts._active_utterance = False
        vc._on_tts_finished()
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and not wake_svc.is_active:
            app.processEvents()
            time.sleep(0.02)
        assert wake_svc.is_active is True
        assert vc.is_listening is False
        assert vc.is_speaking is False
        assert ctrl.state == AppState.IDLE
    finally:
        win.close()
        ctrl.shutdown()
        assert wake_svc.is_active is False


def test_part9_offline_wake_word_recovery_and_status_indicators(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    settings = load_settings(data_dir=tmp_path)
    settings.ai_provider.provider_name = "gemini"
    settings.ai_provider.ollama_fallback_enabled = False
    settings.voice_input_enabled = True
    settings.voice_output_enabled = False

    class _Cred(CredentialStoreInterface):
        def get_secret(self, _ref: str) -> str | None:
            return "fake-key"

        def set_secret(self, _ref: str, _secret: str) -> bool:
            return True

        def delete_secret(self, _ref: str) -> bool:
            return True

    audio = _ToggleAudioManager(devices_present=True)
    stt = _StubSTT(settings.models_dir, next_text="Explain black holes please")
    wake_svc = _StubWakeWordService(audio, stt)
    vc = VoiceController(settings, audio_manager=audio, stt_service=stt, wake_word_service=wake_svc)

    ctrl = AppController(
        settings=settings,
        db_manager=DatabaseManager(settings.db_path),
        event_manager=EventManager(),
        voice_controller=vc,
        credential_store=_Cred(),
        connectivity_checker=lambda: False,
    )
    win = MainWindow(ctrl)
    ctrl.initialize()

    try:
        assert wake_svc.is_active is True

        # Offline AI question: shows OFFLINE status, does NOT pretend completion, & stays ready
        phases: list[str] = []
        ctrl.events.voice_status_changed.connect(lambda p, _d: phases.append(p))
        wake_svc.wake_detected.emit()
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and "offline" not in phases:
            app.processEvents()
            time.sleep(0.01)
        assert "offline" in phases

        # Unclear speech ("Qué no") does not execute anything; stays in continuous mode until Stop Listening
        stt.next_text = "Qué no"
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and audio.record_calls < 2:
            app.processEvents()
            time.sleep(0.01)
        # Let turn 2 capture finish before switching next_text so turn 3 sees "Stop Listening"
        for _ in range(8):
            app.processEvents()
            time.sleep(0.01)
        assert vc.voice_mode_enabled is True

        # Saying "Stop Listening" exits cleanly back to Wake Standby
        stt.next_text = "Stop Listening"
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and (vc.voice_mode_enabled or not wake_svc.is_active):
            app.processEvents()
            time.sleep(0.02)
        assert vc.voice_mode_enabled is False
        assert wake_svc.is_active is True

        # Microphone disconnection error schedules recovery and auto-restores once mic returns
        audio.devices_present = False
        wake_svc.running = False
        wake_svc.error_occurred.emit("Microphone 'Mock Mic' disconnected")
        app.processEvents()
        assert vc.wake_word_enabled is True  # Not permanently disabled!
        assert vc._wake_recovery_timer.isActive() is True

        audio.devices_present = True
        vc._try_recover_wake_word()
        app.processEvents()
        assert wake_svc.is_active is True
        assert vc._wake_recovery_timer.isActive() is False

        # Status indicators on VoiceVisualizerWidget match Part 9 labels cleanly
        for phase, expected_badge in (
            ("wake_standby", "STANDBY"),
            ("wake_detected", "WAKE DETECTED"),
            ("listening", "LISTENING"),
            ("processing", "PROCESSING"),
            ("speaking", "ORBIT SPEAKING"),
            ("offline", "OFFLINE"),
        ):
            win.voice_visualizer.set_voice_phase(phase, phase)
            assert win.voice_visualizer.status_badge.text() == expected_badge
    finally:
        win.close()
        ctrl.shutdown()


def test_part9_indian_english_wake_commands_and_matcher_accuracy(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    settings = load_settings(data_dir=tmp_path)
    ctrl = AppController(settings=settings, db_manager=DatabaseManager(settings.db_path), event_manager=EventManager())

    # Indian English variations normalize & route accurately across all Part 9 test phrases
    cases = [
        ("he orbit", "Yes, I am listening. How can I help?"),
        ("he are a bit", "Yes, I am listening. How can I help?"),
        ("he orbit open chrome", ("open_chrome", {})),
        ("he are big open chrome", ("open_chrome", {})),
        ("he automate open you tube", ("desktop_interact", {"window_title": "Chrome", "action": "navigate", "url": "https://www.youtube.com"})),
        ("he orbit open anti gravity", ("app_control", {"action": "launch", "app_name": "Antigravity"})),
        ("hey albeit search for quick fix", ("web_search", {"query": "QuickFixe"})),
        ("here are a bit run my quick fix project", ("run_project", {"project_name": "QuickFixe"})),
    ]
    for spoken, expected in cases:
        corr = correct_domain_entities(spoken, avg_confidence=0.85)
        assert corr.needs_clarification is False, f"Unexpected clarification for {spoken!r}: {corr}"
        route = ctrl._try_match_local_command(corr.corrected_text) or ctrl._try_offline_utility_reply(corr.corrected_text)
        assert route == expected, f"Mismatch for {spoken!r} -> {corr.corrected_text!r}: got {route!r}"

    # WakeWordMatcher rejects distractor partials and accepts immediate trailing command tokens cleanly
    class _PartialRec:
        def __init__(self, partials: list[str], final: str = "") -> None:
            self._partials = list(partials)
            self._final = final

        def AcceptWaveform(self, _d: bytes) -> bool:  # noqa: N802
            if not self._partials:
                return True
            self._current = self._partials.pop(0)
            return False

        def PartialResult(self) -> str:  # noqa: N802
            return json.dumps({"partial": getattr(self, "_current", "")})

        def Result(self) -> str:  # noqa: N802
            return json.dumps({"text": self._final})

    # Immediate continuation ("Hey ORBIT [unk]" -> "Hey ORBIT open Chrome") triggers on first hit without clipping
    m1 = WakeWordMatcher.__new__(WakeWordMatcher)
    m1._partial_hits = 0  # noqa: SLF001
    m1._recognizer = _PartialRec(["hey orbit [unk]"])  # noqa: SLF001
    m1.reset = lambda: None  # type: ignore[method-assign]
    assert m1.process_chunk(b"\x05\x00" * 100) is True

    # Bare "hey" or "orbit" alone must never trigger false wake
    m2 = WakeWordMatcher.__new__(WakeWordMatcher)
    m2._partial_hits = 0  # noqa: SLF001
    m2._recognizer = _PartialRec(["hey", "hey", "orbit", "orbit"], final="orbit")  # noqa: SLF001
    m2.reset = lambda: None  # type: ignore[method-assign]
    for _ in range(5):
        assert m2.process_chunk(b"\x05\x00" * 100) is False
    app.processEvents()


def test_part9_1_ai_engine_fallback_provider_and_error_handling(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    settings = load_settings(data_dir=tmp_path)
    settings.ai_provider.provider_name = "gemini"
    settings.ai_provider.ollama_fallback_enabled = True
    settings.voice_input_enabled = True
    settings.voice_output_enabled = False

    class _Cred(CredentialStoreInterface):
        def __init__(self, key: str | None) -> None:
            self._key = key

        def get_secret(self, _ref: str) -> str | None:
            return self._key

        def set_secret(self, _ref: str, secret: str) -> bool:
            self._key = secret
            return True

        def delete_secret(self, _ref: str) -> bool:
            self._key = None
            return True

    # 1. Offline mode with ollama_fallback_enabled=True must NOT raise AttributeError on fallback_provider
    audio = _ToggleAudioManager(devices_present=True)
    stt = _StubSTT(settings.models_dir, next_text="Explain gravity")
    wake_svc = _StubWakeWordService(audio, stt)
    vc = VoiceController(settings, audio_manager=audio, stt_service=stt, wake_word_service=wake_svc)

    ctrl = AppController(
        settings=settings,
        db_manager=DatabaseManager(settings.db_path),
        event_manager=EventManager(),
        voice_controller=vc,
        credential_store=_Cred("fake-gemini-key"),
        connectivity_checker=lambda: False,
    )
    replies: list[str] = []
    ctrl.events.conversation_updated.connect(lambda e: replies.append(e["content"]) if e.get("role") == "orbit" else None)
    ctrl.initialize()
    try:
        assert ctrl.ai_engine.fallback_provider is ctrl.ai_engine.ollama_provider
        # Ensure local Ollama test probes safely report False without throwing
        ctrl.ai_engine.ollama_provider.is_configured = lambda: False  # type: ignore[method-assign]

        assert ctrl.submit_command("Tell me about planets please", source="voice") is True
        app.processEvents()
        assert replies and "offline" in replies[-1].lower()
        assert ctrl.state == AppState.IDLE
        for _ in range(15):
            app.processEvents()
            time.sleep(0.02)
        assert wake_svc.is_active is True
    finally:
        ctrl.shutdown()

    # 2. Online Gemini request starts via AIEngine without fallback_provider error
    s2 = load_settings(data_dir=tmp_path / "online")
    s2.ai_provider.provider_name = "gemini"
    s2.ai_provider.ollama_fallback_enabled = True
    s2.voice_output_enabled = False
    ctrl2 = AppController(
        settings=s2,
        db_manager=DatabaseManager(s2.db_path),
        event_manager=EventManager(),
        credential_store=_Cred(None),  # Missing API key -> graceful AI auth error, never AttributeError!
        connectivity_checker=lambda: True,
    )
    errors: list[str] = []
    ctrl2.events.notification_raised.connect(lambda lvl, msg: errors.append(msg) if lvl == "ERROR" else None)
    ctrl2.initialize()
    try:
        assert ctrl2.ai_engine.fallback_provider is ctrl2.ai_engine.ollama_provider
        assert ctrl2.submit_command("Tell me a joke", source="voice") is True
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and not errors:
            app.processEvents()
            time.sleep(0.01)
        assert errors and "attribute" not in errors[-1].lower()
    finally:
        ctrl2.shutdown()


def test_part9_2_website_routing_vs_search_and_unclear_speech(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    from services.desktop_automation_service import DesktopAutomationService, WindowSummary

    settings = load_settings(data_dir=tmp_path)
    settings.voice_output_enabled = False
    navigated_urls: list[str] = []
    searched_queries: list[str] = []
    yt_queries: list[str] = []
    opened_chrome: list[str] = []

    class _BrowserTrackQuick(QuickActionsService):
        def open_chrome(self, url: str = "") -> QuickActionResult:
            opened_chrome.append(url)
            if url:
                navigated_urls.append(url)
                drv.title = (
                    "YouTube - Google Chrome" if "youtube.com" in url else f"{url} - Google Chrome"
                )
            return QuickActionResult(True, "open_chrome", f"Opened Chrome {url}".strip())

    class _Driver:
        def __init__(self) -> None:
            self.title = "Google - Google Chrome"

        def list_windows(self) -> list[WindowSummary]:
            return [WindowSummary(handle=301, title=self.title, class_name="Chrome_WidgetWin_1", process_name="chrome.exe")]

        def focus_window(self, title_query: str) -> WindowSummary | None:
            return self.list_windows()[0] if "chrome" in title_query.lower() else None

        def get_active_window_title(self) -> str:
            return self.title

        def inspect_window_texts(self, _window_query: str) -> list[str]:
            return [self.title]

        def find_control_center(self, *_a: Any) -> tuple[int, int, str]:
            return 500, 60, "Address and search bar"

        def mouse_click(self, *_a: Any, **_kw: Any) -> bool:
            return True

        def send_shortcut(self, _s: str) -> None:
            pass

        def send_unicode_text(self, text: str) -> None:
            # Simulate failed address bar navigation when Chrome sits on Google.com
            # so navigate_browser must NOT falsely treat Google.com as YouTube loaded!
            if "google.com" in text or "gmail" in text or "chatgpt" in text or "github" in text or "search" in text:
                self.title = f"{text} - Google Chrome"
                navigated_urls.append(text)
            if "google.com/search?q=" in text:
                searched_queries.append(text)

        def browser_tab_action(self, _action: str, url: str = "", **_kw: Any) -> tuple[bool, str, dict[str, Any]]:
            if url:
                navigated_urls.append(url)
                self.title = f"{url} - Google Chrome"
            if "google.com/search?q=" in url:
                searched_queries.append(url)
            return True, f"Opened {url}", {"verified": True, "url": url}

        def find_and_click_youtube_video(self, query: str, **_kw: Any) -> tuple[bool, str, dict[str, Any]]:
            yt_queries.append(query)
            return True, "Python Tutorial Video", {"verified": True}

        def find_and_click(self, *_a: Any, **_kw: Any) -> tuple[bool, str]:
            return True, "Clicked"

    drv = _Driver()
    qa = _BrowserTrackQuick(screenshots_dir=tmp_path / "shots")
    desktop = DesktopAutomationService(quick_actions=qa, driver=drv)
    desktop._driver_factory = lambda: drv  # type: ignore[method-assign]
    desktop._inspect_player = lambda: {"playing": True, "title": "Python Tutorial"}  # type: ignore[method-assign]

    ctrl = AppController(
        settings=settings,
        db_manager=DatabaseManager(settings.db_path),
        event_manager=EventManager(),
        quick_actions=qa,
        desktop_automation=desktop,
    )
    ctrl.initialize()
    try:
        # 1. All website-opening variants route directly to exact site URLs (NOT Google Search)
        expected_routes = [
            ("Open YouTube", "https://www.youtube.com"),
            ("Open YouTube in Chrome", "https://www.youtube.com"),
            ("Launch YouTube", "https://www.youtube.com"),
            ("Open Google", "https://www.google.com"),
            ("Open Gmail", "https://mail.google.com"),
            ("Open ChatGPT", "https://chatgpt.com"),
            ("Open GitHub", "https://github.com"),
        ]
        for cmd_text, expected_url in expected_routes:
            navigated_urls.clear()
            drv.title = "Google - Google Chrome"
            assert ctrl._try_match_local_command(cmd_text) == (
                "desktop_interact",
                {"window_title": "Chrome", "action": "navigate", "url": expected_url},
            )
            assert ctrl.submit_command(cmd_text, source="voice") is True
            assert expected_url in navigated_urls

        # Guarantee "Open YouTube" did NOT leave Chrome on google.com or call Google search!
        assert searched_queries == []

        # 2. Chrome launching aliases
        assert ctrl._try_match_local_command("Open Chrome") == ("open_chrome", {})
        assert ctrl._try_match_local_command("Open Chrome browser") == ("open_chrome", {})
        assert ctrl.submit_command("Open Chrome browser", source="typed") is True

        # 3. Search for QuickFixe -> Google Search URL
        assert ctrl._try_match_local_command("Search for QuickFixe") == ("web_search", {"query": "QuickFixe"})
        assert ctrl.submit_command("Search for QuickFixe", source="voice") is True
        assert any("google.com/search?q=QuickFixe" in u for u in searched_queries)

        # 4. Search YouTube for Python tutorials -> YouTube search/playback
        assert ctrl._try_match_local_command("Search YouTube for Python tutorials") == (
            "youtube_control",
            {"action": "play_song", "query": "Python tutorials"},
        )
        assert ctrl.submit_command("Search YouTube for Python tutorials", source="voice") is True
        assert any("youtube.com/results?search_query=Python+tutorials" in u for u in navigated_urls)

        # 5. Indian English normalizations + unclear speech guard ("awful chrome rosa")
        assert correct_domain_entities("open g mail", avg_confidence=0.90).corrected_text == "open Gmail"
        assert correct_domain_entities("open chat g p t", avg_confidence=0.90).corrected_text == "open ChatGPT"
        assert correct_domain_entities("open git hub", avg_confidence=0.90).corrected_text == "open GitHub"
        assert correct_domain_entities("open crome browser", avg_confidence=0.90).corrected_text == "open Chrome browser"

        unclear_res = correct_domain_entities("awful chrome rosa", avg_confidence=0.80)
        assert unclear_res.needs_clarification is True
        assert "repeat" in unclear_res.clarification_prompt.lower()

        before_nav = len(navigated_urls)
        before_search = len(searched_queries)
        replies: list[str] = []
        ctrl.events.conversation_updated.connect(lambda e: replies.append(e["content"]) if e.get("role") == "orbit" else None)
        assert ctrl.submit_command("awful chrome rosa", source="voice") is True
        assert len(navigated_urls) == before_nav
        assert len(searched_queries) == before_search
        assert replies and "unclear" in replies[-1].lower()
    finally:
        ctrl.shutdown()
        app.processEvents()


def test_fast_voice_chat_live_partials_pool_and_streaming_tts(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    settings = load_settings(data_dir=tmp_path)
    settings.voice_input_enabled = True
    settings.voice_output_enabled = True

    # 1. Verify StreamingVoskSession live partial emissions, multi-segment preservation, & pool reuse
    class _FakePartialKaldi:
        def __init__(self) -> None:
            self.resets = 0
            self.calls = 0

        def SetWords(self, _v: bool) -> None:  # noqa: N802
            pass

        def Reset(self) -> None:  # noqa: N802
            self.resets += 1

        def AcceptWaveform(self, _b: bytes) -> bool:  # noqa: N802
            self.calls += 1
            return self.calls == 2

        def PartialResult(self) -> str:  # noqa: N802
            return json.dumps({"partial": "open" if self.calls == 1 else "youtube"})

        def Result(self) -> str:  # noqa: N802
            return json.dumps({"text": "open", "result": [{"word": "open", "conf": 0.95}]})

        def FinalResult(self) -> str:  # noqa: N802
            return json.dumps({"text": "youtube", "result": [{"word": "youtube", "conf": 0.92}]})

    partials_seen: list[str] = []
    rec = _FakePartialKaldi()
    sess = __import__("services.speech_to_text", fromlist=["StreamingVoskSession"]).StreamingVoskSession(
        model=None,
        sample_rate=16000,
        language="en-IN",
        recognizer=rec,
        on_partial=partials_seen.append,
        on_release=lambda r: r.Reset(),
    )
    sess.feed(b"\x01\x00" * 400)
    sess.feed(b"\x01\x00" * 400)
    sess.feed(b"\x01\x00" * 400)
    assert "open" in partials_seen
    assert "open youtube" in partials_seen
    final = sess.finalize()
    assert final.success is True
    assert final.text.lower() == "open youtube"
    assert rec.resets == 1

    # 2. Verify live partial transcript wiring through AppController -> EventManager -> MainWindow UI
    ctrl = AppController(settings=settings, db_manager=DatabaseManager(settings.db_path), event_manager=EventManager())
    win = MainWindow(ctrl)
    ctrl.initialize()
    try:
        ctrl.voice_controller.partial_text_ready.emit("open youtube")
        app.processEvents()
        assert win.dashboard_command.input_field.text() == "open youtube"
        ctrl.stop_voice_and_ai()
        app.processEvents()
        assert win.dashboard_command.input_field.text() == ""

        # 3. Verify incremental sentence-by-sentence streaming TTS triggers on sentence 1 before full finish
        begun: list[bool] = []
        pushed: list[str] = []
        ended: list[bool] = []
        ctrl.voice_controller.supports_streaming_tts = lambda: True  # type: ignore[method-assign]
        ctrl.voice_controller.begin_streaming_speech = lambda: (begun.append(True) or True)  # type: ignore[method-assign]
        ctrl.voice_controller.push_streaming_speech = lambda s: (pushed.append(s) or True)  # type: ignore[method-assign]
        ctrl.voice_controller.end_streaming_speech = lambda: ended.append(True)  # type: ignore[method-assign]

        ctrl._active_ai_epoch = ctrl._conversation_epoch
        ctrl._on_ai_stream_started("stream-tts-1")
        ctrl._on_ai_stream_chunk("stream-tts-1", "First sentence is ready right now. ")
        assert begun == [True]
        assert pushed == ["First sentence is ready right now."]
        assert ended == []

        ctrl._on_ai_stream_chunk("stream-tts-1", "Second sentence finishes")
        ctrl._on_ai_stream_finished("stream-tts-1", "First sentence is ready right now. Second sentence finishes", "gemini")
        assert pushed == ["First sentence is ready right now.", "Second sentence finishes"]
        assert ended == [True]
    finally:
        win.close()
        ctrl.shutdown()


def test_voice_accuracy_silence_persistence_and_exit_phrases(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    from services.audio_manager import compute_pcm16_rms_level, normalize_speech_pcm16
    from services.speech_to_text import is_voice_exit_command

    # 1. Real Vosk phonetic improvements & exit phrase detection
    assert correct_domain_entities("open you to please", avg_confidence=0.88).corrected_text == "open YouTube please"
    assert correct_domain_entities("good bye albeit", avg_confidence=0.88).corrected_text == "Goodbye ORBIT"
    assert is_voice_exit_command("Goodbye ORBIT") == (True, "goodbye")
    assert is_voice_exit_command("Stop Listening") == (True, "stop")
    assert is_voice_exit_command("Open YouTube")[0] is False

    # 2. Quiet speech gain normalization boosts signal clarity cleanly without clipping
    quiet_pcm = b"\x58\x02" * 400  # ~600 amplitude (quiet laptop mic)
    boosted_pcm, next_gain = normalize_speech_pcm16(quiet_pcm, gain_state=1.0)
    assert next_gain > 1.2
    assert compute_pcm16_rms_level(boosted_pcm) > compute_pcm16_rms_level(quiet_pcm)

    # 3. Continuous mode stays alive across quiet silence timeouts until explicit Goodbye/Stop Listening
    settings = load_settings(data_dir=tmp_path)
    settings.voice_input_enabled = True
    settings.voice_output_enabled = False
    audio = _ToggleAudioManager()
    stt = _StubSTT(settings.models_dir, next_text="what time is it")
    wake_svc = _StubWakeWordService(audio, stt)
    vc = VoiceController(settings, audio_manager=audio, stt_service=stt, wake_word_service=wake_svc)
    vc._voice_mode = True
    resumed: list[bool] = []
    vc._resume_voice_mode_listening = lambda: resumed.append(True)  # type: ignore[method-assign]
    vc._on_capture_finished(None, False, True)
    app.processEvents()
    time.sleep(0.09)
    app.processEvents()
    assert vc.voice_mode_enabled is True
    assert resumed == [True]
    vc.shutdown()



