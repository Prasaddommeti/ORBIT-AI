"""Optional free cloud neural Text-to-Speech provider using Microsoft Edge Read Aloud (separate from AI LLM)."""

from __future__ import annotations

import asyncio
import queue
import re
import threading
import time
from array import array
from dataclasses import dataclass
from typing import Iterator

from services.logging_service import get_logger

try:
    import aiohttp
    import edge_tts
    from edge_tts.constants import SEC_MS_GEC_VERSION, WSS_HEADERS, WSS_URL
    from edge_tts.drm import DRM
    from edge_tts.network import SSL_CTX, ws_receive_timeout
    from edge_tts.protocol import connect_id, date_to_string, get_headers_and_data
except ImportError:  # pragma: no cover - optional runtime fallback to local Windows SAPI
    aiohttp = None  # type: ignore[assignment]
    edge_tts = None  # type: ignore[assignment]

try:
    import miniaudio
except ImportError:  # pragma: no cover - optional runtime fallback to local Windows SAPI
    miniaudio = None  # type: ignore[assignment]


@dataclass(frozen=True, slots=True)
class CuratedNeuralVoice:
    """Verified neural voice profile offered alongside local offline Windows voices."""

    voice_id: str
    display_name: str
    locale: str
    gender: str
    style: str


# Only voices verified directly via live edge_tts.list_voices() synthesis probes.
VERIFIED_NEURAL_VOICES: tuple[CuratedNeuralVoice, ...] = (
    CuratedNeuralVoice(
        voice_id="en-US-AvaNeural",
        display_name="Ava (Neural)",
        locale="en_US",
        gender="Female",
        style="Warm, Expressive & Friendly (Recommended)",
    ),
    CuratedNeuralVoice(
        voice_id="en-US-EmmaNeural",
        display_name="Emma (Neural)",
        locale="en_US",
        gender="Female",
        style="Clear & Conversational",
    ),
    CuratedNeuralVoice(
        voice_id="en-US-JennyNeural",
        display_name="Jenny (Neural)",
        locale="en_US",
        gender="Female",
        style="Friendly & Considerate",
    ),
    CuratedNeuralVoice(
        voice_id="en-US-AriaNeural",
        display_name="Aria (Neural)",
        locale="en_US",
        gender="Female",
        style="Positive & Confident",
    ),
    CuratedNeuralVoice(
        voice_id="en-IN-NeerjaExpressiveNeural",
        display_name="Neerja Expressive (Neural)",
        locale="en_IN",
        gender="Female",
        style="Warm Expressive — India",
    ),
    CuratedNeuralVoice(
        voice_id="en-US-AndrewNeural",
        display_name="Andrew (Neural)",
        locale="en_US",
        gender="Male",
        style="Warm & Authentic Soft Male",
    ),
    CuratedNeuralVoice(
        voice_id="en-US-BrianNeural",
        display_name="Brian (Neural)",
        locale="en_US",
        gender="Male",
        style="Approachable & Sincere Male",
    ),
    CuratedNeuralVoice(
        voice_id="en-IN-PrabhatNeural",
        display_name="Prabhat (Neural)",
        locale="en_IN",
        gender="Male",
        style="Calm Friendly — India",
    ),
    CuratedNeuralVoice(
        voice_id="en-GB-HollieNeural",
        display_name="Hollie (Neural)",
        locale="en_GB",
        gender="Female",
        style="Friendly — UK",
    ),
    CuratedNeuralVoice(
        voice_id="en-GB-OliverNeural",
        display_name="Oliver (Neural)",
        locale="en_GB",
        gender="Male",
        style="Friendly — UK",
    ),
)

DEFAULT_NEURAL_VOICE_ID = "en-US-AvaNeural"

_NEURAL_ID_MAP: dict[str, CuratedNeuralVoice] = {
    v.voice_id.lower(): v for v in VERIFIED_NEURAL_VOICES
}
_NEURAL_PATTERN = re.compile(r"^[a-z]{2,3}-[A-Z]{2}-[A-Za-z]+Neural$")


