"""Activity, system status, and notifications panel for ORBIT AI."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QVBoxLayout, QWidget

from ui.theme import PALETTE


class StatusPanelWidget(QFrame):
    """Displays recent activity, runtime component status, and system notifications."""

    def __init__(self, title: str = "ACTIVITY & SYSTEM STATUS", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("PanelCard")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 14)
        layout.setSpacing(10)

        header = QLabel(title)
        header.setObjectName("SectionHeader")
        layout.addWidget(header)

        # Runtime status summary grid
        status_card = QFrame()
        status_card.setObjectName("InnerCard")
        status_layout = QVBoxLayout(status_card)
        status_layout.setContentsMargins(10, 8, 10, 8)
        status_layout.setSpacing(4)

        self.core_status_label = self._make_status_row(status_layout, "Core State", "INITIALIZING")
        self.db_status_label = self._make_status_row(status_layout, "SQLite Storage", "Pending")
        self.log_status_label = self._make_status_row(status_layout, "Logging Service", "Active")
        layout.addWidget(status_card)

        # System notification banner
        self.notification_label = QLabel("System notifications will appear here.")
        self.notification_label.setWordWrap(True)
        self.notification_label.setStyleSheet(
            f"background-color: {PALETTE['bg_elevated']}; color: {PALETTE['text_secondary']}; "
            f"border: 1px solid {PALETTE['border']}; border-radius: 8px; padding: 8px; font-size: 12px;"
        )
        layout.addWidget(self.notification_label)

        # Recent activity list
        recent_header = QLabel("RECENT ACTIVITY")
        recent_header.setStyleSheet(
            f"color: {PALETTE['text_muted']}; font-size: 11px; font-weight: 700; letter-spacing: 1px;"
        )
        layout.addWidget(recent_header)

        self.activity_list = QListWidget()
        self.activity_list.setObjectName("ActivityList")
        self.activity_list.setWordWrap(True)
        self.activity_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        layout.addWidget(self.activity_list, stretch=1)

    def _make_status_row(self, parent_layout: QVBoxLayout, name: str, initial_value: str) -> QLabel:
        row = QHBoxLayout()
        key_label = QLabel(name)
        key_label.setStyleSheet(f"color: {PALETTE['text_secondary']}; font-size: 12px;")
        val_label = QLabel(initial_value)
        val_label.setStyleSheet(f"color: {PALETTE['cyan']}; font-size: 12px; font-weight: 600;")
        row.addWidget(key_label)
        row.addStretch(1)
        row.addWidget(val_label)
        parent_layout.addLayout(row)
        return val_label

    def update_system_status(self, state_label: str, db_ready: bool) -> None:
        """Update displayed core and database status indicators."""
        self.core_status_label.setText(state_label)
        self.db_status_label.setText("Connected" if db_ready else "Unavailable")

    def show_notification(self, level: str, message: str) -> None:
        """Display the latest system notification with level-appropriate accent."""
        level_upper = level.upper()
        if level_upper == "ERROR":
            border = PALETTE["error"]
            color = PALETTE["error"]
        elif level_upper == "WARNING":
            border = PALETTE["warning"]
            color = PALETTE["warning"]
        else:
            border = PALETTE["primary_blue"]
            color = PALETTE["cyan"]

        self.notification_label.setStyleSheet(
            f"background-color: {PALETTE['bg_elevated']}; color: {color}; "
            f"border: 1px solid {border}; border-radius: 8px; padding: 8px; font-size: 12px;"
        )
        self.notification_label.setText(f"[{level_upper}] {message}")

    def load_activities(self, activities: list[dict[str, Any]]) -> None:
        """Populate activity list from persisted records (newest first)."""
        self.activity_list.clear()
        for entry in activities:
            self._insert_activity_item(entry, top=False)

    def prepend_activity(self, entry: dict[str, Any]) -> None:
        """Insert a newly recorded activity item at the top of the list."""
        self._insert_activity_item(entry, top=True)
        while self.activity_list.count() > 50:
            self.activity_list.takeItem(self.activity_list.count() - 1)

    def _insert_activity_item(self, entry: dict[str, Any], top: bool) -> None:
        category = entry.get("category", "SYSTEM")
        message = entry.get("message", "")
        raw_ts = str(entry.get("timestamp", "")).strip()
        time_str = ""
        if raw_ts:
            try:
                time_str = datetime.fromisoformat(raw_ts).astimezone().strftime("%H:%M:%S")
            except ValueError:
                time_str = raw_ts[11:19] if len(raw_ts) >= 19 else raw_ts
        prefix = f"[{time_str}] " if time_str else ""
        item = QListWidgetItem(f"{prefix}{category}: {message}")
        if top:
            self.activity_list.insertItem(0, item)
        else:
            self.activity_list.addItem(item)
