"""ChatGPT-style conversation panel with Markdown/code rendering, copy actions, and smart auto-scroll."""

from __future__ import annotations

import html
import re
from datetime import datetime
from typing import Any

from PySide6.QtCore import Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QResizeEvent, QTextCursor
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QTextBrowser,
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


def _format_inline_markdown(escaped_line: str) -> str:
    """Format inline code, bold, and italic inside an already HTML-escaped line."""
    line = re.sub(
        r"`([^`\n]+)`",
        f"<code style='background-color:{PALETTE['code_header_bg']}; color:{PALETTE['cyan']}; padding:1px 5px; border-radius:3px;'>\\1</code>",
        escaped_line,
    )
    line = re.sub(r"\*\*([^\*\n]+)\*\*", r"<b>\1</b>", line)
    line = re.sub(r"(?<!\*)\*([^\*\n]+)\*(?!\*)", r"<i>\1</i>", line)
    return line


def _format_markdown_block(raw_block: str) -> str:
    """Render standard text block (headings, lists, quotes, paragraphs) cleanly to Qt-compatible HTML."""
    lines = raw_block.splitlines()
    html_parts: list[str] = []
    in_ul = False
    in_ol = False

    def _close_lists() -> None:
        nonlocal in_ul, in_ol
        if in_ul:
            html_parts.append("</ul>")
            in_ul = False
        if in_ol:
            html_parts.append("</ol>")
            in_ol = False

    para_buf: list[str] = []

    def _flush_para() -> None:
        if para_buf:
            joined = "<br/>".join(_format_inline_markdown(html.escape(l)) for l in para_buf)
            html_parts.append(f"<p style='margin:0 0 7px 0; line-height:1.48;'>{joined}</p>")
            para_buf.clear()

    for raw_line in lines:
        stripped = raw_line.strip()
        if not stripped:
            _flush_para()
            _close_lists()
            continue

        h_match = re.match(r"^(#{1,3})\s+(.+)$", stripped)
        if h_match:
            _flush_para()
            _close_lists()
            lvl = len(h_match.group(1))
            size = {1: 16, 2: 14, 3: 13}.get(lvl, 13)
            title_html = _format_inline_markdown(html.escape(h_match.group(2).strip()))
            html_parts.append(
                f"<div style='color:{PALETTE['cyan']}; font-size:{size}px; font-weight:700; margin:6px 0 4px 0;'>{title_html}</div>"
            )
            continue

        ul_match = re.match(r"^[-*•]\s+(.+)$", stripped)
        if ul_match:
            _flush_para()
            if in_ol:
                html_parts.append("</ol>")
                in_ol = False
            if not in_ul:
                html_parts.append("<ul style='margin:2px 0 8px 18px; padding-left:4px;'>")
                in_ul = True
            item_html = _format_inline_markdown(html.escape(ul_match.group(1)))
            html_parts.append(f"<li style='margin-bottom:3px; line-height:1.45;'>{item_html}</li>")
            continue

        ol_match = re.match(r"^\d+[.)]\s+(.+)$", stripped)
        if ol_match:
            _flush_para()
            if in_ul:
                html_parts.append("</ul>")
                in_ul = False
            if not in_ol:
                html_parts.append("<ol style='margin:2px 0 8px 18px; padding-left:4px;'>")
                in_ol = True
            item_html = _format_inline_markdown(html.escape(ol_match.group(1)))
            html_parts.append(f"<li style='margin-bottom:3px; line-height:1.45;'>{item_html}</li>")
            continue

        if stripped.startswith("> "):
            _flush_para()
            _close_lists()
            q_html = _format_inline_markdown(html.escape(stripped[2:].strip()))
            html_parts.append(
                f"<div style='border-left:3px solid {PALETTE['primary_blue']}; padding-left:10px; "
                f"color:{PALETTE['text_secondary']}; margin:4px 0 8px 0;'>{q_html}</div>"
            )
            continue

        _close_lists()
        para_buf.append(raw_line)

    _flush_para()
    _close_lists()
    return "".join(html_parts)


