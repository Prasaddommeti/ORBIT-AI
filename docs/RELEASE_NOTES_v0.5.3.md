# ORBIT AI v0.5.3 Release Notes

**Status:** Pre-build release preparation (no installer, portable ZIP, tag, or GitHub release has been built or published yet).  
**Installer:** `ORBIT-AI-Setup-0.5.3-win64.exe`  
**Installer SHA-256:** `216E1CEBFEC8C2EA9FC7426D8D9C2BAD652AF30000A124BD60514924312D26C4`  
**Portable ZIP:** `ORBIT-AI-0.5.3-win64-portable.zip`  
**Portable ZIP SHA-256:** `F0106DB116614E0ED1ABF77760FD8C4F3089B2103A649DEC360607C4A964ACAC`  
**Previous Releases:** `v0.4.0`, `v0.4.1`, `v0.5.0`, `v0.5.1`, and `v0.5.2` remain preserved separately.

---

## Summary

ORBIT AI **v0.5.3** consolidates the **v0.5.2** Windows desktop/terminal automation fixes, the separate-manifest in-app updater, Chrome-like automatic background update checks and UX, stricter per-hop manifest redirect security, and enforced `min_supported_version` checks — while preserving Google Gemini integration, voice recognition, TTS, the `"Hey ORBIT"` wake word, offline commands, SQLite data, user settings, and Windows Credential Manager secrets.

---

## What's New in v0.5.3

### 1. Updater Security Hardening (`services/update_service.py`)
- **Per-hop redirect validation (`_ValidatingRedirectHandler`):** Blocks `https://` → `http://` downgrades, enforces host allowlists on every redirect hop, and enforces a 5-redirect maximum.
- **Manifest redirect origin pinning:** `check_manifest_for_updates()` now pins redirects during the initial `manifest.json` fetch to the explicit `allowed_hosts` allowlist or, when blank, strictly to the manifest URL's own origin host. Non-GitHub manifest redirects cannot bounce to `github.com` or unexpected hosts; GitHub CDN asset hosts (`objects.githubusercontent.com`, `release-assets.githubusercontent.com`) remain allowed for approved package downloads and for GitHub-hosted manifests.
- **Enforced `min_supported_version`:**
  - `parse_update_manifest()` strictly validates non-empty `min_supported_version` strings against semantic versioning and rejects malformed or non-string values. Missing, empty, whitespace, or `null` values remain accepted for backward compatibility.
  - Added `is_version_supported()`, which fails closed on malformed non-empty version strings.
  - `check_manifest_for_updates()` rejects unsupported installed versions before exposing package download metadata (`ok=False`, `update_available=False`, `asset_url=""`) with a clear manual-update message.
  - `download_and_verify_installer()` performs a defense-in-depth `min_supported_version` check before making any network request.
- **Exact byte-size + SHA-256 verification:** Both `find_verified_staged_update()` and the detached PowerShell updater script (`apply_update.ps1`) enforce exact file-size matching alongside 64-character SHA-256 verification before installation.
- **Safe extraction & rollback:** Zip-slip path traversal rejection during archive extraction, automatic installation backup before swapping files, and rollback on installation failure.

### 2. Chrome-Like Automatic Updates & UX (`ui/main_window.py`, `ui/components/update_dialog.py`, `ui/components/settings_page.py`, `ui/components/about_page.py`)
- **Startup & periodic background checks** for updates via a separate HTTPS JSON manifest or GitHub Releases API (fallback when no manifest URL is configured).
- **Non-intrusive update banner** with **Update Now**, **Remind Me Later** (24-hour persisted snooze), and dismiss controls, plus native system-tray notifications.
- **Optional background download** (`auto_download_updates`, enabled by default) with progress updates and graceful retry state on failure — **never silently installs without explicit user approval**.
- **Quiet offline handling:** Background checks never interrupt the user with dialogs when offline or when a network error occurs.
- **Settings & About controls:** Manual update check button, manifest URL configuration, and user-data preservation (SQLite database, settings, conversations, memories, and Windows Credential Manager entries).

### 3. Windows Automation Reliability (Carried Forward from v0.5.2)
- 64-bit-safe Win32 `ctypes` prototypes and checked `SendInput` dispatch with Win32 error reporting.
- Reliable keyboard typing (UTF-16 surrogate pairs, `\r\n`/`\r` normalization, `\t` handling, hardware scan codes via `MapVirtualKeyW`), editable-focus guard, and corrected `WindowsClipboardService` Strategy 4 integration.
- Real-browser filtering in `navigate_browser()` and `_window_matches_query()`, IP-octet matching fix, and Chrome address-bar verification via `get_browser_url()`.
- Safe, confirmation-gated PowerShell/CMD `TerminalProjectService.execute_command()` with `shell=False`, actual `stdout`/`stderr`/`exit_code` capture, output truncation bounds, and timeout cleanup.
- Canonical `AutomationState` (`IDLE`, `EXECUTING`, `SUCCESS`, `FAILED`) across desktop and terminal results.
- Junction/Start Menu `PermissionError` handling during app and project discovery.

### 4. Version Consistency & Metadata
- Updated `APP_VERSION` to `0.5.3` in `config/settings.py`.
- Updated `packaging/installer.iss` (`AppVersion=0.5.3`, `VersionInfoVersion=0.5.3.0`, `VersionInfoProductVersion=0.5.3`, `OutputBaseFilename=ORBIT-AI-Setup-0.5.3-win64`).
- Updated `User-Agent` header to `ORBIT-AI/0.5.3` in `services/speech_to_text.py`.
- Updated `README.md` version references and stale `v0.5.1` headings to `v0.5.3` without publishing placeholder checksums as verified.

---

## Verification Status

- Automated pytest results for this pre-build commit are **not embedded in this document** prior to execution; refer to the test report from running the targeted updater suite and full ORBIT AI pytest suite.
- **Installer SHA-256 (`ORBIT-AI-Setup-0.5.3-win64.exe`):** `216E1CEBFEC8C2EA9FC7426D8D9C2BAD652AF30000A124BD60514924312D26C4`
- **Portable ZIP SHA-256 (`ORBIT-AI-0.5.3-win64-portable.zip`):** `F0106DB116614E0ED1ABF77760FD8C4F3089B2103A649DEC360607C4A964ACAC`

---

## Known Limitations & Upgrade Notes

- **Installed `v0.5.1` bootstrap:** Existing `v0.5.1` installs only query the GitHub Releases API (`releases/latest`) and GitHub asset hosts, with no manifest support or rollback handoff. Hosting a `v0.5.3` `.exe` installer on a new GitHub Release allows `v0.5.1` users to upgrade directly without manual intervention while leaving the `v0.5.1` release untouched.
- **Unsigned binaries/installer:** Windows Defender SmartScreen may display a warning until Authenticode signing is configured; verify the published SHA-256 checksum after downloading.
- **No Ed25519 manifest signing yet:** Integrity relies on HTTPS, per-hop redirect host pinning, exact byte size, and SHA-256 verification.
- **Clean-machine Windows VM smoke test pending:** Install/uninstall verification on a clean Windows VM should be performed after the `v0.5.3` installer is built.
- **Hosting pending:** Cloudflare R2 is not yet enabled on the connected account; `update_manifest_url` defaults to empty (GitHub Releases API fallback) until a production HTTPS manifest URL is configured.
