"""Comprehensive verification tests for ORBIT AI v0.5.1 fixes."""

from __future__ import annotations

import io
import uuid
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTextToSpeech import QTextToSpeech
from PySide6.QtWidgets import QApplication

from config.settings import AppSettings, load_settings
from core.app_controller import AppController
from core.event_manager import EventManager
from database.db_manager import DatabaseManager
from services.ai_provider import AIAuthenticationError, AIModelUnavailableError, AIRateLimitError
from services.audio_manager import AudioDeviceError, AudioDeviceInfo, AudioManager
from services.gemini_provider import GeminiProvider
from services.neural_tts_provider import rate_multiplier_to_edge_str
from services.security_service import WindowsCredentialStore
from services.speech_to_text import SpeechToTextService
from services.text_to_speech import TextToSpeechService, build_sapi_xml
from services.update_service import (
    UpdateCheckResult,
    is_newer_version,
    make_remind_later_timestamp,
    should_notify_update,
)
from services.voice_controller import VoiceController
from ui.components.onboarding_wizard import OnboardingWizardDialog
from ui.components.settings_page import SettingsPageWidget
from ui.components.update_dialog import UpdateAvailableDialog
from ui.main_window import MainWindow


class _MemoryCredentialStore:
    def __init__(self) -> None:
        self._data: dict[str, str] = {}

    def get_secret(self, reference: str) -> str | None:
        return self._data.get(reference)

    def set_secret(self, reference: str, value: str) -> None:
        self._data[reference] = value.strip()

    def delete_secret(self, reference: str) -> None:
        self._data.pop(reference, None)


class _DummyTTSBackend:
    def __init__(self) -> None:
        from PySide6.QtCore import QObject, Signal

        class _Emitter(QObject):
            stateChanged = Signal(object)

        self._em = _Emitter()
        self.stateChanged = self._em.stateChanged
        self._state = QTextToSpeech.State.Ready
        self.spoken: list[str] = []
        self.stopped = 0

    def say(self, text: str) -> None:
        self.spoken.append(text)
        self._state = QTextToSpeech.State.Speaking
        self._em.stateChanged.emit(self._state)

    def stop(self) -> None:
        self.stopped += 1
        self._state = QTextToSpeech.State.Ready
        self._em.stateChanged.emit(self._state)

    def state(self) -> QTextToSpeech.State:
        return self._state

    def setRate(self, _r: float) -> None:
        return None

    def setVolume(self, _v: float) -> None:
        return None

    def availableVoices(self) -> list[Any]:
        return []


@pytest.fixture(scope="module")
def qapp() -> QApplication:
    return QApplication.instance() or QApplication([])  # type: ignore[return-value]


@pytest.fixture()
def isolated_settings(tmp_path: Path) -> AppSettings:
    return load_settings(data_dir=tmp_path / "orbit_v051", create_dirs=True)


