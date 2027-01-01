"""Dedicated About page displaying the official ORBIT AI logo, brand palette, and version info."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from config.settings import APP_NAME, APP_TAGLINE, APP_VERSION
from ui.theme import BRAND_BLACK, BRAND_GOLD, BRAND_PURPLE, BRAND_WHITE, PALETTE


class AboutPageWidget(QWidget):
    """About ORBIT AI page featuring the exact official logo and brand identity."""

    check_updates_requested = Signal()

    def __init__(self, assets_dir: Path, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.assets_dir = assets_dir
        self._build_ui()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        outer.addWidget(scroll)

        container = QWidget()
        layout = QVBoxLayout(container)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(14)

        title = QLabel("ABOUT ORBIT AI")
        title.setObjectName("SectionHeader")
        layout.addWidget(title)

        # Hero Brand Banner showcasing the exact official logo on pure black #000000
        hero = QFrame()
        hero.setObjectName("BrandHeroCard")
        hero_layout = QVBoxLayout(hero)
        hero_layout.setContentsMargins(28, 30, 28, 28)
        hero_layout.setSpacing(12)
        hero_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.logo_label = QLabel()
        self.logo_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.logo_label.setStyleSheet("background: transparent; border: none;")
        logo_path = self.assets_dir / "images" / "orbit_logo_wordmark.png"
        if not logo_path.exists():
            logo_path = self.assets_dir / "images" / "orbit_logo_original.png"
        if logo_path.exists():
            pixmap = QPixmap(str(logo_path))
            if not pixmap.isNull():
                scaled = pixmap.scaledToHeight(140, Qt.TransformationMode.SmoothTransformation)
                self.logo_label.setPixmap(scaled)
        else:
            self.logo_label.setText(APP_NAME)
            self.logo_label.setStyleSheet(
                f"color: {BRAND_WHITE}; font-size: 32px; font-weight: 700; background: transparent;"
            )
        hero_layout.addWidget(self.logo_label)

        tagline_lbl = QLabel(APP_TAGLINE)
        tagline_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        tagline_lbl.setStyleSheet(
            f"color: {BRAND_WHITE}; font-size: 14px; font-weight: 500; letter-spacing: 0.6px; background: transparent;"
        )
        hero_layout.addWidget(tagline_lbl)

        version_badge = QLabel(f"Version {APP_VERSION}  ·  Windows Native Desktop Assistant")
        version_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        version_badge.setStyleSheet(
            f"color: {BRAND_GOLD}; font-size: 12px; font-weight: 700; letter-spacing: 0.8px; "
            "background-color: rgba(129, 52, 154, 48); border: 1px solid rgba(223, 177, 72, 130); "
            "border-radius: 12px; padding: 5px 16px;"
        )
        hero_layout.addWidget(version_badge, alignment=Qt.AlignmentFlag.AlignCenter)

        self.check_updates_btn = QPushButton("Check for Updates")
        self.check_updates_btn.setObjectName("PrimaryButton")
        self.check_updates_btn.clicked.connect(self.check_updates_requested.emit)
        hero_layout.addWidget(self.check_updates_btn, alignment=Qt.AlignmentFlag.AlignCenter)

        layout.addWidget(hero)

        # Application Details Card
        details_card = QFrame()
        details_card.setObjectName("PanelCard")
        details_layout = QVBoxLayout(details_card)
        details_layout.setContentsMargins(16, 14, 16, 14)
        details_layout.setSpacing(10)

        details_heading = QLabel("APPLICATION INFORMATION")
        details_heading.setObjectName("SectionHeader")
        details_layout.addWidget(details_heading)

        rows = [
            ("Product Name", APP_NAME),
            ("Release Version", f"v{APP_VERSION}"),
            ("Creator / Developer", "Prasad Dommeti"),
            ("Platform", "Windows 10 / Windows 11 (x64) · PySide6 (Qt6)"),
            ("AI Engine", "Google Gemini (Primary) · OpenAI-Compatible · Local Ollama"),
            ("Voice Stack", "Gemini Live · Offline Vosk STT · Windows SAPI / Neural TTS"),
            ("Storage & Security", "SQLite (v2) · Windows Credential Manager (advapi32.dll)"),
            ("License", "MIT License (bundled libraries in THIRD_PARTY_NOTICES.md)"),
        ]
        for key, value in rows:
            row = QHBoxLayout()
            k_lbl = QLabel(key)
            k_lbl.setStyleSheet(f"color: {PALETTE['text_secondary']}; font-weight: 600; min-width: 170px;")
            v_lbl = QLabel(value)
            v_lbl.setStyleSheet(f"color: {PALETTE['text_main']};")
            v_lbl.setWordWrap(True)
            row.addWidget(k_lbl)
            row.addWidget(v_lbl, stretch=1)
            details_layout.addLayout(row)

        layout.addWidget(details_card)

        # Official Brand Identity Card
        brand_card = QFrame()
        brand_card.setObjectName("PanelCard")
        brand_layout = QVBoxLayout(brand_card)
        brand_layout.setContentsMargins(16, 14, 16, 14)
        brand_layout.setSpacing(10)

        brand_heading = QLabel("OFFICIAL BRAND PALETTE")
        brand_heading.setObjectName("SectionHeader")
        brand_layout.addWidget(brand_heading)

        swatches_row = QHBoxLayout()
        swatches_row.setSpacing(12)
        for name, hex_code, role, text_col in (
            ("Obsidian Black", BRAND_BLACK, "Brand Backdrop", BRAND_WHITE),
            ("White", BRAND_WHITE, "Primary Wordmark", "#070609"),
            ("Orbit Purple", BRAND_PURPLE, "Gradient Accent", BRAND_WHITE),
            ("Orbit Gold", BRAND_GOLD, "Gradient Highlight", "#070609"),
        ):
            swatch = QFrame()
            swatch.setStyleSheet(
                f"background-color: {hex_code}; border: 1px solid {PALETTE['border_glow']}; border-radius: 10px;"
            )
            sw_layout = QVBoxLayout(swatch)
            sw_layout.setContentsMargins(12, 11, 12, 11)
            sw_layout.setSpacing(2)
            n_lbl = QLabel(name)
            n_lbl.setStyleSheet(f"color: {text_col}; font-size: 12px; font-weight: 700; border: none; background: transparent;")
            c_lbl = QLabel(f"{hex_code}\n{role}")
            c_lbl.setStyleSheet(f"color: {text_col}; font-size: 10px; border: none; background: transparent;")
            sw_layout.addWidget(n_lbl)
            sw_layout.addWidget(c_lbl)
            swatches_row.addWidget(swatch, stretch=1)

        brand_layout.addLayout(swatches_row)
        layout.addWidget(brand_card)
        layout.addStretch(1)

        scroll.setWidget(container)
