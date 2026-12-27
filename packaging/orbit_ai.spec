# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller --onedir specification for building standalone Windows ORBIT AI binaries."""

from pathlib import Path
from PyInstaller.utils.hooks import collect_all

ROOT_DIR = Path(SPECPATH).resolve().parent
ASSETS_DIR = ROOT_DIR / "assets"
ICO_PATH = ASSETS_DIR / "icons" / "orbit_logo.ico"

datas = [(str(ASSETS_DIR), "assets")]
binaries = []
hiddenimports = [
    "PySide6.QtSvg",
    "PySide6.QtTextToSpeech",
    "google.genai",
    "google.auth",
    "vosk",
    "sounddevice",
    "speech_recognition",
    "aifc",
    "chunk",
    "audioop",
    "edge_tts",
    "miniaudio",
    "uiautomation",
    "comtypes",
    "comtypes.stream",
    "requests",
    "aiohttp",
    "websockets",
    "truststore",
]

for pkg in (
    "vosk",
    "sounddevice",
    "speech_recognition",
    "google.genai",
    "edge_tts",
    "miniaudio",
    "uiautomation",
    "comtypes",
    "certifi",
):
    d, b, h = collect_all(pkg)
    datas += d
    binaries += b
    hiddenimports += h

a = Analysis(
    [str(ROOT_DIR / "main.py")],
    pathex=[str(ROOT_DIR)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["pytest", "tkinter"],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe_kwargs = {}
if ICO_PATH.exists():
    exe_kwargs["icon"] = str(ICO_PATH)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="ORBIT-AI",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    **exe_kwargs,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="ORBIT-AI",
)