def _format_message_html(
    raw_text: str,
    code_store: list[str] | None = None,
) -> str:
    """Convert Markdown chat text (headings, lists, bold, inline & fenced code blocks) into rich Qt HTML."""
    text = str(raw_text or "")
    if not text.strip():
        return ""

    # Split fenced code blocks cleanly while preserving plain sections
    fence_re = re.compile(r"```([A-Za-z0-9_+-]*)\s*\n?(.*?)```", re.DOTALL)
    out_fragments: list[str] = []
    cursor = 0
    for match in fence_re.finditer(text):
        before = text[cursor : match.start()]
        if before.strip():
            out_fragments.append(_format_markdown_block(before))
        lang = html.escape((match.group(1) or "code").strip())
        code_raw = match.group(2).rstrip("\n")
        copy_anchor = ""
        if code_store is not None:
            c_idx = len(code_store)
            code_store.append(code_raw)
            copy_anchor = (
                f"<a href='orbit-copy:code:{c_idx}' "
                f"style='color:{PALETTE['cyan']}; text-decoration:none; font-weight:600;'>Copy code</a>"
            )
        code_escaped = html.escape(code_raw)
        out_fragments.append(
            f"""
            <div style="background-color:{PALETTE['code_bg']}; border:1px solid {PALETTE['border']};
                        border-radius:7px; margin:6px 0 10px 0; overflow:hidden;">
                <table width="100%" cellspacing="0" cellpadding="4"
                       style="background-color:{PALETTE['code_header_bg']}; border-bottom:1px solid {PALETTE['border']}; font-size:10px;">
                    <tr>
                        <td style="color:{PALETTE['text_secondary']}; font-weight:700; padding-left:8px;">{lang.upper()}</td>
                        <td align="right" style="padding-right:8px;">{copy_anchor}</td>
                    </tr>
                </table>
                <pre style="margin:0; padding:9px 11px; color:{PALETTE['brand_white']}; font-family:'Cascadia Code','Consolas',monospace;
                            font-size:12px; white-space:pre-wrap;">{code_escaped}</pre>
            </div>
            """
        )
        cursor = match.end()

    tail = text[cursor:]
    if tail.strip():
        out_fragments.append(_format_markdown_block(tail))
    return "".join(out_fragments) or _format_markdown_block(text)


