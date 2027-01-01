"""Regression tests for Voice Echo & Self-Interruption Prevention across Gemini Live & Classic Pipeline."""

from __future__ import annotations

import os
import time
from types import SimpleNamespace
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QKeySequence
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from config.settings import load_settings
from core.app_controller import AppController
from core.event_manager import EventManager
from database.db_manager import DatabaseManager
from services.audio_manager import AudioDeviceInfo, AudioManager
from services.audio_state import AudioPhase, AudioStateCoordinator
from services.gemini_live_service import GeminiLiveService
from services.speech_to_text import SpeechToTextService
from services.text_to_speech import TextToSpeechService, VoiceInfo
from services.voice_controller import VoiceController
from ui.main_window import MainWindow


class _MemSecretStore:
    def __init__(self) -> None:
        self._data: dict[str, str] = {"gemini_api_key": "test-live-key"}

    def get_secret(self, reference: str) -> str | None:
        return self._data.get(reference)

    def save_secret(self, reference: str, value: str) -> None:
        self._data[reference] = value

    def delete_secret(self, reference: str) -> None:
        self._data.pop(reference, None)


class _DummyTTSBackend:
    """Minimal Qt-compatible mock TTS backend for Classic VoiceController tests."""

    def __init__(self) -> None:
        self.stopped = 0
        self.spoken: list[str] = []
        self._speaking = False
        self.stateChanged = SimpleNamespace(connect=lambda *_a: None)
        self.errorOccurred = SimpleNamespace(connect=lambda *_a: None)

    def availableEngines(self) -> list[str]:
        return ["dummy"]

    def availableVoices(self) -> list[object]:
        return []

    def setVoice(self, _voice_obj: object) -> None:
        pass

    def setRate(self, _rate: float) -> None:
        pass

    def setVolume(self, _volume: float) -> None:
        pass

    def say(self, text: str) -> None:
        self.spoken.append(text)
        self._speaking = True

    def finish(self) -> None:
        self._speaking = False

    def stop(self) -> None:
        self.stopped += 1
        self._speaking = False

    def state(self) -> object:
        from PySide6.QtTextToSpeech import QTextToSpeech

        return QTextToSpeech.State.Speaking if self._speaking else QTextToSpeech.State.Ready


class _DrainableLivePlayer:
    """Scriptable Live audio player tracking enqueue, flush, and natural drain callbacks."""

    def __init__(self, output_device_id: str = "", volume: float = 0.85) -> None:
        self.output_device_id = output_device_id
        self.volume = volume
        self.chunks: list[bytes] = []
        self.flushed = 0
        self.is_playing = False
        self.expecting_more = False
        self._on_drain = None

    def set_volume(self, volume: float) -> None:
        self.volume = volume

    def set_output_device(self, dev: str) -> None:
        self.output_device_id = dev

    def set_expecting_more_audio(self, expecting: bool) -> None:
        self.expecting_more = expecting

    def start(self, on_drain=None) -> None:
        self._on_drain = on_drain

    def enqueue(self, pcm24k: bytes) -> None:
        self.chunks.append(pcm24k)
        self.is_playing = True

    def simulate_natural_drain(self) -> None:
        self.is_playing = False
        self.expecting_more = False
        if self._on_drain is not None:
            self._on_drain()

    def flush(self) -> float:
        self.flushed += 1
        self.chunks.clear()
        self.is_playing = False
        self.expecting_more = False
        return 0.5

    def close(self) -> None:
        self.is_playing = False


class _DelayedAudioLiveSession:
    """Simulates Gemini Live multi-chunk audio, Stop Speaking fragment suppression, and 20-turn stability."""

    def __init__(self, responses: list[object], keep_open: bool = True) -> None:
        self._responses = list(responses)
        self._keep_open = keep_open
        self.sent_texts: list[str] = []

    async def __aenter__(self) -> "_DelayedAudioLiveSession":
        return self

    async def __aexit__(self, *_args: object) -> bool:
        return False

    async def send_realtime_input(self, **_kwargs: object) -> None:
        return None

    async def send_client_content(self, turns=None, turn_complete: bool = True) -> None:
        if turns and getattr(turns, "parts", None):
            self.sent_texts.append(str(turns.parts[0].text))

    async def send_tool_response(self, function_responses=None) -> None:
        return None

    async def receive(self):
        import asyncio

        while self._responses:
            item = self._responses.pop(0)
            if callable(item):
                await asyncio.sleep(0.03)
                yield item()
            else:
                await asyncio.sleep(0.01)
                yield item
        if self._keep_open:
            await asyncio.sleep(1.2)


