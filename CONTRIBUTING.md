# Contributing to ORBIT AI

Thank you for your interest in contributing to **ORBIT AI** (*Your AI. Your Desktop. Your Universe.*).

ORBIT AI is built as a modular, privacy-conscious, native Windows 10/11 desktop assistant using Python and PySide6. We welcome bug fixes, documentation improvements, test additions, UI polish, and well-scoped feature contributions.

---

## Getting Started

1. **Fork & clone** the repository locally:
   ```powershell
   git clone <repository-url>
   cd ORBIT-AI
   ```
2. **Create a Python 3.11+ virtual environment** and install dependencies:
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   ```
3. **Run the existing test suite** to establish a clean baseline:
   ```powershell
   .\.venv\Scripts\python.exe -m pytest -v
   ```
4. **Launch ORBIT AI locally**:
   ```powershell
   .\.venv\Scripts\python.exe main.py
   ```

---

## Development Principles & Architecture Rules

- **Keep UI Separate from Business Logic & Security**:
  - `ui/` widgets handle layout, signals, and rendering only.
  - Database queries belong in `database/db_manager.py` using parameterized SQL.
  - Input validation, secret redaction, mutex guards, and Windows Credential Manager access belong in `services/security_service.py`.
- **Use Qt Signals/Slots & Worker Threads**: Never block the PySide6 main UI thread with network calls, model inference, or audio I/O.
- **No Fake Implementations**: Do not introduce placeholder buttons or simulated features claiming real AI reasoning, voice capture, or desktop execution.
- **Preserve Existing Parts**: Contributions must keep Parts 1–4 working cleanly (dashboard, 7 `AppState` core states, SQLite migrations, Vosk/TTS voice pipeline, memory manager, and hybrid AI providers).

---

## Security & Privacy Rules (Mandatory)

- **Never commit secrets**: Do not commit `.env`, API keys (`AIza...`, `AQ....`, `sk-...`), tokens, `.db` files, log files, or `.venv/`.
- **Keep API keys out of SQLite & logs**: Store credentials solely via `WindowsCredentialStore` (`ORBIT-AI/*` in Windows Credential Manager) or process environment variables.
- **Never execute arbitrary LLM-generated shell commands**: All AI-invocable actions must go through `services/tool_registry.py` with explicit argument validation, allow-listing, and `WAITING_FOR_APPROVAL` confirmation gates where applicable.
- **Test Isolation**: Keep tests hermetic using [tests/conftest.py](tests/conftest.py) (`ORBIT_AI_DATA_DIR` temporary directories and `ORBIT_AI_CREDENTIAL_NAMESPACE` isolation).

---

## Pull Request Checklist

- [ ] Code includes clear type hints and concise docstrings.
- [ ] New behavior is covered by automated `pytest` tests (mock external network/audio hardware cleanly in unit tests).
- [ ] Existing full test suite passes (`.\.venv\Scripts\python.exe -m pytest -v`).
- [ ] Application launches cleanly (`.\.venv\Scripts\python.exe main.py`) with no console/log errors.
- [ ] No personal file paths, test artifacts, or secrets are staged (`git status` / `git diff`).
- [ ] Documentation (`README.md`, `docs/`) is updated if user-facing behavior or setup changes.
