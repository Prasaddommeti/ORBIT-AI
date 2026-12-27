"""Automated tests for Phase 5 Gemini Live real-time voice conversation, barge-in, tool execution, and switchability."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

from PySide6.QtWidgets import QApplication

from config.settings import load_settings
from core.app_controller import AppController
from core.event_manager import EventManager
from core.state import AppState
from database.db_manager import DatabaseManager
from services.audio_manager import AudioManager
from services.gemini_live_service import GeminiLiveService, LiveAudioOutputPlayer
from services.security_service import CredentialStoreInterface
from ui.components.settings_page import SettingsPageWidget


class _MemoryCredentialStore(CredentialStoreInterface):
    def __init__(self) -> None:
        self._secrets: dict[str, str] = {}

    def get_secret(self, reference: str) -> str | None:
        return self._secrets.get(reference)

    def set_secret(self, reference: str, value: str) -> None:
        self._secrets[reference] = value

    def delete_secret(self, reference: str) -> None:
        self._secrets.pop(reference, None)


class _ScriptedLivePlayer:
    """In-memory audio player recording 24 kHz PCM chunks and flush (barge-in) calls."""

    def __init__(self, output_device_id: str = "", volume: float = 0.85) -> None:
        self.output_device_id = output_device_id
        self.volume = volume
        self.chunks: list[bytes] = []
        self.flushed_count = 0
        self.started = False
        self.closed = False
        self.is_playing = False
        self._on_drain = None

    def set_volume(self, volume: float) -> None:
        self.volume = volume

    def set_output_device(self, device_id: str) -> None:
        self.output_device_id = device_id

    def start(self, on_drain=None) -> None:
        self.started = True
        self._on_drain = on_drain

    def enqueue(self, pcm24k_bytes: bytes) -> None:
        self.chunks.append(pcm24k_bytes)
        self.is_playing = True

    def flush(self) -> float:
        self.flushed_count += 1
        self.chunks.clear()
        self.is_playing = False
        return 0.4

    def close(self) -> None:
        self.closed = True
        self.is_playing = False


class _ScriptedLiveSession:
    """Async context-managed fake Gemini Live WebSocket session."""

    def __init__(self, responses: list[object]) -> None:
        self._responses = list(responses)
        self.sent_realtime: list[object] = []
        self.sent_texts: list[object] = []
        self.sent_tools: list[object] = []
        self._delivered = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False

    async def send_realtime_input(self, **kwargs) -> None:
        self.sent_realtime.append(kwargs)

    async def send_client_content(self, **kwargs) -> None:
        self.sent_texts.append(kwargs)

    async def send_tool_response(self, **kwargs) -> None:
        self.sent_tools.append(kwargs)

    async def receive(self):
        if not self._delivered:
            self._delivered = True
            for item in self._responses:
                yield item
                await asyncio.sleep(0.01)
            # Emit second turn after tool response or follow-up if more queued
        else:
            await asyncio.sleep(0.05)


def test_live_service_streams_audio_handles_barge_in_and_tool_calls(tmp_path) -> None:
    app = QApplication.instance() or QApplication([])
    store = _MemoryCredentialStore()
    store.set_secret("gemini_api_key", "AIza-fake-test-key-1234567890")
    settings = load_settings(data_dir=tmp_path / "live_data")
    db = DatabaseManager(settings.db_path)
    events = EventManager()

    pcm_chunk_1 = b"\x01\x02" * 480  # 24 kHz mono PCM16 chunk
    pcm_chunk_2 = b"\x03\x04" * 480

    # Script: (1) user transcript + audio + output transcript -> (2) barge-in interrupted -> (3) tool_call
    fake_responses = [
        SimpleNamespace(
            tool_call=None,
            server_content=SimpleNamespace(
                input_transcription=SimpleNamespace(text="Check system info"),
                output_transcription=SimpleNamespace(text="Checking "),
                model_turn=SimpleNamespace(
                    parts=[SimpleNamespace(inline_data=SimpleNamespace(data=pcm_chunk_1, mime_type="audio/pcm;rate=24000"), text=None)]
                ),
                interrupted=False,
                turn_complete=False,
            ),
        ),
        SimpleNamespace(
            tool_call=None,
            server_content=SimpleNamespace(
                input_transcription=None,
                output_transcription=None,
                model_turn=None,
                interrupted=True,
                turn_complete=False,
            ),
        ),
        SimpleNamespace(
            tool_call=SimpleNamespace(
                function_calls=[SimpleNamespace(id="call_1", name="get_system_info", args={})]
            ),
            server_content=None,
        ),
        SimpleNamespace(
            tool_call=None,
            server_content=SimpleNamespace(
                input_transcription=None,
                output_transcription=SimpleNamespace(text="System info ready."),
                model_turn=SimpleNamespace(
                    parts=[SimpleNamespace(inline_data=SimpleNamespace(data=pcm_chunk_2, mime_type="audio/pcm;rate=24000"), text=None)]
                ),
                interrupted=False,
                turn_complete=True,
            ),
        ),
    ]

    session_obj = _ScriptedLiveSession(fake_responses)
    player_holder: list[_ScriptedLivePlayer] = []

    def _client_factory(_key: str):
        return SimpleNamespace(
            aio=SimpleNamespace(
                live=SimpleNamespace(
                    connect=lambda model, config: session_obj
                )
            )
        )

    def _player_factory(out_id: str, vol: float):
        p = _ScriptedLivePlayer(out_id, vol)
        player_holder.append(p)
        return p

    live_svc = GeminiLiveService(
        credential_store=store,
        audio_manager=AudioManager(),
        client_factory=_client_factory,
        player_factory=_player_factory,
    )
    ctrl = AppController(
        settings=settings,
        db_manager=db,
        event_manager=events,
        credential_store=store,
        gemini_live=live_svc,
        approval_handler=lambda _t, _a: True,
    )
    ctrl.initialize()
    try:
        user_msgs: list[dict] = []
        interrupted_msgs: list[tuple[str, str]] = []
        finished_msgs: list[tuple[str, str]] = []
        events.conversation_updated.connect(lambda entry: user_msgs.append(entry) if entry.get("role") == "user" else None)
        events.ai_stream_cancelled.connect(lambda tid, txt: interrupted_msgs.append((tid, txt)))
        events.ai_stream_finished.connect(lambda tid, txt: finished_msgs.append((tid, txt)))

        orig_start = live_svc.start_session

        def _start_no_mic(**kwargs):
            kwargs["enable_mic_stream"] = False
            return orig_start(**kwargs)

        live_svc.start_session = _start_no_mic  # type: ignore[method-assign]
        ctrl.set_voice_mode(True)
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and not finished_msgs:
            app.processEvents()
            time.sleep(0.01)

        assert player_holder and player_holder[0].started is True
        assert player_holder[0].flushed_count >= 1  # Barge-in flushed playback buffer immediately
        assert any("Check system info" in m["content"] for m in user_msgs)
        assert len(interrupted_msgs) == 1
        assert len(finished_msgs) == 1
        assert "System info ready." in finished_msgs[0][1]
        assert len(session_obj.sent_tools) == 1  # get_system_info executed async and sent back

        # Test typed text injection + immediate Stop Speaking interrupt
        assert ctrl.submit_command("Follow up test") is True
        live_svc.interrupt_playback()
        assert player_holder[0].flushed_count >= 2
    finally:
        ctrl.set_voice_mode(False)
        ctrl.shutdown()


def test_voice_engine_switchability_and_settings_persistence(tmp_path) -> None:
    app = QApplication.instance() or QApplication([])
    store = _MemoryCredentialStore()
    settings = load_settings(data_dir=tmp_path / "switch_data")
    db = DatabaseManager(settings.db_path)
    events = EventManager()

    ctrl = AppController(
        settings=settings,
        db_manager=db,
        event_manager=events,
        credential_store=store,
    )
    ctrl.initialize()
    try:
        ctrl.update_settings(
            {
                "voice_engine_mode": "classic_pipeline",
                "gemini_live_model": "gemini-4-live",
                "gemini_live_voice": "Andrew" if "Andrew" in () else "Puck",
            }
        )
        assert ctrl.settings.voice_engine_mode == "classic_pipeline"
        assert ctrl.settings.gemini_live_model == "gemini-4-live"
        assert ctrl.settings.gemini_live_voice == "Puck"

        page = SettingsPageWidget(ctrl.settings.to_public_dict())
        try:
            assert page.voice_engine_combo.currentData() == "classic_pipeline"
            assert page.live_model_combo.currentData() == "gemini-4-live"
            assert page.live_voice_combo.currentData() == "Puck"
        finally:
            page.close()
    finally:
        ctrl.shutdown()


def test_live_audio_player_24k_payload_conversion_and_flush() -> None:
    player = LiveAudioOutputPlayer(volume=0.8)
    player._sample_rate = 24000
    player._channels = 1
    player._dtype = "int16"
    raw = b"\x10\x00" * 480
    player.enqueue(raw)
    assert player.is_playing is True
    assert player.buffered_ms() > 15.0
    ms = player.flush()
    assert ms < 50.0
    assert player.is_playing is False