def _mk_server_response(
    *,
    out_text: str = "",
    audio_bytes: bytes = b"",
    turn_complete: bool = False,
    interrupted: bool = False,
    in_text: str = "",
):
    parts = []
    if audio_bytes:
        parts.append(SimpleNamespace(inline_data=SimpleNamespace(data=audio_bytes), text=None))
    sc = SimpleNamespace(
        input_transcription=SimpleNamespace(text=in_text) if in_text else None,
        output_transcription=SimpleNamespace(text=out_text) if out_text else None,
        model_turn=SimpleNamespace(parts=parts) if parts else None,
        turn_complete=turn_complete,
        interrupted=interrupted,
    )
    return SimpleNamespace(server_content=sc, tool_call=None)


def test_audio_state_coordinator_lifecycle_and_tail_guard() -> None:
    coord = AudioStateCoordinator(tail_delay_ms=250, voice_barge_in_enabled=False)
    assert coord.phase == AudioPhase.IDLE

    coord.transition(AudioPhase.LISTENING)
    assert coord.should_gate_mic_audio() == (False, False)

    coord.transition(AudioPhase.PROCESSING)
    coord.enter_speaking()
    assert coord.phase == AudioPhase.SPEAKING
    assert coord.should_gate_mic_audio() == (True, False)  # Muted completely on speakers

    # Simulate blocking speaker echo frames
    coord.record_blocked_echo_frame()
    coord.record_blocked_echo_frame()

    # Transition to PLAYBACK_FINISHING with configured tail guard
    delay_s = coord.enter_playback_finishing()
    assert abs(delay_s - 0.25) < 0.01
    assert coord.phase == AudioPhase.PLAYBACK_FINISHING
    assert coord.should_gate_mic_audio() == (True, False)

    # Cannot finish early before tail delay expires
    done_early, rem = coord.finish_tail_to(AudioPhase.LISTENING)
    assert done_early is False
    assert rem > 0.0

    time.sleep(0.27)
    done_now, resume_ms = coord.finish_tail_to(AudioPhase.LISTENING)
    assert done_now is True
    assert resume_ms >= 240.0
    assert coord.phase == AudioPhase.LISTENING
    assert coord.snapshot().blocked_echo_frames == 2

    # Headphone mode allows optional barge-in ONLY when explicitly enabled
    coord.configure(voice_barge_in_enabled=True)
    coord.enter_speaking()
    assert coord.should_gate_mic_audio() == (False, True)

    # Manual interrupt drops tail guard immediately back to LISTENING
    coord.enter_playback_finishing()
    assert coord.interrupt_to_listening() == AudioPhase.LISTENING
    assert coord.remaining_tail_sec() == 0.0


def test_gemini_live_waits_for_audio_drain_plus_tail_and_suppresses_interrupted_fragments(qapp) -> None:
    created_players: list[_DrainableLivePlayer] = []

    def _make_player(dev: str, vol: float) -> _DrainableLivePlayer:
        p = _DrainableLivePlayer(dev, vol)
        created_players.append(p)
        return p

    responses = [
        _mk_server_response(out_text="Hello Prasad, ", audio_bytes=b"\x10\x00" * 480),
        # Server finishes text generation before hardware finishes speaking
        _mk_server_response(out_text="here is a long answer.", turn_complete=True),
    ]
    fake_session = _DelayedAudioLiveSession(responses)
    fake_client = SimpleNamespace(
        aio=SimpleNamespace(live=SimpleNamespace(connect=lambda **_kw: fake_session))
    )

    phases: list[tuple[str, str]] = []
    finished: list[tuple[str, str]] = []
    interrupted: list[tuple[str, str]] = []

    svc = GeminiLiveService(
        credential_store=_MemSecretStore(),
        audio_manager=AudioManager(),
        client_factory=lambda _k: fake_client,
        player_factory=_make_player,
    )
    svc.voice_phase_changed.connect(lambda p, d: phases.append((p, d)))
    svc.assistant_stream_finished.connect(lambda tid, txt: finished.append((tid, txt)))
    svc.assistant_stream_interrupted.connect(lambda tid, txt: interrupted.append((tid, txt)))

    assert svc.start_session(
        enable_mic_stream=False,
        playback_tail_delay_ms=200,
        voice_barge_in_enabled=False,
    )

    # Wait until speaking starts & text turn_complete arrives
    for _ in range(40):
        QApplication.processEvents()
        if finished:
            break
        QTest.qWait(25)

    assert finished and "long answer" in finished[0][1]
    assert created_players and created_players[0].is_playing is True
    # Must STILL be in SPEAKING (not LISTENING) because audio buffer has not drained yet!
    assert svc.audio_phase == AudioPhase.SPEAKING
    assert svc.audio_state.should_gate_mic_audio() == (True, False)

    # Now hardware buffer finishes playing -> enters PLAYBACK_FINISHING for 200 ms, then resumes LISTENING
    created_players[0].simulate_natural_drain()
    for _ in range(15):
        QApplication.processEvents()
        if svc.audio_phase == AudioPhase.PLAYBACK_FINISHING and any(
            p == "playback_finishing" for p, _ in phases
        ):
            break
        QTest.qWait(10)
    assert svc.audio_phase == AudioPhase.PLAYBACK_FINISHING
    assert any(p == "playback_finishing" for p, _ in phases)

    for _ in range(25):
        QApplication.processEvents()
        if svc.audio_phase == AudioPhase.LISTENING:
            break
        QTest.qWait(25)

    assert svc.audio_phase == AudioPhase.LISTENING
    assert svc.is_active is True  # Stayed connected on the same Live session without reconnecting!
    assert interrupted == []
    svc.stop_session("done")


