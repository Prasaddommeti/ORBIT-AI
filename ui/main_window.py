"""Main Windows desktop application window for ORBIT AI."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtGui import QCloseEvent, QIcon
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from core.app_controller import AppController
from core.state import STATE_METADATA, AppState
from ui.components import (
    AICoreWidget,
    CommandInputWidget,
    ConversationPanelWidget,
    SidebarWidget,
    StatusPanelWidget,
)
from ui.theme import PALETTE, build_stylesheet


class MainWindow(QMainWindow):
    """Primary ORBIT AI desktop window housing header, sidebar, core, and panels."""

    def __init__(self, controller: AppController, assets_dir: Path | None = None) -> None:
        super().__init__()
        self.controller = controller
        self.assets_dir = assets_dir or (Path(__file__).resolve().parent.parent / "assets")

        self.setWindowTitle(f"{controller.settings.app_name} — {controller.settings.tagline}")
        self.setMinimumSize(1020, 660)
        self.resize(1240, 780)
        self.setStyleSheet(build_stylesheet())

        logo_path = self.assets_dir / "icons" / "orbit_logo.svg"
        if logo_path.exists():
            self.setWindowIcon(QIcon(str(logo_path)))

        self._section_indices: dict[str, int] = {}
        self._build_ui(logo_path)
        self._connect_signals()

    def _build_ui(self, logo_path: Path) -> None:
        root = QWidget(self)
        root.setObjectName("RootCentral")
        self.setCentralWidget(root)

        root_layout = QVBoxLayout(root)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        # A. Header
        root_layout.addWidget(self._build_header(logo_path))

        # Main horizontal body: F. Sidebar + Stacked Workspace
        body_layout = QHBoxLayout()
        body_layout.setContentsMargins(0, 0, 0, 0)
        body_layout.setSpacing(0)

        self.sidebar = SidebarWidget(self)
        body_layout.addWidget(self.sidebar)

        self.stack = QStackedWidget(self)
        self._build_pages()
        body_layout.addWidget(self.stack, stretch=1)

        root_layout.addLayout(body_layout, stretch=1)

    def _build_header(self, logo_path: Path) -> QFrame:
        header = QFrame(self)
        header.setObjectName("HeaderBar")
        header.setFixedHeight(68)

        layout = QHBoxLayout(header)
        layout.setContentsMargins(18, 10, 18, 10)
        layout.setSpacing(14)

        logo_label = QLabel()
        logo_label.setFixedSize(40, 40)
        if logo_path.exists():
            pixmap = QIcon(str(logo_path)).pixmap(40, 40)
            logo_label.setPixmap(pixmap)
        else:
            logo_label.setText("O")
            logo_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(logo_label)

        brand_layout = QVBoxLayout()
        brand_layout.setSpacing(1)
        title_label = QLabel(self.controller.settings.app_name)
        title_label.setObjectName("AppTitle")
        tagline_label = QLabel(self.controller.settings.tagline)
        tagline_label.setObjectName("AppTagline")
        brand_layout.addWidget(title_label)
        brand_layout.addWidget(tagline_label)
        layout.addLayout(brand_layout)

        layout.addStretch(1)

        self.header_status_badge = QLabel("INITIALIZING")
        self.header_status_badge.setObjectName("StatusBadge")
        self.header_status_badge.setFixedHeight(28)
        self.header_status_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.header_status_badge)

        self.header_settings_btn = QPushButton("Settings")
        self.header_settings_btn.setObjectName("SecondaryIconButton")
        self.header_settings_btn.setToolTip("Open ORBIT AI Settings")
        layout.addWidget(self.header_settings_btn)

        return header

    def _build_pages(self) -> None:
        # 1. Dashboard page (Core + Command + Conversation + Activity)
        dashboard = QWidget()
        dash_layout = QGridLayout(dashboard)
        dash_layout.setContentsMargins(16, 16, 16, 16)
        dash_layout.setSpacing(14)

        core_card = QFrame()
        core_card.setObjectName("PanelCard")
        core_card_layout = QVBoxLayout(core_card)
        core_card_layout.setContentsMargins(10, 10, 10, 10)
        self.ai_core = AICoreWidget(core_card)
        core_card_layout.addWidget(self.ai_core)

        self.dashboard_conversation = ConversationPanelWidget("CONVERSATION", dashboard)
        self.dashboard_command = CommandInputWidget(dashboard)
        self.dashboard_activity = StatusPanelWidget("ACTIVITY & STATUS", dashboard)

        dash_layout.addWidget(core_card, 0, 0)
        dash_layout.addWidget(self.dashboard_conversation, 1, 0)
        dash_layout.addWidget(self.dashboard_command, 2, 0)
        dash_layout.addWidget(self.dashboard_activity, 0, 1, 3, 1)
        dash_layout.setColumnStretch(0, 3)
        dash_layout.setColumnStretch(1, 2)
        dash_layout.setRowStretch(0, 5)
        dash_layout.setRowStretch(1, 4)
        dash_layout.setRowStretch(2, 0)

        # 2. Dedicated Conversation page
        convo_page = QWidget()
        convo_layout = QVBoxLayout(convo_page)
        convo_layout.setContentsMargins(16, 16, 16, 16)
        convo_layout.setSpacing(12)
        self.full_conversation = ConversationPanelWidget("CONVERSATION HISTORY", convo_page)
        self.full_command = CommandInputWidget(convo_page)
        convo_layout.addWidget(self.full_conversation, stretch=1)
        convo_layout.addWidget(self.full_command)

        # 3. Dedicated Activity page
        activity_page = QWidget()
        activity_layout = QVBoxLayout(activity_page)
        activity_layout.setContentsMargins(16, 16, 16, 16)
        self.full_activity = StatusPanelWidget("SYSTEM ACTIVITY & NOTIFICATIONS", activity_page)
        activity_layout.addWidget(self.full_activity)

        # 4. Integrations (Coming Soon) page
        integrations_page = self._build_integrations_page()

        # 5. Settings page
        settings_page = self._build_settings_page()

        pages = [
            ("dashboard", dashboard),
            ("conversation", convo_page),
            ("activity", activity_page),
            ("integrations", integrations_page),
            ("settings", settings_page),
        ]
        for section_id, widget in pages:
            idx = self.stack.addWidget(widget)
            self._section_indices[section_id] = idx

    def _build_integrations_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(14)

        title = QLabel("INTEGRATIONS & FUTURE MODULES (COMING SOON)")
        title.setObjectName("SectionHeader")
        layout.addWidget(title)

        subtitle = QLabel(
            "Part 1 establishes the core desktop, persistence, logging, and security boundaries. "
            "Future modules below are architectural milestones and are not yet active:"
        )
        subtitle.setObjectName("SecondaryText")
        subtitle.setWordWrap(True)
        layout.addWidget(subtitle)

        roadmap = [
            ("Part 3 — Voice Engine & Wake Word", "Local microphone capture, wake word detection, and speech pipeline."),
            ("Part 4 — AI Reasoning Engine", "Pluggable LLM reasoning connected via secure credential store."),
            ("Part 5 — Windows Desktop Automation", "Approval-gated desktop actions with explicit user confirmation."),
            ("Part 6 — Messaging Integrations", "Gmail, WhatsApp, and notification connectors."),
            ("Part 7 — API Integration Hub", "Centralized external service connectors backed by Windows Credential Manager."),
        ]
        for heading, desc in roadmap:
            card = QFrame()
            card.setObjectName("PanelCard")
            card_layout = QVBoxLayout(card)
            card_layout.setContentsMargins(14, 12, 14, 12)
            card_layout.setSpacing(4)
            h_lbl = QLabel(heading)
            h_lbl.setStyleSheet(f"color: {PALETTE['cyan']}; font-weight: 600; font-size: 13px;")
            d_lbl = QLabel(desc)
            d_lbl.setObjectName("SecondaryText")
            d_lbl.setWordWrap(True)
            card_layout.addWidget(h_lbl)
            card_layout.addWidget(d_lbl)
            layout.addWidget(card)

        layout.addStretch(1)
        return page

    def _build_settings_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(12)

        title = QLabel("APPLICATION CONFIGURATION & SECURITY")
        title.setObjectName("SectionHeader")
        layout.addWidget(title)

        card = QFrame()
        card.setObjectName("PanelCard")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(16, 14, 16, 14)
        card_layout.setSpacing(10)

        public_cfg = self.controller.settings.to_public_dict()
        rows = [
            ("Application", f"{public_cfg['app_name']} v{public_cfg['version']}"),
            ("Active Theme", str(public_cfg["theme"])),
            ("Logging Level", str(public_cfg["log_level"])),
            ("Data Directory", str(public_cfg["data_dir"])),
            ("SQLite Database", str(public_cfg["db_path"])),
            ("Log File Directory", str(public_cfg["log_dir"])),
            ("AI Provider", f"{public_cfg['ai_provider']} (configured in Part 4)"),
            ("Credential Storage", "Windows Credential Manager boundary ready (no plaintext secrets stored)"),
        ]
        for key, value in rows:
            row = QHBoxLayout()
            k_lbl = QLabel(key)
            k_lbl.setStyleSheet(f"color: {PALETTE['text_secondary']}; font-weight: 600; min-width: 160px;")
            v_lbl = QLabel(value)
            v_lbl.setStyleSheet(f"color: {PALETTE['text_main']};")
            v_lbl.setWordWrap(True)
            row.addWidget(k_lbl)
            row.addWidget(v_lbl, stretch=1)
            card_layout.addLayout(row)

        layout.addWidget(card)
        layout.addStretch(1)
        return page

    def _connect_signals(self) -> None:
        events = self.controller.events

        # Navigation
        self.sidebar.section_selected.connect(self.navigate_to)
        self.header_settings_btn.clicked.connect(lambda: self.navigate_to("settings"))
        events.navigation_requested.connect(self.navigate_to)

        # User actions -> Controller
        self.dashboard_command.command_submitted.connect(self.controller.submit_command)
        self.dashboard_command.voice_requested.connect(self.controller.request_voice_input)
        self.full_command.command_submitted.connect(self.controller.submit_command)
        self.full_command.voice_requested.connect(self.controller.request_voice_input)

        # Controller events -> UI panels
        events.state_changed.connect(self._on_state_changed)
        events.conversation_updated.connect(self._on_conversation_updated)
        events.activity_recorded.connect(self._on_activity_recorded)
        events.notification_raised.connect(self._on_notification_raised)
        events.startup_completed.connect(self.refresh_from_persistence)

    def navigate_to(self, section_id: str) -> None:
        """Switch active workspace section and sync sidebar highlight."""
        idx = self._section_indices.get(section_id)
        if idx is not None:
            self.stack.setCurrentIndex(idx)
            self.sidebar.set_active_section(section_id)

    def refresh_from_persistence(self) -> None:
        """Hydrate conversation and activity panels from SQLite storage."""
        activities, conversations = self.controller.load_initial_data()
        self.dashboard_activity.load_activities(activities)
        self.full_activity.load_activities(activities)
        self.dashboard_conversation.load_messages(conversations)
        self.full_conversation.load_messages(conversations)
        self._sync_status_widgets(self.controller.state, self.controller.status_message)

    def _on_state_changed(self, state_value: str, message: str) -> None:
        state = AppState(state_value)
        self._sync_status_widgets(state, message)

    def _sync_status_widgets(self, state: AppState, message: str) -> None:
        meta = STATE_METADATA[state]
        self.header_status_badge.setText(meta.label)
        self.ai_core.update_state(state, message)
        db_ready = self.controller.db_manager.is_initialized
        self.dashboard_activity.update_system_status(meta.label, db_ready)
        self.full_activity.update_system_status(meta.label, db_ready)

    def _on_conversation_updated(self, entry: dict[str, Any]) -> None:
        self.dashboard_conversation.append_message(entry)
        self.full_conversation.append_message(entry)

    def _on_activity_recorded(self, entry: dict[str, Any]) -> None:
        self.dashboard_activity.prepend_activity(entry)
        self.full_activity.prepend_activity(entry)

    def _on_notification_raised(self, level: str, message: str) -> None:
        self.dashboard_activity.show_notification(level, message)
        self.full_activity.show_notification(level, message)

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802
        """Ensure animation timers and controller shut down cleanly when window closes."""
        self.ai_core.shutdown()
        self.controller.shutdown()
        super().closeEvent(event)
