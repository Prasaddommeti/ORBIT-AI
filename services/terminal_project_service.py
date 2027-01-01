"""Safe Windows Terminal launcher, dynamic project discovery, and startup verification (Part 6)."""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from services.automation_state import AutomationState
from services.logging_service import get_logger
from services.windows_control_service import SafeFileManager

_BLOCKED_COMMAND_PATTERNS = (
    re.compile(r"\b(?:format|diskpart|bcdedit|sfc|dism|shutdown|restart-computer|stop-computer)\b", re.I),
    re.compile(r"\b(?:reg\s+delete|net\s+user|net\s+localgroup)\b", re.I),
    re.compile(r"\b(?:rm\s+-rf|del\s+/s|rd\s+/s|rmdir\s+/s)\s+[\"']?(?:[a-z]:\\?$|c:\\windows|c:\\program\s*files)", re.I),
    re.compile(r"\bremove-item\b.*-recurse.*[\"']?(?:[a-z]:\\?$|c:\\windows|c:\\program\s*files)", re.I),
    re.compile(r"\binvoke-expression\b|\biex\b.*downloadstring", re.I),
)

_SKIP_SCAN_DIRS = frozenset(
    {
        "node_modules",
        ".git",
        ".venv",
        "venv",
        "__pycache__",
        ".next",
        ".nuxt",
        "dist",
        "build",
        "appdata",
        "windows",
        "program files",
        "program files (x86)",
        "programdata",
        "$recycle.bin",
    }
)

_SAFE_STARTUP_COMMAND_RE = re.compile(
    r"^(?:npm\s+run\s+(?:dev|start|serve)|npm\s+start|"
    r"pnpm\s+(?:run\s+)?(?:dev|start)|yarn\s+(?:dev|start)|"
    r"python\s+(?:manage\.py\s+runserver|app\.py|main\.py|server\.py)|"
    r"uvicorn\s+[A-Za-z0-9_.:-]+(?:\s+--reload)?|"
    r"flask\s+run)$",
    re.I,
)


@dataclass(frozen=True, slots=True)
class ProjectStartupSpec:
    """Detected runnable command and metadata for a software project."""

    project_dir: Path
    kind: str  # node | python | docker | unknown
    command: str
    port_hint: int | None = None
    source: str = ""


@dataclass(frozen=True, slots=True)
class TerminalActionResult:
    """Structured result of opening Windows Terminal / PowerShell, executing a command, or launching a project."""

    success: bool
    action: str
    message: str
    details: dict[str, Any] = field(default_factory=dict)
    automation_state: str = ""

    @property
    def resolved_automation_state(self) -> AutomationState:
        raw = str(self.automation_state or self.details.get("automation_state") or "").strip().upper()
        if raw in {s.value for s in AutomationState}:
            return AutomationState(raw)
        return AutomationState.SUCCESS if self.success else AutomationState.FAILED


