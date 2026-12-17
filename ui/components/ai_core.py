"""Animated holographic AI Core widget for ORBIT AI."""

from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QConicalGradient, QPainter, QPaintEvent, QPen, QRadialGradient
from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

from core.state import STATE_METADATA, AppState
from ui.theme import PALETTE


class _OrbitalCanvas(QWidget):
    """Custom QPainter canvas rendering ORBIT AI's glowing orbital rings and core."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._angle_outer = 0.0
        self._angle_inner = 180.0
        self._pulse_phase = 0.0
        self._state = AppState.INITIALIZING
        self.setMinimumSize(210, 210)

        self._timer = QTimer(self)
        self._timer.setInterval(33)  # ~30 FPS for smooth, low-CPU animation
        self._timer.timeout.connect(self._advance_animation)
        self._timer.start()

    def set_state(self, state: AppState) -> None:
        """Adjust core visual intensity based on application state."""
        self._state = state
        self.update()

    def stop_animation(self) -> None:
        """Stop the animation timer cleanly before shutdown."""
        if self._timer.isActive():
            self._timer.stop()

    def _advance_animation(self) -> None:
        speed_multiplier = 2.2 if self._state == AppState.THINKING else 1.0
        self._angle_outer = (self._angle_outer + 0.9 * speed_multiplier) % 360.0
        self._angle_inner = (self._angle_inner - 1.4 * speed_multiplier) % 360.0
        self._pulse_phase = (self._pulse_phase + 0.07 * speed_multiplier) % (2.0 * math.pi)
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        size = min(self.width(), self.height())
        center = QPointF(self.width() / 2.0, self.height() / 2.0)
        pulse = 0.5 + 0.5 * math.sin(self._pulse_phase)

        primary_blue = QColor(PALETTE["primary_blue"])
        cyan = QColor(PALETTE["cyan"])
        if self._state == AppState.ERROR:
            accent = QColor(PALETTE["error"])
        elif self._state == AppState.THINKING:
            accent = QColor("#4CE8FF")
        else:
            accent = cyan

        # Outer radial aura
        aura_radius = size * (0.44 + 0.02 * pulse)
        aura = QRadialGradient(center, aura_radius)
        aura.setColorAt(0.0, QColor(accent.red(), accent.green(), accent.blue(), 85))
        aura.setColorAt(0.55, QColor(primary_blue.red(), primary_blue.green(), primary_blue.blue(), 35))
        aura.setColorAt(1.0, QColor(8, 13, 24, 0))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(aura)
        painter.drawEllipse(center, aura_radius, aura_radius)

        # Static reference orbit ring
        outer_r = size * 0.39
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor(PALETTE["border_glow"]), 1.5))
        painter.drawEllipse(center, outer_r, outer_r)

        # Rotating outer orbital gradient arcs
        outer_rect = QRectF(center.x() - outer_r, center.y() - outer_r, outer_r * 2, outer_r * 2)
        conical = QConicalGradient(center, self._angle_outer)
        conical.setColorAt(0.0, accent)
        conical.setColorAt(0.35, primary_blue)
        conical.setColorAt(0.75, QColor(36, 107, 253, 25))
        conical.setColorAt(1.0, accent)
        painter.setPen(QPen(conical, 3.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.drawArc(outer_rect, int(self._angle_outer * 16), 115 * 16)
        painter.drawArc(outer_rect, int((self._angle_outer + 180) * 16), 115 * 16)

        # Counter-rotating inner orbital ring
        inner_r = size * 0.28
        inner_rect = QRectF(center.x() - inner_r, center.y() - inner_r, inner_r * 2, inner_r * 2)
        painter.setPen(QPen(primary_blue, 2.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.drawArc(inner_rect, int(self._angle_inner * 16), 95 * 16)
        painter.drawArc(inner_rect, int((self._angle_inner + 180) * 16), 95 * 16)

        # Orbiting cyan node
        node_rad = math.radians(-self._angle_outer)
        node_pos = QPointF(
            center.x() + outer_r * math.cos(node_rad),
            center.y() + outer_r * math.sin(node_rad),
        )
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(accent)
        painter.drawEllipse(node_pos, 4.2, 4.2)

        # Glowing central nucleus
        core_r = size * (0.145 + 0.012 * pulse)
        core_grad = QRadialGradient(center, core_r)
        core_grad.setColorAt(0.0, QColor("#FFFFFF"))
        core_grad.setColorAt(0.38, accent)
        core_grad.setColorAt(0.85, primary_blue)
        core_grad.setColorAt(1.0, QColor(16, 24, 39, 210))
        painter.setBrush(core_grad)
        painter.setPen(QPen(accent, 1.5))
        painter.drawEllipse(center, core_r, core_r)


class AICoreWidget(QWidget):
    """Central AI Core panel with animated holographic core and status labels."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.canvas = _OrbitalCanvas(self)
        self.state_label = QLabel("INITIALIZING")
        self.state_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.state_label.setStyleSheet(
            f"color: {PALETTE['cyan']}; font-size: 14px; font-weight: 700; letter-spacing: 2px;"
        )

        self.subtitle_label = QLabel(STATE_METADATA[AppState.INITIALIZING].default_message)
        self.subtitle_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.subtitle_label.setWordWrap(True)
        self.subtitle_label.setObjectName("SecondaryText")

        layout.addWidget(self.canvas, stretch=1, alignment=Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.state_label)
        layout.addWidget(self.subtitle_label)

    def update_state(self, state: AppState, message: str) -> None:
        """Update the core animation state and displayed status text."""
        self.canvas.set_state(state)
        meta = STATE_METADATA[state]
        self.state_label.setText(meta.label)
        color = PALETTE["error"] if state == AppState.ERROR else PALETTE["cyan"]
        self.state_label.setStyleSheet(
            f"color: {color}; font-size: 14px; font-weight: 700; letter-spacing: 2px;"
        )
        self.subtitle_label.setText(message)

    def shutdown(self) -> None:
        """Stop internal timers cleanly."""
        self.canvas.stop_animation()