def test_onboarding_default_key_tester_unpacks_two_tuple(
    qapp: QApplication,
    isolated_settings: AppSettings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Regression test: onboarding MUST unpack GeminiProvider.test_connection() 2-tuple."""
    store = _MemoryCredentialStore()
    db = DatabaseManager(isolated_settings.db_path)
    ctrl = AppController(
        settings=isolated_settings,
        db_manager=db,
        event_manager=EventManager(),
        credential_store=store,
    )
    ctrl.initialize()

    def _fake_test(self: GeminiProvider, model: str) -> tuple[bool, str]:
        self.last_verified_model = "gemini-2.5-flash"
        return True, f"Connected via fallback model (requested {model})."

    monkeypatch.setattr(GeminiProvider, "test_connection", _fake_test)

    assets_dir = Path(__file__).resolve().parent.parent / "assets"
    dlg = OnboardingWizardDialog(assets_dir=assets_dir, controller=ctrl)
    try:
        ok, msg = dlg._default_key_tester("AIzaTestKey1234567890")
        assert ok is True
        assert "Connected via fallback" in msg
        assert dlg._verified_model == "gemini-2.5-flash"
        dlg._on_key_test_finished(ok, msg, "AIzaTestKey1234567890")
        assert store.get_secret("gemini_api_key") == "AIzaTestKey1234567890"
        assert ctrl.settings.ai_provider.provider_name == "gemini"
        assert ctrl.settings.ai_provider.gemini_model == "gemini-2.5-flash"
    finally:
        dlg.close()
        ctrl.shutdown()


def test_gemini_test_connection_model_fallback_and_errors() -> None:
    """Verify fallback model discovery when default model is unavailable and clear auth errors."""
    store = _MemoryCredentialStore()
    store.set_secret("gemini_api_key", "AIzaFakeKey123456789012345")

    called_models: list[str] = []

    class _FakeModels:
        def list(self) -> list[Any]:
            return [SimpleNamespace(name="models/gemini-2.5-flash"), SimpleNamespace(name="models/gemini-2.0-flash")]

        def generate_content(self, model: str, **_kwargs: Any) -> Any:
            called_models.append(model)
            return SimpleNamespace(text="OK")

    provider = GeminiProvider(
        credential_store=store,
        client_factory=lambda _k: SimpleNamespace(models=_FakeModels()),
    )
    ok, msg = provider.test_connection("gemini-3.5-flash-lite")
    assert ok is True
    assert provider.last_verified_model == "gemini-2.5-flash"
    assert called_models == ["gemini-2.5-flash"]
    assert "gemini-2.5-flash" in msg

    # Verify error classification messages
    auth_err = provider._map_exception(RuntimeError("API_KEY_INVALID: bad key"), "gemini-2.5-flash")
    assert isinstance(auth_err, AIAuthenticationError)
    assert "aistudio.google.com/app/apikey" in str(auth_err)

    exp_err = provider._map_exception(RuntimeError("API key expired. Please renew the API key."), "gemini-2.5-flash")
    assert isinstance(exp_err, AIAuthenticationError)
    assert "expired" in str(exp_err).lower()

    # Fallback on 404 from generate_content when list returned two models
    tried: list[str] = []

    class _Fake404ThenOK:
        def list(self) -> list[Any]:
            return [SimpleNamespace(name="models/gemini-3.5-flash-lite"), SimpleNamespace(name="models/gemini-2.5-flash")]

        def generate_content(self, model: str, **_kwargs: Any) -> Any:
            tried.append(model)
            if model == "gemini-3.5-flash-lite":
                raise AIModelUnavailableError("404 not found")
            return SimpleNamespace(text="OK")

    provider404 = GeminiProvider(
        credential_store=store,
        client_factory=lambda _k: SimpleNamespace(models=_Fake404ThenOK()),
    )
    ok2, msg2 = provider404.test_connection("gemini-3.5-flash-lite")
    assert ok2 is True
    assert tried == ["gemini-3.5-flash-lite", "gemini-2.5-flash"]
    assert provider404.last_verified_model == "gemini-2.5-flash"
    assert "gemini-2.5-flash" in msg2

    # Missing key returns clear auth error without raising
    empty_provider = GeminiProvider(credential_store=_MemoryCredentialStore())
    ok3, msg3 = empty_provider.test_connection("gemini-2.5-flash")
    assert ok3 is False
    assert "no gemini api key" in msg3.lower()


def test_windows_credential_store_isolated_roundtrip() -> None:
    """Verify per-user Windows Credential Manager write/read/delete using an isolated namespace."""
    ns = f"ORBIT-AI-TEST-{uuid.uuid4().hex[:10]}"
    store = WindowsCredentialStore(namespace=ns)
    ref = "test_gemini_key"
    try:
        assert store.get_secret(ref) is None
        store.set_secret(ref, "  AIzaIsolatedRoundTripTest000  ")
        assert store.get_secret(ref) == "AIzaIsolatedRoundTripTest000"
        store.delete_secret(ref)
        assert store.get_secret(ref) is None
    finally:
        store.delete_secret(ref)


def test_settings_unsaved_key_warns_before_testing(qapp: QApplication, isolated_settings: AppSettings) -> None:
    sp = SettingsPageWidget(isolated_settings.to_public_dict())
    emitted: list[bool] = []
    sp.test_ai_connection_requested.connect(lambda: emitted.append(True))
    sp.gemini_key_edit.setText("AIzaUnsavedKey123")
    sp._on_test_ai_clicked()
    assert emitted == []
    assert "unsaved" in sp.ai_connection_status.text().lower()
    sp.close()


def test_voice_missing_model_and_diagnostics(
    qapp: QApplication,
    isolated_settings: AppSettings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fresh install without Vosk model warns clearly instead of failing after recording."""
    isolated_settings.stt_provider = "offline_vosk"
    isolated_settings.voice_input_enabled = True
    audio = AudioManager()
    monkeypatch.setattr(
        audio,
        "list_input_devices",
        lambda refresh=False: [AudioDeviceInfo(0, "Test USB Mic", 1, 16000.0, True)],
    )
    stt = SpeechToTextService(isolated_settings.models_dir)
    monkeypatch.setattr(stt, "find_offline_model_dir", lambda language="en-IN": None)
    tts = TextToSpeechService(backend=_DummyTTSBackend())
    vc = VoiceController(isolated_settings, audio_manager=audio, stt_service=stt, tts_service=tts)
    try:
        notices: list[tuple[str, str]] = []
        vc.notification_requested.connect(lambda lvl, msg: notices.append((lvl, msg)))
        assert vc.start_listening() is False
        assert any("offline vosk" in msg.lower() for _, msg in notices)

        # Stale saved mic device falls back to available default
        isolated_settings.microphone_device_id = "NonExistent Old PC Mic"
        diag = vc.diagnose_voice_system()
        assert diag["selected_microphone"] == "Test USB Mic"
        assert diag["offline_model_available"] is False
        assert diag["offline_ready"] is False

        report = vc.format_voice_diagnostics()
        assert "Test USB Mic" in report
        assert "Download Offline Model" in report
        assert str(Path.home()) not in report
    finally:
        vc.shutdown()


def test_offline_vosk_download_blocks_zip_slip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify Vosk model extractor blocks unsafe path traversal entries."""
    stt = SpeechToTextService(tmp_path / "models")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("../../evil.txt", "boom")
    raw_zip = buf.getvalue()

    class _FakeResp:
        headers = {"Content-Length": str(len(raw_zip))}

        def __init__(self) -> None:
            self._stream = io.BytesIO(raw_zip)

        def read(self, n: int = -1) -> bytes:
            return self._stream.read(n)

        def __enter__(self) -> "_FakeResp":
            return self

        def __exit__(self, *_a: Any) -> bool:
            return False

    monkeypatch.setattr("services.speech_to_text.urllib.request.urlopen", lambda *_a, **_k: _FakeResp())
    with pytest.raises(RuntimeError, match="unsafe archive path"):
        stt.download_default_offline_model()
    assert not (tmp_path / "evil.txt").exists()


def test_tts_default_speed_115_and_migration(qapp: QApplication, isolated_settings: AppSettings) -> None:
    """Verify default speaking speed is 1.15x, pauses reduced, and 0.93 migrates once."""
    assert isolated_settings.speech_rate == 1.15
    assert rate_multiplier_to_edge_str(1.15) == "+15%"
    xml = build_sapi_xml("Hello world. Ready now.")
    assert '<silence msec="110"/>' in xml

    backend = _DummyTTSBackend()
    tts = TextToSpeechService(backend=backend)
    assert tts._rate_multiplier == 1.15

    # One-time migration bumps legacy default 0.93 -> 1.15
    db = DatabaseManager(isolated_settings.db_path)
    db.initialize()
    db.set_setting("speech_rate", "0.93")
    ctrl = AppController(settings=isolated_settings, db_manager=db, event_manager=EventManager(), credential_store=_MemoryCredentialStore())
    ctrl.initialize()
    try:
        assert ctrl.settings.speech_rate == 1.15
        assert db.get_setting("speech_rate") == "1.15"
    finally:
        ctrl.shutdown()

    # Custom user speed (e.g. 1.40) must NOT be overwritten by migration
    isolated_settings2 = load_settings(data_dir=isolated_settings.data_dir.parent / "custom_rate", create_dirs=True)
    db2 = DatabaseManager(isolated_settings2.db_path)
    db2.initialize()
    db2.set_setting("speech_rate", "1.40")
    ctrl2 = AppController(settings=isolated_settings2, db_manager=db2, event_manager=EventManager(), credential_store=_MemoryCredentialStore())
    ctrl2.initialize()
    try:
        assert ctrl2.settings.speech_rate == 1.40
    finally:
        ctrl2.shutdown()


def test_auto_update_notification_and_snooze(qapp: QApplication, isolated_settings: AppSettings) -> None:
    """Verify v0.5.0 -> v0.5.1 detection, Remind Me Later snooze, and offline auto-check suppression."""
    assert is_newer_version("v0.5.1", "0.5.0") is True
    assert is_newer_version("v0.5.0", "0.5.0") is False

    upd = UpdateCheckResult(
        ok=True,
        current_version="0.5.0",
        latest_version="0.5.1",
        update_available=True,
        release_name="ORBIT AI v0.5.1",
        release_notes="- Faster 1.15x voice\n- Gemini onboarding fix",
        release_url="https://github.com/Prasaddommeti/ORBIT-AI/releases/tag/v0.5.1",
        asset_name="ORBIT-AI-Setup-0.5.1-win64.exe",
        asset_url="https://github.com/Prasaddommeti/ORBIT-AI/releases/download/v0.5.1/ORBIT-AI-Setup-0.5.1-win64.exe",
        asset_size=97_000_000,
        expected_sha256="A" * 64,
    )
    assert should_notify_update(upd) is True
    assert should_notify_update(upd, skipped_version="0.5.1") is False

    now = datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc)
    future_ts = make_remind_later_timestamp(24, now=now)
    assert should_notify_update(upd, remind_after=future_ts, now=now) is False
    assert should_notify_update(upd, remind_after=future_ts, now=now + timedelta(hours=25)) is True

    dlg = UpdateAvailableDialog(upd)
    assert dlg.download_btn.isEnabled() is True
    dlg._on_remind_later()
    assert dlg.user_action == UpdateAvailableDialog.ACTION_REMIND_LATER
    dlg.close()

    # MainWindow skips background auto-update checks when offline_mode_only=True or auto_check_updates=False
    db = DatabaseManager(isolated_settings.db_path)
    ctrl = AppController(settings=isolated_settings, db_manager=db, event_manager=EventManager(), credential_store=_MemoryCredentialStore())
    ctrl.initialize()
    win = MainWindow(ctrl)
    try:
        started: list[bool] = []
        win._start_update_check_thread = lambda: started.append(True)  # type: ignore[method-assign]
        ctrl.settings.offline_mode_only = True
        win._maybe_run_auto_update_check()
        assert started == []
        ctrl.settings.offline_mode_only = False
        ctrl.settings.auto_check_updates = False
        win._maybe_run_auto_update_check()
        assert started == []
        ctrl.settings.auto_check_updates = True
        win._maybe_run_auto_update_check()
        assert started == [True]
    finally:
        win.close()
        ctrl.shutdown()


def test_offline_command_and_tts_stop_interruption_echo_guard(
    qapp: QApplication,
    isolated_settings: AppSettings,
) -> None:
    """Offline local commands work without Gemini key; Stop halts TTS; mic blocked while speaking."""
    isolated_settings.offline_mode_only = True
    isolated_settings.voice_barge_in_enabled = False
    isolated_settings.voice_output_enabled = True
    backend = _DummyTTSBackend()
    tts = TextToSpeechService(backend=backend)
    vc = VoiceController(
        settings=isolated_settings,
        audio_manager=AudioManager(),
        stt_service=SpeechToTextService(isolated_settings.models_dir),
        tts_service=tts,
    )
    db = DatabaseManager(isolated_settings.db_path)
    ctrl = AppController(
        settings=isolated_settings,
        db_manager=db,
        event_manager=EventManager(),
        credential_store=_MemoryCredentialStore(),
        voice_controller=vc,
    )
    ctrl.initialize()
    try:
        # Offline local command works with zero Gemini API key
        ctrl.submit_command("What time is it?", source="text")
        qapp.processEvents()
        hist = db.get_conversation_history(session_id=ctrl.session_id)
        assert len(hist) >= 2
        assert any(str(m.get("role", "")).lower() in {"assistant", "orbit", "system"} for m in hist) or len(backend.spoken) >= 1
        assert len(backend.spoken) >= 1

        # While speaking, start_listening is blocked (echo prevention)
        assert vc.speak_response("Testing immediate stop interruption.") is True
        qapp.processEvents()
        assert vc.is_speaking is True
        assert vc.start_listening() is False

        # Stop immediately interrupts playback
        vc.stop_speaking()
        qapp.processEvents()
        assert backend.stopped >= 1
        assert vc.is_speaking is False
    finally:
        ctrl.shutdown()


def test_four_hardening_fixes(
    qapp: QApplication,
    isolated_settings: AppSettings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify onboarding _verified_model reset, sibling-prefix zip-slip block, certifi SSL, and closeEvent wait."""
    import hashlib
    from services import update_service

    # 1. Stale _verified_model is cleared between tests
    db = DatabaseManager(isolated_settings.db_path)
    ctrl = AppController(
        settings=isolated_settings,
        db_manager=db,
        event_manager=EventManager(),
        credential_store=_MemoryCredentialStore(),
    )
    ctrl.initialize()
    dlg = OnboardingWizardDialog(
        assets_dir=Path(__file__).resolve().parent.parent / "assets",
        controller=ctrl,
    )
    try:
        dlg._verified_model = "stale-model-from-prev-key"
        monkeypatch.setattr(
            GeminiProvider,
            "test_connection",
            lambda self, model: (True, "ok"),  # last_verified_model remains ""
        )
        ok, _ = dlg._default_key_tester("AIzaSecondKey1234567890")
        assert ok is True
        assert dlg._verified_model == ""
    finally:
        dlg.close()

    # 2. Sibling-prefix traversal (models_evil) blocked by Path.is_relative_to()
    models_dir = tmp_path / "models"
    stt = SpeechToTextService(models_dir)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("../models_evil/payload.txt", "evil")
    raw_zip = buf.getvalue()

    class _FakeZipResp:
        headers = {"Content-Length": str(len(raw_zip))}

        def __init__(self) -> None:
            self._s = io.BytesIO(raw_zip)

        def read(self, n: int = -1) -> bytes:
            return self._s.read(n)

        def __enter__(self) -> "_FakeZipResp":
            return self

        def __exit__(self, *_a: Any) -> bool:
            return False

    monkeypatch.setattr("services.speech_to_text.urllib.request.urlopen", lambda *_a, **_k: _FakeZipResp())
    with pytest.raises(RuntimeError, match="unsafe archive path"):
        stt.download_default_offline_model()
    assert not (tmp_path / "models_evil" / "payload.txt").exists()

    # 3. certifi SSL context passed to urllib.request.urlopen during update check & download
    seen_contexts: list[Any] = []
    payload = b"ORBIT-INSTALLER-TEST"
    sha_hex = hashlib.sha256(payload).hexdigest().upper()

    class _FakeUrlResp:
        headers = {"Content-Length": str(len(payload))}

        def __init__(self, data: bytes) -> None:
            self._s = io.BytesIO(data)

        def read(self, n: int = -1) -> bytes:
            return self._s.read(n)

        def __enter__(self) -> "_FakeUrlResp":
            return self

        def __exit__(self, *_a: Any) -> bool:
            return False

    def _capture_urlopen(req: Any, timeout: float = 0, context: Any = None) -> _FakeUrlResp:
        seen_contexts.append(context)
        if "api.github.com" in req.full_url:
            return _FakeUrlResp(b'{"tag_name":"v0.5.1","assets":[],"body":""}')
        return _FakeUrlResp(payload)

    monkeypatch.setattr("services.update_service.urllib.request.urlopen", _capture_urlopen)
    update_service.check_for_updates("0.5.0")
    upd = UpdateCheckResult(
        ok=True,
        current_version="0.5.0",
        latest_version="0.5.1",
        update_available=True,
        asset_name="ORBIT-AI-Setup-0.5.1-win64.exe",
        asset_url="https://github.com/Prasaddommeti/ORBIT-AI/releases/download/v0.5.1/ORBIT-AI-Setup-0.5.1-win64.exe",
        asset_size=len(payload),
        expected_sha256=sha_hex,
    )
    ok_dl, path_dl, _ = update_service.download_and_verify_installer(upd, tmp_path / "upd")
    assert ok_dl is True and path_dl is not None and path_dl.is_file()
    assert len(seen_contexts) == 2
    assert all(ctx is not None for ctx in seen_contexts)

    # 4. MainWindow.closeEvent safely stops/waits on active _update_download_thread
    win = MainWindow(ctrl)
    events: list[str] = []

    class _FakeDownloadThread:
        def isRunning(self) -> bool:  # noqa: N802
            return True

        def requestInterruption(self) -> None:  # noqa: N802
            events.append("interrupted")

        def wait(self, ms: int) -> bool:
            events.append(f"wait:{ms}")
            return True

    win._update_download_thread = _FakeDownloadThread()  # type: ignore[assignment]
    win.close()
    assert events == ["interrupted", "wait:1500"]
    ctrl.shutdown()


