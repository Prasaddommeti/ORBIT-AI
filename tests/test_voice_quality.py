"""Regression tests for ORBIT AI natural voice selection, rate defaults, text preparation, and PCM smoothness."""

from __future__ import annotations

import math
from array import array

from types import SimpleNamespace

from PySide6.QtCore import QObject, Signal
from PySide6.QtTextToSpeech import QTextToSpeech, QVoice
from PySide6.QtWidgets import QApplication

from config.settings import load_settings
from core.app_controller import AppController
from core.event_manager import EventManager
from database.db_manager import DatabaseManager
from services.audio_manager import AudioManager
from services.neural_tts_provider import (
    DEFAULT_NEURAL_VOICE_ID,
    EdgeNeuralTTSProvider,
    find_neural_voice,
    is_neural_voice_id,
    rate_multiplier_to_edge_str,
    scale_pcm16_volume,
    upsample_2x_windowed_sinc_pcm16,
)
from services.speech_to_text import SpeechToTextService
from services.text_to_speech import (
    TextToSpeechService,
    VoiceInfo,
    _SapiAudioPlaybackWorker,
    _apply_soft_edge_envelope,
    _resample_pcm16_cubic,
    _select_sapi_format_type,
    build_sapi_xml,
    clean_text_for_speech,
    describe_voice_role,
    list_audio_outputs,
    prepare_speech_paragraphs,
    rank_voice_priority,
)
from services.voice_controller import VoiceController
from ui.components.settings_page import SettingsPageWidget


def test_voice_ranking_prefers_onecore_warm_female_then_soft_male() -> None:
    voices = [
        "Microsoft David Desktop - English (United States)",
        "Microsoft Zira Desktop - English (United States)",
        "Microsoft David - English (United States)",
        "Microsoft Mark - English (United States)",
        "Microsoft Zira - English (United States)",
    ]
    ranked = sorted(voices, key=rank_voice_priority)
    assert ranked[0] == "Microsoft Zira - English (United States)"
    assert ranked[1] == "Microsoft Mark - English (United States)"
    assert ranked[2] == "Microsoft David - English (United States)"
    assert describe_voice_role(ranked[0]) == "Warm Female (Recommended)"
    assert describe_voice_role(ranked[1]) == "Soft Male Alternative"


def test_default_speech_rate_within_calm_range(tmp_path) -> None:
    settings = load_settings(data_dir=tmp_path / "cfg", create_dirs=False)
    assert settings.speech_rate == 1.15
    assert 1.10 <= settings.speech_rate <= 1.25


