"""Windows microphone enumeration and non-blocking PCM audio capture for ORBIT AI."""

from __future__ import annotations

import math
import threading
import time
from array import array
from collections import deque
from dataclasses import dataclass
from typing import Callable

from services.logging_service import get_logger

try:
    import sounddevice as sd
except ImportError:  # pragma: no cover - handled gracefully at runtime
    sd = None  # type: ignore[assignment]


SAMPLE_RATE = 16000
CHANNELS = 1
SAMPLE_WIDTH_BYTES = 2
BLOCK_FRAMES = 800  # 50 ms chunks at 16 kHz


class AudioDeviceError(RuntimeError):
    """Raised when a microphone device is unavailable, disconnected, or denied."""


@dataclass(frozen=True, slots=True)
class AudioDeviceInfo:
    """Metadata describing an available audio input device."""

    index: int
    name: str
    channels: int
    default_samplerate: float
    is_default: bool = False


@dataclass(frozen=True, slots=True)
class RecordingOutcome:
    """Result of a completed, stopped, or cancelled microphone capture."""

    audio_bytes: bytes
    sample_rate: int
    duration_sec: float
    peak_level: float
    cancelled: bool = False
    reason: str = "completed"


@dataclass(frozen=True, slots=True)
class MicrophoneTestResult:
    """Outcome of a quick live microphone verification check."""

    success: bool
    device_name: str
    peak_level: float
    message: str


def compute_pcm16_rms_level(pcm_bytes: bytes) -> float:
    """Return normalized RMS energy in [0.0, 1.0] for 16-bit signed PCM audio."""
    if len(pcm_bytes) < 2:
        return 0.0
    samples = array("h")
    samples.frombytes(pcm_bytes[: len(pcm_bytes) - (len(pcm_bytes) % 2)])
    if not samples:
        return 0.0
    mean_sq = sum(s * s for s in samples) / len(samples)
    rms = math.sqrt(mean_sq) / 32768.0
    # Boost perceptual curve slightly so normal speech hits ~0.25-0.85 cleanly
    return min(1.0, rms * 3.2)


def suppress_noise_pcm16(
    pcm_bytes: bytes,
    prev_in: int = 0,
    prev_out: float = 0.0,
    alpha: float = 0.96,
) -> tuple[bytes, int, float]:
    """Apply a stateful 1st-order high-pass filter (~105 Hz @ 16 kHz) to attenuate DC/hum/fan rumble."""
    usable_len = len(pcm_bytes) - (len(pcm_bytes) % 2)
    if usable_len <= 0:
        return b"", prev_in, prev_out
    samples = array("h")
    samples.frombytes(pcm_bytes[:usable_len])
    out = array("h", [0] * len(samples))
    x_prev = prev_in
    y_prev = prev_out
    for idx, x in enumerate(samples):
        y = alpha * (y_prev + x - x_prev)
        x_prev = x
        y_prev = y
        if y > 32767.0:
            out[idx] = 32767
        elif y < -32768.0:
            out[idx] = -32768
        else:
            out[idx] = int(y)
    return out.tobytes(), x_prev, y_prev


def normalize_speech_pcm16(
    pcm_bytes: bytes,
    gain_state: float = 1.0,
    target_rms: float = 4200.0,
    max_gain: float = 3.2,
) -> tuple[bytes, float]:
    """Smoothly normalize quiet speech PCM16 blocks toward target_rms for clearer Vosk decoding."""
    usable_len = len(pcm_bytes) - (len(pcm_bytes) % 2)
    if usable_len <= 0:
        return b"", gain_state
    samples = array("h")
    samples.frombytes(pcm_bytes[:usable_len])
    if not samples:
        return pcm_bytes, gain_state

    mean_sq = sum(s * s for s in samples) / len(samples)
    rms = math.sqrt(mean_sq)
    peak = max(abs(s) for s in samples)
    if rms < 180.0:
        next_gain = gain_state * 0.85 + 1.0 * 0.15
    else:
        desired = min(max_gain, target_rms / max(rms, 1.0))
        if peak > 0 and desired * peak > 30000.0:
            desired = max(1.0, 30000.0 / peak)
        desired = max(1.0, desired)
        next_gain = gain_state * 0.6 + desired * 0.4

    if abs(next_gain - 1.0) <= 0.08:
        return pcm_bytes[:usable_len], next_gain

    out = array("h", [0] * len(samples))
    for idx, x in enumerate(samples):
        scaled = int(x * next_gain)
        if scaled > 32767:
            out[idx] = 32767
        elif scaled < -32768:
            out[idx] = -32768
        else:
            out[idx] = scaled
    return out.tobytes(), next_gain


