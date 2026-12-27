"""Real-time bidirectional voice conversation engine using Google Gemini Live API (native 16kHz in / 24kHz out)."""

from __future__ import annotations

import asyncio
import concurrent.futures
import math
import threading
import time
import uuid
from array import array
from collections import deque
from dataclasses import dataclass
from typing import Any, Callable

from PySide6.QtCore import QObject, QThread, Signal

from config.settings import (
    AVAILABLE_GEMINI_LIVE_MODELS,
    DEFAULT_GEMINI_LIVE_MODEL,
    DEFAULT_GEMINI_LIVE_VOICE,
)
from services.audio_manager import AudioManager, compute_pcm16_rms_level
from services.audio_state import AudioPhase, AudioStateCoordinator
from services.logging_service import get_logger
from services.neural_tts_provider import upsample_2x_windowed_sinc_pcm16
from services.security_service import CredentialStoreInterface, sanitize_log_message
from services.text_to_speech import (
    _mono_to_stereo_pcm16,
    _query_live_windows_default_output,
    _resample_pcm16_cubic,
    list_audio_outputs,
)

try:
    import comtypes
except ImportError:  # pragma: no cover
    comtypes = None  # type: ignore[assignment]

try:
    import sounddevice as sd
except ImportError:  # pragma: no cover
    sd = None  # type: ignore[assignment]

try:
    from google import genai
    from google.genai import errors as genai_errors
    from google.genai import types as genai_types
except ImportError:  # pragma: no cover
    genai = None  # type: ignore[assignment]
    genai_errors = None  # type: ignore[assignment]
    genai_types = None  # type: ignore[assignment]


MIC_SAMPLE_RATE = 16000
MIC_CHANNELS = 1
MIC_CHUNK_FRAMES = 320  # 20 ms low-latency frames (640 bytes @ 16 kHz mono PCM16)
MODEL_OUTPUT_SAMPLE_RATE = 24000


@dataclass(frozen=True, slots=True)
class LiveSessionStats:
    """Latency and turn metrics for a Gemini Live session."""

    model: str
    connect_ms: float = 0.0
    last_first_audio_ms: float = 0.0
    last_interrupt_ms: float = 0.0


