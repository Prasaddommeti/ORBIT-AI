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
    wake_word_mode_changed = Signal(bool)
    voice_text_ready = Signal(str)  # recognized speech inserted into input field
    voice_partial_text_ready = Signal(str)  # live incremental speech transcript while user speaks
    conversation_session_started = Signal(str)  # new session_id
    ai_stream_started = Signal(dict)  # initial placeholder entry {id, role, content, created_at}
    ai_stream_chunk = Signal(str, str)  # (message_id, delta_text)
    ai_stream_finished = Signal(str, str)  # (message_id, full_text)
    ai_stream_cancelled = Signal(str, str)  # (message_id, partial_text)
    memories_updated = Signal(list)
    window_activate_requested = Signal()
    agent_status_changed = Signal(dict)  # live DesktopAgentService snapshot
    startup_completed = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
