"""Comprehensive end-to-end tests for ORBIT AI's separate-manifest in-app update system."""

from __future__ import annotations

import hashlib
import http.server
import io
import json
import subprocess
import sys
import threading
import zipfile
from pathlib import Path
from typing import Any

import pytest

from config.settings import load_settings
from core.app_controller import AppController
from core.event_manager import EventManager
from database.db_manager import DatabaseManager
from services.security_service import CredentialStoreInterface
from services.update_service import (
    UpdateCheckResult,
    apply_portable_zip_update,
    build_update_manifest,
    check_manifest_for_updates,
    download_and_verify_installer,
    is_allowed_update_url,
    parse_update_manifest,
    should_notify_update,
    stage_installer_update_script,
)
from ui.components.update_dialog import UpdateAvailableDialog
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


def _make_portable_zip(dest: Path, exe_bytes: bytes, marker_text: str) -> tuple[Path, str]:
    dest.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("ORBIT-AI/ORBIT-AI.exe", exe_bytes)
        zf.writestr("ORBIT-AI/_internal/version.txt", marker_text)
    sha = hashlib.sha256(dest.read_bytes()).hexdigest().upper()
    return dest, sha


class _LocalManifestServer:
    """In-process HTTP server hosting a separate update manifest and package file."""

    def __init__(self, routes: dict[str, tuple[int, str, bytes]]) -> None:
        self.routes = routes
        self.requests: list[str] = []
        outer = self

        class _Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                outer.requests.append(self.path)
                if self.path not in outer.routes:
                    self.send_response(404)
                    self.end_headers()
                    return
                code, ctype, body = outer.routes[self.path]
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                pass

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.port = int(self._server.server_address[1])
        self.base_url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def __enter__(self) -> "_LocalManifestServer":
        self._thread.start()
        return self

    def __exit__(self, *_a: Any) -> None:
        self._server.shutdown()
        self._server.server_close()


def _make_install_dir(base: Path, version_text: str) -> Path:
    inst = base / "install"
    (inst / "_internal").mkdir(parents=True, exist_ok=True)
    (inst / "ORBIT-AI.exe").write_bytes(f"BIN-{version_text}".encode("utf-8"))
    (inst / "_internal" / "version.txt").write_text(version_text, encoding="utf-8")
    return inst


# ---------------------------------------------------------------------------
# 1. No update available
# ---------------------------------------------------------------------------

def test_1_no_update_available_from_manifest(tmp_path: Path) -> None:
    zip_path, _sha = _make_portable_zip(tmp_path / "pkg.zip", b"BIN-0.5.2", "0.5.2")
    with _LocalManifestServer({}) as srv:
        manifest = build_update_manifest(
            version="0.5.2",
            package_path=zip_path,
            package_url=f"{srv.base_url}/ORBIT-AI-0.5.2.zip",
            release_notes="Current version.",
        )
        srv.routes["/manifest.json"] = (200, "application/json", json.dumps(manifest).encode("utf-8"))

        res = check_manifest_for_updates(
            "0.5.2",
            f"{srv.base_url}/manifest.json",
            allow_insecure_localhost=True,
        )
    assert res.ok is True
    assert res.source == "manifest"
    assert res.latest_version == "0.5.2"
    assert res.update_available is False
    assert should_notify_update(res) is False


# ---------------------------------------------------------------------------
# 2. Update available (+ release notes, dialog, settings & about wiring)
# ---------------------------------------------------------------------------

