"""Upgraded command input bar with real microphone, cancel, voice mode, and stop speaking controls."""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout, QWidget

from ui.theme import PALETTE


class CommandInputWidget(QFrame):
    """Command input section with text controls and full Part 3 voice controls."""

    command_submitted = Signal(str)
    voice_requested = Signal()
    cancel_recording_requested = Signal()
    stop_speaking_requested = Signal()
    cancel_ai_requested = Signal()
    voice_mode_toggled = Signal(bool)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("PanelCard")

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

        # Row 2: Voice Controls & Microphone Indicator
        voice_row = QHBoxLayout()
        voice_row.setSpacing(8)

        self.mic_status_label = QLabel("Mic Ready")
        self.mic_status_label.setStyleSheet(
            f"color: {PALETTE['text_secondary']}; font-size: 11px; font-weight: 700; "
            f"background-color: {PALETTE['bg_elevated']}; border: 1px solid {PALETTE['border']}; "
            "border-radius: 7px; padding: 4px 10px;"
        )

        self.mic_button = QPushButton("Start Listening")
        self.mic_button.setObjectName("SecondaryIconButton")
        self.mic_button.setToolTip("Start or stop microphone speech recognition")
        self.mic_button.clicked.connect(self.voice_requested.emit)

        self.cancel_recording_button = QPushButton("Cancel Recording")
        self.cancel_recording_button.setObjectName("DangerOutlineButton")
        self.cancel_recording_button.setToolTip("Abort active microphone capture and discard audio")
        self.cancel_recording_button.setEnabled(False)
        self.cancel_recording_button.clicked.connect(self.cancel_recording_requested.emit)

        self.voice_mode_button = QPushButton("Voice Mode")
        self.voice_mode_button.setObjectName("SecondaryIconButton")
        self.voice_mode_button.setCheckable(True)
        self.voice_mode_button.setToolTip("Toggle continuous hands-free voice conversation")
        self.voice_mode_button.toggled.connect(self.voice_mode_toggled.emit)

        self.stop_speaking_button = QPushButton("Stop Speaking")
        self.stop_speaking_button.setObjectName("DangerOutlineButton")
        self.stop_speaking_button.setToolTip("Immediately stop ORBIT voice playback")
        self.stop_speaking_button.setEnabled(False)
        self.stop_speaking_button.clicked.connect(self.stop_speaking_requested.emit)

        self.cancel_ai_button = QPushButton("Cancel AI")
        self.cancel_ai_button.setObjectName("DangerOutlineButton")
        self.cancel_ai_button.setToolTip("Cancel active AI reasoning request")
        self.cancel_ai_button.setEnabled(False)
        self.cancel_ai_button.clicked.connect(self.cancel_ai_requested.emit)

        voice_row.addWidget(self.mic_status_label)
        voice_row.addWidget(self.mic_button)
        voice_row.addWidget(self.cancel_recording_button)
        voice_row.addStretch(1)
        voice_row.addWidget(self.voice_mode_button)
        voice_row.addWidget(self.stop_speaking_button)
        voice_row.addWidget(self.cancel_ai_button)
        outer.addLayout(voice_row)

    def clear_input(self) -> None:
        """Clear any typed text in the command input field."""
        self.input_field.clear()
        self.input_field.setFocus()

    def set_recognized_text(self, text: str) -> None:
        """Insert recognized speech into the input field for user review or editing."""
        existing = self.input_field.text().strip()
        combined = f"{existing} {text}".strip() if existing else text
        self.input_field.setText(combined)
        self.input_field.setFocus()
        self.input_field.setCursorPosition(len(combined))

    def set_voice_phase(self, phase: str, voice_input_enabled: bool, voice_mode: bool) -> None:
        """Synchronize voice buttons and status indicator without feedback loops."""
        self.voice_mode_button.blockSignals(True)
        self.voice_mode_button.setChecked(voice_mode)
        self.voice_mode_button.blockSignals(False)
        self.voice_mode_button.setEnabled(voice_input_enabled)

        is_listening = phase == "listening"
        is_speaking = phase == "speaking"
        is_processing = phase == "processing"

        self.mic_button.setEnabled(voice_input_enabled and not is_processing)
        self.mic_button.setText("Stop Listening" if is_listening else "Start Listening")
        self.cancel_recording_button.setEnabled(is_listening)
        self.stop_speaking_button.setEnabled(is_speaking)

        if not voice_input_enabled:
            badge_text, color, border = "Mic Disabled", PALETTE["text_muted"], PALETTE["border"]
        elif is_listening:
            badge_text, color, border = "Listening...", PALETTE["cyan"], PALETTE["cyan"]
        elif is_processing:
            badge_text, color, border = "Transcribing...", PALETTE["primary_blue"], PALETTE["primary_blue"]
        elif is_speaking:
            badge_text, color, border = "Speaking...", PALETTE["cyan"], PALETTE["primary_blue"]
        elif phase == "error":
            badge_text, color, border = "Mic Error", PALETTE["error"], PALETTE["error"]
        else:
            badge_text, color, border = "Mic Ready", PALETTE["text_secondary"], PALETTE["border"]

        self.mic_status_label.setText(badge_text)
        self.mic_status_label.setStyleSheet(
            f"color: {color}; font-size: 11px; font-weight: 700; "
            f"background-color: {PALETTE['bg_elevated']}; border: 1px solid {border}; "
            "border-radius: 7px; padding: 4px 10px;"
        )

    def set_ai_busy(self, busy: bool) -> None:
        """Enable or disable the Cancel AI button during active reasoning."""
        self.cancel_ai_button.setEnabled(busy)

    def _emit_command(self) -> None:
        text = self.input_field.text()
        self.command_submitted.emit(text)
        if text.strip():
            self.input_field.clear()
