# ORBIT AI — Windows Distribution & Packaging Plan

This document defines the recommended packaging and release process for distributing **ORBIT AI** on Windows 10 and Windows 11 (x64) without requiring end users to install Python manually.

> **Security Guarantee:** Packaging builds strictly from source and verified dependencies. It must **never** bundle `.venv/`, `.env`, `%LOCALAPPDATA%\ORBIT-AI\`, SQLite databases, logs, downloaded Vosk models, or Windows Credential Manager entries.

---

## 1. Recommended Packaging Strategy

For a PySide6 + Qt6 + Vosk + `google-genai` + `sounddevice` desktop app, the most reliable Windows distribution method is:

1. **PyInstaller (`--onedir`, `--windowed`)** to freeze Python 3.11+ and native DLLs (`PySide6`, `shiboken6`, `vosk`, `portaudio`/`sounddevice`, `google-genai`, `cryptography`, `assets/`) into a fast-starting application folder (`dist/ORBIT-AI/ORBIT-AI.exe`).
   - *Why `--onedir` over single `--onefile`?* Qt6 + Vosk native DLL extraction on every launch makes `--onefile` slow (several seconds of `%TEMP%` unpacking) and frequently triggers false-positive Windows Defender SmartScreen heuristics. `--onedir` wrapped in a clean installer launches almost instantaneously.
2. **Inno Setup (`ORBIT-AI-Setup-v<version>-win64.exe`)** to wrap `dist/ORBIT-AI/` into a standard Windows installer with:
   - Start Menu shortcut & optional Desktop shortcut
   - Clean per-user or per-machine installation (`{localappdata}\Programs\ORBIT AI` or `{pf}\ORBIT AI`)
   - Clean Add/Remove Programs uninstaller (while optionally preserving `%LOCALAPPDATA%\ORBIT-AI\` user memory/settings unless user chooses removal)
   - Optional portable `.zip` release asset alongside the installer.

---

## 2. Code Readiness Verification

The ORBIT AI codebase already supports frozen packaging:

- [main.py](../main.py) and [ui/main_window.py](../ui/main_window.py) resolve `assets/` via `sys._MEIPASS` when frozen (`getattr(sys, "frozen", False)`), falling back to source paths during development.
- [config/settings.py](../config/settings.py) resolves writable user data directories dynamically via `%LOCALAPPDATA%\ORBIT-AI` (or `ORBIT_AI_DATA_DIR`), never writing inside the read-only install directory (`Program Files`).
- [services/quick_actions_service.py](../services/quick_actions_service.py) (`StartupPreferenceService`) detects `sys.frozen` so Windows HKCU Run startup points directly to `ORBIT-AI.exe` instead of `python main.py`.
- [services/security_service.py](../services/security_service.py) uses Win32 `advapi32.dll` (`CredReadW` / `CredWriteW` / `CredDeleteW`) with zero hardcoded secrets.
- Offline Vosk acoustic models (`~40 MB`) are downloaded on user demand into `%LOCALAPPDATA%\ORBIT-AI\models` rather than inflating base Git source or mandatory installer size (optional offline-bundle variant possible later).

---

## 3. Clean Build Environment Checklist

Always build release binaries in a **fresh, isolated clean-room virtual environment**, never from a developer working directory containing scratch files:

```powershell
# Clean clone or clean worktree
python -m venv .build-venv
.\.build-venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
pip install pyinstaller==6.13.0
```

Verify zero local databases, `.env`, or personal data exist inside the build root before running PyInstaller:

```powershell
git status --ignored
```

---

## 4. PyInstaller Spec (`packaging/orbit_ai.spec`)

A complete PyInstaller specification is stored at [packaging/orbit_ai.spec](../packaging/orbit_ai.spec). It uses `collect_all(...)` across `vosk`, `sounddevice`, `google.genai`, `edge_tts`, `miniaudio`, `uiautomation`, `comtypes`, and `certifi`, plus `PySide6`, `google.auth`, `speech_recognition`, and `assets/`.

Build command from repository root:

```powershell
pyinstaller --noconfirm --clean packaging/orbit_ai.spec
```

Verify the unpacked executable locally before packaging the installer:

```powershell
.\dist\ORBIT-AI\ORBIT-AI.exe
```

> **Optional Windows `.ico` Icon:** Convert [assets/icons/orbit_logo.svg](../assets/icons/orbit_logo.svg) into a multi-resolution `assets/icons/orbit_logo.ico` (`16x16`, `32x32`, `48x48`, `256x256`) before running PyInstaller if you want a custom Explorer `.exe` icon (`packaging/orbit_ai.spec` checks whether `.ico` exists and safely omits it otherwise).

---

## 5. Inno Setup Installer Script (`packaging/installer.iss`)

Use **Inno Setup 6+** (`ISCC.exe`) after verifying `dist\ORBIT-AI\ORBIT-AI.exe`:

```powershell
& "C:\Program Files (x86)\Inno Setup 6\ISCC.exe" .\packaging\installer.iss
```

The checked-in script [packaging/installer.iss](../packaging/installer.iss) installs cleanly per-user (`PrivilegesRequired=lowest`, `{localappdata}\Programs\ORBIT AI`) without UAC prompts, creates Start Menu and optional Desktop shortcuts, registers standard Windows Add/Remove Programs uninstall support (`[UninstallDelete]` cleans runtime files in `{app}` while preserving per-user `%LOCALAPPDATA%\ORBIT-AI` data/models and Windows Credential Manager entries unless manually removed), and offers to launch ORBIT AI on finish.

### Handling Offline Vosk Speech Models

- The base installer intentionally **does not** bundle `%LOCALAPPDATA%\ORBIT-AI\models\` so users are never shipped machine-specific data and the base installer stays compact.
- On first launch in an installed environment, `SpeechToTextService.download_default_offline_model()` downloads `vosk-model-small-en-us-0.15` (`~40 MB`) into `%LOCALAPPDATA%\ORBIT-AI\models\` when requested in **Settings → Voice Settings**, or users may drop any unpacked Vosk model there manually.

---

## 6. Pre-Release & Clean-Machine Verification Checklist

Before uploading binaries to GitHub Releases:

1. **Sanitization Check**: Confirm `dist\ORBIT-AI\` contains zero `.db`, `.log`, `.env`, or API keys (`WindowsCredentialStore` lives only in the developer's OS vault, never in build output).
2. **Clean Sandbox VM Test**: Install and launch `ORBIT-AI-Setup-0.4.0-win64.exe` on a clean Windows 10/11 VM without Python installed.
3. **Functional Smoke Test**:
   - Confirm main dashboard opens, taskbar icon renders, and AI Core animates.
   - Verify SQLite database initializes in `%LOCALAPPDATA%\ORBIT-AI\data\orbit_ai.db`.
   - Test adding a Gemini API key in Settings, clicking **Test Connection**, and receiving a streamed response.
   - Test Vosk model download + voice TTS output.
   - Verify uninstaller removes `{app}` cleanly.
4. **Code Signing & Checksums**:
   - Generate SHA-256 hashes for GitHub Release notes:
     ```powershell
     Get-FileHash .\Output\ORBIT-AI-Setup-0.4.0-win64.exe -Algorithm SHA256
     ```
   - Optionally sign `ORBIT-AI.exe` and `ORBIT-AI-Setup-*.exe` with an Authenticode certificate (or Sigstore) to reduce Windows Defender SmartScreen warnings.