class AudioManager:
    """Manages microphone discovery, single-stream capture, and clean cancellation."""

    def __init__(self) -> None:
        self._logger = get_logger("audio_manager")
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._cancel_event = threading.Event()
        self._is_recording = False
        self._devices_cache: list[AudioDeviceInfo] | None = None
        self._devices_cache_mono = 0.0

    @property
    def is_available(self) -> bool:
        """Return True if sounddevice backend is importable."""
        return sd is not None

    @property
    def is_recording(self) -> bool:
        """Return True while a microphone capture stream is active."""
        return self._is_recording

    def invalidate_device_cache(self) -> None:
        """Clear cached audio input device enumeration (e.g., on disconnect)."""
        self._devices_cache = None
        self._devices_cache_mono = 0.0

    def list_input_devices(self, refresh: bool = False) -> list[AudioDeviceInfo]:
        """Return available Windows microphone input devices deduplicated by name."""
        if sd is None:
            return []
        now = time.monotonic()
        if (
            not refresh
            and self._devices_cache is not None
            and (now - self._devices_cache_mono) < 5.0
        ):
            return list(self._devices_cache)
        try:
            devices = sd.query_devices()
            default_in = sd.default.device[0] if sd.default.device else -1
            hostapis = sd.query_hostapis()
        except Exception as exc:
            self._logger.warning("Failed to query audio input devices: %s", exc)
            return []

        # Prefer MME/WASAPI host APIs and exclude noisy WDM-KS virtual pins
        preferred_names = {"Windows WASAPI", "MME", "Windows DirectSound"}
        virtual_aliases = {"Microsoft Sound Mapper - Input", "Primary Sound Capture Driver"}
        by_name: dict[str, tuple[int, AudioDeviceInfo]] = {}

        for idx, dev in enumerate(devices):
            max_in = int(dev.get("max_input_channels", 0))
            if max_in <= 0:
                continue
            name = str(dev.get("name", f"Microphone {idx}")).strip()
            if not name or name.endswith("()"):
                continue
            host_idx = int(dev.get("hostapi", 0))
            host_name = str(hostapis[host_idx].get("name", "")) if 0 <= host_idx < len(hostapis) else ""
            if host_name == "Windows WDM-KS":
                continue
            priority = 0 if host_name == "MME" else (1 if host_name in preferred_names else 2)
            info = AudioDeviceInfo(
                index=idx,
                name=name,
                channels=max_in,
                default_samplerate=float(dev.get("default_samplerate", SAMPLE_RATE)),
                is_default=(idx == default_in),
            )
            existing = by_name.get(name)
            if existing is None or priority < existing[0] or info.is_default:
                by_name[name] = (priority, info)

        result = [
            entry[1]
            for name, entry in by_name.items()
            if name not in virtual_aliases or len(by_name) <= 2
        ]
        result.sort(key=lambda d: (not d.is_default, d.name.lower()))
        self._devices_cache = list(result)
        self._devices_cache_mono = time.monotonic()
        return result

    def resolve_device(self, device_id: str = "") -> tuple[int | None, str]:
        """Resolve a saved microphone device name or index to a PortAudio device index."""
        devices = self.list_input_devices()
        if not devices:
            raise AudioDeviceError(
                "No microphone input devices detected. Connect a microphone and check Windows privacy permissions."
            )

        target = device_id.strip()
        if target:
            for dev in devices:
                if dev.name == target or str(dev.index) == target:
                    return dev.index, dev.name
            self._logger.warning(
                "Configured microphone '%s' was not found; falling back to default device.",
                target,
            )

        for dev in devices:
            if dev.is_default:
                return dev.index, dev.name
        return devices[0].index, devices[0].name

    def stop_recording(self) -> None:
        """Stop an active recording cleanly and keep captured audio for transcription."""
        self._stop_event.set()

    def cancel_recording(self) -> None:
        """Abort an active recording immediately and discard buffered audio."""
        self._cancel_event.set()
        self._stop_event.set()

    def record_utterance(
        self,
        device_id: str = "",
        max_duration_sec: float = 15.0,
        silence_timeout_sec: float = 0.50,
        initial_silence_timeout_sec: float = 7.0,
        auto_stop_on_silence: bool = True,
        speech_threshold: float = 0.032,
        level_callback: Callable[[float], None] | None = None,
        chunk_callback: Callable[[bytes], None] | None = None,
        sensitivity: float = 1.0,
        enable_noise_filter: bool = True,
    ) -> RecordingOutcome:
        """Record mono 16kHz PCM16 audio synchronously with pre-roll, noise suppression, and adaptive VAD."""
        if sd is None:
            raise AudioDeviceError("Audio capture requires the 'sounddevice' package.")

        with self._lock:
            self._stop_event.clear()
            self._cancel_event.clear()
            self._is_recording = True

        clamped_sens = max(0.5, min(1.5, float(sensitivity)))
        threshold_scale = 1.0 / clamped_sens

        t_resolve0 = time.perf_counter()
        device_index, device_name = self.resolve_device(device_id)
        pre_roll: deque[bytes] = deque(maxlen=8)  # 400 ms pre-speech buffer so initial syllables are preserved
        chunks: list[bytes] = []
        calibration_levels: list[float] = []
        noise_floor = 0.015
        consecutive_speech = 0
        peak_level = 0.0
        heard_speech = False
        hp_prev_in = 0
        hp_prev_out = 0.0
        speech_gain = 1.0
        start_time = time.monotonic()
        last_speech_time = start_time
        reason = "completed"

        try:
            with sd.RawInputStream(
                samplerate=SAMPLE_RATE,
                blocksize=BLOCK_FRAMES,
                device=device_index,
                channels=CHANNELS,
                dtype="int16",
            ) as stream:
                mic_open_ms = (time.perf_counter() - t_resolve0) * 1000.0
                self._logger.info(
                    "[TIMING] mic_opened='%s' (index=%s) in %.1f ms",
                    device_name,
                    device_index,
                    mic_open_ms,
                )
                while not self._stop_event.is_set():
                    raw_data, overflowed = stream.read(BLOCK_FRAMES)
                    if overflowed:
                        self._logger.debug("Audio input buffer overflowed slightly.")
                    if self._cancel_event.is_set():
                        reason = "cancelled"
                        break

                    chunk = bytes(raw_data)
                    if enable_noise_filter:
                        chunk, hp_prev_in, hp_prev_out = suppress_noise_pcm16(
                            chunk,
                            prev_in=hp_prev_in,
                            prev_out=hp_prev_out,
                        )
                    level = compute_pcm16_rms_level(chunk)
                    peak_level = max(peak_level, level)

                    if level_callback is not None:
                        level_callback(level)

                    now = time.monotonic()
                    elapsed = now - start_time

                    # Fast 150 ms ambient noise floor calibration (unclamped up to 0.42 for loud virtual mics)
                    if len(calibration_levels) < 3:
                        calibration_levels.append(level)
                        noise_floor = min(0.42, sum(calibration_levels) / len(calibration_levels))

                    onset_threshold = max(
                        speech_threshold * threshold_scale,
                        min(0.68, (noise_floor * 2.1 + 0.025) * threshold_scale),
                    )
                    sustain_threshold = max(
                        0.028 * threshold_scale,
                        onset_threshold * 0.78,
                        noise_floor * 1.45,
                    )

                    if not heard_speech:
                        pre_roll.append(chunk)
                        if level < onset_threshold * 0.9:
                            noise_floor = noise_floor * 0.90 + min(0.42, level) * 0.10
                        if level >= onset_threshold:
                            consecutive_speech += 1
                            if consecutive_speech >= 2 or level >= onset_threshold * 1.5:
                                heard_speech = True
                                for pr_chunk in pre_roll:
                                    if enable_noise_filter:
                                        pr_chunk, speech_gain = normalize_speech_pcm16(pr_chunk, gain_state=speech_gain)
                                    chunks.append(pr_chunk)
                                    if chunk_callback is not None:
                                        chunk_callback(pr_chunk)
                                pre_roll.clear()
                                last_speech_time = now
                        else:
                            consecutive_speech = 0
                    else:
                        if enable_noise_filter:
                            chunk, speech_gain = normalize_speech_pcm16(chunk, gain_state=speech_gain)
                        chunks.append(chunk)
                        if chunk_callback is not None:
                            chunk_callback(chunk)
                        if level >= sustain_threshold:
                            last_speech_time = now

                    if elapsed >= max_duration_sec:
                        reason = "max_duration"
                        if not heard_speech and pre_roll:
                            for pr_chunk in pre_roll:
                                chunks.append(pr_chunk)
                                if chunk_callback is not None:
                                    chunk_callback(pr_chunk)
                            pre_roll.clear()
                        break

                    if auto_stop_on_silence:
                        if heard_speech and (now - last_speech_time) >= silence_timeout_sec:
                            reason = "silence_after_speech"
                            break
                        if not heard_speech and elapsed >= initial_silence_timeout_sec:
                            reason = "silence_timeout"
                            break

        except Exception as exc:
            self.invalidate_device_cache()
            self._logger.error("Microphone capture failed on '%s': %s", device_name, exc)
            raise AudioDeviceError(
                f"Microphone '{device_name}' error or disconnected: {exc}"
            ) from exc
        finally:
            self._is_recording = False
            if level_callback is not None:
                level_callback(0.0)

        elapsed_total = round(time.monotonic() - start_time, 2)
        self._logger.info(
            "[TIMING] mic_capture_done reason=%s duration=%.2fs bytes=%d peak=%.3f",
            reason,
            elapsed_total,
            sum(len(c) for c in chunks),
            peak_level,
        )
        if self._cancel_event.is_set():
            return RecordingOutcome(
                audio_bytes=b"",
                sample_rate=SAMPLE_RATE,
                duration_sec=elapsed_total,
                peak_level=0.0,
                cancelled=True,
                reason="cancelled",
            )

        return RecordingOutcome(
            audio_bytes=b"".join(chunks),
            sample_rate=SAMPLE_RATE,
            duration_sec=elapsed_total,
            peak_level=round(peak_level, 3),
            cancelled=False,
            reason=reason,
        )

    def test_microphone(self, device_id: str = "", duration_sec: float = 1.5) -> MicrophoneTestResult:
        """Capture a brief live sample to verify microphone hardware and signal level."""
        try:
            _, dev_name = self.resolve_device(device_id)
            outcome = self.record_utterance(
                device_id=device_id,
                max_duration_sec=duration_sec,
                auto_stop_on_silence=False,
            )
            if outcome.cancelled:
                return MicrophoneTestResult(False, dev_name, 0.0, "Microphone test cancelled.")
            if not outcome.audio_bytes:
                return MicrophoneTestResult(False, dev_name, 0.0, "No audio samples received.")
            pct = int(round(outcome.peak_level * 100))
            return MicrophoneTestResult(
                True,
                dev_name,
                outcome.peak_level,
                f"Microphone '{dev_name}' active (peak level: {pct}%).",
            )
        except AudioDeviceError as exc:
            return MicrophoneTestResult(False, device_id or "Default", 0.0, str(exc))
