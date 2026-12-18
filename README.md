# ORBIT AI

**Tagline:** *Your AI. Your Desktop. Your Universe.*

ORBIT AI is a native Windows 10 / Windows 11 desktop AI assistant built with Python and PySide6.  
This repository currently implements **Part 1 (Project Foundation)**, **Part 2 (Futuristic UI)**, **Part 3 (Voice Intelligence)**, and **Part 4 (AI Brain, Intelligence & Reasoning Engine)**.

---

## Implemented Features (Parts 1–4)

- **Native Windows Desktop Window (`PySide6`)**:
  - Visible application window with taskbar presence, minimize/maximize/restore/close controls, and responsive resizing.
  - Single-instance Windows mutex guard to prevent accidental duplicate instances.
- **Futuristic Dark Orbital UI & Dashboard**:
  - Animated holographic AI Core with micro-particles and all 7 `AppState` visuals (`IDLE`, `LISTENING`, `THINKING`, `EXECUTING`, `WAITING_FOR_APPROVAL`, `COMPLETED`, `ERROR`).
  - Navigation Sidebar (`Dashboard`, `Conversation`, `Activity`, `Integrations`, `Settings`), multi-theme selector, Quick Actions, and live Windows System Health telemetry.
- **Voice Intelligence & Speech Interface (Part 3)**:
  - Offline-first Vosk speech-to-text + optional explicit online Google Speech, native Windows `QtTextToSpeech` (`winrt`/`sapi`), continuous Voice Mode, and 18-bar waveform visualizer.
- **AI Brain, Reasoning, Memory & Tools (Part 4 + Gemini Integration)**:
  - **Hybrid Provider Architecture:** Google Gemini primary provider via the official `google-genai` SDK (`gemini-3.5-flash-lite` default with selectable Gemini models), plus OpenAI / OpenAI-compatible SSE streaming provider and local Ollama NDJSON streaming provider with automatic fallback when configured and reachable.
  - **Secure Credential Storage:** API keys stored in Windows Credential Manager (`advapi32.dll`) or environment variables (`ORBIT_AI_GEMINI_API_KEY` / `GEMINI_API_KEY` / `GOOGLE_API_KEY`, `ORBIT_AI_OPENAI_API_KEY` / `OPENAI_API_KEY`) — never hardcoded or saved in plaintext SQLite/logs.
  - **Streaming & Cancellation:** Non-blocking `QThread` streaming directly into the Conversation panel with instant `Cancel AI` support.
  - **Short-Term & Long-Term Memory:** Bounded conversational context plus SQLite `memories` table (`schema v2`) with user-approved saving and full `MemoryManagerDialog` inspection/edit/delete UI.
  - **Intent Detection & Allow-Listed Tools:** `IntentDetector` + `ToolRegistry` (`get_system_info`, `open_browser`, `open_file_explorer`, `take_screenshot`, `save_memory`) with `WAITING_FOR_APPROVAL` confirmation prompts and zero arbitrary shell execution.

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
│       ├── memory_dialog.py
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
│   ├── ai_engine.py
│   ├── ai_provider.py
│   ├── audio_manager.py
│   ├── context_manager.py
│   ├── gemini_provider.py
│   ├── intent_detector.py
│   ├── logging_service.py
│   ├── memory_manager.py
│   ├── ollama_provider.py
│   ├── openai_provider.py
│   ├── quick_actions_service.py
│   ├── security_service.py
│   ├── speech_to_text.py
│   ├── text_to_speech.py
│   ├── tool_registry.py
│   └── voice_controller.py
├── assets/
│   ├── icons/
│   │   └── orbit_logo.svg
│   └── images/
├── tests/
│   ├── conftest.py
│   ├── test_ai_part4.py
│   ├── test_database.py
│   ├── test_gemini_provider.py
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
- **Part 4:** AI Brain, Intelligence & Reasoning Engine *(Completed)*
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
