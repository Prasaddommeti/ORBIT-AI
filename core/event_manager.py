"""PySide6 signal-based event bus for decoupling ORBIT AI components."""

from __future__ import annotations

from PySide6.QtCore import QObject, Signal


class EventManager(QObject):
    """Central Qt signal hub connecting application core and UI views."""

    state_changed = Signal(str, str)  # (state_value, status_message)
    activity_recorded = Signal(dict)
    conversation_updated = Signal(dict)
    conversation_cleared = Signal()
    notification_raised = Signal(str, str)  # (level, message)
    navigation_requested = Signal(str)  # (section_id)
    settings_updated = Signal(dict)
    system_health_updated = Signal(dict)
    startup_completed = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
