"""Tests verifying official ORBIT AI logo integration, brand palette, splash screen, About page, and installer icon config."""

from __future__ import annotations

import struct
from pathlib import Path

from PySide6.QtGui import QIcon, QImage
from PySide6.QtWidgets import QApplication

import main as orbit_main
from config.settings import AppSettings, DEFAULT_THEME
from ui.components.splash_screen import OrbitSplashScreen
from ui.theme import BRAND_BLACK, BRAND_GOLD, BRAND_PURPLE, BRAND_WHITE, PALETTE, build_stylesheet

REPO_ROOT = Path(__file__).resolve().parent.parent
ASSETS_DIR = REPO_ROOT / "assets"


def test_official_logo_assets_and_ico_valid() -> None:
    expected_images = [
        ASSETS_DIR / "images" / "orbit_logo_original.png",
        ASSETS_DIR / "images" / "orbit_mark_original.png",
        ASSETS_DIR / "images" / "orbit_logo_mark.png",
        ASSETS_DIR / "images" / "orbit_logo_wordmark.png",
        ASSETS_DIR / "images" / "orbit_logo_square.png",
        ASSETS_DIR / "images" / "orbit_logo_transparent.png",
        ASSETS_DIR / "images" / "orbit_logo_transparent_sm.png",
        ASSETS_DIR / "images" / "orbit_logo_splash.png",
        ASSETS_DIR / "images" / "installer_wizard.bmp",
        ASSETS_DIR / "images" / "installer_wizard_small.bmp",
        ASSETS_DIR / "icons" / "orbit_logo_icon.png",
    ]
    for path in expected_images:
        assert path.exists(), f"Missing branding asset: {path}"
        img = QImage(str(path))
        assert not img.isNull(), f"Failed to load image: {path}"

    # Verify multi-resolution Windows .ico header contains expected icon sizes
    ico_path = ASSETS_DIR / "icons" / "orbit_logo.ico"
    assert ico_path.exists()
    raw = ico_path.read_bytes()
    reserved, ico_type, count = struct.unpack_from("<HHH", raw, 0)
    assert reserved == 0
    assert ico_type == 1
    assert count >= 6
    dims = []
    for i in range(count):
        w, h = struct.unpack_from("<BB", raw, 6 + i * 16)
        dims.append((256 if w == 0 else w, 256 if h == 0 else h))
    for req in (16, 24, 32, 48, 64, 128, 256):
        assert (req, req) in dims, f"ICO missing {req}x{req} frame (found {dims})"


def test_brand_colors_and_default_theme() -> None:
    assert DEFAULT_THEME == "orbit_obsidian"
    assert BRAND_BLACK == "#000000"
    assert BRAND_WHITE == "#F4F4F4"
    assert BRAND_PURPLE == "#81349A"
    assert BRAND_GOLD == "#DFB148"
    assert PALETTE["purple"] == "#81349A"
    assert PALETTE["gold"] == "#DFB148"
    qss = build_stylesheet("orbit_obsidian")
    assert "#81349A" in qss
    assert "#DFB148" in qss


def test_splash_screen_and_about_sidebar_integration(
    qapp: QApplication,
    isolated_settings: AppSettings,
) -> None:
    splash = OrbitSplashScreen(ASSETS_DIR)
    try:
        splash.set_status("Loading test...", 0.5)
        pm = splash.grab()
        assert not pm.isNull()
        assert splash.width() == 720
        assert splash.height() == 400
    finally:
        splash.close()

    _app, window, _controller, guard = orbit_main.create_application(
        settings=isolated_settings,
        enforce_single_instance=False,
    )
    try:
        assert window.logo_path.name == "orbit_logo.ico"
        assert not window.windowIcon().isNull()
        assert not QIcon(str(window.logo_path)).isNull()

        # Header displays official full Orbit AI logo cleanly (without duplicate sidebar card)
        assert not hasattr(window.sidebar, "logo_label")

        # About page accessible via sidebar navigation and displays logo
        window.navigate_to("about")
        qapp.processEvents()
        assert window.stack.currentWidget() is window.about_page
        assert window.about_page.logo_label.pixmap() is not None
        assert not window.about_page.logo_label.pixmap().isNull()
        assert not window.about_page.grab().isNull()
    finally:
        window.close()
        guard.release()


def test_packaging_installer_references_official_logo() -> None:
    iss_text = (REPO_ROOT / "packaging" / "installer.iss").read_text(encoding="utf-8")
    assert r"SetupIconFile=..\assets\icons\orbit_logo.ico" in iss_text
    assert r"WizardImageFile=..\assets\images\installer_wizard.bmp" in iss_text
    assert r"WizardSmallImageFile=..\assets\images\installer_wizard_small.bmp" in iss_text
    assert r'Name: "{group}\ORBIT AI"; Filename: "{app}\ORBIT-AI.exe"; IconFilename: "{app}\ORBIT-AI.exe"' in iss_text

    spec_text = (REPO_ROOT / "packaging" / "orbit_ai.spec").read_text(encoding="utf-8")
    assert 'orbit_logo.ico' in spec_text
