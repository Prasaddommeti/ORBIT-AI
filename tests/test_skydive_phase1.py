"""Focused automated tests for ORBIT AI Phase 1 Skydive-Style Desktop Agent Upgrade."""

from __future__ import annotations

import threading
import time
from typing import Any

from PySide6.QtCore import Qt

from config.settings import load_settings
from core.app_controller import AppController
from core.event_manager import EventManager
from database.db_manager import DatabaseManager
from services.ai_provider import AIMessage
from services.desktop_agent_service import (
    AgentDecision,
    AgentPhase,
    DesktopAgentService,
    parse_realtime_voice_command,
)
from services.desktop_automation_service import DesktopAutomationService
from services.gemini_provider import GeminiProvider
from services.memory_manager import MemoryManager
from services.permission_service import ToolPermissionPolicy
from services.quick_actions_service import QuickActionsService
from services.screen_perception_service import (
    ScreenPerceptionService,
    compare_signatures,
    compute_grid_signature,
    encode_jpeg_bytes,
)
from services.tool_registry import ToolExecutionResult, ToolRegistry
from services.user_input_monitor import UserInputMonitor
from ui.components.execution_overlay import ExecutionOverlayBar, FloatingAgentHUD


class _MemCredStore:
    def __init__(self, initial: dict[str, str] | None = None) -> None:
        self._data = dict(initial or {})

    def get_secret(self, name: str) -> str | None:
        return self._data.get(name)

    def set_secret(self, name: str, value: str) -> None:
        self._data[name] = value

    def delete_secret(self, name: str) -> None:
        self._data.pop(name, None)


def _solid_bgra(w: int, h: int, b: int, g: int, r: int) -> bytes:
    pixel = bytes((b, g, r, 255))
    return pixel * (w * h)


def _split_bgra(w: int, h: int, color_a: tuple[int, int, int], color_b: tuple[int, int, int]) -> bytes:
    half_w = w // 2
    row = (bytes((*color_a, 255)) * half_w) + (bytes((*color_b, 255)) * (w - half_w))
    return row * h


def _build_test_registry(tmp_path):
    qa = QuickActionsService(screenshots_dir=tmp_path / "shots")
    db = DatabaseManager(tmp_path / "test.db")
    db.initialize()
    mem = MemoryManager(db)
    policy = ToolPermissionPolicy(trusted_desktop_mode=True)
    da = DesktopAutomationService(qa)
    reg = ToolRegistry(
        quick_actions=qa,
        memory_manager=mem,
        permission_policy=policy,
        desktop_automation=da,
    )
    return db, reg, da


def test_screen_perception_skips_unchanged_and_encodes_changes() -> None:
    w, h = 64, 36
    state = {"img": _solid_bgra(w, h, 20, 30, 40), "win": "Notepad"}
    encode_calls = {"count": 0}

    def fake_encode(raw: bytes, fw: int, fh: int, max_w: int, q: int) -> bytes:
        encode_calls["count"] += 1
        return encode_jpeg_bytes(raw, fw, fh, max_width=max_w, quality=q)

    svc = ScreenPerceptionService(
        active_interval_ms=400,
        idle_interval_ms=1600,
        frame_grabber=lambda: (state["img"], w, h),
        window_title_provider=lambda: state["win"],
        cursor_pos_provider=lambda: (100, 100),
        encoder=fake_encode,
    )

    # First frame always encodes and starts with JPEG SOI bytes
    f1 = svc.capture_frame(reason="init")
    assert f1.changed is True
    assert f1.image_bytes.startswith(b"\xff\xd8")
    assert encode_calls["count"] == 1

    # Unchanged frame skips JPEG encoding and increases adaptive interval
    f2 = svc.capture_frame(reason="poll")
    assert f2.changed is False
    assert f2.image_bytes == b""
    assert encode_calls["count"] == 1
    assert svc.metrics().frames_skipped == 1
    assert svc.metrics().current_interval_ms > 400

    # Significant pixel change triggers encoding and resets adaptive interval
    state["img"] = _split_bgra(w, h, (250, 250, 250), (0, 0, 0))
    f3 = svc.capture_frame(reason="after_click")
    assert f3.changed is True
    assert f3.image_bytes.startswith(b"\xff\xd8")
    assert encode_calls["count"] == 2
    assert svc.metrics().current_interval_ms == 400

    # Active window title change counts as screen change
    state["win"] = "Google Chrome"
    changed, f4 = svc.has_screen_changed_since(f3)
    assert changed is True
    assert f4.active_window == "Google Chrome"


