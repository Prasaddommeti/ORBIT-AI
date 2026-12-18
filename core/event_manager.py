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
    voice_status_changed = Signal(str, str)  # (voice_phase, detail_message)
    voice_level_updated = Signal(float)  # normalized 0.0..1.0 microphone RMS
    voice_mode_changed = Signal(bool)
    voice_text_ready = Signal(str)  # recognized speech inserted into input field
    startup_completed = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
