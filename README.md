# ORBIT AI

**Tagline:** *Your AI. Your Desktop. Your Universe.*

**ORBIT AI** (`v0.5.3`) is a native Windows 10 / Windows 11 desktop AI assistant built with Python, **PySide6 (Qt6)**, and **SQLite**. It combines a futuristic holographic interface matching the official black, white, purple-to-gold **Orbit AI** brand, a beginner-friendly **first-launch onboarding & Easy Gemini Setup wizard**, offline-first **"Hey ORBIT"** wake-word detection, real-time **Gemini Live** voice conversation + offline Vosk/SAPI fallback, hybrid cloud/local AI reasoning led by **Google Gemini**, Windows desktop automation, persistent user-approved memory, automatic & manual SHA-256 verified manifest/GitHub update checks, and strict security boundaries.

> **Project Status:** `v0.5.3` (pre-build release preparation) combines the `v0.5.2` Windows keyboard, mouse, focus, browser verification, and PowerShell automation upgrades with the separate-manifest in-app updater, Chrome-like background update checks and user-approved install/rollback, strict per-hop manifest redirect origin pinning, and enforced `min_supported_version` checks — while preserving all existing features, Gemini integration, voice/TTS, and wake word.

---

## Key Features

- **Native Windows Desktop Application & Startup Integration (`PySide6`)**
  - Responsive window (`1280×820` default, `1020×660` minimum) with Windows taskbar & **System Tray** support (**Hide to Tray**, tray menu, optional **Minimize to Tray on close**), single-instance mutex protection (`Local\ORBIT_AI_SINGLE_INSTANCE_MUTEX`) that raises the running window on duplicate launch, and per-user **Windows Auto-Startup** toggle (`HKCU\Software\Microsoft\Windows\CurrentVersion\Run`, launching GUI cleanly via `pythonw.exe --startup`).
- **Always-Available Offline Wake Word ("Hey ORBIT") & Foreground Restore**
  - Lightweight offline **Vosk** grammar detector runs locally without requiring internet or Gemini. Calling **"Hey ORBIT"** while ORBIT is minimized, behind other apps, or hidden in the system tray automatically brings ORBIT AI to the foreground and activates the voice interface without duplicate microphone streams.
  - When offline, ORBIT automatically activates offline voice + local desktop commands and clearly explains when online Gemini features require an internet connection.
- **Real-Time Voice (Gemini Live) & Classic Offline Speech Interface**
  - Bidirectional **Gemini Live** native audio streaming (`16 kHz` PCM mic in / `24 kHz` PCM audio out) with barge-in interruption and **Stop Speaking**.
  - Instant switch in **Settings** to **Classic Pipeline** using offline **Vosk** speech-to-text + Windows TTS (`neural+sapi` with local SAPI fallback when offline).
- **ChatGPT-Style Conversation Interface & Memory**
  - Right-aligned User bubbles and left-aligned ORBIT AI bubbles with multiline paragraph/code formatting, timestamps, coalesced non-blocking streaming updates, auto-scroll, **New Chat** (preserves memories), and **Clear Chat** (resets UI, DB history, audio playback, and pending turns cleanly).
  - Bounded conversational context per request plus persistent SQLite `memories` table (`schema v2`) with user-approved saving and **Memory Manager** UI.
- **Futuristic Holographic UI & Approval-Gated Desktop Automation**
  - Animated `QPainter` AI Core visualizing all 7 operational states (`IDLE`, `LISTENING`, `THINKING`, `EXECUTING`, `WAITING_FOR_APPROVAL`, `COMPLETED`, `ERROR`).
  - Safe Quick Actions & Win32 UI Automation (`open_chrome`, `open_browser`, `open_file_explorer`, `open_vscode`, `take_screenshot`, `get_system_info`, `desktop_interact`, `prepare_email_draft`, confirmation-gated `send_email`) with persistent per-tool permission policies (`Settings → Trusted Desktop Actions`).
- **Security & Privacy First**
  - API keys are stored natively in **Windows Credential Manager** (`advapi32.dll`) or environment variables — never hardcoded, saved in SQLite `app_settings`, or written to logs.
  - No unrestricted shell execution; email sending, file changes, and sensitive actions always require explicit confirmation.

