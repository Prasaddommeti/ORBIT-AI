"""Speech-to-text service supporting offline Vosk and optional explicit online recognition."""

from __future__ import annotations

import json
import os
import re
import ssl
import threading
import time
import urllib.request
import zipfile
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path
from typing import Callable

from services.logging_service import get_logger

try:
    import vosk
except ImportError:  # pragma: no cover - handled gracefully at runtime
    vosk = None  # type: ignore[assignment]

try:
    import speech_recognition as sr
except ImportError:  # pragma: no cover - handled gracefully at runtime
    sr = None  # type: ignore[assignment]


DEFAULT_VOSK_MODEL_NAME = "vosk-model-small-en-us-0.15"
DEFAULT_VOSK_MODEL_URL = "https://alphacephei.com/vosk/models/vosk-model-small-en-us-0.15.zip"
SUPPORTED_STT_LANGUAGES = ("en-IN", "en-US", "hi-IN", "te-IN")
_MIN_CONFIDENCE_FOR_AUTO_FIX = 0.55
_MIN_OVERALL_CONFIDENCE = 0.45


@dataclass(frozen=True, slots=True)
class EntityCorrectionResult:
    """Confidence-aware domain entity normalization result."""

    original_text: str
    corrected_text: str
    needs_clarification: bool = False
    clarification_prompt: str = ""
    applied_corrections: tuple[tuple[str, str], ...] = ()


# Known deterministic / high-confidence phonetic variants vs ambiguous near-homophones.
# Ambiguous forms ALWAYS ask for clarification rather than silently rewriting.
_SAFE_ENTITY_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"^(?:hey|he|here)\s+(?:orbit|albeit|automate|are\s+a\s+bit|are\s+big|a\s+bit)(?=$|\s*,|\s+[a-z])",
            re.I,
        ),
        "Hey ORBIT",
    ),
    (
        re.compile(
            r"^(?:good\s*bye|bye\s+bye)\s+(?:orbit|albeit|or\s+bit|our\s+bit)(?=[.!?\s,]*$)",
            re.I,
        ),
        "Goodbye ORBIT",
    ),
    (
        re.compile(
            r"^bye\s+(?:orbit|albeit|or\s+bit|our\s+bit)(?=[.!?\s,]*$)",
            re.I,
        ),
        "Bye ORBIT",
    ),
    (
        re.compile(
            r"^(?:(?:please|orbit)\s+)?(?:stop|top)\s+listen(?:ing|in)?(?:\s+please)?(?=[.!?\s,]*$)",
            re.I,
        ),
        "Stop Listening",
    ),
    (re.compile(r"\b(?:google\s+)?anti[\s-]+gravity\b", re.I), "__SELF__"),
    (re.compile(r"\bopen\s+(?:crome|krome|chrom|krone|crone)\b", re.I), "open Chrome"),
    (re.compile(r"\b(?:you\s+tube|u\s+tube)\b", re.I), "YouTube"),
    (re.compile(r"\bopen\s+(?:you\s+to|your\s+tube|view\s+tube)\b", re.I), "open YouTube"),
    (re.compile(r"\blaunch\s+(?:you\s+to|your\s+tube|view\s+tube)\b", re.I), "launch YouTube"),
    (re.compile(r"\bstart\s+(?:you\s+to|your\s+tube|view\s+tube)\b", re.I), "start YouTube"),
    (re.compile(r"\bwhats?\s*app\b", re.I), "WhatsApp"),
    (re.compile(r"\b(?:g\s+mail|gee\s+mail)\b", re.I), "Gmail"),
    (re.compile(r"\b(?:chat\s*g\.?\s*p\.?\s*t\.?|chad\s+gpt)\b", re.I), "ChatGPT"),
    (re.compile(r"\b(?:git\s+hub|get\s+hub)\b", re.I), "GitHub"),
    (
        re.compile(
            r"\b(?:prasad|prashad|prasaad)\s+(?:dommeti|dometti|dometi|dommati|dammeti|do\s+meti|dome\s+ti|dome\s+tea)\b",
            re.I,
        ),
        "Prasad Dommeti",
    ),
    (re.compile(r"\bgoogle\s+(?:gemini|gemeni|gemmini|jamini|gemma\s+knee|je\s+mini)\b", re.I), "Google Gemini"),
    (re.compile(r"\borbit\s+a\.?\s*i\.?\b", re.I), "ORBIT AI"),
    (re.compile(r"\bquick\s*fix(?:\s*e)?\b|\bquickfixe\b", re.I), "QuickFixe"),
    (re.compile(r"\b(?:aadhya(?:'s)?|adhya(?:'s)?|adya(?:'s)?)\s+kitchen\b", re.I), "Aadhya's Kitchen"),
)

