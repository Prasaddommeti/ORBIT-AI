"""Safe Windows application discovery/launching and user-scoped file/folder operations (Part 5.1)."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from services.logging_service import get_logger
from services.security_service import contains_sensitive_content, sanitize_log_message

if sys.platform == "win32":
    import winreg
else:
    winreg = None

_APP_ALIASES: dict[str, tuple[str, ...]] = {
    "calculator": ("calc.exe", "calc", "calculator"),
    "calc": ("calc.exe", "calculator"),
    "notepad": ("notepad.exe", "notepad"),
    "paint": ("mspaint.exe", "mspaint", "paint"),
    "ms paint": ("mspaint.exe", "paint"),
    "snipping tool": ("snippingtool.exe", "snip & sketch", "snipping tool"),
    "task manager": ("taskmgr.exe", "task manager"),
    "control panel": ("control.exe", "control panel"),
    "wordpad": ("write.exe", "wordpad"),
    "word": ("winword.exe", "microsoft word", "word"),
    "ms word": ("winword.exe", "microsoft word"),
    "excel": ("excel.exe", "microsoft excel", "excel"),
    "powerpoint": ("powerpnt.exe", "microsoft powerpoint", "powerpoint"),
    "edge": ("msedge.exe", "microsoft edge", "edge"),
    "microsoft edge": ("msedge.exe", "microsoft edge"),
    "chrome": ("chrome.exe", "google chrome"),
    "google chrome": ("chrome.exe", "google chrome"),
    "vscode": ("code.exe", "code.cmd", "visual studio code"),
    "vs code": ("code.exe", "code.cmd", "visual studio code"),
    "visual studio code": ("code.exe", "code.cmd", "visual studio code"),
    "explorer": ("explorer.exe", "file explorer"),
    "file explorer": ("explorer.exe", "file explorer"),
    "spotify": ("spotify.exe", "spotify"),
    "vlc": ("vlc.exe", "vlc media player"),
    "telegram": ("telegram.exe", "telegram desktop"),
    "whatsapp": ("whatsapp.exe", "whatsapp"),
    "discord": ("discord.exe", "discord"),
    "teams": ("ms-teams.exe", "teams.exe", "microsoft teams"),
    "obsidian": ("obsidian.exe", "obsidian"),
    "notion": ("notion.exe", "notion"),
    "antigravity": ("antigravity.exe", "antigravity", "google antigravity"),
    "anti-gravity": ("antigravity.exe", "antigravity", "google antigravity"),
    "anti gravity": ("antigravity.exe", "antigravity", "google antigravity"),
    "google antigravity": ("antigravity.exe", "antigravity", "google antigravity"),
    "windows terminal": ("windowsterminal.exe", "wt.exe", "windows terminal"),
    "terminal": ("windowsterminal.exe", "wt.exe", "powershell.exe", "windows terminal"),
    "powershell": ("powershell.exe", "pwsh.exe", "windows powershell"),
    "whatsapp": ("whatsapp.exe", "whatsapp desktop", "whatsapp"),
}

_BUILTIN_APPS: tuple[tuple[str, str], ...] = (
    ("Notepad", "notepad.exe"),
    ("Calculator", "calc.exe"),
    ("Paint", "mspaint.exe"),
    ("Snipping Tool", "SnippingTool.exe"),
    ("Task Manager", "taskmgr.exe"),
    ("Control Panel", "control.exe"),
    ("WordPad", "write.exe"),
    ("File Explorer", "explorer.exe"),
)

_BLOCKED_APP_TOKENS = frozenset(
    {
        "cmd",
        "cmd.exe",
        "powershell",
        "powershell.exe",
        "pwsh",
        "pwsh.exe",
        "wt",
        "wt.exe",
        "bash",
        "bash.exe",
        "wscript",
        "wscript.exe",
        "cscript",
        "cscript.exe",
        "mshta",
        "mshta.exe",
        "regedit",
        "regedit.exe",
        "reg",
        "reg.exe",
        "diskpart",
        "diskpart.exe",
        "bcdedit",
        "bcdedit.exe",
        "taskkill",
        "taskkill.exe",
        "uninstall",
    }
)

_BLOCKED_DIR_PARTS = frozenset(
    {
        "appdata",
        ".ssh",
        ".gnupg",
        ".aws",
        ".azure",
        ".kube",
        ".git",
        ".venv",
        "venv",
        "windows",
        "program files",
        "program files (x86)",
        "programdata",
        "system32",
        "syswow64",
        "$recycle.bin",
        "system volume information",
    }
)

_USER_SHORTCUT_FOLDERS: dict[str, str] = {
    "desktop": "Desktop",
    "documents": "Documents",
    "docs": "Documents",
    "downloads": "Downloads",
    "pictures": "Pictures",
    "photos": "Pictures",
    "music": "Music",
    "videos": "Videos",
    "onedrive": "OneDrive",
}

_ALLOWED_TEXT_EXTENSIONS = frozenset(
    {
        ".txt",
        ".md",
        ".csv",
        ".json",
        ".log",
        ".py",
        ".yaml",
        ".yml",
        ".ini",
        ".toml",
        ".xml",
        ".html",
        ".css",
        ".js",
        ".ts",
        ".rst",
    }
)

_DANGEROUS_OPEN_EXTENSIONS = frozenset(
    {
        ".exe",
        ".bat",
        ".cmd",
        ".ps1",
        ".psm1",
        ".vbs",
        ".vbe",
        ".js",
        ".jse",
        ".wsf",
        ".wsh",
        ".msi",
        ".msp",
        ".scr",
        ".com",
        ".pif",
        ".cpl",
        ".hta",
        ".reg",
        ".lnk",
    }
)

_SENSITIVE_FILENAME_TOKENS = (
    ".env",
    "secret",
    "credential",
    "password",
    "token",
    "id_rsa",
    "id_ed25519",
    ".pem",
    ".key",
    ".pfx",
    "ntuser",
)


@dataclass(frozen=True, slots=True)
class AppEntry:
    """Discovered Windows application launch metadata."""

    name: str
    target_path: str
    kind: str  # "exe" | "lnk"
    source: str  # "builtin" | "app_paths" | "start_menu" | "custom"


@dataclass(frozen=True, slots=True)
class ControlActionResult:
    """Structured outcome returned by Windows control operations."""

    success: bool
    action: str
    message: str
    data: dict[str, Any] | None = None


def _is_blocked_app_name(name: str, target_path: str = "") -> bool:
    low_name = name.strip().lower()
    low_stem = Path(target_path).name.strip().lower() if target_path else ""
    if any(tok in low_name for tok in ("uninstall", "remove ", "repair ", "command prompt", "powershell")):
        return True
    if low_name in _BLOCKED_APP_TOKENS or low_stem in _BLOCKED_APP_TOKENS:
        return True
    if Path(low_stem).stem in _BLOCKED_APP_TOKENS:
        return True
    return False


class AppDiscoveryLauncher:
    """Safely discovers and launches installed Windows applications without arbitrary shell execution."""

    def __init__(
        self,
        process_launcher: Callable[[list[str]], Any] | None = None,
        shortcut_launcher: Callable[[Path], Any] | None = None,
        extra_apps: list[AppEntry] | None = None,
        scan_system: bool = True,
    ) -> None:
        self._process_launcher = process_launcher or (lambda cmd: subprocess.Popen(cmd))  # noqa: S603
        self._shortcut_launcher = shortcut_launcher or (
            lambda path: os.startfile(str(path)) if hasattr(os, "startfile") else None
        )
        self._extra_apps = list(extra_apps or [])
        self._scan_system = scan_system
        self._cancel_event = threading.Event()
        self._logger = get_logger("app_launcher")

    def cancel(self) -> None:
        self._cancel_event.set()

    def reset_cancel(self) -> None:
        self._cancel_event.clear()

    def discover_apps(self) -> list[AppEntry]:
        """Discover verified executables and Start Menu shortcuts safely."""
        self.reset_cancel()
        entries: dict[str, AppEntry] = {}

        def _add(entry: AppEntry) -> None:
            if _is_blocked_app_name(entry.name, entry.target_path):
                return
            key = entry.name.strip().lower()
            if key and key not in entries:
                entries[key] = entry

        for item in self._extra_apps:
            _add(item)

        if not self._scan_system:
            return sorted(entries.values(), key=lambda e: e.name.lower())

        # 1. Verified built-in Windows desktop tools
        for display_name, exe_name in _BUILTIN_APPS:
            if self._cancel_event.is_set():
                break
            resolved = shutil.which(exe_name)
            if resolved and Path(resolved).is_file():
                _add(AppEntry(display_name, resolved, "exe", "builtin"))

        # 2. Windows App Paths registry (HKCU & HKLM)
        if sys.platform == "win32" and winreg is not None:
            for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
                if self._cancel_event.is_set():
                    break
                try:
                    with winreg.OpenKey(
                        hive, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths"
                    ) as root_key:
                        idx = 0
                        while idx < 400 and not self._cancel_event.is_set():
                            try:
                                sub_name = winreg.EnumKey(root_key, idx)
                                idx += 1
                            except OSError:
                                break
                            try:
                                with winreg.OpenKey(root_key, sub_name) as app_key:
                                    raw_val, _ = winreg.QueryValueEx(app_key, "")
                                    candidate = str(raw_val or "").strip().strip('"')
                                    if candidate and candidate.lower().endswith(".exe") and Path(candidate).is_file():
                                        label = Path(sub_name).stem.replace("_", " ").strip()
                                        _add(AppEntry(label, candidate, "exe", "app_paths"))
                            except OSError:
                                continue
                except OSError:
                    continue

        # 3. Start Menu Programs (.lnk shortcuts directly verified under Start Menu folders)
        start_dirs = [
            Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
            Path(os.environ.get("ProgramData", r"C:\ProgramData"))
            / "Microsoft"
            / "Windows"
            / "Start Menu"
            / "Programs",
        ]
        for sdir in start_dirs:
            if self._cancel_event.is_set() or not str(sdir):
                continue
            try:
                if not sdir.is_dir():
                    continue
                for lnk in sdir.rglob("*.lnk"):
                    if self._cancel_event.is_set():
                        break
                    try:
                        if lnk.is_file():
                            _add(AppEntry(lnk.stem.strip(), str(lnk), "lnk", "start_menu"))
                    except OSError:
                        continue
            except OSError:
                continue

        return sorted(entries.values(), key=lambda e: e.name.lower())

    def list_apps(self, query: str = "", limit: int = 40) -> ControlActionResult:
        """Return matching installed Windows applications."""
        apps = self.discover_apps()
        if self._cancel_event.is_set():
            return ControlActionResult(False, "list_apps", "Application discovery cancelled.")
        q = query.strip().lower()
        if q:
            aliases = _APP_ALIASES.get(q, (q,))
            filtered = [
                a
                for a in apps
                if any(
                    tok in a.name.lower() or tok in Path(a.target_path).name.lower()
                    for tok in (q, *aliases)
                )
            ]
        else:
            filtered = apps
        capped = filtered[: max(1, min(limit, 100))]
        names = [f"{a.name} [{a.source}]" for a in capped]
        summary = ", ".join(names) if names else (f"No installed applications matched '{query}'." if q else "No applications found.")
        return ControlActionResult(
            True,
            "list_apps",
            summary,
            {"count": len(filtered), "apps": [{"name": a.name, "target": a.target_path, "source": a.source} for a in capped]},
        )

    def resolve_app(self, app_name: str, apps: list[AppEntry] | None = None) -> AppEntry | None:
        """Match natural-language app name against discovered verified applications."""
        cleaned = " ".join(app_name.strip().lower().split())
        if not cleaned or _is_blocked_app_name(cleaned):
            return None
        pool = apps if apps is not None else self.discover_apps()
        collapsed = re.sub(r"[-_\s]+", "", cleaned)
        spaced = re.sub(r"[-_]+", " ", cleaned).strip()
        alias_pool: list[str] = []
        for variant in (cleaned, spaced, collapsed):
            alias_pool.extend(_APP_ALIASES.get(variant, ()))
        terms = [cleaned, spaced, collapsed, *alias_pool]
        query_words = {w for w in re.split(r"[^a-z0-9]+", cleaned) if w}

        best_score = 0
        best_entry: AppEntry | None = None
        for entry in pool:
            ename = entry.name.lower()
            exe_name = Path(entry.target_path).name.lower()
            exe_stem = Path(entry.target_path).stem.lower()
            score = 0

            for idx, term in enumerate(terms):
                t_low = term.lower()
                bonus = 100 if idx == 0 else 85
                if ename == t_low or exe_name == t_low or exe_stem == t_low:
                    score = max(score, bonus + 50)
                elif ename.startswith(t_low):
                    score = max(score, bonus + 30)
                elif t_low in ename or t_low in exe_name:
                    score = max(score, bonus + 10)

            if query_words:
                entry_words = {w for w in re.split(r"[^a-z0-9]+", f"{ename} {exe_stem}") if w}
                if query_words.issubset(entry_words):
                    score = max(score, 90)
                else:
                    overlap = len(query_words & entry_words)
                    if overlap:
                        score = max(score, overlap * 30)

            if score > 0 and entry.kind == "exe":
                score += 5
            if score > best_score:
                best_score = score
                best_entry = entry

        return best_entry if best_score >= 60 else None

    def launch(self, app_name: str) -> ControlActionResult:
        """Launch a discovered Windows application safely without shell=True."""
        cleaned = app_name.strip()
        if not cleaned:
            return ControlActionResult(False, "launch_app", "Application name cannot be empty.")
        if _is_blocked_app_name(cleaned):
            return ControlActionResult(
                False,
                "launch_app",
                f"Refused to launch '{cleaned}' because administrative shells and script hosts are blocked.",
            )

        entry = self.resolve_app(cleaned)
        if self._cancel_event.is_set():
            return ControlActionResult(False, "launch_app", "Application launch cancelled.")
        if entry is None:
            return ControlActionResult(
                False,
                "launch_app",
                f"Could not find a verified installed Windows application matching '{cleaned}'.",
            )

        target = Path(entry.target_path)
        if self._scan_system and not target.is_file():
            return ControlActionResult(
                False,
                "launch_app",
                f"Verified target for '{entry.name}' no longer exists at '{entry.target_path}'.",
            )

        try:
            if entry.kind == "lnk":
                self._shortcut_launcher(target)
            else:
                self._process_launcher([str(target)])
            return ControlActionResult(
                True,
                "launch_app",
                f"Launched {entry.name}.",
                {"name": entry.name, "target": entry.target_path, "source": entry.source},
            )
        except Exception as exc:
            self._logger.error("Failed launching '%s': %s", entry.name, exc)
            return ControlActionResult(False, "launch_app", f"Failed to launch {entry.name}: {exc}")


class SafeFileManager:
    """User-scoped Windows file/folder operations with traversal & overwrite protection."""

    def __init__(
        self,
        allowed_roots: list[Path] | None = None,
        home_dir: Path | None = None,
        opener: Callable[[Path], Any] | None = None,
    ) -> None:
        self._home = (home_dir or Path.home()).resolve()
        if allowed_roots is not None:
            self._allowed_roots = [Path(p).resolve() for p in allowed_roots]
            self._custom_roots = True
        else:
            roots = [self._home]
            self._allowed_roots = roots
            self._custom_roots = False
        self._opener = opener or (lambda p: os.startfile(str(p)) if hasattr(os, "startfile") else None)
        self._cancel_event = threading.Event()
        self._logger = get_logger("safe_file_manager")

    def cancel(self) -> None:
        self._cancel_event.set()

    def reset_cancel(self) -> None:
        self._cancel_event.clear()

    def _resolve_safe_path(self, raw_path: str, for_write: bool = False) -> tuple[bool, Path | None, str]:
        text = str(raw_path or "").strip()
        if not text:
            return False, None, "Path cannot be empty."
        if "\x00" in text:
            return False, None, "Invalid null byte in path."
        if text.startswith("\\\\"):
            return False, None, "Network UNC paths are not permitted."

        low = text.lower().replace("\\", "/").strip("/")
        if low in {"~", "home"}:
            candidate = self._home
        elif low in _USER_SHORTCUT_FOLDERS:
            candidate = self._home / _USER_SHORTCUT_FOLDERS[low]
        elif "/" in low and low.split("/", 1)[0] in _USER_SHORTCUT_FOLDERS and ":" not in text:
            head, rest = low.split("/", 1)
            candidate = self._home / _USER_SHORTCUT_FOLDERS[head] / rest
        else:
            p = Path(text).expanduser()
            if not p.is_absolute():
                candidate = self._home / p
            else:
                candidate = p

        try:
            resolved = candidate.resolve(strict=False)
        except OSError as exc:
            return False, None, f"Invalid path '{raw_path}': {exc}"

        if not any(resolved == root or resolved.is_relative_to(root) for root in self._allowed_roots):
            return (
                False,
                None,
                f"Access denied: '{raw_path}' is outside permitted user directories.",
            )

        # Check relative segments below root against blocked system/secret folders
        matching_root = next(
            (r for r in sorted(self._allowed_roots, key=lambda x: len(str(x)), reverse=True) if resolved == r or resolved.is_relative_to(r)),
            self._home,
        )
        rel_parts = resolved.relative_to(matching_root).parts if resolved != matching_root else ()
        for part in rel_parts:
            p_low = part.lower()
            if p_low in _BLOCKED_DIR_PARTS:
                return False, None, f"Access denied: protected directory '{part}' is restricted."
            if p_low.startswith(".env") or any(tok in p_low for tok in _SENSITIVE_FILENAME_TOKENS):
                return False, None, f"Access denied: sensitive file or folder '{part}' cannot be accessed."

        if not self._custom_roots and for_write and resolved == self._home:
            return False, None, "Direct write/overwrite of the home root itself is not permitted; specify a subfolder."

        return True, resolved, ""

    def list_directory(self, path: str = "Desktop", limit: int = 80) -> ControlActionResult:
        self.reset_cancel()
        ok, resolved, err = self._resolve_safe_path(path or "Desktop")
        if not ok or resolved is None:
            return ControlActionResult(False, "list_directory", err)
        if not resolved.exists():
            return ControlActionResult(False, "list_directory", f"Directory does not exist: {resolved}")
        if not resolved.is_dir():
            return ControlActionResult(False, "list_directory", f"Path is not a directory: {resolved}")

        items: list[dict[str, Any]] = []
        capped_limit = max(1, min(int(limit), 200))
        try:
            for child in sorted(resolved.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
                if self._cancel_event.is_set():
                    return ControlActionResult(False, "list_directory", "Directory listing cancelled.")
                name_low = child.name.lower()
                if name_low in _BLOCKED_DIR_PARTS or any(tok in name_low for tok in _SENSITIVE_FILENAME_TOKENS):
                    continue
                is_dir = child.is_dir()
                size = 0 if is_dir else int(child.stat().st_size)
                items.append({"name": child.name, "type": "dir" if is_dir else "file", "size_bytes": size})
                if len(items) >= capped_limit:
                    break
        except OSError as exc:
            return ControlActionResult(False, "list_directory", f"Could not list '{resolved}': {exc}")

        lines = [
            f"[DIR]  {it['name']}" if it["type"] == "dir" else f"[FILE] {it['name']} ({it['size_bytes']} B)"
            for it in items
        ]
        summary = f"Contents of {resolved} ({len(items)} item(s)):\n" + ("\n".join(lines) if lines else "(Empty folder)")
        return ControlActionResult(True, "list_directory", summary, {"path": str(resolved), "items": items})

    def open_path(self, path: str) -> ControlActionResult:
        ok, resolved, err = self._resolve_safe_path(path)
        if not ok or resolved is None:
            return ControlActionResult(False, "open_path", err)
        if not resolved.exists():
            return ControlActionResult(False, "open_path", f"Path does not exist: {resolved}")
        if resolved.is_file() and resolved.suffix.lower() in _DANGEROUS_OPEN_EXTENSIONS:
            return ControlActionResult(
                False,
                "open_path",
                f"Refused to open potentially executable/script file '{resolved.name}'.",
            )
        try:
            self._opener(resolved)
            kind = "folder" if resolved.is_dir() else "file"
            return ControlActionResult(True, "open_path", f"Opened {kind}: {resolved}", {"path": str(resolved), "kind": kind})
        except OSError as exc:
            return ControlActionResult(False, "open_path", f"Failed to open '{resolved}': {exc}")

    def search_files(self, query: str, root_path: str = "Documents", max_results: int = 25) -> ControlActionResult:
        self.reset_cancel()
        q = str(query or "").strip().lower()
        if not q:
            return ControlActionResult(False, "search_files", "Search query cannot be empty.")
        ok, resolved, err = self._resolve_safe_path(root_path or "Documents")
        if not ok or resolved is None:
            return ControlActionResult(False, "search_files", err)
        if not resolved.is_dir():
            return ControlActionResult(False, "search_files", f"Search root is not a directory: {resolved}")

        matches: list[str] = []
        visited = 0
        max_visit = 5000
        cap = max(1, min(int(max_results), 100))

        for dirpath, dirnames, filenames in os.walk(resolved):
            if self._cancel_event.is_set():
                return ControlActionResult(False, "search_files", "File search cancelled by user.")
            dirnames[:] = [
                d
                for d in dirnames
                if d.lower() not in _BLOCKED_DIR_PARTS and not any(tok in d.lower() for tok in _SENSITIVE_FILENAME_TOKENS)
            ]
            for dname in dirnames:
                visited += 1
                if q in dname.lower():
                    matches.append(str(Path(dirpath) / dname))
                    if len(matches) >= cap:
                        break
            if len(matches) >= cap:
                break
            for fname in filenames:
                visited += 1
                f_low = fname.lower()
                if any(tok in f_low for tok in _SENSITIVE_FILENAME_TOKENS):
                    continue
                if q in f_low:
                    matches.append(str(Path(dirpath) / fname))
                    if len(matches) >= cap:
                        break
                if visited >= max_visit:
                    break
            if len(matches) >= cap or visited >= max_visit:
                break

        msg = (
            f"Found {len(matches)} match(es) for '{query}' in {resolved}:\n" + "\n".join(matches)
            if matches
            else f"No files or folders matched '{query}' under {resolved}."
        )
        return ControlActionResult(True, "search_files", msg, {"root": str(resolved), "matches": matches})

    def read_text_file(self, path: str, max_chars: int = 4000) -> ControlActionResult:
        ok, resolved, err = self._resolve_safe_path(path)
        if not ok or resolved is None:
            return ControlActionResult(False, "read_text_file", err)
        if not resolved.is_file():
            return ControlActionResult(False, "read_text_file", f"File does not exist: {resolved}")
        if resolved.suffix.lower() not in _ALLOWED_TEXT_EXTENSIONS:
            return ControlActionResult(
                False,
                "read_text_file",
                f"Unsupported file extension '{resolved.suffix or '(none)'}'. Supported text types: {sorted(_ALLOWED_TEXT_EXTENSIONS)}",
            )
        size = resolved.stat().st_size
        if size > 512 * 1024:
            return ControlActionResult(
                False,
                "read_text_file",
                f"File '{resolved.name}' ({size} bytes) exceeds 512 KB text-read safety limit.",
            )
        try:
            raw = resolved.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            return ControlActionResult(False, "read_text_file", f"Could not read '{resolved}': {exc}")

        if contains_sensitive_content(raw):
            raw = sanitize_log_message(raw)
        limit = max(200, min(int(max_chars), 12000))
        truncated = len(raw) > limit
        body = raw[:limit] + ("\n...[truncated]" if truncated else "")
        return ControlActionResult(
            True,
            "read_text_file",
            f"Contents of {resolved.name}:\n{body}",
            {"path": str(resolved), "chars": len(raw), "truncated": truncated},
        )

    def create_directory(self, path: str) -> ControlActionResult:
        ok, resolved, err = self._resolve_safe_path(path, for_write=True)
        if not ok or resolved is None:
            return ControlActionResult(False, "create_directory", err)
        if resolved.exists():
            if resolved.is_dir():
                return ControlActionResult(True, "create_directory", f"Folder already exists: {resolved}", {"path": str(resolved)})
            return ControlActionResult(False, "create_directory", f"A file already exists at '{resolved}'.")
        try:
            resolved.mkdir(parents=True, exist_ok=False)
            return ControlActionResult(True, "create_directory", f"Created folder: {resolved}", {"path": str(resolved)})
        except OSError as exc:
            return ControlActionResult(False, "create_directory", f"Failed to create folder '{resolved}': {exc}")

    def copy_file(self, source: str, destination: str, overwrite: bool = False) -> ControlActionResult:
        ok_s, src, err_s = self._resolve_safe_path(source)
        if not ok_s or src is None:
            return ControlActionResult(False, "copy_file", err_s)
        ok_d, dst, err_d = self._resolve_safe_path(destination, for_write=True)
        if not ok_d or dst is None:
            return ControlActionResult(False, "copy_file", err_d)
        if not src.is_file():
            return ControlActionResult(False, "copy_file", f"Source file does not exist: {src}")
        target = (dst / src.name) if dst.is_dir() else dst
        if target.exists() and not overwrite:
            return ControlActionResult(
                False,
                "copy_file",
                f"Destination already exists: '{target}'. Explicit overwrite approval is required.",
                {"overwrite_required": True, "destination": str(target)},
            )
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, target)
            return ControlActionResult(True, "copy_file", f"Copied '{src.name}' to '{target}'.", {"source": str(src), "destination": str(target)})
        except OSError as exc:
            return ControlActionResult(False, "copy_file", f"Copy failed: {exc}")

    def move_file(self, source: str, destination: str, overwrite: bool = False) -> ControlActionResult:
        ok_s, src, err_s = self._resolve_safe_path(source, for_write=True)
        if not ok_s or src is None:
            return ControlActionResult(False, "move_file", err_s)
        ok_d, dst, err_d = self._resolve_safe_path(destination, for_write=True)
        if not ok_d or dst is None:
            return ControlActionResult(False, "move_file", err_d)
        if not src.is_file():
            return ControlActionResult(False, "move_file", f"Source file does not exist: {src}")
        target = (dst / src.name) if dst.is_dir() else dst
        if target.exists() and not overwrite:
            return ControlActionResult(
                False,
                "move_file",
                f"Destination already exists: '{target}'. Explicit overwrite approval is required.",
                {"overwrite_required": True, "destination": str(target)},
            )
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.exists() and overwrite:
                target.unlink()
            shutil.move(str(src), str(target))
            return ControlActionResult(True, "move_file", f"Moved '{src.name}' to '{target}'.", {"source": str(src), "destination": str(target)})
        except OSError as exc:
            return ControlActionResult(False, "move_file", f"Move failed: {exc}")


def expand_app_process_hints(app_name: str) -> tuple[str, ...]:
    """Return normalized executable/process/title search hints for a natural app name."""
    raw = " ".join(str(app_name or "").strip().lower().split())
    if not raw:
        return ()
    spaced = re.sub(r"[-_]+", " ", raw).strip()
    collapsed = re.sub(r"[-_\s]+", "", raw)
    aliases: list[str] = []
    for variant in (raw, spaced, collapsed):
        aliases.extend(_APP_ALIASES.get(variant, ()))
    hints: list[str] = []
    for item in [raw, spaced, collapsed, f"{collapsed}.exe" if collapsed and not collapsed.endswith(".exe") else collapsed, *aliases]:
        tok = str(item).strip().lower()
        if tok and tok not in hints:
            hints.append(tok)
    return tuple(hints)


def find_running_processes(app_or_hints: str | tuple[str, ...] | list[str]) -> list[dict[str, Any]]:
    """Inspect running Windows processes matching ``app_or_hints`` via CSV tasklist."""
    if sys.platform != "win32":
        return []

    if isinstance(app_or_hints, str):
        hints = expand_app_process_hints(app_or_hints)
    else:
        hints = tuple(str(h).strip().lower() for h in app_or_hints if str(h).strip())
    if not hints:
        return []

    try:
        completed = subprocess.run(
            ["tasklist", "/FO", "CSV", "/NH"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except Exception:
        return []

    if completed.returncode != 0 or not completed.stdout:
        return []

    import csv
    import io

    matches: list[dict[str, Any]] = []
    reader = csv.reader(io.StringIO(completed.stdout))
    for row in reader:
        if len(row) < 2:
            continue
        image_name = row[0].strip()
        pid_text = row[1].strip()
        low_img = image_name.lower()
        stem = low_img[:-4] if low_img.endswith(".exe") else low_img
        if any(h == low_img or h == stem or h in low_img for h in hints):
            try:
                pid = int(pid_text)
            except ValueError:
                pid = 0
            matches.append(
                {
                    "process_name": image_name,
                    "pid": pid,
                    "session_name": row[2].strip() if len(row) > 2 else "",
                }
            )
    return matches

