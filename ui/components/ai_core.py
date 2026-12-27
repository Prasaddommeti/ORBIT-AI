"""Animated holographic AI Core widget for ORBIT AI (Part 2 upgraded)."""

from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QConicalGradient, QLinearGradient, QPainter, QPaintEvent, QPen, QRadialGradient
from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

from core.state import STATE_METADATA, AppState
from ui.theme import PALETTE


class _OrbitalCanvas(QWidget):
    """Custom QPainter canvas rendering ORBIT AI's multi-ring holographic core and particles."""

    _PARTICLE_SEEDS = [
        (i * 22.5, 0.24 + (i % 4) * 0.045, 0.6 + (i % 3) * 0.35, 1.8 + (i % 3) * 0.7)
        for i in range(16)
    ]

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._angle_outer = 0.0
        self._angle_mid = 90.0
        self._angle_inner = 180.0
        self._pulse_phase = 0.0
        self._completed_flash = 0.0
        self._state = AppState.INITIALIZING
        self._animations_enabled = True
        self._paused = False
        self.setMinimumSize(210, 210)

        self._timer = QTimer(self)
        self._timer.setInterval(33)  # ~30 FPS for fluid motion with low CPU usage
        self._timer.timeout.connect(self._advance_animation)
        self._sync_timer()

    @property
    def state(self) -> AppState:
        return self._state

    @property
    def is_animating(self) -> bool:
        return self._timer.isActive()

    def set_state(self, state: AppState) -> None:
        """Update core state and trigger brief completion bloom when entering COMPLETED."""
        self._state = state
        if state == AppState.COMPLETED:
            self._completed_flash = 1.0
        self.update()

    def set_animations_enabled(self, enabled: bool) -> None:
        """Enable or disable animations from user settings."""
        self._animations_enabled = enabled
        self._sync_timer()
        self.update()

    def set_paused(self, paused: bool) -> None:
        """Pause or resume animation timer (e.g., when window is minimized)."""
        self._paused = paused
        self._sync_timer()

    def _sync_timer(self) -> None:
        should_run = self._animations_enabled and not self._paused
        if should_run and not self._timer.isActive():
            self._timer.start()
        elif not should_run and self._timer.isActive():
            self._timer.stop()

    def stop_animation(self) -> None:
        """Stop the animation timer cleanly before shutdown."""
        self._paused = True
        if self._timer.isActive():
            self._timer.stop()

    def _state_colors(self) -> tuple[QColor, QColor]:
        """Return (primary_ring_color, accent_glow_color) using the official logo white, pink & purple-gold palette."""
        if self._state == AppState.LISTENING:
            return QColor("#FFA87A"), QColor("#F4F4F4")
        if self._state == AppState.THINKING:
            return QColor("#81349A"), QColor("#A96977")
        if self._state == AppState.EXECUTING:
            return QColor("#A96977"), QColor("#E2B445")
        if self._state == AppState.WAITING_FOR_APPROVAL:
            return QColor("#E2B445"), QColor("#F4F4F4")
        if self._state == AppState.COMPLETED:
            return QColor("#F4F4F4"), QColor("#FFA87A")
        if self._state == AppState.ERROR:
            return QColor("#FF5C7A"), QColor("#FF8AA0")
        # IDLE / INITIALIZING: exact logo pink-violet & white accents
        return QColor("#A96977"), QColor("#F4F4F4")

    def _speed_multiplier(self) -> float:
        if self._state == AppState.THINKING:
            return 2.6
        if self._state == AppState.EXECUTING:
            return 3.1
        if self._state == AppState.LISTENING:
            return 1.6
        if self._state == AppState.WAITING_FOR_APPROVAL:
            return 1.3
        if self._state == AppState.ERROR:
            return 1.8
        return 1.0

    def _advance_animation(self) -> None:
        speed = self._speed_multiplier()
        self._angle_outer = (self._angle_outer + 0.85 * speed) % 360.0
        self._angle_mid = (self._angle_mid - 1.25 * speed) % 360.0
        self._angle_inner = (self._angle_inner + 1.65 * speed) % 360.0
        self._pulse_phase = (self._pulse_phase + 0.08 * speed) % (2.0 * math.pi)
        if self._completed_flash > 0.0:
            self._completed_flash = max(0.0, self._completed_flash - 0.045)
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        size = min(self.width(), self.height())
        center = QPointF(self.width() / 2.0, self.height() / 2.0)
        pulse = 0.5 + 0.5 * math.sin(self._pulse_phase)
        primary, accent = self._state_colors()

        # 1. Outer ambient radial aura
        aura_scale = 0.46 + (0.03 * pulse if self._state == AppState.LISTENING else 0.018 * pulse)
        aura_radius = size * aura_scale
        aura = QRadialGradient(center, aura_radius)
        aura_alpha = 115 if self._state in {AppState.LISTENING, AppState.EXECUTING} else 85
        aura.setColorAt(0.0, QColor(accent.red(), accent.green(), accent.blue(), aura_alpha))
        aura.setColorAt(0.55, QColor(primary.red(), primary.green(), primary.blue(), 42))
        aura.setColorAt(1.0, QColor(7, 6, 9, 0))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(aura)
        painter.drawEllipse(center, aura_radius, aura_radius)

        # 2. State-specific pulse / completion ripple ring
        if self._state in {AppState.LISTENING, AppState.WAITING_FOR_APPROVAL, AppState.ERROR}:
            ripple_r = size * (0.20 + 0.24 * ((self._pulse_phase / (2.0 * math.pi)) % 1.0))
            ripple_alpha = int(170 * (1.0 - ((self._pulse_phase / (2.0 * math.pi)) % 1.0)))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(accent.red(), accent.green(), accent.blue(), ripple_alpha), 2.0))
            painter.drawEllipse(center, ripple_r, ripple_r)
        elif self._state == AppState.COMPLETED and self._completed_flash > 0.0:
            bloom_r = size * (0.18 + 0.26 * (1.0 - self._completed_flash))
            bloom_alpha = int(210 * self._completed_flash)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(245, 224, 165, bloom_alpha), 2.8))
            painter.drawEllipse(center, bloom_r, bloom_r)

        # 3. Subtle reference orbit ring
        outer_r = size * 0.40
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor(PALETTE["border_glow"]), 1.3))
        painter.drawEllipse(center, outer_r, outer_r)

        # 4. Outer rotating gradient ring
        outer_rect = QRectF(center.x() - outer_r, center.y() - outer_r, outer_r * 2, outer_r * 2)
        conical = QConicalGradient(center, self._angle_outer)
        conical.setColorAt(0.0, accent)
        conical.setColorAt(0.35, primary)
        conical.setColorAt(0.75, QColor(primary.red(), primary.green(), primary.blue(), 25))
        conical.setColorAt(1.0, accent)
        painter.setPen(QPen(conical, 3.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.drawArc(outer_rect, int(self._angle_outer * 16), 110 * 16)
        painter.drawArc(outer_rect, int((self._angle_outer + 180) * 16), 110 * 16)

        # 5. Mid counter-rotating segmented orbital ring
        mid_r = size * 0.32
        mid_rect = QRectF(center.x() - mid_r, center.y() - mid_r, mid_r * 2, mid_r * 2)
        painter.setPen(QPen(primary, 2.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.drawArc(mid_rect, int(self._angle_mid * 16), 85 * 16)
        painter.drawArc(mid_rect, int((self._angle_mid + 180) * 16), 85 * 16)

        # 6. Inner fast energy ring (official white & pink-peach shimmer)
        inner_r = size * 0.23
        inner_rect = QRectF(center.x() - inner_r, center.y() - inner_r, inner_r * 2, inner_r * 2)
        painter.setPen(QPen(QColor(244, 244, 244, 210), 1.9, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.drawArc(inner_rect, int(self._angle_inner * 16), 70 * 16)
        painter.setPen(QPen(QColor(255, 168, 122, 200), 1.9, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.drawArc(inner_rect, int((self._angle_inner + 120) * 16), 55 * 16)
        painter.setPen(QPen(QColor(169, 105, 119, 215), 1.9, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.drawArc(inner_rect, int((self._angle_inner + 240) * 16), 55 * 16)

        # 7. Subtle orbiting micro-particles
        painter.setPen(Qt.PenStyle.NoPen)
        for base_deg, r_factor, p_speed, radius in self._PARTICLE_SEEDS:
            theta = math.radians(base_deg + self._angle_outer * p_speed)
            dist = size * r_factor
            px = center.x() + dist * math.cos(theta)
            py = center.y() + dist * math.sin(theta)
            alpha = int(110 + 95 * (0.5 + 0.5 * math.sin(self._pulse_phase + base_deg)))
            painter.setBrush(QColor(accent.red(), accent.green(), accent.blue(), alpha))
            painter.drawEllipse(QPointF(px, py), radius, radius)

        # 8. Primary orbiting node on outer ring
        node_rad = math.radians(-self._angle_outer)
        node_pos = QPointF(
            center.x() + outer_r * math.cos(node_rad),
            center.y() + outer_r * math.sin(node_rad),
        )
        painter.setBrush(accent)
        painter.drawEllipse(node_pos, 4.4, 4.4)

        # 9. Central sphere matching the exact logo 'O' (purple -> pink-rose -> gold inside a crisp white ring)
        core_r = size * (0.145 + 0.012 * pulse)
        core_grad = QLinearGradient(
            QPointF(center.x(), center.y() - core_r),
            QPointF(center.x(), center.y() + core_r),
        )
        core_grad.setColorAt(0.0, QColor("#81349A"))
        core_grad.setColorAt(0.32, QColor("#A96977"))
        core_grad.setColorAt(0.62, QColor("#C18A62"))
        core_grad.setColorAt(0.84, QColor("#E2B445"))
        core_grad.setColorAt(1.0, QColor("#EDC33C"))
        painter.setBrush(core_grad)
        painter.setPen(QPen(QColor("#F4F4F4"), max(2.6, size * 0.018)))
        painter.drawEllipse(center, core_r, core_r)


class AICoreWidget(QWidget):
    """Central AI Core panel with animated holographic core and state labels."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(8)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.canvas = _OrbitalCanvas(self)
        self.state_label = QLabel("INITIALIZING")
        self.state_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.state_label.setStyleSheet(
            "color: #F4F4F4; font-size: 14px; font-weight: 700; letter-spacing: 2px;"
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
        if state == AppState.ERROR:
            color = PALETTE["error"]
        elif state == AppState.WAITING_FOR_APPROVAL:
            color = PALETTE["warning"]
        elif state in {AppState.LISTENING, AppState.EXECUTING, AppState.COMPLETED}:
            color = "#FFA87A"
        else:
            color = "#F4F4F4"
        self.state_label.setStyleSheet(
            f"color: {color}; font-size: 14px; font-weight: 700; letter-spacing: 2px;"
        )
        self.subtitle_label.setText(message)

    def set_animations_enabled(self, enabled: bool) -> None:
        """Toggle core orbital animations."""
        self.canvas.set_animations_enabled(enabled)

    def set_paused(self, paused: bool) -> None:
        """Pause or resume animations when window visibility changes."""
        self.canvas.set_paused(paused)

    def shutdown(self) -> None:
        """Stop internal timers cleanly."""
        self.canvas.stop_animation()