def _find_terminal_executable() -> tuple[str, str] | None:
    """Locate Windows Terminal (wt.exe) first, falling back to Windows PowerShell."""
    wt = shutil.which("wt") or shutil.which("wt.exe")
    if wt and Path(wt).exists():
        return ("wt", str(Path(wt)))
    local_wt = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WindowsApps" / "wt.exe"
    if str(local_wt) and local_wt.exists():
        return ("wt", str(local_wt))

    pwsh = shutil.which("pwsh") or shutil.which("powershell") or shutil.which("powershell.exe")
    if pwsh and Path(pwsh).exists():
        return ("powershell", str(Path(pwsh)))
    sys_ps = Path(os.environ.get("WINDIR", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    if sys_ps.exists():
        return ("powershell", str(sys_ps))
    return None


def _default_project_search_roots(extra_roots: list[Path] | None = None) -> list[Path]:
    home = Path.home()
    candidates: list[Path] = []
    if extra_roots:
        candidates.extend(extra_roots)
    env_roots = os.environ.get("ORBIT_AI_PROJECT_ROOTS", "").strip()
    if env_roots:
        for part in env_roots.split(os.pathsep):
            if part.strip():
                candidates.append(Path(part.strip()).expanduser())
    candidates.extend(
        [
            Path.cwd(),
            Path.cwd().parent,
            home / ".gemini" / "antigravity" / "scratch",
            home / "Desktop",
            home / "Documents",
            home / "Downloads",
            home / "Projects",
            home / "projects",
            home / "source" / "repos",
            home / "OneDrive" / "Desktop",
            home / "OneDrive" / "Documents",
            home,
        ]
    )
    unique: list[Path] = []
    seen: set[str] = set()
    for p in candidates:
        try:
            rp = p.resolve()
        except OSError:
            continue
        key = str(rp).lower()
        if key not in seen and rp.exists() and rp.is_dir():
            seen.add(key)
            unique.append(rp)
    return unique


def _looks_like_project_dir(path: Path) -> bool:
    markers = (
        "package.json",
        "pyproject.toml",
        "requirements.txt",
        "manage.py",
        "main.py",
        "app.py",
        "vite.config.ts",
        "vite.config.js",
        "next.config.js",
        "next.config.mjs",
    )
    if any((path / m).exists() for m in markers):
        return True
    for sub in ("frontend", "backend", "client", "server", "app", "web"):
        sub_dir = path / sub
        if sub_dir.is_dir() and ((sub_dir / "package.json").exists() or (sub_dir / "main.py").exists()):
            return True
    return False


def _probe_local_port(port: int, host: str = "127.0.0.1", timeout: float = 0.25) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _probe_http_server(port: int, host: str = "127.0.0.1", timeout: float = 0.8) -> tuple[bool, int, str]:
    """Send a local HTTP GET probe and return (responding_ok, status_code, snippet)."""
    url = f"http://{host}:{port}/"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "ORBIT-AI-HealthCheck/1.0"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            code = int(getattr(resp, "status", 200) or 200)
            body = resp.read(2048).decode("utf-8", errors="ignore")
            return (200 <= code < 500), code, body
    except urllib.error.HTTPError as exc:
        code = int(getattr(exc, "code", 0) or 0)
        return (200 <= code < 500), code, ""
    except Exception:
        return False, 0, ""


def _powershell_single_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


class TerminalProjectService:
    """Safely discovers local development projects, opens a real terminal window, and verifies startup."""

    def __init__(
        self,
        file_manager: SafeFileManager | None = None,
        extra_search_roots: list[Path] | None = None,
        process_spawner: Any | None = None,
    ) -> None:
        self._file_manager = file_manager or SafeFileManager()
        self._extra_roots = list(extra_search_roots or [])
        self._spawner = process_spawner
        self._cancel_event = threading.Event()
        self._logger = get_logger("terminal_project")
        self._state_lock = threading.RLock()
        self._automation_state = AutomationState.IDLE

    @property
    def automation_state(self) -> AutomationState:
        """Return canonical automation state: IDLE, EXECUTING, SUCCESS, or FAILED."""
        with self._state_lock:
            return self._automation_state

    def _set_automation_state(self, state: AutomationState) -> None:
        with self._state_lock:
            self._automation_state = state

    def reset_automation_state(self) -> None:
        self._set_automation_state(AutomationState.IDLE)

    @staticmethod
    def _is_blocked_command(command: str) -> str | None:
        """Return a refusal reason if command matches clearly destructive system patterns."""
        cleaned = (command or "").strip()
        if not cleaned:
            return "Command cannot be empty."
        for pattern in _BLOCKED_COMMAND_PATTERNS:
            if pattern.search(cleaned):
                return f"Blocked potentially destructive command matching safety rule ({pattern.pattern})."
        return None

    def execute_command(
        self,
        command: str,
        *,
        shell: str = "powershell",
        cwd: str = "",
        timeout_sec: float = 30.0,
        max_output_chars: int = 8000,
    ) -> TerminalActionResult:
        """Execute a PowerShell or CMD command safely, capturing stdout, stderr, exit code, and timeout."""
        self.reset_cancel()
        self._set_automation_state(AutomationState.EXECUTING)

        clean_cmd = str(command or "").strip()
        blocked_reason = self._is_blocked_command(clean_cmd)
        if blocked_reason:
            self._set_automation_state(AutomationState.FAILED)
            return TerminalActionResult(
                False,
                "execute_command",
                blocked_reason,
                {
                    "command": clean_cmd,
                    "shell": shell,
                    "exit_code": None,
                    "stdout": "",
                    "stderr": blocked_reason,
                    "timed_out": False,
                    "duration_ms": 0.0,
                    "action_status": "PERMISSION_DENIED",
                    "automation_state": AutomationState.FAILED.value,
                },
                automation_state=AutomationState.FAILED.value,
            )

        shell_norm = str(shell or "powershell").strip().lower()
        if shell_norm not in {"powershell", "pwsh", "cmd"}:
            self._set_automation_state(AutomationState.FAILED)
            msg = f"Unsupported shell '{shell}'. Use 'powershell' or 'cmd'."
            return TerminalActionResult(
                False,
                "execute_command",
                msg,
                {
                    "command": clean_cmd,
                    "shell": shell_norm,
                    "stdout": "",
                    "stderr": msg,
                    "exit_code": None,
                    "timed_out": False,
                    "action_status": "ACTION_FAILED",
                    "automation_state": AutomationState.FAILED.value,
                },
                automation_state=AutomationState.FAILED.value,
            )

        work_dir = Path.cwd()
        if cwd and str(cwd).strip():
            raw_cwd = str(cwd).strip()
            candidate = Path(raw_cwd).expanduser()
            if not candidate.is_absolute():
                candidate = Path.home() / raw_cwd
            try:
                resolved_cwd = candidate.resolve(strict=False)
            except OSError as exc:
                self._set_automation_state(AutomationState.FAILED)
                return TerminalActionResult(
                    False,
                    "execute_command",
                    f"Invalid working directory '{raw_cwd}': {exc}",
                    {"command": clean_cmd, "stdout": "", "stderr": str(exc), "exit_code": None, "timed_out": False, "action_status": "ACTION_FAILED", "automation_state": AutomationState.FAILED.value},
                    automation_state=AutomationState.FAILED.value,
                )
            if not resolved_cwd.exists() or not resolved_cwd.is_dir():
                self._set_automation_state(AutomationState.FAILED)
                msg = f"Working directory does not exist: '{resolved_cwd}'."
                return TerminalActionResult(
                    False,
                    "execute_command",
                    msg,
                    {"command": clean_cmd, "cwd": str(resolved_cwd), "stdout": "", "stderr": msg, "exit_code": None, "timed_out": False, "action_status": "TARGET_NOT_FOUND", "automation_state": AutomationState.FAILED.value},
                    automation_state=AutomationState.FAILED.value,
                )
            work_dir = resolved_cwd

        if shell_norm in {"powershell", "pwsh"}:
            ps_exe = (
                shutil.which("pwsh") if shell_norm == "pwsh" else None
            ) or shutil.which("powershell") or shutil.which("powershell.exe")
            if not ps_exe:
                fallback = Path(os.environ.get("WINDIR", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
                ps_exe = str(fallback) if fallback.is_file() else ""
            if not ps_exe:
                self._set_automation_state(AutomationState.FAILED)
                msg = "PowerShell executable was not found on this system."
                return TerminalActionResult(
                    False,
                    "execute_command",
                    msg,
                    {"command": clean_cmd, "shell": shell_norm, "stdout": "", "stderr": msg, "exit_code": None, "timed_out": False, "action_status": "APPLICATION_NOT_AVAILABLE", "automation_state": AutomationState.FAILED.value},
                    automation_state=AutomationState.FAILED.value,
                )
            cmd_argv = [
                ps_exe,
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                clean_cmd,
            ]
            shell_label = "powershell"
        else:
            cmd_exe = os.environ.get("COMSPEC") or shutil.which("cmd") or "cmd.exe"
            cmd_argv = [cmd_exe, "/d", "/c", clean_cmd]
            shell_label = "cmd"

        bounded_timeout = max(0.5, min(120.0, float(timeout_sec)))
        cap = max(200, min(64000, int(max_output_chars)))
        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        started = time.perf_counter()

        try:
            proc = subprocess.Popen(
                cmd_argv,
                cwd=str(work_dir),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                shell=False,
                creationflags=creation_flags,
            )
        except Exception as exc:
            elapsed_ms = round((time.perf_counter() - started) * 1000.0, 1)
            self._set_automation_state(AutomationState.FAILED)
            return TerminalActionResult(
                False,
                "execute_command",
                f"Failed to start {shell_label}: {exc}",
                {
                    "command": clean_cmd,
                    "shell": shell_label,
                    "cwd": str(work_dir),
                    "stdout": "",
                    "stderr": str(exc),
                    "exit_code": None,
                    "timed_out": False,
                    "duration_ms": elapsed_ms,
                    "action_status": "ACTION_FAILED",
                    "automation_state": AutomationState.FAILED.value,
                },
                automation_state=AutomationState.FAILED.value,
            )

        timed_out = False
        try:
            out_raw, err_raw = proc.communicate(timeout=bounded_timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            proc.kill()
            try:
                out_raw, err_raw = proc.communicate(timeout=2.0)
            except Exception:
                out_raw, err_raw = "", ""
        except Exception as exc:
            proc.kill()
            elapsed_ms = round((time.perf_counter() - started) * 1000.0, 1)
            self._set_automation_state(AutomationState.FAILED)
            return TerminalActionResult(
                False,
                "execute_command",
                f"Command execution error: {exc}",
                {
                    "command": clean_cmd,
                    "shell": shell_label,
                    "cwd": str(work_dir),
                    "stdout": "",
                    "stderr": str(exc),
                    "exit_code": proc.returncode,
                    "timed_out": False,
                    "duration_ms": elapsed_ms,
                    "action_status": "ACTION_FAILED",
                    "automation_state": AutomationState.FAILED.value,
                },
                automation_state=AutomationState.FAILED.value,
            )

        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 1)
        stdout_text = (out_raw or "").strip()
        stderr_text = (err_raw or "").strip()
        if len(stdout_text) > cap:
            stdout_text = stdout_text[:cap] + "\n...[truncated]"
        if len(stderr_text) > cap:
            stderr_text = stderr_text[:cap] + "\n...[truncated]"

        exit_code = int(proc.returncode) if proc.returncode is not None else -1
        ok = (not timed_out) and (exit_code == 0)
        final_state = AutomationState.SUCCESS if ok else AutomationState.FAILED
        action_status = "SUCCESS_VERIFIED" if ok else "ACTION_FAILED"
        self._set_automation_state(final_state)

        if timed_out:
            summary = f"Command timed out after {bounded_timeout:.1f}s ({shell_label})."
        elif ok:
            summary = f"Command succeeded (exit code 0, {elapsed_ms:.0f} ms)."
        else:
            summary = f"Command failed with exit code {exit_code} ({elapsed_ms:.0f} ms)."

        output_parts = [summary]
        if stdout_text:
            output_parts.append(f"STDOUT:\n{stdout_text}")
        if stderr_text:
            output_parts.append(f"STDERR:\n{stderr_text}")
        message = "\n\n".join(output_parts)

        self._logger.info(
            "execute_command(%s, exit=%s, timed_out=%s, ms=%.1f, state=%s)",
            shell_label,
            exit_code,
            timed_out,
            elapsed_ms,
            final_state.value,
        )
        return TerminalActionResult(
            ok,
            "execute_command",
            message,
            {
                "command": clean_cmd,
                "shell": shell_label,
                "cwd": str(work_dir),
                "stdout": stdout_text,
                "stderr": stderr_text,
                "exit_code": exit_code,
                "timed_out": timed_out,
                "duration_ms": elapsed_ms,
                "action_status": action_status,
                "automation_state": final_state.value,
            },
            automation_state=final_state.value,
        )

    def cancel(self) -> None:
        self._cancel_event.set()

    def reset_cancel(self) -> None:
        self._cancel_event.clear()

    def discover_project_directory(self, project_name: str) -> Path | None:
        """Dynamically locate a local project directory by name across user and workspace roots."""
        cleaned = re.sub(r"\b(?:project|app|folder|repo|website)\b", "", (project_name or ""), flags=re.I).strip()
        cleaned = cleaned.strip("\"' ")
        if not cleaned:
            return None

        # Direct path check via SafeFileManager if user passed an explicit relative/user path
        as_path = Path(cleaned)
        if as_path.is_absolute() or any(sep in cleaned for sep in ("\\", "/")):
            ok_p, resolved, _err = self._file_manager._resolve_safe_path(cleaned, for_write=False)
            if ok_p and resolved is not None and resolved.exists() and resolved.is_dir():
                return resolved

        norm_target = re.sub(r"[^a-z0-9]", "", cleaned.lower())
        low_target = cleaned.lower()
        roots = _default_project_search_roots(self._extra_roots)
        scored: list[tuple[int, Path]] = []
        visited: set[str] = set()

        def _walk(base: Path, depth: int, bonus: int = 0) -> None:
            if depth > 3 or self._cancel_event.is_set():
                return
            try:
                entries = list(base.iterdir())
            except OSError:
                return
            for entry in entries:
                try:
                    if not entry.is_dir():
                        continue
                except OSError:
                    continue
                name_low = entry.name.lower()
                if name_low in _SKIP_SCAN_DIRS or name_low.startswith("."):
                    continue
                key = str(entry.resolve()).lower()
                if key in visited:
                    continue
                visited.add(key)

                entry_norm = re.sub(r"[^a-z0-9]", "", name_low)
                score = 0
                if name_low == low_target:
                    score = 100
                elif entry_norm == norm_target and norm_target:
                    score = 92
                elif low_target in name_low or (norm_target and norm_target in entry_norm):
                    score = 68
                if score > 0:
                    if _looks_like_project_dir(entry):
                        score += 20
                    scored.append((score + bonus, entry.resolve()))
                _walk(entry, depth + 1, bonus=bonus)

        extra_resolved = {str(p.resolve()).lower() for p in self._extra_roots if p.exists()}
        for root in roots:
            root_bonus = 200 if str(root).lower() in extra_resolved else 0
            _walk(root, 0, bonus=root_bonus)

        if not scored:
            return None
        scored.sort(key=lambda item: (item[0], -len(str(item[1]))), reverse=True)
        return scored[0][1]

    @staticmethod
    def _detect_port_from_files(project_dir: Path, script_body: str = "") -> int | None:
        """Inspect package script commands and Vite/JS dev scripts to determine the configured port."""
        low = script_body.lower()
        explicit_flag = re.search(r"(?:--port|\bport\s*=)\s*(\d{2,5})", low)
        if explicit_flag:
            p = int(explicit_flag.group(1))
            if 1024 <= p <= 65535:
                return p

        script_refs = re.findall(r"(?:node|tsx|ts-node)\s+([A-Za-z0-9_./\\-]+\.(?:mjs|js|ts))", script_body, flags=re.I)
        for rel in script_refs:
            cand = (project_dir / rel).resolve()
            try:
                if cand.is_file():
                    raw = cand.read_text(encoding="utf-8", errors="ignore")[:24000]
                    m = re.search(r"\b(?:const|let|var)?\s*PORT\s*=\s*(?:Number\([^)]*\)\s*\|\|\s*)?(\d{4,5})\b", raw)
                    if not m:
                        m = re.search(r"\.listen\(\s*(\d{4,5})\b", raw)
                    if not m:
                        m = re.search(r"\bport\s*:\s*(\d{4,5})\b", raw)
                    if m:
                        p = int(m.group(1))
                        if 1024 <= p <= 65535:
                            return p
            except OSError:
                continue

        if "vite" in low:
            return 5173
        if "next" in low or "react" in low:
            return 3000

        for rel_cfg in (
            "vite.config.ts",
            "vite.config.js",
            "apps/customer/vite.config.ts",
            "apps/customer/vite.config.js",
            "apps/customer/package.json",
        ):
            cfg_path = project_dir / rel_cfg
            if cfg_path.is_file():
                try:
                    raw = cfg_path.read_text(encoding="utf-8", errors="ignore")[:8000]
                    m = re.search(r"(?:\bport\s*:\s*|--port\s+)(\d{4,5})", raw, flags=re.I)
                    if m:
                        return int(m.group(1))
                    if "vite" in cfg_path.name.lower() or '"vite"' in raw.lower():
                        return 5173
                except OSError:
                    continue
        return None

    def _find_running_project_processes(self, project_dir: Path) -> list[str]:
        """Return matching running node/python process command lines referencing project_dir."""
        dir_str = str(project_dir.resolve()).lower()
        name_low = project_dir.name.lower()
        try:
            proc = subprocess.run(
                [
                    "powershell",
                    "-NoProfile",
                    "-Command",
                    "Get-CimInstance Win32_Process -Filter \"Name='node.exe' OR Name='python.exe' OR Name='vite.exe'\" | "
                    "Select-Object -ExpandProperty CommandLine",
                ],
                capture_output=True,
                text=True,
                timeout=3.0,
                check=False,
            )
            lines = [ln.strip() for ln in (proc.stdout or "").splitlines() if ln.strip()]
            return [
                ln for ln in lines
                if dir_str in ln.lower() or (len(name_low) >= 4 and name_low in ln.lower())
            ]
        except Exception:
            return []

    def detect_running_project_url(self, project_name_or_dir: str | Path) -> dict[str, Any]:
        """Detect whether a project dev server is already listening and return its verified localhost URL."""
        project_dir = (
            Path(project_name_or_dir).resolve()
            if isinstance(project_name_or_dir, Path)
            else self.discover_project_directory(str(project_name_or_dir))
        )
        if project_dir is None:
            return {"running": False, "port": None, "url": "", "http_verified": False}

        spec = self.detect_project_startup(project_dir)
        probe_ports: list[int] = [spec.port_hint] if spec and spec.port_hint else []
        for p in (5173, 5174, 3000, 3001, 8000, 8080):
            if p not in probe_ports:
                probe_ports.append(p)

        running_procs = self._find_running_project_processes(project_dir)
        proj_tok = project_dir.name.lower()
        for port in probe_ports:
            if not _probe_local_port(port):
                continue
            http_ok, status_code, snippet = _probe_http_server(port)
            snippet_matches = bool(proj_tok and proj_tok in snippet.lower())
            if http_ok and (
                (spec and spec.port_hint == port)
                or snippet_matches
                or bool(running_procs)
            ):
                return {
                    "running": True,
                    "port": port,
                    "url": f"http://localhost:{port}",
                    "http_verified": True,
                    "http_status": status_code,
                    "project_dir": str(project_dir),
                }

        default_port = spec.port_hint if spec and spec.port_hint else None
        return {
            "running": False,
            "port": default_port,
            "url": f"http://localhost:{default_port}" if default_port else "",
            "http_verified": False,
            "project_dir": str(project_dir),
        }

    def detect_project_startup(self, project_dir: Path) -> ProjectStartupSpec | None:
        """Inspect package.json, Python entrypoints, or README.md to determine the safe startup command."""
        target = project_dir.resolve()
        pkg_path = target / "package.json"
        if pkg_path.exists():
            try:
                pkg = json.loads(pkg_path.read_text(encoding="utf-8", errors="ignore"))
                scripts = pkg.get("scripts") or {}
                if isinstance(scripts, dict):
                    runner = "npm"
                    if (target / "pnpm-lock.yaml").exists():
                        runner = "pnpm"
                    elif (target / "yarn.lock").exists():
                        runner = "yarn"
                    for script_key in ("dev", "start", "preview", "serve"):
                        if script_key in scripts and str(scripts[script_key]).strip():
                            script_body = str(scripts[script_key])
                            port = self._detect_port_from_files(target, script_body)
                            if runner == "npm":
                                cmd = "npm start" if script_key == "start" else f"npm run {script_key}"
                            elif runner == "pnpm":
                                cmd = f"pnpm {script_key}"
                            else:
                                cmd = f"yarn {script_key}"
                            return ProjectStartupSpec(
                                project_dir=target,
                                kind="node",
                                command=cmd,
                                port_hint=port,
                                source=f"package.json ({script_key})",
                            )
            except Exception:
                pass

        # Python project detection
        py_exe = "python"
        venv_py = target / ".venv" / "Scripts" / "python.exe"
        if venv_py.exists():
            py_exe = r".\.venv\Scripts\python.exe"
        if (target / "manage.py").exists():
            return ProjectStartupSpec(target, "python", f"{py_exe} manage.py runserver", port_hint=8000, source="manage.py")
        for py_entry, p_hint in (("main.py", None), ("app.py", 5000), ("server.py", 8000)):
            if (target / py_entry).exists():
                return ProjectStartupSpec(target, "python", f"{py_exe} {py_entry}", port_hint=p_hint, source=py_entry)

        # Nested frontend/app subfolder fallback for multi-folder repos
        for sub_name in ("frontend", "web", "client", "app", "backend", "server"):
            sub_dir = target / sub_name
            if sub_dir.is_dir():
                nested = self.detect_project_startup(sub_dir)
                if nested is not None:
                    return nested

        # Last resort: look in README.md strictly for safe allow-listed dev command patterns
        readme = target / "README.md"
        if readme.exists():
            text = readme.read_text(encoding="utf-8", errors="ignore")[:12000]
            for line in text.splitlines():
                cand = line.strip().strip("`$")
                cand = cand.strip()
                if _SAFE_STARTUP_COMMAND_RE.match(cand):
                    return ProjectStartupSpec(target, "readme", cand, port_hint=None, source="README.md")
        return None

    def open_terminal(
        self,
        directory: str = "",
        command: str = "",
        title: str = "ORBIT Terminal",
    ) -> TerminalActionResult:
        """Open a real visible Windows Terminal or PowerShell window, optionally in directory / running safe cmd."""
        self.reset_cancel()
        term = _find_terminal_executable()
        if term is None:
            return TerminalActionResult(
                False,
                "open_terminal",
                "Could not locate Windows Terminal (wt.exe) or PowerShell on this system.",
            )
        term_kind, term_path = term

        target_dir: Path | None = None
        if directory.strip():
            # Permit explicit directory when under SafeFileManager roots OR inside a test extra_search_roots
            extra_ok = any(
                str(Path(directory.strip()).resolve()).lower().startswith(str(r.resolve()).lower())
                for r in self._extra_roots
                if r.exists()
            )
            if extra_ok and Path(directory.strip()).is_dir():
                target_dir = Path(directory.strip()).resolve()
            else:
                ok_p, resolved, err_p = self._file_manager._resolve_safe_path(directory.strip(), for_write=False)
                if not ok_p or resolved is None:
                    return TerminalActionResult(False, "open_terminal", err_p or f"Access denied for directory '{directory}'.")
                if not resolved.exists() or not resolved.is_dir():
                    return TerminalActionResult(False, "open_terminal", f"Directory '{directory}' does not exist.")
                target_dir = resolved
        else:
            target_dir = Path.home()

        clean_cmd = command.strip()
        if clean_cmd and not _SAFE_STARTUP_COMMAND_RE.match(clean_cmd) and not clean_cmd.startswith(r".\.venv\Scripts\python.exe "):
            return TerminalActionResult(
                False,
                "open_terminal",
                f"Blocked unapproved startup command '{clean_cmd}'. Only verified project dev/start commands are allowed.",
            )

        ps_body = f"Set-Location {_powershell_single_quote(str(target_dir))}"
        if clean_cmd:
            ps_body += f"; {clean_cmd}"

        if term_kind == "wt":
            args = [term_path, "-w", "new", "--title", title, "-d", str(target_dir), "powershell.exe", "-NoExit", "-Command", ps_body]
            creation_flags = 0
        else:
            args = [term_path, "-NoExit", "-Command", ps_body]
            creation_flags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0x00000010)

        try:
            if self._spawner is not None:
                proc = self._spawner(args, cwd=str(target_dir), creationflags=creation_flags)
            else:
                proc = subprocess.Popen(args, cwd=str(target_dir), creationflags=creation_flags)
        except Exception as exc:
            self._logger.error("Failed opening terminal: %s", exc)
            return TerminalActionResult(False, "open_terminal", f"Failed to open terminal: {exc}")

        pid = getattr(proc, "pid", None)
        time.sleep(0.35)
        rc = proc.poll() if hasattr(proc, "poll") else None
        if rc is not None and rc != 0:
            return TerminalActionResult(
                False,
                "open_terminal",
                f"Terminal process exited unexpectedly with code {rc}.",
                {"directory": str(target_dir), "exit_code": rc},
            )

        self._logger.info("Opened %s (%s) in '%s' (pid=%s).", term_kind, clean_cmd or "interactive shell", target_dir, pid)
        msg = (
            f"Opened a new {term_kind.upper() if term_kind == 'wt' else 'PowerShell'} terminal in '{target_dir}'"
            + (f" running `{clean_cmd}`." if clean_cmd else ".")
        )
        return TerminalActionResult(
            True,
            "open_terminal",
            msg,
            {"terminal": term_kind, "directory": str(target_dir), "command": clean_cmd, "pid": pid},
        )

    def run_project(self, project_name: str, wait_sec: float = 12.0) -> TerminalActionResult:
        """Locate a project dynamically, reuse an active dev server if present, or launch and verify HTTP startup."""
        self.reset_cancel()
        clean_name = (project_name or "").strip()
        if not clean_name:
            return TerminalActionResult(False, "run_project", "Project name is required.", {"action_status": "ACTION_FAILED"})

        project_dir = self.discover_project_directory(clean_name)
        if project_dir is None:
            return TerminalActionResult(
                False,
                "run_project",
                f"Could not find a project directory named '{clean_name}' in Desktop, Documents, Downloads, "
                "workspace, or user repositories.",
                {"project_name": clean_name, "found": False, "action_status": "TARGET_NOT_FOUND"},
            )

        spec = self.detect_project_startup(project_dir)
        if spec is None:
            opened = self.open_terminal(directory=str(project_dir), title=f"ORBIT - {project_dir.name}")
            return TerminalActionResult(
                False,
                "run_project",
                f"Found '{project_dir}', and opened a terminal there, but no recognized startup script "
                "(package.json dev/start, manage.py, main.py, app.py) was found.",
                {"project_dir": str(project_dir), "terminal_opened": opened.success, "action_status": "ACTION_FAILED"},
            )

        # Reuse an already-running development server instead of starting duplicates
        existing_srv = self.detect_running_project_url(project_dir)
        if existing_srv.get("running") and existing_srv.get("http_verified"):
            existing_port = int(existing_srv["port"])
            existing_url = str(existing_srv["url"])
            return TerminalActionResult(
                True,
                "run_project",
                f"'{project_dir.name}' is already running and responding at {existing_url} (reused existing server without starting a duplicate).",
                {
                    "project_dir": str(spec.project_dir),
                    "command": spec.command,
                    "source": spec.source,
                    "already_running": True,
                    "running": True,
                    "port": existing_port,
                    "url": existing_url,
                    "http_verified": True,
                    "action_status": "SUCCESS_VERIFIED",
                },
            )

        # Ensure target run directory passes safe-root validation by allowing extra discovered dir explicitly
        term = _find_terminal_executable()
        if term is None:
            return TerminalActionResult(
                False,
                "run_project",
                "Windows Terminal or PowerShell executable was not found.",
                {"action_status": "APPLICATION_NOT_AVAILABLE"},
            )
        term_kind, term_path = term
        ps_body = f"Set-Location {_powershell_single_quote(str(spec.project_dir))}; {spec.command}"
        if term_kind == "wt":
            args = [term_path, "-w", "new", "--title", f"ORBIT - {project_dir.name}", "-d", str(spec.project_dir), "powershell.exe", "-NoExit", "-Command", ps_body]
            creation_flags = 0
        else:
            args = [term_path, "-NoExit", "-Command", ps_body]
            creation_flags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0x00000010)

        try:
            if self._spawner is not None:
                proc = self._spawner(args, cwd=str(spec.project_dir), creationflags=creation_flags)
            else:
                proc = subprocess.Popen(args, cwd=str(spec.project_dir), creationflags=creation_flags)
        except Exception as exc:
            return TerminalActionResult(
                False,
                "run_project",
                f"Failed launching '{spec.command}': {exc}",
                {"action_status": "ACTION_FAILED"},
            )

        pid = getattr(proc, "pid", None)
        probe_ports = [spec.port_hint] if spec.port_hint else []
        for common_p in (5173, 5174, 3000, 3001, 8000, 8080):
            if common_p not in probe_ports:
                probe_ports.append(common_p)

        listening_port: int | None = None
        http_verified = False
        http_status = 0
        deadline = time.monotonic() + max(0.5, min(20.0, float(wait_sec)))
        while time.monotonic() < deadline:
            if self._cancel_event.is_set():
                return TerminalActionResult(
                    False,
                    "run_project",
                    "Project startup verification cancelled.",
                    {"action_status": "ACTION_FAILED"},
                )
            rc = proc.poll() if hasattr(proc, "poll") else None
            if rc is not None and rc != 0:
                return TerminalActionResult(
                    False,
                    "run_project",
                    f"Opened terminal in '{spec.project_dir}' running `{spec.command}`, but the launcher exited with code {rc}.",
                    {"project_dir": str(spec.project_dir), "command": spec.command, "exit_code": rc, "action_status": "ACTION_FAILED"},
                )
            for port in probe_ports:
                if _probe_local_port(port):
                    ok_http, st_code, _body = _probe_http_server(port)
                    listening_port = port
                    http_verified = ok_http
                    http_status = st_code
                    break
            if listening_port is not None:
                break
            time.sleep(0.35)

        process_alive = (proc.poll() is None) if hasattr(proc, "poll") else True
        if listening_port is not None:
            real_url = f"http://localhost:{listening_port}"
            status_code = "SUCCESS_VERIFIED" if http_verified else "ACTION_SENT_NOT_VERIFIED"
            return TerminalActionResult(
                True,
                "run_project",
                (
                    f"Opened {term_kind} terminal in '{spec.project_dir}', started `{spec.command}` ({spec.source}), "
                    f"and verified service responding at {real_url} (HTTP {http_status}, PID {pid})."
                    if http_verified
                    else f"Opened {term_kind} terminal in '{spec.project_dir}', started `{spec.command}` ({spec.source}), "
                    f"and detected port {listening_port} listening (PID {pid}), though HTTP readback did not complete."
                ),
                {
                    "project_dir": str(spec.project_dir),
                    "command": spec.command,
                    "source": spec.source,
                    "pid": pid,
                    "port": listening_port,
                    "url": real_url,
                    "already_running": False,
                    "http_verified": http_verified,
                    "http_status": http_status,
                    "running": True,
                    "action_status": status_code,
                },
            )
        return TerminalActionResult(
            True,
            "run_project",
            f"Opened {term_kind} terminal in '{spec.project_dir}' and started `{spec.command}` ({spec.source}; PID {pid}). "
            "No local web port was verified yet (still compiling or check the terminal window).",
            {
                "project_dir": str(spec.project_dir),
                "command": spec.command,
                "source": spec.source,
                "pid": pid,
                "port": None,
                "url": "",
                "already_running": False,
                "http_verified": False,
                "running": process_alive,
                "action_status": "ACTION_SENT_NOT_VERIFIED",
            },
        )