---

## Screenshots

### Dashboard & Official Branding
![ORBIT AI Dashboard](docs/images/dashboard.png)

### First-Launch Onboarding Wizard

#### Step 1 — Welcome to ORBIT AI
![ORBIT AI Onboarding Welcome](docs/images/onboarding-welcome.png)

#### Step 2 — Easy Gemini Setup & Offline Mode
![ORBIT AI Onboarding Gemini Setup](docs/images/onboarding-gemini.png)

#### Step 3 — Optional Windows Startup & Privacy
![ORBIT AI Onboarding Startup and Privacy](docs/images/onboarding-startup.png)

### Categorized Settings (`v0.5.3`)

#### General — Welcome Guide & Restore Defaults
![ORBIT AI Settings General](docs/images/settings-general.png)

#### AI Providers — Gemini, OpenAI, Ollama & Offline Mode
![ORBIT AI Settings and Gemini Configuration](docs/images/settings-gemini.png)

#### Startup & System Tray
![ORBIT AI Settings Startup](docs/images/settings-startup.png)

#### Software Updates (GitHub Releases & SHA-256 Verification)
![ORBIT AI Settings Updates](docs/images/settings-updates.png)

---

## Architecture Overview

ORBIT AI cleanly separates UI widgets, orchestration, persistence, and security:

- `main.py` — Application bootstrap, frozen/source asset resolution, single-instance guard, clean shutdown.
- `config/` — `AppSettings` & `AIProviderConfig` resolving per-user `%LOCALAPPDATA%\ORBIT-AI\` data/log/model folders.
- `core/` — `AppController`, `EventManager` (Qt signal bus), and `AppState` lifecycle machine.
- `database/` — Versioned `DatabaseManager` (`schema v2`: `app_settings`, `activity_logs`, `conversations`, `memories`) using parameterized SQL.
- `services/` — Hybrid AI engine (`gemini_provider.py`, `openai_provider.py`, `ollama_provider.py`, `ai_engine.py`, `context_manager.py`, `memory_manager.py`, `intent_detector.py`, `tool_registry.py`), voice stack (`audio_manager.py`, `speech_to_text.py`, `text_to_speech.py`, `voice_controller.py`), logging, quick actions, and Windows Credential Manager security utilities.
- `ui/` — `MainWindow`, QSS themes, holographic AI Core, Conversation feed, Voice visualizer, Memory dialog, and Settings page.

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for full component and state-machine details.

---

## Installation Guide (Windows 10 / Windows 11)

### System Requirements (Windows 10 / Windows 11)

- **Operating System:** Windows 10 or Windows 11 (64-bit / x64)
- **Disk Space:** ~300 MB for the standalone Windows installation (+ ~40 MB optional offline Vosk speech model)
- **Python (Source Installs Only):** 3.11 or newer (tested on Python 3.13.1) — not required when using the Windows installer
- **Audio Hardware:** Working microphone for voice input/wake word and speakers/headphones for TTS (app still runs cleanly for text chat without audio hardware)
- **Git:** Optional (needed only when cloning from source)

### Option A — Download Windows Installer (No Python Required)

1. Download **`ORBIT-AI-Setup-0.5.3-win64.exe`** from [GitHub Releases](https://github.com/Prasaddommeti/ORBIT-AI/releases) once built and published (previous releases `v0.4.0`, `v0.4.1`, `v0.5.0`, `v0.5.1`, and `v0.5.2` remain available separately).
2. *(Recommended)* Verify the SHA-256 checksum matches the `v0.5.3` release checksum published alongside the installer:
   ```powershell
   Get-FileHash .\ORBIT-AI-Setup-0.5.3-win64.exe -Algorithm SHA256
   ```
   Expected SHA-256 for `v0.5.3`:
   ```text
   216E1CEBFEC8C2EA9FC7426D8D9C2BAD652AF30000A124BD60514924312D26C4
   ```
3. Run the installer — it installs cleanly per user into `%LOCALAPPDATA%\Programs\ORBIT AI` without requiring Administrator privileges, creates Start Menu and optional Desktop shortcuts with the official ORBIT AI icon, and preserves your `%LOCALAPPDATA%\ORBIT-AI` database, credentials, memories, logs, and Vosk models during upgrades and uninstalls.
4. **First-Launch Welcome Wizard:** On first start, the guided 4-step onboarding wizard helps you:
   - Learn what ORBIT AI can do (Voice Interaction, Smart AI Chat, Safe Desktop Automation)
   - Paste and safely test your own **Google Gemini API key** (with **Show / Hide** toggle, stored in Windows Credential Manager) — **or** click **Use Offline Mode (No API Key)**
   - Optionally enable per-user **Launch when Windows starts** and **Start minimized to system tray**
   - Reopen this wizard anytime from **Settings → General → Reopen Welcome Guide**.

> **Installer Testing Notice:** Windows Defender SmartScreen may warn on unsigned installers; always verify the SHA-256 checksum before running. Clean-machine Windows VM install/uninstall verification is pending.

### Option B — Run from Source

```powershell
# 1. Clone the repository
git clone https://github.com/Prasaddommeti/ORBIT-AI.git
cd ORBIT-AI

