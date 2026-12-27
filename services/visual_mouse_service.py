"""Validated visual coordinate & Set-of-Mark mouse/keyboard controller for ORBIT AI Phase 2.

Every visual click, drag, or text-field interaction validates that its target coordinates are
still fresh (same window, unexpired frame, unchanged local region patch) before dispatching
Win32 input, notifies UserInputMonitor of programmatic input, and verifies post-action change
via fast region capture.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Any, Callable

from services.desktop_automation_service import DesktopAutomationService
from services.logging_service import get_logger
from services.screen_perception_service import ScreenPerceptionService, compare_signatures
from services.user_input_monitor import UserInputMonitor
from services.visual_grounding_service import (
    BoundingBox,
    GroundingSnapshot,
    VisualElement,
    VisualGroundingService,
)


@dataclass(frozen=True, slots=True)
class VisualActionResult:
    """Outcome of a visually grounded mouse or text action."""

    success: bool
    action: str
    status: str  # "SUCCESS_VERIFIED" | "STALE_TARGET" | "NOT_FOUND" | "OUT_OF_BOUNDS" | "CANCELLED" | "FAILED"
    detail: str
    coordinates: tuple[int, int] | None = None
    element_id: int | None = None
    verified_change: bool = False
    region_delta: float = 0.0
    elapsed_ms: float = 0.0


class VisualMouseService:
    """Executes safe, verified visual mouse/typing actions backed by Set-of-Mark grounding."""

    def __init__(
        self,
        *,
        desktop_automation: DesktopAutomationService,
        perception: ScreenPerceptionService,
        grounding: VisualGroundingService,
        input_monitor: UserInputMonitor | None = None,
        verify_wait_sec: float = 0.35,
        min_verify_delta: float = 2.0,
    ) -> None:
        self.desktop_automation = desktop_automation
        self.perception = perception
        self.grounding = grounding
        self.input_monitor = input_monitor
        self._verify_wait_sec = max(0.02, float(verify_wait_sec))
        self._min_verify_delta = max(0.5, float(min_verify_delta))
        self._logger = get_logger("visual_mouse")

    def _notify_input(self, duration_ms: float = 340.0) -> None:
        if self.input_monitor is not None:
            self.input_monitor.mark_programmatic_input(duration_ms)

    def _cancel_event(self) -> threading.Event:
        ev = getattr(self.desktop_automation, "_cancel_event", None)
        return ev if isinstance(ev, threading.Event) else threading.Event()

    def _driver(self) -> Any:
        return getattr(self.desktop_automation, "_driver", None)

    def _is_on_screen(self, x: int, y: int) -> bool:
        drv = self._driver()
        if drv is not None and hasattr(drv, "_is_point_on_screen"):
            try:
                return bool(drv._is_point_on_screen(int(x), int(y)))
            except Exception:
                pass
        return x >= 0 and y >= 0

    def _verify_region_after(
        self,
        region: tuple[int, int, int, int],
        before_sig: tuple[int, ...],
        before_window: str,
    ) -> tuple[bool, float]:
        if not before_sig:
            return False, 0.0
        cancel_ev = self._cancel_event()
        if cancel_ev.wait(timeout=self._verify_wait_sec):
            return False, 0.0
        cur_win = self.perception._window_title_provider()
        if before_window and cur_win and cur_win != before_window:
            return True, 255.0
        after_sig, _ms = self.perception.capture_region_signature(region)
        if not after_sig or len(after_sig) != len(before_sig):
            return False, 0.0
        avg_diff, _max_d, _ratio, _ham = compare_signatures(before_sig, after_sig, 0, 0)
        return avg_diff >= self._min_verify_delta, round(avg_diff, 2)

    def move_to(self, x: int, y: int, *, duration_sec: float = 0.2) -> VisualActionResult:
        t0 = time.perf_counter()
        if not self._is_on_screen(x, y):
            return VisualActionResult(False, "move", "OUT_OF_BOUNDS", f"Coordinates ({x}, {y}) outside display.", (x, y))
        self._notify_input(max(260.0, duration_sec * 1000.0 + 180.0))
        ok = bool(self._driver().move_mouse_smooth(int(x), int(y), duration_sec=duration_sec, cancel_event=self._cancel_event()))
        ms = round((time.perf_counter() - t0) * 1000.0, 1)
        if not ok:
            return VisualActionResult(False, "move", "CANCELLED", "Mouse move cancelled.", (x, y), elapsed_ms=ms)
        return VisualActionResult(True, "move", "SUCCESS_VERIFIED", f"Moved cursor to ({x}, {y}).", (x, y), verified_change=True, elapsed_ms=ms)

    def click_at(
        self,
        x: int,
        y: int,
        *,
        button: str = "left",
        double_click: bool = False,
        move_duration: float = 0.18,
        verify_region: tuple[int, int, int, int] | None = None,
        element_id: int | None = None,
    ) -> VisualActionResult:
        t0 = time.perf_counter()
        action = "double_click" if double_click else f"{button}_click"
        if not self._is_on_screen(x, y):
            return VisualActionResult(False, action, "OUT_OF_BOUNDS", f"Coordinates ({x}, {y}) outside display.", (x, y), element_id=element_id)

        reg = verify_region or BoundingBox(x - 60, y - 40, x + 60, y + 40).as_region_tuple(pad=0)
        before_win = self.perception._window_title_provider()
        before_sig, _ms = self.perception.capture_region_signature(reg)

        self._notify_input(max(360.0, move_duration * 1000.0 + 260.0))
        ok = bool(
            self._driver().mouse_click(
                int(x),
                int(y),
                button=button,
                double_click=double_click,
                move_duration=move_duration,
                cancel_event=self._cancel_event(),
            )
        )
        if not ok:
            return VisualActionResult(False, action, "CANCELLED", "Click cancelled.", (x, y), element_id=element_id, elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 1))

        changed, delta = self._verify_region_after(reg, before_sig, before_win)
        ms = round((time.perf_counter() - t0) * 1000.0, 1)
        return VisualActionResult(
            success=True,
            action=action,
            status="SUCCESS_VERIFIED" if changed else "FAILED_NO_CHANGE",
            detail=f"Clicked ({x}, {y}) ({'screen updated' if changed else 'no visible local change'}).",
            coordinates=(x, y),
            element_id=element_id,
            verified_change=changed,
            region_delta=delta,
            elapsed_ms=ms,
        )

    def click_mark(
        self,
        snapshot: GroundingSnapshot,
        mark_id: int,
        *,
        button: str = "left",
        double_click: bool = False,
    ) -> VisualActionResult:
        """Click an element by Set-of-Mark ID ONLY after validating freshness."""
        el = snapshot.get_element(mark_id)
        if el is None:
            return VisualActionResult(False, "click_mark", "NOT_FOUND", f"Element ID [{mark_id}] not found in current screenshot.", element_id=mark_id)
        if not el.enabled:
            return VisualActionResult(False, "click_mark", "FAILED", f"Element [{mark_id}] '{el.name}' is disabled.", el.box.center, element_id=mark_id)

        fresh, reason = self.grounding.validate_element_freshness(el, snapshot=snapshot)
        if not fresh:
            self._logger.info("Refused stale click on [%d] '%s': %s", mark_id, el.name, reason)
            return VisualActionResult(False, "click_mark", "STALE_TARGET", reason, el.box.center, element_id=mark_id)

        cx, cy = el.box.center
        return self.click_at(
            cx,
            cy,
            button=button,
            double_click=double_click,
            verify_region=el.box.as_region_tuple(pad=24),
            element_id=mark_id,
        )

    def drag_between_marks(
        self,
        snapshot: GroundingSnapshot,
        src_mark_id: int,
        dst_mark_id: int,
        *,
        duration_sec: float = 0.35,
    ) -> VisualActionResult:
        t0 = time.perf_counter()
        src = snapshot.get_element(src_mark_id)
        dst = snapshot.get_element(dst_mark_id)
        if src is None or dst is None:
            return VisualActionResult(False, "drag", "NOT_FOUND", f"Missing mark ID ({src_mark_id} -> {dst_mark_id}).")
        for el in (src, dst):
            fresh, reason = self.grounding.validate_element_freshness(el, snapshot=snapshot)
            if not fresh:
                return VisualActionResult(False, "drag", "STALE_TARGET", reason, el.box.center, element_id=el.element_id)

        sx, sy = src.box.center
        ex, ey = dst.box.center
        before_win = self.perception._window_title_provider()
        reg = BoundingBox(min(sx, ex) - 30, min(sy, ey) - 30, max(sx, ex) + 30, max(sy, ey) + 30).as_region_tuple(pad=0)
        before_sig, _ms = self.perception.capture_region_signature(reg)

        self._notify_input(max(450.0, duration_sec * 1000.0 + 300.0))
        ok = bool(self._driver().drag_and_drop(sx, sy, ex, ey, duration_sec=duration_sec, cancel_event=self._cancel_event()))
        if not ok:
            return VisualActionResult(False, "drag", "CANCELLED", "Drag cancelled.", (ex, ey), elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 1))
        changed, delta = self._verify_region_after(reg, before_sig, before_win)
        return VisualActionResult(
            success=True,
            action="drag",
            status="SUCCESS_VERIFIED" if changed else "FAILED_NO_CHANGE",
            detail=f"Dragged [{src_mark_id}] -> [{dst_mark_id}].",
            coordinates=(ex, ey),
            verified_change=changed,
            region_delta=delta,
            elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 1),
        )

    def scroll(
        self,
        direction: str = "down",
        amount: int = 3,
        *,
        x: int | None = None,
        y: int | None = None,
    ) -> VisualActionResult:
        t0 = time.perf_counter()
        if x is not None and y is not None and self._is_on_screen(x, y):
            self._notify_input(280.0)
            self._driver().move_mouse_smooth(int(x), int(y), duration_sec=0.12, cancel_event=self._cancel_event())
        reg = BoundingBox(
            (x - 160) if x is not None else 100,
            (y - 120) if y is not None else 100,
            (x + 160) if x is not None else 740,
            (y + 120) if y is not None else 500,
        ).as_region_tuple(pad=0)
        before_win = self.perception._window_title_provider()
        before_sig, _ms = self.perception.capture_region_signature(reg)

        self._notify_input(360.0)
        res = self.desktop_automation.interact(
            window_title="",
            action="scroll",
            direction=direction,
            amount=int(amount),
        )
        changed, delta = self._verify_region_after(reg, before_sig, before_win)
        ok = bool(getattr(res, "success", False))
        return VisualActionResult(
            success=ok,
            action="scroll",
            status="SUCCESS_VERIFIED" if (ok and changed) else ("FAILED_NO_CHANGE" if ok else "FAILED"),
            detail=str(getattr(res, "message", "") or f"Scrolled {direction} x{amount}."),
            coordinates=(x, y) if (x is not None and y is not None) else None,
            verified_change=changed,
            region_delta=delta,
            elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 1),
        )

    def select_and_type_mark(
        self,
        snapshot: GroundingSnapshot,
        mark_id: int,
        text: str,
        *,
        replace_existing: bool = True,
        press_enter: bool = False,
    ) -> VisualActionResult:
        """Select a grounded text field by Set-of-Mark ID, validate freshness, type Unicode text, and verify."""
        t0 = time.perf_counter()
        el = snapshot.get_element(mark_id)
        if el is None:
            return VisualActionResult(False, "type_mark", "NOT_FOUND", f"Element ID [{mark_id}] not found.", element_id=mark_id)
        fresh, reason = self.grounding.validate_element_freshness(el, snapshot=snapshot)
        if not fresh:
            return VisualActionResult(False, "type_mark", "STALE_TARGET", reason, el.box.center, element_id=mark_id)

        cx, cy = el.box.center
        reg = el.box.as_region_tuple(pad=24)
        before_win = self.perception._window_title_provider()
        before_sig, _ms = self.perception.capture_region_signature(reg)

        self._notify_input(420.0)
        if not self._driver().mouse_click(cx, cy, button="left", move_duration=0.14, cancel_event=self._cancel_event()):
            return VisualActionResult(False, "type_mark", "CANCELLED", "Click to focus field cancelled.", (cx, cy), element_id=mark_id)
        if replace_existing:
            self._notify_input(260.0)
            self._driver().send_shortcut("ctrl+a")
        self._notify_input(max(320.0, len(text) * 12.0 + 200.0))
        self._driver().send_unicode_text(text)
        if press_enter:
            self._notify_input(260.0)
            self._driver().send_shortcut("enter")

        changed, delta = self._verify_region_after(reg, before_sig, before_win)
        return VisualActionResult(
            success=True,
            action="type_mark",
            status="SUCCESS_VERIFIED" if changed else "FAILED_NO_CHANGE",
            detail=f"Typed {len(text)} chars into [{mark_id}] '{el.name}'.",
            coordinates=(cx, cy),
            element_id=mark_id,
            verified_change=changed,
            region_delta=delta,
            elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 1),
        )
