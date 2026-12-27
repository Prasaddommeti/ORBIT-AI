"""Safe Windows quick actions, system health telemetry, and startup preference service."""

from __future__ import annotations

import ctypes
import os
import platform
import shutil
import socket
import subprocess
import sys
import threading
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices, QGuiApplication

from services.logging_service import get_logger

if sys.platform == "win32":
    import winreg
    import winsound
else:
    winreg = None
    winsound = None


class _MemoryStatusEx(ctypes.Structure):
    """Windows MEMORYSTATUSEX struct for GlobalMemoryStatusEx."""

    _fields_ = [
        ("dwLength", ctypes.c_ulong),
        ("dwMemoryLoad", ctypes.c_ulong),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("sullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


@dataclass(frozen=True, slots=True)
class QuickActionResult:
    """Structured outcome returned by a QuickActionsService operation."""

    success: bool
    action_id: str
    message: str
    detail: str = ""
    data: dict[str, Any] | None = None


def get_system_health(anchor_path: Path | None = None) -> dict[str, Any]:
    """Collect real Windows system health metrics using stdlib and Win32 APIs."""
    disk_target = anchor_path if anchor_path is not None else Path.home()
    disk = shutil.disk_usage(disk_target.anchor or disk_target)
    disk_total_gb = round(disk.total / (1024**3), 1)
    disk_free_gb = round(disk.free / (1024**3), 1)
    disk_used_pct = round(((disk.total - disk.free) / disk.total) * 100.0, 1) if disk.total else 0.0

    ram_total_gb = 0.0
    ram_avail_gb = 0.0
    ram_used_pct = 0.0
    uptime_hours = 0.0

    if sys.platform == "win32":
        mem = _MemoryStatusEx()
        mem.dwLength = ctypes.sizeof(_MemoryStatusEx)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(mem)):
            ram_total_gb = round(mem.ullTotalPhys / (1024**3), 1)
            ram_avail_gb = round(mem.ullAvailPhys / (1024**3), 1)
            ram_used_pct = float(mem.dwMemoryLoad)

        ticks_ms = ctypes.windll.kernel32.GetTickCount64()
        uptime_hours = round(ticks_ms / (1000.0 * 3600.0), 1)

    return {
        "os": f"{platform.system()} {platform.release()}",
        "os_version": platform.version(),
        "architecture": platform.machine(),
        "cpu_cores": os.cpu_count() or 1,
        "ram_used_pct": ram_used_pct,
        "ram_total_gb": ram_total_gb,
        "ram_avail_gb": ram_avail_gb,
        "disk_used_pct": disk_used_pct,
        "disk_free_gb": disk_free_gb,
        "disk_total_gb": disk_total_gb,
        "disk_low": disk_free_gb < 10.0,
        "uptime_hours": uptime_hours,
        "python_version": platform.python_version(),
    }


def play_ui_sound(enabled: bool, kind: str = "info") -> None:
    """Play a subtle Windows system sound if sound effects are enabled."""
    if not enabled or sys.platform != "win32" or winsound is None:
        return
    try:
        flags = winsound.MB_ICONEXCLAMATION if kind in {"warning", "error"} else winsound.MB_OK
        winsound.MessageBeep(flags)
    except RuntimeError:
        pass


_NET_CACHE_LOCK = threading.Lock()
_NET_CACHE: dict[tuple[str, int], tuple[bool, float]] = {}


def invalidate_connectivity_cache() -> None:
    """Clear cached outbound connectivity probe state."""
    with _NET_CACHE_LOCK:
        _NET_CACHE.clear()


def check_internet_connectivity(
    host: str = "generativelanguage.googleapis.com",
    port: int = 443,
    timeout: float = 0.8,
    force_refresh: bool = False,
) -> bool:
    """Return True if outbound TCP/DNS connectivity to the AI endpoint is reachable (cached 10s when online)."""
    import time

    key = (host, int(port))
    now = time.monotonic()
    if not force_refresh:
        with _NET_CACHE_LOCK:
            cached = _NET_CACHE.get(key)
            if cached is not None:
                ok, ts = cached
                ttl = 10.0 if ok else 1.5
                if (now - ts) < ttl:
                    return ok
    try:
        with socket.create_connection((host, port), timeout=timeout):
            ok = True
    except OSError:
        ok = False
    with _NET_CACHE_LOCK:
        _NET_CACHE[key] = (ok, time.monotonic())
    return ok


class StartupPreferenceService:
    """Manages Windows HKCU Run startup registration safely."""

    RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
    VALUE_NAME = "ORBIT_AI"

    @staticmethod
    def build_launch_command() -> str:
        """Build a GUI-safe Windows startup launch command without spawning a console window."""
        if getattr(sys, "frozen", False):
            return f'"{sys.executable}" --startup'
        exe_path = Path(sys.executable)
        pythonw = exe_path.with_name("pythonw.exe")
        interpreter = pythonw if pythonw.is_file() else exe_path
        main_script = Path(__file__).resolve().parent.parent / "main.py"
        return f'"{interpreter}" "{main_script}" --startup'

    def is_enabled(self) -> bool:
        """Return True when the per-user Windows Run entry for ORBIT AI exists."""
        if sys.platform != "win32" or winreg is None:
            return False
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, self.RUN_KEY, 0, winreg.KEY_READ) as key:
                val, _ = winreg.QueryValueEx(key, self.VALUE_NAME)
                return bool(str(val or "").strip())
        except OSError:
            return False

    def set_enabled(self, enabled: bool, launch_command: str | None = None) -> bool:
        """Enable or disable per-user Windows startup entry without touching HKLM."""
        if sys.platform != "win32" or winreg is None:
            return False

        cmd = launch_command or self.build_launch_command()
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, self.RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            if enabled:
                winreg.SetValueEx(key, self.VALUE_NAME, 0, winreg.REG_SZ, cmd)
            else:
                try:
                    winreg.DeleteValue(key, self.VALUE_NAME)
                except FileNotFoundError:
                    pass
        return True


