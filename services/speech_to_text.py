"""Speech-to-text service supporting offline Vosk and optional explicit online recognition."""

from __future__ import annotations

import json
import os
import urllib.request
import zipfile
from dataclasses import dataclass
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


@dataclass(frozen=True, slots=True)
class SpeechRecognitionResult:
    """Normalized transcription outcome returned by SpeechToTextService."""

    success: bool
    text: str
    provider: str
    error: str = ""


class SpeechToTextService:
    """Converts captured PCM16 audio into text offline via Vosk or optionally online."""

    def __init__(self, models_dir: Path) -> None:
        self.models_dir = Path(models_dir).resolve()
        self._logger = get_logger("speech_to_text")
        self._cached_model_path: Path | None = None
        self._cached_vosk_model: object | None = None

    def find_offline_model_dir(self) -> Path | None:
        """Locate an installed Vosk acoustic model directory if present."""
        env_dir = os.environ.get("ORBIT_AI_VOSK_MODEL_DIR", "").strip()
        if env_dir:
            candidate = Path(env_dir).expanduser().resolve()
            if self._looks_like_vosk_model(candidate):
                return candidate

        default_candidate = self.models_dir / DEFAULT_VOSK_MODEL_NAME
        if self._looks_like_vosk_model(default_candidate):
            return default_candidate

        if self.models_dir.is_dir():
            for child in sorted(self.models_dir.iterdir()):
                if child.is_dir() and self._looks_like_vosk_model(child):
                    return child
        return None

    @staticmethod
    def _looks_like_vosk_model(path: Path) -> bool:
        return path.is_dir() and (
            (path / "am" / "final.mdl").is_file() or (path / "conf" / "model.conf").is_file()
        )

    def is_offline_model_available(self) -> bool:
        """Return True if a local offline Vosk model is installed."""
        return vosk is not None and self.find_offline_model_dir() is not None

    def download_default_offline_model(
        self,
        progress_callback: Callable[[int], None] | None = None,
    ) -> Path:
        """Download and extract the lightweight (~40 MB) English Vosk model into models_dir."""
        self.models_dir.mkdir(parents=True, exist_ok=True)
        existing = self.find_offline_model_dir()
        if existing is not None:
            return existing

        archive_path = self.models_dir / f"{DEFAULT_VOSK_MODEL_NAME}.zip"
        self._logger.info("Downloading offline Vosk speech model to %s", self.models_dir)

        def _report(block_num: int, block_size: int, total_size: int) -> None:
            if progress_callback is not None and total_size > 0:
                pct = min(100, int((block_num * block_size * 100) / total_size))
                progress_callback(pct)

        try:
            urllib.request.urlretrieve(DEFAULT_VOSK_MODEL_URL, archive_path, reporthook=_report)
            with zipfile.ZipFile(archive_path, "r") as zf:
                zf.extractall(self.models_dir)
        finally:
            if archive_path.exists():
                archive_path.unlink(missing_ok=True)

        installed = self.find_offline_model_dir()
        if installed is None:
            raise RuntimeError("Vosk model archive extracted, but model files were not found.")
        return installed

    def transcribe(
        self,
        pcm_bytes: bytes,
        sample_rate: int = 16000,
        provider: str = "offline_vosk",
    ) -> SpeechRecognitionResult:
        """Transcribe 16-bit mono PCM audio bytes using the explicitly configured provider."""
        if not pcm_bytes:
            return SpeechRecognitionResult(False, "", provider, "No audio captured.")

        if provider == "online_google":
            return self._transcribe_online_google(pcm_bytes, sample_rate)
        return self._transcribe_offline_vosk(pcm_bytes, sample_rate)

    def _get_vosk_model(self, model_dir: Path) -> object:
        if self._cached_vosk_model is not None and self._cached_model_path == model_dir:
            return self._cached_vosk_model
        vosk.SetLogLevel(-1)
        model = vosk.Model(str(model_dir))
        self._cached_model_path = model_dir
        self._cached_vosk_model = model
        return model

    def _transcribe_offline_vosk(self, pcm_bytes: bytes, sample_rate: int) -> SpeechRecognitionResult:
        if vosk is None:
            return SpeechRecognitionResult(
                False,
                "",
                "offline_vosk",
                "Offline Vosk library is not installed.",
            )

        model_dir = self.find_offline_model_dir()
        if model_dir is None:
            return SpeechRecognitionResult(
                False,
                "",
                "offline_vosk",
                "Offline Vosk model not found. Download it in Settings -> Voice Settings or switch to Online STT.",
            )

        try:
            model = self._get_vosk_model(model_dir)
            recognizer = vosk.KaldiRecognizer(model, float(sample_rate))
            # Process in 8 KB chunks to keep memory flat
            step = 8192
            for offset in range(0, len(pcm_bytes), step):
                recognizer.AcceptWaveform(pcm_bytes[offset : offset + step])
            payload = json.loads(recognizer.FinalResult() or "{}")
            text = str(payload.get("text", "")).strip()
            if not text:
                return SpeechRecognitionResult(
                    False,
                    "",
                    "offline_vosk",
                    "No speech detected. Try speaking closer to the microphone.",
                )
            return SpeechRecognitionResult(True, text, "offline_vosk")
        except Exception as exc:
            self._logger.error("Offline Vosk transcription failed: %s", exc)
            return SpeechRecognitionResult(
                False,
                "",
                "offline_vosk",
                f"Offline speech recognition error: {exc}",
            )

    def _transcribe_online_google(self, pcm_bytes: bytes, sample_rate: int) -> SpeechRecognitionResult:
        if sr is None:
            return SpeechRecognitionResult(
                False,
                "",
                "online_google",
                "SpeechRecognition package is not installed.",
            )

        recognizer = sr.Recognizer()
        audio_data = sr.AudioData(pcm_bytes, sample_rate, 2)
        api_key = os.environ.get("ORBIT_AI_STT_API_KEY", "").strip() or None

        try:
            text = recognizer.recognize_google(audio_data, key=api_key)
            cleaned = str(text).strip()
            if not cleaned:
                return SpeechRecognitionResult(
                    False,
                    "",
                    "online_google",
                    "No speech recognized.",
                )
            return SpeechRecognitionResult(True, cleaned, "online_google")
        except sr.UnknownValueError:
            return SpeechRecognitionResult(
                False,
                "",
                "online_google",
                "Could not understand audio. Please try speaking clearly.",
            )
        except sr.RequestError as exc:
            self._logger.warning("Online speech service error: %s", exc)
            return SpeechRecognitionResult(
                False,
                "",
                "online_google",
                f"Online speech recognition unavailable: {exc}",
            )
        except Exception as exc:
            self._logger.error("Unexpected online STT failure: %s", exc)
            return SpeechRecognitionResult(
                False,
                "",
                "online_google",
                f"Speech recognition error: {exc}",
            )