def test_grid_signature_and_compare_detect_delta() -> None:
    w, h = 64, 36
    sig1, h1 = compute_grid_signature(_solid_bgra(w, h, 10, 10, 10), w, h)
    sig2, h2 = compute_grid_signature(_solid_bgra(w, h, 10, 10, 10), w, h)
    avg_same, max_same, ratio_same, ham_same = compare_signatures(sig1, sig2, h1, h2)
    assert avg_same == 0.0 and max_same == 0 and ratio_same == 0.0 and ham_same == 0

    sig3, h3 = compute_grid_signature(_split_bgra(w, h, (240, 240, 240), (10, 10, 10)), w, h)
    avg_diff, max_diff, ratio_diff, _ = compare_signatures(sig1, sig3, h1, h3)
    assert avg_diff > 50.0 and max_diff > 100 and ratio_diff >= 0.45


def test_user_input_monitor_ignores_programmatic_and_catches_user_takeover() -> None:
    cursor = {"pos": (200, 200)}
    key = {"vk": 0}
    takeovers: list[str] = []

    mon = UserInputMonitor(
        on_takeover=takeovers.append,
        mouse_threshold_px=20,
        poll_interval_ms=30,
        cursor_getter=lambda: cursor["pos"],
        key_down_getter=lambda: key["vk"],
    )
    mon.arm()

    # Programmatic mouse move inside suppression window must NOT trigger takeover
    mon.mark_programmatic_input(duration_ms=500.0)
    cursor["pos"] = (600, 500)
    assert mon.check_once() is None
    assert takeovers == []

    # Simulate expiry of suppression window
    mon._suppress_until_mono = 0.0
    cursor["pos"] = (650, 500)
    reason = mon.check_once()
    assert reason is not None and "mouse" in reason.lower()
    assert len(takeovers) == 1
    assert mon.is_armed is False

    # Re-arm and test Escape key takeover
    mon.arm()
    key["vk"] = 0x1B
    reason2 = mon.check_once()
    assert reason2 is not None and "escape" in reason2.lower()
    assert mon.takeover_count == 2


def test_gemini_provider_reuses_client_and_converts_images() -> None:
    created: list[str] = []

    def fake_factory(api_key: str):
        created.append(api_key)
        return {"key": api_key, "id": len(created)}

    store = _MemCredStore({"gemini_api_key": "key-one"})
    prov = GeminiProvider(credential_store=store, client_factory=fake_factory)

    c1 = prov._build_client()
    c2 = prov._build_client()
    assert c1 is c2
    assert len(created) == 1

    # Rotating key rebuilds cached client cleanly
    store.set_secret("gemini_api_key", "key-two")
    c3 = prov._build_client()
    assert c3 is not c1
    assert len(created) == 2

    # Multimodal AIMessage attaches image bytes cleanly
    sys_inst, contents = prov._convert_messages(
        [
            AIMessage(role="system", content="You are an agent."),
            AIMessage(role="user", content="Look at screen", images=((b"\xff\xd8fake", "image/jpeg"),)),
        ]
    )
    assert sys_inst == "You are an agent."
    assert len(contents) == 1
    parts = getattr(contents[0], "parts", [])
    assert len(parts) == 2
    inline = getattr(parts[1], "inline_data", None)
    assert inline is not None and inline.mime_type == "image/jpeg"


