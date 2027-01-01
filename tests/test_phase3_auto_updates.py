"""Phase 3 tests for Chrome-like automatic updates, redirect hardening, approval gate, and rollback."""

from __future__ import annotations

import hashlib
import io
import json
import subprocess
import sys
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtWidgets import QApplication, QMessageBox

from config.settings import load_settings
from core.app_controller import AppController
from core.event_manager import EventManager
from database.db_manager import DatabaseManager
from services.security_service import CredentialStoreInterface
from services.update_service import (
    UpdateCheckResult,
    _ValidatingRedirectHandler,
    apply_portable_zip_update,
    check_manifest_for_updates,
    download_and_verify_installer,
    find_verified_staged_update,
    is_allowed_download_url,
    is_version_supported,
    parse_update_manifest,
    stage_installer_update_script,
)
from ui.main_window import MainWindow


class _MemoryCredStore(CredentialStoreInterface):
    def __init__(self, seed: dict[str, str] | None = None) -> None:
        self._data: dict[str, str] = dict(seed or {})

    def get_secret(self, reference: str) -> str | None:
        return self._data.get(reference)

    def set_secret(self, reference: str, secret: str) -> bool:
        self._data[reference] = secret
        return True

    def delete_secret(self, reference: str) -> bool:
        self._data.pop(reference, None)
        return True


def _make_zip(dest: Path, exe_bytes: bytes, version_text: str) -> tuple[Path, int, str]:
    dest.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("ORBIT-AI/ORBIT-AI.exe", exe_bytes)
        zf.writestr("ORBIT-AI/_internal/version.txt", version_text)
    raw = dest.read_bytes()
    return dest, len(raw), hashlib.sha256(raw).hexdigest().upper()


def _make_update_result(
    *,
    version: str = "0.5.3",
    current: str = "0.5.2",
    asset_name: str = "ORBIT-AI-0.5.3-win64-portable.zip",
    asset_url: str = "https://github.com/Prasaddommeti/ORBIT-AI/releases/download/v0.5.3/ORBIT-AI-0.5.3-win64-portable.zip",
    size: int = 1024,
    sha256: str = "",
    source: str = "github",
    package_type: str = "portable_zip",
) -> UpdateCheckResult:
    return UpdateCheckResult(
        ok=True,
        current_version=current,
        latest_version=version,
        update_available=True,
        release_name=f"ORBIT AI v{version}",
        release_notes=f"- Automated test release v{version}",
        release_url=f"https://github.com/Prasaddommeti/ORBIT-AI/releases/tag/v{version}",
        asset_name=asset_name,
        asset_url=asset_url,
        asset_size=size,
        expected_sha256=sha256 or ("A" * 64),
        source=source,
        package_type=package_type,
    )


def _make_window(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cred: _MemoryCredStore | None = None):
    monkeypatch.setenv("ORBIT_AI_DATA_DIR", str(tmp_path / "orbit_data"))
    settings = load_settings()
    db = DatabaseManager(settings.db_path)
    ctrl = AppController(
        settings=settings,
        db_manager=db,
        event_manager=EventManager(),
        credential_store=cred or _MemoryCredStore({"gemini_api_key": "fake-gemini-key-phase3"}),
        connectivity_checker=lambda: False,
    )
    ctrl.initialize()
    win = MainWindow(ctrl)
    # Prevent live timers from firing during unit tests
    win._startup_update_timer.stop()
    win._auto_update_timer.stop()
    return ctrl, win


def test_redirect_handler_enforces_https_and_allowlist_per_hop() -> None:
    handler = _ValidatingRedirectHandler(is_allowed_download_url, max_redirects=5)
    req = urllib.request.Request("https://github.com/Prasaddommeti/ORBIT-AI/releases/download/v0.5.3/app.zip")

    # 1. Legitimate GitHub 302 to release-assets.githubusercontent.com -> allowed
    r1 = handler.redirect_request(
        req, None, 302, "Found", {}, "https://release-assets.githubusercontent.com/abc/app.zip"
    )
    assert r1 is not None and r1.full_url.startswith("https://release-assets.githubusercontent.com/")

    # 2. Legitimate redirect to objects.githubusercontent.com -> allowed
    r2 = handler.redirect_request(
        req, None, 302, "Found", {}, "https://objects.githubusercontent.com/xyz/app.zip"
    )
    assert r2 is not None and r2.full_url.startswith("https://objects.githubusercontent.com/")

    # 3. Redirect to non-allowlisted host -> blocked
    with pytest.raises(urllib.error.URLError, match="Blocked unsafe redirect"):
        handler.redirect_request(req, None, 302, "Found", {}, "https://evil.example.com/app.zip")

    # 4. HTTPS -> HTTP downgrade -> blocked
    handler2 = _ValidatingRedirectHandler(is_allowed_download_url, max_redirects=5)
    with pytest.raises(urllib.error.URLError, match="Blocked unsafe redirect"):
        handler2.redirect_request(req, None, 302, "Found", {}, "http://github.com/app.zip")

    # 5. Redirect loop exceeding max_redirects -> blocked
    handler3 = _ValidatingRedirectHandler(is_allowed_download_url, max_redirects=2)
    handler3.redirect_request(req, None, 302, "Found", {}, "https://github.com/hop1")
    handler3.redirect_request(req, None, 302, "Found", {}, "https://github.com/hop2")
    with pytest.raises(urllib.error.URLError, match="Too many redirects"):
        handler3.redirect_request(req, None, 302, "Found", {}, "https://github.com/hop3")