# 2. Create a virtual environment
python -m venv .venv

# 3. Activate the virtual environment
.\.venv\Scripts\Activate.ps1

# 4. Install dependencies
pip install -r requirements.txt

# 5. Launch ORBIT AI
python main.py
```

Or launch directly without activating the shell:

```powershell
.\.venv\Scripts\python.exe main.py
```

> **User Data Storage Location:** ORBIT AI automatically initializes `%LOCALAPPDATA%\ORBIT-AI\` (`data\orbit_ai.db`, `logs\orbit_ai.log`, `models\`, `screenshots\`). Override with `ORBIT_AI_DATA_DIR` if needed.

---

## AI Provider Setup Guides

### 1. Google Gemini API Key Setup (Recommended / Primary)

Every user configures their own free or paid Gemini API key locally — no developer key is ever bundled or shared.

1. Create your own Gemini API key at **Google AI Studio**: <https://aistudio.google.com/apikey>.
2. Open ORBIT AI → **Settings** → **AI Configuration & Memory**.
3. Set **AI Provider** to **Google Gemini (Primary)** (or **Auto**).
4. Select or enter a supported model in **Gemini Model** (default: `gemini-3.5-flash-lite`).
5. Paste your key into the masked **Gemini API Key (Vault)** field and click **Save Key** (stored securely per Windows user in **Windows Credential Manager** under `ORBIT-AI/gemini_api_key`).
6. Click **Test AI Connection** to verify connectivity and refresh supported models.

> **Possible API Usage Charges:** ORBIT AI software itself is completely free and open-source. However, cloud AI requests (**Google Gemini API**, **Gemini Live**, or **OpenAI-compatible** providers) run under **your own API key** and are governed by your provider's free-tier quota limits or pay-as-you-go billing rates. Monitor usage in your provider console, or use offline local models via **Ollama** (`$0`).

*Optional environment variable fallback (session-only, never committed to files):*

```powershell
$env:ORBIT_AI_GEMINI_API_KEY = "your-key-here"
# Also recognized: GEMINI_API_KEY or GOOGLE_API_KEY
```

### 2. Ollama Local AI Setup (Offline / Fallback)

1. Install **Ollama** on Windows from `https://ollama.com/` and ensure the local server is running (default endpoint: `http://127.0.0.1:11434`).
2. Pull a local chat model:
   ```powershell
   ollama pull llama3.2
   ```
3. In ORBIT AI **Settings → AI Configuration & Memory**:
   - Select **Local Ollama (Offline)** as **AI Provider** (or enable **Allow automatic fallback to local Ollama** alongside a cloud provider).
   - Confirm **Local Ollama Model / URL** (`llama3.2` and `http://127.0.0.1:11434`).
   - Click **Test Connection**.

### 3. OpenAI or OpenAI-Compatible Endpoint Setup (Optional)

In **Settings → AI Configuration & Memory**, select **OpenAI / Compatible API**, enter your model name (`gpt-4o-mini`) and endpoint URL (`https://api.openai.com/v1`), save your key to **OpenAI API Key (Vault)** (`ORBIT-AI/openai_api_key`), and click **Test Connection**.

---

## Voice & Microphone Setup Guide