def test_desktop_agent_multi_step_verify_recover_and_metrics(tmp_path) -> None:
    db, reg, da = _build_test_registry(tmp_path)
    try:
        w, h = 64, 36
        frame_state = {"img": _solid_bgra(w, h, 20, 20, 20), "win": "Desktop"}
        exec_calls = {"count": 0}

        def custom_exec(tool_name: str, _args: dict[str, Any]):
            exec_calls["count"] += 1
            if exec_calls["count"] == 1:
                # First call succeeds tool-wise but screen does NOT change -> triggers recovery!
                return ToolExecutionResult(True, tool_name, "First attempt", details={"action_status": "UNVERIFIED"})
            frame_state["img"] = _split_bgra(w, h, (255, 255, 255), (0, 0, 120))
            frame_state["win"] = "Google Chrome"
            return ToolExecutionResult(True, tool_name, "Opened Chrome", details={"action_status": "SUCCESS_VERIFIED"})

        reg.execute_tool = custom_exec  # type: ignore[method-assign]

        perception = ScreenPerceptionService(
            frame_grabber=lambda: (frame_state["img"], w, h),
            window_title_provider=lambda: frame_state["win"],
            cursor_pos_provider=lambda: (50, 50),
            encoder=lambda _r, _w, _h, _mw, _q: b"\xff\xd8\xff\xe0stub",
        )

        planner_calls: list[dict[str, Any]] = []

        def fake_planner(ctx: dict[str, Any]) -> AgentDecision:
            planner_calls.append(ctx)
            if len(planner_calls) == 1:
                return AgentDecision(
                    status="act",
                    plan_steps=("Open Chrome", "Verify window"),
                    step_label="Open Chrome",
                    tool_name="open_chrome",
                    arguments={},
                )
            if len(planner_calls) == 2:
                assert "did not verify" in ctx["recovery_note"].lower() or ctx["history"][-1]["verified"] is False
                return AgentDecision(
                    status="act",
                    step_label="Retry launch",
                    tool_name="open_chrome",
                    arguments={},
                )
            return AgentDecision(status="done", summary="Chrome is open and verified.")

        finished = threading.Event()
        final_info: dict[str, str] = {}
        agent = DesktopAgentService(
            tool_registry=reg,
            desktop_automation=da,
            perception=perception,
            input_monitor=UserInputMonitor(cursor_getter=lambda: (0, 0), key_down_getter=lambda: 0),
            planner_fn=fake_planner,
            verify_wait_sec=0.05,
        )
        agent.task_finished.connect(
            lambda _tid, phase, summary: (final_info.update(phase=phase, summary=summary), finished.set()),
            Qt.ConnectionType.DirectConnection,
        )

        # Replace open_chrome with a tool call that needs no confirm under trusted mode
        assert agent.start_goal("Open Chrome and verify it opened") is True
        assert finished.wait(timeout=5.0)
        assert final_info["phase"] == AgentPhase.COMPLETED.value
        snap = agent.snapshot()
        assert snap["api_calls"] == 3
        assert snap["last_observe_ms"] >= 0.0
        assert snap["last_think_ms"] >= 0.0
        assert snap["last_execute_ms"] >= 0.0
        assert exec_calls["count"] == 2
        agent.shutdown()
    finally:
        pass


def test_desktop_agent_enforces_confirmation_for_restricted_actions(tmp_path) -> None:
    db, reg, da = _build_test_registry(tmp_path)
    try:
        executed: list[str] = []
        reg.execute_tool = lambda name, _args: (executed.append(name), ToolExecutionResult(True, name, "ok"))[1]  # type: ignore[method-assign]

        approval_calls: list[str] = []
        perception = ScreenPerceptionService(
            frame_grabber=lambda: (_solid_bgra(32, 18, 10, 10, 10), 32, 18),
            window_title_provider=lambda: "Gmail",
            cursor_pos_provider=lambda: (0, 0),
            encoder=lambda _r, _w, _h, _mw, _q: b"\xff\xd8stub",
        )

        def fake_planner(_ctx: dict[str, Any]) -> AgentDecision:
            return AgentDecision(
                status="act",
                step_label="Send email to Alice",
                tool_name="send_email",
                arguments={"recipient": "alice@example.com", "subject": "Hi", "body": "Hello"},
            )

        finished = threading.Event()
        final_phase = {"v": ""}
        agent = DesktopAgentService(
            tool_registry=reg,
            desktop_automation=da,
            perception=perception,
            input_monitor=UserInputMonitor(cursor_getter=lambda: (0, 0), key_down_getter=lambda: 0),
            planner_fn=fake_planner,
            approval_handler=lambda name, _args: (approval_calls.append(name), False)[1],
            verify_wait_sec=0.05,
        )
        agent.task_finished.connect(
            lambda _tid, phase, _sum: (final_phase.update(v=phase), finished.set()),
            Qt.ConnectionType.DirectConnection,
        )
        assert agent.start_goal("Send email to Alice") is True
        assert finished.wait(timeout=5.0)
        assert approval_calls == ["send_email"]
        assert executed == []  # MUST NOT execute when user declines!
        assert final_phase["v"] == AgentPhase.CANCELLED.value
        agent.shutdown()
    finally:
        pass


