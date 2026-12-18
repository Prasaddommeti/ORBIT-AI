"""Command input bar component with clear button, send button, and Part 3 mic notice."""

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
        layout.setSpacing(8)

        self.input_field = QLineEdit()
        self.input_field.setObjectName("CommandLineEdit")
        self.input_field.setPlaceholderText("Ask ORBIT anything or give a desktop command...")
        self.input_field.returnPressed.connect(self._emit_command)

        self.clear_button = QPushButton("Clear")
        self.clear_button.setObjectName("SecondaryIconButton")
        self.clear_button.setToolTip("Clear current command input")
        self.clear_button.clicked.connect(self.clear_input)

        self.mic_button = QPushButton("Mic (Coming in Part 3)")
        self.mic_button.setObjectName("SecondaryIconButton")
        self.mic_button.setToolTip("Voice capture & wake word are scheduled for Part 3.")
        self.mic_button.clicked.connect(self.voice_requested.emit)

        self.send_button = QPushButton("Send")
        self.send_button.setObjectName("PrimaryButton")
        self.send_button.clicked.connect(self._emit_command)

        layout.addWidget(self.input_field, stretch=1)
        layout.addWidget(self.clear_button)
        layout.addWidget(self.mic_button)
        layout.addWidget(self.send_button)

    def clear_input(self) -> None:
        """Clear any typed text in the command input field."""
        self.input_field.clear()
        self.input_field.setFocus()

    def _emit_command(self) -> None:
        text = self.input_field.text()
        self.command_submitted.emit(text)
        if text.strip():
            self.input_field.clear()