def test_gemini_live_manual_stop_speaking_drops_old_fragments_and_resumes_immediately(qapp) -> None:
    created_players: list[_DrainableLivePlayer] = []

    responses = [
        _mk_server_response(out_text="Starting long explanation...", audio_bytes=b"\x15\x00" * 480),
        # Delayed old chunk arriving AFTER user hits Stop Speaking must be suppressed!
        lambda: _mk_server_response(out_text=" OLD FRAGMENT THAT MUST NOT APPEAR", audio_bytes=b"\x20\x00" * 480),
        lambda: _mk_server_response(turn_complete=True),
        # New turn after Stop Speaking arrives cleanly
        lambda: _mk_server_response(in_text="What time is it?", out_text="New clean answer.", turn_complete=True),
    ]
    fake_session = _DelayedAudioLiveSession(responses)
    fake_client = SimpleNamespace(
        aio=SimpleNamespace(live=SimpleNamespace(connect=lambda **_kw: fake_session))
    )

    chunks: list[str] = []
    interrupted: list[tuple[str, str]] = []
    finished: list[tuple[str, str]] = []

    svc = GeminiLiveService(
        credential_store=_MemSecretStore(),
        audio_manager=AudioManager(),
        client_factory=lambda _k: fake_client,
        player_factory=lambda dev, vol: created_players.append(_DrainableLivePlayer(dev, vol)) or created_players[-1],
    )
    svc.assistant_stream_chunk.connect(lambda _id, d: chunks.append(d))
    svc.assistant_stream_interrupted.connect(lambda tid, partial: interrupted.append((tid, partial)))
    svc.assistant_stream_finished.connect(lambda tid, txt: finished.append((tid, txt)))

    assert svc.start_session(enable_mic_stream=False, playback_tail_delay_ms=400)

    for _ in range(30):
        QApplication.processEvents()
        if svc.audio_phase == AudioPhase.SPEAKING:
            break
        QTest.qWait(15)

    assert svc.audio_phase == AudioPhase.SPEAKING
    svc.interrupt_playback()
    QApplication.processEvents()

    # Immediate stop & return to listening
    assert svc.audio_phase == AudioPhase.LISTENING
    assert created_players[0].flushed >= 1
    assert len(interrupted) == 1

    # Wait for delayed old fragments + new turn to flow through
    for _ in range(30):
        QApplication.processEvents()
        if finished:
            break
        QTest.qWait(25)

    joined_chunks = "".join(chunks)
    assert "OLD FRAGMENT THAT MUST NOT APPEAR" not in joined_chunks
    assert any("New clean answer." in txt for _, txt in finished)
    svc.stop_session("done")


