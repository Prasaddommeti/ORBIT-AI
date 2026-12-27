"""Focused automated tests for ORBIT AI Phase 2: Advanced Visual Computer Control."""

from __future__ import annotations

import threading
import time
from typing import Any

from PySide6.QtCore import Qt

from database.db_manager import DatabaseManager
from services.desktop_agent_service import (
    AgentDecision,
    AgentPhase,
    DesktopAgentService,
)
from services.desktop_automation_service import DesktopAutomationService
from services.memory_manager import MemoryManager
from services.permission_service import ToolPermissionPolicy
from services.quick_actions_service import QuickActionsService
from services.screen_perception_service import ScreenPerceptionService
from services.tool_registry import ToolRegistry
from services.user_input_monitor import UserInputMonitor
from services.visual_grounding_service import (
    BoundingBox,
    VisualElement,
    VisualGroundingService,
    assign_mark_ids,
    deduplicate_elements,
    format_elements_legend,
    match_elements_across_frames,
    render_set_of_mark_image,
)
from services.visual_mouse_service import VisualMouseService


def _solid_bgra(w: int, h: int, b: int, g: int, r: int) -> bytes:
    return bytes((b, g, r, 255)) * (w * h)


class _StubMouseDriver:
    def __init__(self, on_action=None) -> None:
        self.events: list[tuple[str, Any]] = []
        self._on_action = on_action

    def _is_point_on_screen(self, x: int, y: int) -> bool:
        return 0 <= x < 1920 and 0 <= y < 1080

    def move_mouse_smooth(self, x: int, y: int, duration_sec: float = 0.2, cancel_event=None) -> bool:
        if cancel_event is not None and cancel_event.is_set():
            return False
        self.events.append(("move", (x, y)))
        return True

    def mouse_click(self, x: int, y: int, button: str = "left", double_click: bool = False, move_duration: float = 0.18, cancel_event=None) -> bool:
        if cancel_event is not None and cancel_event.is_set():
            return False
        self.events.append(("click", (x, y, button, double_click)))
        if self._on_action:
            self._on_action("click", x, y)
        return True

    def drag_and_drop(self, sx: int, sy: int, ex: int, ey: int, duration_sec: float = 0.35, cancel_event=None) -> bool:
        if cancel_event is not None and cancel_event.is_set():
            return False
        self.events.append(("drag", (sx, sy, ex, ey)))
        if self._on_action:
            self._on_action("drag", ex, ey)
        return True

    def send_shortcut(self, shortcut: str) -> None:
        self.events.append(("shortcut", shortcut))

    def send_unicode_text(self, text: str) -> None:
        self.events.append(("type", text))
        if self._on_action:
            self._on_action("type", 0, 0)


class _StubDA:
    def __init__(self, driver: _StubMouseDriver, on_scroll=None) -> None:
        self._driver = driver
        self._cancel_event = threading.Event()
        self._on_scroll = on_scroll

    def cancel(self) -> None:
        self._cancel_event.set()

    def reset_cancel(self) -> None:
        self._cancel_event.clear()

    def interact(self, window_title: str = "", action: str = "", direction: str = "down", amount: int = 3):
        self._driver.events.append(("scroll", (direction, amount)))
        if self._on_scroll:
            self._on_scroll()
        return type("Res", (), {"success": True, "message": f"Scrolled {direction} x{amount}"})()


def test_bounding_box_accuracy_and_coordinate_transforms() -> None:
    box = BoundingBox(100, 200, 300, 260)
    assert box.width == 200
    assert box.height == 60
    assert box.center == (200, 230)
    assert box.contains(200, 230) is True
    assert box.contains(50, 50) is False
    assert box.iou(BoundingBox(100, 200, 300, 260)) == 1.0
    assert box.iou(BoundingBox(500, 500, 600, 600)) == 0.0

    # Round-trip 1920x1080 screen <-> 1280x720 downscaled StretchBlt image
    img_b = box.to_image_box(1920, 1080, 1280, 720)
    scr_b = img_b.to_screen_box(1280, 720, 1920, 1080)
    assert abs(scr_b.left - box.left) <= 2
    assert abs(scr_b.top - box.top) <= 2
    assert abs(scr_b.right - box.right) <= 2
    assert abs(scr_b.bottom - box.bottom) <= 2