class LiveAudioOutputPlayer:
    """Low-latency non-blocking streaming player for 24 kHz mono PCM16 with instant flush on barge-in."""

    def __init__(self, output_device_name: str = "", volume: float = 0.85) -> None:
        self._output_device_name = (output_device_name or "").strip()
        self._volume = max(0.0, min(1.0, float(volume)))
        self._logger = get_logger("gemini_live.player")
        self._lock = threading.Lock()
        self._ring: deque[bytes] = deque()
        self._offset = 0
        self._active_stream: Any = None
        self._sample_rate = MODEL_OUTPUT_SAMPLE_RATE
        self._channels = 1
        self._dtype = "int16"
        self._is_playing = False
        self._expecting_more_audio = False
        self._last_enqueue_ts = 0.0
        self._on_drain_callback: Callable[[], None] | None = None

    def set_expecting_more_audio(self, expecting: bool) -> None:
        with self._lock:
            self._expecting_more_audio = bool(expecting)

    def set_volume(self, volume: float) -> None:
        self._volume = max(0.0, min(1.0, float(volume)))

    def set_output_device(self, device_name: str) -> None:
        self._output_device_name = (device_name or "").strip()

    @property
    def is_playing(self) -> bool:
        with self._lock:
            return self._is_playing and bool(self._ring)

    def _resolve_device_candidates(self) -> list[tuple[int, str, int, int, str]]:
        if sd is None:
            raise RuntimeError("sounddevice is unavailable for Live audio playback.")
        live_default_name = ""
        co_init = False
        try:
            if comtypes is not None:
                comtypes.CoInitialize()
                co_init = True
                live_default_name, _ = _query_live_windows_default_output()
        except Exception:
            live_default_name = ""
        finally:
            if co_init:
                try:
                    comtypes.CoUninitialize()  # type: ignore[union-attr]
                except Exception:
                    pass

        outputs = list_audio_outputs()
        if not outputs:
            raise RuntimeError("No Windows speaker or headphone output device found.")

        default_dev = None
        if live_default_name:
            default_dev = next((d for d in outputs if d.name.lower() == live_default_name.lower()), None)
        if default_dev is None:
            default_dev = next((d for d in outputs if d.is_default), outputs[0])

        selected = default_dev
        wanted = self._output_device_name.lower()
        if wanted:
            exact = next((d for d in outputs if d.name.lower() == wanted), None)
            partial = next((d for d in outputs if wanted in d.name.lower()), None)
            selected = exact or partial or default_dev

        ordered_outputs = [selected] + [d for d in outputs if d.index != selected.index]

        # Build device indices including MME / DirectSound equivalents (skip unstable WDM-KS endpoints)
        raw_devices = sd.query_devices()
        hostapis = sd.query_hostapis()
        host_prio = {"MME": 1, "Windows WASAPI": 0, "Windows DirectSound": 2}
        expanded_indices: list[tuple[int, str]] = [(selected.index, selected.name)]
        seen_idx = {selected.index}

        for out_dev in ordered_outputs:
            same_name: list[tuple[int, int, str]] = []
            for idx, dev in enumerate(raw_devices):
                if idx in seen_idx or int(dev.get("max_output_channels", 0)) <= 0:
                    continue
                h_idx = int(dev.get("hostapi", 0))
                h_name = str(hostapis[h_idx].get("name", "")) if 0 <= h_idx < len(hostapis) else ""
                if h_name == "Windows WDM-KS":
                    continue
                d_name = str(dev.get("name", "")).strip()
                if d_name.lower() == out_dev.name.lower():
                    same_name.append((host_prio.get(h_name, 5), idx, d_name))
            same_name.sort()
            if out_dev.index not in seen_idx:
                expanded_indices.append((out_dev.index, out_dev.name))
                seen_idx.add(out_dev.index)
            for _p, idx, d_name in same_name:
                if idx not in seen_idx:
                    expanded_indices.append((idx, d_name))
                    seen_idx.add(idx)

        resolved: list[tuple[int, str, int, int, str]] = []
        for dev_idx, dev_name in expanded_indices:
            try:
                info = sd.query_devices(dev_idx)
            except Exception:
                continue
            dev_sr = int(round(float(info.get("default_samplerate") or 48000)))
            max_ch = int(info.get("max_output_channels") or 1)
            fmt_candidates: list[tuple[int, int, str]] = [
                (dev_sr, 2 if max_ch >= 2 else 1, "float32"),
                (dev_sr, 2 if max_ch >= 2 else 1, "int16"),
                (MODEL_OUTPUT_SAMPLE_RATE, 1, "int16"),
                (dev_sr, 1, "int16"),
            ]
            for sr, ch, dt in fmt_candidates:
                try:
                    sd.check_output_settings(device=dev_idx, channels=ch, samplerate=sr, dtype=dt)
                    resolved.append((dev_idx, dev_name, sr, ch, dt))
                except Exception:
                    continue
        if not resolved:
            resolved.append((selected.index, selected.name, 48000, 1, "int16"))
        return resolved

    def _resolve_device_and_format(self) -> tuple[int, str, int, int, str]:
        return self._resolve_device_candidates()[0]

    def start(self, on_drain: Callable[[], None] | None = None) -> None:
        """Open the persistent low-latency PortAudio output callback stream."""
        if self._active_stream is not None:
            return
        self._on_drain_callback = on_drain
        candidates = self._resolve_device_candidates()

        def _callback(outdata: Any, _frames: int, _time_info: Any, _status: Any) -> None:
            need = len(outdata)
            pos = 0
            became_idle = False
            cb = None
            with self._lock:
                while pos < need and self._ring:
                    head = self._ring[0]
                    avail = len(head) - self._offset
                    take = min(need - pos, avail)
                    outdata[pos : pos + take] = head[self._offset : self._offset + take]
                    pos += take
                    self._offset += take
                    if self._offset >= len(head):
                        self._ring.popleft()
                        self._offset = 0
                if pos == 0 and self._is_playing and not self._ring:
                    # Wait longer across server-side chunk gaps until turn_complete confirms final audio
                    drain_guard = 0.42 if self._expecting_more_audio else 0.14
                    if (time.monotonic() - self._last_enqueue_ts) > drain_guard:
                        self._is_playing = False
                        self._expecting_more_audio = False
                        became_idle = True
                        cb = self._on_drain_callback
            if pos < need:
                outdata[pos:need] = b"\x00" * (need - pos)
            if became_idle and cb is not None:
                try:
                    cb()
                except Exception:
                    pass

        last_exc: Exception | None = None
        for dev_idx, dev_name, sr, ch, dt in candidates:
            self._sample_rate = sr
            self._channels = ch
            self._dtype = dt
            stream = None
            try:
                stream = sd.RawOutputStream(
                    samplerate=sr,
                    blocksize=0,
                    device=dev_idx,
                    channels=ch,
                    dtype=dt,
                    latency="low",
                    callback=_callback,
                )
                stream.start()
                self._active_stream = stream
                self._logger.info(
                    "Live output stream opened: device=%r (index=%d, rate=%d Hz, channels=%d, dtype=%s).",
                    dev_name,
                    dev_idx,
                    sr,
                    ch,
                    dt,
                )
                return
            except Exception as exc:
                last_exc = exc
                self._logger.debug(
                    "Live output candidate failed (device=%r index=%d rate=%d ch=%d dtype=%s): %s",
                    dev_name,
                    dev_idx,
                    sr,
                    ch,
                    dt,
                    exc,
                )
                if stream is not None:
                    try:
                        stream.close()
                    except Exception:
                        pass
        if last_exc is not None:
            raise last_exc
        raise RuntimeError("Could not open any Windows audio output stream for Gemini Live.")

    def _convert_24k_chunk(self, pcm24k_bytes: bytes) -> bytes:
        usable = len(pcm24k_bytes) - (len(pcm24k_bytes) % 2)
        if usable <= 0:
            return b""
        mono = pcm24k_bytes[:usable]
        if self._sample_rate == MODEL_OUTPUT_SAMPLE_RATE * 2:
            mono = upsample_2x_windowed_sinc_pcm16(mono)
        elif self._sample_rate != MODEL_OUTPUT_SAMPLE_RATE:
            mono = _resample_pcm16_cubic(mono, src_rate=MODEL_OUTPUT_SAMPLE_RATE, dst_rate=self._sample_rate)

        if self._dtype == "int16":
            if self._volume < 0.995:
                samples = array("h")
                samples.frombytes(mono)
                v = self._volume
                for idx, val in enumerate(samples):
                    samples[idx] = int(round(val * v))
                mono = samples.tobytes()
            return mono if self._channels == 1 else _mono_to_stereo_pcm16(mono)

        samples = array("h")
        samples.frombytes(mono)
        gain = self._volume / 32768.0
        f_mono = array("f", [max(-1.0, min(1.0, s * gain)) for s in samples])
        if self._channels == 1:
            return f_mono.tobytes()
        stereo_f = array("f", [0.0] * (len(f_mono) * 2))
        stereo_f[0::2] = f_mono
        stereo_f[1::2] = f_mono
        return stereo_f.tobytes()

    def enqueue(self, pcm24k_bytes: bytes) -> None:
        """Convert (only if hardware requires 48kHz/stereo) and queue audio immediately."""
        payload = self._convert_24k_chunk(pcm24k_bytes)
        if not payload:
            return
        with self._lock:
            self._ring.append(payload)
            self._is_playing = True
            self._last_enqueue_ts = time.monotonic()

    def flush(self) -> float:
        """Immediately drop all queued audio on barge-in or Stop Speaking (<5 ms)."""
        t0 = time.perf_counter()
        with self._lock:
            self._ring.clear()
            self._offset = 0
            self._is_playing = False
            self._expecting_more_audio = False
        return (time.perf_counter() - t0) * 1000.0

    def buffered_ms(self) -> float:
        """Return approximate milliseconds currently queued in speaker ring buffer."""
        with self._lock:
            total_bytes = sum(len(c) for c in self._ring) - self._offset
        bps = max(1, self._sample_rate * self._channels * (4 if self._dtype == "float32" else 2))
        return max(0.0, (total_bytes / bps) * 1000.0)

    def close(self) -> None:
        self.flush()
        stream = self._active_stream
        self._active_stream = None
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass


_FILLER_VOICE_TOKENS = frozenset({"uh", "um", "er", "ah", "eh", "oh", "hm", "hmm", "uhh", "umm", "mhm"})


