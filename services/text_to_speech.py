"""Windows Text-to-Speech service using OneCore/SAPI voices, native-rate PCM playback, and Qt fallback."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import html
import math
import queue
import re
import threading
import time
from array import array
from collections import deque
from dataclasses import dataclass
from typing import Any, Protocol

from PySide6.QtCore import QObject, QThread, Signal
from PySide6.QtTextToSpeech import QTextToSpeech, QVoice

from services.logging_service import get_logger
from services.neural_tts_provider import (
    DEFAULT_NEURAL_VOICE_ID,
    EdgeNeuralTTSProvider,
    find_neural_voice,
    is_neural_voice_id,
    scale_pcm16_volume,
    upsample_2x_windowed_sinc_pcm16,
)

try:
    import comtypes
    import comtypes.client
except ImportError:  # pragma: no cover - optional if falling back to Qt
    comtypes = None  # type: ignore[assignment]

try:
    import sounddevice as sd
except ImportError:  # pragma: no cover - handled gracefully at runtime
    sd = None  # type: ignore[assignment]


_ONECORE_VOICES_CAT = r"HKEY_LOCAL_MACHINE\SOFTWARE\Microsoft\Speech_OneCore\Voices"
_SPF_IS_XML = 8

_WARM_FEMALE_NAMES = ("aria", "jenny", "ava", "michelle", "sonia", "zira", "hazel", "susan", "catherine", "heera")
_SOFT_MALE_NAMES = ("mark", "guy", "ryan", "christopher", "eric", "david", "george")


@dataclass(frozen=True, slots=True)
class VoiceInfo:
    """Metadata describing an installed or neural TTS voice."""

    name: str
    locale: str
    role: str = ""
    provider: str = "sapi"
    is_neural: bool = False


@dataclass(frozen=True, slots=True)
class AudioOutputDeviceInfo:
    """Metadata describing an available Windows audio playback device."""

    index: int
    name: str
    is_default: bool = False


def rank_voice_priority(name: str) -> tuple[int, str]:
    """Rank natural OneCore female voices first, then soft male alternatives, then legacy Desktop voices."""
    low = name.lower()
    is_legacy = "desktop" in low
    is_en = "english" in low or "en_" in low or "en-" in low or "zira" in low or "mark" in low or "david" in low

    for idx, fname in enumerate(_WARM_FEMALE_NAMES):
        if fname in low:
            tier = (0 if not is_legacy else 40) + idx
            return (tier, low)
    for idx, mname in enumerate(_SOFT_MALE_NAMES):
        if mname in low:
            tier = (15 if not is_legacy else 55) + idx
            return (tier, low)
    return (30 if (is_en and not is_legacy) else 70, low)


def describe_voice_role(name: str) -> str:
    """Return a concise user-friendly voice style hint for Settings."""
    low = name.lower()
    is_legacy = "desktop" in low
    if any(k in low for k in ("aria", "jenny", "ava", "michelle", "sonia")):
        return "Natural Female"
    if "zira" in low:
        return "Classic Female" if is_legacy else "Warm Female (Recommended)"
    if any(k in low for k in ("hazel", "susan", "catherine", "heera")):
        return "Female"
    if "mark" in low:
        return "Soft Male Alternative"
    if "david" in low:
        return "Classic Male" if is_legacy else "Male Alternative"
    return "Windows Voice"


_OUTPUT_CACHE_LOCK = threading.Lock()
_OUTPUT_CACHE: list[AudioOutputDeviceInfo] | None = None
_OUTPUT_CACHE_MONO = 0.0
_OUTPUT_CACHE_SD_ID = 0


def invalidate_audio_output_cache() -> None:
    """Clear cached audio output device list (e.g. after device change/error)."""
    global _OUTPUT_CACHE, _OUTPUT_CACHE_MONO
    with _OUTPUT_CACHE_LOCK:
        _OUTPUT_CACHE = None
        _OUTPUT_CACHE_MONO = 0.0


def list_audio_outputs(refresh: bool = False) -> list[AudioOutputDeviceInfo]:
    """Return available Windows audio output devices deduplicated by name."""
    global _OUTPUT_CACHE, _OUTPUT_CACHE_MONO, _OUTPUT_CACHE_SD_ID
    if sd is None:
        return []
    cur_sd_id = id(sd)
    now = time.monotonic()
    with _OUTPUT_CACHE_LOCK:
        if (
            not refresh
            and _OUTPUT_CACHE is not None
            and _OUTPUT_CACHE_SD_ID == cur_sd_id
            and (now - _OUTPUT_CACHE_MONO) < 5.0
        ):
            return list(_OUTPUT_CACHE)

    default_out = -1
    try:
        out_val = sd.default.device[1]
        if out_val is not None:
            default_out = int(out_val)
    except Exception:
        default_out = -1

    try:
        raw_devices = sd.query_devices()
        hostapis = sd.query_hostapis()
    except Exception:
        return []

    preferred_order = {"Windows WASAPI": 0, "Windows DirectSound": 1, "MME": 2}
    if default_out < 0:
        for h in hostapis:
            if h.get("name") in ("Windows WASAPI", "MME") and int(h.get("default_output_device", -1)) >= 0:
                default_out = int(h["default_output_device"])
                break
    default_out_name = ""
    if 0 <= default_out < len(raw_devices):
        default_out_name = str(raw_devices[default_out].get("name", "")).strip()

    seen: dict[str, AudioOutputDeviceInfo] = {}
    ranks: dict[str, int] = {}

    for idx, dev in enumerate(raw_devices):
        if int(dev.get("max_output_channels", 0)) <= 0:
            continue
        name = str(dev.get("name", f"Output {idx}")).strip()
        if not name or "Sound Mapper" in name or "Primary Sound Driver" in name:
            continue
        api_idx = int(dev.get("hostapi", 0))
        api_name = (
            str(hostapis[api_idx].get("name", ""))
            if 0 <= api_idx < len(hostapis)
            else ""
        )
        if api_name == "Windows WDM-KS":
            continue
        rank = preferred_order.get(api_name, 5)
        is_def = (idx == default_out) or bool(default_out_name and name == default_out_name)
        if name not in seen or rank < ranks[name] or (is_def and not seen[name].is_default):
            ranks[name] = rank
            seen[name] = AudioOutputDeviceInfo(index=idx, name=name, is_default=is_def)

    devices = list(seen.values())
    devices.sort(key=lambda d: (0 if d.is_default else 1, d.name.lower()))
    with _OUTPUT_CACHE_LOCK:
        _OUTPUT_CACHE = list(devices)
        _OUTPUT_CACHE_MONO = time.monotonic()
        _OUTPUT_CACHE_SD_ID = cur_sd_id
    return devices


def _select_sapi_format_type(target_sr: int) -> tuple[int, int]:
    """Choose SAPI SpMemoryStream format matching the output hardware sample rate directly."""
    if target_sr == 44100:
        return 34, 44100  # SAFT44kHz16BitMono (zero resampling needed on 44.1 kHz sinks)
    return 38, 48000  # SAFT48kHz16BitMono (zero resampling needed on 48 kHz WASAPI sinks)


def _apply_soft_edge_envelope(pcm_bytes: bytes, sample_rate: int, fade_ms: float = 4.0) -> bytes:
    """Apply a subtle cosine fade-in/out (~4 ms) on audio edges to eliminate WASAPI stream clicks."""
    usable = len(pcm_bytes) - (len(pcm_bytes) % 2)
    if usable < 8:
        return pcm_bytes
    samples = array("h")
    samples.frombytes(pcm_bytes[:usable])
    fade_samples = min(len(samples) // 4, max(16, int(sample_rate * fade_ms / 1000.0)))
    for i in range(fade_samples):
        gain = 0.5 * (1.0 - math.cos(math.pi * i / fade_samples))
        samples[i] = int(round(samples[i] * gain))
        end_idx = len(samples) - 1 - i
        samples[end_idx] = int(round(samples[end_idx] * gain))
    return samples.tobytes()


def _resample_pcm16_cubic(pcm_bytes: bytes, src_rate: int, dst_rate: int) -> bytes:
    """High-quality Catmull-Rom cubic interpolation when an output endpoint uses a non-44.1/48k rate."""
    if src_rate == dst_rate or dst_rate <= 0 or src_rate <= 0:
        return pcm_bytes
    usable = len(pcm_bytes) - (len(pcm_bytes) % 2)
    if usable < 8:
        return pcm_bytes
    src = array("h")
    src.frombytes(pcm_bytes[:usable])
    n_src = len(src)
    n_dst = max(1, int(round(n_src * (dst_rate / src_rate))))
    dst = array("h", [0] * n_dst)
    ratio = (n_src - 1) / max(1, n_dst - 1)

    for i in range(n_dst):
        pos = i * ratio
        idx = int(pos)
        t = pos - idx
        p0 = src[max(0, idx - 1)]
        p1 = src[idx]
        p2 = src[min(n_src - 1, idx + 1)]
        p3 = src[min(n_src - 1, idx + 2)]
        t2 = t * t
        t3 = t2 * t
        val = 0.5 * (
            (2.0 * p1)
            + (-p0 + p2) * t
            + (2.0 * p0 - 5.0 * p1 + 4.0 * p2 - p3) * t2
            + (-p0 + 3.0 * p1 - 3.0 * p2 + p3) * t3
        )
        if val > 32767.0:
            dst[i] = 32767
        elif val < -32768.0:
            dst[i] = -32768
        else:
            dst[i] = int(round(val))
    return dst.tobytes()


def _mono_to_stereo_pcm16(pcm_bytes: bytes) -> bytes:
    """Duplicate 16-bit mono PCM samples into L/R stereo frames for stereo WASAPI endpoints."""
    usable = len(pcm_bytes) - (len(pcm_bytes) % 2)
    if usable <= 0:
        return pcm_bytes
    src = array("h")
    src.frombytes(pcm_bytes[:usable])
    stereo = array("h", [0] * (len(src) * 2))
    stereo[0::2] = src
    stereo[1::2] = src
    return stereo.tobytes()


def _normalize_url_for_speech(match: re.Match[str]) -> str:
    raw = match.group(0)
    host = re.sub(r"^https?://(?:www\.)?", "", raw, flags=re.I).split("/", 1)[0].split("?", 1)[0]
    return host.replace(".", " dot ")


def clean_text_for_speech(text: str) -> str:
    """Prepare text cleanly for natural spoken prosody (markdown, URLs, currency, units, and abbreviations)."""
    cleaned = re.sub(r"\[([^\]]+)\]\([^\)]+\)", r"\1", text)
    cleaned = re.sub(r"```.*?```", " code snippet omitted. ", cleaned, flags=re.DOTALL)
    cleaned = re.sub(r"https?://\S+", _normalize_url_for_speech, cleaned)
    cleaned = cleaned.replace("**", "").replace("__", "").replace("`", "")
    cleaned = re.sub(r"(?m)^\s*#{1,6}\s+(.+?)\s*$", r"\1.", cleaned)
    cleaned = re.sub(r"(?m)^\s*[-*•]\s+", "", cleaned)
    cleaned = re.sub(r"(?m)^\s*(\d+)\)\s+", r"\1. ", cleaned)
    cleaned = re.sub(r"\s*(?:—|–|--)\s*", ", ", cleaned)

    # Expand currencies cleanly before stripping non-speech punctuation
    currency_patterns = (
        (r"\$([0-9]+(?:,[0-9]{3})*(?:\.[0-9]+)?)\b", r"\1 dollars"),
        (r"₹\s*([0-9]+(?:,[0-9]{3})*(?:\.[0-9]+)?)\b", r"\1 rupees"),
        (r"€\s*([0-9]+(?:,[0-9]{3})*(?:\.[0-9]+)?)\b", r"\1 euros"),
        (r"£\s*([0-9]+(?:,[0-9]{3})*(?:\.[0-9]+)?)\b", r"\1 pounds"),
    )
    for pat, repl in currency_patterns:
        cleaned = re.sub(pat, repl, cleaned)

    # Expand common abbreviations and measurements naturally
    replacements = (
        (r"\be\.g\.,?", "for example,"),
        (r"\bi\.e\.,?", "that is,"),
        (r"\betc\b\.?", "and so on"),
        (r"\bvs\.?\b", "versus"),
        (r"\bapprox\.?\b", "approximately"),
        (r"\bDr\.\s*", "Doctor "),
        (r"\bMr\.\s*", "Mister "),
        (r"\bMrs\.\s*", "Missus "),
        (r"\bProf\.\s*", "Professor "),
        (r"(\d+(?:\.\d+)?)\s*%", r"\1 percent"),
        (r"(\d+(?:\.\d+)?)\s*°C\b", r"\1 degrees Celsius"),
        (r"(\d+(?:\.\d+)?)\s*°F\b", r"\1 degrees Fahrenheit"),
        (r"(\d+(?:\.\d+)?)\s*TB\b", r"\1 terabytes"),
        (r"(\d+(?:\.\d+)?)\s*GB\b", r"\1 gigabytes"),
        (r"(\d+(?:\.\d+)?)\s*MB\b", r"\1 megabytes"),
        (r"(\d+(?:\.\d+)?)\s*KB\b", r"\1 kilobytes"),
        (r"(\d+(?:\.\d+)?)\s*GHz\b", r"\1 gigahertz"),
        (r"(\d+(?:\.\d+)?)\s*MHz\b", r"\1 megahertz"),
        (r"(\d+(?:\.\d+)?)\s*fps\b", r"\1 frames per second"),
        (r"(\d+(?:\.\d+)?)\s*ms\b", r"\1 milliseconds"),
    )
    for pat, repl in replacements:
        cleaned = re.sub(pat, repl, cleaned, flags=re.IGNORECASE if pat.startswith(r"\b") else 0)

    # Strip non-speech emojis/pictographs cleanly while preserving readable ASCII & accented text
    cleaned = re.sub(r"[^\w\s.,!?;:'\"()\-\/+@&]", " ", cleaned)
    # Add natural clause pauses on line breaks lacking punctuation
    cleaned = re.sub(r"([^\.\!\?\,\;\:\n])\s*\n+", r"\1. ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def prepare_speech_paragraphs(text: str, max_chunk_chars: int = 420) -> list[str]:
    """Split raw text on paragraph breaks into naturally paced speech chunks."""
    if not text or not text.strip():
        return []
    blocks = re.split(r"\n\s*\n+", text.strip())
    chunks: list[str] = []
    for block in blocks:
        cleaned = clean_text_for_speech(block)
        if not cleaned:
            continue
        if len(cleaned) <= max_chunk_chars:
            chunks.append(cleaned)
            continue
        sentences = re.split(r"(?<=[.!?])\s+", cleaned)
        buf = ""
        for sent in sentences:
            if not sent:
                continue
            if buf and len(buf) + 1 + len(sent) > max_chunk_chars:
                chunks.append(buf)
                buf = sent
            else:
                buf = f"{buf} {sent}".strip() if buf else sent
        if buf:
            chunks.append(buf)
    if not chunks:
        single = clean_text_for_speech(text)
        if single:
            chunks.append(single)
    return chunks


def build_sapi_xml(clean_text: str, pitch: int = 0, sentence_pause_ms: int = 210) -> str:
    """Wrap clean text in lightweight SAPI XML for natural pauses without artificial pitch warping."""
    escaped = html.escape(clean_text, quote=False)
    paused = re.sub(
        r"([.!?])\s+",
        rf'\1<silence msec="{int(sentence_pause_ms)}"/> ',
        escaped,
    )
    clamped_pitch = max(-4, min(4, int(pitch)))
    if clamped_pitch == 0:
        return paused
    return f'<pitch absmiddle="{clamped_pitch}">{paused}</pitch>'


def _query_live_windows_default_output() -> tuple[str, bool]:
    """Query Windows Core Audio live default render endpoint name and mute status (COM initialized caller)."""
    if comtypes is None:
        return "", False
    try:
        from ctypes import POINTER, byref, c_int, c_void_p
        from comtypes import CLSCTX_ALL, COMMETHOD, GUID, HRESULT, IUnknown

        class _PK(ctypes.Structure):
            _fields_ = [("fmtid", GUID), ("pid", wintypes.DWORD)]

        class _PV(ctypes.Structure):
            _fields_ = [
                ("vt", wintypes.WORD),
                ("w1", wintypes.WORD),
                ("w2", wintypes.WORD),
                ("w3", wintypes.WORD),
                ("pwszVal", ctypes.c_wchar_p),
                ("pad", c_void_p),
            ]

        class _IPS(IUnknown):
            _iid_ = GUID("{886d8eeb-8cf2-4446-8d02-cdba1dbdcf99}")
            _methods_ = [
                COMMETHOD([], HRESULT, "GetCount", (["out"], POINTER(wintypes.DWORD), "c")),
                COMMETHOD([], HRESULT, "GetAt", (["in"], wintypes.DWORD, "i"), (["out"], POINTER(_PK), "k")),
                COMMETHOD([], HRESULT, "GetValue", (["in"], POINTER(_PK), "k"), (["out"], POINTER(_PV), "v")),
            ]

        class _IEPV(IUnknown):
            _iid_ = GUID("{5CDF2C82-841E-4546-9722-0CF74078229A}")
            _methods_ = [
                COMMETHOD([], HRESULT, "f1"),
                COMMETHOD([], HRESULT, "f2"),
                COMMETHOD([], HRESULT, "f3"),
                COMMETHOD([], HRESULT, "f4"),
                COMMETHOD([], HRESULT, "f5"),
                COMMETHOD([], HRESULT, "f6"),
                COMMETHOD([], HRESULT, "f7"),
                COMMETHOD([], HRESULT, "f8"),
                COMMETHOD([], HRESULT, "f9"),
                COMMETHOD([], HRESULT, "f10"),
                COMMETHOD([], HRESULT, "f11"),
                COMMETHOD([], HRESULT, "SetMute", (["in"], wintypes.BOOL, "b"), (["in"], c_void_p, "ctx")),
                COMMETHOD([], HRESULT, "GetMute", (["out"], POINTER(wintypes.BOOL), "pbMute")),
            ]

        class _IMMDev(IUnknown):
            _iid_ = GUID("{D666063F-1587-4E43-81F1-B948E807363F}")
            _methods_ = [
                COMMETHOD([], HRESULT, "Activate", (["in"], POINTER(GUID), "iid"), (["in"], wintypes.DWORD, "cls"), (["in"], c_void_p, "p"), (["out"], POINTER(c_void_p), "pp")),
                COMMETHOD([], HRESULT, "OpenPropertyStore", (["in"], wintypes.DWORD, "m"), (["out"], POINTER(POINTER(_IPS)), "pp")),
                COMMETHOD([], HRESULT, "GetId", (["out"], POINTER(ctypes.c_wchar_p), "id")),
                COMMETHOD([], HRESULT, "GetState", (["out"], POINTER(wintypes.DWORD), "st")),
            ]

        class _IMMEnum(IUnknown):
            _iid_ = GUID("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
            _methods_ = [
                COMMETHOD([], HRESULT, "EnumAudioEndpoints", (["in"], c_int, "f"), (["in"], wintypes.DWORD, "m"), (["out"], POINTER(c_void_p), "pp")),
                COMMETHOD([], HRESULT, "GetDefaultAudioEndpoint", (["in"], c_int, "f"), (["in"], c_int, "r"), (["out"], POINTER(POINTER(_IMMDev)), "pp")),
            ]

        enum = comtypes.client.CreateObject(GUID("{BCDE0395-E52F-467C-8E3D-C4579291692E}"), interface=_IMMEnum)
        dev = enum.GetDefaultAudioEndpoint(0, 1)  # eRender, eMultimedia
        pkey = _PK(GUID("{A45C254E-DF1C-4EFD-8020-67D146A850E0}"), 14)
        pv = dev.OpenPropertyStore(0).GetValue(byref(pkey))
        name = str(pv.pwszVal or "").strip()
        muted = False
        try:
            ptr = dev.Activate(byref(_IEPV._iid_), CLSCTX_ALL, None)
            epv = ctypes.cast(ptr, POINTER(_IEPV))
            muted = bool(epv.GetMute())
        except Exception:
            pass
        return name, muted
    except Exception:
        return "", False


def _enumerate_sapi_voice_tokens(sp_voice: Any) -> list[tuple[str, Any]]:
    """Collect installed OneCore and SAPI5 voice tokens ranked by naturalness."""
    discovered: dict[str, tuple[str, Any]] = {}

    # 1. Prefer newer Windows OneCore voices (Microsoft Zira, Mark, David)
    try:
        cat = comtypes.client.CreateObject("SAPI.SpObjectTokenCategory")
        cat.SetId(_ONECORE_VOICES_CAT, False)
        tokens = cat.EnumerateTokens()
        for idx in range(tokens.Count):
            tok = tokens.Item(idx)
            desc = str(tok.GetDescription()).strip()
            if desc and desc not in discovered:
                discovered[desc] = (desc, tok)
    except Exception:
        pass

    # 2. Merge classic SAPI5 voices as fallback alternatives
    try:
        sapi_tokens = sp_voice.GetVoices()
        for idx in range(sapi_tokens.Count):
            tok = sapi_tokens.Item(idx)
            desc = str(tok.GetDescription()).strip()
            if desc and desc not in discovered:
                discovered[desc] = (desc, tok)
    except Exception:
        pass

    ordered = sorted(discovered.values(), key=lambda item: rank_voice_priority(item[0]))
    return ordered


class _TTSBackendProtocol(Protocol):
    def state(self) -> QTextToSpeech.State: ...
    def availableVoices(self) -> list[QVoice]: ...
    def setVoice(self, voice: QVoice) -> None: ...
    def setRate(self, rate: float) -> None: ...
    def setVolume(self, volume: float) -> None: ...
    def say(self, text: str) -> None: ...
    def stop(self) -> None: ...


class _SapiAudioPlaybackWorker(QThread):
    """Synthesizes neural or local OneCore/SAPI PCM audio at native rate and streams it cleanly."""

    stream_opened = Signal(int, str, int, int, int)  # (utterance_id, dev_name, dev_idx, rate, channels)
    finished_ok = Signal(int)
    playback_error = Signal(int, str)

    def __init__(
        self,
        utterance_id: int,
        text: str,
        voice_name: str,
        rate_multiplier: float,
        volume: float,
        output_device_name: str,
        stop_event: threading.Event,
        parent: QObject | None = None,
        paragraphs: list[str] | None = None,
        neural_provider: EdgeNeuralTTSProvider | None = None,
        stream_queue: queue.Queue[str | None] | None = None,
    ) -> None:
        super().__init__(parent)
        self.utterance_id = utterance_id
        self.text = text
        self.paragraphs = [p for p in (paragraphs or ([text] if text else [])) if p.strip()]
        self.voice_name = voice_name
        self.rate_multiplier = rate_multiplier
        self.volume = volume
        self.output_device_name = output_device_name
        self.stop_event = stop_event
        self.neural_provider = neural_provider
        self.stream_queue = stream_queue
        self._sapi_voice_obj: Any = None
        self._logger = get_logger("text_to_speech.worker")

    def _should_try_neural(self) -> bool:
        if self.neural_provider is None or not self.neural_provider.is_available:
            return False
        wanted = self.voice_name.strip()
        return not wanted or is_neural_voice_id(wanted)

    def _resolve_local_fallback_voice(self) -> str:
        wanted = self.voice_name.strip()
        if not wanted:
            return ""
        nv = find_neural_voice(wanted)
        if nv is not None and nv.gender.lower() == "male":
            return "Microsoft Mark"
        if is_neural_voice_id(wanted):
            return ""  # Let OneCore select top warm female (Microsoft Zira)
        return wanted

    def _synthesize_sapi_chunk(
        self, chunk_text: str, synth_sr: int, sapi_fmt: int, requested_voice: str
    ) -> tuple[bytes, str]:
        if comtypes is None:
            raise RuntimeError("Windows SAPI speech dependencies (comtypes) are unavailable.")
        if self._sapi_voice_obj is None:
            self._sapi_voice_obj = comtypes.client.CreateObject("SAPI.SpVoice")
            tokens = _enumerate_sapi_voice_tokens(self._sapi_voice_obj)
            matched_token = self._match_voice_token(tokens, requested_voice)
            self._sapi_voice_desc = ""
            if matched_token is not None:
                self._sapi_voice_obj.Voice = matched_token
                try:
                    self._sapi_voice_desc = str(matched_token.GetDescription()).strip()
                except Exception:
                    self._sapi_voice_desc = requested_voice
        voice = self._sapi_voice_obj
        selected_desc = getattr(self, "_sapi_voice_desc", "") or requested_voice
        stream = comtypes.client.CreateObject("SAPI.SpMemoryStream")
        stream.Format.Type = sapi_fmt
        voice.AudioOutputStream = stream

        sapi_rate = max(-10, min(10, int(round((self.rate_multiplier - 1.0) * 12))))
        voice.Rate = sapi_rate
        voice.Volume = max(0, min(100, int(round(self.volume * 100))))

        # Zero pitch offset preserves natural OneCore timbre without metallic formant warping.
        xml_payload = build_sapi_xml(chunk_text, pitch=0, sentence_pause_ms=210)
        try:
            voice.Speak(xml_payload, _SPF_IS_XML)
        except Exception:
            stream = comtypes.client.CreateObject("SAPI.SpMemoryStream")
            stream.Format.Type = sapi_fmt
            voice.AudioOutputStream = stream
            voice.Speak(chunk_text, 0)

        return bytes(stream.GetData()), (selected_desc or "Windows OneCore")

    def _synthesize_chunk(
        self,
        chunk_text: str,
        target_sr: int,
        sapi_fmt: int,
        synth_sr: int,
        use_neural: bool,
    ) -> tuple[bytes, int, str]:
        """Return (pcm_bytes, pcm_sample_rate, resolved_voice_label)."""
        if use_neural and self.neural_provider is not None:
            wanted = self.voice_name.strip() or DEFAULT_NEURAL_VOICE_ID
            matched_nv = find_neural_voice(wanted)
            voice_id = matched_nv.voice_id if matched_nv is not None else wanted
            if hasattr(self.neural_provider, "synthesize_native_pcm16"):
                pcm, pcm_sr = self.neural_provider.synthesize_native_pcm16(
                    text=chunk_text,
                    voice_id=voice_id,
                    rate_multiplier=self.rate_multiplier,
                    stop_event=self.stop_event,
                )
            else:
                pcm_sr = target_sr
                pcm = self.neural_provider.synthesize_pcm16(
                    text=chunk_text,
                    voice_id=voice_id,
                    rate_multiplier=self.rate_multiplier,
                    target_sr=target_sr,
                    stop_event=self.stop_event,
                )
            if pcm:
                return pcm, pcm_sr, voice_id

        fallback_voice = self._resolve_local_fallback_voice()
        pcm, desc = self._synthesize_sapi_chunk(chunk_text, synth_sr, sapi_fmt, fallback_voice)
        return pcm, synth_sr, desc

    def run(self) -> None:
        t_worker_start = time.perf_counter()
        self._logger.info("Playback worker started (utterance=%d).", self.utterance_id)
        if sd is None:
            self._logger.error("Playback failed: sounddevice is unavailable.")
            self.playback_error.emit(
                self.utterance_id,
                "Audio playback dependency (sounddevice) is unavailable.",
            )
            return

        co_initialized = False
        try:
            if comtypes is not None:
                comtypes.CoInitialize()
                co_initialized = True

            live_default_name, live_default_muted = _query_live_windows_default_output()
            dev_idx, dev_name = self._resolve_output_device(live_default_name=live_default_name)
            if dev_idx is None:
                invalidate_audio_output_cache()
                live_default_name, live_default_muted = _query_live_windows_default_output()
                dev_idx, dev_name = self._resolve_output_device(live_default_name=live_default_name)
            if dev_idx is None:
                msg = f"Selected audio output device '{self.output_device_name or 'Default'}' is unavailable."
                self._logger.error("Playback failed: %s", msg)
                self.playback_error.emit(self.utterance_id, msg)
                return

            if live_default_muted and (not self.output_device_name.strip() or dev_name == live_default_name):
                self._logger.warning("Windows audio output '%s' is currently MUTED.", dev_name)

            dev_info = sd.query_devices(dev_idx)
            target_sr = int(round(float(dev_info.get("default_samplerate") or 48000)))
            if target_sr <= 0:
                target_sr = 48000
            max_out_ch = int(dev_info.get("max_output_channels") or 1)
            sapi_fmt, synth_sr = _select_sapi_format_type(target_sr)

            if self.stop_event.is_set():
                self._logger.info("Playback stopped before synthesis (utterance=%d).", self.utterance_id)
                self.finished_ok.emit(self.utterance_id)
                return

            use_neural = self._should_try_neural()
            if (
                self.stream_queue is not None
                and use_neural
                and hasattr(self.neural_provider, "prewarm_websocket")
            ):
                self.neural_provider.prewarm_websocket()

            first_text = ""
            remaining_chunks: list[str] = []
            if self.stream_queue is not None:
                while not self.stop_event.is_set():
                    try:
                        item = self.stream_queue.get(timeout=0.04)
                    except queue.Empty:
                        continue
                    if item is None:
                        self.finished_ok.emit(self.utterance_id)
                        return
                    if item.strip():
                        first_text = item.strip()
                        break
                if self.stop_event.is_set() or not first_text:
                    self.finished_ok.emit(self.utterance_id)
                    return
            else:
                chunks = self.paragraphs or ([self.text] if self.text else [])
                if not chunks:
                    self.finished_ok.emit(self.utterance_id)
                    return
                first_text = chunks[0]
                remaining_chunks = chunks[1:]

            # Synthesize or pull first progressive PCM chunk BEFORE opening stream so UI enters Speaking on real audio.
            first_pcm = b""
            first_sr = target_sr
            selected_desc = ""
            first_chunk_tail_iter: Any = None
            if use_neural and hasattr(self.neural_provider, "stream_pcm16_chunks"):
                try:
                    stream_gen = iter(
                        self.neural_provider.stream_pcm16_chunks(
                            text=first_text,
                            voice_id=self.voice_name,
                            rate_multiplier=self.rate_multiplier,
                            stop_event=self.stop_event,
                        )
                    )
                    first_pair = next(stream_gen, None)
                    if first_pair is not None:
                        first_pcm, first_sr = first_pair
                        selected_desc = self.voice_name or DEFAULT_NEURAL_VOICE_ID
                        first_chunk_tail_iter = stream_gen
                except Exception as exc:
                    self._logger.warning(
                        "Cloud neural streaming unavailable (%s); falling back seamlessly to local Windows voice.",
                        exc,
                    )
                    use_neural = False
                    first_chunk_tail_iter = None
            elif use_neural:
                try:
                    first_pcm, first_sr, selected_desc = self._synthesize_chunk(
                        first_text, target_sr, sapi_fmt, synth_sr, use_neural=True
                    )
                except Exception as exc:
                    self._logger.warning(
                        "Cloud neural TTS unavailable (%s); falling back seamlessly to local Windows voice.",
                        exc,
                    )
                    use_neural = False

            if not use_neural or not first_pcm:
                if self.stop_event.is_set():
                    self.finished_ok.emit(self.utterance_id)
                    return
                first_pcm, first_sr, selected_desc = self._synthesize_chunk(
                    first_text, target_sr, sapi_fmt, synth_sr, use_neural=False
                )

            if self.stop_event.is_set():
                self._logger.info("Playback stopped before audio stream open (utterance=%d).", self.utterance_id)
                self.finished_ok.emit(self.utterance_id)
                return

            if not first_pcm:
                self._logger.error(
                    "Playback failed: TTS synthesis produced empty audio buffer (utterance=%d).",
                    self.utterance_id,
                )
                self.playback_error.emit(
                    self.utterance_id,
                    "Speech synthesizer produced empty audio output.",
                )
                return

            pcm_samples = array("h")
            pcm_samples.frombytes(first_pcm[: len(first_pcm) - (len(first_pcm) % 2)])
            peak_amp = max((abs(s) for s in pcm_samples), default=0)
            dur_sec = len(pcm_samples) / max(1, first_sr)
            self._logger.info(
                "TTS synthesis completed (utterance=%d, provider=%s, voice=%r, bytes=%d, duration=%.2fs, peak=%d).",
                self.utterance_id,
                "neural" if use_neural else "sapi",
                selected_desc or "Default",
                len(first_pcm),
                dur_sec,
                peak_amp,
            )
            if peak_amp == 0 and first_chunk_tail_iter is None and self.volume > 0.01:
                self._logger.error("Playback failed: synthesized PCM peak is 0 (utterance=%d).", self.utterance_id)
                self.playback_error.emit(
                    self.utterance_id,
                    "Speech synthesizer produced silent audio.",
                )
                return

            t_play = time.perf_counter()
            self._logger.info(
                "[TIMING] tts_first_chunk_synth_ms=%.1f (utterance=%d)",
                (t_play - t_worker_start) * 1000.0,
                self.utterance_id,
            )
            frames_written, bytes_written = self._play_chunks(
                first_pcm=first_pcm,
                first_sr=first_sr,
                first_tail_iter=first_chunk_tail_iter,
                remaining_chunks=remaining_chunks,
                use_neural=use_neural,
                sapi_fmt=sapi_fmt,
                synth_sr=synth_sr,
                dev_idx=dev_idx,
                dev_name=dev_name,
                target_sr=target_sr,
                max_out_ch=max_out_ch,
            )
            elapsed_ms = (time.perf_counter() - t_play) * 1000.0
            self._logger.info(
                "Audio frames written: frames=%d bytes=%d (utterance=%d).",
                frames_written,
                bytes_written,
                self.utterance_id,
            )
            if self.stop_event.is_set():
                self._logger.info("Playback stopped cleanly after %.1f ms (utterance=%d).", elapsed_ms, self.utterance_id)
            else:
                self._logger.info("Playback completed on %r in %.1f ms (utterance=%d).", dev_name, elapsed_ms, self.utterance_id)
            self.finished_ok.emit(self.utterance_id)
        except Exception as exc:
            self._logger.error("Playback failed: %s", exc)
            self.playback_error.emit(self.utterance_id, f"Audio output failed: {exc}")
        finally:
            if co_initialized:
                try:
                    comtypes.CoUninitialize()  # type: ignore[union-attr]
                except Exception:
                    pass

    def _match_voice_token(self, tokens: list[tuple[str, Any]], requested: str) -> Any | None:
        if not tokens:
            return None
        target = requested.strip().lower()
        if not target:
            return tokens[0][1]

        # Exact match first
        for desc, tok in tokens:
            if desc.lower() == target:
                return tok
        # Partial match (ordered with OneCore first, e.g. 'Microsoft Zira' -> OneCore Zira before Zira Desktop)
        core_name = target.replace("desktop", "").split("-")[0].strip()
        for desc, tok in tokens:
            if target in desc.lower() or (core_name and core_name in desc.lower()):
                return tok
        self._logger.debug("Requested voice '%s' not found; using default '%s'.", requested, tokens[0][0])
        return tokens[0][1]

    def _resolve_output_device(self, live_default_name: str = "") -> tuple[int | None, str]:
        outputs = list_audio_outputs()
        if not outputs:
            return None, ""

        default_dev: AudioOutputDeviceInfo | None = None
        if live_default_name:
            low_live = live_default_name.lower()
            default_dev = next((d for d in outputs if d.name.lower() == low_live), None)
        if default_dev is None:
            default_dev = next((d for d in outputs if d.is_default), outputs[0])

        wanted = self.output_device_name.strip().lower()
        if wanted:
            for dev in outputs:
                if dev.name.lower() == wanted:
                    if default_dev is not None and dev.name != default_dev.name:
                        self._logger.warning(
                            "Saved DB audio output %r differs from live Windows default %r.",
                            dev.name,
                            default_dev.name,
                        )
                    return dev.index, dev.name
            for dev in outputs:
                if wanted in dev.name.lower():
                    return dev.index, dev.name
            self._logger.warning(
                "Saved DB audio output %r not found at playback start; falling back to Windows default %r.",
                self.output_device_name,
                default_dev.name,
            )
            return default_dev.index, default_dev.name

        return default_dev.index, default_dev.name

    def _play_chunks(
        self,
        first_pcm: bytes,
        first_sr: int,
        remaining_chunks: list[str],
        use_neural: bool,
        sapi_fmt: int,
        synth_sr: int,
        dev_idx: int,
        dev_name: str,
        target_sr: int,
        max_out_ch: int,
        first_tail_iter: Any = None,
    ) -> tuple[int, int]:
        try:
            return self._write_chunks_stream(
                first_pcm=first_pcm,
                first_sr=first_sr,
                first_tail_iter=first_tail_iter,
                remaining_chunks=remaining_chunks,
                use_neural=use_neural,
                sapi_fmt=sapi_fmt,
                synth_sr=synth_sr,
                dev_idx=dev_idx,
                dev_name=dev_name,
                target_sr=target_sr,
                max_out_ch=max_out_ch,
            )
        except Exception as exc:
            if not self.output_device_name.strip():
                for candidate in list_audio_outputs():
                    if candidate.index != dev_idx and "speaker" in candidate.name.lower():
                        self._logger.warning(
                            "Default output '%s' failed (%s); falling back to '%s'.",
                            dev_name,
                            exc,
                            candidate.name,
                        )
                        cand_info = sd.query_devices(candidate.index)
                        cand_sr = int(round(float(cand_info.get("default_samplerate") or target_sr)))
                        cand_ch = int(cand_info.get("max_output_channels") or 1)
                        return self._write_chunks_stream(
                            first_pcm=first_pcm,
                            first_sr=first_sr,
                            first_tail_iter=first_tail_iter,
                            remaining_chunks=remaining_chunks,
                            use_neural=use_neural,
                            sapi_fmt=sapi_fmt,
                            synth_sr=synth_sr,
                            dev_idx=candidate.index,
                            dev_name=candidate.name,
                            target_sr=cand_sr,
                            max_out_ch=cand_ch,
                        )
            raise

    def _prepare_pcm_payload(
        self,
        pcm_bytes: bytes,
        pcm_sr: int,
        target_sr: int,
        ch: int,
        dtype: str = "float32",
        volume: float = 1.0,
    ) -> bytes:
        """Apply soft edges, zero-phase sinc 2x / cubic resampling, stereo expansion, and float32 conversion."""
        mono = _apply_soft_edge_envelope(pcm_bytes, pcm_sr, fade_ms=4.0)
        if pcm_sr != target_sr:
            if target_sr == pcm_sr * 2:
                mono = upsample_2x_windowed_sinc_pcm16(mono)
            else:
                mono = _resample_pcm16_cubic(mono, src_rate=pcm_sr, dst_rate=target_sr)

        if dtype == "int16":
            if volume < 0.995:
                mono = scale_pcm16_volume(mono, volume)
            return mono if ch == 1 else _mono_to_stereo_pcm16(mono)

        usable = len(mono) - (len(mono) % 2)
        if usable <= 0:
            return b""
        samples = array("h")
        samples.frombytes(mono[:usable])
        gain = max(0.0, min(1.0, float(volume))) / 32768.0
        if ch == 1:
            out_f = array("f", [max(-1.0, min(1.0, s * gain)) for s in samples])
            return out_f.tobytes()
        f_mono = array("f", [max(-1.0, min(1.0, s * gain)) for s in samples])
        stereo_f = array("f", [0.0] * (len(f_mono) * 2))
        stereo_f[0::2] = f_mono
        stereo_f[1::2] = f_mono
        return stereo_f.tobytes()

    def _write_chunks_stream(
        self,
        first_pcm: bytes,
        first_sr: int,
        remaining_chunks: list[str],
        use_neural: bool,
        sapi_fmt: int,
        synth_sr: int,
        dev_idx: int,
        dev_name: str,
        target_sr: int,
        max_out_ch: int,
        first_tail_iter: Any = None,
    ) -> tuple[int, int]:
        """Play audio via continuous callback-driven WASAPI stream matching native stereo float32 format."""
        candidates: list[tuple[int, str]] = (
            [(2, "float32"), (1, "float32"), (2, "int16"), (1, "int16")]
            if max_out_ch >= 2
            else [(1, "float32"), (1, "int16")]
        )
        last_exc: Exception | None = None
        for ch, dtype in candidates:
            sample_width = 4 if dtype == "float32" else 2
            vol_scale = self.volume if use_neural else 1.0
            first_payload = self._prepare_pcm_payload(
                first_pcm, first_sr, target_sr, ch=ch, dtype=dtype, volume=vol_scale
            )
            ring: deque[bytes] = deque([first_payload] if first_payload else [])
            ring_offset = [0]
            eof_flag = [len(remaining_chunks) == 0 and first_tail_iter is None and self.stream_queue is None]
            bytes_written = [0]
            underflows = [0]
            ring_lock = threading.Lock()
            finished_event = threading.Event()
            stop_ev = self.stop_event

            def _audio_callback(outdata, _frames, _time_info, status) -> None:
                if getattr(status, "output_underflow", False):
                    underflows[0] += 1
                if stop_ev.is_set():
                    outdata[:] = b"\x00" * len(outdata)
                    raise sd.CallbackStop()

                need = len(outdata)
                pos = 0
                with ring_lock:
                    while pos < need and ring:
                        head = ring[0]
                        avail = len(head) - ring_offset[0]
                        take = min(need - pos, avail)
                        outdata[pos : pos + take] = head[ring_offset[0] : ring_offset[0] + take]
                        pos += take
                        ring_offset[0] += take
                        bytes_written[0] += take
                        if ring_offset[0] >= len(head):
                            ring.popleft()
                            ring_offset[0] = 0
                    done_stream = eof_flag[0] and not ring

                if pos < need:
                    outdata[pos:need] = b"\x00" * (need - pos)
                if done_stream:
                    raise sd.CallbackStop()

            try:
                stream_ctx = None
                for lat_mode in ("low", "high"):
                    try:
                        stream_ctx = sd.RawOutputStream(
                            samplerate=target_sr,
                            blocksize=0,
                            device=dev_idx,
                            channels=ch,
                            dtype=dtype,
                            latency=lat_mode,
                            callback=_audio_callback,
                            finished_callback=finished_event.set,
                        )
                        break
                    except Exception:
                        stream_ctx = None
                if stream_ctx is None:
                    raise RuntimeError("Could not initialize output audio stream.")

                with stream_ctx:
                    self._logger.info(
                        "Audio stream opened: device=%r (index=%d, rate=%d Hz, channels=%d, dtype=%s).",
                        dev_name,
                        dev_idx,
                        target_sr,
                        ch,
                        dtype,
                    )
                    self.stream_opened.emit(self.utterance_id, dev_name, dev_idx, target_sr, ch)

                    if first_tail_iter is not None:
                        for tail_pcm, tail_sr in first_tail_iter:
                            if stop_ev.is_set() or not tail_pcm:
                                break
                            tail_payload = self._prepare_pcm_payload(
                                tail_pcm,
                                tail_sr,
                                target_sr,
                                ch=ch,
                                dtype=dtype,
                                volume=vol_scale,
                            )
                            if tail_payload:
                                with ring_lock:
                                    ring.append(tail_payload)
                        first_tail_iter = None

                    if self.stream_queue is not None or remaining_chunks:
                        pause_silence = b"\x00" * (int(round(target_sr * 0.10)) * ch * sample_width)
                        active_neural = use_neural

                        def _append_chunk_text(chunk_txt: str) -> None:
                            nonlocal active_neural
                            if active_neural and hasattr(self.neural_provider, "stream_pcm16_chunks"):
                                try:
                                    added_pause = False
                                    for c_pcm, c_sr in self.neural_provider.stream_pcm16_chunks(
                                        text=chunk_txt,
                                        voice_id=self.voice_name,
                                        rate_multiplier=self.rate_multiplier,
                                        stop_event=stop_ev,
                                    ):
                                        if stop_ev.is_set() or not c_pcm:
                                            break
                                        c_payload = self._prepare_pcm_payload(
                                            c_pcm,
                                            c_sr,
                                            target_sr,
                                            ch=ch,
                                            dtype=dtype,
                                            volume=self.volume,
                                        )
                                        if c_payload:
                                            with ring_lock:
                                                if not added_pause:
                                                    ring.append(pause_silence)
                                                    added_pause = True
                                                ring.append(c_payload)
                                    if added_pause:
                                        return
                                except Exception as exc:
                                    self._logger.warning(
                                        "Neural continuation chunk failed (%s); falling back to offline Windows voice.",
                                        exc,
                                    )
                                    active_neural = False

                            next_pcm = b""
                            next_sr = target_sr
                            if active_neural:
                                try:
                                    next_pcm, next_sr, _ = self._synthesize_chunk(
                                        chunk_txt, target_sr, sapi_fmt, synth_sr, use_neural=True
                                    )
                                except Exception as exc:
                                    self._logger.warning(
                                        "Neural continuation chunk failed (%s); falling back to offline Windows voice.",
                                        exc,
                                    )
                                    active_neural = False
                            if (not active_neural or not next_pcm) and not stop_ev.is_set():
                                next_pcm, next_sr, _ = self._synthesize_chunk(
                                    chunk_txt, target_sr, sapi_fmt, synth_sr, use_neural=False
                                )
                            if stop_ev.is_set() or not next_pcm:
                                return
                            next_payload = self._prepare_pcm_payload(
                                next_pcm,
                                next_sr,
                                target_sr,
                                ch=ch,
                                dtype=dtype,
                                volume=(self.volume if active_neural else 1.0),
                            )
                            with ring_lock:
                                ring.append(pause_silence)
                                if next_payload:
                                    ring.append(next_payload)

                        for next_text in remaining_chunks:
                            if stop_ev.is_set():
                                break
                            _append_chunk_text(next_text)

                        if self.stream_queue is not None:
                            while not stop_ev.is_set():
                                try:
                                    next_text = self.stream_queue.get(timeout=0.04)
                                except queue.Empty:
                                    continue
                                if next_text is None:
                                    break
                                if next_text.strip():
                                    _append_chunk_text(next_text.strip())

                    with ring_lock:
                        eof_flag[0] = True

                    while not finished_event.is_set():
                        if stop_ev.wait(0.03):
                            finished_event.wait(timeout=0.35)
                            break

                if underflows[0] > 0:
                    self._logger.warning(
                        "Audio callback reported %d minor underflows (utterance=%d).",
                        underflows[0],
                        self.utterance_id,
                    )
                frames_written = bytes_written[0] // (ch * sample_width)
                return frames_written, bytes_written[0]
            except Exception as exc:
                if bytes_written[0] > 0:
                    raise
                last_exc = exc
        if last_exc is not None:
            raise last_exc
        return 0, 0


class TextToSpeechService(QObject):
    """Non-blocking TTS wrapper preventing overlapping speech and handling engine/voice/device selection."""

    speaking_started = Signal(str)
    speaking_finished = Signal()
    speaking_error = Signal(str)

    def __init__(
        self,
        parent: QObject | None = None,
        engine_name: str | None = None,
        backend: _TTSBackendProtocol | None = None,
    ) -> None:
        super().__init__(parent)
        self._logger = get_logger("text_to_speech")
        self._tts: QTextToSpeech | _TTSBackendProtocol | None = backend
        self._engine_name = engine_name or ""
        self._current_text = ""
        self._voices_cache: list[QVoice] = []
        self._active_utterance = False
        self._suppress_next_ready = False

        self._use_sapi_audio = False
        self._selected_voice_name = ""
        self._rate_multiplier = 0.93
        self._volume = 0.85
        self._output_device_name = ""
        self._utterance_seq = 0
        self._stop_event = threading.Event()
        self._stream_queue: queue.Queue[str | None] | None = None
        self._worker: _SapiAudioPlaybackWorker | None = None
        self._retired_workers: list[QThread] = []
        self._sapi_voice_names: list[str] = []
        self._neural_provider = EdgeNeuralTTSProvider()

        if self._tts is not None:
            if hasattr(self._tts, "stateChanged"):
                self._tts.stateChanged.connect(self._on_state_changed)  # type: ignore[attr-defined]
        elif (engine_name or "").lower() in {"", "sapi_audio", "neural"} and sd is not None:
            has_sapi = self._probe_sapi_voices() if comtypes is not None else False
            if has_sapi or self._neural_provider.is_available:
                self._use_sapi_audio = True
                self._engine_name = "neural+sapi" if self._neural_provider.is_available else "sapi_audio"
                self._selected_voice_name = (
                    DEFAULT_NEURAL_VOICE_ID
                    if self._neural_provider.is_available
                    else (self._sapi_voice_names[0] if self._sapi_voice_names else "")
                )
                self._logger.info(
                    "Initialized TTS engine '%s' (default=%r, %d neural, %d local, %d outputs).",
                    self._engine_name,
                    self._selected_voice_name,
                    len(self._neural_provider.list_voices()) if self._neural_provider.is_available else 0,
                    len(self._sapi_voice_names),
                    len(list_audio_outputs()),
                )
            else:
                self._init_qt_engine(engine_name)
        else:
            self._init_qt_engine(engine_name)

    def _probe_sapi_voices(self) -> bool:
        self._sapi_voice_names = []
        try:
            voice = comtypes.client.CreateObject("SAPI.SpVoice")
            ordered = _enumerate_sapi_voice_tokens(voice)
            self._sapi_voice_names = [desc for desc, _tok in ordered]
            return len(self._sapi_voice_names) > 0
        except Exception as exc:
            self._logger.warning("SAPI voice probe failed; falling back to QtTextToSpeech: %s", exc)
            return False

    def _init_qt_engine(self, preferred_engine: str | None = None) -> None:
        available = QTextToSpeech.availableEngines()
        candidates: list[str] = []
        if preferred_engine:
            candidates.append(preferred_engine)
        for fallback in ("winrt", "sapi"):
            if fallback in available and fallback not in candidates:
                candidates.append(fallback)
        if not candidates and available:
            non_mock = [e for e in available if e != "mock"]
            candidates.extend(non_mock)

        for eng in candidates:
            try:
                tts = QTextToSpeech(eng, self)
                tts.stateChanged.connect(self._on_state_changed)
                tts.errorOccurred.connect(self._on_error)
                self._tts = tts
                self._engine_name = eng
                self._voices_cache = list(tts.availableVoices())
                self._logger.info("Initialized QtTextToSpeech engine '%s' (%d voices).", eng, len(self._voices_cache))
                return
            except Exception as exc:
                self._logger.warning("Failed to initialize TTS engine '%s': %s", eng, exc)

        self._logger.warning("No usable Windows TTS engine found (available=%s).", available)
        self._tts = None

    @property
    def engine_name(self) -> str:
        """Return active TTS engine name (e.g., 'sapi_audio', 'winrt', 'sapi')."""
        return self._engine_name

    @property
    def is_available(self) -> bool:
        """Return True if a TTS engine is initialized."""
        return self._use_sapi_audio or self._tts is not None

    @property
    def default_voice_name(self) -> str:
        """Return the active default natural voice name if available."""
        if self._selected_voice_name:
            return self._selected_voice_name
        if self._neural_provider.is_available:
            return DEFAULT_NEURAL_VOICE_ID
        return self._sapi_voice_names[0] if self._sapi_voice_names else ""

    def available_output_devices(self) -> list[AudioOutputDeviceInfo]:
        """Return available audio output devices for playback routing."""
        return list_audio_outputs()

    def set_output_device(self, device_name: str) -> None:
        """Select a target audio playback device name (empty string = Windows default)."""
        self._output_device_name = (device_name or "").strip()

    def is_speaking(self) -> bool:
        """Return True while audio speech playback is active."""
        if self._use_sapi_audio:
            return self._active_utterance
        if self._tts is None:
            return False
        return self._tts.state() == QTextToSpeech.State.Speaking

    def available_voices(self) -> list[VoiceInfo]:
        """Return verified online neural voices followed by installed offline Windows voices."""
        if self._use_sapi_audio:
            result: list[VoiceInfo] = []
            if self._neural_provider.is_available:
                for nv in self._neural_provider.list_voices():
                    result.append(
                        VoiceInfo(
                            name=nv.voice_id,
                            locale=nv.locale,
                            role=f"{nv.display_name} — {nv.style}",
                            provider="edge_neural",
                            is_neural=True,
                        )
                    )
            for name in self._sapi_voice_names:
                result.append(
                    VoiceInfo(
                        name=name,
                        locale="en_US",
                        role=f"{describe_voice_role(name)} (Local Offline)",
                        provider="sapi_audio",
                        is_neural=False,
                    )
                )
            return result
        if self._tts is None:
            return []
        voices = list(self._tts.availableVoices())
        self._voices_cache = voices
        return sorted(
            (VoiceInfo(name=v.name(), locale=v.locale().name(), role=describe_voice_role(v.name())) for v in voices),
            key=lambda vi: rank_voice_priority(vi.name),
        )

    def set_voice(self, voice_name: str) -> bool:
        """Select a neural or local Windows voice (empty string uses recommended natural voice)."""
        target = (voice_name or "").strip()
        if self._use_sapi_audio:
            if not target:
                self._selected_voice_name = (
                    DEFAULT_NEURAL_VOICE_ID
                    if self._neural_provider.is_available
                    else (self._sapi_voice_names[0] if self._sapi_voice_names else "")
                )
                return bool(self._selected_voice_name)
            if self._neural_provider.is_available and is_neural_voice_id(target):
                matched_nv = find_neural_voice(target)
                self._selected_voice_name = matched_nv.voice_id if matched_nv is not None else target
                return True
            for installed in self._sapi_voice_names:
                if installed.lower() == target.lower() or target.lower() in installed.lower():
                    self._selected_voice_name = installed
                    return True
            core_name = target.lower().replace("desktop", "").split("-")[0].strip()
            for installed in self._sapi_voice_names:
                if core_name and core_name in installed.lower():
                    self._selected_voice_name = installed
                    return True
            self._logger.warning("Requested voice '%s' is not available.", target)
            return False

        if self._tts is None or not target:
            return False
        voices = self._voices_cache or list(self._tts.availableVoices())
        for voice in voices:
            if voice.name() == target:
                self._tts.setVoice(voice)
                return True
        return False

    def set_rate(self, speed_multiplier: float) -> None:
        """Set speech speed from a 0.5x..2.0x multiplier."""
        clamped = max(0.5, min(2.0, float(speed_multiplier)))
        self._rate_multiplier = clamped
        if self._tts is None:
            return
        qt_rate = max(-0.8, min(1.0, clamped - 1.0))
        self._tts.setRate(qt_rate)

    def set_volume(self, volume: float) -> None:
        """Set speech output volume in [0.0, 1.0]."""
        clamped = max(0.0, min(1.0, float(volume)))
        self._volume = clamped
        if self._tts is None:
            return
        self._tts.setVolume(clamped)

    @property
    def supports_streaming(self) -> bool:
        """Return True when incremental sentence-by-sentence TTS playback is supported."""
        return self._use_sapi_audio

    @staticmethod
    def _split_first_sentence_fast(chunks: list[str]) -> list[str]:
        """Split a long first paragraph at sentence 1 so audio starts with minimal latency."""
        if not chunks:
            return []
        first = chunks[0]
        if len(first) <= 85:
            return chunks
        sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", first) if s.strip()]
        if len(sentences) <= 1:
            return chunks
        out: list[str] = [sentences[0]]
        buf = ""
        for sent in sentences[1:]:
            if buf and len(buf) + 1 + len(sent) > 220:
                out.append(buf)
                buf = sent
            else:
                buf = f"{buf} {sent}".strip() if buf else sent
        if buf:
            out.append(buf)
        out.extend(chunks[1:])
        return out

    def prewarm(self) -> None:
        """Pre-warm Edge WebSocket / output readiness off the UI thread ahead of first spoken sentence."""
        if (
            self._use_sapi_audio
            and is_neural_voice_id(self._selected_voice_name)
            and hasattr(self._neural_provider, "prewarm_websocket")
        ):
            self._neural_provider.prewarm_websocket()

    def begin_stream(self) -> bool:
        """Open a low-latency streaming TTS worker ready to speak incoming sentences immediately."""
        if not self._use_sapi_audio or not self.is_available:
            return False
        if not list_audio_outputs():
            msg = "No Windows audio output device (speakers/headphones) is available."
            self._logger.error("Streaming TTS failed: %s", msg)
            self.speaking_error.emit(msg)
            return False

        if self._worker is not None and self._worker.isRunning():
            self._stop_event.set()
            if self._stream_queue is not None:
                try:
                    self._stream_queue.put_nowait(None)
                except Exception:
                    pass
            old_worker = self._worker
            self._retired_workers.append(old_worker)
            old_worker.wait(500)
            self._retired_workers = [w for w in self._retired_workers if w.isRunning()]

        self._stop_event = threading.Event()
        self._utterance_seq += 1
        uid = self._utterance_seq
        sq: queue.Queue[str | None] = queue.Queue()
        self._stream_queue = sq
        self._current_text = ""
        self._active_utterance = True
        self._logger.info(
            "Streaming TTS session opened (utterance=%d, voice=%r, output=%r).",
            uid,
            self._selected_voice_name or "Recommended",
            self._output_device_name or "System Default",
        )
        worker = _SapiAudioPlaybackWorker(
            utterance_id=uid,
            text="",
            paragraphs=[],
            voice_name=self._selected_voice_name,
            rate_multiplier=self._rate_multiplier,
            volume=self._volume,
            output_device_name=self._output_device_name,
            stop_event=self._stop_event,
            neural_provider=self._neural_provider,
            stream_queue=sq,
            parent=self,
        )
        worker.stream_opened.connect(self._on_sapi_stream_opened)
        worker.finished_ok.connect(self._on_sapi_finished)
        worker.playback_error.connect(self._on_sapi_error)
        worker.finished.connect(lambda w=worker: self._cleanup_worker(w))
        self._worker = worker
        worker.start()
        return True

    def push_stream_text(self, raw_sentence: str) -> bool:
        """Queue the next spoken sentence onto an active streaming TTS worker."""
        if not self._use_sapi_audio or self._stream_queue is None or self._stop_event.is_set():
            return False
        cleaned = clean_text_for_speech(raw_sentence)
        if not cleaned:
            return False
        self._current_text = f"{self._current_text} {cleaned}".strip() if self._current_text else cleaned
        try:
            self._stream_queue.put_nowait(cleaned)
            return True
        except Exception:
            return False

    def end_stream(self) -> None:
        """Signal end of streamed AI text so remaining buffered speech finishes and closes cleanly."""
        sq = self._stream_queue
        if sq is not None:
            try:
                sq.put_nowait(None)
            except Exception:
                pass
            self._stream_queue = None

    def speak(self, text: str) -> bool:
        """Speak text aloud naturally, cleanly cancelling any prior overlapping utterance."""
        cleaned = clean_text_for_speech(text)
        if not cleaned:
            return False
        if not self.is_available:
            self.speaking_error.emit("No Windows text-to-speech engine is available.")
            return False

        if self._use_sapi_audio:
            paragraphs = self._split_first_sentence_fast(prepare_speech_paragraphs(text) or [cleaned])
            return self._speak_sapi_audio(cleaned, paragraphs=paragraphs)

        assert self._tts is not None
        if self.is_speaking():
            self._suppress_next_ready = True
            self._tts.stop()

        self._current_text = cleaned
        self._active_utterance = True
        self._logger.info(
            "TTS started (%s): chars=%d rate=%.2fx volume=%.2f voice=%r output=%r",
            self._engine_name or "qt",
            len(cleaned),
            self._rate_multiplier,
            self._volume,
            self._selected_voice_name or "Default",
            self._output_device_name or "System Default",
        )
        self.speaking_started.emit(cleaned)
        self._tts.say(cleaned)
        return True

    def _speak_sapi_audio(self, cleaned: str, paragraphs: list[str] | None = None) -> bool:
        if not list_audio_outputs():
            self._active_utterance = False
            msg = "No Windows audio output device (speakers/headphones) is available."
            self._logger.error("TTS playback failed: %s", msg)
            self.speaking_error.emit(msg)
            return False

        if self._worker is not None and self._worker.isRunning():
            self._logger.info("TTS interrupting previous utterance cleanly.")
            self._stop_event.set()
            if self._stream_queue is not None:
                try:
                    self._stream_queue.put_nowait(None)
                except Exception:
                    pass
                self._stream_queue = None
            old_worker = self._worker
            self._retired_workers.append(old_worker)
            old_worker.wait(500)
            self._retired_workers = [w for w in self._retired_workers if w.isRunning()]

        self._stream_queue = None
        self._stop_event = threading.Event()
        self._utterance_seq += 1
        uid = self._utterance_seq
        self._current_text = cleaned
        self._active_utterance = True
        self._logger.info(
            "TTS started (%s, utterance=%d): chars=%d chunks=%d rate=%.2fx volume=%.2f voice=%r output=%r",
            self._engine_name or "sapi_audio",
            uid,
            len(cleaned),
            len(paragraphs or [cleaned]),
            self._rate_multiplier,
            self._volume,
            self._selected_voice_name or "Recommended",
            self._output_device_name or "System Default",
        )

        worker = _SapiAudioPlaybackWorker(
            utterance_id=uid,
            text=cleaned,
            paragraphs=paragraphs or [cleaned],
            voice_name=self._selected_voice_name,
            rate_multiplier=self._rate_multiplier,
            volume=self._volume,
            output_device_name=self._output_device_name,
            stop_event=self._stop_event,
            neural_provider=self._neural_provider,
            parent=self,
        )
        worker.stream_opened.connect(self._on_sapi_stream_opened)
        worker.finished_ok.connect(self._on_sapi_finished)
        worker.playback_error.connect(self._on_sapi_error)
        worker.finished.connect(lambda w=worker: self._cleanup_worker(w))
        self._worker = worker
        worker.start()
        return True

    def _on_sapi_stream_opened(
        self,
        utterance_id: int,
        _dev_name: str,
        _dev_idx: int,
        _rate: int,
        _ch: int,
    ) -> None:
        if utterance_id == self._utterance_seq and self._active_utterance:
            self.speaking_started.emit(self._current_text)

    def _cleanup_worker(self, worker: QThread) -> None:
        if worker in self._retired_workers:
            self._retired_workers.remove(worker)
        if self._worker is worker:
            self._worker = None

    def _on_sapi_finished(self, utterance_id: int) -> None:
        if utterance_id != self._utterance_seq:
            return
        if self._active_utterance:
            self._active_utterance = False
            self.speaking_finished.emit()

    def _on_sapi_error(self, utterance_id: int, message: str) -> None:
        if utterance_id != self._utterance_seq:
            return
        was_active = self._active_utterance
        self._active_utterance = False
        self._logger.error("SAPI TTS error: %s", message)
        self.speaking_error.emit(message)
        if was_active:
            self.speaking_finished.emit()

    def _signal_stop_worker(self) -> None:
        self._stop_event.set()
        sq = self._stream_queue
        if sq is not None:
            try:
                sq.put_nowait(None)
            except Exception:
                pass
            self._stream_queue = None

    def stop(self) -> None:
        """Stop active speech playback immediately."""
        if self._use_sapi_audio:
            was_speaking = self._active_utterance
            self._signal_stop_worker()
            self._active_utterance = False
            if self._worker is not None and self._worker.isRunning():
                if not self._worker.wait(400) and self._worker not in self._retired_workers:
                    self._retired_workers.append(self._worker)
            if was_speaking:
                self._logger.info("TTS playback stopped.")
                self.speaking_finished.emit()
            return

        if self._tts is None:
            return
        was_speaking = self.is_speaking() or self._active_utterance
        self._active_utterance = False
        if self.is_speaking():
            self._suppress_next_ready = True
            self._tts.stop()
        if was_speaking:
            self._logger.info("TTS playback stopped.")
            self.speaking_finished.emit()

    def _on_state_changed(self, state: QTextToSpeech.State) -> None:
        if state == QTextToSpeech.State.Ready and self._active_utterance:
            if self._suppress_next_ready:
                self._suppress_next_ready = False
                return
            self._active_utterance = False
            self.speaking_finished.emit()

    def _on_error(self, _reason: QTextToSpeech.ErrorReason, error_string: str) -> None:
        self._active_utterance = False
        self._logger.error("TTS playback error: %s", error_string)
        self.speaking_error.emit(error_string or "Text-to-speech playback failed.")

    def shutdown(self) -> None:
        """Stop any ongoing playback cleanly on application exit."""
        self.stop()
        if self._use_sapi_audio:
            self._signal_stop_worker()
            if self._worker is not None:
                if self._worker.isRunning():
                    self._worker.wait(3000)
                if not self._worker.isRunning():
                    self._worker = None
            remaining: list[QThread] = []
            for worker in list(self._retired_workers):
                if worker.isRunning():
                    worker.wait(3000)
                if worker.isRunning():
                    remaining.append(worker)
            self._retired_workers = remaining
        if hasattr(self._neural_provider, "shutdown"):
            self._neural_provider.shutdown()