def find_neural_voice(identifier: str) -> CuratedNeuralVoice | None:
    """Resolve a curated neural voice by exact ShortName or friendly partial match."""
    cleaned = (identifier or "").strip()
    if not cleaned:
        return None
    low = cleaned.lower()
    if low in _NEURAL_ID_MAP:
        return _NEURAL_ID_MAP[low]
    for voice in VERIFIED_NEURAL_VOICES:
        if low == voice.display_name.lower() or low in voice.voice_id.lower() or low in voice.display_name.lower():
            return voice
    return None


def is_neural_voice_id(voice_id: str) -> bool:
    """Return True if voice_id designates a cloud neural voice rather than a local SAPI token."""
    cleaned = (voice_id or "").strip()
    if not cleaned:
        return False
    return find_neural_voice(cleaned) is not None or bool(_NEURAL_PATTERN.match(cleaned))


def rate_multiplier_to_edge_str(speed_multiplier: float) -> str:
    """Convert ORBIT speech rate multiplier (0.5x..2.0x) to Edge TTS percentage offset."""
    clamped = max(0.5, min(2.0, float(speed_multiplier)))
    pct = int(round((clamped - 1.0) * 100.0))
    pct = max(-50, min(100, pct))
    return f"+{pct}%" if pct >= 0 else f"{pct}%"


def scale_pcm16_volume(pcm_bytes: bytes, volume: float) -> bytes:
    """Scale 16-bit PCM mono/stereo samples smoothly in [0.0, 1.0] without clipping distortion."""
    usable = len(pcm_bytes) - (len(pcm_bytes) % 2)
    if usable <= 0:
        return pcm_bytes
    clamped = max(0.0, min(1.0, float(volume)))
    if clamped >= 0.995:
        return pcm_bytes[:usable]
    if clamped <= 0.001:
        return b"\x00" * usable
    samples = array("h")
    samples.frombytes(pcm_bytes[:usable])
    for i, s in enumerate(samples):
        samples[i] = int(round(s * clamped))
    return samples.tobytes()


import html as _html
import xml.sax.saxutils as _saxutils


_EDGE_OUTPUT_FORMAT_96K = "audio-24khz-96kbitrate-mono-mp3"
_EDGE_OUTPUT_FORMAT_STREAM = "audio-24khz-48kbitrate-mono-mp3"


if miniaudio is not None:

    class _QueueMP3Source(miniaudio.StreamableSource):
        """In-memory non-greedy StreamableSource feeding WebSocket MP3 packets straight into miniaudio."""

        def __init__(self, q: "queue.Queue[bytes | None]", stop_event: threading.Event | None = None) -> None:
            self._q = q
            self._stop_event = stop_event
            self._buf = bytearray()
            self._eof = False

        def read(self, num_bytes: int) -> bytes:
            while not self._buf and not self._eof:
                if self._stop_event is not None and self._stop_event.is_set():
                    self._eof = True
                    break
                try:
                    item = self._q.get(timeout=0.02)
                except queue.Empty:
                    continue
                if item is None:
                    self._eof = True
                    break
                self._buf.extend(item)
            while len(self._buf) < min(num_bytes, 1440) and not self._eof:
                try:
                    item = self._q.get_nowait()
                except queue.Empty:
                    break
                if item is None:
                    self._eof = True
                    break
                self._buf.extend(item)
            if not self._buf:
                return b""
            n = min(num_bytes, len(self._buf))
            out = bytes(self._buf[:n])
            del self._buf[:n]
            return out


