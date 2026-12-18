"""Main Windows desktop application window for ORBIT AI (Part 2 upgraded)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtCore import QEasingCurve, QEvent, QPropertyAnimation, Qt, QTimer
from PySide6.QtGui import QCloseEvent, QIcon
from PySide6.QtWidgets import (
    QFrame,
    QGraphicsOpacityEffect,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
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
    MemoryManagerDialog,
    QuickActionsWidget,
    SettingsPageWidget,
    SidebarWidget,
    StatusPanelWidget,
    VoiceVisualizerWidget,
)
from ui.theme import PALETTE, build_stylesheet


class MainWindow(QMainWindow):
    """Primary ORBIT AI desktop window housing header, sidebar, core, quick actions, and panels."""

    def __init__(self, controller: AppController, assets_dir: Path | None = None) -> None:
        super().__init__()
        self.controller = controller
        self.assets_dir = assets_dir or (Path(__file__).resolve().parent.parent / "assets")

        self.setWindowTitle(f"{controller.settings.app_name} — {controller.settings.tagline}")
        self.setMinimumSize(1020, 660)
        self.resize(1280, 820)
        self.setStyleSheet(build_stylesheet(controller.settings.theme))

        logo_path = self.assets_dir / "icons" / "orbit_logo.svg"
        if logo_path.exists():
            self.setWindowIcon(QIcon(str(logo_path)))

        self._section_indices: dict[str, int] = {}
        self._page_transition: QPropertyAnimation | None = None

        self._health_timer = QTimer(self)
        self._health_timer.setInterval(10000)
        self._health_timer.timeout.connect(self.controller.refresh_system_health)

        self._build_ui(logo_path)
        self._connect_signals()
        self.controller.set_approval_handler(self._confirm_tool_execution)
        self._health_timer.start()

    def _build_ui(self, logo_path: Path) -> None:
        root = QWidget(self)
        root.setObjectName("RootCentral")
        self.setCentralWidget(root)

        root_layout = QVBoxLayout(root)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        root_layout.addWidget(self._build_header(logo_path))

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
            logo_label.setPixmap(QIcon(str(logo_path)).pixmap(40, 40))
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
        # 1. Dashboard page (AI Core + Conversation Preview + Command Bar + Quick Actions + Health/Activity)
        dashboard = QWidget()
        dash_layout = QGridLayout(dashboard)
        dash_layout.setContentsMargins(16, 16, 16, 16)
        dash_layout.setSpacing(14)

        core_card = QFrame()
        core_card.setObjectName("PanelCard")
        core_card_layout = QVBoxLayout(core_card)
        core_card_layout.setContentsMargins(10, 10, 10, 10)
        core_card_layout.setSpacing(8)
        self.ai_core = AICoreWidget(core_card)
        self.ai_core.set_animations_enabled(self.controller.settings.animations_enabled)
        self.voice_visualizer = VoiceVisualizerWidget(core_card)
        self.voice_visualizer.set_animations_enabled(self.controller.settings.animations_enabled)
        core_card_layout.addWidget(self.ai_core, stretch=1)
        core_card_layout.addWidget(self.voice_visualizer)

        self.dashboard_conversation = ConversationPanelWidget("CONVERSATION PREVIEW", dashboard)
        self.dashboard_command = CommandInputWidget(dashboard)
        self.dashboard_quick_actions = QuickActionsWidget(dashboard)
        self.dashboard_activity = StatusPanelWidget("ACTIVITY & SYSTEM HEALTH", dashboard)

        right_column = QWidget(dashboard)
        right_layout = QVBoxLayout(right_column)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(14)
        right_layout.addWidget(self.dashboard_quick_actions)
        right_layout.addWidget(self.dashboard_activity, stretch=1)

        dash_layout.addWidget(core_card, 0, 0)
        dash_layout.addWidget(self.dashboard_conversation, 1, 0)
        dash_layout.addWidget(self.dashboard_command, 2, 0)
        dash_layout.addWidget(right_column, 0, 1, 3, 1)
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
        self.full_activity = StatusPanelWidget("SYSTEM ACTIVITY, HEALTH & NOTIFICATIONS", activity_page)
        activity_layout.addWidget(self.full_activity)

        # 4. Integrations (Coming Soon) page
        integrations_page = self._build_integrations_page()

        # 5. Functional Settings page
        self.settings_page = SettingsPageWidget(self.controller.settings.to_public_dict(), self)

        pages = [
            ("dashboard", dashboard),
            ("conversation", convo_page),
            ("activity", activity_page),
            ("integrations", integrations_page),
            ("settings", self.settings_page),
        ]
        for section_id, widget in pages:
            idx = self.stack.addWidget(widget)
            self._section_indices[section_id] = idx

    def _build_integrations_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(14)

        title = QLabel("INTEGRATIONS — COMING SOON")
        title.setObjectName("SectionHeader")
        layout.addWidget(title)

        subtitle = QLabel(
            "ORBIT AI Part 4 provides hybrid AI reasoning, streaming responses, long-term memory, "
            "and allow-listed tool execution. Upcoming integration modules:"
        )
        subtitle.setObjectName("SecondaryText")
        subtitle.setWordWrap(True)
        layout.addWidget(subtitle)

        roadmap = [
            ("Part 5 — Windows Desktop Automation", "Approval-gated UI, app, and workflow automation."),
            ("Part 6 — Messaging Integrations", "Gmail, WhatsApp, and desktop notification connectors."),
            ("Part 7 — API Integration Hub", "Centralized external service connectors with secure credential storage."),
            ("Part 8 — Advanced Personalization", "Adaptive long-term workflows and habit memory."),
            ("Part 9 — Coding & Productivity Assistant", "Workspace-aware developer assistance."),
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

    def _connect_signals(self) -> None:
        events = self.controller.events

        # Navigation
        self.sidebar.section_selected.connect(self.navigate_to)
        self.header_settings_btn.clicked.connect(lambda: self.navigate_to("settings"))
        events.navigation_requested.connect(self.navigate_to)

        # User actions -> Controller
        for cmd_bar in (self.dashboard_command, self.full_command):
            cmd_bar.command_submitted.connect(self.controller.submit_command)
            cmd_bar.voice_requested.connect(self.controller.request_voice_input)
            cmd_bar.cancel_recording_requested.connect(self.controller.cancel_voice_input)
            cmd_bar.stop_speaking_requested.connect(self.controller.stop_speaking)
            cmd_bar.cancel_ai_requested.connect(self.controller.cancel_ai_request)
            cmd_bar.voice_mode_toggled.connect(self.controller.set_voice_mode)

        self.dashboard_conversation.clear_requested.connect(self.controller.clear_conversations)
        self.full_conversation.clear_requested.connect(self.controller.clear_conversations)
        self.dashboard_conversation.stop_speaking_requested.connect(self.controller.stop_speaking)
        self.full_conversation.stop_speaking_requested.connect(self.controller.stop_speaking)
        self.dashboard_conversation.cancel_ai_requested.connect(self.controller.cancel_ai_request)
        self.full_conversation.cancel_ai_requested.connect(self.controller.cancel_ai_request)
        self.dashboard_quick_actions.action_triggered.connect(self._on_quick_action_triggered)

        # Settings page -> Controller, VoiceController, & AIEngine
        self.settings_page.settings_changed.connect(self.controller.update_settings)
        self.settings_page.clear_history_requested.connect(self.controller.clear_conversations)
        self.settings_page.open_data_folder_requested.connect(
            lambda: self.controller.quick_actions.open_file_explorer(self.controller.settings.data_dir)
        )
        self.settings_page.test_voice_requested.connect(self.controller.voice_controller.test_voice)
        self.settings_page.test_microphone_requested.connect(self.controller.voice_controller.test_microphone)
        self.settings_page.refresh_devices_requested.connect(self._refresh_voice_hardware_lists)
        self.settings_page.download_model_requested.connect(
            self.controller.voice_controller.download_offline_model
        )
        self.settings_page.save_api_key_requested.connect(self._on_save_api_key)
        self.settings_page.clear_api_key_requested.connect(self._on_clear_api_key)
        self.settings_page.test_ai_connection_requested.connect(self._on_test_ai_connection)
        self.settings_page.manage_memories_requested.connect(self._open_memory_manager)

        # Controller, Voice, & AI events -> UI panels
        events.state_changed.connect(self._on_state_changed)
        events.conversation_updated.connect(self._on_conversation_updated)
        events.conversation_cleared.connect(self._on_conversation_cleared)
        events.ai_stream_started.connect(self._on_ai_stream_started)
        events.ai_stream_chunk.connect(self._on_ai_stream_chunk)
        events.ai_stream_finished.connect(self._on_ai_stream_finished)
        events.ai_stream_cancelled.connect(self._on_ai_stream_cancelled)
        events.activity_recorded.connect(self._on_activity_recorded)
        events.notification_raised.connect(self._on_notification_raised)
        events.settings_updated.connect(self._on_settings_updated)
        events.system_health_updated.connect(self._on_system_health_updated)
        events.voice_status_changed.connect(self._on_voice_status_changed)
        events.voice_level_updated.connect(self.voice_visualizer.set_audio_level)
        events.voice_mode_changed.connect(self._on_voice_mode_changed)
        events.voice_text_ready.connect(self._on_voice_text_ready)
        events.startup_completed.connect(self.refresh_from_persistence)

        vc = self.controller.voice_controller
        vc.mic_test_finished.connect(self.settings_page.set_mic_test_result)
        vc.model_download_progress.connect(self.settings_page.set_model_download_progress)
        vc.model_download_finished.connect(self.settings_page.set_model_download_result)
        self.controller.ai_engine.connection_tested.connect(self._on_ai_connection_tested)

    def _on_quick_action_triggered(self, action_id: str) -> None:
        result = self.controller.execute_quick_action(action_id)
        if action_id == "system_info" and result.success and result.detail:
            QMessageBox.information(self, "ORBIT AI — System Information", result.detail)

    def navigate_to(self, section_id: str) -> None:
        """Switch active workspace section with optional smooth fade transition."""
        idx = self._section_indices.get(section_id)
        if idx is None:
            return
        previous_idx = self.stack.currentIndex()
        self.stack.setCurrentIndex(idx)
        self.sidebar.set_active_section(section_id)

        if idx != previous_idx and self.controller.settings.animations_enabled and self.isVisible():
            target = self.stack.currentWidget()
            if target is not None:
                if self._page_transition is not None:
                    self._page_transition.stop()
                effect = QGraphicsOpacityEffect(target)
                target.setGraphicsEffect(effect)
                anim = QPropertyAnimation(effect, b"opacity", self)
                anim.setDuration(170)
                anim.setStartValue(0.35)
                anim.setEndValue(1.0)
                anim.setEasingCurve(QEasingCurve.Type.OutCubic)
                anim.finished.connect(lambda w=target: w.setGraphicsEffect(None))
                self._page_transition = anim
                anim.start()

    def refresh_from_persistence(self) -> None:
        """Hydrate conversation, activity, voice devices, and settings panels from SQLite."""
        activities, conversations = self.controller.load_initial_data()
        self.dashboard_activity.load_activities(activities)
        self.full_activity.load_activities(activities)
        self.dashboard_conversation.load_messages(conversations)
        self.full_conversation.load_messages(conversations)
        self._refresh_voice_hardware_lists()
        self.settings_page.set_api_key_status(self.controller.get_ai_api_key_status("gemini"), provider="gemini")
        self.settings_page.set_api_key_status(self.controller.get_ai_api_key_status("openai"), provider="openai")
        self._on_settings_updated(self.controller.settings.to_public_dict())
        self._sync_status_widgets(self.controller.state, self.controller.status_message)

    def _confirm_tool_execution(self, tool_name: str, arguments: dict[str, Any]) -> bool:
        """Prompt user before executing an approval-gated tool requested by AI."""
        args_summary = ", ".join(f"{k}={v!r}" for k, v in arguments.items()) if arguments else "none"
        reply = QMessageBox.question(
            self,
            "ORBIT AI — Tool Permission Request",
            f"ORBIT AI requests permission to run:\n\nTool: {tool_name}\nArguments: {args_summary}\n\nAllow this action?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return reply == QMessageBox.StandardButton.Yes

    def _on_save_api_key(self, provider: str, raw_key: str) -> None:
        try:
            self.controller.save_ai_api_key(raw_key, provider=provider)
            self.settings_page.set_api_key_status(
                self.controller.get_ai_api_key_status(provider),
                provider=provider,
            )
        except Exception as exc:
            QMessageBox.warning(self, "Credential Error", f"Could not store API key securely:\n{exc}")

    def _on_clear_api_key(self, provider: str) -> None:
        self.controller.clear_ai_api_key(provider=provider)
        self.settings_page.set_api_key_status(
            self.controller.get_ai_api_key_status(provider),
            provider=provider,
        )

    def _on_test_ai_connection(self) -> None:
        self.controller.test_ai_connection_async()

    def _on_ai_connection_tested(self, ok: bool, message: str, models: list[str]) -> None:
        if ok and models and any("gemini" in m.lower() for m in models):
            self.settings_page.populate_gemini_models(
                models,
                self.controller.settings.ai_provider.gemini_model,
            )
        self.settings_page.set_ai_connection_result(ok, message)

    def _open_memory_manager(self) -> None:
        dialog = MemoryManagerDialog(self.controller, self)
        dialog.exec()

    def _refresh_voice_hardware_lists(self) -> None:
        vc = self.controller.voice_controller
        self.settings_page.populate_audio_devices(
            vc.list_microphones(),
            self.controller.settings.microphone_device_id,
        )
        self.settings_page.populate_voices(
            vc.list_voices(),
            self.controller.settings.voice_name,
        )
        self.settings_page.set_offline_model_status(vc.is_offline_model_available())

    def _on_state_changed(self, state_value: str, message: str) -> None:
        state = AppState(state_value)
        self._sync_status_widgets(state, message)

    def _sync_status_widgets(self, state: AppState, message: str) -> None:
        meta = STATE_METADATA[state]
        self.header_status_badge.setText(meta.label)
        self.ai_core.update_state(state, message)

        if state == AppState.LISTENING:
            banner_phase = "listening"
        elif state == AppState.THINKING:
            banner_phase = "processing"
        elif state == AppState.EXECUTING and self.controller.voice_controller.is_speaking:
            banner_phase = "speaking"
        else:
            banner_phase = "idle"
        self.dashboard_conversation.set_activity_banner(banner_phase, message)
        self.full_conversation.set_activity_banner(banner_phase, message)
        ai_busy = self.controller.ai_engine.is_busy or state == AppState.THINKING
        self.dashboard_command.set_ai_busy(ai_busy)
        self.full_command.set_ai_busy(ai_busy)

        db_ready = self.controller.db_manager.is_initialized
        self.dashboard_activity.update_system_status(meta.label, db_ready)
        self.full_activity.update_system_status(meta.label, db_ready)

    def _on_voice_status_changed(self, phase: str, detail: str) -> None:
        self.voice_visualizer.set_voice_phase(phase, detail)
        voice_enabled = self.controller.settings.voice_input_enabled
        voice_mode = self.controller.voice_controller.voice_mode_enabled
        self.dashboard_command.set_voice_phase(phase, voice_enabled, voice_mode)
        self.full_command.set_voice_phase(phase, voice_enabled, voice_mode)

    def _on_voice_mode_changed(self, enabled: bool) -> None:
        phase = "listening" if self.controller.voice_controller.is_listening else "idle"
        voice_enabled = self.controller.settings.voice_input_enabled
        self.dashboard_command.set_voice_phase(phase, voice_enabled, enabled)
        self.full_command.set_voice_phase(phase, voice_enabled, enabled)

    def _on_voice_text_ready(self, text: str) -> None:
        target = (
            self.full_command
            if self.stack.currentIndex() == self._section_indices.get("conversation")
            else self.dashboard_command
        )
        target.set_recognized_text(text)

    def _on_conversation_updated(self, entry: dict[str, Any]) -> None:
        self.dashboard_conversation.append_message(entry)
        self.full_conversation.append_message(entry)

    def _on_ai_stream_started(self, entry: dict[str, Any]) -> None:
        self.dashboard_conversation.start_streaming_message(entry)
        self.full_conversation.start_streaming_message(entry)

    def _on_ai_stream_chunk(self, stream_id: str, delta: str) -> None:
        self.dashboard_conversation.append_stream_chunk(stream_id, delta)
        self.full_conversation.append_stream_chunk(stream_id, delta)

    def _on_ai_stream_finished(self, stream_id: str, full_text: str) -> None:
        self.dashboard_conversation.finalize_streaming_message(stream_id, full_text)
        self.full_conversation.finalize_streaming_message(stream_id, full_text)

    def _on_ai_stream_cancelled(self, stream_id: str, final_text: str) -> None:
        self.dashboard_conversation.finalize_streaming_message(stream_id, final_text)
        self.full_conversation.finalize_streaming_message(stream_id, final_text)

    def _on_conversation_cleared(self) -> None:
        self.dashboard_conversation.clear_messages()
        self.full_conversation.clear_messages()

    def _on_activity_recorded(self, entry: dict[str, Any]) -> None:
        self.dashboard_activity.prepend_activity(entry)
        self.full_activity.prepend_activity(entry)

    def _on_notification_raised(self, level: str, message: str) -> None:
        self.dashboard_activity.show_notification(level, message)
        self.full_activity.show_notification(level, message)

    def _on_settings_updated(self, public_settings: dict[str, Any]) -> None:
        theme = str(public_settings.get("theme", "dark_orbital"))
        self.setStyleSheet(build_stylesheet(theme))
        animations_enabled = bool(public_settings.get("animations_enabled", True))
        self.ai_core.set_animations_enabled(animations_enabled)
        self.voice_visualizer.set_animations_enabled(animations_enabled)
        self.settings_page.sync_from_settings(public_settings)

        voice_enabled = bool(public_settings.get("voice_input_enabled", True))
        voice_mode = self.controller.voice_controller.voice_mode_enabled
        phase = "listening" if self.controller.voice_controller.is_listening else "idle"
        self.dashboard_command.set_voice_phase(phase, voice_enabled, voice_mode)
        self.full_command.set_voice_phase(phase, voice_enabled, voice_mode)

    def _on_system_health_updated(self, health: dict[str, Any]) -> None:
        self.dashboard_activity.update_system_health(health)
        self.full_activity.update_system_health(health)

    def changeEvent(self, event: QEvent) -> None:  # noqa: N802
        """Pause background animations and telemetry polling while window is minimized."""
        if event.type() == QEvent.Type.WindowStateChange:
            minimized = bool(self.windowState() & Qt.WindowState.WindowMinimized)
            self.ai_core.set_paused(minimized)
            if minimized:
                self._health_timer.stop()
            else:
                self._health_timer.start()
        super().changeEvent(event)

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802
        """Ensure animation timers, voice workers, and controller shut down cleanly."""
        self._health_timer.stop()
        if self._page_transition is not None:
            self._page_transition.stop()
        self.ai_core.shutdown()
        self.voice_visualizer.shutdown()
        self.controller.shutdown()
        super().closeEvent(event)