_AMBIGUOUS_ENTITY_HINTS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\b(?:anti\s+cavity|auntie\s+gravity|aunty\s+gravy|and\s+the\s+gravity|antigraffiti)\b", re.I), "Antigravity"),
    (re.compile(r"\b(?:prasad\s+committee|brother\s+dometti|brother\s+dommeti|facade\s+dommeti|present\s+dommeti)\b", re.I), "Prasad Dommeti"),
    (re.compile(r"\b(?:google\s+germany|google\s+chimney|google\s+gimmick)\b", re.I), "Google Gemini"),
)

_UNCLEAR_ACCENTED_CHAR_RE = re.compile(r"[À-ÖØ-öø-ÿ¿¡]")
_GARBLED_COMMAND_RE = re.compile(
    r"\b(?:awful\s+(?:chrome|youtube|google|antigravity|gmail)|chrome\s+rosa|rosa\s+chrome)\b",
    re.I,
)
_SHORT_UNCLEAR_FRAGMENTS = frozenset(
    {
        "que no", "qué no", "kno", "huh", "hmm", "hm", "uh", "um", "eh", "oh", "ah", "mhm", "er",
        "the", "a", "an", "and", "of", "to", "in", "it", "is",
    }
)


def is_unclear_or_non_command_speech(
    text: str,
    *,
    confidence: float | None = None,
    expected_language: str = "en-IN",
) -> tuple[bool, str]:
    """Detect unclear, non-English hallucinated, or ambiguous transcripts before acting on them."""
    raw = " ".join(str(text or "").split()).strip()
    if not raw:
        return True, "No clear speech was detected. Please repeat your command."

    low = raw.lower().strip(".!?,;:")
    lang_norm = normalize_stt_language(expected_language).lower()

    if low in _SHORT_UNCLEAR_FRAGMENTS:
        return True, f'I heard "{raw}", which sounds unclear. Please repeat your command.'

    if _GARBLED_COMMAND_RE.search(low):
        return True, f'I heard "{raw}", which sounds unclear. Please repeat your command clearly.'

    # Flag Latin-accented foreign fragments (e.g. "Qué no") when expecting English
    if lang_norm.startswith("en") and _UNCLEAR_ACCENTED_CHAR_RE.search(raw):
        return True, f'I heard "{raw}", which sounds unclear. Please repeat your command in English.'

    if confidence is not None and confidence < _MIN_OVERALL_CONFIDENCE:
        return True, f'Audio confidence was low ({confidence:.2f}) for "{raw}". Could you repeat clearly?'

    return False, ""


_VOICE_GOODBYE_RE = re.compile(
    r"^(?:okay\s+|ok\s+|alright\s+|please\s+)?(?:good\s*bye|bye(?:\s+bye)?|see\s+you)\s+(?:orbit|albeit|or\s+bit|our\s+bit)[.!?\s,]*$",
    re.I,
)
_VOICE_STOP_LISTEN_RE = re.compile(
    r"^(?:(?:hey|ok|okay|please)\s+)?(?:orbit[,:\s]+)?(?:stop|end|pause)\s+listen(?:ing|in)?(?:\s+(?:orbit|now|please))?[.!?\s,]*$",
    re.I,
)


def is_voice_exit_command(text: str) -> tuple[bool, str]:
    """Return (True, 'goodbye'|'stop') strictly for explicit voice conversation exit phrases."""
    raw = " ".join(str(text or "").split()).strip()
    if not raw:
        return False, ""
    if _VOICE_GOODBYE_RE.match(raw):
        return True, "goodbye"
    if _VOICE_STOP_LISTEN_RE.match(raw):
        return True, "stop"
    return False, ""


