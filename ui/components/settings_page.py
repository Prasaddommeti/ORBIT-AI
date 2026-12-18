"""Functional Settings view for ORBIT AI."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ui.theme import PALETTE, THEMES


class SettingsPageWidget(QWidget):
    """Interactive settings page persisting non-sensitive preferences via AppController."""

    settings_changed = Signal(dict)
    clear_history_requested = Signal()
    open_data_folder_requested = Signal()

    def __init__(self, public_settings: dict[str, Any], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._loading = False
        self._build_ui(public_settings)

    def _build_ui(self, public_settings: dict[str, Any]) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(14)

        title = QLabel("APPLICATION SETTINGS & PREFERENCES")
        title.setObjectName("SectionHeader")
        layout.addWidget(title)

        # Preferences Card
        pref_card = QFrame()
        pref_card.setObjectName("PanelCard")
        pref_layout = QVBoxLayout(pref_card)
        pref_layout.setContentsMargins(16, 14, 16, 14)
        pref_layout.setSpacing(12)

        # Theme selection
        theme_row = QHBoxLayout()
        theme_label = QLabel("Interface Theme")
        theme_label.setStyleSheet(f"color: {PALETTE['text_secondary']}; font-weight: 600;")
        self.theme_combo = QComboBox()
        for key, theme_data in THEMES.items():
            self.theme_combo.addItem(theme_data["label"], userData=key)
        self.theme_combo.currentIndexChanged.connect(self._on_theme_changed)
        theme_row.addWidget(theme_label)
        theme_row.addStretch(1)
        theme_row.addWidget(self.theme_combo)
        pref_layout.addLayout(theme_row)

        # Startup toggle
        self.startup_checkbox = QCheckBox("Launch ORBIT AI automatically when Windows starts")
        self.startup_checkbox.toggled.connect(
            lambda checked: self._emit_update({"launch_on_startup": checked})
        )
        pref_layout.addWidget(self.startup_checkbox)

        # Sound effects toggle
        self.sound_checkbox = QCheckBox("Enable subtle UI sound effects")
        self.sound_checkbox.toggled.connect(
            lambda checked: self._emit_update({"sound_effects_enabled": checked})
        )
        pref_layout.addWidget(self.sound_checkbox)

        # Animation toggle
        self.animations_checkbox = QCheckBox("Enable AI Core && interface animations")
        self.animations_checkbox.toggled.connect(
            lambda checked: self._emit_update({"animations_enabled": checked})
        )
        pref_layout.addWidget(self.animations_checkbox)

        layout.addWidget(pref_card)

        # Storage & Diagnostics Card
        info_card = QFrame()
        info_card.setObjectName("PanelCard")
        info_layout = QVBoxLayout(info_card)
        info_layout.setContentsMargins(16, 14, 16, 14)
        info_layout.setSpacing(10)

        self.version_label = self._add_info_row(
            info_layout,
            "Application Version",
            f"{public_settings['app_name']} v{public_settings['version']}",
        )
        self.data_dir_label = self._add_info_row(
            info_layout,
            "Data Storage Location",
            str(public_settings["data_dir"]),
        )
        self._add_info_row(
            info_layout,
            "SQLite Database",
            str(public_settings["db_path"]),
        )
        self._add_info_row(
            info_layout,
            "Security & Credentials",
            "Windows Credential Manager boundary ready (no plaintext secrets stored)",
        )

        actions_row = QHBoxLayout()
        self.open_data_btn = QPushButton("Open Data Folder")
        self.open_data_btn.setObjectName("SecondaryIconButton")
        self.open_data_btn.clicked.connect(self.open_data_folder_requested.emit)

        self.clear_history_btn = QPushButton("Clear Conversation History")
        self.clear_history_btn.setObjectName("DangerOutlineButton")
        self.clear_history_btn.clicked.connect(self._confirm_clear_history)

        actions_row.addWidget(self.open_data_btn)
        actions_row.addStretch(1)
        actions_row.addWidget(self.clear_history_btn)
        info_layout.addLayout(actions_row)

        layout.addWidget(info_card)
        layout.addStretch(1)

        self.sync_from_settings(public_settings)

    def _add_info_row(self, parent_layout: QVBoxLayout, label: str, value: str) -> QLabel:
        row = QHBoxLayout()
        k_lbl = QLabel(label)
        k_lbl.setStyleSheet(f"color: {PALETTE['text_secondary']}; font-weight: 600; min-width: 170px;")
        v_lbl = QLabel(value)
        v_lbl.setStyleSheet(f"color: {PALETTE['text_main']};")
        v_lbl.setWordWrap(True)
        row.addWidget(k_lbl)
        row.addWidget(v_lbl, stretch=1)
        parent_layout.addLayout(row)
        return v_lbl

    def sync_from_settings(self, public_settings: dict[str, Any]) -> None:
        """Update control states from persisted settings without triggering feedback loops."""
        self._loading = True
        try:
            target_theme = str(public_settings.get("theme", "dark_orbital"))
            idx = self.theme_combo.findData(target_theme)
            if idx >= 0:
                self.theme_combo.setCurrentIndex(idx)
            self.startup_checkbox.setChecked(bool(public_settings.get("launch_on_startup", False)))
            self.sound_checkbox.setChecked(bool(public_settings.get("sound_effects_enabled", True)))
            self.animations_checkbox.setChecked(bool(public_settings.get("animations_enabled", True)))
            self.version_label.setText(
                f"{public_settings.get('app_name', 'ORBIT AI')} v{public_settings.get('version', '0.2.0')}"
            )
            self.data_dir_label.setText(str(Path(str(public_settings.get("data_dir", "")))))
        finally:
            self._loading = False

    def _on_theme_changed(self, index: int) -> None:
        if self._loading:
            return
        theme_key = self.theme_combo.itemData(index)
        if theme_key:
            self._emit_update({"theme": str(theme_key)})

    def _emit_update(self, payload: dict[str, Any]) -> None:
        if not self._loading:
            self.settings_changed.emit(payload)

    def _confirm_clear_history(self) -> None:
        reply = QMessageBox.question(
            self,
            "Clear Conversation History",
            "Delete all stored conversation messages from local SQLite storage?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            self.clear_history_requested.emit()
