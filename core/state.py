"""Application state definitions for ORBIT AI."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from services.automation_state import AutomationState


class AppState(str, Enum):
    """Canonical lifecycle and operational states for ORBIT AI."""

    INITIALIZING = "INITIALIZING"
    IDLE = "IDLE"
    LISTENING = "LISTENING"
    THINKING = "THINKING"
    EXECUTING = "EXECUTING"
    WAITING_FOR_APPROVAL = "WAITING_FOR_APPROVAL"
    COMPLETED = "COMPLETED"
    ERROR = "ERROR"


@dataclass(frozen=True, slots=True)
class StateMetadata:
    """Display metadata associated with an application state."""

    label: str
    default_message: str
    part1_active: bool


STATE_METADATA: dict[AppState, StateMetadata] = {
    AppState.INITIALIZING: StateMetadata(
        label="INITIALIZING",
        default_message="Starting ORBIT AI core services...",
        part1_active=True,
    ),
    AppState.IDLE: StateMetadata(
        label="ONLINE / IDLE",
        default_message="Core systems ready. Waiting for input.",
        part1_active=True,
    ),
    AppState.LISTENING: StateMetadata(
        label="LISTENING",
        default_message="Voice capture active (Part 3 module).",
        part1_active=False,
    ),
    AppState.THINKING: StateMetadata(
        label="THINKING",
        default_message="Processing input...",
        part1_active=True,
    ),
    AppState.EXECUTING: StateMetadata(
        label="EXECUTING",
        default_message="Running approved task (Part 5 module).",
        part1_active=False,
    ),
    AppState.WAITING_FOR_APPROVAL: StateMetadata(
        label="WAITING FOR APPROVAL",
        default_message="User confirmation required (Part 5 module).",
        part1_active=False,
    ),
    AppState.COMPLETED: StateMetadata(
        label="COMPLETED",
        default_message="Task completed.",
        part1_active=False,
    ),
    AppState.ERROR: StateMetadata(
        label="ERROR",
        default_message="A system error occurred. Check activity logs.",
        part1_active=True,
    ),
}
