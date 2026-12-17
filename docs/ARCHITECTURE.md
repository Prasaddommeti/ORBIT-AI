# ORBIT AI — Architecture Overview (Part 1)

## Design Principles

ORBIT AI is structured as a modular native Windows desktop application using **PySide6** and **SQLite**, with strict separation between:

1. **Presentation (`ui/`)**: PySide6 widgets, theme styling, and animated holographic AI Core. Contains zero business logic, database SQL, or security checks.
2. **Orchestration (`core/`)**: `AppController`, `EventManager` (Qt signal bus), and canonical `AppState` lifecycle states.
3. **Persistence (`database/`)**: `DatabaseManager` managing versioned SQLite schemas (`schema_migrations`, `app_settings`, `activity_logs`, `conversations`) using parameterized queries.
4. **Services & Security (`services/`)**: Rotating file/console logging with secret redaction, global exception hook, input validation, Windows single-instance mutex guard, and credential storage interfaces.
5. **Configuration (`config/`)**: Central `AppSettings` resolving per-user `%LOCALAPPDATA%\ORBIT-AI` directories dynamically without hardcoded user paths or plaintext secrets.

## Directory Layout Improvements

Compared to the baseline blueprint, the following focused files were separated to avoid oversized modules and maintain clear security boundaries:

- `core/state.py`: Dedicated `AppState` enum and display metadata.
- `services/security_service.py`: Input validation, log redaction, single-instance guard, and `CredentialStoreInterface` kept strictly outside UI modules.
- `ui/components/ai_core.py`: Dedicated `QPainter`-based animated holographic AI core widget.
- `ui/components/conversation_panel.py`: Dedicated scrollable conversation feed widget.
- `tests/conftest.py`: Shared Qt and isolated temporary data-directory fixtures.

## Application State Machine

Supported states in `core/state.py`:

- `INITIALIZING` (active in Part 1)
- `IDLE` (active in Part 1)
- `LISTENING` (reserved for Part 3 Voice Engine)
- `THINKING` (active in Part 1)
- `EXECUTING` (reserved for Part 5 Desktop Automation)
- `WAITING_FOR_APPROVAL` (reserved for Part 5 Approval Gate)
- `COMPLETED` (reserved for Part 5)
- `ERROR` (active in Part 1)

## Integration Boundaries for Parts 2–10

- **Part 2 (Advanced Futuristic UI)**: Extends `ui/components/` and `ui/theme.py` without touching persistence or security layers.
- **Part 3 (Voice Engine & Wake Word)**: Attaches an implementation of `VoiceEngineBoundary` to `AppController.voice_engine`.
- **Part 4 (AI Reasoning Engine)**: Attaches an implementation of `ReasoningEngineBoundary` to `AppController.reasoning_engine`, retrieving API credentials via `CredentialStoreInterface` (Windows Credential Manager).
- **Part 5 (Windows Desktop Automation)**: Connects an approval-gated execution service that transitions through `WAITING_FOR_APPROVAL` -> `EXECUTING` -> `COMPLETED`.
- **Parts 6–7 (Messaging & API Hub)**: Implemented as independent modules under `services/` or `integrations/`, consuming `CredentialStoreInterface` and `EventManager`.
- **Part 8 (Memory & Personalization)**: Adds versioned SQLite migrations (`version >= 2`) inside `DatabaseManager`.
- **Part 9–10 (Coding Assistant, Security & Packaging)**: Adds capability modules, expanded test coverage, and Windows installer packaging.
