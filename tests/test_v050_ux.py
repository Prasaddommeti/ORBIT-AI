"""Tests for ORBIT AI v0.5.0 UX upgrade: onboarding, Gemini setup, categorized settings, startup, offline mode, and updates."""

from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
from typing import Any
from urllib.error import HTTPError

from PySide6.QtWidgets import QApplication, QLineEdit

import main as orbit_main
from config.settings import AppSettings
from core.app_controller import AppController
from core.event_manager import EventManager
from database.db_manager import DatabaseManager
from services.quick_actions_service import StartupPreferenceService
from services.security_service import CredentialStoreInterface
from services.update_service import (
    UpdateCheckResult,
    check_for_updates,
    download_and_verify_installer,
    is_allowed_download_url,
    is_newer_version,
    parse_version,
    verify_file_sha256,
)
from ui.components.onboarding_wizard import OnboardingWizardDialog
from ui.components.settings_page import SETTINGS_CATEGORIES

REPO_ROOT = Path(__file__).resolve().parent.parent
ASSETS_DIR = REPO_ROOT / "assets"


class _MemStore(CredentialStoreInterface):
    def __init__(self, initial: dict[str, str] | None = None) -> None:
        self._data: dict[str, str] = dict(initial or {})

    def get_secret(self, reference: str) -> str | None:
        return self._data.get(reference)

    def set_secret(self, reference: str, value: str) -> None:
        self._data[reference] = value

    def delete_secret(self, reference: str) -> None:
        self._data.pop(reference, None)


class _StubStartup(StartupPreferenceService):
    def __init__(self) -> None:
        self.calls: list[bool] = []

    def set_enabled(self, enabled: bool, launch_command: str | None = None) -> bool:
        self.calls.append(enabled)
        return True


class _FakeResp(io.BytesIO):
    def __init__(self, payload: bytes, headers: dict[str, str] | None = None) -> None:
        super().__init__(payload)
        self.headers = headers or {"Content-Length": str(len(payload))}

    def __enter__(self) -> "_FakeResp":
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()


def test_onboarding_wizard_navigation_key_validation_and_skip(
    qapp: QApplication,
    isolated_settings: AppSettings,
) -> None:
    store = _MemStore()
    startup = _StubStartup()
    db = DatabaseManager(isolated_settings.db_path)
    ctrl = AppController(
        settings=isolated_settings,
        db_manager=db,
        event_manager=EventManager(),
        credential_store=store,
        startup_service=startup,
    )
    ctrl.initialize()
    try:
        assert ctrl.settings.onboarding_completed is False
        # Valid key flow with mocked tester (no live network)
        dlg = OnboardingWizardDialog(
            assets_dir=ASSETS_DIR,
            controller=ctrl,
            key_tester=lambda k: (True, "Mock Gemini OK") if k.startswith("AIzaValid") else (False, "Invalid key"),
        )
        assert dlg.stack.currentIndex() == 0
        dlg.next_btn.click()
        assert dlg.stack.currentIndex() == 1

        # Show/Hide toggle works
        assert dlg.api_key_input.echoMode() == QLineEdit.EchoMode.Password
        dlg.toggle_key_btn.setChecked(True)
        assert dlg.api_key_input.echoMode() == QLineEdit.EchoMode.Normal
        dlg.toggle_key_btn.setChecked(False)
        assert dlg.api_key_input.echoMode() == QLineEdit.EchoMode.Password

        # Validate + save valid key strictly in credential store (never plaintext DB)
        dlg._on_key_test_finished(True, "Mock Gemini OK", "AIzaValidTestKey123456")  # noqa: SLF001
        assert store.get_secret("gemini_api_key") == "AIzaValidTestKey123456"
        assert ctrl.settings.ai_provider.provider_name == "gemini"
        assert ctrl.settings.offline_mode_only is False
        assert "AIzaValidTestKey123456" not in str(db.get_all_settings())

        # Back/Next and Finish persists onboarding_completed + startup prefs
        dlg.back_btn.click()
        assert dlg.stack.currentIndex() == 0
        dlg.next_btn.click()
        dlg.next_btn.click()
        assert dlg.stack.currentIndex() == 2
        dlg.startup_checkbox.setChecked(True)
        dlg.start_tray_checkbox.setChecked(True)
        dlg.next_btn.click()
        assert dlg.stack.currentIndex() == 3
        dlg.next_btn.click()

        assert ctrl.settings.onboarding_completed is True
        assert ctrl.settings.launch_on_startup is True
        assert ctrl.settings.start_minimized_to_tray is True
        assert startup.calls == [True]

        # Skip flow also sets onboarding_completed=True and Offline Mode works
        ctrl.update_settings({"onboarding_completed": False})
        dlg2 = OnboardingWizardDialog(assets_dir=ASSETS_DIR, controller=ctrl, key_tester=lambda _k: (False, "no"))
        dlg2.next_btn.click()
        dlg2.offline_mode_btn.click()
        assert ctrl.settings.offline_mode_only is True
        dlg2.skip_btn.click()
        assert ctrl.settings.onboarding_completed is True
    finally:
        ctrl.shutdown()


