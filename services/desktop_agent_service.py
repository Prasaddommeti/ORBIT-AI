"""Phase 1 real-time desktop agent loop: Observe -> Plan -> Safety Gate -> Execute -> Verify -> Recover.

Coordinates ScreenPerceptionService (change-aware Win32 capture), UserInputMonitor (manual
control priority), ToolRegistry / ToolPermissionPolicy (existing Windows automation & safety
gates), and the configured multimodal AI provider (reusing cached connections) off the UI thread.
"""

from __future__ import annotations

import json
import re
import threading
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable

from PySide6.QtCore import QObject, Signal

from services.ai_provider import AIMessage, AIProviderError, AIProviderInterface, AIRequestCancelledError
from services.desktop_automation_service import DesktopAutomationService
from services.logging_service import get_logger
from services.permission_service import is_consequential_control_name
from services.screen_perception_service import ScreenFrame, ScreenPerceptionService
from services.tool_registry import ToolExecutionResult, ToolRegistry
from services.user_input_monitor import UserInputMonitor
from services.visual_grounding_service import (
    GroundingSnapshot,
    VisualGroundingService,
    format_elements_legend,
)
from services.visual_mouse_service import VisualActionResult, VisualMouseService


class AgentPhase(str, Enum):
    """Canonical lifecycle phases displayed in the Execution Overlay."""

    IDLE = "idle"
    OBSERVING = "observing"
    DETECTING = "detecting"
    GROUNDING = "grounding"
    THINKING = "thinking"
    EXECUTING = "executing"
    VERIFYING = "verifying"
    WAITING_APPROVAL = "waiting_approval"
    PAUSED_USER_INPUT = "paused_user_input"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    FAILED = "failed"


_VISUAL_AGENT_TOOLS = frozenset(
    {
        "visual_click",
        "visual_double_click",
        "visual_right_click",
        "visual_type",
        "visual_drag",
        "visual_scroll",
        "visual_move",
    }
)


@dataclass(slots=True)
class AgentStep:
    """Single planned/executed step in a multi-step desktop agent goal."""

    index: int
    description: str
    tool_name: str = ""
    arguments: dict[str, Any] = field(default_factory=dict)
    status: str = "pending"  # pending | running | verified | failed | skipped | awaiting_approval
    detail: str = ""
    observe_ms: float = 0.0
    think_ms: float = 0.0
    execute_ms: float = 0.0
    verify_ms: float = 0.0
    recovered: bool = False


@dataclass(frozen=True, slots=True)
class AgentDecision:
    """Structured decision produced by the multimodal desktop planner."""

    status: str  # "act" | "done" | "fail" | "ask_user"
    thought: str = ""
    step_label: str = ""
    tool_name: str = ""
    arguments: dict[str, Any] = field(default_factory=dict)
    plan_steps: tuple[str, ...] = ()
    summary: str = ""
    verify_expectation: str = ""


_STOP_INTENT_RE = re.compile(
    r"^\s*(?:please\s+|orbit\s+)?(?:stop|cancel|abort|halt|pause|wait|hold on|stop task|stop agent|take control|manual control)\s*[.!?]*\s*$",
    re.IGNORECASE,
)
_REDIRECT_INTENT_RE = re.compile(
    r"^\s*(?:actually|instead|never\s*mind|wait\s*,?\s*instead|switch to|change task to|redirect to)\s*[:,]?\s*(.+?)\s*[.!?]*$",
    re.IGNORECASE,
)

# Actions that should visually change the screen or active window when verified
_VISUAL_VERIFY_TOOLS = frozenset(
    {
        "desktop_interact",
        "open_chrome",
        "open_browser",
        "open_file_explorer",
        "open_vscode",
        "launch_app",
        "app_control",
        "manage_window",
        "browser_tabs",
        "web_search",
        "youtube_control",
        "keyboard_action",
        "prepare_email_draft",
        "whatsapp_prepare_message",
    }
)


def parse_realtime_voice_command(text: str) -> tuple[str, str]:
    """Detect immediate interrupt/pause/redirect commands during active agent execution.

    Returns (kind, payload) where kind is 'stop' | 'pause' | 'redirect' | ''.
    """
    cleaned = " ".join((text or "").strip().split())
    if not cleaned:
        return "", ""
    if _STOP_INTENT_RE.match(cleaned):
        low = cleaned.lower()
        if any(tok in low for tok in ("pause", "wait", "hold on", "take control", "manual control")):
            return "pause", cleaned
        return "stop", cleaned
    m = _REDIRECT_INTENT_RE.match(cleaned)
    if m and m.group(1).strip():
        return "redirect", m.group(1).strip()
    return "", ""


def _extract_json_object(raw: str) -> dict[str, Any] | None:
    text = (raw or "").strip()
    if not text:
        return None
    # Strip optional markdown code fences
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL | re.IGNORECASE)
    if fence:
        text = fence.group(1).strip()
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        obj = json.loads(text[start : end + 1])
        return obj if isinstance(obj, dict) else None
    except json.JSONDecodeError:
        return None


