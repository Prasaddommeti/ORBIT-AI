"""Activity, system status, system health, and notifications panel for ORBIT AI."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QProgressBar,
    QVBoxLayout,
    QWidget,
)

from ui.theme import PALETTE


class StatusPanelWidget(QFrame):
    """Displays runtime status, system health telemetry, notifications, and activity logs."""

    def __init__(self, title: str = "ACTIVITY & SYSTEM HEALTH", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("PanelCard")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 14)
        layout.setSpacing(10)

        header = QLabel(title)
        header.setObjectName("SectionHeader")
        layout.addWidget(header)

        # Runtime status summary card
        status_card = QFrame()
        status_card.setObjectName("InnerCard")
        status_layout = QVBoxLayout(status_card)
        status_layout.setContentsMargins(10, 8, 10, 8)
        status_layout.setSpacing(4)

        self.core_status_label = self._make_status_row(status_layout, "Core State", "INITIALIZING")
        self.db_status_label = self._make_status_row(status_layout, "SQLite Storage", "Pending")
        self.log_status_label = self._make_status_row(status_layout, "Logging Service", "Active")
        layout.addWidget(status_card)

        # System Health Telemetry card
        health_card = QFrame()
        health_card.setObjectName("InnerCard")
        health_layout = QVBoxLayout(health_card)
        health_layout.setContentsMargins(10, 8, 10, 8)
        health_layout.setSpacing(6)

        health_title = QLabel("SYSTEM HEALTH")
        health_title.setStyleSheet(
            f"color: {PALETTE['text_muted']}; font-size: 10px; font-weight: 700; letter-spacing: 1px;"
        )
        health_layout.addWidget(health_title)

        self.ram_label, self.ram_bar = self._make_health_bar(health_layout, "Memory (RAM)")
        self.disk_label, self.disk_bar = self._make_health_bar(health_layout, "System Disk")
        self.runtime_label = self._make_status_row(health_layout, "Environment", "Inspecting...")
        layout.addWidget(health_card)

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

    def _make_health_bar(self, parent_layout: QVBoxLayout, title: str) -> tuple[QLabel, QProgressBar]:
        row = QHBoxLayout()
        name_lbl = QLabel(title)
        name_lbl.setStyleSheet(f"color: {PALETTE['text_secondary']}; font-size: 11px;")
        val_lbl = QLabel("--%")
        val_lbl.setStyleSheet(f"color: {PALETTE['text_main']}; font-size: 11px; font-weight: 600;")
        row.addWidget(name_lbl)
        row.addStretch(1)
        row.addWidget(val_lbl)
        parent_layout.addLayout(row)

        bar = QProgressBar()
        bar.setRange(0, 100)
        bar.setValue(0)
        bar.setTextVisible(False)
        parent_layout.addWidget(bar)
        return val_lbl, bar

    def update_system_status(self, state_label: str, db_ready: bool) -> None:
        """Update displayed core and database status indicators."""
        self.core_status_label.setText(state_label)
        self.db_status_label.setText("Connected" if db_ready else "Unavailable")

    def update_system_health(self, health: dict[str, Any]) -> None:
        """Update RAM, disk, and OS telemetry widgets."""
        ram_pct = int(round(float(health.get("ram_used_pct", 0.0))))
        disk_pct = int(round(float(health.get("disk_used_pct", 0.0))))
        self.ram_bar.setValue(max(0, min(100, ram_pct)))
        self.disk_bar.setValue(max(0, min(100, disk_pct)))
        self.ram_label.setText(
            f"{ram_pct}% ({health.get('ram_avail_gb', 0)} GB free)"
        )
        disk_free = health.get("disk_free_gb", 0)
        if health.get("disk_low"):
            self.disk_label.setStyleSheet(f"color: {PALETTE['warning']}; font-size: 11px; font-weight: 700;")
            self.disk_label.setText(f"{disk_pct}% ({disk_free} GB free · LOW)")
        else:
            self.disk_label.setStyleSheet(f"color: {PALETTE['text_main']}; font-size: 11px; font-weight: 600;")
            self.disk_label.setText(f"{disk_pct}% ({disk_free} GB free)")
        self.runtime_label.setText(
            f"{health.get('os', 'Windows')} · {health.get('cpu_cores', '?')} cores"
        )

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
