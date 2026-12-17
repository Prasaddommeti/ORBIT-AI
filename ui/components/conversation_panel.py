"""Conversation panel component displaying user messages and ORBIT responses."""

from __future__ import annotations

import html
from typing import Any

from PySide6.QtWidgets import QFrame, QLabel, QTextEdit, QVBoxLayout, QWidget

from ui.theme import PALETTE


class ConversationPanelWidget(QFrame):
    """Displays persistent conversation history between the user and ORBIT AI."""

    def __init__(self, title: str = "CONVERSATION", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("PanelCard")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 14)
        layout.setSpacing(8)

        header = QLabel(title)
        header.setObjectName("SectionHeader")
        layout.addWidget(header)

        self.feed = QTextEdit()
        self.feed.setObjectName("ConversationFeed")
        self.feed.setReadOnly(True)
        layout.addWidget(self.feed, stretch=1)

        self._messages: list[dict[str, Any]] = []
        self._render_empty_state()

    def _render_empty_state(self) -> None:
        self.feed.setHtml(
            f"""
            <div style="color:{PALETTE['text_secondary']}; padding:8px;">
                <b style="color:{PALETTE['cyan']};">ORBIT AI</b><br/>
                Welcome to ORBIT AI. Enter a message below to verify input handling and SQLite conversation persistence.
            </div>
            """
        )

    def load_messages(self, messages: list[dict[str, Any]]) -> None:
        """Populate conversation feed from persisted SQLite history."""
        self._messages = list(messages)
        self._render_all()

    def append_message(self, entry: dict[str, Any]) -> None:
        """Append a single message entry and scroll to the bottom."""
        self._messages.append(entry)
        self._render_all()

    def _render_all(self) -> None:
        if not self._messages:
            self._render_empty_state()
            return

        blocks: list[str] = []
        for msg in self._messages:
            role = str(msg.get("role", "orbit")).lower()
            content = html.escape(str(msg.get("content", ""))).replace("\n", "<br/>")
            if role == "user":
                speaker = "YOU"
                speaker_color = PALETTE["primary_blue"]
                border_color = PALETTE["primary_blue"]
            else:
                speaker = "ORBIT AI"
                speaker_color = PALETTE["cyan"]
                border_color = PALETTE["border"]

            blocks.append(
                f"""
                <div style="background-color:{PALETTE['bg_secondary']};
                            border-left:3px solid {border_color};
                            padding:8px 10px; margin-bottom:8px;">
                    <div style="color:{speaker_color}; font-size:11px; font-weight:700; margin-bottom:3px;">
                        {speaker}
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