ORBIT AI uses **offline Vosk** speech recognition by default so microphone audio stays local unless you explicitly choose online recognition.

1. Go to **Settings → Voice Settings**.
2. Keep **Speech Recognition Engine** set to **Offline (Vosk)**.
3. If prompted that the offline model is not installed, click the **Download Offline Voice Model (~40 MB)** button in Settings, or place an unpacked Vosk model (such as `vosk-model-small-en-us-0.15`) inside `%LOCALAPPDATA%\ORBIT-AI\models\` (or set `ORBIT_AI_VOSK_MODEL_DIR`).
4. Choose your **Microphone Device**, **ORBIT Voice**, **Speech Speed**, and **Speech Volume**.
5. Use **Test Microphone** and **Test Voice** in Settings to verify real capture and speaker output.
6. On the Dashboard/Conversation bar:
   - Click **Start Talking** for continuous voice conversation (streams recognized speech live and resumes listening automatically after ORBIT finishes speaking until you say **"Goodbye ORBIT"** / **"Stop Listening"** or click **Stop**).
   - Click **Stop** anytime to immediately halt recording, TTS playback, or an active AI turn without triggering microphone echo.
   - Toggle **Wake Word** (`"Hey ORBIT"`) in **Settings** or the system tray menu. Saying **"Hey ORBIT"** works offline even while minimized or hidden via **Hide to Tray**, automatically restoring ORBIT AI to the foreground and listening cleanly.

---

## Settings Categories & Updates (`v0.5.3`)

Settings are organized into 9 categories: **General** (reopen Welcome Guide, restore defaults while preserving keys/chats/memories), **AI Providers** (Gemini, OpenAI-compatible, Ollama, Show/Hide key fields, Offline Mode Only), **Voice and Speech** (including **`1.15x`** default speed and **Voice Diagnostics**), **Appearance** (`ORBIT Obsidian (Official)` default plus 4 optional themes), **Desktop Automation**, **Privacy and Security**, **Startup** (optional HKCU Run auto-launch + Start minimized to tray), **Updates** (startup & periodic background checks via separate HTTPS manifest or GitHub Releases, non-intrusive **Update Now** / **Remind Me Later** banner, native notification, per-hop redirect validation, `min_supported_version` enforcement, exact byte-size + SHA-256 verification, user-approved installation, and automatic backup/rollback), and **About ORBIT AI**.

## Windows Auto-Startup, Offline vs. Online & Chat Guide

- **Automatic Windows Startup:** Enable **Launch ORBIT AI automatically when Windows starts** in **Settings → Startup** (disabled by default). Optionally check **Start minimized to System Tray after Windows login**. ORBIT registers a per-user `HKCU\Software\Microsoft\Windows\CurrentVersion\Run\ORBIT_AI` entry launching cleanly with `--startup` (no terminal window, no admin privileges, single-instance protected).
- **Offline Behavior:** Offline Vosk wake-word (`"Hey ORBIT"`), local time/date/help queries, local desktop commands (`open chrome`, `open file explorer`, `open vs code`, `take screenshot`, `system info`), and local Windows SAPI TTS work without internet. Online Gemini chat / Gemini Live clearly inform you when an internet connection is required.
- **ChatGPT-Style Conversation & Clear Chat:** User messages appear on the right and ORBIT AI responses appear on the left with readable paragraphs, inline code formatting, timestamps, auto-scroll, **New Chat** (preserves memories), and **Clear Chat** (clears visible UI, SQLite chat history, audio playback, and active turns cleanly without deleting settings).

---

## Running Automated Tests

All tests use isolated temporary directories and mocked provider/hardware harnesses cleanly separated from your live Windows Credential Manager keys and local database (`tests/conftest.py`):

```powershell
.\.venv\Scripts\python.exe -m pytest -v
```

---

## Known Limitations & Privacy Notes

- **Windows Only for Native Automation & Vault:** Windows Credential Manager (`advapi32.dll`), HKCU startup registration, SAPI TTS, and Win32 UI Automation target Windows 10/11 (x64) only.
- **UI-Locked & Protected Windows:** Elevated (Administrator) Windows apps, UAC prompts, DRM-protected frames, or anti-bot/CAPTCHA gates cannot and will not be bypassed by desktop automation.
- **Internet vs. Offline Scope:** Cloud Gemini reasoning, Gemini Live real-time audio, and optional Edge Neural TTS require internet access (and a user-supplied Gemini API key for Gemini). Offline wake word (`"Hey ORBIT"`), local Vosk transcription, local Windows SAPI TTS, and built-in desktop commands work offline, or you can configure local Ollama.
- **Upstream Gemini Availability & Latency:** Real-time response latency depends on upstream Gemini service health (`429`/`503` transient errors retry briefly) and network conditions.
- **First-Time Offline Speech Setup:** The `~40 MB` Vosk English model is not committed to Git or forced into the base installer; ORBIT downloads it on demand into `%LOCALAPPDATA%\ORBIT-AI\models\`.

## Packaging & Windows Installer

Ready to distribute ORBIT AI as a standalone Windows application (`PyInstaller --onedir` + `Inno Setup`) without requiring end users to install Python? Ready-to-use specs and security checks are provided in [`packaging/orbit_ai.spec`](packaging/orbit_ai.spec), [`packaging/installer.iss`](packaging/installer.iss), and [docs/PACKAGING.md](docs/PACKAGING.md).

---

## Troubleshooting

| Symptom | Likely Cause & Fix |
|---|---|
| **"ORBIT AI is already running."** | Single-instance mutex (`Local\ORBIT_AI_SINGLE_INSTANCE_MUTEX`) detected an active ORBIT AI window. Bring the existing window to focus or wait a few seconds after closing it before relaunching. |
| **Gemini returns `404 NOT_FOUND` for an older model** | Older models (such as deprecated previews) may be unavailable to newer API keys. Keep the default `gemini-3.5-flash-lite` or run **Test Connection** in Settings to populate currently available models. |
| **Gemini returns `429` or `503` error** | API quota/rate limit reached or transient preview model load. Wait briefly and retry, switch to `gemini-3.5-flash-lite`, or enable local Ollama fallback. |
| **Offline Voice says Vosk model missing** | Open **Settings → Voice Settings** and download `vosk-model-small-en-us-0.15` into `%LOCALAPPDATA%\ORBIT-AI\models\`, or ensure internet access for the one-time download. |
| **No microphone audio captured** | Check Windows **Settings → Privacy & security → Microphone** permissions for desktop apps, click **Refresh** next to **Microphone Device** in ORBIT AI Settings, and run **Test Microphone**. |
| **Need a clean runtime data reset** | Close ORBIT AI and inspect/back up `%LOCALAPPDATA%\ORBIT-AI\data\orbit_ai.db` and `%LOCALAPPDATA%\ORBIT-AI\logs\orbit_ai.log`. API keys remain safely in Windows Credential Manager until cleared from Settings. |

---

## Project Structure

```text
ORBIT-AI/
├── main.py
├── requirements.txt
├── README.md
├── CONTRIBUTING.md
├── CODE_OF_CONDUCT.md
├── SECURITY.md
├── THIRD_PARTY_NOTICES.md
├── LICENSE
├── .gitignore
├── config/
│   ├── __init__.py
│   └── settings.py
├── core/
│   ├── __init__.py
│   ├── app_controller.py
│   ├── event_manager.py
│   ├── state.py
│   └── task_context.py
├── database/
│   ├── __init__.py
│   └── db_manager.py
├── services/
│   ├── __init__.py
│   ├── ai_engine.py
│   ├── ai_provider.py
│   ├── audio_manager.py
│   ├── audio_state.py
│   ├── clipboard_service.py
│   ├── context_manager.py
│   ├── desktop_agent_service.py
│   ├── desktop_automation_service.py
│   ├── gemini_live_service.py
│   ├── gemini_provider.py
│   ├── intent_detector.py
│   ├── logging_service.py
│   ├── memory_manager.py
│   ├── neural_tts_provider.py
│   ├── ollama_provider.py
│   ├── openai_provider.py
│   ├── permission_service.py
│   ├── quick_actions_service.py
│   ├── screen_perception_service.py
│   ├── security_service.py
│   ├── speech_to_text.py
│   ├── terminal_project_service.py
│   ├── text_to_speech.py
│   ├── tool_registry.py
│   ├── update_service.py
│   ├── user_input_monitor.py
│   ├── visual_grounding_service.py
│   ├── visual_mouse_service.py
│   ├── voice_controller.py
│   ├── wake_word_service.py
│   ├── whatsapp_service.py
│   └── windows_control_service.py
├── ui/
│   ├── __init__.py
│   ├── main_window.py
│   ├── theme.py
│   └── components/
│       ├── __init__.py
│       ├── about_page.py
│       ├── ai_core.py
│       ├── command_input.py
│       ├── conversation_panel.py
│       ├── execution_overlay.py
│       ├── memory_dialog.py
│       ├── onboarding_wizard.py
│       ├── quick_actions.py
│       ├── settings_page.py
│       ├── sidebar.py
│       ├── splash_screen.py
│       ├── status_panel.py
│       └── voice_visualizer.py
├── assets/
│   ├── icons/
│   │   ├── orbit_logo.ico
│   │   ├── orbit_logo.svg
│   │   └── orbit_logo_icon.png
│   └── images/
│       ├── .gitkeep
│       ├── installer_wizard.bmp
│       ├── installer_wizard_small.bmp
│       ├── orbit_logo_mark.png
│       ├── orbit_logo_original.png
│       ├── orbit_logo_splash.png
│       ├── orbit_logo_square.png
│       ├── orbit_logo_transparent.png
│       ├── orbit_logo_transparent_sm.png
│       ├── orbit_logo_wordmark.png
│       └── orbit_mark_original.png
├── docs/
│   ├── ARCHITECTURE.md
│   ├── PACKAGING.md
│   └── images/
│       ├── dashboard.png
│       ├── onboarding-gemini.png
│       ├── onboarding-startup.png
│       ├── onboarding-welcome.png
│       ├── settings-gemini.png
│       ├── settings-general.png
│       ├── settings-startup.png
│       └── settings-updates.png
├── packaging/
│   ├── orbit_ai.spec
│   └── installer.iss
└── tests/
    ├── conftest.py
    ├── test_ai_part4.py
    ├── test_branding.py
    ├── test_database.py
    ├── test_gemini_provider.py
    ├── test_part5_1_windows_control.py
    ├── test_part5_2_media_and_email.py
    ├── test_part6_desktop_whatsapp_chat.py
    ├── test_part7_2_automation.py
    ├── test_part7_3_reliability.py
    ├── test_part7_4_live_reliability.py
    ├── test_part7_5_reliability.py
    ├── test_part8_trusted_automation.py
    ├── test_part9_wake_word_reliability.py
    ├── test_phase12_fixes.py
    ├── test_phase13_desktop_voice.py
    ├── test_phase14_browser_interaction.py
    ├── test_phase5_gemini_live.py
    ├── test_phase6_stability.py
    ├── test_phase7_desktop_experience.py
    ├── test_settings.py
    ├── test_skydive_phase1.py
    ├── test_startup.py
    ├── test_ui_part2.py
    ├── test_ui_simplification_and_voice_reliability.py
    ├── test_v050_ux.py
    ├── test_visible_desktop_default.py
    ├── test_visual_phase2.py
    ├── test_voice_echo_and_interruption.py
    ├── test_voice_part3.py
    └── test_voice_quality.py
```

---

## Community, Security & License

- [Contributing Guidelines](CONTRIBUTING.md)
- [Code of Conduct](CODE_OF_CONDUCT.md)
- [Security Policy](SECURITY.md)
- [Third-Party Notices](THIRD_PARTY_NOTICES.md)
- ORBIT AI source code is licensed under the [MIT License](LICENSE). Standalone Windows binaries bundle unmodified third-party runtime libraries under their respective open-source licenses (including LGPL-3.0, Apache-2.0, BSD, MIT, and MPL-2.0).

---

## Future Roadmap

- **Signed Windows Releases & CI Verification:** Authenticode-signed installer binaries, automated GitHub Actions test & secret-scan workflows, and optional offline installer variant pre-bundling the Vosk English model.
- **Expanded Multimodal & Multi-App Connectors:** Broader local plugin/connector ecosystem respecting `WindowsCredentialStore` and explicit `WAITING_FOR_APPROVAL` gates.