def extract_dictated_mobile_number(text: str, *, min_digits: int = 8, max_digits: int = 13) -> str:
    """Extract an explicitly spoken/typed mobile number without ever inventing digits."""
    digits = re.sub(r"\D+", "", str(text or ""))
    if min_digits <= len(digits) <= max_digits:
        return digits
    return ""


def normalize_stt_language(language: str | None) -> str:
    """Normalize speech recognition BCP-47 language tag (supports en-IN, en-US, hi-IN, te-IN)."""
    raw = str(language or "en-IN").strip().replace("_", "-")
    low = raw.lower()
    if low in {"en-in", "en_in", "indian english", "english (india)"}:
        return "en-IN"
    if low in {"en-us", "en", "english"}:
        return "en-US"
    if low in {"hi-in", "hi", "hindi"}:
        return "hi-IN"
    if low in {"te-in", "te", "telugu"}:
        return "te-IN"
    return raw or "en-IN"


def _extract_vosk_confidences(payload: dict[str, object]) -> tuple[dict[str, float], float | None]:
    """Extract per-word and average confidences from a Vosk FinalResult payload."""
    words_meta = payload.get("result")
    word_conf: dict[str, float] = {}
    confs: list[float] = []
    if isinstance(words_meta, list):
        for item in words_meta:
            if not isinstance(item, dict):
                continue
            w = str(item.get("word", "")).strip().lower()
            raw_c = item.get("conf")
            if w and isinstance(raw_c, (int, float)):
                c = max(0.0, min(1.0, float(raw_c)))
                word_conf[w] = min(word_conf[w], c) if w in word_conf else c
                confs.append(c)
    avg = round(sum(confs) / len(confs), 3) if confs else None
    return word_conf, avg


def correct_domain_entities(
    text: str,
    *,
    word_confidences: dict[str, float] | None = None,
    avg_confidence: float | None = None,
    expected_language: str = "en-IN",
) -> EntityCorrectionResult:
    """Apply confidence-aware correction for ORBIT AI domain terms without blind guessing."""
    raw = " ".join(str(text or "").split()).strip()
    if not raw:
        return EntityCorrectionResult(raw, raw)

    unclear_speech, unclear_prompt = is_unclear_or_non_command_speech(
        raw, confidence=None, expected_language=expected_language
    )
    if unclear_speech:
        return EntityCorrectionResult(
            original_text=raw,
            corrected_text=raw,
            needs_clarification=True,
            clarification_prompt=unclear_prompt,
        )

    wconf = {str(k).lower(): float(v) for k, v in (word_confidences or {}).items()}
    low_overall = avg_confidence is not None and avg_confidence < _MIN_OVERALL_CONFIDENCE
    low_entity_threshold = avg_confidence is not None and avg_confidence < _MIN_CONFIDENCE_FOR_AUTO_FIX

    def _span_has_low_conf(span_text: str) -> bool:
        if low_entity_threshold:
            return True
        tokens = re.findall(r"[a-z0-9]+", span_text.lower())
        vals = [wconf[t] for t in tokens if t in wconf]
        if not vals:
            return False
        return (sum(vals) / len(vals)) < _MIN_CONFIDENCE_FOR_AUTO_FIX

    # First check explicit ambiguous near-homophones -> NEVER silently rewrite; always ask.
    for pat, suggestion in _AMBIGUOUS_ENTITY_HINTS:
        if pat.search(raw):
            return EntityCorrectionResult(
                original_text=raw,
                corrected_text=raw,
                needs_clarification=True,
                clarification_prompt=f"Did you mean {suggestion}? Please confirm or repeat clearly.",
            )

    corrected = raw
    applied: list[tuple[str, str]] = []
    clarify_candidates: list[str] = []

    for pat, target in _SAFE_ENTITY_PATTERNS:
        def _repl(match: re.Match[str], canonical: str = target) -> str:
            span = match.group(0)
            resolved = canonical
            if canonical == "__SELF__":
                resolved = "Google Antigravity" if span.lower().startswith("google") else "Antigravity"
            if span == resolved:
                return span
            # Gate explicit domain variants strictly by Vosk confidence & baseline phonetic floor
            sim = SequenceMatcher(None, span.lower(), resolved.lower()).ratio()
            min_sim = 0.38 if resolved == "Hey ORBIT" else 0.55
            if _span_has_low_conf(span) or sim < min_sim:
                if resolved not in clarify_candidates:
                    clarify_candidates.append(resolved)
                return span
            applied.append((span, resolved))
            return resolved

        corrected = pat.sub(_repl, corrected)

    if clarify_candidates:
        joined = " or ".join(clarify_candidates)
        return EntityCorrectionResult(
            original_text=raw,
            corrected_text=raw,
            needs_clarification=True,
            clarification_prompt=f"Audio confidence was low. Did you mean {joined}? Please confirm or repeat clearly.",
        )

    if low_overall and not applied:
        return EntityCorrectionResult(
            original_text=raw,
            corrected_text=raw,
            needs_clarification=True,
            clarification_prompt=f'Audio confidence was low ({avg_confidence:.2f}). Did you say: "{raw}"?',
        )

    return EntityCorrectionResult(
        original_text=raw,
        corrected_text=corrected,
        needs_clarification=False,
        clarification_prompt="",
        applied_corrections=tuple(applied),
    )


