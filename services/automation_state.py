"""Canonical automation execution state enum shared by desktop and terminal services."""

from __future__ import annotations

from enum import Enum


class AutomationState(str, Enum):
    """Canonical verification-aware execution states for desktop & terminal automation."""

    IDLE = "IDLE"
    EXECUTING = "EXECUTING"
    SUCCESS = "SUCCESS"
    FAILED = "FAILED"
