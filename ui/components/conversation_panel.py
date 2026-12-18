"""Upgraded conversation panel with timestamps, clear confirmation, and voice/thinking indicators."""

from __future__ import annotations

import html
from datetime import datetime
from typing import Any

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from ui.theme import PALETTE


def _format_timestamp(raw_ts: str | None) -> str:
    if not raw_ts:
        return ""
    text = str(raw_ts).strip()
    try:
        dt = datetime.fromisoformat(text)
        return dt.astimezone().strftime("%H:%M")
    except ValueError:
        return text[11:16] if len(text) >= 16 else text


class ConversationPanelWidget(QFrame):
    """Displays persistent conversation history between the user and ORBIT AI."""

    clear_requested = Signal()
    stop_speaking_requested = Signal()
    cancel_ai_requested = Signal()

    def __init__(self, title: str = "CONVERSATION", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("PanelCard")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 14)
        layout.setSpacing(8)

        header_row = QHBoxLayout()
        header = QLabel(title)
        header.setObjectName("SectionHeader")

        self.cancel_ai_button = QPushButton("Cancel AI")
        self.cancel_ai_button.setObjectName("DangerOutlineButton")
        self.cancel_ai_button.setVisible(False)
        self.cancel_ai_button.clicked.connect(self.cancel_ai_requested.emit)

        self.stop_voice_button = QPushButton("Stop Voice")
        self.stop_voice_button.setObjectName("DangerOutlineButton")
        self.stop_voice_button.setVisible(False)
        self.stop_voice_button.clicked.connect(self.stop_speaking_requested.emit)

        self.clear_button = QPushButton("Clear")
        self.clear_button.setObjectName("DangerOutlineButton")
        self.clear_button.setToolTip("Clear saved conversation history")
        self.clear_button.clicked.connect(self._confirm_clear)

        header_row.addWidget(header)
        header_row.addStretch(1)
        header_row.addWidget(self.cancel_ai_button)
        header_row.addWidget(self.stop_voice_button)
        header_row.addWidget(self.clear_button)
        layout.addLayout(header_row)

        self.thinking_indicator = QLabel("ORBIT AI is processing input...")
        self.thinking_indicator.setStyleSheet(
            f"background-color: #112440; color: {PALETTE['cyan']}; "
            f"border: 1px solid {PALETTE['primary_blue']}; border-radius: 6px; "
            "padding: 5px 10px; font-size: 11px; font-weight: 600;"
        )
        self.thinking_indicator.setVisible(False)
        layout.addWidget(self.thinking_indicator)

        self.feed = QTextEdit()
        self.feed.setObjectName("ConversationFeed")
        self.feed.setReadOnly(True)
        layout.addWidget(self.feed, stretch=1)

        self._messages: list[dict[str, Any]] = []
        self._render_empty_state()

    @property
    def message_count(self) -> int:
        return len(self._messages)

    def set_thinking(self, active: bool) -> None:
        """Show or hide the loading/thinking indicator."""
        if active:
            self.set_activity_banner("processing", "ORBIT AI is processing input...")
        else:
            self.set_activity_banner("idle", "")

    def set_activity_banner(self, phase: str, text: str = "") -> None:
        """Display listening, speech processing, or speaking status above the feed."""
        if phase in {"listening", "processing", "speaking"}:
            default_map = {
                "listening": "Listening to microphone... Speak clearly.",
                "processing": "ORBIT AI is thinking...",
                "speaking": "ORBIT AI is speaking response...",
            }
            self.thinking_indicator.setText(text or default_map[phase])
            self.thinking_indicator.setVisible(True)
            self.stop_voice_button.setVisible(phase == "speaking")
            self.cancel_ai_button.setVisible(phase == "processing")
        else:
            self.thinking_indicator.setVisible(False)
            self.stop_voice_button.setVisible(False)
            self.cancel_ai_button.setVisible(False)

    def _confirm_clear(self) -> None:
        if not self._messages:
            return
        reply = QMessageBox.question(
            self,
            "Clear Conversation",
            "Clear all conversation history from local SQLite storage?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            self.clear_requested.emit()

    def _render_empty_state(self) -> None:
        self.feed.setHtml(
            f"""
            <div style="color:{PALETTE['text_secondary']}; padding:10px;">
                <b style="color:{PALETTE['cyan']};">ORBIT AI</b><br/>
                Welcome to ORBIT AI. Type a message or use Start Listening / Voice Mode below.
                Configure your AI provider in Settings to enable reasoning and streaming responses.
            </div>
            """
        )

    def load_messages(self, messages: list[dict[str, Any]]) -> None:
        """Populate conversation feed from persisted SQLite history."""
        self._messages = list(messages)
        self._render_all()

    def append_message(self, entry: dict[str, Any]) -> None:
        """Append a single message entry and scroll to the newest message."""
        self._messages.append(entry)
        self._render_all()

    def start_streaming_message(self, entry: dict[str, Any]) -> None:
        """Insert a progressive streaming ORBIT response placeholder."""
        self._messages.append(dict(entry))
        self._render_all()

    def append_stream_chunk(self, stream_id: str, delta: str) -> None:
        """Append streamed delta text to the matching response message."""
        for msg in reversed(self._messages):
            if msg.get("stream_id") == stream_id:
                msg["content"] = str(msg.get("content", "")) + delta
                self._render_all()
                return

    def finalize_streaming_message(self, stream_id: str, final_text: str) -> None:
        """Finalize a streamed or cancelled message cleanly without duplicating entries."""
        for msg in reversed(self._messages):
            if msg.get("stream_id") == stream_id:
                msg["content"] = final_text
                self._render_all()
                return
        self.append_message({"role": "orbit", "content": final_text})

    def clear_messages(self) -> None:
        """Clear displayed conversation messages."""
        self._messages = []
        self._render_empty_state()

    def _render_all(self) -> None:
        if not self._messages:
            self._render_empty_state()
            return

        blocks: list[str] = []
        for msg in self._messages:
            role = str(msg.get("role", "orbit")).lower()
            content = html.escape(str(msg.get("content", ""))).replace("\n", "<br/>")
            ts = _format_timestamp(msg.get("created_at"))
            ts_html = (
                f"<span style='color:{PALETTE['text_muted']}; font-weight:400;'> · {html.escape(ts)}</span>"
                if ts
                else ""
            )

            if role == "user":
                blocks.append(
                    f"""
                    <div style="background-color:#132440;
                                border-right:3px solid {PALETTE['primary_blue']};
                                border-radius:6px;
                                padding:9px 12px; margin:0 0 10px 36px;">
                        <div style="color:{PALETTE['primary_blue']}; font-size:11px; font-weight:700; margin-bottom:4px; text-align:right;">
                            YOU{ts_html}
                        </div>
                        <div style="color:{PALETTE['text_main']}; font-size:13px;">
                            {content}
                        </div>
                    </div>
                    """
                )
            else:
                blocks.append(
                    f"""
                    <div style="background-color:{PALETTE['bg_secondary']};
                                border-left:3px solid {PALETTE['cyan']};
                                border-radius:6px;
                                padding:9px 12px; margin:0 36px 10px 0;">
                        <div style="color:{PALETTE['cyan']}; font-size:11px; font-weight:700; margin-bottom:4px;">
                            ORBIT AI{ts_html}
                        </div>
                        <div style="color:{PALETTE['text_main']}; font-size:13px;">
                            {content}
                        </div>
                    </div>
                    """
                )

        self.feed.setHtml("".join(blocks))
        scrollbar = self.feed.verticalScrollBar()
        scrollbar.setValue(scrollbar.maximum())