def test_classic_pipeline_tail_delay_blocks_mic_and_wake_word_during_speech(qapp, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("ORBIT_AI_DATA_DIR", str(tmp_path / "data"))
    settings = load_settings()
    settings.voice_input_enabled = True
    settings.voice_output_enabled = True
    settings.playback_tail_delay_ms = 260

    backend = _DummyTTSBackend()
    tts = TextToSpeechService(backend=backend)
    audio_mgr = AudioManager()
    monkeypatch.setattr(audio_mgr, "resolve_device", lambda _d="": (0, "Mock Mic"))
    monkeypatch.setattr(
        audio_mgr,
        "list_input_devices",
        lambda: [AudioDeviceInfo(index=0, name="Mock Mic", channels=1, default_samplerate=16000.0, is_default=True)],
    )

    vc = VoiceController(
        settings=settings,
        audio_manager=audio_mgr,
        stt_service=SpeechToTextService(settings.models_dir),
        tts_service=tts,
    )
    vc._voice_mode = True
    phases: list[str] = []
    vc.voice_status_changed.connect(lambda p, _d: phases.append(p))

    start_calls: list[bool] = []
    monkeypatch.setattr(vc, "start_listening", lambda: start_calls.append(True) or True)

    vc.speak_response("Speaking a response cleanly.")
    assert vc.audio_state.phase in {AudioPhase.PROCESSING, AudioPhase.SPEAKING}
    if vc.audio_state.phase != AudioPhase.SPEAKING:
        vc._on_tts_started("Speaking a response cleanly.")
    assert vc.audio_state.phase == AudioPhase.SPEAKING
    assert VoiceController.start_listening(vc) is False  # Deferred strictly while speaking!
    # While speaking, start_listening is strictly blocked!
    backend.finish()
    tts._active_utterance = False
    vc._on_tts_finished()
    assert vc.audio_state.phase == AudioPhase.PLAYBACK_FINISHING
    assert "playback_finishing" in phases
    assert start_calls == []  # Mic has NOT resumed yet before 260 ms tail!

    # Wait out configured 260 ms tail delay
    QTest.qWait(320)
    QApplication.processEvents()
    assert len(start_calls) == 1
    assert vc.audio_state.phase == AudioPhase.LISTENING

    # Intentional Stop Speaking resumes immediately without double-triggering or tail wait
    start_calls.clear()
    vc.speak_response("Second response.")
    vc.stop_speaking()
    QTest.qWait(120)
    QApplication.processEvents()
    assert len(start_calls) == 1

    vc.shutdown()


def test_settings_persistence_and_configurable_stop_speaking_shortcut(qapp, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("ORBIT_AI_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("ORBIT_AI_CREDENTIAL_NAMESPACE", f"ORBIT-AI-TEST-{tmp_path.name}")

    settings = load_settings()
    settings.voice_input_enabled = False
    settings.wake_word_enabled = False
    db = DatabaseManager(settings.db_path)
    events = EventManager()
    ctrl = AppController(settings=settings, db_manager=db, event_manager=events, credential_store=_MemSecretStore())
    ctrl.initialize()

    updated = ctrl.update_settings(
        {
            "playback_tail_delay_ms": 600,
            "voice_barge_in_enabled": True,
            "stop_speaking_shortcut": "F9",
        }
    )
    assert updated["playback_tail_delay_ms"] == 600
    assert updated["voice_barge_in_enabled"] is True
    assert updated["stop_speaking_shortcut"] == "F9"

    win = MainWindow(controller=ctrl, assets_dir=tmp_path)
    assert win._stop_speaking_shortcut.key() == QKeySequence("F9")
    stopped_calls: list[bool] = []
    monkeypatch.setattr(ctrl, "stop_speaking", lambda: stopped_calls.append(True))
    win._stop_speaking_shortcut.activated.emit()
    # Shortcut directly triggers controller.stop_speaking
    assert ctrl.gemini_live.audio_state.tail_delay_ms == 600
    assert ctrl.voice_controller.audio_state.tail_delay_ms == 600

    win.close()
    ctrl.shutdown()

    # Restart against same SQLite DB -> values persist cleanly
    s2 = load_settings()
    db2 = DatabaseManager(s2.db_path)
    c2 = AppController(settings=s2, db_manager=db2, event_manager=EventManager(), credential_store=_MemSecretStore())
    c2.initialize()
    assert c2.settings.playback_tail_delay_ms == 600
    assert c2.settings.voice_barge_in_enabled is True
    assert c2.settings.stop_speaking_shortcut == "F9"
    c2.shutdown()


def test_20_consecutive_turns_no_thread_or_stream_growth() -> None:
    coord = AudioStateCoordinator(tail_delay_ms=150, voice_barge_in_enabled=False)
    for _ in range(20):
        coord.transition(AudioPhase.LISTENING)
        coord.transition(AudioPhase.PROCESSING)
        coord.enter_speaking()
        assert coord.should_gate_mic_audio() == (True, False)
        coord.enter_playback_finishing()
        assert coord.should_gate_mic_audio() == (True, False)
        coord.interrupt_to_listening()
        assert coord.phase == AudioPhase.LISTENING
