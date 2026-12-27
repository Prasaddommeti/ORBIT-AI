# Security Policy

## Supported Versions

| Version | Status | Notes |
|---|---|---|
| `0.4.x` (`master`) | Supported | Current desktop release baseline (Parts 1–4 + Google Gemini integration) |
| `< 0.4.0` | Unsupported | Please upgrade to the latest release |

---

## Security Architecture Highlights

ORBIT AI is designed with defense-in-depth for local Windows desktop usage:

1. **Zero Plaintext Credential Persistence**:
   - API keys (Google Gemini, OpenAI-compatible endpoints) are stored exclusively in **Windows Credential Manager** (`advapi32.dll` via `WindowsCredentialStore`) or ephemeral process environment variables.
   - `DatabaseManager` and `is_sensitive_key()` actively reject writing secret key names (`api_key`, `password`, `token`, `secret`) into SQLite `app_settings`.
2. **Automatic Log Redaction**:
   - `sanitize_log_message()` masks `api_key=...`, `Bearer ...`, `sk-...`, `AIza...`, and `AQ....` credential patterns before writing to rotating log files (`%LOCALAPPDATA%\ORBIT-AI\logs\orbit_ai.log`) or stderr.
3. **Memory Privacy Guard**:
   - `contains_sensitive_content()` prevents passwords, API keys, and sensitive phrases from being stored in long-term SQLite `memories`.
4. **Tool Execution Allow-List & Approval Gate**:
   - AI tool calls are routed exclusively through `ToolRegistry` (`get_system_info`, `open_browser`, `open_file_explorer`, `take_screenshot`, `save_memory`).
   - Sensitive actions require user approval via `AppState.WAITING_FOR_APPROVAL`. ORBIT AI never executes unrestricted model-generated shell commands.
5. **Local-First Audio & Privacy**:
   - Speech recognition defaults to offline **Vosk** processing, never activates on startup without user action, and does not retain raw recordings on disk.

---

## Reporting a Vulnerability

Please **do not** disclose security vulnerabilities in public GitHub issues, pull requests, or discussions.

When reporting a vulnerability privately (e.g., via **GitHub Security Advisories** once the repository is hosted):

1. Describe the component affected (e.g., `services/security_service.py`, `services/tool_registry.py`, `database/db_manager.py`, installer/packaging).
2. Provide minimal reproduction steps or proof-of-concept without including real personal API keys or private user data.
3. Mention the Python version, Windows version, and ORBIT AI commit/version tested.

Maintainers will acknowledge valid reports, assess impact, and prepare a fix before coordinated disclosure.

---

## User Best Practices

- Never paste API keys into conversation chat prompts; configure them only in **Settings → AI Configuration & Memory**.
- Revoke and rotate API keys immediately if you suspect accidental exposure outside Windows Credential Manager.
- Keep your local `%LOCALAPPDATA%\ORBIT-AI\` data directory protected by your Windows user account.
