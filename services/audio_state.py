"""Thread-safe voice audio lifecycle coordinator preventing speaker self-interruption."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from enum import Enum


class AudioPhase(str, Enum):
    """Canonical audio pipeline phases across Gemini Live and Classic Voice."""

    IDLE = "idle"
    WAKE_STANDBY = "wake_standby"
    LISTENING = "listening"
    PROCESSING = "processing"
    SPEAKING = "speaking"
    PLAYBACK_FINISHING = "playback_finishing"
    COMPLETED = "completed"
    ERROR = "error"


@dataclass(frozen=True, slots=True)
class AudioSnapshot:
    """Thread-safe point-in-time snapshot of audio coordination metrics."""

    phase: AudioPhase
    mic_muted: bool
    tail_delay_ms: int
    voice_barge_in_enabled: bool
    blocked_echo_frames: int
    last_resume_delay_ms: float


class AudioStateCoordinator:
    """Coordinates speaker playback, configurable tail delay, and microphone gating safely across threads."""

    def __init__(
        self,
        tail_delay_ms: int = 400,
        voice_barge_in_enabled: bool = False,
    ) -> None:
        self._lock = threading.RLock()
        self._phase = AudioPhase.IDLE
        self._tail_delay_ms = self.clamp_tail_delay_ms(tail_delay_ms)
        self._voice_barge_in_enabled = bool(voice_barge_in_enabled)
        self._speaking_started_mono = 0.0
        self._playback_ended_mono = 0.0
        self._finishing_until_mono = 0.0
        self._last_resume_delay_ms = 0.0
        self._blocked_echo_frames = 0

    @staticmethod
    def clamp_tail_delay_ms(value: int) -> int:
        return max(150, min(1500, int(value)))

    @property
    def phase(self) -> AudioPhase:
        with self._lock:
            return self._phase

    @property
    def tail_delay_ms(self) -> int:
        with self._lock:
            return self._tail_delay_ms

    @property
    def voice_barge_in_enabled(self) -> bool:
        with self._lock:
            return self._voice_barge_in_enabled

    def configure(
        self,
        tail_delay_ms: int | None = None,
        voice_barge_in_enabled: bool | None = None,
    ) -> None:
        with self._lock:
            if tail_delay_ms is not None:
                self._tail_delay_ms = self.clamp_tail_delay_ms(tail_delay_ms)
            if voice_barge_in_enabled is not None:
                self._voice_barge_in_enabled = bool(voice_barge_in_enabled)

    def transition(self, new_phase: AudioPhase | str) -> AudioPhase:
        target = AudioPhase(new_phase)
        with self._lock:
            self._phase = target
            if target in {AudioPhase.IDLE, AudioPhase.LISTENING, AudioPhase.WAKE_STANDBY}:
                self._finishing_until_mono = 0.0
            return self._phase

    def enter_speaking(self) -> AudioPhase:
        now = time.monotonic()
        with self._lock:
            self._phase = AudioPhase.SPEAKING
            self._speaking_started_mono = now
            self._finishing_until_mono = 0.0
            return self._phase

    def enter_playback_finishing(self) -> float:
        """Transition from SPEAKING -> PLAYBACK_FINISHING; returns configured delay seconds."""
        now = time.monotonic()
        with self._lock:
            delay_s = self._tail_delay_ms / 1000.0
            self._phase = AudioPhase.PLAYBACK_FINISHING
            self._playback_ended_mono = now
            self._finishing_until_mono = now + delay_s
            return delay_s

    def remaining_tail_sec(self) -> float:
        with self._lock:
            if self._phase != AudioPhase.PLAYBACK_FINISHING:
                return 0.0
            return max(0.0, self._finishing_until_mono - time.monotonic())

    def finish_tail_to(self, next_phase: AudioPhase = AudioPhase.LISTENING) -> tuple[bool, float]:
        """Attempt transition out of PLAYBACK_FINISHING once tail delay has elapsed."""
        now = time.monotonic()
        with self._lock:
            if self._phase != AudioPhase.PLAYBACK_FINISHING:
                return False, 0.0
            if now + 0.005 < self._finishing_until_mono:
                return False, max(0.0, self._finishing_until_mono - now)
            resume_ms = (now - self._playback_ended_mono) * 1000.0 if self._playback_ended_mono > 0 else float(self._tail_delay_ms)
            self._last_resume_delay_ms = round(resume_ms, 2)
            self._finishing_until_mono = 0.0
            self._phase = next_phase
            return True, self._last_resume_delay_ms

    def interrupt_to_listening(self) -> AudioPhase:
        """Immediately cancel speaking/tail guard on intentional user interruption."""
        with self._lock:
            self._finishing_until_mono = 0.0
            self._phase = AudioPhase.LISTENING
            return self._phase

    def should_gate_mic_audio(self) -> tuple[bool, bool]:
        """Return (mute_completely, allow_headphone_barge_in) for current audio state."""
        with self._lock:
            now = time.monotonic()
            if self._phase == AudioPhase.PLAYBACK_FINISHING:
                if now < self._finishing_until_mono:
                    return True, False
                return False, False
            if self._phase == AudioPhase.SPEAKING:
                if self._voice_barge_in_enabled:
                    return False, True
                return True, False
            return False, False

    def record_blocked_echo_frame(self) -> None:
        with self._lock:
            self._blocked_echo_frames += 1

    def snapshot(self) -> AudioSnapshot:
        with self._lock:
            muted, _ = self.should_gate_mic_audio()
            return AudioSnapshot(
                phase=self._phase,
                mic_muted=muted,
                tail_delay_ms=self._tail_delay_ms,
                voice_barge_in_enabled=self._voice_barge_in_enabled,
                blocked_echo_frames=self._blocked_echo_frames,
                last_resume_delay_ms=self._last_resume_delay_ms,
            )