@dataclass(frozen=True, slots=True)
class SpeechRecognitionResult:
    """Normalized transcription outcome returned by SpeechToTextService."""

    success: bool
    text: str
    provider: str
    error: str = ""
    latency_ms: float = 0.0
    confidence: float | None = None
    language: str = "en-IN"
    needs_clarification: bool = False
    clarification_prompt: str = ""
    raw_text: str = ""


class StreamingVoskSession:
    """Incremental Vosk decoder fed live during microphone capture to eliminate post-speech lag."""

    def __init__(
        self,
        model: object,
        sample_rate: int = 16000,
        language: str = "en-IN",
        recognizer: object | None = None,
        on_partial: Callable[[str], None] | None = None,
        on_release: Callable[[object], None] | None = None,
    ) -> None:
        self._recognizer = recognizer or vosk.KaldiRecognizer(model, float(sample_rate))
        try:
            self._recognizer.SetWords(True)
        except Exception:
            pass
        self._language = normalize_stt_language(language)
        self._partial_cb = on_partial
        self._release_cb = on_release
        self._chunks_fed = 0
        self._bytes_fed = 0
        self._segments: list[str] = []
        self._segment_wconf: dict[str, float] = {}
        self._segment_confs: list[float] = []
        self._last_partial = ""
        self._released = False
        self._logger = get_logger("speech_to_text")

    @property
    def has_audio(self) -> bool:
        return self._chunks_fed > 0 and self._bytes_fed > 0

    def release(self) -> None:
        """Reset and return pooled recognizer without waiting for GC."""
        if self._released:
            return
        self._released = True
        if self._release_cb is not None and self._recognizer is not None:
            try:
                self._release_cb(self._recognizer)
            except Exception:
                pass

    def feed(self, pcm_bytes: bytes) -> None:
        """Decode an incoming PCM16 audio chunk incrementally and emit live partial text."""
        if not pcm_bytes:
            return
        accepted = bool(self._recognizer.AcceptWaveform(pcm_bytes))
        self._chunks_fed += 1
        self._bytes_fed += len(pcm_bytes)

        if accepted:
            try:
                payload = json.loads(self._recognizer.Result() or "{}")
                seg = str(payload.get("text", "")).strip()
                if seg:
                    self._segments.append(seg)
                    wc, avg = _extract_vosk_confidences(payload)
                    self._segment_wconf.update(wc)
                    if avg is not None:
                        self._segment_confs.append(avg)
            except Exception:
                pass
            live_text = " ".join(self._segments).strip()
        elif self._partial_cb is not None:
            try:
                partial = json.loads(self._recognizer.PartialResult() or "{}")
                p = str(partial.get("partial", "")).strip()
                live_text = " ".join([*self._segments, p]).strip()
            except Exception:
                live_text = ""
        else:
            live_text = ""

        if live_text and self._partial_cb is not None and live_text != self._last_partial:
            self._last_partial = live_text
            try:
                self._partial_cb(live_text)
            except Exception:
                pass

    def finalize(self) -> SpeechRecognitionResult:
        """Flush final tokens from the already-decoded stream and measure finalization latency."""
        start = time.perf_counter()
        if not self.has_audio:
            self.release()
            return SpeechRecognitionResult(False, "", "offline_vosk", "No audio captured.", language=self._language)
        try:
            payload = json.loads(self._recognizer.FinalResult() or "{}")
            tail_text = str(payload.get("text", "")).strip()
            text = " ".join([*self._segments, tail_text]).strip()
            latency_ms = round((time.perf_counter() - start) * 1000.0, 2)
            if not text:
                return SpeechRecognitionResult(
                    False,
                    "",
                    "offline_vosk",
                    "No speech detected. Try speaking closer to the microphone.",
                    latency_ms=latency_ms,
                    language=self._language,
                )
            wconf = dict(self._segment_wconf)
            tail_wc, tail_avg = _extract_vosk_confidences(payload)
            wconf.update(tail_wc)
            confs = list(self._segment_confs)
            if tail_avg is not None:
                confs.append(tail_avg)
            avg_conf = round(sum(confs) / len(confs), 3) if confs else None
            corr = correct_domain_entities(
                text,
                word_confidences=wconf,
                avg_confidence=avg_conf,
                expected_language=self._language,
            )
            self._logger.info("[TIMING] vosk_finalize_ms=%.2f text=%r", latency_ms, corr.corrected_text)
            return SpeechRecognitionResult(
                True,
                corr.corrected_text,
                "offline_vosk",
                latency_ms=latency_ms,
                confidence=avg_conf,
                language=self._language,
                needs_clarification=corr.needs_clarification,
                clarification_prompt=corr.clarification_prompt,
                raw_text=text,
            )
        except Exception as exc:
            latency_ms = round((time.perf_counter() - start) * 1000.0, 2)
            self._logger.error("Streaming Vosk finalization failed: %s", exc)
            return SpeechRecognitionResult(
                False,
                "",
                "offline_vosk",
                f"Offline speech recognition error: {exc}",
                latency_ms=latency_ms,
            )
        finally:
            self.release()