def test_visual_detection_hybrid_fusion_dedup_and_set_of_mark(qapp) -> None:
    w, h = 320, 180
    raw = _solid_bgra(w, h, 18, 24, 38)
    perception = ScreenPerceptionService(
        frame_grabber=lambda: (raw, w, h),
        window_title_provider=lambda: "Google Chrome",
        cursor_pos_provider=lambda: (10, 10),
        encoder=lambda _r, _w, _h, _mw, _q: b"\xff\xd8stub",
    )

    def fake_uia(**_kw):
        return [
            {"control_type": "Button", "name": "", "box": BoundingBox(40, 20, 140, 56), "interactive": True, "enabled": True},
            {"control_type": "TextField", "name": "Search", "box": BoundingBox(160, 20, 300, 56), "interactive": True, "enabled": True},
        ]

    def fake_ocr(_raw: bytes, _fw: int, _fh: int):
        return [
            # Overlaps unnamed UIA button -> enriches it into hybrid "Send" button (consequential!)
            {"text": "Send", "left": 42, "top": 22, "right": 138, "bottom": 54},
            # Distinct OCR text label -> becomes its own Set-of-Mark ID
            {"text": "Inbox", "left": 20, "top": 100, "right": 90, "bottom": 124},
        ]

    vg = VisualGroundingService(
        perception=perception,
        uia_detector=fake_uia,
        ocr_provider=fake_ocr,
        display_info_provider=lambda: {"width": w, "height": h, "scale": 1.25},
    )

    snap = vg.ground_frame(use_ocr=True, render_annotated=True)
    assert snap.ocr_used is True
    assert len(snap.elements) == 3
    assert [e.element_id for e in snap.elements] == [1, 2, 3]
    assert snap.annotated_jpeg_bytes.startswith(b"\xff\xd8")

    send_el = vg.find_element_by_text(snap, "Send")
    assert send_el is not None
    assert send_el.source == "hybrid"
    assert send_el.is_consequential is True

    legend = format_elements_legend(snap.elements)
    assert "[CONFIRM]" in legend
    assert "Inbox" in legend


def test_element_tracking_across_frames() -> None:
    prev = assign_mark_ids(
        [
            VisualElement(0, "uia", "Button", "Compose", BoundingBox(20, 100, 120, 140), 0.95, 1, 1.0, "Chrome"),
            VisualElement(0, "uia", "TextField", "Search", BoundingBox(200, 20, 500, 56), 0.95, 1, 1.0, "Chrome"),
        ]
    )
    curr = assign_mark_ids(
        [
            VisualElement(0, "uia", "Button", "Compose", BoundingBox(25, 112, 125, 152), 0.95, 2, 2.0, "Chrome"),
            VisualElement(0, "uia", "TextField", "Search", BoundingBox(200, 20, 500, 56), 0.95, 2, 2.0, "Chrome"),
        ]
    )
    matches = match_elements_across_frames(prev, curr)
    assert len(matches) == 2
    assert all(score >= 0.7 for _p, _c, score in matches)


def test_stale_target_rejection_on_window_age_and_region_change() -> None:
    state = {"raw": _solid_bgra(200, 120, 30, 30, 30), "win": "Notepad"}
    perception = ScreenPerceptionService(
        frame_grabber=lambda: (state["raw"], 200, 120),
        region_grabber=lambda _reg: (state["raw"], 200, 120),
        window_title_provider=lambda: state["win"],
        cursor_pos_provider=lambda: (0, 0),
    )
    vg = VisualGroundingService(
        perception=perception,
        max_element_age_sec=2.0,
        region_diff_threshold=15.0,
        uia_detector=lambda **_kw: [{"control_type": "Button", "name": "OK", "box": BoundingBox(20, 20, 100, 60), "interactive": True}],
        display_info_provider=lambda: {"width": 200, "height": 120, "scale": 1.0},
    )
    snap = vg.ground_frame(render_annotated=False)
    el = snap.elements[0]
    assert vg.validate_element_freshness(el, snapshot=snap)[0] is True

    # 1. Expired timestamp
    ok_age, msg_age = vg.validate_element_freshness(el, snapshot=snap, now_mono=el.frame_timestamp + 5.0)
    assert ok_age is False and "expired" in msg_age.lower()

    # 2. Active window changed
    state["win"] = "Calculator"
    ok_win, msg_win = vg.validate_element_freshness(el, snapshot=snap)
    assert ok_win is False and "window changed" in msg_win.lower()

    # 3. Local region pixels changed dramatically
    state["win"] = "Notepad"
    state["raw"] = _solid_bgra(200, 120, 240, 240, 240)
    ok_reg, msg_reg = vg.validate_element_freshness(el, snapshot=snap)
    assert ok_reg is False and "region changed" in msg_reg.lower()