def test_2_update_available_manifest_and_ui_controls(qapp, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    zip_path, sha = _make_portable_zip(tmp_path / "ORBIT-AI-0.5.3.zip", b"BIN-0.5.3", "0.5.3")
    notes = "## What's New in v0.5.3\n- Separate manifest updater\n- Rollback safety"
    with _LocalManifestServer({}) as srv:
        manifest = build_update_manifest(
            version="0.5.3",
            package_path=zip_path,
            package_url=f"{srv.base_url}/ORBIT-AI-0.5.3.zip",
            release_notes=notes,
            release_url=f"{srv.base_url}/notes",
        )
        srv.routes["/manifest.json"] = (200, "application/json", json.dumps(manifest).encode("utf-8"))

        res = check_manifest_for_updates(
            "0.5.1",
            f"{srv.base_url}/manifest.json",
            allow_insecure_localhost=True,
        )
        # Verify production host policy rejects plain HTTP unless explicitly opted in
        assert is_allowed_update_url(f"{srv.base_url}/manifest.json") is False

    assert res.ok is True
    assert res.source == "manifest"
    assert res.update_available is True
    assert res.latest_version == "0.5.3"
    assert res.expected_sha256 == sha
    assert "Separate manifest updater" in res.release_notes
    assert should_notify_update(res) is True

    # Dialog displays version, manifest source, release notes, and Skip/Remind/Download controls
    dlg = UpdateAvailableDialog(res)
    try:
        assert "0.5.3" in dlg.windowTitle()
        assert "Separate manifest updater" in dlg.notes_view.toPlainText()
        assert dlg.download_btn.isEnabled() is True
        dlg.set_progress(65)
        assert dlg.progress_bar.value() == 65
        dlg._on_skip()
        assert dlg.user_action == UpdateAvailableDialog.ACTION_SKIP
    finally:
        dlg.close()

    # Settings manifest URL persists & About Check for Updates button is wired
    monkeypatch.setenv("ORBIT_AI_DATA_DIR", str(tmp_path / "orbit_ui_data"))
    settings = load_settings()
    db = DatabaseManager(settings.db_path)
    ctrl = AppController(
        settings=settings,
        db_manager=db,
        event_manager=EventManager(),
        credential_store=_MemoryCredStore(),
        connectivity_checker=lambda: False,
    )
    ctrl.initialize()
    win = MainWindow(ctrl)
    try:
        ctrl.update_settings({"update_manifest_url": "https://updates.example.com/orbit/manifest.json"})
        assert db.get_setting("update_manifest_url") == "https://updates.example.com/orbit/manifest.json"
        assert win.settings_page.update_manifest_url_edit.text() == "https://updates.example.com/orbit/manifest.json"
        assert hasattr(win.about_page, "check_updates_btn")
        assert win.about_page.check_updates_btn.text() == "Check for Updates"
    finally:
        win.close()


# ---------------------------------------------------------------------------
# 3. Download interrupted (truncated stream & user cancel)
# ---------------------------------------------------------------------------

def test_3_download_interrupted_and_cancelled_cleanup(tmp_path: Path) -> None:
    full_payload = b"A" * 1024
    expected_sha = hashlib.sha256(full_payload).hexdigest().upper()
    dl_dir = tmp_path / "downloads"

    upd = UpdateCheckResult(
        ok=True,
        current_version="0.5.1",
        latest_version="0.5.2",
        update_available=True,
        asset_name="ORBIT-AI-0.5.2.zip",
        asset_url="https://updates.example.com/ORBIT-AI-0.5.2.zip",
        asset_size=len(full_payload),
        expected_sha256=expected_sha,
        source="manifest",
        package_type="portable_zip",
    )

    # 3a. Server cuts connection halfway (truncated download)
    class _TruncatedResp:
        headers = {"Content-Length": str(len(full_payload))}

        def __init__(self) -> None:
            self._buf = io.BytesIO(full_payload[:400])

        def read(self, n: int = -1) -> bytes:
            return self._buf.read(n)

        def __enter__(self) -> "_TruncatedResp":
            return self

        def __exit__(self, *_a: Any) -> bool:
            return False

    ok_t, path_t, msg_t = download_and_verify_installer(
        upd,
        dl_dir,
        opener=lambda _req, timeout=60: _TruncatedResp(),
    )
    assert ok_t is False and path_t is None
    assert "incomplete" in msg_t.lower() or "interrupted" in msg_t.lower()
    assert not (dl_dir / "ORBIT-AI-0.5.2.zip.downloading").exists()
    assert not (dl_dir / "ORBIT-AI-0.5.2.zip").exists()

    # 3b. User cancels mid-download
    cancel_ev = threading.Event()
    cancel_ev.set()
    ok_c, path_c, msg_c = download_and_verify_installer(
        upd,
        dl_dir,
        cancel_event=cancel_ev,
        opener=lambda _req, timeout=60: _TruncatedResp(),
    )
    assert ok_c is False and path_c is None
    assert "interrupted" in msg_c.lower() or "cancelled" in msg_c.lower()
    assert not (dl_dir / "ORBIT-AI-0.5.2.zip.downloading").exists()


# ---------------------------------------------------------------------------
# 4. Invalid SHA-256
# ---------------------------------------------------------------------------

def test_4_invalid_sha256_rejected_and_deleted(tmp_path: Path) -> None:
    zip_path, real_sha = _make_portable_zip(tmp_path / "good.zip", b"BIN-GOOD", "0.5.2")
    bad_sha = ("0" if real_sha[0] != "0" else "1") + real_sha[1:]
    dl_dir = tmp_path / "dl"

    with _LocalManifestServer({"/good.zip": (200, "application/zip", zip_path.read_bytes())}) as srv:
        upd = UpdateCheckResult(
            ok=True,
            current_version="0.5.1",
            latest_version="0.5.2",
            update_available=True,
            asset_name="good.zip",
            asset_url=f"{srv.base_url}/good.zip",
            asset_size=zip_path.stat().st_size,
            expected_sha256=bad_sha,
            source="manifest",
            package_type="portable_zip",
        )
        ok_dl, path_dl, msg_dl = download_and_verify_installer(
            upd,
            dl_dir,
            allow_insecure_localhost=True,
        )
    assert ok_dl is False and path_dl is None
    assert "sha-256" in msg_dl.lower()
    assert not (dl_dir / "good.zip").exists()
    assert not (dl_dir / "good.zip.downloading").exists()

    # apply_portable_zip_update also refuses bad SHA-256 without altering install dir
    inst = _make_install_dir(tmp_path, "0.5.1")
    res = apply_portable_zip_update(
        zip_path,
        inst,
        tmp_path / "backup",
        bad_sha,
        previous_version="0.5.1",
        target_version="0.5.2",
    )
    assert res.ok is False
    assert (inst / "_internal" / "version.txt").read_text(encoding="utf-8") == "0.5.1"


# ---------------------------------------------------------------------------
# 5. Installation failure and rollback
# ---------------------------------------------------------------------------

def test_5_installation_failure_rolls_back_cleanly(tmp_path: Path) -> None:
    inst = _make_install_dir(tmp_path, "0.5.1")
    backup = tmp_path / "backup"
    pkg, sha = _make_portable_zip(tmp_path / "update.zip", b"BIN-0.5.2-BROKEN", "0.5.2")

    def _boom(_inst: Path) -> None:
        raise RuntimeError("Simulated post-swap verification failure")

    res = apply_portable_zip_update(
        pkg,
        inst,
        backup,
        sha,
        previous_version="0.5.1",
        target_version="0.5.2",
        post_swap_hook=_boom,
    )
    assert res.ok is False
    assert res.rolled_back is True
    assert (inst / "ORBIT-AI.exe").read_bytes() == b"BIN-0.5.1"
    assert (inst / "_internal" / "version.txt").read_text(encoding="utf-8") == "0.5.1"

    # Also test actual PowerShell handoff script rollback on missing executable inside zip
    if sys.platform == "win32":
        bad_zip = tmp_path / "missing_exe.zip"
        with zipfile.ZipFile(bad_zip, "w") as zf:
            zf.writestr("ORBIT-AI/only_readme.txt", "no exe here")
        bad_zip_sha = hashlib.sha256(bad_zip.read_bytes()).hexdigest().upper()
        log_file = tmp_path / "logs" / "update.log"
        script = stage_installer_update_script(
            package_path=bad_zip,
            expected_sha256=bad_zip_sha,
            install_dir=inst,
            backup_dir=tmp_path / "ps_backup",
            log_file=log_file,
            wait_pid=0,
            package_type="portable_zip",
            restart_after=False,
        )
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        assert proc.returncode == 1
        assert (inst / "ORBIT-AI.exe").read_bytes() == b"BIN-0.5.1"
        assert (inst / "_internal" / "version.txt").read_text(encoding="utf-8") == "0.5.1"
        log_text = log_file.read_text(encoding="utf-8")
        assert "Rolled back installation" in log_text


# ---------------------------------------------------------------------------
# 6. Successful update and restart (full local manifest -> download -> verify -> apply -> restart)
# ---------------------------------------------------------------------------

def test_6_successful_update_and_restart_end_to_end(tmp_path: Path) -> None:
    inst = _make_install_dir(tmp_path, "0.5.1")
    backup = tmp_path / "backup"
    pkg_src, sha = _make_portable_zip(tmp_path / "ORBIT-AI-0.5.2.zip", b"BIN-0.5.2-NEW", "0.5.2")
    progress_events: list[int] = []
    restarted_exes: list[Path] = []

    with _LocalManifestServer({"/ORBIT-AI-0.5.2.zip": (200, "application/zip", pkg_src.read_bytes())}) as srv:
        manifest = build_update_manifest(
            version="0.5.2",
            package_path=pkg_src,
            package_url=f"{srv.base_url}/ORBIT-AI-0.5.2.zip",
            release_notes="Full verified release.",
        )
        srv.routes["/manifest.json"] = (200, "application/json", json.dumps(manifest).encode("utf-8"))

        chk = check_manifest_for_updates(
            "0.5.1",
            f"{srv.base_url}/manifest.json",
            allow_insecure_localhost=True,
        )
        assert chk.ok is True and chk.update_available is True

        ok_dl, dl_path, _msg = download_and_verify_installer(
            chk,
            tmp_path / "dl",
            progress_cb=progress_events.append,
            allow_insecure_localhost=True,
        )
        assert ok_dl is True and dl_path is not None and dl_path.is_file()
        assert progress_events and progress_events[-1] == 100

        res = apply_portable_zip_update(
            dl_path,
            inst,
            backup,
            chk.expected_sha256,
            previous_version="0.5.1",
            target_version="0.5.2",
            restart_fn=lambda exe: (restarted_exes.append(exe), True)[1],
        )

    assert res.ok is True
    assert res.rolled_back is False
    assert res.restarted is True
    assert (inst / "ORBIT-AI.exe").read_bytes() == b"BIN-0.5.2-NEW"
    assert (inst / "_internal" / "version.txt").read_text(encoding="utf-8") == "0.5.2"
    assert (backup / "_internal" / "version.txt").read_text(encoding="utf-8") == "0.5.1"
    assert restarted_exes == [inst / "ORBIT-AI.exe"]


# ---------------------------------------------------------------------------
# 7. Existing v0.5.1 upgrade via detached PowerShell updater script
# ---------------------------------------------------------------------------

@pytest.mark.skipif(sys.platform != "win32", reason="PowerShell updater handoff targets Windows")
def test_7_existing_v051_upgrade_via_handoff_script(tmp_path: Path) -> None:
    inst = _make_install_dir(tmp_path, "0.5.1")
    pkg, sha = _make_portable_zip(tmp_path / "ORBIT-AI-0.5.2-upgrade.zip", b"BIN-0.5.2-UPGRADED", "0.5.2")
    log_file = tmp_path / "logs" / "update.log"
    backup = tmp_path / "backup_051"

    script = stage_installer_update_script(
        package_path=pkg,
        expected_sha256=sha,
        install_dir=inst,
        backup_dir=backup,
        log_file=log_file,
        wait_pid=0,
        package_type="portable_zip",
        restart_after=False,
    )
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
        capture_output=True,
        text=True,
        timeout=25,
        check=False,
    )
    assert proc.returncode == 0, f"Updater stderr: {proc.stderr}"
    assert (inst / "ORBIT-AI.exe").read_bytes() == b"BIN-0.5.2-UPGRADED"
    assert (inst / "_internal" / "version.txt").read_text(encoding="utf-8") == "0.5.2"
    assert (backup / "_internal" / "version.txt").read_text(encoding="utf-8") == "0.5.1"
    assert "Update installed and verified successfully." in log_file.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# 8. Existing user data (SQLite, settings, memories, conversations) and credentials preserved