def _build_planner_system_prompt(tool_names: list[str], *, visual_enabled: bool = False) -> str:
    all_tools = list(tool_names)
    if visual_enabled:
        all_tools.extend(sorted(_VISUAL_AGENT_TOOLS))
    tools_csv = ", ".join(sorted(set(all_tools)))
    visual_guidance = (
        "\nVisual Set-of-Mark tools (prefer these when referencing numbered markers on the screenshot):\n"
        "- visual_click: {element_id: int}\n"
        "- visual_double_click: {element_id: int}\n"
        "- visual_right_click: {element_id: int}\n"
        "- visual_type: {element_id: int, text: str, replace_existing?: bool, press_enter?: bool}\n"
        "- visual_drag: {element_id: int, target_element_id: int}\n"
        "- visual_scroll: {direction: 'up'|'down', amount?: int, element_id?: int}\n"
        "- visual_move: {element_id: int}\n"
        if visual_enabled
        else ""
    )
    return (
        "You are ORBIT, a careful real-time Windows 11 desktop AI agent.\n"
        "You receive a user goal, the current active window, recent step results, and a desktop screenshot "
        "(annotated with numbered Set-of-Mark IDs when visual grounding is active).\n"
        "Respond ONLY with a single compact JSON object matching this schema:\n"
        "{\n"
        '  "status": "act" | "done" | "fail" | "ask_user",\n'
        '  "plan_steps": ["short step 1", "short step 2"],\n'
        '  "step_label": "short label for the next action",\n'
        '  "tool_name": "exact_allowed_tool_name",\n'
        '  "arguments": { ... },\n'
        '  "verify_expectation": "what should change on screen after this step",\n'
        '  "summary": "concise status/final answer for the user"\n'
        "}\n"
        f"Available tools (ONLY use these exact names): {tools_csv}.\n"
        f"{visual_guidance}"
        "SAFETY RULES:\n"
        "- NEVER bypass authentication, CAPTCHAs, or security prompts; return status='ask_user' instead.\n"
        "- For sending emails/messages, purchases, deleting files, or closing windows, call the explicit tool "
        "so ORBIT's confirmation gate prompts the user.\n"
        "- Only return status='done' AFTER observing confirmation that the goal succeeded on screen.\n"
        "- If the previous step failed or was STALE_TARGET, use the newly refreshed IDs rather than repeating stale ones.\n"
    )