def test_visual_mouse_actions_verify_change_and_reject_stale() -> None:
    state = {"raw": _solid_bgra(200, 120, 20, 20, 20), "win": "Notepad"}

    def flip_screen(*_args):
        state["raw"] = _solid_bgra(200, 120, 230, 230, 230)

    drv = _StubMouseDriver(on_action=flip_screen)
    da = _StubDA(drv, on_scroll=flip_screen)
    perception = ScreenPerceptionService(
        frame_grabber=lambda: (state["raw"], 200, 120),
        region_grabber=lambda _reg: (state["raw"], 200, 120),
        window_title_provider=lambda: state["win"],
        cursor_pos_provider=lambda: (0, 0),
    )
    vg = VisualGroundingService(
        perception=perception,
        uia_detector=lambda **_kw: [
            {"control_type": "Button", "name": "File", "box": BoundingBox(10, 10, 70, 40), "interactive": True},
            {"control_type": "TextField", "name": "Editor", "box": BoundingBox(20, 50, 180, 100), "interactive": True},
        ],
        display_info_provider=lambda: {"width": 200, "height": 120, "scale": 1.0},
    )
    vm = VisualMouseService(
        desktop_automation=da,  # type: ignore[arg-type]
        perception=perception,
        grounding=vg,
        verify_wait_sec=0.02,
    )

    snap = vg.ground_frame(render_annotated=False)
    r_click = vm.click_mark(snap, 1)
    assert r_click.success is True and r_click.status == "SUCCESS_VERIFIED"
    assert r_click.verified_change is True

    # Now screen changed -> old snapshot mark MUST be rejected as STALE_TARGET!
    r_stale = vm.click_mark(snap, 1)
    assert r_stale.success is False and r_stale.status == "STALE_TARGET"

    # Fresh snapshot allows double-click, right-click, drag, scroll, and select+type
    state["raw"] = _solid_bgra(200, 120, 20, 20, 20)
    snap2 = vg.ground_frame(render_annotated=False)
    r_type = vm.select_and_type_mark(snap2, 2, "Hello ORBIT")
    assert r_type.success is True and r_type.verified_change is True
    assert any(ev[0] == "type" and ev[1] == "Hello ORBIT" for ev in drv.events)

    state["raw"] = _solid_bgra(200, 120, 20, 20, 20)
    snap3 = vg.ground_frame(render_annotated=False)
    r_drag = vm.drag_between_marks(snap3, 1, 2)
    assert r_drag.success is True and r_drag.verified_change is True

    state["raw"] = _solid_bgra(200, 120, 20, 20, 20)
    r_scroll = vm.scroll("down", 3, x=100, y=60)
    assert r_scroll.success is True and r_scroll.verified_change is True

    r_oob = vm.click_at(5000, 5000)
    assert r_oob.success is False and r_oob.status == "OUT_OF_BOUNDS"


def test_agent_visual_grounding_safety_and_stale_recovery(tmp_path, qapp) -> None:
    qa = QuickActionsService(screenshots_dir=tmp_path / "shots")
    db = DatabaseManager(tmp_path / "phase2.db")
    db.initialize()
    reg = ToolRegistry(qa, MemoryManager(db), ToolPermissionPolicy(trusted_desktop_mode=True), DesktopAutomationService(qa))

    state = {"raw": _solid_bgra(200, 120, 25, 25, 25), "win": "Gmail"}
    drv = _StubMouseDriver(on_action=lambda *_a: state.__setitem__("raw", _solid_bgra(200, 120, 235, 235, 235)))
    da = _StubDA(drv)
    perception = ScreenPerceptionService(
        frame_grabber=lambda: (state["raw"], 200, 120),
        region_grabber=lambda _reg: (state["raw"], 200, 120),
        window_title_provider=lambda: state["win"],
        cursor_pos_provider=lambda: (0, 0),
        encoder=lambda _r, _w, _h, _mw, _q: b"\xff\xd8stub",
    )
    vg = VisualGroundingService(
        perception=perception,
        uia_detector=lambda **_kw: [
            {"control_type": "Button", "name": "Send", "box": BoundingBox(30, 30, 110, 65), "interactive": True},
        ],
        display_info_provider=lambda: {"width": 200, "height": 120, "scale": 1.0},
    )
    vm = VisualMouseService(
        desktop_automation=da,  # type: ignore[arg-type]
        perception=perception,
        grounding=vg,
        verify_wait_sec=0.02,
    )

    approvals: list[str] = []
    phases: list[str] = []
    finished = threading.Event()
    final: dict[str, str] = {}

    agent = DesktopAgentService(
        tool_registry=reg,
        desktop_automation=da,  # type: ignore[arg-type]
        perception=perception,
        input_monitor=UserInputMonitor(cursor_getter=lambda: (0, 0), key_down_getter=lambda: 0),
        visual_grounding=vg,
        visual_mouse=vm,
        enable_visual_grounding=True,
        planner_fn=lambda ctx: AgentDecision(
            status="act",
            step_label="Click Send button",
            tool_name="visual_click",
            arguments={"element_id": 1},
        ),
        approval_handler=lambda name, _args: (approvals.append(name), False)[1],
        verify_wait_sec=0.02,
    )
    agent.state_updated.connect(lambda s: phases.append(s["phase"]), Qt.ConnectionType.DirectConnection)
    agent.task_finished.connect(
        lambda _tid, p, s: (final.update(phase=p, summary=s), finished.set()),
        Qt.ConnectionType.DirectConnection,
    )

    assert agent.start_goal("Send the draft") is True
    assert finished.wait(timeout=5.0)
    assert "detecting" in phases
    assert "grounding" in phases
    assert "waiting_approval" in phases
    assert approvals == ["visual_click"]
    assert drv.events == []  # Declined consequential visual click MUST NOT execute!
    assert final["phase"] == AgentPhase.CANCELLED.value
    agent.shutdown()