class ConversationPanelWidget(QFrame):
    """Displays persistent ChatGPT-style conversation history with smart auto-scroll and copy support."""

    clear_requested = Signal()
    new_conversation_requested = Signal()

    def __init__(self, title: str = "CONVERSATION", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("PanelCard")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 14)
        layout.setSpacing(8)

        header_row = QHBoxLayout()
        header = QLabel(title)
        header.setObjectName("SectionHeader")

        self.copy_last_button = QPushButton("Copy Last")
        self.copy_last_button.setObjectName("SecondaryIconButton")
        self.copy_last_button.setToolTip("Copy the latest ORBIT AI response to the clipboard")
        self.copy_last_button.clicked.connect(self.copy_last_response)

        self.new_chat_button = QPushButton("New Chat")
        self.new_chat_button.setObjectName("SecondaryIconButton")
        self.new_chat_button.setToolTip("Start a fresh conversation while keeping saved long-term memories")
        self.new_chat_button.clicked.connect(self.new_conversation_requested.emit)

        self.clear_button = QPushButton("Clear Chat")
        self.clear_button.setObjectName("DangerOutlineButton")
        self.clear_button.setToolTip("Clear saved conversation history and reset chat")
        self.clear_button.clicked.connect(self._confirm_clear)

        header_row.addWidget(header)
        header_row.addStretch(1)
        header_row.addWidget(self.copy_last_button)
        header_row.addWidget(self.new_chat_button)
        header_row.addWidget(self.clear_button)
        layout.addLayout(header_row)

        self.thinking_indicator = QLabel("ORBIT AI is processing input...")
        self.thinking_indicator.setStyleSheet(
            f"background-color: {PALETTE['thinking_bg']}; color: {PALETTE['cyan']}; "
            f"border: 1px solid {PALETTE['primary_blue']}; border-radius: 6px; "
            "padding: 5px 10px; font-size: 11px; font-weight: 600;"
        )
        self.thinking_indicator.setVisible(False)
        layout.addWidget(self.thinking_indicator)

        self.feed = QTextBrowser(self)
        self.feed.setObjectName("ConversationFeed")
        self.feed.setReadOnly(True)
        self.feed.setOpenLinks(False)
        self.feed.setOpenExternalLinks(False)
        self.feed.anchorClicked.connect(self._on_anchor_clicked)
        layout.addWidget(self.feed, stretch=1)

        # Floating Scroll-to-Bottom button inside the conversation viewport
        self.scroll_to_bottom_btn = QPushButton("↓ Scroll to Bottom", self.feed)
        self.scroll_to_bottom_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.scroll_to_bottom_btn.setStyleSheet(
            f"QPushButton {{ background-color: {PALETTE['badge_bg']}; color: {PALETTE['cyan']}; "
            f"border: 1px solid {PALETTE['cyan']}; border-radius: 14px; "
            "padding: 5px 12px; font-size: 11px; font-weight: 700; }"
            f"QPushButton:hover {{ background-color: {PALETTE['primary_blue']}; color: #FFFFFF; }}"
        )
        self.scroll_to_bottom_btn.adjustSize()
        self.scroll_to_bottom_btn.setVisible(False)
        self.scroll_to_bottom_btn.clicked.connect(self.scroll_to_bottom)

        self._messages: list[dict[str, Any]] = []
        self._copy_msgs: list[str] = []
        self._copy_codes: list[str] = []
        self._auto_scroll_enabled = True
        self._prog_scroll_depth = 0
        self._last_scroll_val = 0
        self._last_scroll_max = 0

        scrollbar = self.feed.verticalScrollBar()
        scrollbar.valueChanged.connect(self._on_scrollbar_moved)
        scrollbar.rangeChanged.connect(self._on_scroll_range_changed)

        self._render_timer = QTimer(self)
        self._render_timer.setSingleShot(True)
        self._render_timer.setInterval(65)  # Coalesce rapid token chunks (~15 Hz max DOM re-parse)
        self._render_timer.timeout.connect(self._render_all)
        self._copy_feedback_timer = QTimer(self)
        self._copy_feedback_timer.setSingleShot(True)
        self._copy_feedback_timer.setInterval(1400)
        self._copy_feedback_timer.timeout.connect(lambda: self.copy_last_button.setText("Copy Last"))
        self._render_empty_state()

    @property
    def message_count(self) -> int:
        return len(self._messages)

    @property
    def is_auto_scroll_enabled(self) -> bool:
        return self._auto_scroll_enabled

    def resizeEvent(self, event: QResizeEvent) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._reposition_scroll_button()

    def _reposition_scroll_button(self) -> None:
        self.scroll_to_bottom_btn.adjustSize()
        vp = self.feed.viewport()
        bw = self.scroll_to_bottom_btn.width()
        bh = self.scroll_to_bottom_btn.height()
        x = max(8, vp.width() - bw - 14)
        y = max(8, vp.height() - bh - 12)
        self.scroll_to_bottom_btn.move(x, y)
        self.scroll_to_bottom_btn.raise_()

    def _on_scrollbar_moved(self, value: int) -> None:
        sb = self.feed.verticalScrollBar()
        max_v = sb.maximum()
        if self._prog_scroll_depth > 0:
            self._last_scroll_val = value
            self._last_scroll_max = max_v
            return
        if max_v <= 0:
            self._auto_scroll_enabled = True
            self._last_scroll_val = 0
            self._last_scroll_max = 0
            self.scroll_to_bottom_btn.setVisible(False)
            return

        # Ignore async Qt document/resize expansions where the thumb itself did not move upward
        document_grew_only = (max_v > self._last_scroll_max) and (value >= self._last_scroll_val)
        if document_grew_only and self._auto_scroll_enabled:
            self._last_scroll_max = max_v
            self.scroll_to_bottom()
            return

        at_bottom = value >= (max_v - 16)
        scrolled_up = value < self._last_scroll_val or (not self._auto_scroll_enabled and not at_bottom)
        self._last_scroll_val = value
        self._last_scroll_max = max_v
        if at_bottom:
            self._auto_scroll_enabled = True
            self.scroll_to_bottom_btn.setVisible(False)
        elif scrolled_up:
            self._auto_scroll_enabled = False
            self._reposition_scroll_button()
            self.scroll_to_bottom_btn.setVisible(True)

    def _on_scroll_range_changed(self, _min_v: int, max_v: int) -> None:
        self._last_scroll_max = max_v
        if max_v <= 0:
            self.scroll_to_bottom_btn.setVisible(False)
            return
        if self._auto_scroll_enabled:
            self._prog_scroll_depth += 1
            try:
                self.feed.verticalScrollBar().setValue(max_v)
                self._last_scroll_val = max_v
            finally:
                self._prog_scroll_depth = max(0, self._prog_scroll_depth - 1)
            self.scroll_to_bottom_btn.setVisible(False)
        else:
            self._reposition_scroll_button()

    def scroll_to_bottom(self) -> None:
        """Return immediately to the latest message and re-enable automatic scrolling."""
        self._auto_scroll_enabled = True
        sb = self.feed.verticalScrollBar()
        self._prog_scroll_depth += 1
        try:
            self.feed.moveCursor(QTextCursor.MoveOperation.End)
            max_v = sb.maximum()
            sb.setValue(max_v)
            self._last_scroll_val = max_v
            self._last_scroll_max = max_v
        finally:
            self._prog_scroll_depth = max(0, self._prog_scroll_depth - 1)
        self.scroll_to_bottom_btn.setVisible(False)

    def _copy_to_clipboard(self, text: str) -> None:
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(text)
        self.copy_last_button.setText("Copied!")
        self._copy_feedback_timer.start()

    def copy_last_response(self) -> bool:
        """Copy the latest ORBIT AI response text cleanly."""
        for msg in reversed(self._messages):
            if str(msg.get("role", "")).lower() != "user":
                content = str(msg.get("content", "")).strip()
                if content:
                    self._copy_to_clipboard(content)
                    return True
        return False

    def _on_anchor_clicked(self, url: QUrl) -> None:
        raw = url.toString()
        if raw.startswith("orbit-copy:msg:"):
            try:
                idx = int(raw.split(":")[-1])
                if 0 <= idx < len(self._copy_msgs):
                    self._copy_to_clipboard(self._copy_msgs[idx])
            except ValueError:
                pass
        elif raw.startswith("orbit-copy:code:"):
            try:
                idx = int(raw.split(":")[-1])
                if 0 <= idx < len(self._copy_codes):
                    self._copy_to_clipboard(self._copy_codes[idx])
            except ValueError:
                pass

    def set_thinking(self, active: bool) -> None:
        """Show or hide the loading/thinking indicator."""
        if active:
            self.set_activity_banner("processing", "ORBIT AI is processing input...")
        else:
            self.set_activity_banner("idle", "")

    def set_activity_banner(self, phase: str, text: str = "") -> None:
        """Display listening, speech processing, or speaking status above the feed."""
        if phase in {"listening", "processing", "speaking", "playback_finishing"}:
            default_map = {
                "listening": "Listening to microphone... Speak clearly.",
                "processing": "ORBIT AI is thinking...",
                "speaking": "ORBIT AI is speaking response...",
                "playback_finishing": "Finishing audio playback...",
            }
            self.thinking_indicator.setText(text or default_map[phase])
            self.thinking_indicator.setVisible(True)
        else:
            self.thinking_indicator.setVisible(False)

    def _confirm_clear(self) -> None:
        if not self._messages and self.thinking_indicator.isHidden():
            return
        reply = QMessageBox.question(
            self,
            "Clear Conversation",
            "Clear all conversation history and reset the current conversation?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            self.clear_requested.emit()

    def _schedule_render(self) -> None:
        if not self._render_timer.isActive():
            self._render_timer.start()

    def _render_empty_state(self) -> None:
        self._prog_scroll_depth += 1
        try:
            self.feed.setHtml(
                f"""
                <div style="color:{PALETTE['text_secondary']}; padding:10px;">
                    <b style="color:{PALETTE['cyan']};">ORBIT AI</b><br/>
                    Welcome to ORBIT AI. Type a message or use Start Listening / Voice Mode below.
                    Configure your AI provider in Settings to enable reasoning and streaming responses.
                </div>
                """
            )
        finally:
            self._prog_scroll_depth = max(0, self._prog_scroll_depth - 1)
        self.scroll_to_bottom_btn.setVisible(False)

    def load_messages(self, messages: list[dict[str, Any]]) -> None:
        """Populate conversation feed from persisted SQLite history."""
        self._render_timer.stop()
        self._auto_scroll_enabled = True
        self._messages = list(messages)[-100:]
        self._render_all()

    def append_message(self, entry: dict[str, Any]) -> None:
        """Append a single message entry cleanly and scroll if auto-scroll is active."""
        self._render_timer.stop()
        if str(entry.get("role", "")).lower() == "user":
            self._auto_scroll_enabled = True
        self._messages.append(entry)
        if len(self._messages) > 100:
            self._messages = self._messages[-100:]
        self._render_all()

    def start_streaming_message(self, entry: dict[str, Any]) -> None:
        """Insert a progressive streaming ORBIT response placeholder."""
        self._render_timer.stop()
        self._messages.append(dict(entry))
        if len(self._messages) > 100:
            self._messages = self._messages[-100:]
        self._render_all()

    def append_stream_chunk(self, stream_id: str, delta: str) -> None:
        """Append streamed delta text to the matching response message with coalesced UI redraws."""
        for msg in reversed(self._messages):
            if msg.get("stream_id") == stream_id:
                msg["content"] = str(msg.get("content", "")) + delta
                self._schedule_render()
                return

    def finalize_streaming_message(self, stream_id: str, final_text: str) -> None:
        """Finalize a streamed or cancelled message cleanly without duplicating entries."""
        self._render_timer.stop()
        for msg in reversed(self._messages):
            if msg.get("stream_id") == stream_id:
                msg["content"] = final_text
                self._render_all()
                return
        self.append_message({"role": "orbit", "content": final_text})

    def clear_messages(self) -> None:
        """Clear displayed conversation messages and reset any stuck activity banners."""
        self._render_timer.stop()
        self._messages = []
        self._copy_msgs = []
        self._copy_codes = []
        self._auto_scroll_enabled = True
        self._prog_scroll_depth += 1
        try:
            self.feed.clear()
        finally:
            self._prog_scroll_depth = max(0, self._prog_scroll_depth - 1)
        self.set_activity_banner("idle", "")
        self._render_empty_state()

    def _render_all(self) -> None:
        if not self._messages:
            self._render_empty_state()
            return

        self._copy_msgs = []
        self._copy_codes = []
        rows: list[str] = []
        for msg in self._messages[-100:]:
            role = str(msg.get("role", "orbit")).lower()
            raw_content = str(msg.get("content", ""))
            content_html = _format_message_html(raw_content, code_store=self._copy_codes)
            ts = _format_timestamp(msg.get("created_at"))
            ts_html = (
                f"<span style='color:{PALETTE['text_muted']}; font-weight:400;'> · {html.escape(ts)}</span>"
                if ts
                else ""
            )

            if role == "user":
                rows.append(
                    f"""
                    <table width="100%" cellspacing="0" cellpadding="0" style="margin-bottom:10px;">
                        <tr>
                            <td width="18%"></td>
                            <td width="82%" align="right">
                                <div style="background-color:{PALETTE['user_bubble_bg']};
                                            border:1px solid {PALETTE['user_bubble_border']};
                                            border-right:3px solid {PALETTE['cyan']};
                                            border-radius:10px;
                                            padding:10px 14px; text-align:left;">
                                    <div style="color:{PALETTE['cyan']}; font-size:11px; font-weight:700; margin-bottom:4px; text-align:right;">
                                        YOU{ts_html}
                                    </div>
                                    <div style="color:{PALETTE['text_main']}; font-size:13px;">
                                        {content_html}
                                    </div>
                                </div>
                            </td>
                        </tr>
                    </table>
                    """
                )
            else:
                msg_idx = len(self._copy_msgs)
                self._copy_msgs.append(raw_content)
                copy_link = (
                    f"<a href='orbit-copy:msg:{msg_idx}' "
                    f"style='color:{PALETTE['text_secondary']}; font-size:10px; text-decoration:none;'>[Copy]</a>"
                )
                rows.append(
                    f"""
                    <table width="100%" cellspacing="0" cellpadding="0" style="margin-bottom:10px;">
                        <tr>
                            <td width="82%" align="left">
                                <div style="background-color:{PALETTE['bg_secondary']};
                                            border:1px solid {PALETTE['border']};
                                            border-left:3px solid {PALETTE['cyan']};
                                            border-radius:10px;
                                            padding:10px 14px; text-align:left;">
                                    <table width="100%" cellspacing="0" cellpadding="0" style="margin-bottom:4px;">
                                        <tr>
                                            <td style="color:{PALETTE['cyan']}; font-size:11px; font-weight:700;">ORBIT AI{ts_html}</td>
                                            <td align="right">{copy_link}</td>
                                        </tr>
                                    </table>
                                    <div style="color:{PALETTE['text_main']}; font-size:13px;">
                                        {content_html}
                                    </div>
                                </div>
                            </td>
                            <td width="18%"></td>
                        </tr>
                    </table>
                    """
                )

        scrollbar = self.feed.verticalScrollBar()
        prev_scroll = scrollbar.value()
        self._prog_scroll_depth += 1
        try:
            self.feed.setHtml("".join(rows))
            if self._auto_scroll_enabled:
                self.feed.moveCursor(QTextCursor.MoveOperation.End)
                max_v = scrollbar.maximum()
                scrollbar.setValue(max_v)
                self._last_scroll_val = max_v
                self._last_scroll_max = max_v
                self.scroll_to_bottom_btn.setVisible(False)
            else:
                target_v = min(prev_scroll, scrollbar.maximum())
                scrollbar.setValue(target_v)
                self._last_scroll_val = target_v
                self._last_scroll_max = scrollbar.maximum()
                self._reposition_scroll_button()
                self.scroll_to_bottom_btn.setVisible(scrollbar.maximum() > 0)
        finally:
            self._prog_scroll_depth = max(0, self._prog_scroll_depth - 1)
