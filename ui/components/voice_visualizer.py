"""Lightweight live audio-level waveform and voice status visualizer for ORBIT AI."""

from __future__ import annotations

import math

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPaintEvent
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QWidget

from ui.theme import PALETTE


class _WaveformBars(QWidget):
    """Custom QPainter 18-bar symmetrical audio waveform indicator."""

    BAR_COUNT = 18

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._level = 0.0
        self._phase = "idle"
        self._tick = 0.0
        self._animations_enabled = True
        self.setMinimumHeight(26)
        self.setMaximumHeight(30)

        self._timer = QTimer(self)
        self._timer.setInterval(45)
        self._timer.timeout.connect(self._step)

    def set_level(self, level: float) -> None:
        """Set instantaneous microphone RMS level in [0.0, 1.0]."""
        self._level = max(0.0, min(1.0, float(level)))
        self.update()

    def set_phase(self, phase: str) -> None:
        """Adjust waveform behavior for idle, listening, processing, speaking, or error."""
        self._phase = phase
        should_animate = self._animations_enabled and phase in {"listening", "processing", "speaking"}
        if should_animate and not self._timer.isActive():
            self._timer.start()
        elif not should_animate and self._timer.isActive():
            self._timer.stop()
        if phase == "idle":
            self._level = 0.0
        self.update()

    def set_animations_enabled(self, enabled: bool) -> None:
        self._animations_enabled = enabled
        self.set_phase(self._phase)

    def stop(self) -> None:
        if self._timer.isActive():
            self._timer.stop()

    def _step(self) -> None:
        self._tick = (self._tick + 0.35) % (2.0 * math.pi)
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        w = float(self.width())
        h = float(self.height())
        count = self.BAR_COUNT
        gap = 4.0
        bar_w = max(3.0, (w - gap * (count - 1)) / count)
        mid_y = h / 2.0

        if self._phase == "error":
            c1, c2 = QColor(PALETTE["error"]), QColor("#FF758F")
        elif self._phase == "speaking":
            c1, c2 = QColor("#3B82FF"), QColor("#00E5FF")
        elif self._phase == "listening":
            c1, c2 = QColor(PALETTE["primary_blue"]), QColor(PALETTE["cyan"])
        else:
            c1, c2 = QColor(PALETTE["border_glow"]), QColor(PALETTE["primary_blue"])

        grad = QLinearGradient(0.0, 0.0, w, 0.0)
        grad.setColorAt(0.0, c1)
        grad.setColorAt(0.5, c2)
        grad.setColorAt(1.0, c1)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(grad)

        center_idx = (count - 1) / 2.0
        for i in range(count):
            dist_factor = 1.0 - (abs(i - center_idx) / max(1.0, center_idx)) * 0.55
            if self._phase == "listening":
                wave = 0.5 + 0.5 * math.sin(self._tick * 1.4 + i * 0.65)
                amp = max(0.14, (0.18 + 0.82 * self._level) * (0.55 + 0.45 * wave) * dist_factor)
            elif self._phase == "speaking":
                wave = 0.5 + 0.5 * math.sin(self._tick * 1.8 + i * 0.75)
                amp = (0.22 + 0.68 * wave) * dist_factor
            elif self._phase == "processing":
                wave = 0.5 + 0.5 * math.sin(self._tick * 1.2 - i * 0.45)
                amp = (0.2 + 0.45 * wave) * dist_factor
            else:
                amp = 0.14 * dist_factor

            bar_h = max(4.0, h * amp)
            x = i * (bar_w + gap)
            y = mid_y - bar_h / 2.0
            painter.drawRoundedRect(QRectF(x, y, bar_w, bar_h), 2.0, 2.0)


class VoiceVisualizerWidget(QFrame):
    """Compact futuristic voice waveform & live listening/speaking status strip."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("InnerCard")

        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 6, 12, 6)
        layout.setSpacing(12)

        self.status_badge = QLabel("IDLE")
        self.status_badge.setStyleSheet(
            f"color: {PALETTE['text_secondary']}; font-size: 11px; font-weight: 700; letter-spacing: 0.9px; min-width: 120px;"
        )
        self.waveform = _WaveformBars(self)
        self.detail_label = QLabel("Say 'Hey ORBIT' or click Start Talking.")
        self.detail_label.setObjectName("SecondaryText")
        self.detail_label.setWordWrap(False)

        layout.addWidget(self.status_badge)
        layout.addWidget(self.waveform, stretch=1)
        layout.addWidget(self.detail_label)

    def set_audio_level(self, level: float) -> None:
        self.waveform.set_level(level)

    def set_voice_phase(self, phase: str, detail: str = "") -> None:
        self.waveform.set_phase(phase)
        labels = {
            "idle": ("IDLE", PALETTE["text_secondary"]),
            "wake_standby": ("STANDBY", PALETTE["primary_blue"]),
            "wake_detected": ("WAKE DETECTED", PALETTE["cyan"]),
            "listening": ("LISTENING", PALETTE["cyan"]),
            "processing": ("PROCESSING", PALETTE["primary_blue"]),
            "speaking": ("ORBIT SPEAKING", PALETTE["cyan"]),
            "playback_finishing": ("ORBIT SPEAKING", PALETTE["cyan"]),
            "completed": ("IDLE", PALETTE["text_secondary"]),
            "offline": ("OFFLINE", PALETTE["warning"]),
            "error": ("VOICE ERROR", PALETTE["error"]),
        }
        badge_text, color = labels.get(phase, ("IDLE", PALETTE["text_secondary"]))
        self.status_badge.setText(badge_text)
        self.status_badge.setStyleSheet(
            f"color: {color}; font-size: 11px; font-weight: 700; letter-spacing: 0.9px; min-width: 120px;"
        )
        if detail:
            self.detail_label.setText(detail)

    def set_animations_enabled(self, enabled: bool) -> None:
        self.waveform.set_animations_enabled(enabled)

    def shutdown(self) -> None:
        self.waveform.stop()