def test_background_check_offline_never_interrupts_user(qapp: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctrl, win = _make_window(tmp_path, monkeypatch)
    try:
        win._is_auto_update_check = True
        offline = UpdateCheckResult(
            ok=False,
            current_version="0.5.2",
            error_message="Unable to reach update server (offline).",
        )
        win._on_update_check_finished(offline)
        assert win.update_banner.isHidden() is True
        assert win._pending_update_result is None
    finally:
        win.close()
        ctrl.shutdown()


def test_background_update_banner_notify_bg_download_and_remind_later(
    qapp: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctrl, win = _make_window(tmp_path, monkeypatch)
    try:
        assert win.update_now_btn.text() == "Update Now"
        assert win.update_remind_btn.text() == "Remind Me Later"
        assert ctrl.settings.auto_download_updates is True

        bg_started: list[tuple[str, bool]] = []
        notified: list[bool] = []
        win._start_update_download = lambda r, background=False: bg_started.append((r.latest_version, background))  # type: ignore[method-assign]
        win._notify_native_update = lambda _r, ready=False: notified.append(ready)  # type: ignore[method-assign]

        upd = _make_update_result(version="0.5.3", current="0.5.2")
        win._is_auto_update_check = True
        win._on_update_check_finished(upd)

        assert win.update_banner.isVisibleTo(win) is True
        assert "0.5.3" in win.update_banner_label.text()
        assert notified == [False]
        assert bg_started == [("0.5.3", True)]

        # Background download completion shows "ready" banner & notifies, NEVER silently installs!
        install_prompts: list[bool] = []
        win._prompt_install_verified_update = lambda *_a: install_prompts.append(True)  # type: ignore[method-assign]
        win._is_bg_update_download = True
        fake_pkg = ctrl.settings.data_dir / "updates" / upd.asset_name
        fake_pkg.parent.mkdir(parents=True, exist_ok=True)
        fake_pkg.write_bytes(b"fake")
        win._on_update_download_finished(True, fake_pkg, "Verified SHA-256.")
        assert "verified and ready" in win.update_banner_label.text().lower()
        assert notified == [False, True]
        assert install_prompts == []

        # Background download failure degrades gracefully with retry banner
        win._is_bg_update_download = True
        win._on_update_download_finished(False, None, "Connection reset.")
        assert "retry" in win.update_banner_label.text().lower()
        assert win.update_now_btn.isEnabled() is True

        # Remind Me Later hides banner and persists snooze timestamp
        win._on_banner_remind_later()
        assert win.update_banner.isHidden() is True
        assert ctrl.db_manager.get_setting("update_remind_after")
    finally:
        win.close()
        ctrl.shutdown()


def test_find_verified_staged_update_checks_size_and_sha256(tmp_path: Path) -> None:
    dl_dir = tmp_path / "updates"
    pkg, size, sha = _make_zip(dl_dir / "ORBIT-AI-0.5.3-win64-portable.zip", b"BIN-0.5.3", "0.5.3")
    upd = _make_update_result(size=size, sha256=sha)

    assert find_verified_staged_update(upd, dl_dir) == pkg
    assert find_verified_staged_update(_make_update_result(size=size + 5, sha256=sha), dl_dir) is None
    assert find_verified_staged_update(_make_update_result(size=size, sha256="B" * 64), dl_dir) is None


def test_explicit_approval_gate_and_restart_handoff(
    qapp: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cred = _MemoryCredStore({"gemini_api_key": "preserve-me-phase3"})
    ctrl, win = _make_window(tmp_path, monkeypatch, cred=cred)
    try:
        ctrl.update_settings({"theme": "midnight_cyan"})
        ctrl.db_manager.add_conversation_message("s-p3", "user", "Keep my chat")
        ctrl.db_manager.add_memory(category="fact", content="User likes fast updates")

        dl_dir = ctrl.settings.data_dir / "updates"
        pkg, size, sha = _make_zip(dl_dir / "ORBIT-AI-0.5.3-win64-portable.zip", b"BIN-0.5.3", "0.5.3")
        upd = _make_update_result(size=size, sha256=sha)
        win._pending_update_result = upd
        win._staged_update_path = pkg

        handoff_calls: list[Path] = []
        quit_calls: list[bool] = []
        monkeypatch.setattr("ui.main_window.launch_updater_handoff", lambda p: (handoff_calls.append(p), True)[1])
        win._quit_from_tray = lambda: quit_calls.append(True)  # type: ignore[method-assign]
        monkeypatch.setattr(sys, "frozen", True, raising=False)

        # 1. User clicks NO -> NEVER installs, NEVER quits, keeps staged package!
        monkeypatch.setattr(QMessageBox, "question", lambda *_a, **_kw: QMessageBox.StandardButton.No)
        win._prompt_install_verified_update(pkg, upd)
        assert handoff_calls == []
        assert quit_calls == []
        assert pkg.is_file()

        # 2. User clicks YES -> stages script with exact size + SHA-256 + restart, launches handoff, quits cleanly!
        monkeypatch.setattr(QMessageBox, "question", lambda *_a, **_kw: QMessageBox.StandardButton.Yes)
        win._prompt_install_verified_update(pkg, upd)
        assert len(handoff_calls) == 1
        assert quit_calls == [True]
        script_text = handoff_calls[0].read_text(encoding="utf-8")
        assert f"$ExpectedSize = {size}" in script_text
        assert sha in script_text
        assert "$RestartAfter = $true" in script_text

        # User data, settings, and Gemini key remain completely intact
        assert ctrl.db_manager.get_setting("theme") == "midnight_cyan"
        assert ctrl.db_manager.get_conversation_history("s-p3", limit=5)[0]["content"] == "Keep my chat"
        assert any("fast updates" in str(m["content"]) for m in ctrl.db_manager.list_memories(limit=5))
        assert cred.get_secret("gemini_api_key") == "preserve-me-phase3"
    finally:
        win.close()
        ctrl.shutdown()


@pytest.mark.skipif(sys.platform != "win32", reason="PowerShell updater test targets Windows")
def test_updater_script_aborts_on_size_mismatch_and_rolls_back_on_error(tmp_path: Path) -> None:
    inst = tmp_path / "install"
    (inst / "_internal").mkdir(parents=True)
    (inst / "ORBIT-AI.exe").write_bytes(b"OLD-0.5.2")
    (inst / "_internal" / "version.txt").write_text("0.5.2", encoding="utf-8")

    pkg, size, sha = _make_zip(tmp_path / "ORBIT-AI-0.5.3.zip", b"NEW-0.5.3", "0.5.3")
    log_file = tmp_path / "logs" / "update.log"

    # 1. Exact file size mismatch aborts BEFORE modifying install_dir
    bad_script = stage_installer_update_script(
        package_path=pkg,
        expected_sha256=sha,
        expected_size=size + 99,
        install_dir=inst,
        backup_dir=tmp_path / "bk1",
        log_file=log_file,
        wait_pid=0,
        package_type="portable_zip",
        restart_after=False,
    )
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(bad_script)],
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert proc.returncode == 1
    assert (inst / "ORBIT-AI.exe").read_bytes() == b"OLD-0.5.2"
    assert "File size mismatch" in log_file.read_text(encoding="utf-8")

    # 2. Failed apply rolls back cleanly in Python engine
    rb_res = apply_portable_zip_update(
        pkg,
        inst,
        tmp_path / "bk2",
        sha,
        previous_version="0.5.2",
        target_version="0.5.3",
        post_swap_hook=lambda _d: (_ for _ in ()).throw(RuntimeError("Simulated failure")),
    )
    assert rb_res.ok is False and rb_res.rolled_back is True
    assert (inst / "ORBIT-AI.exe").read_bytes() == b"OLD-0.5.2"


class _JsonResp:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._buf = io.BytesIO(json.dumps(payload).encode("utf-8"))
        self.headers: dict[str, str] = {}

    def read(self) -> bytes:
        return self._buf.read()

    def __enter__(self) -> "_JsonResp":
        return self

    def __exit__(self, *_a: Any) -> bool:
        return False


def test_manifest_redirect_pinning_and_github_asset_compatibility(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: list[dict[str, Any]] = []
    manifest_payload = {
        "schema_version": 1,
        "version": "0.5.3",
        "package_name": "ORBIT-AI-0.5.3-win64-portable.zip",
        "package_url": "https://github.com/Prasaddommeti/ORBIT-AI/releases/download/v0.5.3/ORBIT-AI-0.5.3-win64-portable.zip",
        "package_size": 1024,
        "package_type": "portable_zip",
        "sha256": "A" * 64,
    }

    def _fake_open_validated(req, *, timeout, validator, opener=None, max_redirects=5):
        captured.append({"url": req.full_url, "validator": validator, "max_redirects": max_redirects})
        return _JsonResp(manifest_payload)

    monkeypatch.setattr("services.update_service._open_validated_url", _fake_open_validated)

    # 1. Non-GitHub manifest URL with no explicit allowlist pins redirects to its own origin ONLY
    res = check_manifest_for_updates("0.5.2", "https://updates.example.com/orbit/manifest.json")
    assert res.ok is True
    assert res.update_available is True
    assert res.asset_url.startswith("https://github.com/")  # GitHub asset host still allowed for package!
    assert len(captured) == 1
    assert captured[0]["max_redirects"] == 5

    v = captured[0]["validator"]
    req = urllib.request.Request("https://updates.example.com/orbit/manifest.json")
    handler = _ValidatingRedirectHandler(v, max_redirects=captured[0]["max_redirects"])

    # Same manifest origin over HTTPS -> allowed
    r_same = handler.redirect_request(req, None, 302, "Found", {}, "https://updates.example.com/v2/manifest.json")
    assert r_same is not None
    # Unexpected HTTPS host -> blocked
    with pytest.raises(urllib.error.URLError, match="Blocked unsafe redirect"):
        handler.redirect_request(req, None, 302, "Found", {}, "https://evil.example.com/manifest.json")
    # Redirecting a non-GitHub manifest itself to github.com -> blocked
    with pytest.raises(urllib.error.URLError, match="Blocked unsafe redirect"):
        handler.redirect_request(req, None, 302, "Found", {}, "https://github.com/evil/manifest.json")
    # HTTPS -> HTTP downgrade -> blocked
    with pytest.raises(urllib.error.URLError, match="Blocked unsafe redirect"):
        handler.redirect_request(req, None, 302, "Found", {}, "http://updates.example.com/manifest.json")

    # 5-redirect maximum preserved (6th hop blocked)
    h_max = _ValidatingRedirectHandler(v, max_redirects=5)
    for hop in range(1, 6):
        assert h_max.redirect_request(
            req, None, 302, "Found", {}, f"https://updates.example.com/hop-{hop}.json"
        ) is not None
    with pytest.raises(urllib.error.URLError, match="Too many redirects"):
        h_max.redirect_request(req, None, 302, "Found", {}, "https://updates.example.com/hop-6.json")

    # 2. Explicit allowlist pins manifest redirects to the allowlisted hosts (no GitHub bypass)
    captured.clear()
    res_exp = check_manifest_for_updates(
        "0.5.2",
        "https://updates.example.com/orbit/manifest.json",
        allowed_hosts=frozenset({"updates.example.com", "cdn.example.com"}),
    )
    assert res_exp.ok is True
    v_exp = captured[0]["validator"]
    assert v_exp("https://cdn.example.com/manifest.json") is True
    assert v_exp("https://github.com/evil/manifest.json") is False
    assert v_exp("https://evil.example.com/manifest.json") is False
    assert v_exp("http://cdn.example.com/manifest.json") is False

    # 3. GitHub-hosted manifest allows GitHub release asset CDN redirects, blocks everything else
    captured.clear()
    res_gh = check_manifest_for_updates(
        "0.5.2",
        "https://github.com/Prasaddommeti/ORBIT-AI/releases/latest/download/manifest.json",
    )
    assert res_gh.ok is True
    v_gh = captured[0]["validator"]
    assert v_gh("https://release-assets.githubusercontent.com/abc/manifest.json") is True
    assert v_gh("https://objects.githubusercontent.com/xyz/manifest.json") is True
    assert v_gh("https://evil.example.com/manifest.json") is False
    assert v_gh("http://github.com/manifest.json") is False


def test_min_supported_version_supported_unsupported_malformed_and_missing(tmp_path: Path) -> None:
    def _manifest(**overrides: Any) -> dict[str, Any]:
        base: dict[str, Any] = {
            "schema_version": 1,
            "version": "0.5.3",
            "package_name": "ORBIT-AI-0.5.3-win64-portable.zip",
            "package_url": "https://updates.example.com/ORBIT-AI-0.5.3-win64-portable.zip",
            "package_size": 1024,
            "package_type": "portable_zip",
            "sha256": "A" * 64,
        }
        base.update(overrides)
        return base

    # Helper assertions
    assert is_version_supported("0.5.2", "0.5.2") == (True, "")
    assert is_version_supported("0.5.3", "v0.5.2") == (True, "")
    assert is_version_supported("0.5.1", "0.5.2")[0] is False
    assert is_version_supported("0.5.2", "") == (True, "")
    assert is_version_supported("0.5.2", "   ") == (True, "")
    assert is_version_supported("0.5.2", "not-a-version")[0] is False
    assert is_version_supported("bad-installed", "0.5.2")[0] is False

    # 1. Supported (equal and higher)
    for installed in ("0.5.2", "0.5.2.1"):
        res = check_manifest_for_updates(
            installed,
            "https://updates.example.com/manifest.json",
            opener=lambda _r, timeout=8.0: _JsonResp(_manifest(min_supported_version="0.5.2")),
        )
        assert res.ok is True
        assert res.update_available is True
        assert res.min_supported_version == "0.5.2"
        assert res.asset_url != ""

    # 2. Unsupported installed version rejected before package download
    res_old = check_manifest_for_updates(
        "0.5.1",
        "https://updates.example.com/manifest.json",
        opener=lambda _r, timeout=8.0: _JsonResp(_manifest(min_supported_version="0.5.2")),
    )
    assert res_old.ok is False
    assert res_old.update_available is False
    assert res_old.asset_url == ""
    assert res_old.asset_name == ""
    assert res_old.expected_sha256 == ""
    assert res_old.min_supported_version == "0.5.2"
    assert "0.5.1" in res_old.error_message and "0.5.2" in res_old.error_message

    # Defense-in-depth: download_and_verify_installer also rejects before touching network
    called = False

    def _fail_if_called(_req, timeout=60):
        nonlocal called
        called = True
        raise AssertionError("Network opener must not be called for unsupported version")

    direct_unsupported = UpdateCheckResult(
        ok=True,
        current_version="0.5.1",
        latest_version="0.5.3",
        update_available=True,
        asset_name="ORBIT-AI-0.5.3-win64-portable.zip",
        asset_url="https://updates.example.com/ORBIT-AI-0.5.3-win64-portable.zip",
        asset_size=1024,
        expected_sha256="A" * 64,
        source="manifest",
        min_supported_version="0.5.2",
    )
    ok_dl, path_dl, msg_dl = download_and_verify_installer(
        direct_unsupported, tmp_path / "dl", opener=_fail_if_called
    )
    assert ok_dl is False and path_dl is None and called is False
    assert "minimum supported version" in msg_dl.lower()

    # 3. Malformed min_supported_version fails closed
    for bad_val in ("abc", "latest", "../../1", 123, True, ["0.5.2"]):
        with pytest.raises(ValueError, match="min_supported_version"):
            parse_update_manifest(_manifest(min_supported_version=bad_val))
        res_bad = check_manifest_for_updates(
            "0.5.2",
            "https://updates.example.com/manifest.json",
            opener=lambda _r, timeout=8.0, bv=bad_val: _JsonResp(_manifest(min_supported_version=bv)),
        )
        assert res_bad.ok is False
        assert res_bad.update_available is False
        assert res_bad.asset_url == ""

    direct_malformed = UpdateCheckResult(
        ok=True,
        current_version="0.5.2",
        latest_version="0.5.3",
        update_available=True,
        asset_name="ORBIT-AI-0.5.3-win64-portable.zip",
        asset_url="https://updates.example.com/ORBIT-AI-0.5.3-win64-portable.zip",
        asset_size=1024,
        expected_sha256="A" * 64,
        source="manifest",
        min_supported_version="not-semver",
    )
    ok_m, path_m, msg_m = download_and_verify_installer(
        direct_malformed, tmp_path / "dl2", opener=_fail_if_called
    )
    assert ok_m is False and path_m is None and called is False
    assert "malformed" in msg_m.lower()

    # 4. Missing, empty, whitespace, or null min_supported_version preserves backward compatibility
    for missing_payload in (
        _manifest(),
        _manifest(min_supported_version=""),
        _manifest(min_supported_version="   "),
        _manifest(min_supported_version=None),
    ):
        parsed = parse_update_manifest(missing_payload)
        assert parsed.min_supported_version == ""
        res_ok = check_manifest_for_updates(
            "0.5.1",
            "https://updates.example.com/manifest.json",
            opener=lambda _r, timeout=8.0, p=missing_payload: _JsonResp(p),
        )
        assert res_ok.ok is True
        assert res_ok.update_available is True
        assert res_ok.min_supported_version == ""