def test_sapi_native_format_selection_and_soft_envelope() -> None:
    assert _select_sapi_format_type(48000) == (38, 48000)
    assert _select_sapi_format_type(44100) == (34, 44100)

    # 100 ms 440Hz sine @ 48 kHz
    samples = array("h", [int(12000 * math.sin(2.0 * math.pi * 440.0 * i / 48000.0)) for i in range(4800)])
    enveloped = _apply_soft_edge_envelope(samples.tobytes(), sample_rate=48000, fade_ms=4.0)
    out = array("h")
    out.frombytes(enveloped)
    assert out[0] == 0
    assert abs(out[-1]) < 200
    assert max(abs(x) for x in out[500:-500]) > 11000

    resampled = _resample_pcm16_cubic(samples.tobytes(), src_rate=48000, dst_rate=44100)
    assert abs(len(resampled) // 2 - 4410) <= 5


def test_natural_text_preparation_and_sapi_xml_pauses() -> None:
    assert clean_text_for_speech("**Hello** `world` [Docs](https://example.com)") == "Hello world Docs"

    prepared = clean_text_for_speech(
        "Dr. Prasad, budget is $50 & disk free is 5.7 GB — CPU is 42% (approx. 3.4 GHz).\n"
        "Check https://chatgpt.com for details, e.g. prompts & etc."
    )
    assert "Doctor Prasad" in prepared
    assert "50 dollars" in prepared
    assert "5.7 gigabytes" in prepared
    assert "42 percent" in prepared
    assert "approximately" in prepared
    assert "3.4 gigahertz" in prepared
    assert "chatgpt dot com" in prepared
    assert "for example" in prepared
    assert "and so on" in prepared

    paragraphs = prepare_speech_paragraphs("Paragraph one is short.\n\nParagraph two has details!")
    assert paragraphs == ["Paragraph one is short.", "Paragraph two has details!"]

    # Default local fallback XML omits pitch shifting to prevent robotic formant distortion.
    xml = build_sapi_xml("Hello A & B. Ready now!", sentence_pause_ms=210)
    assert "<pitch" not in xml
    assert "A &amp; B." in xml
    assert '<silence msec="210"/>' in xml


def test_list_audio_outputs_matches_default_across_mme_and_wasapi(monkeypatch) -> None:
    fake_devices = [
        {"name": "Headphones (Realtek(R) Audio)", "max_output_channels": 2, "hostapi": 0},
        {"name": "Speakers (Realtek(R) Audio)", "max_output_channels": 2, "hostapi": 0},
        {"name": "Headphones (Realtek(R) Audio)", "max_output_channels": 2, "hostapi": 1},
        {"name": "Speakers (Realtek(R) Audio)", "max_output_channels": 2, "hostapi": 1},
    ]
    fake_hostapis = [{"name": "MME"}, {"name": "Windows WASAPI"}]
    fake_sd = SimpleNamespace(
        default=SimpleNamespace(device=[0, 0]),  # MME Headphones at index 0
        query_devices=lambda: fake_devices,
        query_hostapis=lambda: fake_hostapis,
    )
    monkeypatch.setattr("services.text_to_speech.sd", fake_sd)
    outputs = list_audio_outputs()
    assert len(outputs) == 2
    assert outputs[0].name == "Headphones (Realtek(R) Audio)"
    assert outputs[0].index == 2  # Upgraded to WASAPI
    assert outputs[0].is_default is True
    assert outputs[1].is_default is False


def test_streaming_ai_finish_triggers_tts_with_output_device_sync(tmp_path, monkeypatch) -> None:
    app = QApplication.instance() or QApplication([])
    monkeypatch.setenv("ORBIT_AI_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("ORBIT_AI_CREDENTIAL_NAMESPACE", f"ORBIT-TEST-{tmp_path.name}")

    class _RecordingTTSBackend(QObject):
        stateChanged = Signal(QTextToSpeech.State)
        errorOccurred = Signal(QTextToSpeech.ErrorReason, str)

        def __init__(self) -> None:
            super().__init__()
            self._state = QTextToSpeech.State.Ready
            self.spoken: list[str] = []
            self.rate = 0.0
            self.volume = 0.0

        def state(self) -> QTextToSpeech.State:
            return self._state

        def availableVoices(self) -> list[QVoice]:
            return []

        def setVoice(self, _v: QVoice) -> None:
            return None

        def setRate(self, r: float) -> None:
            self.rate = r

        def setVolume(self, v: float) -> None:
            self.volume = v

        def say(self, text: str) -> None:
            self.spoken.append(text)
            self._state = QTextToSpeech.State.Speaking
            self.stateChanged.emit(QTextToSpeech.State.Speaking)

        def stop(self) -> None:
            self._state = QTextToSpeech.State.Ready
            self.stateChanged.emit(QTextToSpeech.State.Ready)

    backend = _RecordingTTSBackend()
    tts = TextToSpeechService(backend=backend)
    outputs_set: list[str] = []
    tts.set_output_device = lambda dev: outputs_set.append(dev)  # type: ignore[method-assign]

    settings = load_settings()
    settings.voice_output_enabled = True
    settings.audio_output_device_id = "Headphones (Realtek(R) Audio)"
    settings.speech_rate = 0.93
    settings.speech_volume = 0.85

    vc = VoiceController(
        settings=settings,
        audio_manager=AudioManager(),
        stt_service=SpeechToTextService(settings.models_dir),
        tts_service=tts,
    )
    ctrl = AppController(settings=settings, db_manager=DatabaseManager(settings.db_path), event_manager=EventManager(), voice_controller=vc)
    ctrl.initialize()
    try:
        ctrl._on_ai_stream_started("msg-1")
        ctrl._on_ai_stream_chunk("msg-1", "Hello **Prasad**, all ")
        ctrl._on_ai_stream_chunk("msg-1", "systems are 100% ready.")
        ctrl._on_ai_stream_finished("msg-1", "Hello **Prasad**, all systems are 100% ready.", "gemini")
        app.processEvents()
        assert backend.spoken == ["Hello Prasad, all systems are 100 percent ready."]
        assert outputs_set[-1] == "Headphones (Realtek(R) Audio)"
    finally:
        ctrl.shutdown()


def test_neural_provider_helpers_and_offline_fallback(monkeypatch) -> None:
    assert is_neural_voice_id(DEFAULT_NEURAL_VOICE_ID) is True
    assert is_neural_voice_id("Microsoft Zira - English (United States)") is False
    assert find_neural_voice("andrew") is not None
    assert rate_multiplier_to_edge_str(0.93) == "-7%"
    assert rate_multiplier_to_edge_str(1.25) == "+25%"

    samples = array("h", [10000, -10000, 4000, -4000])
    scaled = scale_pcm16_volume(samples.tobytes(), 0.5)
    out = array("h")
    out.frombytes(scaled)
    assert list(out) == [5000, -5000, 2000, -2000]

    provider = EdgeNeuralTTSProvider()
    assert len(provider.list_voices()) >= 8

    # Verify _SapiAudioPlaybackWorker falls back cleanly to local SAPI when neural fails offline
    import threading

    class _FailingNeural:
        is_available = True

        def synthesize_pcm16(self, **_kwargs) -> bytes:
            raise ConnectionError("Simulated offline state")

    worker = _SapiAudioPlaybackWorker(
        utterance_id=1,
        text="Offline fallback check.",
        voice_name=DEFAULT_NEURAL_VOICE_ID,
        rate_multiplier=0.93,
        volume=0.85,
        output_device_name="",
        stop_event=threading.Event(),
        neural_provider=_FailingNeural(),  # type: ignore[arg-type]
    )
    assert worker._should_try_neural() is True
    assert worker._resolve_local_fallback_voice() == ""

    worker_male = _SapiAudioPlaybackWorker(
        utterance_id=2,
        text="Male fallback.",
        voice_name="en-US-AndrewNeural",
        rate_multiplier=0.93,
        volume=0.85,
        output_device_name="",
        stop_event=threading.Event(),
        neural_provider=_FailingNeural(),  # type: ignore[arg-type]
    )
    assert worker_male._resolve_local_fallback_voice() == "Microsoft Mark"


def test_settings_page_preview_emits_selected_voice(tmp_path) -> None:
    app = QApplication.instance() or QApplication([])
    settings = load_settings(data_dir=tmp_path / "cfg", create_dirs=False)
    page = SettingsPageWidget(settings.to_public_dict())
    try:
        voices = [
            VoiceInfo(name="en-US-AvaNeural", locale="en_US", role="Ava (Neural)", provider="edge_neural", is_neural=True),
            VoiceInfo(name="Microsoft Zira - English (United States)", locale="en_US", role="Warm Female", provider="sapi_audio", is_neural=False),
        ]
        page.populate_voices(voices, selected_name="")
        assert page.voice_combo.count() == 3

        previewed: list[str] = []
        page.preview_voice_requested.connect(previewed.append)

        for idx in range(page.voice_combo.count()):
            page.voice_combo.setCurrentIndex(idx)
            page.preview_voice_btn.click()
            app.processEvents()

        assert previewed == ["", "en-US-AvaNeural", "Microsoft Zira - English (United States)"]
    finally:
        page.close()


def test_windowed_sinc_upsampler_and_stereo_float32_payload() -> None:
    import threading

    # 1 kHz sine @ 24 kHz (240 samples = 10 ms) -> 480 samples @ 48 kHz
    sine_24k = array("h", [int(16000 * math.sin(2.0 * math.pi * 1000.0 * i / 24000.0)) for i in range(240)])
    up_48k_bytes = upsample_2x_windowed_sinc_pcm16(sine_24k.tobytes())
    up_48k = array("h")
    up_48k.frombytes(up_48k_bytes)
    assert len(up_48k) == 480
    # Interior odd sample at midpoint preserves high-frequency smoothness near peak (~16000)
    assert max(abs(x) for x in up_48k[20:-20]) > 15200

    worker = _SapiAudioPlaybackWorker(
        utterance_id=7,
        text="Test",
        voice_name="en-US-AvaNeural",
        rate_multiplier=1.0,
        volume=0.85,
        output_device_name="",
        stop_event=threading.Event(),
    )
    stereo_f32_bytes = worker._prepare_pcm_payload(
        sine_24k.tobytes(), pcm_sr=24000, target_sr=48000, ch=2, dtype="float32", volume=0.85
    )
    f_arr = array("f")
    f_arr.frombytes(stereo_f32_bytes)
    # 480 frames * 2 channels = 960 floats; L == R cleanly; bounded in [-0.85, 0.85]
    assert len(f_arr) == 960
    assert math.isclose(f_arr[100], f_arr[101], rel_tol=1e-6)
    assert max(abs(x) for x in f_arr) <= 0.86


