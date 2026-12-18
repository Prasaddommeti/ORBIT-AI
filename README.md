# ORBIT AI

**Tagline:** *Your AI. Your Desktop. Your Universe.*

ORBIT AI is a native Windows 10 / Windows 11 desktop AI assistant built with Python and PySide6.  
This repository currently implements **Part 1 (Project Foundation)**, **Part 2 (Futuristic UI)**, and **Part 3 (Voice Intelligence & Speech Interface)**.

---

## Implemented Features (Parts 1–3)

- **Native Windows Desktop Window (`PySide6`)**:
  - Visible application window with taskbar presence, minimize/maximize/restore/close controls, and responsive resizing.
  - Single-instance Windows mutex guard to prevent accidental duplicate instances.
- **Futuristic Dark Orbital UI**:
  - Header with ORBIT AI branding, SVG logo, live system status badge, and Settings shortcut.
  - Multi-ring animated holographic AI Core with micro-particles and distinct visual animations for all `AppState` states (`IDLE`, `LISTENING`, `THINKING`, `EXECUTING`, `WAITING_FOR_APPROVAL`, `COMPLETED`, `ERROR`).
  - Automatic animation pause when minimized or toggled off in Settings.
  - Navigation Sidebar (`Dashboard`, `Conversation`, `Activity`, `Integrations`, `Settings`) with smooth page transitions.
  - Dashboard **Quick Actions** (`Open Browser`, `Open File Explorer`, `Open VS Code`, `Take Screenshot`, `System Information`) backed by safe Windows operations.
  - Live **System Health** telemetry (Windows RAM, Disk, OS & CPU cores) alongside system notifications and recent activity.
- **Voice Intelligence & Speech Interface (Part 3)**:
  - **Speech-to-Text:** Offline-first recognition via **Vosk** (`vosk-model-small-en-us-0.15` stored in `%LOCALAPPDATA%\ORBIT-AI\models`) plus optional explicit online recognition via Google Speech (`SpeechRecognition`) with no hardcoded keys.
  - **Text-to-Speech:** Native Windows `QtTextToSpeech` (`winrt` / `sapi`) with voice selection, speed (`0.5x–2.0x`), volume (`0–100%`), Stop Speaking control, and overlap prevention.
  - **Voice Controls & Continuous Voice Mode:** Explicit `Start Listening` / `Stop Listening`, `Cancel Recording`, `Voice Mode` toggle, live 18-bar audio-level waveform visualizer, and review-before-send dictation.
  - **Voice Settings & Hardware Tests:** Select microphone input device, select TTS voice, adjust speed/volume, test microphone live, and test voice output.
  - **Privacy Safeguards:** Never records automatically at startup or when Voice Mode is off; keeps audio in memory only without uploading unless Online STT is explicitly selected.
- **SQLite Persistence, Logging & Security Boundaries**:
  - Automatically initialized in `%LOCALAPPDATA%\ORBIT-AI\data\orbit_ai.db` with schema versioning and parameterized queries.
  - Rotating file logging (`%LOCALAPPDATA%\ORBIT-AI\logs\orbit_ai.log`) with credential pattern redaction and global unhandled exception handling.

---

## Requirements

- Windows 10 or Windows 11
- Python **3.11+** (tested on Python 3.13.1)
- Git

---

## Python Environment Setup & Installation

```powershell
# 1. Navigate to the project root
cd ORBIT-AI

# 2. Create a virtual environment
python -m venv .venv

# 3. Activate the virtual environment
.\.venv\Scripts\Activate.ps1

# 4. Install dependencies
pip install -r requirements.txt
```

---

## Launch ORBIT AI

With the virtual environment activated:

```powershell
python main.py
```

Or directly via the virtual environment interpreter:

```powershell
.\.venv\Scripts\python.exe main.py
```

---

## Run Automated Tests

```powershell
.\.venv\Scripts\python.exe -m pytest -v
```

---

## Project Architecture

```text
ORBIT-AI/
├── main.py
├── requirements.txt
├── README.md
├── .gitignore
├── LICENSE
├── config/
│   ├── __init__.py
│   └── settings.py
├── core/
│   ├── __init__.py
│   ├── app_controller.py
│   ├── event_manager.py
│   └── state.py
├── ui/
│   ├── __init__.py
│   ├── main_window.py
│   ├── theme.py
│   └── components/
│       ├── __init__.py
│       ├── ai_core.py
│       ├── command_input.py
│       ├── conversation_panel.py
│       ├── quick_actions.py
│       ├── settings_page.py
│       ├── sidebar.py
│       ├── status_panel.py
│       └── voice_visualizer.py
├── database/
│   ├── __init__.py
│   └── db_manager.py
├── services/
│   ├── __init__.py
│   ├── audio_manager.py
│   ├── logging_service.py
│   ├── quick_actions_service.py
│   ├── security_service.py
│   ├── speech_to_text.py
│   ├── text_to_speech.py
│   └── voice_controller.py
├── assets/
│   ├── icons/
│   │   └── orbit_logo.svg
│   └── images/
├── tests/
│   ├── conftest.py
│   ├── test_database.py
│   ├── test_settings.py
│   ├── test_startup.py
│   ├── test_ui_part2.py
│   └── test_voice_part3.py
└── docs/
    └── ARCHITECTURE.md
```

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for detailed component boundaries and state machine documentation.

---

## Future Development Roadmap

- **Part 1:** Project Foundation *(Completed)*
- **Part 2:** Futuristic UI & Interface Upgrade *(Completed)*
- **Part 3:** Voice Intelligence & Speech Interface *(Completed)*
- **Part 4:** AI Reasoning Engine
- **Part 5:** Windows Desktop Automation
- **Part 6:** Gmail, WhatsApp and Messaging Integrations
- **Part 7:** API Integration Hub
- **Part 8:** Memory and Personalization
- **Part 9:** Coding and Productivity Assistant
- **Part 10:** Security, Testing, Installer and GitHub Release

---

## Publishing to GitHub

1. Create an empty repository on GitHub (e.g., `ORBIT-AI`).
2. Add the remote and push from your local repository:

```powershell
git remote add origin https://github.com/<your-username>/ORBIT-AI.git
git branch -M main
git push -u origin main
```

---

## License

MIT License — see [LICENSE](LICENSE).