class EdgeNeuralTTSProvider:
    """Synthesizes natural Microsoft neural speech via Edge Read Aloud with persistent TLS & streaming decode."""

    def __init__(self) -> None:
        self._logger = get_logger("neural_tts_provider")
        self._loop_lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._loop_thread: threading.Thread | None = None
        self._aio_session: Any = None
        self._warm_ws: Any = None
        self._warm_ws_fmt: str = ""
        self._warm_ws_mono: float = 0.0
        self._prewarm_future: Any = None
        self._shutting_down: bool = False

    def _ensure_loop(self) -> asyncio.AbstractEventLoop:
        with self._loop_lock:
            if self._loop is not None and self._loop.is_running():
                return self._loop
            self._shutting_down = False
            ready = threading.Event()
            created: list[asyncio.AbstractEventLoop] = []

            def _runner() -> None:
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
                created.append(loop)
                ready.set()
                try:
                    loop.run_forever()
                finally:
                    try:
                        pending = [t for t in asyncio.all_tasks(loop) if not t.done()]
                        for t in pending:
                            t.cancel()
                        if pending:
                            loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
                    except Exception:
                        pass
                    try:
                        if self._aio_session is not None and not self._aio_session.closed:
                            loop.run_until_complete(self._aio_session.close())
                    except Exception:
                        pass
                    loop.close()

            th = threading.Thread(target=_runner, name="orbit-edge-tts-loop", daemon=True)
            th.start()
            ready.wait(timeout=2.0)
            self._loop_thread = th
            self._loop = created[0]
            return self._loop

    async def _get_session(self) -> Any:
        if aiohttp is None:
            raise RuntimeError("aiohttp unavailable")
        if self._aio_session is None or self._aio_session.closed:
            timeout = aiohttp.ClientTimeout(total=None, sock_connect=3.5, sock_read=5.5)
            self._aio_session = aiohttp.ClientSession(trust_env=True, timeout=timeout)
        return self._aio_session

    async def _connect_configured_ws(self, output_format: str) -> Any:
        session = await self._get_session()
        url = (
            f"{WSS_URL}&ConnectionId={connect_id()}"
            f"&Sec-MS-GEC={DRM.generate_sec_ms_gec()}"
            f"&Sec-MS-GEC-Version={SEC_MS_GEC_VERSION}"
        )
        ws = await session.ws_connect(
            url,
            compress=15,
            headers=DRM.headers_with_muid(WSS_HEADERS),
            ssl=SSL_CTX,
            **ws_receive_timeout(6),
        )
        ts = date_to_string()
        cfg_msg = (
            f"X-Timestamp:{ts}\r\n"
            "Content-Type:application/json; charset=utf-8\r\n"
            "Path:speech.config\r\n\r\n"
            '{"context":{"synthesis":{"audio":{"metadataoptions":'
            '{"sentenceBoundaryEnabled":"false","wordBoundaryEnabled":"false"},'
            f'"outputFormat":"{output_format}"'
            "}}}}\r\n"
        )
        await ws.send_str(cfg_msg)
        return ws

    async def _acquire_ws(self, output_format: str) -> Any:
        ws = self._warm_ws
        fmt = self._warm_ws_fmt
        ts = self._warm_ws_mono
        self._warm_ws = None
        self._warm_ws_fmt = ""
        self._warm_ws_mono = 0.0
        if ws is not None and not ws.closed and fmt == output_format and (time.monotonic() - ts) < 7.0:
            return ws
        if ws is not None and not ws.closed:
            try:
                await ws.close()
            except Exception:
                pass
        return await self._connect_configured_ws(output_format)

    async def _prewarm_coro(self, output_format: str = _EDGE_OUTPUT_FORMAT_STREAM) -> None:
        if aiohttp is None or edge_tts is None:
            return
        try:
            existing = self._warm_ws
            if (
                existing is not None
                and not existing.closed
                and self._warm_ws_fmt == output_format
                and (time.monotonic() - self._warm_ws_mono) < 6.0
            ):
                return
            if existing is not None and not existing.closed:
                await existing.close()
            t0 = time.perf_counter()
            ws = await self._connect_configured_ws(output_format)
            self._warm_ws = ws
            self._warm_ws_fmt = output_format
            self._warm_ws_mono = time.monotonic()
            self._logger.debug("[TIMING] edge_ws_prewarm_ms=%.1f", (time.perf_counter() - t0) * 1000.0)
        except Exception as exc:
            self._logger.debug("Edge WS prewarm skipped/failed cleanly: %s", exc)

    def prewarm_websocket(self, output_format: str = _EDGE_OUTPUT_FORMAT_STREAM) -> None:
        """Asynchronously pre-connect Edge Read Aloud WebSocket while Gemini generates (~0 ms wait)."""
        if self._shutting_down or not self.is_available or aiohttp is None or edge_tts is None:
            return
        try:
            loop = self._ensure_loop()
            if self._shutting_down or not loop.is_running():
                return
            self._prewarm_future = asyncio.run_coroutine_threadsafe(self._prewarm_coro(output_format), loop)
        except Exception:
            pass

    @staticmethod
    def _build_ssml_msg(clean_text: str, resolved_voice: str, rate_str: str) -> str:
        safe_text = _saxutils.escape(re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", clean_text))
        req_id = connect_id()
        ts = date_to_string()
        ssml = (
            "<speak version='1.0' xmlns='http://www.w3.org/2001/10/synthesis' xml:lang='en-US'>"
            f"<voice name='{_html.escape(resolved_voice, quote=True)}'>"
            f"<prosody pitch='+0Hz' rate='{rate_str}' volume='+0%'>{safe_text}</prosody>"
            "</voice></speak>"
        )
        return (
            f"X-RequestId:{req_id}\r\n"
            "Content-Type:application/ssml+xml\r\n"
            f"X-Timestamp:{ts}Z\r\n"
            "Path:ssml\r\n\r\n"
            f"{ssml}"
        )

    @property
    def is_available(self) -> bool:
        """Return True when edge-tts and miniaudio packages are importable."""
        return edge_tts is not None and miniaudio is not None

    def list_voices(self) -> list[CuratedNeuralVoice]:
        """Return verified English neural voices ordered with warm female options first."""
        return list(VERIFIED_NEURAL_VOICES)

    async def _fetch_mp3_96k(
        self,
        clean_text: str,
        resolved_voice: str,
        rate_str: str,
        stop_event: threading.Event | None,
    ) -> bytes:
        """Fetch higher-clarity 96 kbps 24 kHz mono MP3 from Edge Read Aloud (falls back if rejected)."""
        if aiohttp is None or edge_tts is None:
            raise RuntimeError("aiohttp/edge_tts unavailable")

        safe_text = _saxutils.escape(re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", clean_text))
        req_id = connect_id()
        ts = date_to_string()
        ssml = (
            "<speak version='1.0' xmlns='http://www.w3.org/2001/10/synthesis' xml:lang='en-US'>"
            f"<voice name='{_html.escape(resolved_voice, quote=True)}'>"
            f"<prosody pitch='+0Hz' rate='{rate_str}' volume='+0%'>{safe_text}</prosody>"
            "</voice></speak>"
        )
        cfg_msg = (
            f"X-Timestamp:{ts}\r\n"
            "Content-Type:application/json; charset=utf-8\r\n"
            "Path:speech.config\r\n\r\n"
            '{"context":{"synthesis":{"audio":{"metadataoptions":{'
            '"sentenceBoundaryEnabled":"false","wordBoundaryEnabled":"false"},'
            f'"outputFormat":"{_EDGE_OUTPUT_FORMAT_96K}"'
            "}}}}\r\n"
        )
        ssml_msg = (
            f"X-RequestId:{req_id}\r\n"
            "Content-Type:application/ssml+xml\r\n"
            f"X-Timestamp:{ts}Z\r\n"
            "Path:ssml\r\n\r\n"
            f"{ssml}"
        )

        ssml_msg = self._build_ssml_msg(clean_text, resolved_voice, rate_str)
        mp3_buf = bytearray()
        turn_ended = False
        ws = await self._acquire_ws(_EDGE_OUTPUT_FORMAT_96K)
        try:
            await ws.send_str(ssml_msg)
            async for msg in ws:
                if stop_event is not None and stop_event.is_set():
                    return b""
                if msg.type == aiohttp.WSMsgType.BINARY and len(msg.data) >= 2:
                    hdr_len = int.from_bytes(msg.data[:2], "big")
                    if 2 + hdr_len < len(msg.data):
                        mp3_buf.extend(msg.data[2 + hdr_len :])
                elif msg.type == aiohttp.WSMsgType.TEXT:
                    raw = msg.data.encode("utf-8")
                    params, _ = get_headers_and_data(raw, raw.find(b"\r\n\r\n"))
                    if params.get(b"Path") == b"turn.end":
                        turn_ended = True
                        break
        finally:
            try:
                await ws.close()
            except Exception:
                pass
        if not turn_ended or not mp3_buf:
            raise RuntimeError("96 kbps stream did not complete cleanly.")
        return bytes(mp3_buf)

    async def _stream_mp3_to_queue(
        self,
        clean_text: str,
        resolved_voice: str,
        rate_str: str,
        out_q: "queue.Queue[bytes | None]",
        err_box: list[BaseException | None],
        stop_event: threading.Event | None,
    ) -> None:
        if aiohttp is None or edge_tts is None:
            err_box[0] = RuntimeError("aiohttp/edge_tts unavailable")
            out_q.put(None)
            return
        ssml_msg = self._build_ssml_msg(clean_text, resolved_voice, rate_str)
        got_audio = False
        turn_ended = False
        ws = None
        try:
            ws = await self._acquire_ws(_EDGE_OUTPUT_FORMAT_STREAM)
            await ws.send_str(ssml_msg)
            # Pre-warm next WebSocket for sentence 2 cleanly in parallel while sentence 1 downloads
            asyncio.create_task(self._prewarm_coro(_EDGE_OUTPUT_FORMAT_STREAM))
            async for msg in ws:
                if stop_event is not None and stop_event.is_set():
                    break
                if msg.type == aiohttp.WSMsgType.BINARY and len(msg.data) >= 2:
                    hdr_len = int.from_bytes(msg.data[:2], "big")
                    if 2 + hdr_len < len(msg.data):
                        got_audio = True
                        out_q.put(msg.data[2 + hdr_len :])
                elif msg.type == aiohttp.WSMsgType.TEXT:
                    raw = msg.data.encode("utf-8")
                    params, _ = get_headers_and_data(raw, raw.find(b"\r\n\r\n"))
                    if params.get(b"Path") == b"turn.end":
                        turn_ended = True
                        break
            if not got_audio and (stop_event is None or not stop_event.is_set()):
                err_box[0] = RuntimeError(f"Edge stream produced empty audio (turn_ended={turn_ended}).")
        except Exception as exc:
            if not got_audio:
                err_box[0] = exc
            else:
                self._logger.debug("Edge stream ended after audio: %s", exc)
        finally:
            if ws is not None:
                try:
                    await ws.close()
                except Exception:
                    pass
            out_q.put(None)

    def stream_pcm16_chunks(
        self,
        text: str,
        voice_id: str = DEFAULT_NEURAL_VOICE_ID,
        rate_multiplier: float = 1.15,
        stop_event: threading.Event | None = None,
        timeout_seconds: float = 5.5,
    ) -> Iterator[tuple[bytes, int]]:
        """Stream decoded 24 kHz mono PCM16 chunks continuously as Edge WebSocket frames arrive."""
        if not self.is_available:
            raise RuntimeError("Neural TTS dependencies (edge-tts / miniaudio) are not installed.")
        clean = (text or "").strip()
        if not clean:
            return

        t0 = time.perf_counter()
        rate_str = rate_multiplier_to_edge_str(rate_multiplier)
        resolved_voice = voice_id.strip() or DEFAULT_NEURAL_VOICE_ID
        matched = find_neural_voice(resolved_voice)
        if matched is not None:
            resolved_voice = matched.voice_id

        mp3_q: queue.Queue[bytes | None] = queue.Queue()
        err_box: list[BaseException | None] = [None]
        loop = self._ensure_loop()
        fut = asyncio.run_coroutine_threadsafe(
            self._stream_mp3_to_queue(clean, resolved_voice, rate_str, mp3_q, err_box, stop_event),
            loop,
        )

        first_item: bytes | None = None
        deadline = time.monotonic() + timeout_seconds
        while first_item is None:
            if stop_event is not None and stop_event.is_set():
                fut.cancel()
                return
            if time.monotonic() >= deadline:
                fut.cancel()
                raise TimeoutError("Edge TTS streaming timed out before first audio chunk.")
            try:
                item = mp3_q.get(timeout=0.02)
                if item is None:
                    if err_box[0] is not None:
                        raise err_box[0]
                    return
                first_item = item
            except queue.Empty:
                continue

        src = _QueueMP3Source(mp3_q, stop_event=stop_event)
        src._buf.extend(first_item)
        gen = miniaudio.stream_any(
            src,
            source_format=miniaudio.FileFormat.MP3,
            output_format=miniaudio.SampleFormat.SIGNED16,
            nchannels=1,
            sample_rate=24000,
            frames_to_read=1200,
        )
        emitted_first = False
        lead_buf = bytearray()
        for pcm_arr in gen:
            if stop_event is not None and stop_event.is_set():
                break
            pcm_bytes = pcm_arr.tobytes()
            if not pcm_bytes:
                continue
            if not emitted_first:
                lead_buf.extend(pcm_bytes)
                # Coalesce pure encoder lead-in silence up to 100 ms max so first chunk starts fast with real audio
                if max((abs(s) for s in pcm_arr), default=0) < 12 and len(lead_buf) < 4800:
                    continue
                out_first = bytes(lead_buf)
                lead_buf.clear()
                emitted_first = True
                self._logger.debug(
                    "[TIMING] neural_first_pcm_chunk_ms=%.1f bytes=%d",
                    (time.perf_counter() - t0) * 1000.0,
                    len(out_first),
                )
                yield out_first, 24000
                continue
            yield pcm_bytes, 24000
        if not emitted_first and lead_buf:
            yield bytes(lead_buf), 24000
        if not emitted_first and err_box[0] is not None:
            raise err_box[0]

    async def _fetch_mp3_bytes(
        self,
        clean_text: str,
        resolved_voice: str,
        rate_str: str,
        stop_event: threading.Event | None,
    ) -> bytes:
        try:
            mp3_bytes = await self._fetch_mp3_96k(clean_text, resolved_voice, rate_str, stop_event)
            if mp3_bytes or (stop_event is not None and stop_event.is_set()):
                return mp3_bytes
        except Exception as exc:
            self._logger.debug("96 kbps Edge stream unavailable (%s); retrying standard edge-tts.", exc)

        assert edge_tts is not None
        comm = edge_tts.Communicate(clean_text, resolved_voice, rate=rate_str)
        mp3_buf = bytearray()
        async for chunk in comm.stream():
            if stop_event is not None and stop_event.is_set():
                return b""
            if chunk.get("type") == "audio":
                data = chunk.get("data")
                if data:
                    mp3_buf.extend(data)
        return bytes(mp3_buf)

    def synthesize_native_pcm16(
        self,
        text: str,
        voice_id: str = DEFAULT_NEURAL_VOICE_ID,
        rate_multiplier: float = 1.15,
        stop_event: threading.Event | None = None,
        timeout_seconds: float = 5.5,
    ) -> tuple[bytes, int]:
        """Synthesize text into native 24 kHz mono signed 16-bit PCM bytes (zero internal resampling)."""
        if not self.is_available:
            raise RuntimeError("Neural TTS dependencies (edge-tts / miniaudio) are not installed.")
        clean = (text or "").strip()
        if not clean:
            return b"", 24000

        import time as _time
        t0 = _time.perf_counter()
        rate_str = rate_multiplier_to_edge_str(rate_multiplier)
        resolved_voice = voice_id.strip() or DEFAULT_NEURAL_VOICE_ID
        matched = find_neural_voice(resolved_voice)
        if matched is not None:
            resolved_voice = matched.voice_id

        loop = self._ensure_loop()
        fut = asyncio.run_coroutine_threadsafe(
            self._fetch_mp3_bytes(clean, resolved_voice, rate_str, stop_event),
            loop,
        )
        mp3_bytes = fut.result(timeout=timeout_seconds)
        if stop_event is not None and stop_event.is_set():
            return b"", 24000
        if not mp3_bytes:
            raise RuntimeError(f"Neural voice '{resolved_voice}' returned empty audio stream.")

        assert miniaudio is not None
        info = miniaudio.mp3_get_info(mp3_bytes)
        native_sr = max(16000, int(getattr(info, "sample_rate", 24000) or 24000))
        decoded = miniaudio.decode(
            mp3_bytes,
            output_format=miniaudio.SampleFormat.SIGNED16,
            nchannels=1,
            sample_rate=native_sr,
        )
        self._logger.debug(
            "[TIMING] neural_synth_ms=%.1f chars=%d bytes=%d",
            (_time.perf_counter() - t0) * 1000.0,
            len(clean),
            len(decoded.samples),
        )
        return bytes(decoded.samples), native_sr

    def synthesize_pcm16(
        self,
        text: str,
        voice_id: str = DEFAULT_NEURAL_VOICE_ID,
        rate_multiplier: float = 1.15,
        target_sr: int = 48000,
        stop_event: threading.Event | None = None,
        timeout_seconds: float = 5.5,
    ) -> bytes:
        """Synthesize text into signed 16-bit mono PCM bytes at `target_sr`."""
        pcm_native, native_sr = self.synthesize_native_pcm16(
            text=text,
            voice_id=voice_id,
            rate_multiplier=rate_multiplier,
            stop_event=stop_event,
            timeout_seconds=timeout_seconds,
        )
        if not pcm_native or int(target_sr) == native_sr:
            return pcm_native
        if int(target_sr) == native_sr * 2:
            return upsample_2x_windowed_sinc_pcm16(pcm_native)
        # Fallback to miniaudio only if caller requested a non-2x arbitrary sample rate
        assert miniaudio is not None
        from services.text_to_speech import _resample_pcm16_cubic
        return _resample_pcm16_cubic(pcm_native, src_rate=native_sr, dst_rate=int(target_sr))

    def shutdown(self) -> None:
        """Close persistent HTTP/WebSocket session and background event-loop thread cleanly."""
        self._shutting_down = True
        with self._loop_lock:
            loop = self._loop
            th = self._loop_thread
            warm_ws = self._warm_ws
            prewarm_fut = self._prewarm_future
            self._warm_ws = None
            self._warm_ws_fmt = ""
            self._warm_ws_mono = 0.0
            self._prewarm_future = None
            self._loop = None
            self._loop_thread = None
        if prewarm_fut is not None and not prewarm_fut.done():
            try:
                prewarm_fut.cancel()
            except Exception:
                pass
        if loop is not None and loop.is_running():
            async def _close_ws() -> None:
                if warm_ws is not None and not warm_ws.closed:
                    try:
                        await warm_ws.close()
                    except Exception:
                        pass

            try:
                fut = asyncio.run_coroutine_threadsafe(_close_ws(), loop)
                fut.result(timeout=0.5)
            except Exception:
                pass
            try:
                loop.call_soon_threadsafe(loop.stop)
            except Exception:
                pass
        if th is not None and th.is_alive() and th is not threading.current_thread():
            th.join(timeout=1.5)


def _build_sinc_taps() -> tuple[float, ...]:
    import math
    raw = [
        (math.sin(math.pi * (k - 0.5)) / (math.pi * (k - 0.5)))
        * (0.54 - 0.46 * math.cos(2.0 * math.pi * ((k - 0.5) + 4.0) / 8.0))
        for k in range(-3, 5)
    ]
    norm = sum(raw)
    return tuple(t / norm for t in raw)


_SINC_TAPS = _build_sinc_taps()


def upsample_2x_windowed_sinc_pcm16(pcm_bytes: bytes) -> bytes:
    """Zero-phase 8-tap Hamming-windowed sinc 2x upsampler (24 kHz -> 48 kHz) avoiding linear aliasing."""
    usable = len(pcm_bytes) - (len(pcm_bytes) % 2)
    if usable < 4:
        return pcm_bytes
    src = array("h")
    src.frombytes(pcm_bytes[:usable])
    n = len(src)
    t0c, t1c, t2c, t3c, t4c, t5c, t6c, t7c = _SINC_TAPS
    padded = [src[0]] * 3 + list(src) + [src[-1]] * 4
    dst = array("h", [0] * (n * 2))
    dst[0::2] = src
    odd = [
        max(
            -32768,
            min(
                32767,
                int(
                    round(
                        padded[i] * t0c
                        + padded[i + 1] * t1c
                        + padded[i + 2] * t2c
                        + padded[i + 3] * t3c
                        + padded[i + 4] * t4c
                        + padded[i + 5] * t5c
                        + padded[i + 6] * t6c
                        + padded[i + 7] * t7c
                    )
                ),
            ),
        )
        for i in range(n)
    ]
    dst[1::2] = array("h", odd)
    return dst.tobytes()
