"""Simplified command input bar with text input and two primary voice controls: Start Talking and Stop."""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout, QWidget

from ui.theme import PALETTE


class CommandInputWidget(QFrame):
    """Command input section with ChatGPT-style text input and Start Talking / Stop voice controls."""

    command_submitted = Signal(str)
    start_talking_requested = Signal()
    stop_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("PanelCard")
        self._phase = "idle"
        self._voice_input_enabled = True
        self._voice_mode = False
        self._wake_word_enabled = False
        self._ai_busy = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 10, 12, 10)
        outer.setSpacing(8)

        # Row 1: Text input + Clear + Send
        text_row = QHBoxLayout()
        text_row.setSpacing(8)

        self.input_field = QLineEdit()
        self.input_field.setObjectName("CommandLineEdit")
        self.input_field.setPlaceholderText("Ask ORBIT anything or give a desktop command...")
        self.input_field.returnPressed.connect(self._emit_command)

        self.clear_button = QPushButton("Clear")
        self.clear_button.setObjectName("SecondaryIconButton")
        self.clear_button.setToolTip("Clear current command input")
        self.clear_button.clicked.connect(self.clear_input)

        self.send_button = QPushButton("Send")
        self.send_button.setObjectName("PrimaryButton")
        self.send_button.clicked.connect(self._emit_command)

        text_row.addWidget(self.input_field, stretch=1)
        text_row.addWidget(self.clear_button)
        text_row.addWidget(self.send_button)
        outer.addLayout(text_row)

        # Row 2: Minimal Voice Controls (Status Badge + Start Talking + Stop)
        voice_row = QHBoxLayout()
        voice_row.setSpacing(8)

        self.mic_status_label = QLabel("Idle")
        self.mic_status_label.setStyleSheet(
            f"color: {PALETTE['text_secondary']}; font-size: 11px; font-weight: 700; "
            f"background-color: {PALETTE['bg_elevated']}; border: 1px solid {PALETTE['border']}; "
            "border-radius: 7px; padding: 4px 10px;"
        )

        self.start_talking_button = QPushButton("Start Talking")
        self.start_talking_button.setObjectName("PrimaryButton")
        self.start_talking_button.setToolTip("Start microphone capture for a voice command")
        self.start_talking_button.clicked.connect(self.start_talking_requested.emit)

        self.stop_button = QPushButton("Stop")
        self.stop_button.setObjectName("DangerOutlineButton")
        self.stop_button.setToolTip("Immediately stop recording, speech playback, or active request")
        self.stop_button.setEnabled(False)
        self.stop_button.clicked.connect(self.stop_requested.emit)

        voice_row.addWidget(self.mic_status_label)
        voice_row.addStretch(1)
        voice_row.addWidget(self.start_talking_button)
        voice_row.addWidget(self.stop_button)
        outer.addLayout(voice_row)

    def clear_input(self) -> None:
        """Clear any typed text in the command input field."""
        self.input_field.clear()
        self.input_field.setFocus()

    def set_live_transcript(self, text: str) -> None:
        """Display real-time partial speech recognition text directly inside input field while listening."""
        self.input_field.setText(text)
        if text:
            self.input_field.setCursorPosition(len(text))

    def set_recognized_text(self, text: str) -> None:
        """Insert recognized speech into the input field for user review or editing."""
        existing = self.input_field.text().strip()
        combined = f"{existing} {text}".strip() if existing else text
        self.input_field.setText(combined)
        self.input_field.setFocus()
        self.input_field.setCursorPosition(len(combined))

    def _refresh_voice_controls(self) -> None:
        phase = self._phase
        is_listening = phase in {"listening", "wake_detected"}
        is_speaking = phase in {"speaking", "playback_finishing"}
        is_processing = phase == "processing" or self._ai_busy
        is_active = is_listening or is_speaking or is_processing or self._voice_mode

        self.start_talking_button.setEnabled(self._voice_input_enabled and not is_active)
        self.stop_button.setEnabled(is_active)

        if not self._voice_input_enabled:
            badge_text, color, border = "Mic Disabled", PALETTE["text_muted"], PALETTE["border"]
        elif phase == "wake_detected":
            badge_text, color, border = "Wake Detected", PALETTE["cyan"], PALETTE["cyan"]
        elif phase == "listening":
            badge_text, color, border = "Listening...", PALETTE["cyan"], PALETTE["cyan"]
        elif is_speaking:
            badge_text, color, border = "ORBIT Speaking", PALETTE["cyan"], PALETTE["primary_blue"]
        elif is_processing:
            badge_text, color, border = "Processing...", PALETTE["primary_blue"], PALETTE["primary_blue"]
        elif phase == "offline":
            badge_text, color, border = "Offline", PALETTE["warning"], PALETTE["warning"]
        elif phase == "error":
            badge_text, color, border = "Mic Error", PALETTE["error"], PALETTE["error"]
        elif phase == "wake_standby" or self._wake_word_enabled:
            badge_text, color, border = "Standby", PALETTE["primary_blue"], PALETTE["primary_blue"]
        else:
            badge_text, color, border = "Idle", PALETTE["text_secondary"], PALETTE["border"]

        self.mic_status_label.setText(badge_text)
        self.mic_status_label.setStyleSheet(
            f"color: {color}; font-size: 11px; font-weight: 700; "
            f"background-color: {PALETTE['bg_elevated']}; border: 1px solid {border}; "
            "border-radius: 7px; padding: 4px 10px;"
        )

    def set_voice_phase(
        self,
        phase: str,
        voice_input_enabled: bool,
        voice_mode: bool = False,
        wake_word_enabled: bool = False,
    ) -> None:
        """Synchronize Start Talking, Stop, and the listening/speaking status indicator."""
        self._phase = phase
        self._voice_input_enabled = bool(voice_input_enabled)
        self._voice_mode = bool(voice_mode)
        self._wake_word_enabled = bool(wake_word_enabled)
        self._refresh_voice_controls()

    def set_ai_busy(self, busy: bool) -> None:
        """Update Stop button state while an AI or desktop request is in flight."""
        self._ai_busy = bool(busy)
        self._refresh_voice_controls()

    def _emit_command(self) -> None:
        text = self.input_field.text()
        self.command_submitted.emit(text)
        if text.strip():
            self.input_field.clear()
