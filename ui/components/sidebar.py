"""Navigation sidebar component for ORBIT AI."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QButtonGroup, QFrame, QLabel, QPushButton, QVBoxLayout, QWidget

from config.settings import APP_VERSION
from ui.theme import PALETTE

NAV_ITEMS = [
    ("dashboard", "Dashboard"),
    ("conversation", "Conversation"),
    ("activity", "Activity"),
    ("integrations", "Integrations"),
    ("settings", "Settings"),
    ("about", "About"),
]


class SidebarWidget(QFrame):
    """Left-hand navigation sidebar for ORBIT AI views."""

    section_selected = Signal(str)

    def __init__(self, parent: QWidget | None = None, assets_dir: Path | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("SidebarFrame")
        self.setFixedWidth(210)
        self._assets_dir = assets_dir

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 18, 14, 16)
        layout.setSpacing(8)

        nav_title = QLabel("NAVIGATION")
        nav_title.setStyleSheet(
            f"color: {PALETTE['text_muted']}; font-size: 11px; font-weight: 700; letter-spacing: 1.4px;"
        )
        layout.addWidget(nav_title)

        self._button_group = QButtonGroup(self)
        self._button_group.setExclusive(True)
        self._buttons: dict[str, QPushButton] = {}

        for section_id, label in NAV_ITEMS:
            btn = QPushButton(label)
            btn.setObjectName("SidebarNavButton")
            btn.setCheckable(True)
            btn.clicked.connect(lambda _checked=False, sid=section_id: self.section_selected.emit(sid))
            self._button_group.addButton(btn)
            self._buttons[section_id] = btn
            layout.addWidget(btn)

        layout.addStretch(1)

        footer = QFrame()
        footer.setObjectName("InnerCard")
        footer_layout = QVBoxLayout(footer)
        footer_layout.setContentsMargins(10, 10, 10, 10)
        footer_layout.setSpacing(4)

        phase_label = QLabel(f"ORBIT DESKTOP v{APP_VERSION}")
        phase_label.setStyleSheet(
            f"color: {PALETTE['cyan']}; font-size: 10px; font-weight: 700; letter-spacing: 1px;"
        )
        info_label = QLabel("Hybrid AI & Voice\nWindows Native Qt6")
        info_label.setStyleSheet(f"color: {PALETTE['text_secondary']}; font-size: 11px;")
        footer_layout.addWidget(phase_label)
        footer_layout.addWidget(info_label)
        layout.addWidget(footer)

        self.set_active_section("dashboard")

    def set_active_section(self, section_id: str) -> None:
        """Visually select the given sidebar section."""
        button = self._buttons.get(section_id)
        if button is not None:
            button.setChecked(True)
