"""Command input bar component with text input, send button, and mic placeholder."""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLineEdit, QPushButton, QWidget


class CommandInputWidget(QFrame):
    """Command input section for sending messages and triggering voice placeholder."""

    command_submitted = Signal(str)
    voice_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("PanelCard")

        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(10)

        self.input_field = QLineEdit()
        self.input_field.setObjectName("CommandLineEdit")
        self.input_field.setPlaceholderText("Enter a message or command for ORBIT AI...")
        self.input_field.returnPressed.connect(self._emit_command)

        self.mic_button = QPushButton("Mic (Part 3)")
        self.mic_button.setObjectName("SecondaryIconButton")
        self.mic_button.setToolTip("Voice engine and wake word are planned for Part 3.")
        self.mic_button.clicked.connect(self.voice_requested.emit)

        self.send_button = QPushButton("Send")
        self.send_button.setObjectName("PrimaryButton")
        self.send_button.clicked.connect(self._emit_command)

        layout.addWidget(self.input_field, stretch=1)
        layout.addWidget(self.mic_button)
        layout.addWidget(self.send_button)

    def _emit_command(self) -> None:
        text = self.input_field.text()
        self.command_submitted.emit(text)
        if text.strip():
            self.input_field.clear()