# ---------------------------------------------------------------------------

def test_8_user_data_sqlite_settings_and_credentials_preserved(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data_dir = tmp_path / "user_data"
    monkeypatch.setenv("ORBIT_AI_DATA_DIR", str(data_dir))
    settings = load_settings()
    settings.ensure_directories()
    db = DatabaseManager(settings.db_path)
    db.initialize()
    db.set_setting("theme", "midnight_cyan")
    db.set_setting("update_manifest_url", "https://updates.example.com/orbit/manifest.json")
    db.add_conversation_message("sess-1", "user", "Hello before update")
    db.add_conversation_message("sess-1", "assistant", "Hi from v0.5.1")
    db.add_memory(category="preference", content="User prefers concise summaries")

    cred = _MemoryCredStore({"gemini_api_key": "fake-vault-secret-preserved-051"})
    inst = _make_install_dir(tmp_path, "0.5.1")
    pkg, sha = _make_portable_zip(tmp_path / "ORBIT-AI-0.5.2.zip", b"BIN-0.5.2-DATA-SAFE", "0.5.2")

    res = apply_portable_zip_update(
        pkg,
        inst,
        tmp_path / "backup",
        sha,
        previous_version="0.5.1",
        target_version="0.5.2",
    )
    assert res.ok is True

    # Reload DB & credentials after simulated upgrade
    db_after = DatabaseManager(settings.db_path)
    assert db_after.get_setting("theme") == "midnight_cyan"
    assert db_after.get_setting("update_manifest_url") == "https://updates.example.com/orbit/manifest.json"
    msgs = db_after.get_conversation_history("sess-1", limit=10)
    assert [m["content"] for m in msgs] == ["Hello before update", "Hi from v0.5.1"]
    mems = db_after.list_memories(limit=10)
    assert any("concise summaries" in str(m["content"]) for m in mems)
    assert cred.get_secret("gemini_api_key") == "fake-vault-secret-preserved-051"


def test_parse_update_manifest_validation_rejects_bad_inputs() -> None:
    with pytest.raises(ValueError, match="sha256"):
        parse_update_manifest(
            {
                "version": "0.5.3",
                "package_url": "https://updates.example.com/app.exe",
                "package_name": "app.exe",
                "sha256": "short",
            }
        )
    parsed = parse_update_manifest(
        {
            "version": "v0.5.3",
            "package_url": "https://updates.example.com/../../evil/ORBIT-AI.exe",
            "package_name": "../../evil/ORBIT-AI.exe",
            "sha256": "A" * 64,
        }
    )
    assert parsed.package_name == "ORBIT-AI.exe"
    assert parsed.version == "0.5.3"
