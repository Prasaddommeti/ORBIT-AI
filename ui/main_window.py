"""Main Windows desktop application window for ORBIT AI (Part 2 upgraded)."""

from __future__ import annotations

import os
import sys
import threading
from pathlib import Path
from typing import Any

from PySide6.QtCore import QEasingCurve, QEvent, QPropertyAnimation, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QAction, QCloseEvent, QIcon, QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QFrame,
    QGraphicsOpacityEffect,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QStackedWidget,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from core.app_controller import AppController
from core.state import STATE_METADATA, AppState
from services.security_service import activate_window_hwnd
from services.update_service import (
    UpdateCheckResult,
    check_for_updates,
    check_manifest_for_updates,
    download_and_verify_installer,
    find_verified_staged_update,
    launch_updater_handoff,
    make_remind_later_timestamp,
    should_notify_update,
    stage_installer_update_script,
)
from ui.components import (
    AboutPageWidget,
    AICoreWidget,
    CommandInputWidget,
    ConversationPanelWidget,
    ExecutionOverlayBar,
    FloatingAgentHUD,
    MemoryManagerDialog,
    OnboardingWizardDialog,
    QuickActionsWidget,
    SettingsPageWidget,
    SidebarWidget,
    StatusPanelWidget,
    UpdateAvailableDialog,
    VoiceVisualizerWidget,
)
from ui.theme import PALETTE, build_stylesheet


class _UpdateCheckThread(QThread):
    finished_check = Signal(object)

    def __init__(
        self,
        current_version: str,
        manifest_url: str = "",
        allowed_hosts: frozenset[str] | None = None,
    ) -> None:
        super().__init__()
        self._current_version = current_version
        self._manifest_url = manifest_url.strip()
        self._allowed_hosts = allowed_hosts

    def run(self) -> None:
        if self._manifest_url:
            res = check_manifest_for_updates(
                self._current_version,
                self._manifest_url,
                allowed_hosts=self._allowed_hosts,
            )
        else:
            res = check_for_updates(self._current_version)
        self.finished_check.emit(res)


class _UpdateDownloadThread(QThread):
    progress = Signal(int)
    finished_download = Signal(bool, object, str)

    def __init__(
        self,
        result: UpdateCheckResult,
        dest_dir: Path,
        allowed_hosts: frozenset[str] | None = None,
    ) -> None:
        super().__init__()
        self._result = result
        self._dest_dir = dest_dir
        self._allowed_hosts = allowed_hosts
        self._cancel_event = threading.Event()

    def requestInterruption(self) -> None:  # noqa: N802
        self._cancel_event.set()
        super().requestInterruption()

    def run(self) -> None:
        ok, path, msg = download_and_verify_installer(
            self._result,
            self._dest_dir,
            progress_cb=self.progress.emit,
            cancel_event=self._cancel_event,
            allowed_hosts=self._allowed_hosts,
        )
        self.finished_download.emit(ok, path, msg)