def is_meaningful_voice_transcript(text: str) -> bool:
    """Reject tiny filler/partial noise fragments while keeping valid short commands."""
    cleaned = " ".join((text or "").split()).strip()
    if not cleaned:
        return False
    low = cleaned.lower().strip(".,!?\"'")
    if not low:
        return False
    if low in _FILLER_VOICE_TOKENS:
        return False
    if len(low) == 1 and not low.isdigit():
        return False
    return True


class GeminiLiveService(QObject):
    """Bidirectional ChatGPT-Voice-style conversational session backed by Gemini Live API."""

    session_connected = Signal(str)  # active model
    session_ended = Signal(str)  # reason
    session_error = Signal(str, bool)  # (message, is_auth_or_quota_fatal)
    voice_phase_changed = Signal(str, str)  # (listening|processing|speaking|idle|error, detail)
    level_updated = Signal(float)
    user_transcript_ready = Signal(str)
    assistant_stream_started = Signal(str)
    assistant_stream_chunk = Signal(str, str)
    assistant_stream_finished = Signal(str, str)
    assistant_stream_interrupted = Signal(str, str)
    tool_call_requested = Signal(str, str, dict)  # (call_id, tool_name, arguments)

    def __init__(
        self,
        credential_store: CredentialStoreInterface,
        audio_manager: AudioManager,
        credential_reference: str = "gemini_api_key",
        client_factory: Callable[[str], Any] | None = None,
        player_factory: Callable[[str, float], Any] | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._credential_store = credential_store
        self._credential_reference = credential_reference
        self._audio_manager = audio_manager
        self._client_factory = client_factory
        self._player_factory = player_factory
        self._logger = get_logger("gemini_live")

        self._stop_event = threading.Event()
        self._worker_thread: QThread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._text_queue: asyncio.Queue[str] | None = None
        self._player: Any = None
        self._pending_tools: dict[str, concurrent.futures.Future[dict[str, Any]]] = {}
        self._tools_lock = threading.Lock()
        self._active_tool_tasks: set[asyncio.Task[Any]] = set()
        self._turn_generation = 0
        self._suppressed_generation = -1
        self._manual_interrupt_mono = 0.0
        self._turn_in_progress = False
        self._active = False
        self._stats: LiveSessionStats | None = None
        self.audio_state = AudioStateCoordinator(tail_delay_ms=400, voice_barge_in_enabled=False)
        self._mic_flush_cb: Callable[[], None] | None = None
        self._tail_timer_handle: asyncio.TimerHandle | None = None
        self._active_turn_lock = threading.Lock()
        self._active_turn_id = ""
        self._active_turn_out_buf: list[str] = []

    @property
    def is_available(self) -> bool:
        return genai is not None and bool(self.resolve_api_key())

    @property
    def is_active(self) -> bool:
        return self._active and self._worker_thread is not None and self._worker_thread.isRunning()

    @property
    def is_speaking(self) -> bool:
        return bool(
            (self._player is not None and self._player.is_playing)
            or self.audio_state.phase in {AudioPhase.SPEAKING, AudioPhase.PLAYBACK_FINISHING}
        )

    @property
    def audio_phase(self) -> AudioPhase:
        return self.audio_state.phase

    @property
    def stats(self) -> LiveSessionStats | None:
        return self._stats

    def resolve_api_key(self) -> str | None:
        import os

        stored = self._credential_store.get_secret(self._credential_reference)
        if stored and stored.strip():
            return stored.strip()
        for env_name in ("ORBIT_AI_GEMINI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"):
            val = os.environ.get(env_name, "").strip()
            if val:
                return val
        return None

    def start_session(
        self,
        model: str = DEFAULT_GEMINI_LIVE_MODEL,
        voice_name: str = DEFAULT_GEMINI_LIVE_VOICE,
        system_instruction: str = "",
        tool_schemas: list[dict[str, Any]] | None = None,
        mic_device_id: str = "",
        output_device_id: str = "",
        mic_sensitivity: float = 1.0,
        volume: float = 0.85,
        enable_mic_stream: bool = True,
        playback_tail_delay_ms: int = 400,
        voice_barge_in_enabled: bool = False,
    ) -> bool:
        """Start a persistent bidirectional Gemini Live audio session off the UI thread."""
        if self.is_active:
            return True

        api_key = self.resolve_api_key()
        if not api_key and self._client_factory is None:
            self.session_error.emit(
                "Gemini API key not configured. Add it in Settings -> AI Configuration or use Classic Offline Voice.",
                True,
            )
            return False

        if genai is None and self._client_factory is None:
            self.session_error.emit("google-genai SDK is not installed.", True)
            return False

        self.audio_state.configure(
            tail_delay_ms=playback_tail_delay_ms,
            voice_barge_in_enabled=voice_barge_in_enabled,
        )
        self.audio_state.transition(AudioPhase.PROCESSING)
        self._suppressed_generation = -1
        self._manual_interrupt_mono = 0.0
        self._turn_in_progress = False
        self._stop_event.clear()
        self._active = True
        self.voice_phase_changed.emit("processing", f"Connecting to Gemini Live ({model})...")

        live_service = self

        class _LiveRunner(QThread):
            def run(self_thr) -> None:
                asyncio.run(
                    live_service._session_supervisor(
                        api_key=api_key or "",
                        model=model or DEFAULT_GEMINI_LIVE_MODEL,
                        voice_name=voice_name or DEFAULT_GEMINI_LIVE_VOICE,
                        system_instruction=system_instruction,
                        tool_schemas=tool_schemas or [],
                        mic_device_id=mic_device_id,
                        output_device_id=output_device_id,
                        mic_sensitivity=mic_sensitivity,
                        volume=volume,
                        enable_mic_stream=enable_mic_stream,
                    )
                )

        runner = _LiveRunner(self)
        runner.finished.connect(self._on_worker_finished)
        self._worker_thread = runner
        runner.start()
        return True

    def stop_session(self, reason: str = "Live voice mode stopped.") -> None:
        """Terminate active Gemini Live WebSocket, mic capture, and speaker playback cleanly."""
        self._stop_event.set()
        self._cancel_tail_timer()
        if self._player is not None:
            self._player.flush()
        with self._tools_lock:
            for fut in self._pending_tools.values():
                if not fut.done():
                    fut.set_result({"error": "Voice session ended before tool completed."})
            self._pending_tools.clear()

        thr = self._worker_thread
        if thr is not None and thr.isRunning() and QThread.currentThread() is not thr:
            thr.wait(3000)
        self._active = False
        self.audio_state.transition(AudioPhase.IDLE)
        self.level_updated.emit(0.0)
        self.session_ended.emit(reason)

    def _cancel_tail_timer(self) -> None:
        handle = self._tail_timer_handle
        self._tail_timer_handle = None
        if handle is not None:
            try:
                loop = self._loop
                if loop is not None and loop.is_running():
                    loop.call_soon_threadsafe(handle.cancel)
                else:
                    handle.cancel()
            except Exception:
                pass

    def _flush_mic_buffers(self) -> None:
        cb = self._mic_flush_cb
        if cb is not None:
            try:
                cb()
            except Exception:
                pass

    def interrupt_playback(self) -> float:
        """Immediately flush speaker buffer, suppress remaining old turn fragments, and resume listening."""
        t0 = time.perf_counter()
        self._cancel_tail_timer()
        ms = 0.0
        if self._player is not None:
            ms = self._player.flush()

        with self._active_turn_lock:
            interrupted_id = self._active_turn_id
            partial = "".join(self._active_turn_out_buf).strip()
            self._active_turn_id = ""
            self._active_turn_out_buf.clear()

        had_in_flight = (
            self._turn_in_progress
            or bool(interrupted_id)
            or self.audio_state.phase in {AudioPhase.SPEAKING, AudioPhase.PLAYBACK_FINISHING, AudioPhase.PROCESSING}
        )
        self._turn_generation += 1
        if had_in_flight:
            self._suppressed_generation = self._turn_generation
            self._manual_interrupt_mono = time.monotonic()
        self._turn_in_progress = False

        if interrupted_id:
            self.assistant_stream_interrupted.emit(interrupted_id, partial)

        self._flush_mic_buffers()
        self.audio_state.interrupt_to_listening()
        self.voice_phase_changed.emit("listening", "Playback stopped — listening...")
        self._logger.info("Intentional Stop Speaking interrupted Live playback in %.1f ms.", (time.perf_counter() - t0) * 1000.0)
        return ms

    def reset_conversation_turn(self) -> None:
        """Clear pending turn buffers/audio/tool futures on conversation Clear while keeping Live connected."""
        self._cancel_tail_timer()
        self._turn_generation += 1
        if self._player is not None:
            self._player.flush()
        with self._active_turn_lock:
            self._active_turn_id = ""
            self._active_turn_out_buf.clear()
        with self._tools_lock:
            pending = list(self._pending_tools.values())
            self._pending_tools.clear()
        had_in_flight = self._turn_in_progress or bool(pending) or bool(self._active_tool_tasks)
        self._suppressed_generation = self._turn_generation if had_in_flight else -1
        self._turn_in_progress = False
        for fut in pending:
            self._resolve_future_threadsafe(
                fut, {"success": False, "error": "Conversation cleared by user."}
            )
        self._flush_mic_buffers()
        if self._loop is not None and self._text_queue is not None:
            def _drain() -> None:
                assert self._text_queue is not None
                while not self._text_queue.empty():
                    try:
                        self._text_queue.get_nowait()
                    except asyncio.QueueEmpty:
                        break
            try:
                self._loop.call_soon_threadsafe(_drain)
            except RuntimeError:
                pass
        if self.is_active:
            self.audio_state.transition(AudioPhase.LISTENING)
            self.voice_phase_changed.emit("listening", "Conversation cleared — listening...")

    def _resolve_future_threadsafe(self, fut: asyncio.Future[dict[str, Any]], payload: dict[str, Any]) -> None:
        def _set() -> None:
            if not fut.done():
                fut.set_result(payload)

        loop = self._loop
        if loop is not None and loop.is_running():
            try:
                loop.call_soon_threadsafe(_set)
                return
            except RuntimeError:
                pass
        _set()

    def send_text_message(self, text: str) -> bool:
        """Inject a typed text message into an already open Gemini Live session."""
        cleaned = (text or "").strip()
        if not cleaned or not self.is_active or self._loop is None or self._text_queue is None:
            return False
        try:
            self._loop.call_soon_threadsafe(self._text_queue.put_nowait, cleaned)
            return True
        except RuntimeError:
            return False

    def submit_tool_result(self, call_id: str, response_payload: dict[str, Any]) -> None:
        """Resolve an awaited tool call Future cleanly from the controller/worker thread."""
        with self._tools_lock:
            fut = self._pending_tools.pop(call_id, None)
        if fut is not None and not fut.done():
            self._resolve_future_threadsafe(fut, response_payload)

    def update_audio_preferences(
        self,
        volume: float | None = None,
        output_device_id: str | None = None,
        playback_tail_delay_ms: int | None = None,
        voice_barge_in_enabled: bool | None = None,
    ) -> None:
        if self._player is not None:
            if volume is not None:
                self._player.set_volume(volume)
            if output_device_id is not None:
                self._player.set_output_device(output_device_id)
        self.audio_state.configure(
            tail_delay_ms=playback_tail_delay_ms,
            voice_barge_in_enabled=voice_barge_in_enabled,
        )

    def _on_worker_finished(self) -> None:
        self._active = False
        self._loop = None
        self._text_queue = None
        self.level_updated.emit(0.0)

    def _build_live_tools(self, tool_schemas: list[dict[str, Any]]) -> list[Any]:
        if genai_types is None or not tool_schemas:
            return []
        declarations = []
        for tool in tool_schemas:
            fn = tool.get("function") or {}
            name = str(fn.get("name") or "").strip()
            if name:
                declarations.append(
                    genai_types.FunctionDeclaration(
                        name=name,
                        description=str(fn.get("description") or ""),
                        parameters_json_schema=fn.get("parameters") or {"type": "object", "properties": {}},
                    )
                )
        return [genai_types.Tool(function_declarations=declarations)] if declarations else []

    def _build_config(
        self,
        voice_name: str,
        system_instruction: str,
        tool_schemas: list[dict[str, Any]],
        *,
        voice_barge_in_enabled: bool = False,
    ) -> Any:
        assert genai_types is not None
        activity_mode = (
            genai_types.ActivityHandling.START_OF_ACTIVITY_INTERRUPTS
            if voice_barge_in_enabled
            else genai_types.ActivityHandling.NO_INTERRUPTION
        )
        return genai_types.LiveConnectConfig(
            response_modalities=[genai_types.Modality.AUDIO],
            speech_config=genai_types.SpeechConfig(
                voice_config=genai_types.VoiceConfig(
                    prebuilt_voice_config=genai_types.PrebuiltVoiceConfig(
                        voice_name=voice_name or DEFAULT_GEMINI_LIVE_VOICE
                    )
                )
            ),
            input_audio_transcription=genai_types.AudioTranscriptionConfig(),
            output_audio_transcription=genai_types.AudioTranscriptionConfig(),
            realtime_input_config=genai_types.RealtimeInputConfig(
                automatic_activity_detection=genai_types.AutomaticActivityDetection(
                    disabled=False,
                    start_of_speech_sensitivity=genai_types.StartSensitivity.START_SENSITIVITY_LOW,
                    end_of_speech_sensitivity=genai_types.EndSensitivity.END_SENSITIVITY_HIGH,
                    silence_duration_ms=500,
                    prefix_padding_ms=200,
                ),
                activity_handling=activity_mode,
            ),
            tools=self._build_live_tools(tool_schemas),
            system_instruction=system_instruction or None,
        )

    @staticmethod
    def _classify_error(exc: Exception) -> tuple[str, bool]:
        raw = sanitize_log_message(str(exc))
        low = raw.lower()
        code = getattr(exc, "code", None)
        if code in {401, 403} or "api key" in low or "permission" in low or "unauthenticated" in low:
            return "Gemini Live authentication failed. Check your Gemini API key in Settings.", True
        if code == 429 or "quota" in low or "resource_exhausted" in low or "rate limit" in low:
            return (
                "Gemini Live API quota or rate limit reached. Wait a moment or switch to Classic Offline Voice in Settings.",
                True,
            )
        if code in {404, 1008} or "not found" in low or "not supported" in low:
            return f"Requested Live model unavailable ({raw}).", False
        if any(tok in low for tok in ("network", "timeout", "dns", "ssl", "eof", "connection", "1006", "1011")):
            return f"Gemini Live network interruption: {raw}", False
        return f"Gemini Live error: {raw}", False

    async def _session_supervisor(
        self,
        api_key: str,
        model: str,
        voice_name: str,
        system_instruction: str,
        tool_schemas: list[dict[str, Any]],
        mic_device_id: str,
        output_device_id: str,
        mic_sensitivity: float,
        volume: float,
        enable_mic_stream: bool,
    ) -> None:
        self._loop = asyncio.get_running_loop()
        self._text_queue = asyncio.Queue()

        player = (
            self._player_factory(output_device_id, volume)
            if self._player_factory is not None
            else LiveAudioOutputPlayer(output_device_name=output_device_id, volume=volume)
        )
        self._player = player

        def _finish_tail_step() -> None:
            self._tail_timer_handle = None
            if not self._active or self._stop_event.is_set():
                return
            done, resume_ms = self.audio_state.finish_tail_to(AudioPhase.LISTENING)
            if done:
                self._flush_mic_buffers()
                self._logger.info(
                    "Playback tail delay elapsed (%.1f ms); resuming microphone listening.",
                    resume_ms,
                )
                self.voice_phase_changed.emit("listening", "Listening... Speak naturally anytime.")

        def _enter_finishing_on_loop() -> None:
            if not self._active or self._stop_event.is_set():
                return
            self._cancel_tail_timer()
            delay_s = self.audio_state.enter_playback_finishing()
            tail_ms = int(round(delay_s * 1000.0))
            self._flush_mic_buffers()
            self.voice_phase_changed.emit("playback_finishing", f"Finishing audio playback ({tail_ms} ms)...")
            loop = self._loop
            if loop is not None and loop.is_running():
                self._tail_timer_handle = loop.call_later(delay_s, _finish_tail_step)

        def _on_speaker_drained() -> None:
            if not self._active or self._stop_event.is_set():
                return
            if self.audio_state.phase not in {AudioPhase.SPEAKING, AudioPhase.PLAYBACK_FINISHING}:
                return
            loop = self._loop
            if loop is not None and loop.is_running():
                try:
                    loop.call_soon_threadsafe(_enter_finishing_on_loop)
                    return
                except RuntimeError:
                    pass
            _enter_finishing_on_loop()

        try:
            player.start(on_drain=_on_speaker_drained)
        except Exception as exc:
            msg = sanitize_log_message(f"Could not open audio output for Gemini Live: {exc}")
            self._logger.error(msg)
            self.session_error.emit(msg, True)
            self._active = False
            return

        candidate_models = [model]
        for fallback in AVAILABLE_GEMINI_LIVE_MODELS:
            if fallback not in candidate_models:
                candidate_models.append(fallback)

        reconnect_attempts = 0
        try:
            client = (
                self._client_factory(api_key)
                if self._client_factory is not None
                else genai.Client(api_key=api_key, http_options={"api_version": "v1beta"})
            )

            while not self._stop_event.is_set():
                connected_once = False
                last_err: tuple[str, bool] | None = None
                for candidate_model in candidate_models:
                    if self._stop_event.is_set():
                        break
                    try:
                        cfg = self._build_config(
                            voice_name,
                            system_instruction,
                            tool_schemas,
                            voice_barge_in_enabled=self.audio_state.voice_barge_in_enabled,
                        )
                        t_conn = time.perf_counter()
                        async with client.aio.live.connect(model=candidate_model, config=cfg) as session:
                            conn_ms = (time.perf_counter() - t_conn) * 1000.0
                            connected_once = True
                            reconnect_attempts = 0
                            self._stats = LiveSessionStats(model=candidate_model, connect_ms=conn_ms)
                            self._logger.info("Gemini Live connected (%s in %.0f ms).", candidate_model, conn_ms)
                            self.session_connected.emit(candidate_model)
                            self.audio_state.transition(AudioPhase.LISTENING)
                            self.voice_phase_changed.emit(
                                "listening", f"Gemini Live ready ({candidate_model}) — Speak naturally..."
                            )
                            await self._run_bidirectional_loop(
                                session=session,
                                mic_device_id=mic_device_id,
                                mic_sensitivity=mic_sensitivity,
                                enable_mic_stream=enable_mic_stream,
                            )
                        break
                    except Exception as exc:
                        friendly, fatal = self._classify_error(exc)
                        last_err = (friendly, fatal)
                        self._logger.warning("Gemini Live session (%s) failed: %s", candidate_model, friendly)
                        if fatal:
                            self.session_error.emit(friendly, True)
                            return
                        if "unavailable" not in friendly.lower() and connected_once:
                            break

                if self._stop_event.is_set():
                    break
                if connected_once and reconnect_attempts < 1:
                    reconnect_attempts += 1
                    self._logger.info("Reconnecting Gemini Live after transient drop (attempt %d)...", reconnect_attempts)
                    self.voice_phase_changed.emit("processing", "Reconnecting Gemini Live...")
                    await asyncio.sleep(0.75)
                    continue
                if last_err is not None:
                    self.session_error.emit(last_err[0], False)
                break
        finally:
            player.close()
            self._player = None
            self._active = False

    async def _run_bidirectional_loop(
        self,
        session: Any,
        mic_device_id: str,
        mic_sensitivity: float,
        enable_mic_stream: bool,
    ) -> None:
        audio_in_queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=96)
        loop = asyncio.get_running_loop()
        mic_stream = None
        last_level_ts = 0.0

        if enable_mic_stream:
            if sd is None:
                raise RuntimeError("sounddevice is unavailable for microphone capture.")
            mic_idx, mic_name = self._audio_manager.resolve_device(mic_device_id)
            self._logger.info("Streaming 16 kHz PCM16 mic from '%s' (index=%s) to Gemini Live.", mic_name, mic_idx)
            sens = max(0.5, min(1.5, float(mic_sensitivity)))
            silence_20ms = b"\x00" * (MIC_CHUNK_FRAMES * 2)
            pre_roll: deque[bytes] = deque(maxlen=6)  # 120 ms pre-roll avoids clipping first consonant
            ambient_floor = 0.015
            warmup_left = 15  # 300 ms initial ambient noise calibration
            hangover_frames = 0
            barge_streak = 0

            def _flush_local_mic() -> None:
                pre_roll.clear()
                hangover_frames = 0
                barge_streak = 0

                def _drain_q() -> None:
                    while not audio_in_queue.empty():
                        try:
                            audio_in_queue.get_nowait()
                        except asyncio.QueueEmpty:
                            break

                try:
                    if loop.is_running():
                        loop.call_soon_threadsafe(_drain_q)
                except RuntimeError:
                    pass

            self._mic_flush_cb = _flush_local_mic

            def _mic_cb(indata: Any, _frames: int, _ti: Any, _st: Any) -> None:
                nonlocal last_level_ts, ambient_floor, warmup_left, hangover_frames, barge_streak
                if self._stop_event.is_set():
                    return
                pcm_bytes = bytes(indata)
                perceptual = compute_pcm16_rms_level(pcm_bytes)
                raw_rms = perceptual / 3.2
                mute_completely, allow_headphone_barge = self.audio_state.should_gate_mic_audio()
                if not mute_completely and not allow_headphone_barge:
                    if (self._player is not None and self._player.is_playing) or (
                        self._turn_in_progress
                        and not self.audio_state.voice_barge_in_enabled
                        and self.audio_state.phase in {AudioPhase.PROCESSING, AudioPhase.SPEAKING, AudioPhase.PLAYBACK_FINISHING}
                    ):
                        if self.audio_state.voice_barge_in_enabled:
                            allow_headphone_barge = True
                        else:
                            mute_completely = True

                if warmup_left > 0:
                    ambient_floor = (ambient_floor * 0.7) + (raw_rms * 0.3)
                    warmup_left -= 1
                    barge_streak = 0
                    out_chunk = silence_20ms
                elif mute_completely:
                    # Strictly suppress speaker echo and discard stale pre-roll during SPEAKING / PLAYBACK_FINISHING
                    pre_roll.clear()
                    hangover_frames = 0
                    barge_streak = 0
                    if raw_rms >= 0.025:
                        self.audio_state.record_blocked_echo_frame()
                    out_chunk = silence_20ms
                elif allow_headphone_barge:
                    # Optional headphone-only sustained voice barge-in (high gate prevents echo bursts)
                    barge_gate = max(0.14, ambient_floor * 2.8) / sens
                    if raw_rms >= barge_gate:
                        barge_streak += 1
                    else:
                        barge_streak = 0
                        if raw_rms < ambient_floor * 1.4:
                            ambient_floor = (ambient_floor * 0.96) + (raw_rms * 0.04)
                    if barge_streak >= 5:
                        # Local fast barge-in cut: flush speaker immediately instead of waiting for cloud round-trip
                        if self._player is not None and self._player.is_playing:
                            try:
                                self._player.flush()
                            except Exception:
                                pass
                        hangover_frames = 14
                        out_chunk = pcm_bytes
                    else:
                        pre_roll.append(pcm_bytes)
                        out_chunk = silence_20ms
                else:
                    barge_streak = 0
                    speech_gate = max(0.018, ambient_floor * 1.45) / sens
                    if raw_rms >= speech_gate:
                        if hangover_frames == 0 and pre_roll:
                            for prev in pre_roll:
                                try:
                                    loop.call_soon_threadsafe(self._safe_put_nowait, audio_in_queue, prev)
                                except RuntimeError:
                                    return
                            pre_roll.clear()
                        hangover_frames = 14  # keep 280ms trailing speech tail intact
                        out_chunk = pcm_bytes
                    elif hangover_frames > 0:
                        hangover_frames -= 1
                        out_chunk = pcm_bytes
                    else:
                        ambient_floor = (ambient_floor * 0.95) + (raw_rms * 0.05)
                        pre_roll.append(pcm_bytes)
                        out_chunk = silence_20ms

                try:
                    loop.call_soon_threadsafe(self._safe_put_nowait, audio_in_queue, out_chunk)
                except RuntimeError:
                    return
                now = time.monotonic()
                if now - last_level_ts >= 0.05:
                    last_level_ts = now
                    if mute_completely:
                        self.level_updated.emit(0.0)
                    else:
                        ui_level = min(1.0, max(0.0, (raw_rms - ambient_floor * 0.85) * 4.5 * sens))
                        self.level_updated.emit(ui_level)

            mic_stream = sd.RawInputStream(
                samplerate=MIC_SAMPLE_RATE,
                blocksize=MIC_CHUNK_FRAMES,
                device=mic_idx,
                channels=MIC_CHANNELS,
                dtype="int16",
                callback=_mic_cb,
            )
            mic_stream.start()
        else:
            def _drain_no_mic() -> None:
                while not audio_in_queue.empty():
                    try:
                        audio_in_queue.get_nowait()
                    except asyncio.QueueEmpty:
                        break
            self._mic_flush_cb = _drain_no_mic

        async def _send_audio_loop() -> None:
            assert genai_types is not None
            silence_frame = b"\x00" * (MIC_CHUNK_FRAMES * 2)
            while not self._stop_event.is_set():
                try:
                    chunk = await asyncio.wait_for(audio_in_queue.get(), timeout=0.1)
                except asyncio.TimeoutError:
                    continue
                mute_now, _allow = self.audio_state.should_gate_mic_audio()
                if mute_now:
                    chunk = silence_frame
                await session.send_realtime_input(
                    audio=genai_types.Blob(data=chunk, mime_type="audio/pcm;rate=16000")
                )

        async def _send_text_loop() -> None:
            assert genai_types is not None and self._text_queue is not None
            while not self._stop_event.is_set():
                try:
                    msg = await asyncio.wait_for(self._text_queue.get(), timeout=0.15)
                except asyncio.TimeoutError:
                    continue
                self._suppressed_generation = -1
                await session.send_client_content(
                    turns=genai_types.Content(role="user", parts=[genai_types.Part.from_text(text=msg)]),
                    turn_complete=True,
                )

        async def _receive_loop() -> None:
            cur_turn_id = ""
            user_buf: list[str] = []
            out_buf: list[str] = []
            turn_t0 = time.perf_counter()
            first_audio_recorded = False
            post_interrupt_user_spoke = False
            seen_gen = self._turn_generation

            def _flush_user_transcript() -> None:
                if not user_buf:
                    return
                candidate = "".join(user_buf).strip()
                user_buf.clear()
                if is_meaningful_voice_transcript(candidate):
                    from services.speech_to_text import correct_domain_entities

                    corr = correct_domain_entities(candidate)
                    out_text = corr.corrected_text if not corr.needs_clarification else candidate
                    self.user_transcript_ready.emit(out_text)
                else:
                    self._logger.debug("Ignored stray partial voice fragment (%r).", candidate)

            def _sync_active_turn() -> None:
                with self._active_turn_lock:
                    self._active_turn_id = cur_turn_id
                    self._active_turn_out_buf = list(out_buf)

            def _clear_active_turn() -> None:
                nonlocal cur_turn_id, first_audio_recorded
                cur_turn_id = ""
                out_buf.clear()
                first_audio_recorded = False
                _sync_active_turn()

            while not self._stop_event.is_set():
                async for resp in session.receive():
                    if self._stop_event.is_set():
                        return

                    if self._turn_generation != seen_gen:
                        seen_gen = self._turn_generation
                        _clear_active_turn()
                        user_buf.clear()
                        post_interrupt_user_spoke = False
                        self._turn_in_progress = False

                    if getattr(resp, "tool_call", None):
                        if self._suppressed_generation == seen_gen:
                            # Acknowledge obsolete in-flight tool call cleanly without executing cleared work
                            if genai_types is not None:
                                obsolete = [
                                    genai_types.FunctionResponse(
                                        id=str(getattr(fc, "id", "") or ""),
                                        name=str(getattr(fc, "name", "") or ""),
                                        response={"success": False, "error": "Cancelled by user."},
                                    )
                                    for fc in resp.tool_call.function_calls
                                ]
                                if obsolete:
                                    await session.send_tool_response(function_responses=obsolete)
                        else:
                            self._turn_in_progress = True
                            if self.audio_state.phase == AudioPhase.LISTENING:
                                self.audio_state.transition(AudioPhase.PROCESSING)
                                self.voice_phase_changed.emit("processing", "Processing request...")
                            if user_buf:
                                raw_live_u = "".join(user_buf).strip()
                                user_buf.clear()
                                if raw_live_u:
                                    self.user_transcript_ready.emit(raw_live_u)
                            task = asyncio.create_task(
                                self._dispatch_tool_calls(session, resp.tool_call.function_calls)
                            )
                            self._active_tool_tasks.add(task)
                            task.add_done_callback(self._active_tool_tasks.discard)

                    sc = getattr(resp, "server_content", None)
                    if not sc:
                        continue

                    in_tr = getattr(sc, "input_transcription", None)
                    if in_tr and getattr(in_tr, "text", None):
                        if self._suppressed_generation == seen_gen:
                            if self._manual_interrupt_mono > 0 and (time.monotonic() - self._manual_interrupt_mono) > 0.12:
                                post_interrupt_user_spoke = True
                            else:
                                # Drop trailing pre-Clear fragments until turn_complete/interrupted finishes
                                continue
                        self._turn_in_progress = True
                        if not user_buf:
                            turn_t0 = time.perf_counter()
                        user_buf.append(in_tr.text)

                    if getattr(sc, "interrupted", False):
                        if (
                            enable_mic_stream
                            and not self.audio_state.voice_barge_in_enabled
                            and self._manual_interrupt_mono <= 0.0
                            and self._suppressed_generation != seen_gen
                        ):
                            self._logger.debug("Ignored spurious Live interruption signal while speaker protection is active.")
                            continue
                        int_ms = self._player.flush() if self._player is not None else 0.0
                        self._cancel_tail_timer()
                        self._turn_in_progress = False
                        if self._suppressed_generation == seen_gen:
                            self._suppressed_generation = -1
                            self._manual_interrupt_mono = 0.0
                            post_interrupt_user_spoke = False
                            _clear_active_turn()
                            continue
                        if self._stats is not None:
                            self._stats = LiveSessionStats(
                                model=self._stats.model,
                                connect_ms=self._stats.connect_ms,
                                last_first_audio_ms=self._stats.last_first_audio_ms,
                                last_interrupt_ms=int_ms,
                            )
                        partial = "".join(out_buf).strip()
                        if cur_turn_id:
                            self.assistant_stream_interrupted.emit(cur_turn_id, partial)
                        _clear_active_turn()
                        self._flush_mic_buffers()
                        self.audio_state.interrupt_to_listening()
                        self.voice_phase_changed.emit("listening", "Interrupted — listening...")
                        continue

                    # Drop trailing audio/text from an obsolete pre-Clear / Stop Speaking turn
                    if self._suppressed_generation == seen_gen:
                        if post_interrupt_user_spoke and (
                            getattr(sc, "output_transcription", None) or getattr(sc, "model_turn", None)
                        ):
                            self._suppressed_generation = -1
                            self._manual_interrupt_mono = 0.0
                            post_interrupt_user_spoke = False
                        elif getattr(sc, "turn_complete", False):
                            self._suppressed_generation = -1
                            self._manual_interrupt_mono = 0.0
                            post_interrupt_user_spoke = False
                            self._turn_in_progress = False
                            _clear_active_turn()
                            user_buf.clear()
                            continue
                        else:
                            continue

                    out_tr = getattr(sc, "output_transcription", None)
                    if out_tr and getattr(out_tr, "text", None):
                        self._turn_in_progress = True
                        _flush_user_transcript()
                        if self.audio_state.phase == AudioPhase.LISTENING:
                            self.audio_state.transition(AudioPhase.PROCESSING)
                            self.voice_phase_changed.emit("processing", "Generating response...")
                        if not cur_turn_id:
                            cur_turn_id = f"live-{uuid.uuid4().hex[:10]}"
                            self.assistant_stream_started.emit(cur_turn_id)
                        delta = out_tr.text
                        out_buf.append(delta)
                        _sync_active_turn()
                        self.assistant_stream_chunk.emit(cur_turn_id, delta)

                    model_turn = getattr(sc, "model_turn", None)
                    if model_turn and getattr(model_turn, "parts", None):
                        self._turn_in_progress = True
                        if user_buf:
                            self.user_transcript_ready.emit("".join(user_buf).strip())
                            user_buf.clear()
                        for part in model_turn.parts:
                            inline = getattr(part, "inline_data", None)
                            if inline and getattr(inline, "data", None):
                                if not cur_turn_id:
                                    cur_turn_id = f"live-{uuid.uuid4().hex[:10]}"
                                    self.assistant_stream_started.emit(cur_turn_id)
                                    _sync_active_turn()
                                if not first_audio_recorded:
                                    first_audio_recorded = True
                                    fa_ms = (time.perf_counter() - turn_t0) * 1000.0
                                    if self._stats is not None:
                                        self._stats = LiveSessionStats(
                                            model=self._stats.model,
                                            connect_ms=self._stats.connect_ms,
                                            last_first_audio_ms=fa_ms,
                                            last_interrupt_ms=self._stats.last_interrupt_ms,
                                        )
                                    self._cancel_tail_timer()
                                    self.audio_state.enter_speaking()
                                    self._flush_mic_buffers()
                                    if self._player is not None and hasattr(self._player, "set_expecting_more_audio"):
                                        self._player.set_expecting_more_audio(True)
                                    self.voice_phase_changed.emit("speaking", "Speaking (Gemini Live)...")
                                if self._player is not None:
                                    self._player.enqueue(inline.data)

                            part_text = getattr(part, "text", None)
                            if part_text and not out_tr:
                                if not cur_turn_id:
                                    cur_turn_id = f"live-{uuid.uuid4().hex[:10]}"
                                    self.assistant_stream_started.emit(cur_turn_id)
                                out_buf.append(part_text)
                                _sync_active_turn()
                                self.assistant_stream_chunk.emit(cur_turn_id, part_text)

                    if getattr(sc, "turn_complete", False):
                        self._turn_in_progress = False
                        if user_buf:
                            self.user_transcript_ready.emit("".join(user_buf).strip())
                            user_buf.clear()
                        full_reply = "".join(out_buf).strip()
                        if cur_turn_id:
                            self.assistant_stream_finished.emit(cur_turn_id, full_reply)
                        _clear_active_turn()
                        if self._player is not None and hasattr(self._player, "set_expecting_more_audio"):
                            self._player.set_expecting_more_audio(False)
                        # NEVER resume mic merely because text turn finished if audio is still playing/finishing
                        if (
                            (self._player is None or not self._player.is_playing)
                            and self.audio_state.phase not in {AudioPhase.SPEAKING, AudioPhase.PLAYBACK_FINISHING}
                        ):
                            self.audio_state.transition(AudioPhase.LISTENING)
                            self.voice_phase_changed.emit("listening", "Listening... Speak naturally anytime.")

        sender_audio = asyncio.create_task(_send_audio_loop()) if enable_mic_stream else None
        sender_text = asyncio.create_task(_send_text_loop())
        receiver = asyncio.create_task(_receive_loop())
        try:
            wait_tasks = [t for t in (sender_audio, sender_text, receiver) if t is not None]
            done, pending = await asyncio.wait(wait_tasks, return_when=asyncio.FIRST_EXCEPTION)
            for p in pending:
                p.cancel()
            for d in done:
                exc = d.exception()
                if exc is not None and not isinstance(exc, asyncio.CancelledError):
                    raise exc
        finally:
            for t in (sender_audio, sender_text, receiver, *list(self._active_tool_tasks)):
                if t is not None and not t.done():
                    t.cancel()
            self._active_tool_tasks.clear()
            if mic_stream is not None:
                try:
                    mic_stream.stop()
                    mic_stream.close()
                except Exception:
                    pass

    @staticmethod
    def _safe_put_nowait(q: asyncio.Queue[bytes], data: bytes) -> None:
        if q.full():
            try:
                q.get_nowait()
            except asyncio.QueueEmpty:
                pass
        try:
            q.put_nowait(data)
        except asyncio.QueueFull:
            pass

    async def _dispatch_tool_calls(self, session: Any, function_calls: list[Any]) -> None:
        if not function_calls or genai_types is None:
            return
        responses = []
        for fc in function_calls:
            call_id = str(getattr(fc, "id", "") or f"live_call_{uuid.uuid4().hex[:8]}")
            tool_name = str(getattr(fc, "name", "") or "")
            args = dict(getattr(fc, "args", None) or {})
            fut: concurrent.futures.Future[dict[str, Any]] = concurrent.futures.Future()
            with self._tools_lock:
                self._pending_tools[call_id] = fut
            self.tool_call_requested.emit(call_id, tool_name, args)
            result_dict = await asyncio.wrap_future(fut)
            responses.append(
                genai_types.FunctionResponse(
                    id=call_id,
                    name=tool_name,
                    response=result_dict,
                )
            )
        if not self._stop_event.is_set() and responses:
            await session.send_tool_response(function_responses=responses)