class QuickActionsService:
    """Provides safe, allow-listed Windows desktop quick actions."""

    def __init__(
        self,
        screenshots_dir: Path,
        url_opener: Callable[[QUrl], bool] | None = None,
        explorer_launcher: Callable[[Path], None] | None = None,
        process_launcher: Callable[[list[str]], Any] | None = None,
        screenshot_grabber: Callable[[Path], bool] | None = None,
        chrome_locator: Callable[[], str | None] | None = None,
    ) -> None:
        self.screenshots_dir = Path(screenshots_dir).resolve()
        self._logger = get_logger("quick_actions")
        self._url_opener = url_opener or QDesktopServices.openUrl
        self._explorer_launcher = explorer_launcher or self._default_open_folder
        self._process_launcher = process_launcher or (
            lambda cmd: subprocess.Popen(cmd, shell=False)
        )
        self._screenshot_grabber = screenshot_grabber or self._default_grab_screen
        self._chrome_locator = chrome_locator or self._find_chrome_executable

    @staticmethod
    def _default_open_folder(target: Path) -> None:
        if sys.platform == "win32":
            os.startfile(str(target))  # noqa: S606
        else:
            subprocess.Popen(["xdg-open", str(target)], shell=False)

    @staticmethod
    def _default_grab_screen(destination: Path) -> bool:
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            return False
        pixmap = screen.grabWindow(0)
        if pixmap.isNull():
            return False
        return bool(pixmap.save(str(destination), "PNG"))

    @staticmethod
    def _find_vscode_executable() -> str | None:
        which_code = shutil.which("code")
        if which_code:
            return which_code

        local_app_data = os.environ.get("LOCALAPPDATA", "")
        program_files = os.environ.get("ProgramFiles", "")
        candidates = [
            Path(local_app_data) / "Programs" / "Microsoft VS Code" / "Code.exe",
            Path(program_files) / "Microsoft VS Code" / "Code.exe",
        ]
        for candidate in candidates:
            if candidate.is_file():
                return str(candidate)
        return None

    @staticmethod
    def _find_chrome_executable() -> str | None:
        which_chrome = shutil.which("chrome")
        if which_chrome:
            return which_chrome

        local_app_data = os.environ.get("LOCALAPPDATA", "")
        program_files = os.environ.get("ProgramFiles", "")
        program_files_x86 = os.environ.get("ProgramFiles(x86)", "")
        candidates = [
            Path(program_files) / "Google" / "Chrome" / "Application" / "chrome.exe",
            Path(local_app_data) / "Google" / "Chrome" / "Application" / "chrome.exe",
            Path(program_files_x86) / "Google" / "Chrome" / "Application" / "chrome.exe",
        ]
        for candidate in candidates:
            if candidate.is_file():
                return str(candidate)

        if sys.platform == "win32" and winreg is not None:
            for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
                try:
                    with winreg.OpenKey(
                        hive, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe"
                    ) as key:
                        val, _ = winreg.QueryValueEx(key, "")
                        if val and Path(str(val)).is_file():
                            return str(val)
                except OSError:
                    continue
        return None

    def open_chrome(self, url: str = "") -> QuickActionResult:
        """Launch Google Chrome explicitly using standard Windows installation locations."""
        exe = self._chrome_locator()
        if not exe:
            return QuickActionResult(
                success=False,
                action_id="open_chrome",
                message="Google Chrome is not installed in standard Windows paths or App Paths registry.",
            )
        cmd = [exe, "--force-renderer-accessibility"]
        clean_url = url.strip()
        if clean_url:
            cmd.append(clean_url)
        try:
            self._process_launcher(cmd)
            return QuickActionResult(
                success=True,
                action_id="open_chrome",
                message="Launched Google Chrome.",
                detail=clean_url or exe,
            )
        except OSError as exc:
            self._logger.error("Failed to launch Google Chrome: %s", exc)
            return QuickActionResult(
                success=False,
                action_id="open_chrome",
                message=f"Failed to launch Google Chrome: {exc}",
            )

    def open_browser(self, url: str = "https://www.google.com") -> QuickActionResult:
        """Open the user's default web browser safely."""
        opened = self._url_opener(QUrl(url))
        if opened:
            return QuickActionResult(
                success=True,
                action_id="open_browser",
                message="Opened default web browser.",
                detail=url,
            )
        return QuickActionResult(
            success=False,
            action_id="open_browser",
            message="Could not launch default web browser.",
        )

    def open_file_explorer(self, folder: Path | None = None) -> QuickActionResult:
        """Open Windows File Explorer to the user's home directory or target folder."""
        target = Path(folder).resolve() if folder is not None else Path.home()
        if not target.exists():
            return QuickActionResult(
                success=False,
                action_id="open_explorer",
                message=f"Target folder does not exist: {target}",
            )
        try:
            self._explorer_launcher(target)
            return QuickActionResult(
                success=True,
                action_id="open_explorer",
                message=f"Opened File Explorer at {target}.",
                detail=str(target),
            )
        except OSError as exc:
            self._logger.error("Failed to open File Explorer: %s", exc)
            return QuickActionResult(
                success=False,
                action_id="open_explorer",
                message=f"Failed to open File Explorer: {exc}",
            )

    def open_vscode(self) -> QuickActionResult:
        """Launch Visual Studio Code if installed on the system."""
        exe = self._find_vscode_executable()
        if not exe:
            return QuickActionResult(
                success=False,
                action_id="open_vscode",
                message="VS Code executable was not found in PATH or standard Windows install paths.",
            )
        try:
            self._process_launcher([exe])
            return QuickActionResult(
                success=True,
                action_id="open_vscode",
                message="Launched Visual Studio Code.",
                detail=exe,
            )
        except OSError as exc:
            self._logger.error("Failed to launch VS Code: %s", exc)
            return QuickActionResult(
                success=False,
                action_id="open_vscode",
                message=f"Failed to launch VS Code: {exc}",
            )

    def take_screenshot(self) -> QuickActionResult:
        """Capture the primary desktop screen to the ORBIT AI screenshots directory."""
        self.screenshots_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        destination = self.screenshots_dir / f"orbit_screenshot_{stamp}.png"
        try:
            saved = self._screenshot_grabber(destination)
        except Exception as exc:
            self._logger.error("Screenshot failed: %s", exc)
            return QuickActionResult(
                success=False,
                action_id="take_screenshot",
                message=f"Screenshot capture failed: {exc}",
            )

        if saved and destination.exists():
            return QuickActionResult(
                success=True,
                action_id="take_screenshot",
                message=f"Screenshot saved to {destination.name}.",
                detail=str(destination),
                data={"path": str(destination)},
            )
        return QuickActionResult(
            success=False,
            action_id="take_screenshot",
            message="Screenshot capture returned no image data.",
        )

    def get_system_information(self) -> QuickActionResult:
        """Gather detailed live Windows system metrics."""
        health = get_system_health(self.screenshots_dir)
        summary = (
            f"OS: {health['os']} ({health['architecture']})\n"
            f"OS Build: {health['os_version']}\n"
            f"CPU Logical Cores: {health['cpu_cores']}\n"
            f"Memory Usage: {health['ram_used_pct']}% "
            f"({health['ram_avail_gb']} GB free / {health['ram_total_gb']} GB total)\n"
            f"Disk Usage: {health['disk_used_pct']}% "
            f"({health['disk_free_gb']} GB free / {health['disk_total_gb']} GB total)\n"
            f"System Uptime: {health['uptime_hours']} hours\n"
            f"Python Runtime: {health['python_version']}"
        )
        return QuickActionResult(
            success=True,
            action_id="system_info",
            message="Collected live system information.",
            detail=summary,
            data=health,
        )