def test_desktop_agent_pause_redirect_and_voice_commands() -> None:
    assert parse_realtime_voice_command("stop") == ("stop", "stop")
    assert parse_realtime_voice_command("ORBIT pause") == ("pause", "ORBIT pause")
    assert parse_realtime_voice_command("instead open notepad") == ("redirect", "open notepad")
    assert parse_realtime_voice_command("open chrome") == ("", "")


def test_execution_overlay_and_floating_hud_ui(qapp) -> None:
    bar = ExecutionOverlayBar()
    hud = FloatingAgentHUD()
    assert bar.isVisible() is False
    assert bool(hud.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)) is True
    assert bool(hud.windowFlags() & Qt.WindowType.WindowStaysOnTopHint) is True

    bar.apply_snapshot(
        {
            "phase": "executing",
            "goal": "Draft status email",
            "active_step_index": 1,
            "total_steps": 4,
            "active_step_label": "Click Compose",
            "status_detail": "Moving cursor",
            "last_observe_ms": 14.2,
            "last_think_ms": 380.5,
            "last_execute_ms": 92.0,
            "last_verify_ms": 0.0,
            "skipped_frames": 3,
        }
    )
    assert bar.isHidden() is False
    assert bar.phase_badge.text() == "EXECUTING"
    assert "Step 2/4" in bar.task_label.text()
    assert "obs 14ms" in bar.latency_label.text()
    assert "skip 3" in bar.latency_label.text()
    assert bar.stop_btn.isHidden() is False
    assert bar.take_control_btn.isHidden() is False

    stops: list[bool] = []
    redirects: list[str] = []
    bar.stop_requested.connect(lambda: stops.append(True))
    bar.redirect_requested.connect(redirects.append)
    bar.stop_btn.click()
    assert stops == [True]
    bar.redirect_input.setText("Open calculator instead")
    bar._submit_redirect()
    assert redirects == ["Open calculator instead"]

    bar.apply_snapshot({"phase": "paused_user_input", "goal": "Draft status email"})
    assert bar.phase_badge.text() == "USER CONTROL"
    assert bar.resume_btn.isHidden() is False

    hud.apply_snapshot({"phase": "verifying", "goal": "Draft status email", "active_step_label": "Checking screen"})
    assert hud.phase_badge.text() == "VERIFYING"
    hud.close()
    bar.close()


def test_app_controller_realtime_voice_stop_during_active_agent(tmp_path, qapp) -> None:
    settings = load_settings(data_dir=tmp_path)
    db = DatabaseManager(settings.db_path)
    db.initialize()
    events = EventManager()
    ctrl = AppController(settings=settings, db_manager=db, event_manager=events)
    ctrl.initialize()
    try:
        # Inject a long-running fake planner waiting on stop
        stop_seen = threading.Event()

        def waiting_planner(_ctx: dict[str, Any]) -> AgentDecision:
            time.sleep(0.1)
            stop_seen.set()
            return AgentDecision(status="ask_user", summary="Waiting")

        ctrl.desktop_agent._planner_fn = waiting_planner
        ctrl.desktop_agent.perception._frame_grabber = lambda: (_solid_bgra(16, 16, 0, 0, 0), 16, 16)
        ctrl.desktop_agent.perception._encoder = lambda _r, _w, _h, _mw, _q: b"\xff\xd8stub"
        ctrl.desktop_agent.input_monitor._cursor_getter = lambda: (0, 0)
        ctrl.desktop_agent.input_monitor._key_down_getter = lambda: 0

        assert ctrl.run_desktop_goal("Wait for user") is True
        assert ctrl.desktop_agent.is_active is True

        # Voice "stop" must interrupt immediately even while agent is active!
        assert ctrl.submit_command("stop", source="voice") is True
        assert ctrl.desktop_agent.phase == AgentPhase.CANCELLED
        assert ctrl.desktop_agent.is_active is False
        # Wait briefly and verify agent stayed stopped (never transitioned back to active)
        time.sleep(0.15)
        assert ctrl.desktop_agent.phase == AgentPhase.CANCELLED
    finally:
        ctrl.shutdown()
