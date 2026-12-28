"""Beginner-friendly first-launch onboarding and Gemini API setup wizard for ORBIT AI."""

from __future__ import annotations

from pathlib import Path
from typing import Callable

from PySide6.QtCore import Qt, QThread, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from config.settings import APP_NAME, APP_TAGLINE, APP_VERSION
from ui.theme import BRAND_BLACK, BRAND_GOLD, BRAND_PURPLE, BRAND_WHITE, PALETTE, build_stylesheet

GEMINI_KEY_URL = "https://aistudio.google.com/app/apikey"


class _GeminiKeyTestWorker(QThread):
    """Validates a user-provided Gemini API key off the UI thread without persisting it."""

    finished_check = Signal(bool, str)

    def __init__(self, key_tester: Callable[[str], tuple[bool, str]], api_key: str) -> None:
        super().__init__()
        self._key_tester = key_tester
        self._api_key = api_key

    def run(self) -> None:
        try:
            ok, message = self._key_tester(self._api_key)
        except Exception as exc:
            ok, message = False, f"Validation failed: {exc}"
        self.finished_check.emit(bool(ok), str(message))


class OnboardingWizardDialog(QDialog):
    """Polished 4-step first-launch welcome and setup wizard for new ORBIT AI users."""

    def __init__(
        self,
        assets_dir: Path,
        controller: object,
        parent: QWidget | None = None,
        key_tester: Callable[[str], tuple[bool, str]] | None = None,
    ) -> None:
        super().__init__(parent)
        self.assets_dir = assets_dir
        self.controller = controller
        self._key_tester = key_tester or self._default_key_tester
        self._test_worker: _GeminiKeyTestWorker | None = None
        self._key_verified = False
        self._verified_model = ""
        self._offline_chosen = False

        settings = controller.settings  # type: ignore[attr-defined]
        self.setWindowTitle(f"Welcome to {APP_NAME}")
        self.setMinimumSize(700, 560)
        self.resize(740, 600)
        self.setModal(True)
        self.setStyleSheet(build_stylesheet(getattr(settings, "theme", "orbit_obsidian")))

        self._build_ui()
        self._update_step_ui()

    def _default_key_tester(self, api_key: str) -> tuple[bool, str]:
        """Run a lightweight safe Gemini connection test using an ephemeral in-memory store."""
        from services.gemini_provider import GeminiProvider

        self._verified_model = ""

        class _TempStore:
            def get_secret(self, _ref: str) -> str | None:
                return api_key

            def set_secret(self, _ref: str, _val: str) -> None:
                return None

            def delete_secret(self, _ref: str) -> None:
                return None

        provider = GeminiProvider(credential_store=_TempStore())
        model = getattr(self.controller.settings.ai_provider, "gemini_model", "gemini-3.5-flash-lite")  # type: ignore[attr-defined]
        ok, message = provider.test_connection(model=model)
        if ok and getattr(provider, "last_verified_model", ""):
            self._verified_model = provider.last_verified_model
        return ok, message

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(24, 20, 24, 20)
        outer.setSpacing(14)

        # Top step indicator bar
        step_row = QHBoxLayout()
        self._step_dots: list[QLabel] = []
        step_titles = ("Welcome", "AI Setup", "Startup & Privacy", "Ready")
        for idx, label in enumerate(step_titles):
            pill = QLabel(f"{idx + 1}. {label}")
            pill.setAlignment(Qt.AlignmentFlag.AlignCenter)
            pill.setStyleSheet(
                f"color: {PALETTE['text_muted']}; font-size: 11px; font-weight: 600; "
                f"padding: 5px 12px; border-radius: 10px; background-color: {PALETTE['bg_elevated']};"
            )
            self._step_dots.append(pill)
            step_row.addWidget(pill, stretch=1)
        outer.addLayout(step_row)

        self.stack = QStackedWidget(self)
        self.stack.addWidget(self._build_welcome_page())
        self.stack.addWidget(self._build_gemini_page())
        self.stack.addWidget(self._build_startup_page())
        self.stack.addWidget(self._build_ready_page())
        outer.addWidget(self.stack, stretch=1)

        # Navigation buttons
        nav_row = QHBoxLayout()
        self.skip_btn = QPushButton("Skip Setup")
        self.skip_btn.setObjectName("SecondaryIconButton")
        self.skip_btn.clicked.connect(self._skip_onboarding)

        self.back_btn = QPushButton("Back")
        self.back_btn.setObjectName("SecondaryIconButton")
        self.back_btn.clicked.connect(self._go_back)

        self.next_btn = QPushButton("Next")
        self.next_btn.setObjectName("PrimaryButton")
        self.next_btn.clicked.connect(self._go_next)

        nav_row.addWidget(self.skip_btn)
        nav_row.addStretch(1)
        nav_row.addWidget(self.back_btn)
        nav_row.addWidget(self.next_btn)
        outer.addLayout(nav_row)

    def _build_welcome_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 8, 0, 8)
        layout.setSpacing(14)

        hero = QFrame()
        hero.setObjectName("BrandHeroCard")
        hero.setStyleSheet(
            f"QFrame#BrandHeroCard {{ background-color: {BRAND_BLACK}; "
            f"border: 1px solid {BRAND_PURPLE}; border-radius: 16px; }}"
        )
        hero_layout = QVBoxLayout(hero)
        hero_layout.setContentsMargins(24, 24, 24, 20)
        hero_layout.setSpacing(10)
        hero_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        logo_lbl = QLabel()
        logo_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        logo_lbl.setStyleSheet("background: transparent; border: none;")
        logo_path = self.assets_dir / "images" / "orbit_logo_wordmark.png"
        if not logo_path.exists():
            logo_path = self.assets_dir / "images" / "orbit_logo_original.png"
        if logo_path.exists():
            pm = QPixmap(str(logo_path))
            if not pm.isNull():
                logo_lbl.setPixmap(pm.scaledToHeight(104, Qt.TransformationMode.SmoothTransformation))
        else:
            logo_lbl.setText(APP_NAME)
            logo_lbl.setStyleSheet(f"color: {BRAND_WHITE}; font-size: 30px; font-weight: 700;")
        hero_layout.addWidget(logo_lbl)

        tag_lbl = QLabel(APP_TAGLINE)
        tag_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        tag_lbl.setStyleSheet(f"color: {BRAND_GOLD}; font-size: 13px; font-weight: 600; background: transparent;")
        hero_layout.addWidget(tag_lbl)

        intro_lbl = QLabel(
            f"Welcome to {APP_NAME} v{APP_VERSION} — your personal Windows desktop AI assistant. "
            "Let's take 30 seconds to get you set up. No terminal or coding skills required."
        )
        intro_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        intro_lbl.setWordWrap(True)
        intro_lbl.setStyleSheet(f"color: {BRAND_WHITE}; font-size: 13px; background: transparent;")
        hero_layout.addWidget(intro_lbl)
        layout.addWidget(hero)

        cards_row = QHBoxLayout()
        cards_row.setSpacing(12)
        features = (
            ("Voice Interaction", "Say \"Hey ORBIT\" or click Start Talking for fast hands-free conversation."),
            ("Smart AI Chat", "Chat naturally with Google Gemini, OpenAI-compatible APIs, or offline local models."),
            ("Desktop Automation", "Open apps, check system health, draft emails, and stay safe with approval prompts."),
        )
        for title, desc in features:
            card = QFrame()
            card.setObjectName("PanelCard")
            c_layout = QVBoxLayout(card)
            c_layout.setContentsMargins(14, 14, 14, 14)
            c_layout.setSpacing(6)
            t_lbl = QLabel(title)
            t_lbl.setStyleSheet(f"color: {BRAND_GOLD}; font-size: 13px; font-weight: 700;")
            d_lbl = QLabel(desc)
            d_lbl.setObjectName("SecondaryText")
            d_lbl.setWordWrap(True)
            c_layout.addWidget(t_lbl)
            c_layout.addWidget(d_lbl)
            c_layout.addStretch(1)
            cards_row.addWidget(card, stretch=1)
        layout.addLayout(cards_row)
        layout.addStretch(1)
        return page

    def _build_gemini_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 8, 0, 8)
        layout.setSpacing(12)

        heading = QLabel("CONNECT GOOGLE GEMINI (OR CHOOSE OFFLINE MODE)")
        heading.setObjectName("SectionHeader")
        layout.addWidget(heading)

        why_card = QFrame()
        why_card.setObjectName("PanelCard")
        why_layout = QVBoxLayout(why_card)
        why_layout.setContentsMargins(16, 14, 16, 14)
        why_layout.setSpacing(8)
        why_text = QLabel(
            "ORBIT AI never bundles a shared developer API key. Connecting your own personal Google Gemini key "
            "unlocks AI chat, streaming answers, and real-time voice conversation. Free-tier keys are available "
            "from Google AI Studio; paid usage is billed directly by your provider."
        )
        why_text.setObjectName("SecondaryText")
        why_text.setWordWrap(True)
        why_layout.addWidget(why_text)

        self.open_studio_btn = QPushButton("Open Google AI Studio (Get API Key)")
        self.open_studio_btn.setObjectName("SecondaryIconButton")
        self.open_studio_btn.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl(GEMINI_KEY_URL))
        )
        why_layout.addWidget(self.open_studio_btn, alignment=Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(why_card)

        key_card = QFrame()
        key_card.setObjectName("PanelCard")
        key_layout = QVBoxLayout(key_card)
        key_layout.setContentsMargins(16, 14, 16, 14)
        key_layout.setSpacing(10)

        lbl = QLabel("Paste your Gemini API Key:")
        lbl.setStyleSheet(f"color: {PALETTE['text_main']}; font-weight: 600;")
        key_layout.addWidget(lbl)

        input_row = QHBoxLayout()
        self.api_key_input = QLineEdit()
        self.api_key_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.api_key_input.setPlaceholderText("Paste your Gemini API key (stored in Windows Credential Manager)")
        self.toggle_key_btn = QPushButton("Show")
        self.toggle_key_btn.setObjectName("SecondaryIconButton")
        self.toggle_key_btn.setCheckable(True)
        self.toggle_key_btn.setFixedWidth(72)
        self.toggle_key_btn.toggled.connect(self._toggle_key_visibility)
        input_row.addWidget(self.api_key_input, stretch=1)
        input_row.addWidget(self.toggle_key_btn)
        key_layout.addLayout(input_row)

        action_row = QHBoxLayout()
        self.validate_save_btn = QPushButton("Test && Save Key")
        self.validate_save_btn.setObjectName("PrimaryButton")
        self.validate_save_btn.clicked.connect(self._on_test_and_save_key)

        self.offline_mode_btn = QPushButton("Use Offline Mode (No API Key)")
        self.offline_mode_btn.setObjectName("SecondaryIconButton")
        self.offline_mode_btn.clicked.connect(self._on_choose_offline)

        action_row.addWidget(self.validate_save_btn)
        action_row.addWidget(self.offline_mode_btn)
        action_row.addStretch(1)
        key_layout.addLayout(action_row)

        self.key_status_label = QLabel("Status: Enter a Gemini API key or choose Offline Mode.")
        self.key_status_label.setObjectName("SecondaryText")
        self.key_status_label.setWordWrap(True)
        key_layout.addWidget(self.key_status_label)

        vault_note = QLabel(
            "Security: Your key is stored exclusively in Windows Credential Manager — never in plain-text "
            "settings, logs, screenshots, or databases. You can also configure OpenAI or local Ollama later in Settings."
        )
        vault_note.setStyleSheet(f"color: {PALETTE['text_muted']}; font-size: 11px;")
        vault_note.setWordWrap(True)
        key_layout.addWidget(vault_note)

        layout.addWidget(key_card)
        layout.addStretch(1)
        return page

    def _build_startup_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 8, 0, 8)
        layout.setSpacing(12)

        heading = QLabel("WINDOWS STARTUP & PRIVACY")
        heading.setObjectName("SectionHeader")
        layout.addWidget(heading)

        startup_card = QFrame()
        startup_card.setObjectName("PanelCard")
        s_layout = QVBoxLayout(startup_card)
        s_layout.setContentsMargins(16, 14, 16, 14)
        s_layout.setSpacing(10)

        self.startup_checkbox = QCheckBox("Launch ORBIT AI automatically when Windows starts (optional)")
        self.startup_checkbox.setChecked(bool(getattr(self.controller.settings, "launch_on_startup", False)))  # type: ignore[attr-defined]
        s_layout.addWidget(self.startup_checkbox)

        self.start_tray_checkbox = QCheckBox("Start minimized to the system tray on Windows login")
        self.start_tray_checkbox.setChecked(bool(getattr(self.controller.settings, "start_minimized_to_tray", False)))  # type: ignore[attr-defined]
        s_layout.addWidget(self.start_tray_checkbox)

        self.min_tray_checkbox = QCheckBox("Minimize to system tray when closing the window")
        self.min_tray_checkbox.setChecked(bool(getattr(self.controller.settings, "minimize_to_tray", False)))  # type: ignore[attr-defined]
        s_layout.addWidget(self.min_tray_checkbox)

        startup_note = QLabel(
            "Startup uses your per-user Windows Run entry (no Administrator privileges required, no terminal window, "
            "and single-instance protection prevents duplicates). You can turn it off anytime in Settings → Startup."
        )
        startup_note.setObjectName("SecondaryText")
        startup_note.setWordWrap(True)
        s_layout.addWidget(startup_note)
        layout.addWidget(startup_card)

        privacy_card = QFrame()
        privacy_card.setObjectName("PanelCard")
        p_layout = QVBoxLayout(privacy_card)
        p_layout.setContentsMargins(16, 14, 16, 14)
        p_layout.setSpacing(6)
        p_title = QLabel("YOUR PRIVACY ALWAYS COMES FIRST")
        p_title.setStyleSheet(f"color: {BRAND_GOLD}; font-size: 12px; font-weight: 700;")
        p_layout.addWidget(p_title)
        for line in (
            "• API keys stay encrypted inside Windows Credential Manager.",
            "• Conversations, settings, and memories stay locally in %LOCALAPPDATA%\\ORBIT-AI\\.",
            "• Sensitive desktop actions (sending emails, deleting files, publishing) always ask first.",
            "• No telemetry or background data collection without your consent.",
        ):
            lbl = QLabel(line)
            lbl.setObjectName("SecondaryText")
            lbl.setWordWrap(True)
            p_layout.addWidget(lbl)
        layout.addWidget(privacy_card)
        layout.addStretch(1)
        return page

    def _build_ready_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 8, 0, 8)
        layout.setSpacing(14)

        heading = QLabel("YOU'RE ALL SET!")
        heading.setObjectName("SectionHeader")
        layout.addWidget(heading)

        card = QFrame()
        card.setObjectName("PanelCard")
        c_layout = QVBoxLayout(card)
        c_layout.setContentsMargins(20, 18, 20, 18)
        c_layout.setSpacing(10)

        self.ready_summary_label = QLabel("ORBIT AI is ready to help on your Windows desktop.")
        self.ready_summary_label.setStyleSheet(f"color: {BRAND_WHITE}; font-size: 14px; font-weight: 600;")
        self.ready_summary_label.setWordWrap(True)
        c_layout.addWidget(self.ready_summary_label)

        tips_lbl = QLabel("Try these right away:")
        tips_lbl.setStyleSheet(f"color: {BRAND_GOLD}; font-size: 12px; font-weight: 700;")
        c_layout.addWidget(tips_lbl)

        for tip in (
            '• Type "What time is it?" or "System info" (works offline right away)',
            '• Click "Start Talking" or say "Hey ORBIT" for hands-free voice control',
            '• Use Quick Actions on the right to launch Chrome, File Explorer, or VS Code',
            '• Reopen this guide anytime in Settings → General → Reopen Welcome Guide',
        ):
            lbl = QLabel(tip)
            lbl.setObjectName("SecondaryText")
            lbl.setWordWrap(True)
            c_layout.addWidget(lbl)
        layout.addWidget(card)
        layout.addStretch(1)
        return page

    def _toggle_key_visibility(self, shown: bool) -> None:
        self.api_key_input.setEchoMode(
            QLineEdit.EchoMode.Normal if shown else QLineEdit.EchoMode.Password
        )
        self.toggle_key_btn.setText("Hide" if shown else "Show")

    def _on_test_and_save_key(self) -> None:
        self._verified_model = ""
        raw_key = "".join(self.api_key_input.text().strip().split())
        if not raw_key:
            self.key_status_label.setStyleSheet(f"color: {PALETTE['warning']}; font-size: 12px;")
            self.key_status_label.setText("Please paste a Gemini API key before testing.")
            return
        self.validate_save_btn.setEnabled(False)
        self.key_status_label.setStyleSheet(f"color: {PALETTE['text_secondary']}; font-size: 12px;")
        self.key_status_label.setText("Testing Gemini API key safely...")

        worker = _GeminiKeyTestWorker(self._key_tester, raw_key)
        self._test_worker = worker
        worker.finished_check.connect(lambda ok, msg, k=raw_key: self._on_key_test_finished(ok, msg, k))
        worker.start()

    def _on_key_test_finished(self, ok: bool, message: str, raw_key: str) -> None:
        self.validate_save_btn.setEnabled(True)
        if ok:
            try:
                self.controller.save_ai_api_key(raw_key, provider="gemini")  # type: ignore[attr-defined]
                settings_patch = {"ai_provider": "gemini", "offline_mode_only": False}
                if self._verified_model:
                    settings_patch["ai_gemini_model"] = self._verified_model
                self.controller.update_settings(settings_patch)  # type: ignore[attr-defined]
            except Exception as exc:
                self.key_status_label.setStyleSheet(f"color: {PALETTE['error']}; font-size: 12px;")
                self.key_status_label.setText(f"Key verified, but failed saving to Windows Credential Manager: {exc}")
                return
            self.api_key_input.clear()
            self._key_verified = True
            self._offline_chosen = False
            self.key_status_label.setStyleSheet(f"color: {BRAND_GOLD}; font-size: 12px; font-weight: 600;")
            self.key_status_label.setText(f"Connected and saved securely in Windows Credential Manager. {message}")
        else:
            self._key_verified = False
            self.key_status_label.setStyleSheet(f"color: {PALETTE['error']}; font-size: 12px;")
            self.key_status_label.setText(f"Could not verify API key: {message}")

    def _on_choose_offline(self) -> None:
        self._offline_chosen = True
        self._key_verified = False
        self.controller.update_settings({"offline_mode_only": True})  # type: ignore[attr-defined]
        self.key_status_label.setStyleSheet(f"color: {BRAND_GOLD}; font-size: 12px; font-weight: 600;")
        self.key_status_label.setText(
            "Offline Mode enabled. Local commands, offline Vosk speech, and local Windows voices are ready. "
            "You can add a Gemini key or Ollama anytime in Settings → AI Providers."
        )

    def _go_back(self) -> None:
        idx = self.stack.currentIndex()
        if idx > 0:
            self.stack.setCurrentIndex(idx - 1)
            self._update_step_ui()

    def _go_next(self) -> None:
        idx = self.stack.currentIndex()
        if idx < self.stack.count() - 1:
            self.stack.setCurrentIndex(idx + 1)
            self._update_step_ui()
        else:
            self._finish_onboarding()

    def _update_step_ui(self) -> None:
        idx = self.stack.currentIndex()
        last = self.stack.count() - 1
        self.back_btn.setEnabled(idx > 0)
        self.next_btn.setText("Get Started" if idx == last else "Next")
        self.skip_btn.setVisible(idx < last)

        for i, pill in enumerate(self._step_dots):
            if i == idx:
                pill.setStyleSheet(
                    f"color: {BRAND_GOLD}; font-size: 11px; font-weight: 700; padding: 5px 12px; "
                    f"border-radius: 10px; background-color: {PALETTE['nav_checked_bg']}; "
                    f"border: 1px solid {BRAND_PURPLE};"
                )
            elif i < idx:
                pill.setStyleSheet(
                    f"color: {BRAND_WHITE}; font-size: 11px; font-weight: 600; padding: 5px 12px; "
                    f"border-radius: 10px; background-color: {PALETTE['bg_elevated']}; "
                    f"border: 1px solid {PALETTE['border']};"
                )
            else:
                pill.setStyleSheet(
                    f"color: {PALETTE['text_muted']}; font-size: 11px; font-weight: 600; padding: 5px 12px; "
                    f"border-radius: 10px; background-color: {PALETTE['bg_elevated']}; border: 1px solid transparent;"
                )

        if idx == last:
            if self._key_verified:
                self.ready_summary_label.setText("Google Gemini is connected and saved securely in Windows Credential Manager.")
            elif self._offline_chosen:
                self.ready_summary_label.setText("Offline Mode is enabled — local desktop commands and voices are ready.")
            else:
                self.ready_summary_label.setText("ORBIT AI is ready! You can connect an AI provider anytime in Settings → AI Providers.")

    def _apply_startup_and_complete(self) -> None:
        self.controller.update_settings(  # type: ignore[attr-defined]
            {
                "onboarding_completed": True,
                "launch_on_startup": self.startup_checkbox.isChecked(),
                "start_minimized_to_tray": self.start_tray_checkbox.isChecked(),
                "minimize_to_tray": self.min_tray_checkbox.isChecked(),
            }
        )

    def _skip_onboarding(self) -> None:
        self.controller.update_settings({"onboarding_completed": True})  # type: ignore[attr-defined]
        self.reject()

    def _finish_onboarding(self) -> None:
        self._apply_startup_and_complete()
        self.accept()