def test_agent_visual_stale_target_triggers_reground_recovery(tmp_path, qapp) -> None:
    qa = QuickActionsService(screenshots_dir=tmp_path / "shots")
    db = DatabaseManager(tmp_path / "phase2_rec.db")
    db.initialize()
    reg = ToolRegistry(qa, MemoryManager(db), ToolPermissionPolicy(trusted_desktop_mode=True), DesktopAutomationService(qa))

    state = {"raw": _solid_bgra(200, 120, 235, 235, 235), "win": "Notepad"}
    calls = {"plan": 0}
    drv = _StubMouseDriver(on_action=lambda *_a: state.__setitem__("raw", _solid_bgra(200, 120, 235, 235, 235)))
    da = _StubDA(drv)
    perception = ScreenPerceptionService(
        frame_grabber=lambda: (state["raw"], 200, 120),
        region_grabber=lambda _reg: (state["raw"], 200, 120),
        window_title_provider=lambda: state["win"],
        cursor_pos_provider=lambda: (0, 0),
        encoder=lambda _r, _w, _h, _mw, _q: b"\xff\xd8stub",
    )
    vg = VisualGroundingService(
        perception=perception,
        uia_detector=lambda **_kw: [
            {"control_type": "Button", "name": "Format", "box": BoundingBox(30, 30, 110, 65), "interactive": True},
        ],
        display_info_provider=lambda: {"width": 200, "height": 120, "scale": 1.0},
    )
    vm = VisualMouseService(
        desktop_automation=da,  # type: ignore[arg-type]
        perception=perception,
        grounding=vg,
        verify_wait_sec=0.02,
    )

    def planner(ctx: dict[str, Any]) -> AgentDecision:
        calls["plan"] += 1
        if calls["plan"] == 1:
            # Mutate pixels right after grounding so click detects STALE_TARGET!
            state["raw"] = _solid_bgra(200, 120, 25, 25, 25)
            return AgentDecision(status="act", step_label="Click Format", tool_name="visual_click", arguments={"element_id": 1})
        if calls["plan"] == 2:
            assert "stale_target" in ctx["recovery_note"].lower()
            assert drv.events == []  # First stale click was blocked before executing
            return AgentDecision(status="act", step_label="Click Format (fresh)", tool_name="visual_click", arguments={"element_id": 1})
        return AgentDecision(status="done", summary="Clicked Format cleanly after re-grounding.")

    finished = threading.Event()
    final: dict[str, str] = {}
    agent = DesktopAgentService(
        tool_registry=reg,
        desktop_automation=da,  # type: ignore[arg-type]
        perception=perception,
        input_monitor=UserInputMonitor(cursor_getter=lambda: (0, 0), key_down_getter=lambda: 0),
        visual_grounding=vg,
        visual_mouse=vm,
        enable_visual_grounding=True,
        planner_fn=planner,
        verify_wait_sec=0.02,
    )
    agent.task_finished.connect(
        lambda _tid, p, s: (final.update(phase=p, summary=s), finished.set()),
        Qt.ConnectionType.DirectConnection,
    )
    assert agent.start_goal("Open Format menu") is True
    assert finished.wait(timeout=5.0)
    assert calls["plan"] == 3
    assert final["phase"] == AgentPhase.COMPLETED.value
    assert len(drv.events) == 1  # Stale attempt was blocked; only fresh retry clicked!
    agent.shutdown()