class SpeechToTextService:
    """Converts captured PCM16 audio into text offline via Vosk or optionally online."""

    def __init__(self, models_dir: Path) -> None:
        self.models_dir = Path(models_dir).resolve()
        self._logger = get_logger("speech_to_text")
        self._model_lock = threading.Lock()
        self._pool_lock = threading.Lock()
        self._cached_model_path: Path | None = None
        self._cached_vosk_model: object | None = None
        self._recognizer_pool: dict[tuple[Path, int], object] = {}

    def find_offline_model_dir(self, language: str = "en-IN") -> Path | None:
        """Locate an installed Vosk acoustic model directory preferring the requested language."""
        env_dir = os.environ.get("ORBIT_AI_VOSK_MODEL_DIR", "").strip()
        if env_dir:
            candidate = Path(env_dir).expanduser().resolve()
            if self._looks_like_vosk_model(candidate):
                return candidate

        lang_norm = normalize_stt_language(language).lower()
        lang_tokens: tuple[str, ...] = ()
        if lang_norm.startswith("hi"):
            lang_tokens = ("-hi", "hindi")
        elif lang_norm.startswith("te"):
            lang_tokens = ("-te", "telugu")
        elif lang_norm == "en-in":
            lang_tokens = ("en-in", "indian")
        elif lang_norm.startswith("en"):
            lang_tokens = ("en-us", "-en-")

        if self.models_dir.is_dir() and lang_tokens:
            for child in sorted(self.models_dir.iterdir()):
                name_low = child.name.lower()
                if child.is_dir() and any(tok in name_low for tok in lang_tokens) and self._looks_like_vosk_model(child):
                    return child

        default_candidate = self.models_dir / DEFAULT_VOSK_MODEL_NAME
        if self._looks_like_vosk_model(default_candidate):
            return default_candidate

        if self.models_dir.is_dir():
            for child in sorted(self.models_dir.iterdir()):
                if child.is_dir() and self._looks_like_vosk_model(child):
                    return child

        # Also check optional bundled models directory next to frozen executable / repo root
        import sys as _sys

        bundled_roots = [
            Path(getattr(_sys, "_MEIPASS", "")) / "models",
            Path(_sys.executable).resolve().parent / "models",
        ]
        for root in bundled_roots:
            try:
                if root.is_dir():
                    cand = root / DEFAULT_VOSK_MODEL_NAME
                    if self._looks_like_vosk_model(cand):
                        return cand
                    for child in sorted(root.iterdir()):
                        if child.is_dir() and self._looks_like_vosk_model(child):
                            return child
            except OSError:
                continue
        return None

    @staticmethod
    def _looks_like_vosk_model(path: Path) -> bool:
        try:
            return path.is_dir() and (
                (path / "am" / "final.mdl").is_file() or (path / "conf" / "model.conf").is_file()
            )
        except OSError:
            return False

    def is_offline_model_available(self) -> bool:
        """Return True if a local offline Vosk model is installed."""
        return vosk is not None and self.find_offline_model_dir() is not None

    @staticmethod
    def _build_ssl_context() -> ssl.SSLContext:
        """Build a reliable TLS context using certifi when available (critical in PyInstaller builds)."""
        try:
            import certifi

            return ssl.create_default_context(cafile=certifi.where())
        except Exception:
            return ssl.create_default_context()

    def download_default_offline_model(
        self,
        progress_callback: Callable[[int], None] | None = None,
        timeout: float = 30.0,
    ) -> Path:
        """Download and safely extract the lightweight (~40 MB) English Vosk model into models_dir."""
        self.models_dir.mkdir(parents=True, exist_ok=True)
        existing = self.find_offline_model_dir()
        if existing is not None:
            return existing

        archive_path = self.models_dir / f"{DEFAULT_VOSK_MODEL_NAME}.zip.downloading"
        self._logger.info("Downloading offline Vosk speech model to %s", self.models_dir)
        ssl_ctx = self._build_ssl_context()
        req = urllib.request.Request(
            DEFAULT_VOSK_MODEL_URL,
            headers={"User-Agent": "ORBIT-AI/0.5.3"},
            method="GET",
        )

        try:
            with urllib.request.urlopen(req, timeout=timeout, context=ssl_ctx) as resp:
                total_size = int(resp.headers.get("Content-Length") or 0)
                downloaded = 0
                with archive_path.open("wb") as out:
                    while True:
                        chunk = resp.read(256 * 1024)
                        if not chunk:
                            break
                        out.write(chunk)
                        downloaded += len(chunk)
                        if progress_callback is not None and total_size > 0:
                            progress_callback(min(100, int((downloaded * 100) / total_size)))

            base_resolved = self.models_dir.resolve()
            with zipfile.ZipFile(archive_path, "r") as zf:
                for member in zf.infolist():
                    target = (base_resolved / member.filename).resolve()
                    if not target.is_relative_to(base_resolved):
                        raise RuntimeError(f"Blocked unsafe archive path in Vosk model: {member.filename}")
                zf.extractall(base_resolved)
        except Exception as exc:
            raise RuntimeError(
                f"Could not download offline Vosk speech model ({exc}). "
                "Check your internet connection or firewall and try again."
            ) from exc
        finally:
            if archive_path.exists():
                archive_path.unlink(missing_ok=True)

        installed = self.find_offline_model_dir()
        if installed is None:
            raise RuntimeError("Vosk model archive extracted, but model files were not found.")
        if progress_callback is not None:
            progress_callback(100)
        return installed

    def transcribe(
        self,
        pcm_bytes: bytes,
        sample_rate: int = 16000,
        provider: str = "offline_vosk",
        language: str = "en-IN",
    ) -> SpeechRecognitionResult:
        """Transcribe 16-bit mono PCM audio bytes using the explicitly configured provider and language."""
        lang_code = normalize_stt_language(language)
        if not pcm_bytes:
            return SpeechRecognitionResult(False, "", provider, "No audio captured.", language=lang_code)

        if provider == "online_google":
            return self._transcribe_online_google(pcm_bytes, sample_rate, language=lang_code)
        return self._transcribe_offline_vosk(pcm_bytes, sample_rate, language=lang_code)

    def get_or_load_model(self, language: str = "en-IN") -> object | None:
        """Return cached offline Vosk model if installed, without duplicating RAM."""
        if vosk is None:
            return None
        model_dir = self.find_offline_model_dir(language=language)
        if model_dir is None:
            return None
        return self._get_vosk_model(model_dir)

    def prewarm_recognizer(self, language: str = "en-IN", sample_rate: int = 16000) -> bool:
        """Pre-allocate a KaldiRecognizer in memory so voice startup hits ~0.5 ms Reset() latency."""
        if vosk is None:
            return False
        lang_code = normalize_stt_language(language)
        model_dir = self.find_offline_model_dir(language=lang_code)
        if model_dir is None:
            return False
        model = self._get_vosk_model(model_dir)
        key = (model_dir, int(sample_rate))
        with self._pool_lock:
            if key in self._recognizer_pool:
                return True
        rec = vosk.KaldiRecognizer(model, float(sample_rate))
        try:
            rec.SetWords(True)
        except Exception:
            pass
        with self._pool_lock:
            self._recognizer_pool.setdefault(key, rec)
        return True

    def _acquire_recognizer(self, model_dir: Path, model: object, sample_rate: int) -> object | None:
        key = (model_dir, int(sample_rate))
        with self._pool_lock:
            rec = self._recognizer_pool.pop(key, None)
        if rec is not None and hasattr(rec, "Reset"):
            try:
                rec.Reset()
                return rec
            except Exception:
                return None
        return None

    def _return_recognizer(self, model_dir: Path, sample_rate: int, rec: object) -> None:
        if rec is None or not hasattr(rec, "Reset"):
            return
        try:
            rec.Reset()
        except Exception:
            return
        key = (model_dir, int(sample_rate))
        with self._pool_lock:
            self._recognizer_pool.setdefault(key, rec)

    def create_streaming_session(
        self,
        sample_rate: int = 16000,
        language: str = "en-IN",
        on_partial: Callable[[str], None] | None = None,
    ) -> StreamingVoskSession | None:
        """Create an incremental Vosk decoding session backed by the cached model & warm recognizer pool."""
        lang_code = normalize_stt_language(language)
        model_dir = self.find_offline_model_dir(language=lang_code)
        if model_dir is None or vosk is None:
            return None
        t0 = time.perf_counter()
        model = self._get_vosk_model(model_dir)
        pooled = self._acquire_recognizer(model_dir, model, sample_rate)
        try:
            sess = StreamingVoskSession(
                model,
                sample_rate=sample_rate,
                language=lang_code,
                recognizer=pooled,
                on_partial=on_partial,
                on_release=lambda rec, md=model_dir, sr=int(sample_rate): self._return_recognizer(md, sr, rec),
            )
            self._logger.debug(
                "[TIMING] create_streaming_session_ms=%.2f (pooled=%s)",
                (time.perf_counter() - t0) * 1000.0,
                pooled is not None,
            )
            return sess
        except Exception as exc:
            self._logger.warning("Could not create streaming Vosk session: %s", exc)
            return None

    def _get_vosk_model(self, model_dir: Path) -> object:
        if self._cached_vosk_model is not None and self._cached_model_path == model_dir:
            return self._cached_vosk_model
        with self._model_lock:
            if self._cached_vosk_model is not None and self._cached_model_path == model_dir:
                return self._cached_vosk_model
            vosk.SetLogLevel(-1)
            model = vosk.Model(str(model_dir))
            self._cached_model_path = model_dir
            self._cached_vosk_model = model
            return model

    def _transcribe_offline_vosk(
        self,
        pcm_bytes: bytes,
        sample_rate: int,
        language: str = "en-IN",
    ) -> SpeechRecognitionResult:
        lang_code = normalize_stt_language(language)
        if vosk is None:
            return SpeechRecognitionResult(
                False,
                "",
                "offline_vosk",
                "Offline Vosk library is not installed.",
                language=lang_code,
            )

        model_dir = self.find_offline_model_dir(language=lang_code)
        if model_dir is None:
            return SpeechRecognitionResult(
                False,
                "",
                "offline_vosk",
                "Offline Vosk model not found. Download it in Settings -> Voice Settings or switch to Online STT.",
                language=lang_code,
            )

        start = time.perf_counter()
        try:
            model = self._get_vosk_model(model_dir)
            recognizer = vosk.KaldiRecognizer(model, float(sample_rate))
            try:
                recognizer.SetWords(True)
            except Exception:
                pass
            # Process in 8 KB chunks to keep memory flat
            step = 8192
            for offset in range(0, len(pcm_bytes), step):
                recognizer.AcceptWaveform(pcm_bytes[offset : offset + step])
            payload = json.loads(recognizer.FinalResult() or "{}")
            text = str(payload.get("text", "")).strip()
            latency_ms = round((time.perf_counter() - start) * 1000.0, 2)
            if not text:
                return SpeechRecognitionResult(
                    False,
                    "",
                    "offline_vosk",
                    "No speech detected. Try speaking closer to the microphone.",
                    latency_ms=latency_ms,
                    language=lang_code,
                )
            wconf, avg_conf = _extract_vosk_confidences(payload)
            corr = correct_domain_entities(
                text,
                word_confidences=wconf,
                avg_confidence=avg_conf,
                expected_language=lang_code,
            )
            return SpeechRecognitionResult(
                True,
                corr.corrected_text,
                "offline_vosk",
                latency_ms=latency_ms,
                confidence=avg_conf,
                language=lang_code,
                needs_clarification=corr.needs_clarification,
                clarification_prompt=corr.clarification_prompt,
                raw_text=text,
            )
        except Exception as exc:
            latency_ms = round((time.perf_counter() - start) * 1000.0, 2)
            self._logger.error("Offline Vosk transcription failed: %s", exc)
            return SpeechRecognitionResult(
                False,
                "",
                "offline_vosk",
                f"Offline speech recognition error: {exc}",
                latency_ms=latency_ms,
                language=lang_code,
            )

    def _transcribe_online_google(
        self,
        pcm_bytes: bytes,
        sample_rate: int,
        language: str = "en-IN",
    ) -> SpeechRecognitionResult:
        lang_code = normalize_stt_language(language)
        if sr is None:
            return SpeechRecognitionResult(
                False,
                "",
                "online_google",
                "SpeechRecognition package is not installed.",
                language=lang_code,
            )

        recognizer = sr.Recognizer()
        audio_data = sr.AudioData(pcm_bytes, sample_rate, 2)
        api_key = os.environ.get("ORBIT_AI_STT_API_KEY", "").strip() or None

        try:
            try:
                text = recognizer.recognize_google(audio_data, key=api_key, language=lang_code)
            except TypeError:
                text = recognizer.recognize_google(audio_data, key=api_key)
            cleaned = str(text).strip()
            if not cleaned:
                return SpeechRecognitionResult(
                    False,
                    "",
                    "online_google",
                    "No speech recognized.",
                    language=lang_code,
                )
            corr = correct_domain_entities(cleaned, expected_language=lang_code)
            return SpeechRecognitionResult(
                True,
                corr.corrected_text,
                "online_google",
                language=lang_code,
                needs_clarification=corr.needs_clarification,
                clarification_prompt=corr.clarification_prompt,
                raw_text=cleaned,
            )
        except sr.UnknownValueError:
            return SpeechRecognitionResult(
                False,
                "",
                "online_google",
                "Could not understand audio. Please try speaking clearly.",
                language=lang_code,
            )
        except sr.RequestError as exc:
            self._logger.warning("Online speech service error: %s", exc)
            return SpeechRecognitionResult(
                False,
                "",
                "online_google",
                f"Online speech recognition unavailable: {exc}",
                language=lang_code,
            )
        except Exception as exc:
            self._logger.error("Unexpected online STT failure: %s", exc)
            return SpeechRecognitionResult(
                False,
                "",
                "online_google",
                f"Speech recognition error: {exc}",
                language=lang_code,
            )