class MainWindow(QMainWindow):
    """Primary ORBIT AI desktop window housing header, sidebar, core, quick actions, and panels."""

    def __init__(self, controller: AppController, assets_dir: Path | None = None) -> None:
        super().__init__()
        self.controller = controller
        base_dir = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
        self.assets_dir = assets_dir or (base_dir / "assets")

        self.setWindowTitle(f"{controller.settings.app_name} — {controller.settings.tagline}")
        self.setMinimumSize(1020, 660)
        self.resize(1280, 820)
        self.setStyleSheet(build_stylesheet(controller.settings.theme))

        logo_path = self.assets_dir / "icons" / "orbit_logo.ico"
        if not logo_path.exists():
            logo_path = self.assets_dir / "icons" / "orbit_logo_icon.png"
        if not logo_path.exists():
            logo_path = self.assets_dir / "icons" / "orbit_logo.svg"
        if logo_path.exists():
            self.setWindowIcon(QIcon(str(logo_path)))
        self.logo_path = logo_path

        self._section_indices: dict[str, int] = {}
        self._page_transition: QPropertyAnimation | None = None
        self._force_quit = False
        self._tray_icon: QSystemTrayIcon | None = None
        self._tray_wake_action: QAction | None = None

        self._health_timer = QTimer(self)
        self._health_timer.setInterval(10000)
        self._health_timer.timeout.connect(self.controller.refresh_system_health)

        self._auto_update_timer = QTimer(self)
        self._auto_update_timer.setInterval(6 * 60 * 60 * 1000)
        self._auto_update_timer.timeout.connect(self._maybe_run_auto_update_check)
        self._startup_update_timer = QTimer(self)
        self._startup_update_timer.setSingleShot(True)
        self._startup_update_timer.setInterval(6000)
        self._startup_update_timer.timeout.connect(self._maybe_run_auto_update_check)
        self._is_auto_update_check = False
        self._staged_update_path: Path | None = None
        self._is_bg_update_download = False

        self._build_ui(logo_path)
        self._setup_tray(logo_path)
        self._connect_signals()
        self.controller.set_approval_handler(self._confirm_tool_execution)
        self._stop_speaking_shortcut = QShortcut(
            QKeySequence(self.controller.settings.stop_speaking_shortcut or "Ctrl+Shift+X"),
            self,
        )
        self._stop_speaking_shortcut.activated.connect(self.controller.stop_voice_and_ai)
        self._health_timer.start()
        self._auto_update_timer.start()
        self._startup_update_timer.start()

    def _build_ui(self, logo_path: Path) -> None:
        root = QWidget(self)
        root.setObjectName("RootCentral")
        self.setCentralWidget(root)

        root_layout = QVBoxLayout(root)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        root_layout.addWidget(self._build_header(logo_path))

        # Non-intrusive Chrome-like automatic update banner (hidden until update available)
        self.update_banner = self._build_update_banner()
        self.update_banner.setVisible(False)
        root_layout.addWidget(self.update_banner)

        self.execution_overlay = ExecutionOverlayBar(self)
        self.floating_hud = FloatingAgentHUD()
        self._hud_enabled = False
        root_layout.addWidget(self.execution_overlay)

        body_layout = QHBoxLayout()
        body_layout.setContentsMargins(0, 0, 0, 0)
        body_layout.setSpacing(0)

        self.sidebar = SidebarWidget(self, assets_dir=self.assets_dir)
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
        logo_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        logo_label.setStyleSheet("background: transparent; border: none;")
        header_logo_path = self.assets_dir / "images" / "orbit_logo_transparent_sm.png"
        if not header_logo_path.exists():
            header_logo_path = self.assets_dir / "images" / "orbit_logo_transparent.png"
        if not header_logo_path.exists():
            header_logo_path = self.assets_dir / "images" / "orbit_logo_wordmark.png"
        if not header_logo_path.exists():
            header_logo_path = logo_path
        if header_logo_path.exists():
            pm = QPixmap(str(header_logo_path))
            if not pm.isNull():
                logo_label.setPixmap(
                    pm.scaledToHeight(48, Qt.TransformationMode.SmoothTransformation)
                )
            else:
                logo_label.setText(self.controller.settings.app_name)
                logo_label.setObjectName("AppTitle")
        else:
            logo_label.setText(self.controller.settings.app_name)
            logo_label.setObjectName("AppTitle")
        layout.addWidget(logo_label)

        layout.addStretch(1)

        self.header_status_badge = QLabel("INITIALIZING")
        self.header_status_badge.setObjectName("StatusBadge")
        self.header_status_badge.setFixedHeight(28)
        self.header_status_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.header_status_badge)

        self.header_tray_btn = QPushButton("Hide to Tray")
        self.header_tray_btn.setObjectName("SecondaryIconButton")
        self.header_tray_btn.setToolTip("Hide ORBIT AI to system tray while Wake Word keeps listening")
        layout.addWidget(self.header_tray_btn)

        self.header_settings_btn = QPushButton("Settings")
        self.header_settings_btn.setObjectName("SecondaryIconButton")
        self.header_settings_btn.setToolTip("Open ORBIT AI Settings")
        layout.addWidget(self.header_settings_btn)

        return header

    def _build_update_banner(self) -> QFrame:
        banner = QFrame(self)
        banner.setObjectName("UpdateBanner")
        banner.setStyleSheet(
            "QFrame#UpdateBanner { background-color: #16111f; border-bottom: 1px solid #81349A; }"
        )
        b_layout = QHBoxLayout(banner)
        b_layout.setContentsMargins(18, 6, 18, 6)
        b_layout.setSpacing(10)

        self.update_banner_label = QLabel("")
        self.update_banner_label.setStyleSheet("color: #DFB148; font-size: 12px; font-weight: 600;")
        b_layout.addWidget(self.update_banner_label, stretch=1)

        self.update_now_btn = QPushButton("Update Now")
        self.update_now_btn.setObjectName("PrimaryButton")
        self.update_now_btn.clicked.connect(self._on_banner_update_now)
        b_layout.addWidget(self.update_now_btn)

        self.update_remind_btn = QPushButton("Remind Me Later")
        self.update_remind_btn.setObjectName("SecondaryIconButton")
        self.update_remind_btn.clicked.connect(self._on_banner_remind_later)
        b_layout.addWidget(self.update_remind_btn)

        self.update_banner_close_btn = QPushButton("×")
        self.update_banner_close_btn.setObjectName("SecondaryIconButton")
        self.update_banner_close_btn.setFixedWidth(28)
        self.update_banner_close_btn.setToolTip("Dismiss banner")
        self.update_banner_close_btn.clicked.connect(lambda: self.update_banner.setVisible(False))
        b_layout.addWidget(self.update_banner_close_btn)

        return banner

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

        # 6. Dedicated About page with official ORBIT AI logo & brand identity
        self.about_page = AboutPageWidget(self.assets_dir, self)

        pages = [
            ("dashboard", dashboard),
            ("conversation", convo_page),
            ("activity", activity_page),
            ("integrations", integrations_page),
            ("settings", self.settings_page),
            ("about", self.about_page),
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

        # Navigation & Foreground Activation
        self.sidebar.section_selected.connect(self.navigate_to)
        self.header_tray_btn.clicked.connect(self.hide_to_tray)
        self.header_settings_btn.clicked.connect(lambda: self.navigate_to("settings"))
        events.navigation_requested.connect(self.navigate_to)
        events.window_activate_requested.connect(self.bring_to_foreground)

        # User actions -> Controller
        for cmd_bar in (self.dashboard_command, self.full_command):
            cmd_bar.command_submitted.connect(self.controller.submit_command)
            cmd_bar.start_talking_requested.connect(self.controller.start_talking)
            cmd_bar.stop_requested.connect(self.controller.stop_voice_and_ai)

        self.dashboard_conversation.clear_requested.connect(self.controller.clear_conversations)
        self.full_conversation.clear_requested.connect(self.controller.clear_conversations)
        self.dashboard_conversation.new_conversation_requested.connect(self.controller.start_new_conversation)
        self.full_conversation.new_conversation_requested.connect(self.controller.start_new_conversation)
        self.dashboard_quick_actions.action_triggered.connect(self._on_quick_action_triggered)

        # Settings page -> Controller, VoiceController, & AIEngine
        self.settings_page.settings_changed.connect(self.controller.update_settings)
        self.settings_page.clear_history_requested.connect(self.controller.clear_conversations)
        self.settings_page.open_data_folder_requested.connect(
            lambda: self.controller.quick_actions.open_file_explorer(self.controller.settings.data_dir)
        )
        self.settings_page.test_voice_requested.connect(self.controller.voice_controller.test_voice)
        self.settings_page.preview_voice_requested.connect(self.controller.voice_controller.preview_voice)
        self.settings_page.test_microphone_requested.connect(self.controller.voice_controller.test_microphone)
        self.settings_page.voice_diagnostics_requested.connect(self._show_voice_diagnostics)
        self.settings_page.refresh_devices_requested.connect(self._refresh_voice_hardware_lists)
        self.settings_page.download_model_requested.connect(
            self.controller.voice_controller.download_offline_model
        )
        self.settings_page.save_api_key_requested.connect(self._on_save_api_key)
        self.settings_page.clear_api_key_requested.connect(self._on_clear_api_key)
        self.settings_page.test_ai_connection_requested.connect(self._on_test_ai_connection)
        self.settings_page.manage_memories_requested.connect(self._open_memory_manager)
        self.settings_page.revoke_permissions_requested.connect(self.controller.revoke_trusted_permissions)
        self.settings_page.reopen_onboarding_requested.connect(self.open_onboarding_wizard)
        self.settings_page.restore_defaults_requested.connect(self.controller.restore_default_settings)
        self.settings_page.check_updates_requested.connect(self._on_check_updates_requested)
        self.settings_page.download_update_requested.connect(self._on_download_update_requested)
        self.about_page.check_updates_requested.connect(self._on_check_updates_requested)
        self.settings_page.open_about_requested.connect(lambda: self.navigate_to("about"))
        self._update_check_thread: _UpdateCheckThread | None = None
        self._update_download_thread: _UpdateDownloadThread | None = None
        self._pending_update_result: UpdateCheckResult | None = None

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
        events.wake_word_mode_changed.connect(self._on_wake_word_mode_changed)
        events.voice_text_ready.connect(self._on_voice_text_ready)
        events.voice_partial_text_ready.connect(self._on_voice_partial_text_ready)
        events.agent_status_changed.connect(self._on_agent_status_changed)
        events.startup_completed.connect(self.refresh_from_persistence)

        self.execution_overlay.stop_requested.connect(self.controller.stop_agent)
        self.execution_overlay.take_control_requested.connect(self.controller.pause_agent_for_user)
        self.execution_overlay.resume_requested.connect(self.controller.resume_agent)
        self.execution_overlay.redirect_requested.connect(self.controller.redirect_agent)
        self.execution_overlay.hud_toggle_requested.connect(self._on_hud_toggle_requested)

        self.floating_hud.stop_requested.connect(self.controller.stop_agent)
        self.floating_hud.take_control_requested.connect(self.controller.pause_agent_for_user)
        self.floating_hud.restore_main_requested.connect(self.bring_to_foreground)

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

    def _confirm_tool_execution(self, tool_name: str, arguments: dict[str, Any]) -> bool | str:
        """Prompt user before executing an approval-gated tool, offering Session scopes for low-risk categories."""
        if tool_name == "send_email":
            recipient = str(arguments.get("recipient", "")).strip() or "(unspecified)"
            subject = str(arguments.get("subject", "")).strip() or "(no subject)"
            preview = str(arguments.get("body_preview", "")).strip()
            msg = (
                "ORBIT AI wants to SEND this email:\n\n"
                f"Recipient: {recipient}\n"
                f"Subject: {subject}\n"
            )
            if preview:
                msg += f"Preview: {preview[:160]}\n"
            msg += "\nConfirm sending this email? Click No to leave the draft unsent."
            reply = QMessageBox.question(
                self,
                "ORBIT AI — Confirm Send Email",
                msg,
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            return reply == QMessageBox.StandardButton.Yes

        decision = self.controller.tool_registry.evaluate_permission(tool_name, arguments=arguments)
        args_summary = ", ".join(f"{k}={v!r}" for k, v in arguments.items()) if arguments else "none"
        if getattr(decision, "restricted", False):
            reply = QMessageBox.question(
                self,
                "ORBIT AI — Confirm Sensitive Action",
                f"ORBIT AI requests explicit confirmation for a restricted action:\n\n"
                f"Tool: {tool_name}\nArguments: {args_summary}\n\nConfirm this action?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            return reply == QMessageBox.StandardButton.Yes

        from services.permission_service import PERMISSION_CATEGORY_LABELS

        cat_key = getattr(decision, "category", "") or ""
        cat_label = PERMISSION_CATEGORY_LABELS.get(cat_key, cat_key or "Desktop Action")
        box = QMessageBox(self)
        box.setWindowTitle("ORBIT AI — Desktop Permission Request")
        box.setIcon(QMessageBox.Icon.Question)
        box.setText(f"ORBIT AI requests permission for: {cat_label}")
        box.setInformativeText(f"Tool: {tool_name}\nArguments: {args_summary}")

        btn_once = box.addButton("Allow Once", QMessageBox.ButtonRole.AcceptRole)
        btn_cat = box.addButton("Allow Category (Session)", QMessageBox.ButtonRole.ActionRole)
        btn_all = box.addButton("Allow Desktop Control (Session)", QMessageBox.ButtonRole.ActionRole)
        btn_deny = box.addButton("Deny", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(btn_once)
        box.exec()
        clicked = box.clickedButton()
        if clicked is btn_all:
            return "allow_session_desktop"
        if clicked is btn_cat:
            return "allow_session_category"
        if clicked is btn_once:
            return "allow_once"
        if clicked is btn_deny:
            return False
        return False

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

    def open_onboarding_wizard(self) -> None:
        """Show the beginner-friendly first-launch welcome and Gemini setup wizard."""
        dialog = OnboardingWizardDialog(assets_dir=self.assets_dir, controller=self.controller, parent=self)
        dialog.exec()
        self.settings_page.set_api_key_status(self.controller.get_ai_api_key_status("gemini"), provider="gemini")
        self.settings_page.sync_from_settings(self.controller.settings.to_public_dict())

    def has_system_tray(self) -> bool:
        return self._tray_icon is not None and self._tray_icon.isVisible()

    def _show_voice_diagnostics(self) -> None:
        report = self.controller.voice_controller.format_voice_diagnostics()
        QMessageBox.information(self, "ORBIT AI — Voice Diagnostics", report)

    def _maybe_run_auto_update_check(self) -> None:
        if getattr(self.controller, "_shutting_down", False):
            return
        if not bool(getattr(self.controller.settings, "auto_check_updates", True)):
            return
        if bool(getattr(self.controller.settings, "offline_mode_only", False)):
            return
        if self._update_check_thread is not None and self._update_check_thread.isRunning():
            return
        self._is_auto_update_check = True
        self._start_update_check_thread()

    def _on_check_updates_requested(self) -> None:
        if self._update_check_thread is not None and self._update_check_thread.isRunning():
            return
        self._is_auto_update_check = False
        self._start_update_check_thread()

    def _parse_allowed_update_hosts(self) -> frozenset[str] | None:
        raw = str(getattr(self.controller.settings, "update_allowed_hosts", "") or "").strip()
        if not raw:
            return None
        hosts = frozenset(h.strip().lower() for h in raw.split(",") if h.strip())
        return hosts or None

    def _effective_update_allowed_hosts(self) -> frozenset[str] | None:
        from urllib.parse import urlparse

        explicit = self._parse_allowed_update_hosts()
        if explicit is not None:
            return explicit
        manifest_url = str(getattr(self.controller.settings, "update_manifest_url", "") or "").strip()
        if manifest_url:
            m_host = (urlparse(manifest_url).hostname or "").lower()
            if m_host:
                return frozenset({m_host})
        return None

    def _start_update_check_thread(self) -> None:
        manifest_url = str(getattr(self.controller.settings, "update_manifest_url", "") or "").strip()
        thread = _UpdateCheckThread(
            self.controller.settings.version,
            manifest_url=manifest_url,
            allowed_hosts=self._parse_allowed_update_hosts(),
        )
        self._update_check_thread = thread
        thread.finished_check.connect(self._on_update_check_finished)
        thread.start()

    def _notify_native_update(self, result: UpdateCheckResult, *, ready: bool = False) -> None:
        """Show a native Windows system tray notification when a new update is discovered or staged."""
        if self._tray_icon is not None and self._tray_icon.isVisible():
            title = (
                f"{self.controller.settings.app_name} Update Ready"
                if ready
                else f"{self.controller.settings.app_name} Update Available"
            )
            body = (
                f"v{result.latest_version} is downloaded and SHA-256 verified. Click Update Now to install & restart."
                if ready
                else f"Version v{result.latest_version} is available (installed v{result.current_version})."
            )
            self._tray_icon.showMessage(
                title,
                body,
                QSystemTrayIcon.MessageIcon.Information,
                6000,
            )

    def _show_update_banner(self, message: str, *, allow_update_now: bool = True) -> None:
        self.update_banner_label.setText(message)
        self.update_now_btn.setEnabled(allow_update_now)
        self.update_banner.setVisible(True)

    def _on_update_check_finished(self, result: UpdateCheckResult) -> None:
        is_auto = self._is_auto_update_check
        self._is_auto_update_check = False
        self._pending_update_result = result if result.update_available else None
        self.settings_page.set_update_check_result(result)
        if not is_auto:
            return
        # Never interrupt the user on offline/network errors during background checks
        if not result.ok:
            return
        if not should_notify_update(
            result,
            skipped_version=getattr(self.controller.settings, "update_skipped_version", ""),
            remind_after=getattr(self.controller.settings, "update_remind_after", ""),
        ):
            return

        dest = self.controller.settings.data_dir / "updates"
        staged = find_verified_staged_update(result, dest)
        if staged is not None:
            self._staged_update_path = staged
            self._show_update_banner(
                f"ORBIT AI v{result.latest_version} is verified and ready — click Update Now to install & restart."
            )
            self._notify_native_update(result, ready=True)
            return

        self._show_update_banner(
            f"ORBIT AI v{result.latest_version} is available (installed v{result.current_version})."
        )
        self._notify_native_update(result, ready=False)

        # Chrome-like background download (NEVER installs without explicit user approval!)
        can_bg_dl = (
            bool(getattr(self.controller.settings, "auto_download_updates", True))
            and not bool(getattr(self.controller.settings, "offline_mode_only", False))
            and bool(result.asset_url)
            and len((result.expected_sha256 or "").strip()) == 64
        )
        if can_bg_dl and not (self._update_download_thread is not None and self._update_download_thread.isRunning()):
            self._start_update_download(result, background=True)

    def _on_banner_remind_later(self) -> None:
        self.update_banner.setVisible(False)
        self.controller.update_settings({"update_remind_after": make_remind_later_timestamp(24)})

    def _on_banner_update_now(self) -> None:
        result = self._pending_update_result
        if result is None or not result.update_available:
            return
        dest = self.controller.settings.data_dir / "updates"
        staged = self._staged_update_path or find_verified_staged_update(result, dest)
        if staged is not None and find_verified_staged_update(result, dest) is not None:
            self._staged_update_path = staged
            self._prompt_install_verified_update(staged, result)
            return
        self._show_update_available_dialog(result)

    def _show_update_available_dialog(self, result: UpdateCheckResult) -> None:
        dlg = UpdateAvailableDialog(
            result=result,
            theme=getattr(self.controller.settings, "theme", "orbit_obsidian"),
            parent=self,
        )
        dlg.exec()
        if dlg.user_action == UpdateAvailableDialog.ACTION_DOWNLOAD:
            self._pending_update_result = result
            self._on_download_update_requested()
        elif dlg.user_action == UpdateAvailableDialog.ACTION_REMIND_LATER:
            self._on_banner_remind_later()
        elif dlg.user_action == UpdateAvailableDialog.ACTION_SKIP:
            self.update_banner.setVisible(False)
            self.controller.update_settings({"update_skipped_version": result.latest_version})

    def _on_download_update_requested(self) -> None:
        result = self._pending_update_result
        if result is None or not result.update_available:
            return
        dest = self.controller.settings.data_dir / "updates"
        staged = find_verified_staged_update(result, dest)
        if staged is not None:
            self._staged_update_path = staged
            self._prompt_install_verified_update(staged, result)
            return
        reply = QMessageBox.question(
            self,
            "Download ORBIT AI Update",
            f"Download ORBIT AI v{result.latest_version} "
            f"({result.asset_name}) and verify its SHA-256 checksum?\n\n"
            "Your API keys, conversations, settings, and databases will be preserved.\n"
            "Nothing will be installed automatically without your approval.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        self._start_update_download(result, background=False)

    def _start_update_download(self, result: UpdateCheckResult, *, background: bool = False) -> None:
        dest = self.controller.settings.data_dir / "updates"
        self._is_bg_update_download = background
        thread = _UpdateDownloadThread(
            result,
            dest,
            allowed_hosts=self._effective_update_allowed_hosts(),
        )
        self._update_download_thread = thread
        thread.progress.connect(self._on_update_download_progress)
        thread.finished_download.connect(self._on_update_download_finished)
        if background:
            self._show_update_banner(
                f"Downloading ORBIT AI v{result.latest_version} in background... 0%",
                allow_update_now=False,
            )
        thread.start()

    def _on_update_download_progress(self, pct: int) -> None:
        self.settings_page.set_update_download_progress(pct)
        if self._pending_update_result is not None and self.update_banner.isVisible():
            self.update_banner_label.setText(
                f"Downloading ORBIT AI v{self._pending_update_result.latest_version} in background... {int(pct)}%"
            )

    def _on_update_download_finished(self, ok: bool, path: object, message: str) -> None:
        was_bg = self._is_bg_update_download
        self._is_bg_update_download = False
        self.settings_page.set_update_download_finished(ok, message)
        result = self._pending_update_result
        if ok and path is not None:
            installer_path = Path(str(path))
            self._staged_update_path = installer_path
            if result is not None:
                self._show_update_banner(
                    f"ORBIT AI v{result.latest_version} is verified and ready — click Update Now to install & restart.",
                    allow_update_now=True,
                )
            if was_bg:
                # NEVER silently install after background download — notify and wait for explicit approval!
                if result is not None:
                    self._notify_native_update(result, ready=True)
                return
            self._prompt_install_verified_update(installer_path, result)
            return

        # Graceful non-interrupting failure handling for interrupted/corrupt downloads
        self._staged_update_path = None
        if was_bg and result is not None:
            self._show_update_banner(
                f"Background download for v{result.latest_version} did not complete. Click Update Now to retry.",
                allow_update_now=True,
            )

    def _prompt_install_verified_update(
        self,
        installer_path: Path,
        result: UpdateCheckResult | None,
    ) -> None:
        if result is not None and find_verified_staged_update(result, installer_path.parent) is None:
            self._staged_update_path = None
            QMessageBox.warning(
                self,
                "Update Verification Failed",
                "The downloaded update package failed size or SHA-256 verification and will not be installed.",
            )
            return

        launch_reply = QMessageBox.question(
            self,
            "Update Verified — Install & Restart Now?",
            f"Update package verified (exact size + SHA-256):\n{installer_path}\n\n"
            "ORBIT AI will create a backup, safely close, install with rollback protection, and restart.\n"
            "Your API keys, SQLite database, settings, and conversations will be preserved.\n\n"
            "Install and restart now?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if launch_reply == QMessageBox.StandardButton.Yes and installer_path.is_file() and sys.platform == "win32":
            try:
                if getattr(sys, "frozen", False) and result is not None:
                    install_dir = Path(sys.executable).resolve().parent
                    backup_dir = self.controller.settings.data_dir / "updates" / "backup"
                    log_file = self.controller.settings.log_dir / "update.log"
                    script = stage_installer_update_script(
                        package_path=installer_path,
                        expected_sha256=result.expected_sha256,
                        expected_size=result.asset_size,
                        install_dir=install_dir,
                        backup_dir=backup_dir,
                        log_file=log_file,
                        wait_pid=os.getpid(),
                        package_type=result.package_type,
                        restart_after=True,
                    )
                    if launch_updater_handoff(script):
                        self._quit_from_tray()
                        return
                os.startfile(str(installer_path))  # type: ignore[attr-defined]
                self._quit_from_tray()
            except OSError as exc:
                QMessageBox.warning(
                    self,
                    "Could Not Launch Updater",
                    f"Run the verified package manually from:\n{installer_path}\n\nDetails: {exc}",
                )

    def _refresh_voice_hardware_lists(self) -> None:
        vc = self.controller.voice_controller
        self.settings_page.populate_audio_devices(
            vc.list_microphones(),
            self.controller.settings.microphone_device_id,
        )
        if hasattr(vc, "list_audio_outputs"):
            self.settings_page.populate_audio_outputs(
                vc.list_audio_outputs(),
                self.controller.settings.audio_output_device_id,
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
        elif state == AppState.EXECUTING and (
            self.controller.voice_controller.is_speaking or self.controller.gemini_live.is_speaking
        ):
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
        voice_mode = self.controller.voice_controller.voice_mode_enabled or self.controller.gemini_live.is_active
        wake_enabled = self.controller.voice_controller.wake_word_enabled
        self.dashboard_command.set_voice_phase(phase, voice_enabled, voice_mode, wake_enabled)
        self.full_command.set_voice_phase(phase, voice_enabled, voice_mode, wake_enabled)

    def _on_voice_mode_changed(self, enabled: bool) -> None:
        phase = "listening" if self.controller.voice_controller.is_listening else "idle"
        voice_enabled = self.controller.settings.voice_input_enabled
        wake_enabled = self.controller.voice_controller.wake_word_enabled
        self.dashboard_command.set_voice_phase(phase, voice_enabled, enabled, wake_enabled)
        self.full_command.set_voice_phase(phase, voice_enabled, enabled, wake_enabled)

    def _on_wake_word_mode_changed(self, enabled: bool) -> None:
        vc = self.controller.voice_controller
        phase = "listening" if vc.is_listening else ("wake_standby" if enabled else "idle")
        voice_enabled = self.controller.settings.voice_input_enabled
        self.dashboard_command.set_voice_phase(phase, voice_enabled, vc.voice_mode_enabled, enabled)
        self.full_command.set_voice_phase(phase, voice_enabled, vc.voice_mode_enabled, enabled)
        if not vc.is_listening and not vc.is_speaking:
            if enabled:
                self.voice_visualizer.set_voice_phase(
                    "wake_standby",
                    "Standby — Say 'Hey ORBIT' or click Start Talking",
                )
            else:
                self.voice_visualizer.set_voice_phase("idle", "Say 'Hey ORBIT' or click Start Talking.")

    def _on_voice_text_ready(self, text: str) -> None:
        target = (
            self.full_command
            if self.stack.currentIndex() == self._section_indices.get("conversation")
            else self.dashboard_command
        )
        target.set_recognized_text(text)

    def _on_voice_partial_text_ready(self, text: str) -> None:
        clean = " ".join(str(text or "").split()).strip()
        target = (
            self.full_command
            if self.stack.currentIndex() == self._section_indices.get("conversation")
            else self.dashboard_command
        )
        target.set_live_transcript(clean)
        if clean and self.controller.voice_controller.is_listening:
            preview = clean if len(clean) <= 64 else ("..." + clean[-61:])
            self.voice_visualizer.set_voice_phase("listening", f"Hearing: {preview}")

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
        self.dashboard_command.set_ai_busy(False)
        self.full_command.set_ai_busy(False)

    def _on_activity_recorded(self, entry: dict[str, Any]) -> None:
        self.dashboard_activity.prepend_activity(entry)
        self.full_activity.prepend_activity(entry)

    def _on_notification_raised(self, level: str, message: str) -> None:
        self.dashboard_activity.show_notification(level, message)
        self.full_activity.show_notification(level, message)

    def _on_settings_updated(self, public_settings: dict[str, Any]) -> None:
        theme = str(public_settings.get("theme", "orbit_obsidian"))
        self.setStyleSheet(build_stylesheet(theme))
        animations_enabled = bool(public_settings.get("animations_enabled", True))
        self.ai_core.set_animations_enabled(animations_enabled)
        self.voice_visualizer.set_animations_enabled(animations_enabled)
        self.settings_page.sync_from_settings(public_settings)

        voice_enabled = bool(public_settings.get("voice_input_enabled", True))
        voice_mode = self.controller.voice_controller.voice_mode_enabled or self.controller.gemini_live.is_active
        wake_enabled = self.controller.voice_controller.wake_word_enabled
        shortcut_seq = str(public_settings.get("stop_speaking_shortcut", "") or "").strip()
        if shortcut_seq and hasattr(self, "_stop_speaking_shortcut"):
            self._stop_speaking_shortcut.setKey(QKeySequence(shortcut_seq))
        phase = "listening" if self.controller.voice_controller.is_listening else ("wake_standby" if wake_enabled else "idle")
        self.dashboard_command.set_voice_phase(phase, voice_enabled, voice_mode, wake_enabled)
        self.full_command.set_voice_phase(phase, voice_enabled, voice_mode, wake_enabled)

    def _on_agent_status_changed(self, snapshot: dict[str, Any]) -> None:
        self.execution_overlay.apply_snapshot(snapshot)
        phase = str(snapshot.get("phase", "idle")).lower()
        active = phase in {
            "observing",
            "detecting",
            "grounding",
            "thinking",
            "executing",
            "verifying",
            "waiting_approval",
            "paused_user_input",
        }
        self.floating_hud.apply_snapshot(snapshot)
        if self._hud_enabled and active:
            if not self.floating_hud.isVisible():
                self.floating_hud.position_top_right()
                self.floating_hud.show()
        elif not active and self.floating_hud.isVisible():
            self.floating_hud.hide()

    def _on_hud_toggle_requested(self, enabled: bool) -> None:
        self._hud_enabled = bool(enabled)
        if self._hud_enabled and self.controller.desktop_agent.is_active:
            self.floating_hud.apply_snapshot(self.controller.desktop_agent.snapshot())
            self.floating_hud.position_top_right()
            self.floating_hud.show()
        else:
            self.floating_hud.hide()

    def _on_system_health_updated(self, health: dict[str, Any]) -> None:
        self.dashboard_activity.update_system_health(health)
        self.full_activity.update_system_health(health)

    def _setup_tray(self, logo_path: Path) -> None:
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        icon = QIcon(str(logo_path)) if logo_path.exists() else self.windowIcon()
        if icon.isNull():
            icon = self.style().standardIcon(self.style().StandardPixmap.SP_ComputerIcon)

        tray = QSystemTrayIcon(icon, self)
        tray.setToolTip(f"{self.controller.settings.app_name} — Always Available")
        menu = QMenu(self)

        show_action = menu.addAction("Show ORBIT AI")
        show_action.triggered.connect(self.bring_to_foreground)

        hide_action = menu.addAction("Hide to Tray")
        hide_action.triggered.connect(self.hide_to_tray)

        menu.addSeparator()
        quit_action = menu.addAction("Quit ORBIT AI")
        quit_action.triggered.connect(self._quit_from_tray)

        tray.setContextMenu(menu)
        tray.activated.connect(self._on_tray_activated)
        tray.show()
        self._tray_icon = tray

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in {
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        }:
            self.bring_to_foreground()

    def _quit_from_tray(self) -> None:
        self._force_quit = True
        self.close()

    def hide_to_tray(self, silent: bool = False) -> None:
        """Hide window to the Windows system tray while keeping offline Wake Word active."""
        self.ai_core.set_paused(True)
        self._health_timer.stop()
        self.hide()
        if not silent and self._tray_icon is not None and self._tray_icon.isVisible():
            self._tray_icon.showMessage(
                self.controller.settings.app_name,
                'Running in system tray. Say "Hey ORBIT" or click the tray icon to open.',
                QSystemTrayIcon.MessageIcon.Information,
                2500,
            )

    def bring_to_foreground(self) -> None:
        """Restore ORBIT AI from minimized or system tray and bring it cleanly to foreground."""
        if not self.isVisible():
            self.show()
        self.setWindowState(
            (self.windowState() & ~Qt.WindowState.WindowMinimized) | Qt.WindowState.WindowActive
        )
        self.showNormal()
        self.raise_()
        self.activateWindow()
        self.ai_core.set_paused(False)
        if not self._health_timer.isActive():
            self._health_timer.start()
        activate_window_hwnd(int(self.winId()))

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
        if (
            not self._force_quit
            and self.controller.settings.minimize_to_tray
            and self._tray_icon is not None
            and self._tray_icon.isVisible()
        ):
            event.ignore()
            self.hide_to_tray()
            return

        if self._tray_icon is not None:
            self._tray_icon.hide()
        self._health_timer.stop()
        self._auto_update_timer.stop()
        self._startup_update_timer.stop()
        if self._update_check_thread is not None and self._update_check_thread.isRunning():
            self._update_check_thread.wait(1000)
        if self._update_download_thread is not None and self._update_download_thread.isRunning():
            self._update_download_thread.requestInterruption()
            if not self._update_download_thread.wait(1500):
                self._update_download_thread.finished.connect(self._update_download_thread.deleteLater)
        if self._page_transition is not None:
            self._page_transition.stop()
        self.ai_core.shutdown()
        self.voice_visualizer.shutdown()
        if hasattr(self, "floating_hud") and self.floating_hud is not None:
            self.floating_hud.close()
        self.controller.shutdown()
        super().closeEvent(event)