def test_categorized_settings_and_restore_defaults_preserves_secrets(
    qapp: QApplication,
    isolated_settings: AppSettings,
) -> None:
    store = _MemStore({"gemini_api_key": "AIzaKeepSafe1234567890"})
    startup = _StubStartup()
    db = DatabaseManager(isolated_settings.db_path)
    ctrl = AppController(
        settings=isolated_settings,
        db_manager=db,
        event_manager=EventManager(),
        credential_store=store,
        startup_service=startup,
    )
    ctrl.initialize()
    from ui.main_window import MainWindow

    win = MainWindow(ctrl)
    try:
        sp = win.settings_page
        assert sp.category_list.count() == len(SETTINGS_CATEGORIES) == 9
        for key, _label in SETTINGS_CATEGORIES:
            sp.select_category(key)
            qapp.processEvents()
            assert sp.category_stack.currentIndex() == sp._category_indices[key]  # noqa: SLF001

        # API key Show/Hide buttons exist and toggle echo mode
        sp.gemini_show_btn.setChecked(True)
        assert sp.gemini_key_edit.echoMode() == QLineEdit.EchoMode.Normal
        sp.gemini_show_btn.setChecked(False)
        assert sp.gemini_key_edit.echoMode() == QLineEdit.EchoMode.Password

        # Modify preferences + add memory + message, then restore defaults
        ctrl.update_settings(
            {
                "theme": "midnight_cyan",
                "speech_rate": 1.6,
                "launch_on_startup": True,
                "start_minimized_to_tray": True,
                "offline_mode_only": True,
            }
        )
        ctrl.add_user_memory("Prefer concise answers", category="preference")
        db.add_conversation_message(ctrl.session_id, "user", "Keep my chat")

        ctrl.restore_default_settings()
        assert ctrl.settings.theme == "orbit_obsidian"
        assert ctrl.settings.speech_rate == 1.15
        assert ctrl.settings.launch_on_startup is False
        assert ctrl.settings.start_minimized_to_tray is False
        assert ctrl.settings.offline_mode_only is False
        assert ctrl.settings.onboarding_completed is True
        # Secrets, memories, and chats preserved!
        assert store.get_secret("gemini_api_key") == "AIzaKeepSafe1234567890"
        assert len(ctrl.list_memories()) == 1
        assert len(db.get_conversation_history(session_id=ctrl.session_id)) == 1
    finally:
        win.close()
        ctrl.shutdown()


def test_offline_mode_skips_gemini_live(qapp: QApplication, isolated_settings: AppSettings) -> None:
    calls = {"live_started": 0, "classic_mode": 0}

    class _DummyAttr:
        def connect(self, *_a: Any, **_k: Any) -> None:
            return None

        def __call__(self, *_a: Any, **_k: Any) -> None:
            return None

    class _FakeLive:
        is_available = True
        is_active = False
        is_speaking = False

        def __getattr__(self, _name: str) -> Any:
            return _DummyAttr()

        def start_session(self, **_kwargs: Any) -> bool:
            calls["live_started"] += 1
            return True

        def stop_session(self, _reason: str = "") -> None:
            return None

    db = DatabaseManager(isolated_settings.db_path)
    ctrl = AppController(
        settings=isolated_settings,
        db_manager=db,
        event_manager=EventManager(),
        credential_store=_MemStore({"gemini_api_key": "fake-key"}),
        gemini_live=_FakeLive(),  # type: ignore[arg-type]
        connectivity_checker=lambda: (_ for _ in ()).throw(AssertionError("Should not probe network in offline mode")),
    )
    ctrl.initialize()
    try:
        ctrl.update_settings({"offline_mode_only": True, "voice_engine_mode": "gemini_live"})
        ctrl.voice_controller.set_voice_mode = lambda enabled: calls.__setitem__("classic_mode", calls["classic_mode"] + (1 if enabled else 0))  # type: ignore[method-assign]
        ctrl.set_voice_mode(True)
        assert calls["live_started"] == 0
        assert calls["classic_mode"] == 1
    finally:
        ctrl.shutdown()


