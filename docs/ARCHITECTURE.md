# ORBIT AI — Architecture Overview (`v0.4.0`)

## Design Principles

ORBIT AI is structured as a modular native Windows desktop application built with **Python 3.11+**, **PySide6 (Qt6)**, and **SQLite**, maintaining strict separation between:

1. **Presentation (`ui/`)**: PySide6 widgets, theme styling (`dark_orbital`, `midnight_cyan`, `deep_cobalt`), `QPainter` holographic AI Core, 18-bar voice waveform visualizer, Conversation panel, Quick Actions, Memory Manager dialog, and Settings page. Contains zero SQL queries, credential storage logic, or unsafe OS execution.
2. **Orchestration (`core/`)**: `AppController`, `EventManager` (Qt signal bus), and canonical `AppState` lifecycle states coordinating UI, voice, AI reasoning, tools, and storage cleanly.
3. **Persistence (`database/`)**: `DatabaseManager` managing versioned SQLite schemas (`schema_migrations`, `app_settings`, `activity_logs`, `conversations`, and `memories` at `schema v2`) using parameterized queries and WAL journaling.
4. **Services & Security (`services/`)**:
   - **AI Reasoning (`ai_engine.py`, `gemini_provider.py`, `openai_provider.py`, `ollama_provider.py`, `ai_provider.py`, `context_manager.py`, `memory_manager.py`, `intent_detector.py`, `tool_registry.py`)**: Hybrid streaming reasoning on background `QThread` workers (`_AIWorker`, `_ConnectionTestWorker`) with Google Gemini (`google-genai`) primary support, OpenAI-compatible SSE support, local Ollama NDJSON support, structured intent detection, and allow-listed tool execution.
   - **Voice Intelligence (`audio_manager.py`, `speech_to_text.py`, `text_to_speech.py`, `voice_controller.py`)**: Non-blocking microphone capture, offline Vosk STT + optional explicit online Google Speech, native Windows `QtTextToSpeech`, and continuous Voice Mode.
   - **Security & Runtime Safety (`security_service.py`, `logging_service.py`, `quick_actions_service.py`)**: Input sanitization, secret redaction in logs (`api_key`, `Bearer`, `sk-`, `AIza`, `AQ.`), single-instance Win32 mutex guard (`Local\ORBIT_AI_SINGLE_INSTANCE_MUTEX`), Windows Credential Manager integration (`WindowsCredentialStore` via `advapi32.dll`), rotating log files, and safe Win32 quick actions / HKCU startup registration.
5. **Configuration (`config/`)**: Central `AppSettings` and `AIProviderConfig` resolving per-user `%LOCALAPPDATA%\ORBIT-AI` directories dynamically (or `ORBIT_AI_DATA_DIR`) without hardcoded developer paths or plaintext secrets.

---

## Application State Machine (`core/state.py`)

All states are active and wired to both the central AI Core animation and header/status badges:

| State | Visual Color / Mode | Usage |
|---|---|---|
| `INITIALIZING` | Deep orbital pulse | Startup initialization |
| `IDLE` | Calm blue orbital glow | Standing by (`ONLINE / IDLE`) |
| `LISTENING` | Cyan pulsing ring | Active microphone dictation or Voice Mode |
| `THINKING` | Rotating dual-ring shimmer | STT decoding or AI reasoning/streaming |
| `EXECUTING` | Electric-blue active spin | Speaking TTS output or executing allow-listed tools |
| `WAITING_FOR_APPROVAL` | Amber warning ring | Confirming user approval for sensitive tool requests |
| `COMPLETED` | Crisp cyan/blue flash | Action or voice interaction completed |
| `ERROR` | Red alert pulse | Recoverable audio, database, or AI provider error |

---

## Data & Credential Storage Boundaries

- **Non-Secret Settings, History & Memory**: Stored per-user under `%LOCALAPPDATA%\ORBIT-AI\data\orbit_ai.db` (`app_settings`, `conversations`, `activity_logs`, `memories`). `DatabaseManager` explicitly blocks sensitive key names and credential patterns from plaintext persistence.
- **API Keys**: Stored securely in **Windows Credential Manager** under target names `ORBIT-AI/gemini_api_key` and `ORBIT-AI/openai_api_key` (or resolved from process environment variables). Never written to SQLite or log files.
- **Logs**: Rotating file logs under `%LOCALAPPDATA%\ORBIT-AI\logs\orbit_ai.log` with `sanitize_log_message()` filtering.
- **Offline Speech Models**: Stored under `%LOCALAPPDATA%\ORBIT-AI\models\` (downloaded on demand by the user).

---

## Planned Future Roadmap Boundaries (Parts 5–10)

- **Part 5 (Windows Desktop Automation)**: Approval-gated multi-step desktop automation building on `ToolRegistry` and `AppState.WAITING_FOR_APPROVAL`.
- **Parts 6–7 (Messaging & API Integration Hub)**: Gmail, WhatsApp, and extensible connector plugins consuming `WindowsCredentialStore` and `EventManager`.
- **Part 8 (Advanced Memory & Personalization)**: Expanded semantic retrieval on top of SQLite `schema >= 2`.
- **Parts 9–10 (Coding Assistant & Signed Releases)**: Productivity workflows and signed Windows installer pipelines (see [PACKAGING.md](PACKAGING.md)).
