"""Live Execution Overlay bar and optional non-focus-stealing floating mini-HUD for ORBIT AI."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ui.theme import PALETTE

_PHASE_STYLES: dict[str, tuple[str, str]] = {
    "idle": ("IDLE", PALETTE["text_secondary"]),
    "observing": ("OBSERVING", "#38BDF8"),
    "detecting": ("DETECTING", "#818CF8"),
    "grounding": ("GROUNDING", "#A855F7"),
    "thinking": ("THINKING", PALETTE["primary_blue"]),
    "executing": ("EXECUTING", PALETTE["cyan"]),
    "verifying": ("VERIFYING", "#22C55E"),
    "waiting_approval": ("APPROVAL NEEDED", PALETTE["warning"]),
    "paused_user_input": ("USER CONTROL", PALETTE["warning"]),
    "completed": ("COMPLETED", "#22C55E"),
    "cancelled": ("STOPPED", PALETTE["error"]),
    "failed": ("FAILED", PALETTE["error"]),
}

_ACTIVE_PHASES = frozenset(
    {"observing", "detecting", "grounding", "thinking", "executing", "verifying", "waiting_approval", "paused_user_input"}
)


def _badge_css(color: str) -> str:
    return (
        f"color: {color}; font-size: 10px; font-weight: 800; letter-spacing: 0.9px; "
        f"background-color: {PALETTE['bg_primary']}; border: 1px solid {color}; "
        "border-radius: 7px; padding: 3px 9px;"
    )


class FloatingAgentHUD(QFrame):
    """Frameless always-on-top mini overlay that never steals focus from the target app."""

    stop_requested = Signal()
    take_control_requested = Signal()
    restore_main_requested = Signal()

    def __init__(self) -> None:
        super().__init__(
            None,
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setObjectName("FloatingAgentHUD")
        self.setFixedWidth(360)
        self.setStyleSheet(
            f"QFrame#FloatingAgentHUD {{"
            f"  background-color: {PALETTE['hud_bg_rgba']};"
            f"  border: 1px solid {PALETTE['cyan']};"
            f"  border-radius: 12px;"
            f"}}"
            f"QLabel {{ color: {PALETTE['text_main']}; font-family: 'Segoe UI', sans-serif; }}"
        )

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 9, 12, 9)
        layout.setSpacing(6)

        top = QHBoxLayout()
        top.setSpacing(8)
        self.phase_badge = QLabel("OBSERVING")
        self.phase_badge.setStyleSheet(_badge_css(PALETTE["cyan"]))
        self.goal_label = QLabel("ORBIT Agent")
        self.goal_label.setStyleSheet("font-size: 12px; font-weight: 700;")
        self.goal_label.setMaximumWidth(210)
        top.addWidget(self.phase_badge)
        top.addWidget(self.goal_label, stretch=1)
        layout.addLayout(top)

        self.step_label = QLabel("Preparing...")
        self.step_label.setStyleSheet(f"color: {PALETTE['text_secondary']}; font-size: 11px;")
        self.step_label.setWordWrap(True)
        layout.addWidget(self.step_label)

        btns = QHBoxLayout()
        btns.setSpacing(6)
        self.take_control_btn = QPushButton("Take Control")
        self.take_control_btn.setObjectName("SecondaryIconButton")
        self.take_control_btn.clicked.connect(self.take_control_requested.emit)

        self.show_main_btn = QPushButton("ORBIT")
        self.show_main_btn.setObjectName("SecondaryIconButton")
        self.show_main_btn.clicked.connect(self.restore_main_requested.emit)

        self.stop_btn = QPushButton("Stop")
        self.stop_btn.setObjectName("DangerOutlineButton")
        self.stop_btn.clicked.connect(self.stop_requested.emit)

        btns.addWidget(self.take_control_btn)
        btns.addWidget(self.show_main_btn)
        btns.addStretch(1)
        btns.addWidget(self.stop_btn)
        layout.addLayout(btns)

    def position_top_right(self) -> None:
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            return
        geom = screen.availableGeometry()
        self.adjustSize()
        x = geom.right() - self.width() - 18
        y = geom.top() + 18
        self.move(max(geom.left(), x), max(geom.top(), y))

    def apply_snapshot(self, snap: dict[str, Any]) -> None:
        phase = str(snap.get("phase", "idle")).lower()
        label_text, color = _PHASE_STYLES.get(phase, ("IDLE", PALETTE["text_secondary"]))
        self.phase_badge.setText(label_text)
        self.phase_badge.setStyleSheet(_badge_css(color))
        goal = str(snap.get("goal", "") or "Desktop Agent")
        self.goal_label.setText(goal if len(goal) <= 36 else goal[:33] + "...")
        step = str(snap.get("active_step_label", "") or snap.get("status_detail", "") or "")
        self.step_label.setText(step if len(step) <= 110 else step[:107] + "...")
        active = phase in _ACTIVE_PHASES
        self.stop_btn.setEnabled(active)
        self.take_control_btn.setEnabled(active and phase != "paused_user_input")


class ExecutionOverlayBar(QFrame):
    """Compact inline execution overlay displaying live agent task, step, status, and controls."""

    stop_requested = Signal()
    take_control_requested = Signal()
    resume_requested = Signal()
    redirect_requested = Signal(str)
    hud_toggle_requested = Signal(bool)
    dismiss_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("ExecutionOverlayBar")
        self.setStyleSheet(
            f"QFrame#ExecutionOverlayBar {{"
            f"  background-color: {PALETTE['bg_elevated']};"
            f"  border-bottom: 1px solid {PALETTE['primary_blue']};"
            f"}}"
        )
        self._hud_enabled = False
        self._current_phase = "idle"
        self.setVisible(False)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 7, 16, 7)
        outer.setSpacing(6)

        row1 = QHBoxLayout()
        row1.setSpacing(10)

        self.phase_badge = QLabel("IDLE")
        self.phase_badge.setStyleSheet(_badge_css(PALETTE["cyan"]))
        row1.addWidget(self.phase_badge)

        info_col = QVBoxLayout()
        info_col.setSpacing(1)
        self.task_label = QLabel("No active desktop task")
        self.task_label.setStyleSheet(f"color: {PALETTE['text_main']}; font-size: 12px; font-weight: 700;")
        self.step_label = QLabel("")
        self.step_label.setStyleSheet(f"color: {PALETTE['text_secondary']}; font-size: 11px;")
        info_col.addWidget(self.task_label)
        info_col.addWidget(self.step_label)
        row1.addLayout(info_col, stretch=1)

        self.latency_label = QLabel("")
        self.latency_label.setStyleSheet(
            f"color: {PALETTE['text_muted']}; font-size: 10px; font-family: Consolas, monospace;"
        )
        row1.addWidget(self.latency_label)

        self.redirect_btn = QPushButton("Redirect")
        self.redirect_btn.setObjectName("SecondaryIconButton")
        self.redirect_btn.setToolTip("Redirect the running task to a new goal")
        self.redirect_btn.clicked.connect(self._toggle_redirect_input)
        row1.addWidget(self.redirect_btn)

        self.hud_btn = QPushButton("Mini HUD")
        self.hud_btn.setObjectName("SecondaryIconButton")
        self.hud_btn.setCheckable(True)
        self.hud_btn.setToolTip("Show compact always-on-top overlay while ORBIT controls another app")
        self.hud_btn.toggled.connect(self._on_hud_toggled)
        row1.addWidget(self.hud_btn)

        self.take_control_btn = QPushButton("Take Control")
        self.take_control_btn.setObjectName("SecondaryIconButton")
        self.take_control_btn.setToolTip("Pause automation immediately and keep manual control")
        self.take_control_btn.clicked.connect(self.take_control_requested.emit)
        row1.addWidget(self.take_control_btn)

        self.resume_btn = QPushButton("Resume")
        self.resume_btn.setObjectName("PrimaryButton")
        self.resume_btn.setVisible(False)
        self.resume_btn.clicked.connect(self.resume_requested.emit)
        row1.addWidget(self.resume_btn)

        self.stop_btn = QPushButton("Stop")
        self.stop_btn.setObjectName("DangerOutlineButton")
        self.stop_btn.setToolTip("Stop current desktop task immediately")
        self.stop_btn.clicked.connect(self.stop_requested.emit)
        row1.addWidget(self.stop_btn)

        self.dismiss_btn = QPushButton("✕")
        self.dismiss_btn.setObjectName("SecondaryIconButton")
        self.dismiss_btn.setFixedWidth(28)
        self.dismiss_btn.setToolTip("Hide completed task overlay")
        self.dismiss_btn.setVisible(False)
        self.dismiss_btn.clicked.connect(self._dismiss)
        row1.addWidget(self.dismiss_btn)

        outer.addLayout(row1)

        # Optional inline redirect bar
        self.redirect_row = QWidget(self)
        red_layout = QHBoxLayout(self.redirect_row)
        red_layout.setContentsMargins(0, 0, 0, 0)
        red_layout.setSpacing(8)
        self.redirect_input = QLineEdit(self.redirect_row)
        self.redirect_input.setPlaceholderText("Redirect ORBIT to a new goal without losing context...")
        self.redirect_input.returnPressed.connect(self._submit_redirect)
        self.redirect_send_btn = QPushButton("Redirect Now")
        self.redirect_send_btn.setObjectName("PrimaryButton")
        self.redirect_send_btn.clicked.connect(self._submit_redirect)
        red_layout.addWidget(self.redirect_input, stretch=1)
        red_layout.addWidget(self.redirect_send_btn)
        self.redirect_row.setVisible(False)
        outer.addWidget(self.redirect_row)

    def _toggle_redirect_input(self) -> None:
        show = not self.redirect_row.isVisible()
        self.redirect_row.setVisible(show)
        if show:
            self.redirect_input.setFocus()

    def _submit_redirect(self) -> None:
        text = self.redirect_input.text().strip()
        if not text:
            return
        self.redirect_input.clear()
        self.redirect_row.setVisible(False)
        self.redirect_requested.emit(text)

    def _on_hud_toggled(self, checked: bool) -> None:
        self._hud_enabled = bool(checked)
        self.hud_toggle_requested.emit(self._hud_enabled)

    def _dismiss(self) -> None:
        self.setVisible(False)
        self.redirect_row.setVisible(False)
        self.dismiss_requested.emit()

    def apply_snapshot(self, snap: dict[str, Any]) -> None:
        phase = str(snap.get("phase", "idle")).lower()
        self._current_phase = phase
        if phase == "idle":
            self.setVisible(False)
            self.redirect_row.setVisible(False)
            return

        self.setVisible(True)
        badge_text, color = _PHASE_STYLES.get(phase, ("IDLE", PALETTE["text_secondary"]))
        self.phase_badge.setText(badge_text)
        self.phase_badge.setStyleSheet(_badge_css(color))

        goal = str(snap.get("goal", "") or "").strip()
        step_idx = int(snap.get("active_step_index", 0) or 0)
        total_steps = int(snap.get("total_steps", 0) or 0)
        prefix = f"Step {step_idx + 1}/{total_steps} · " if total_steps > 0 and phase in _ACTIVE_PHASES else ""
        self.task_label.setText(f"{prefix}{goal}" if goal else "Desktop Agent Task")

        step_label = str(snap.get("active_step_label", "") or "").strip()
        detail = str(snap.get("status_detail", "") or "").strip()
        if step_label and detail and step_label != detail:
            self.step_label.setText(f"{step_label} — {detail}")
        else:
            self.step_label.setText(step_label or detail)

        obs_ms = float(snap.get("last_observe_ms", 0.0) or 0.0)
        think_ms = float(snap.get("last_think_ms", 0.0) or 0.0)
        exec_ms = float(snap.get("last_execute_ms", 0.0) or 0.0)
        ver_ms = float(snap.get("last_verify_ms", 0.0) or 0.0)
        skipped = int(snap.get("skipped_frames", 0) or 0)
        parts: list[str] = []
        if obs_ms > 0:
            parts.append(f"obs {obs_ms:.0f}ms")
        if think_ms > 0:
            parts.append(f"plan {think_ms:.0f}ms")
        if exec_ms > 0:
            parts.append(f"exec {exec_ms:.0f}ms")
        if ver_ms > 0:
            parts.append(f"ver {ver_ms:.0f}ms")
        if skipped > 0:
            parts.append(f"skip {skipped}")
        self.latency_label.setText("  ·  ".join(parts))

        active = phase in _ACTIVE_PHASES
        paused_user = phase == "paused_user_input"
        self.take_control_btn.setVisible(active and not paused_user)
        self.resume_btn.setVisible(paused_user)
        self.redirect_btn.setVisible(active)
        self.stop_btn.setVisible(active)
        self.dismiss_btn.setVisible(not active)
        if not active:
            self.redirect_row.setVisible(False)