class DesktopAgentService(QObject):
    """Coordinates real-time multi-step desktop perception, planning, execution, and verification."""

    state_updated = Signal(dict)  # thread-safe snapshot for ExecutionOverlayBar & FloatingAgentHUD
    task_finished = Signal(str, str, str)  # (task_id, phase_value, summary)

    def __init__(
        self,
        *,
        tool_registry: ToolRegistry,
        desktop_automation: DesktopAutomationService,
        perception: ScreenPerceptionService | None = None,
        input_monitor: UserInputMonitor | None = None,
        visual_grounding: VisualGroundingService | None = None,
        visual_mouse: VisualMouseService | None = None,
        enable_visual_grounding: bool = False,
        enable_ocr: bool = False,
        provider_getter: Callable[[], tuple[AIProviderInterface | None, str]] | None = None,
        approval_handler: Callable[[str, dict[str, Any]], bool] | None = None,
        planner_fn: Callable[[dict[str, Any]], AgentDecision] | None = None,
        max_steps: int = 12,
        max_recoveries_per_step: int = 2,
        verify_wait_sec: float = 0.65,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.tool_registry = tool_registry
        self.desktop_automation = desktop_automation
        self.perception = perception or ScreenPerceptionService()
        self.input_monitor = input_monitor or UserInputMonitor()
        self.visual_grounding = visual_grounding
        self.visual_mouse = visual_mouse
        self._enable_visual_grounding = bool(enable_visual_grounding or visual_grounding is not None)
        self._enable_ocr = bool(enable_ocr)
        if self._enable_visual_grounding and self.visual_grounding is None:
            self.visual_grounding = VisualGroundingService(perception=self.perception)
        if self.visual_grounding is not None and self.visual_mouse is None:
            self.visual_mouse = VisualMouseService(
                desktop_automation=self.desktop_automation,
                perception=self.perception,
                grounding=self.visual_grounding,
                input_monitor=self.input_monitor,
            )
        self._provider_getter = provider_getter
        self._approval_handler = approval_handler
        self._planner_fn = planner_fn
        self._max_steps = max(1, min(30, int(max_steps)))
        self._max_recoveries_per_step = max(0, min(4, int(max_recoveries_per_step)))
        self._verify_wait_sec = max(0.05, float(verify_wait_sec))
        self._logger = get_logger("desktop_agent")

        self._lock = threading.RLock()
        self._cancel_event = threading.Event()
        self._pause_event = threading.Event()
        self._redirect_event = threading.Event()
        self._worker_thread: threading.Thread | None = None

        self._task_id = ""
        self._goal = ""
        self._pending_redirect_goal = ""
        self._phase = AgentPhase.IDLE
        self._steps: list[AgentStep] = []
        self._active_step_index = 0
        self._status_detail = ""
        self._api_calls = 0
        self._skipped_frames = 0
        self._last_observe_ms = 0.0
        self._last_think_ms = 0.0
        self._last_execute_ms = 0.0
        self._last_verify_ms = 0.0
        self._task_started_mono = 0.0
        self._total_elapsed_ms = 0.0
        self._last_summary = ""
        self._shutting_down = False
        self._pause_reason = ""

        # Wire safe manual-control takeover callback
        self.input_monitor.set_callback(self._on_user_takeover)
        # Wire Win32UIADriver programmatic input notifier so ORBIT ignores its own mouse/keys
        driver = getattr(self.desktop_automation, "_driver", None)
        if driver is not None and hasattr(driver, "set_input_notifier"):
            driver.set_input_notifier(self.input_monitor.mark_programmatic_input)

    @property
    def phase(self) -> AgentPhase:
        with self._lock:
            return self._phase

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._phase in {
                AgentPhase.OBSERVING,
                AgentPhase.DETECTING,
                AgentPhase.GROUNDING,
                AgentPhase.THINKING,
                AgentPhase.EXECUTING,
                AgentPhase.VERIFYING,
                AgentPhase.WAITING_APPROVAL,
            }

    @property
    def is_active(self) -> bool:
        with self._lock:
            return self._phase in {
                AgentPhase.OBSERVING,
                AgentPhase.DETECTING,
                AgentPhase.GROUNDING,
                AgentPhase.THINKING,
                AgentPhase.EXECUTING,
                AgentPhase.VERIFYING,
                AgentPhase.WAITING_APPROVAL,
                AgentPhase.PAUSED_USER_INPUT,
            }

    @property
    def current_goal(self) -> str:
        with self._lock:
            return self._goal

    def set_approval_handler(self, handler: Callable[[str, dict[str, Any]], bool] | None) -> None:
        self._approval_handler = handler

    def set_provider_getter(self, getter: Callable[[], tuple[AIProviderInterface | None, str]]) -> None:
        self._provider_getter = getter

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            active_label = ""
            if 0 <= self._active_step_index < len(self._steps):
                active_label = self._steps[self._active_step_index].description
            elapsed = self._total_elapsed_ms
            if self._task_started_mono > 0 and self._phase not in {
                AgentPhase.IDLE,
                AgentPhase.COMPLETED,
                AgentPhase.CANCELLED,
                AgentPhase.FAILED,
            }:
                elapsed = (time.perf_counter() - self._task_started_mono) * 1000.0
            return {
                "task_id": self._task_id,
                "goal": self._goal,
                "phase": self._phase.value,
                "active_step_index": self._active_step_index,
                "total_steps": len(self._steps),
                "active_step_label": active_label,
                "status_detail": self._status_detail,
                "steps": [
                    {
                        "index": s.index,
                        "description": s.description,
                        "tool_name": s.tool_name,
                        "status": s.status,
                        "detail": s.detail,
                        "recovered": s.recovered,
                        "observe_ms": s.observe_ms,
                        "think_ms": s.think_ms,
                        "execute_ms": s.execute_ms,
                        "verify_ms": s.verify_ms,
                    }
                    for s in self._steps
                ],
                "api_calls": self._api_calls,
                "skipped_frames": self._skipped_frames,
                "last_observe_ms": round(self._last_observe_ms, 1),
                "last_think_ms": round(self._last_think_ms, 1),
                "last_execute_ms": round(self._last_execute_ms, 1),
                "last_verify_ms": round(self._last_verify_ms, 1),
                "total_elapsed_ms": round(elapsed, 1),
                "summary": self._last_summary,
            }

    def _emit_state(self, phase: AgentPhase | None = None, detail: str | None = None) -> None:
        with self._lock:
            if phase is not None:
                self._phase = phase
            if detail is not None:
                self._status_detail = detail
        snap = self.snapshot()
        self.state_updated.emit(snap)

    def start_goal(self, goal: str) -> bool:
        """Start executing a natural-language desktop goal on a background thread."""
        cleaned = " ".join((goal or "").strip().split())
        if not cleaned or self._shutting_down:
            return False

        if self.is_active:
            return self.redirect(cleaned)

        self._cancel_event.clear()
        self._pause_event.clear()
        self._redirect_event.clear()
        self.desktop_automation.reset_cancel()
        self.perception.reset_baseline()

        with self._lock:
            self._task_id = f"agent-{uuid.uuid4().hex[:8]}"
            self._goal = cleaned
            self._pending_redirect_goal = ""
            self._steps = []
            self._active_step_index = 0
            self._api_calls = 0
            self._skipped_frames = 0
            self._last_observe_ms = 0.0
            self._last_think_ms = 0.0
            self._last_execute_ms = 0.0
            self._last_verify_ms = 0.0
            self._task_started_mono = time.perf_counter()
            self._total_elapsed_ms = 0.0
            self._last_summary = ""
            self._pause_reason = ""
            task_id = self._task_id

        self._emit_state(AgentPhase.OBSERVING, "Starting desktop observation...")
        self.perception.start_observation()
        self.input_monitor.arm()

        thr = threading.Thread(
            target=self._run_loop,
            args=(task_id,),
            name=f"orbit-{task_id}",
            daemon=True,
        )
        self._worker_thread = thr
        thr.start()
        return True

    def stop(self, reason: str = "Stopped by user.") -> None:
        """Immediately halt the active agent task, automation, perception, and input monitor."""
        self._cancel_event.set()
        self._pause_event.clear()
        self._redirect_event.clear()
        self.input_monitor.disarm()
        self.desktop_automation.cancel()
        self.perception.stop_observation()
        with self._lock:
            was_active = self._phase in {
                AgentPhase.OBSERVING,
                AgentPhase.THINKING,
                AgentPhase.EXECUTING,
                AgentPhase.VERIFYING,
                AgentPhase.WAITING_APPROVAL,
                AgentPhase.PAUSED_USER_INPUT,
            }
            if self._task_started_mono > 0:
                self._total_elapsed_ms = (time.perf_counter() - self._task_started_mono) * 1000.0
            self._last_summary = reason
            task_id = self._task_id
        if was_active:
            self._emit_state(AgentPhase.CANCELLED, reason)
            self.task_finished.emit(task_id, AgentPhase.CANCELLED.value, reason)

    def pause_for_user(self, reason: str = "Manual control active — ORBIT paused.") -> None:
        """Pause automation immediately and yield full mouse/keyboard control to the user."""
        with self._lock:
            if not self.is_running:
                return
            self._pause_reason = reason
        self._pause_event.set()
        self.input_monitor.disarm()
        self.desktop_automation.cancel()
        self.perception.pause_observation()
        self._emit_state(AgentPhase.PAUSED_USER_INPUT, reason)

    def resume(self) -> bool:
        """Resume a paused task after the user releases manual control."""
        with self._lock:
            if self._phase != AgentPhase.PAUSED_USER_INPUT:
                return False
            self._pause_reason = ""
        self.desktop_automation.reset_cancel()
        self._pause_event.clear()
        self.perception.reset_baseline()
        self.perception.resume_observation()
        self.input_monitor.arm()
        self._emit_state(AgentPhase.OBSERVING, "Resuming from current desktop state...")
        return True

    def redirect(self, new_goal: str) -> bool:
        """Redirect an active or paused task to a new goal without losing context."""
        cleaned = " ".join((new_goal or "").strip().split())
        if not cleaned:
            return False
        with self._lock:
            if not self.is_active:
                return self.start_goal(cleaned)
            self._pending_redirect_goal = cleaned
            self._goal = cleaned
            was_paused = self._phase == AgentPhase.PAUSED_USER_INPUT
        self._redirect_event.set()
        self.desktop_automation.cancel()
        if was_paused:
            self.resume()
        else:
            self._emit_state(AgentPhase.THINKING, f"Redirecting to: {cleaned}")
        return True

    def _on_user_takeover(self, reason: str) -> None:
        self.pause_for_user(f"User took control ({reason}) — click Resume or Stop.")

    def shutdown(self) -> None:
        self._shutting_down = True
        self.stop("Shutting down ORBIT.")
        self.input_monitor.stop()
        self.perception.stop_observation()
        thr = self._worker_thread
        if thr is not None and thr.is_alive() and thr is not threading.current_thread():
            thr.join(timeout=1.5)

    # ------------------------------------------------------------------
    # Internal agent loop
    # ------------------------------------------------------------------

    def _wait_if_paused(self) -> bool:
        """Wait quietly while user owns manual control. Return False if cancelled."""
        while self._pause_event.is_set() and not self._cancel_event.is_set():
            if self._redirect_event.is_set():
                self._pause_event.clear()
                break
            self._cancel_event.wait(timeout=0.1)
        return not self._cancel_event.is_set()

    def _call_planner(
        self,
        *,
        goal: str,
        frame: ScreenFrame,
        send_image: bool,
        history: list[dict[str, Any]],
        recovery_note: str,
        grounding_snap: GroundingSnapshot | None = None,
    ) -> AgentDecision:
        elements_legend = format_elements_legend(grounding_snap.elements) if grounding_snap is not None else ""
        context_payload = {
            "goal": goal,
            "active_window": frame.active_window,
            "cursor_pos": frame.cursor_pos,
            "screen_changed": frame.changed,
            "image_attached": bool(send_image and (frame.image_bytes or (grounding_snap and grounding_snap.annotated_jpeg_bytes))),
            "history": history[-8:],
            "recovery_note": recovery_note,
            "frame": frame,
            "grounding_snapshot": grounding_snap,
            "elements_legend": elements_legend,
        }
        if self._planner_fn is not None:
            return self._planner_fn(context_payload)

        if self._provider_getter is None:
            raise AIProviderError("No AI provider configured for desktop agent planning.")
        provider, model = self._provider_getter()
        if provider is None or not provider.is_configured():
            raise AIProviderError(
                "No AI provider is configured. Add a Gemini API key or connect Ollama in Settings -> AI Configuration."
            )

        tool_names = self.tool_registry.list_tool_names()
        sys_prompt = _build_planner_system_prompt(tool_names, visual_enabled=grounding_snap is not None)
        user_payload: dict[str, Any] = {
            "goal": goal,
            "active_window": frame.active_window,
            "cursor_pos": list(frame.cursor_pos),
            "screen_changed": frame.changed,
            "history": history[-8:],
            "recovery_note": recovery_note,
        }
        if elements_legend:
            user_payload["grounded_elements"] = elements_legend
        user_text = json.dumps(user_payload, ensure_ascii=False)
        img_bytes = (
            grounding_snap.annotated_jpeg_bytes
            if (send_image and grounding_snap is not None and grounding_snap.annotated_jpeg_bytes)
            else (frame.image_bytes if send_image else b"")
        )
        images = ((img_bytes, frame.mime_type),) if img_bytes else ()
        messages = [
            AIMessage(role="system", content=sys_prompt),
            AIMessage(role="user", content=user_text, images=images),
        ]

        chunks: list[str] = []
        for chunk in provider.stream_chat(
            messages=messages,
            model=model,
            temperature=0.1,
            max_tokens=500,
            tools=None,
            stream=False,
            cancel_event=self._cancel_event,
        ):
            if chunk.delta_text:
                chunks.append(chunk.delta_text)

        raw = "".join(chunks).strip()
        parsed = _extract_json_object(raw)
        if not parsed:
            raise AIProviderError(f"Planner returned non-JSON response: {raw[:180]}")

        raw_plan = parsed.get("plan_steps") or ()
        plan_tuple = tuple(str(x).strip() for x in raw_plan if str(x).strip()) if isinstance(raw_plan, list) else ()
        raw_args = parsed.get("arguments")
        args_dict = raw_args if isinstance(raw_args, dict) else {}
        return AgentDecision(
            status=str(parsed.get("status", "fail")).strip().lower(),
            thought=str(parsed.get("thought", "")).strip(),
            step_label=str(parsed.get("step_label", "")).strip(),
            tool_name=str(parsed.get("tool_name", "")).strip(),
            arguments=args_dict,
            plan_steps=plan_tuple,
            summary=str(parsed.get("summary", "")).strip(),
            verify_expectation=str(parsed.get("verify_expectation", "")).strip(),
        )

    def _execute_visual_tool(
        self,
        tool_name: str,
        args: dict[str, Any],
        grounding_snap: GroundingSnapshot | None,
    ) -> ToolExecutionResult:
        if self.visual_mouse is None or grounding_snap is None:
            return ToolExecutionResult(
                False,
                tool_name,
                "",
                "Visual grounding snapshot unavailable for Set-of-Mark action.",
                details={"action_status": "NOT_FOUND"},
            )

        eid = int(args.get("element_id", 0) or 0)
        vr: VisualActionResult
        if tool_name == "visual_click":
            vr = self.visual_mouse.click_mark(
                grounding_snap,
                eid,
                button=str(args.get("button", "left") or "left"),
                double_click=False,
            )
        elif tool_name == "visual_double_click":
            vr = self.visual_mouse.click_mark(grounding_snap, eid, button="left", double_click=True)
        elif tool_name == "visual_right_click":
            vr = self.visual_mouse.click_mark(grounding_snap, eid, button="right", double_click=False)
        elif tool_name == "visual_type":
            vr = self.visual_mouse.select_and_type_mark(
                grounding_snap,
                eid,
                str(args.get("text", "")),
                replace_existing=bool(args.get("replace_existing", True)),
                press_enter=bool(args.get("press_enter", False)),
            )
        elif tool_name == "visual_drag":
            dst_id = int(args.get("target_element_id", 0) or 0)
            vr = self.visual_mouse.drag_between_marks(grounding_snap, eid, dst_id)
        elif tool_name == "visual_scroll":
            el = grounding_snap.get_element(eid) if eid > 0 else None
            cx, cy = el.box.center if el is not None else (None, None)
            vr = self.visual_mouse.scroll(
                direction=str(args.get("direction", "down") or "down"),
                amount=int(args.get("amount", 3) or 3),
                x=cx,
                y=cy,
            )
        elif tool_name == "visual_move":
            el = grounding_snap.get_element(eid)
            if el is None:
                vr = VisualActionResult(False, "move", "NOT_FOUND", f"Element ID [{eid}] not found.", element_id=eid)
            else:
                fresh, reason = self.visual_mouse.grounding.validate_element_freshness(el, snapshot=grounding_snap)
                if not fresh:
                    vr = VisualActionResult(False, "move", "STALE_TARGET", reason, el.box.center, element_id=eid)
                else:
                    vr = self.visual_mouse.move_to(*el.box.center)
        else:
            vr = VisualActionResult(False, tool_name, "FAILED", f"Unknown visual tool '{tool_name}'.")

        return ToolExecutionResult(
            success=vr.success,
            tool_name=tool_name,
            output=vr.detail if vr.success else "",
            error="" if vr.success else vr.detail,
            details={
                "action_status": vr.status,
                "verified_change": vr.verified_change,
                "region_delta": vr.region_delta,
                "coordinates": vr.coordinates,
                "element_id": vr.element_id,
            },
        )

    def _run_loop(self, task_id: str) -> None:
        history: list[dict[str, Any]] = []
        recovery_count = 0
        recovery_note = ""
        last_sent_sig: tuple[int, ...] = ()
        last_grounding: GroundingSnapshot | None = None
        first_step = True

        try:
            for step_num in range(self._max_steps):
                if self._cancel_event.is_set() or not self._wait_if_paused():
                    return

                if self._redirect_event.is_set():
                    self._redirect_event.clear()
                    with self._lock:
                        new_goal = self._pending_redirect_goal or self._goal
                        self._pending_redirect_goal = ""
                    history.append({"event": "redirect", "new_goal": new_goal})
                    recovery_count = 0
                    recovery_note = f"User redirected task to: {new_goal}. Re-plan from current screen."
                    self.desktop_automation.reset_cancel()
                    self.perception.reset_baseline()
                    last_grounding = None
                    first_step = True

                with self._lock:
                    goal = self._goal

                # 1. OBSERVE (change-aware: skips JPEG encoding if screen unchanged!)
                self._emit_state(AgentPhase.OBSERVING, "Observing desktop screen...")
                t_obs0 = time.perf_counter()
                frame = self.perception.capture_frame(force_encode=first_step, reason="agent_step")
                obs_ms = (time.perf_counter() - t_obs0) * 1000.0
                screen_changed_for_ai = (
                    first_step or frame.changed or (frame.signature != last_sent_sig) or bool(recovery_note)
                )
                if not screen_changed_for_ai:
                    with self._lock:
                        self._skipped_frames += 1
                with self._lock:
                    self._last_observe_ms = obs_ms

                if self._cancel_event.is_set() or not self._wait_if_paused():
                    return

                # 1b. DETECT & GROUND (Set-of-Mark IDs refreshed whenever screen changes!)
                grounding_snap = last_grounding
                if self.visual_grounding is not None and (screen_changed_for_ai or last_grounding is None):
                    self._emit_state(AgentPhase.DETECTING, "Detecting interactive elements...")
                    grounding_snap = self.visual_grounding.ground_frame(
                        frame,
                        use_ocr=self._enable_ocr,
                        render_annotated=True,
                    )
                    last_grounding = grounding_snap
                    self._emit_state(
                        AgentPhase.GROUNDING,
                        f"Grounded {len(grounding_snap.elements)} element(s) with Set-of-Mark IDs.",
                    )
                    if self._cancel_event.is_set() or not self._wait_if_paused():
                        return

                # 2. THINK / PLAN (only send screenshot bytes when changed or initial/recovery!)
                self._emit_state(
                    AgentPhase.THINKING,
                    "Planning next desktop action..." if first_step else "Analyzing updated screen...",
                )
                t_think0 = time.perf_counter()
                decision = self._call_planner(
                    goal=goal,
                    frame=frame,
                    send_image=screen_changed_for_ai,
                    history=history,
                    recovery_note=recovery_note,
                    grounding_snap=grounding_snap,
                )
                think_ms = (time.perf_counter() - t_think0) * 1000.0
                with self._lock:
                    self._api_calls += 1
                    self._last_think_ms = think_ms
                if screen_changed_for_ai or bool(recovery_note):
                    last_sent_sig = frame.signature
                first_step = False
                recovery_note = ""

                if decision.plan_steps and not self._steps:
                    with self._lock:
                        self._steps = [
                            AgentStep(index=i, description=label)
                            for i, label in enumerate(decision.plan_steps)
                        ]

                if self._cancel_event.is_set() or not self._wait_if_paused():
                    return

                if decision.status == "done":
                    summary = decision.summary or "Goal completed and verified on screen."
                    self._finish_task(task_id, AgentPhase.COMPLETED, summary)
                    return

                if decision.status == "ask_user":
                    prompt = decision.summary or "User input required to continue."
                    self._pause_event.set()
                    self.input_monitor.disarm()
                    self._emit_state(AgentPhase.PAUSED_USER_INPUT, prompt)
                    if not self._wait_if_paused():
                        return
                    continue

                if decision.status != "act" or not decision.tool_name:
                    err = decision.summary or "Agent could not determine a safe next action."
                    self._finish_task(task_id, AgentPhase.FAILED, err)
                    return

                # Prepare step record
                step_label = decision.step_label or f"{decision.tool_name}()"
                with self._lock:
                    if step_num < len(self._steps):
                        step = self._steps[step_num]
                        step.description = step_label
                        step.tool_name = decision.tool_name
                        step.arguments = dict(decision.arguments)
                    else:
                        step = AgentStep(
                            index=len(self._steps),
                            description=step_label,
                            tool_name=decision.tool_name,
                            arguments=dict(decision.arguments),
                        )
                        self._steps.append(step)
                    step.observe_ms = round(obs_ms, 1)
                    step.think_ms = round(think_ms, 1)
                    self._active_step_index = step.index

                # 3. VALIDATE + SAFETY / PERMISSION GATE (NEVER bypass restricted actions!)
                is_visual_tool = decision.tool_name in _VISUAL_AGENT_TOOLS
                if is_visual_tool:
                    if grounding_snap is None:
                        v_err = "No grounded screenshot available for visual action."
                        valid = False
                    elif decision.tool_name != "visual_scroll" and int(decision.arguments.get("element_id", 0) or 0) <= 0:
                        v_err = f"Visual tool '{decision.tool_name}' requires a positive 'element_id'."
                        valid = False
                    else:
                        valid, v_err = True, ""
                else:
                    valid, v_err = self.tool_registry.validate_call(decision.tool_name, decision.arguments)

                if not valid:
                    step.status = "failed"
                    step.detail = v_err
                    history.append({"step": step_label, "tool": decision.tool_name, "success": False, "error": v_err})
                    recovery_count += 1
                    if recovery_count > self._max_recoveries_per_step:
                        self._finish_task(task_id, AgentPhase.FAILED, f"Invalid tool call: {v_err}")
                        return
                    recovery_note = f"Previous call '{decision.tool_name}' failed validation: {v_err}. Adjust arguments."
                    continue

                if is_visual_tool:
                    target_el = (
                        grounding_snap.get_element(int(decision.arguments.get("element_id", 0) or 0))
                        if grounding_snap is not None
                        else None
                    )
                    eval_args: dict[str, Any] = {
                        "action": "type" if decision.tool_name == "visual_type" else (
                            "scroll" if decision.tool_name == "visual_scroll" else "click"
                        ),
                        "control_name": target_el.name if target_el is not None else "",
                        "press_enter": bool(decision.arguments.get("press_enter", False)),
                    }
                    perm = self.tool_registry.evaluate_permission("desktop_interact", arguments=eval_args)
                    # Extra explicit check: consequential visual click/type ALWAYS requires confirmation!
                    needs_confirm = perm.needs_confirmation or bool(
                        target_el is not None
                        and (target_el.is_consequential or is_consequential_control_name(target_el.name))
                    ) or bool(decision.arguments.get("press_enter", False))
                    if not perm.allowed:
                        msg = perm.reason or f"Visual action '{decision.tool_name}' is denied by permission policy."
                        step.status = "failed"
                        step.detail = msg
                        self._finish_task(task_id, AgentPhase.FAILED, msg)
                        return
                else:
                    perm = self.tool_registry.evaluate_permission(decision.tool_name, arguments=decision.arguments)
                    needs_confirm = perm.needs_confirmation
                    if not perm.allowed:
                        msg = perm.reason or f"Tool '{decision.tool_name}' is denied by permission policy."
                        step.status = "failed"
                        step.detail = msg
                        self._finish_task(task_id, AgentPhase.FAILED, msg)
                        return

                if needs_confirm:
                    step.status = "awaiting_approval"
                    self._emit_state(
                        AgentPhase.WAITING_APPROVAL,
                        f"Confirm action: {step_label}",
                    )
                    # Temporarily disarm user-input monitor so clicking Yes/No in the confirmation dialog doesn't trigger takeover
                    self.input_monitor.disarm()
                    approved = False
                    if self._approval_handler is not None:
                        approved = bool(self._approval_handler(decision.tool_name, decision.arguments))
                    if self._cancel_event.is_set():
                        return
                    if not approved:
                        step.status = "skipped"
                        step.detail = "Declined by user."
                        self._finish_task(task_id, AgentPhase.CANCELLED, f"Action '{step_label}' declined by user.")
                        return
                    self.input_monitor.arm()

                if self._cancel_event.is_set() or not self._wait_if_paused():
                    return

                # 4. EXECUTE using existing Windows automation / ToolRegistry or VisualMouseService
                step.status = "running"
                self._emit_state(AgentPhase.EXECUTING, f"Executing: {step_label}")
                self.perception.notify_action_performed(2.0)
                self.input_monitor.mark_programmatic_input(380.0)
                t_exec0 = time.perf_counter()
                if is_visual_tool:
                    res = self._execute_visual_tool(decision.tool_name, decision.arguments, grounding_snap)
                else:
                    res = self.tool_registry.execute_tool(decision.tool_name, decision.arguments)
                exec_ms = (time.perf_counter() - t_exec0) * 1000.0
                step.execute_ms = round(exec_ms, 1)
                with self._lock:
                    self._last_execute_ms = exec_ms

                if self._cancel_event.is_set():
                    return
                if self._pause_event.is_set():
                    if not self._wait_if_paused():
                        return
                    continue

                # 5. VERIFY result before moving on or reporting completion
                self._emit_state(AgentPhase.VERIFYING, f"Verifying: {step_label}")
                t_ver0 = time.perf_counter()
                action_status = str((res.details or {}).get("action_status") or "")
                verified = res.success
                verify_note = ""
                if is_visual_tool:
                    verified = bool(res.success and (res.details or {}).get("verified_change", False))
                    verify_note = action_status or ("screen_updated" if verified else "no_visible_local_change")
                    if not res.success and action_status == "STALE_TARGET":
                        # Force fresh observation & Set-of-Mark re-grounding on next recovery iteration!
                        last_grounding = None
                        self.perception.reset_baseline()
                elif res.success and decision.tool_name in _VISUAL_VERIFY_TOOLS:
                    # Wait briefly for UI to settle unless cancelled
                    self._cancel_event.wait(timeout=self._verify_wait_sec)
                    if self._cancel_event.is_set():
                        return
                    changed_after, after_frame = self.perception.has_screen_changed_since(frame)
                    if action_status == "SUCCESS_VERIFIED" or changed_after or after_frame.active_window != frame.active_window:
                        verified = True
                        verify_note = (
                            "screen_updated" if changed_after else (action_status or "window_updated")
                        )
                    else:
                        verified = False
                        verify_note = "no_visible_screen_change"
                elif res.success:
                    verify_note = "tool_ok"
                ver_ms = (time.perf_counter() - t_ver0) * 1000.0
                step.verify_ms = round(ver_ms, 1)
                with self._lock:
                    self._last_verify_ms = ver_ms

                history.append(
                    {
                        "step": step_label,
                        "tool": decision.tool_name,
                        "arguments": decision.arguments,
                        "success": res.success,
                        "verified": verified,
                        "verify_note": verify_note,
                        "output": res.output[:220],
                        "error": res.error[:220],
                    }
                )

                if res.success and verified:
                    step.status = "verified"
                    step.detail = verify_note or "Verified"
                    recovery_count = 0
                else:
                    recovery_count += 1
                    step.status = "failed"
                    reason = res.error or verify_note or "Action could not be verified."
                    if verify_note and verify_note.lower() not in reason.lower():
                        reason = f"{verify_note}: {reason}"
                    step.detail = reason
                    if recovery_count > self._max_recoveries_per_step:
                        self._finish_task(
                            task_id,
                            AgentPhase.FAILED,
                            f"Step '{step_label}' failed after {self._max_recoveries_per_step} recovery attempt(s): {reason}",
                        )
                        return
                    step.recovered = True
                    recovery_note = (
                        f"Step '{step_label}' did not verify cleanly ({reason}). "
                        "Inspect the current screen and choose a safe recovery action."
                    )

            self._finish_task(
                task_id,
                AgentPhase.FAILED,
                f"Reached step limit ({self._max_steps}) before verifying completion.",
            )
        except AIRequestCancelledError:
            self._finish_task(task_id, AgentPhase.CANCELLED, "Task cancelled.")
        except Exception as exc:
            self._logger.warning("Desktop agent loop failed: %s", exc)
            self._finish_task(task_id, AgentPhase.FAILED, str(exc))
        finally:
            self.input_monitor.disarm()
            self.perception.stop_observation()

    def _finish_task(self, task_id: str, phase: AgentPhase, summary: str) -> None:
        self.input_monitor.disarm()
        self.perception.stop_observation()
        with self._lock:
            if self._task_id != task_id:
                return
            if self._task_started_mono > 0:
                self._total_elapsed_ms = (time.perf_counter() - self._task_started_mono) * 1000.0
            self._last_summary = summary
        self._logger.info(
            "Desktop agent task %s finished (%s) in %.0f ms (api_calls=%d, skipped_frames=%d): %s",
            task_id,
            phase.value,
            self._total_elapsed_ms,
            self._api_calls,
            self._skipped_frames,
            summary,
        )
        self._emit_state(phase, summary)
        self.task_finished.emit(task_id, phase.value, summary)