def test_update_service_semver_check_and_sha256_verification(tmp_path: Path) -> None:
    assert parse_version("v0.5.0") == (0, 5, 0)
    assert is_newer_version("v0.5.0", "0.4.1") is True
    assert is_newer_version("v0.4.1", "0.4.1") is False
    assert is_newer_version("v0.4.0", "0.4.1") is False

    assert is_allowed_download_url("https://github.com/Prasaddommeti/ORBIT-AI/releases/download/v0.5.0/setup.exe") is True
    assert is_allowed_download_url("http://github.com/Prasaddommeti/ORBIT-AI/releases/download/v0.5.0/setup.exe") is False
    assert is_allowed_download_url("https://evil.example.com/setup.exe") is False

    payload_bytes = b"MZ-FAKE-ORBIT-INSTALLER-BYTES"
    good_sha = hashlib.sha256(payload_bytes).hexdigest().upper()

    release_json = {
        "tag_name": "v0.6.0",
        "name": "ORBIT AI v0.6.0",
        "body": "Bug fixes and improvements.",
        "html_url": "https://github.com/Prasaddommeti/ORBIT-AI/releases/tag/v0.6.0",
        "draft": False,
        "prerelease": False,
        "assets": [
            {
                "name": "ORBIT-AI-Setup-0.6.0-win64.exe",
                "browser_download_url": "https://github.com/Prasaddommeti/ORBIT-AI/releases/download/v0.6.0/ORBIT-AI-Setup-0.6.0-win64.exe",
                "size": len(payload_bytes),
                "digest": f"sha256:{good_sha.lower()}",
            }
        ],
    }

    res = check_for_updates(
        "0.5.0",
        opener=lambda _req, timeout=8.0: _FakeResp(json.dumps(release_json).encode("utf-8")),
    )
    assert res.ok is True
    assert res.update_available is True
    assert res.latest_version == "0.6.0"
    assert res.expected_sha256 == good_sha

    # Refuse download without SHA-256
    no_sha_res = UpdateCheckResult(
        ok=True,
        current_version="0.5.0",
        latest_version="0.6.0",
        update_available=True,
        asset_name="ORBIT-AI-Setup-0.6.0-win64.exe",
        asset_url="https://github.com/Prasaddommeti/ORBIT-AI/releases/download/v0.6.0/ORBIT-AI-Setup-0.6.0-win64.exe",
        expected_sha256="",
    )
    ok_n, path_n, msg_n = download_and_verify_installer(no_sha_res, tmp_path / "dl1")
    assert ok_n is False and path_n is None and "SHA-256" in msg_n

    # Bad SHA-256 deletes file
    bad_res = UpdateCheckResult(
        ok=True,
        current_version="0.5.0",
        latest_version="0.6.0",
        update_available=True,
        asset_name="ORBIT-AI-Setup-0.6.0-win64.exe",
        asset_url="https://github.com/Prasaddommeti/ORBIT-AI/releases/download/v0.6.0/ORBIT-AI-Setup-0.6.0-win64.exe",
        expected_sha256="0" * 64,
    )
    ok_b, path_b, msg_b = download_and_verify_installer(
        bad_res,
        tmp_path / "dl2",
        opener=lambda _req, timeout=60: _FakeResp(payload_bytes),
    )
    assert ok_b is False and path_b is None and "deleted" in msg_b.lower()
    assert not (tmp_path / "dl2" / "ORBIT-AI-Setup-0.6.0-win64.exe").exists()

    # Valid SHA-256 succeeds cleanly
    ok_g, path_g, _msg_g = download_and_verify_installer(
        res,
        tmp_path / "dl3",
        opener=lambda _req, timeout=60: _FakeResp(payload_bytes),
    )
    assert ok_g is True and path_g is not None and path_g.exists()
    verified, actual = verify_file_sha256(path_g, good_sha)
    assert verified is True and actual == good_sha

    # Offline / HTTP 404 handled gracefully
    res_404 = check_for_updates(
        "0.5.0",
        opener=lambda _req, timeout=8.0: (_ for _ in ()).throw(HTTPError("u", 404, "Not Found", {}, None)),  # type: ignore[arg-type]
    )
    assert res_404.ok is True and res_404.update_available is False

    res_err = check_for_updates(
        "0.5.0",
        opener=lambda _req, timeout=8.0: (_ for _ in ()).throw(OSError("offline")),
    )
    assert res_err.ok is False and "offline" in res_err.error_message.lower()


def test_startup_command_uses_gui_safe_launch() -> None:
    cmd = StartupPreferenceService.build_launch_command()
    assert "--startup" in cmd
    assert "cmd.exe" not in cmd.lower()
    assert "powershell" not in cmd.lower()
