"""Visual element detection, Windows 11 OCR, element tracking, and Set-of-Mark grounding.

Combines thread-safe Windows UI Automation bounding boxes with optional zero-dependency
Windows 11 WinRT OCR (Windows.Media.Ocr.OcrEngine) to ground interactive controls and visible
text onto numeric Set-of-Mark IDs tied strictly to the screenshot frame they were detected on.
"""

from __future__ import annotations

import json
import math
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import QBuffer, QIODevice, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QGuiApplication, QImage, QPainter, QPen

from services.logging_service import get_logger
from services.permission_service import is_consequential_control_name
from services.screen_perception_service import (
    ScreenFrame,
    ScreenPerceptionService,
    compare_signatures,
    compute_region_signature,
    get_win32_display_info,
)

# UIA control types treated as directly interactive targets
_INTERACTIVE_UIA_TYPES = frozenset(
    {
        "ButtonControl",
        "EditControl",
        "HyperlinkControl",
        "MenuItemControl",
        "TabItemControl",
        "ListItemControl",
        "TreeItemControl",
        "ComboBoxControl",
        "CheckBoxControl",
        "RadioButtonControl",
        "SliderControl",
        "SplitButtonControl",
        "DocumentControl",
    }
)

_FRIENDLY_TYPE_MAP = {
    "ButtonControl": "Button",
    "EditControl": "TextField",
    "HyperlinkControl": "Link",
    "MenuItemControl": "MenuItem",
    "TabItemControl": "Tab",
    "ListItemControl": "ListItem",
    "TreeItemControl": "TreeItem",
    "ComboBoxControl": "Dropdown",
    "CheckBoxControl": "CheckBox",
    "RadioButtonControl": "Radio",
    "SliderControl": "Slider",
    "SplitButtonControl": "Button",
    "DocumentControl": "Document",
    "TextControl": "Text",
    "MenuBarControl": "Menu",
}

_WINRT_OCR_SCRIPT = r"""
param([string]$ImagePath)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]
function Await($WinRtTask, $ResultType) {
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    return $netTask.Result
}
[Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime] | Out-Null
[Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime] | Out-Null
$file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($ImagePath)) ([Windows.Storage.StorageFile])
$stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
$decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
$bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if (-not $engine) {
    $stream.Dispose()
    Write-Output '[]'
    exit 0
}
$result = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
$items = @()
foreach ($line in $result.Lines) {
    $minX = 999999.0; $minY = 999999.0; $maxX = 0.0; $maxY = 0.0
    foreach ($w in $line.Words) {
        $r = $w.BoundingRect
        if ($r.X -lt $minX) { $minX = $r.X }
        if ($r.Y -lt $minY) { $minY = $r.Y }
        if (($r.X + $r.Width) -gt $maxX) { $maxX = $r.X + $r.Width }
        if (($r.Y + $r.Height) -gt $maxY) { $maxY = $r.Y + $r.Height }
    }
    if ($maxX -gt $minX -and $maxY -gt $minY) {
        $items += [PSCustomObject]@{
            text = $line.Text
            left = [int][Math]::Round($minX)
            top = [int][Math]::Round($minY)
            right = [int][Math]::Round($maxX)
            bottom = [int][Math]::Round($maxY)
        }
    }
}
$stream.Dispose()
ConvertTo-Json -InputObject @($items) -Compress
"""


@dataclass(frozen=True, slots=True)
class BoundingBox:
    """Axis-aligned screen or image bounding box (left, top, right, bottom)."""

    left: int
    top: int
    right: int
    bottom: int

    @property
    def width(self) -> int:
        return max(0, int(self.right) - int(self.left))

    @property
    def height(self) -> int:
        return max(0, int(self.bottom) - int(self.top))

    @property
    def area(self) -> int:
        return self.width * self.height

    @property
    def center(self) -> tuple[int, int]:
        return (int(self.left) + self.width // 2, int(self.top) + self.height // 2)

    @property
    def is_valid(self) -> bool:
        return self.width >= 4 and self.height >= 4

    def contains(self, x: int, y: int) -> bool:
        return self.left <= x <= self.right and self.top <= y <= self.bottom

    def clamp(self, max_w: int, max_h: int, min_x: int = 0, min_y: int = 0) -> BoundingBox:
        l = max(min_x, min(max_w - 1, int(self.left)))
        t = max(min_y, min(max_h - 1, int(self.top)))
        r = max(l, min(max_w, int(self.right)))
        b = max(t, min(max_h, int(self.bottom)))
        return BoundingBox(l, t, r, b)

    def iou(self, other: BoundingBox) -> float:
        ix0 = max(self.left, other.left)
        iy0 = max(self.top, other.top)
        ix1 = min(self.right, other.right)
        iy1 = min(self.bottom, other.bottom)
        iw = max(0, ix1 - ix0)
        ih = max(0, iy1 - iy0)
        inter = iw * ih
        if inter <= 0:
            return 0.0
        union = self.area + other.area - inter
        return inter / union if union > 0 else 0.0

    def shift_distance(self, other: BoundingBox) -> float:
        cx1, cy1 = self.center
        cx2, cy2 = other.center
        return math.hypot(cx2 - cx1, cy2 - cy1)

    def to_image_box(
        self,
        screen_w: int,
        screen_h: int,
        image_w: int,
        image_h: int,
        offset_x: int = 0,
        offset_y: int = 0,
    ) -> BoundingBox:
        """Transform absolute screen coordinates into scaled screenshot image coordinates."""
        if screen_w <= 0 or screen_h <= 0 or image_w <= 0 or image_h <= 0:
            return self
        sx = image_w / screen_w
        sy = image_h / screen_h
        return BoundingBox(
            int(round((self.left - offset_x) * sx)),
            int(round((self.top - offset_y) * sy)),
            int(round((self.right - offset_x) * sx)),
            int(round((self.bottom - offset_y) * sy)),
        )

    def to_screen_box(
        self,
        image_w: int,
        image_h: int,
        screen_w: int,
        screen_h: int,
        offset_x: int = 0,
        offset_y: int = 0,
    ) -> BoundingBox:
        """Transform scaled screenshot image coordinates back into absolute screen coordinates."""
        if image_w <= 0 or image_h <= 0 or screen_w <= 0 or screen_h <= 0:
            return self
        sx = screen_w / image_w
        sy = screen_h / image_h
        return BoundingBox(
            int(round(self.left * sx + offset_x)),
            int(round(self.top * sy + offset_y)),
            int(round(self.right * sx + offset_x)),
            int(round(self.bottom * sy + offset_y)),
        )

    def as_region_tuple(self, pad: int = 8) -> tuple[int, int, int, int]:
        l = max(0, self.left - pad)
        t = max(0, self.top - pad)
        return (l, t, max(16, self.width + pad * 2), max(16, self.height + pad * 2))


@dataclass(frozen=True, slots=True)
class VisualElement:
    """Grounded interactive or textual UI element bound to a specific screenshot frame."""

    element_id: int
    source: str  # "uia" | "ocr" | "hybrid"
    control_type: str  # friendly label e.g. "Button", "TextField", "Text"
    name: str
    box: BoundingBox  # absolute screen coordinates
    confidence: float
    frame_id: int
    frame_timestamp: float
    active_window: str
    region_signature: tuple[int, ...] = ()
    enabled: bool = True
    interactive: bool = True
    automation_id: str = ""
    class_name: str = ""
    is_consequential: bool = False


@dataclass(frozen=True, slots=True)
class GroundingSnapshot:
    """Complete Set-of-Mark grounded view of one desktop frame."""

    frame_id: int
    timestamp: float
    screen_width: int
    screen_height: int
    image_width: int
    image_height: int
    dpi_scale: float
    active_window: str
    frame_signature: tuple[int, ...]
    elements: tuple[VisualElement, ...]
    annotated_jpeg_bytes: bytes = b""
    ocr_used: bool = False
    detect_ms: float = 0.0
    ocr_ms: float = 0.0
    annotate_ms: float = 0.0

    def get_element(self, mark_id: int) -> VisualElement | None:
        target = int(mark_id)
        for elem in self.elements:
            if elem.element_id == target:
                return elem
        return None


def assign_mark_ids(elements: list[VisualElement]) -> tuple[VisualElement, ...]:
    """Assign deterministic reading-order (top-to-bottom, left-to-right) numeric Set-of-Mark IDs."""
    ordered = sorted(
        elements,
        key=lambda e: (e.box.top // 16, e.box.left, -int(e.interactive)),
    )
    out: list[VisualElement] = []
    for idx, el in enumerate(ordered, start=1):
        out.append(
            VisualElement(
                element_id=idx,
                source=el.source,
                control_type=el.control_type,
                name=el.name,
                box=el.box,
                confidence=el.confidence,
                frame_id=el.frame_id,
                frame_timestamp=el.frame_timestamp,
                active_window=el.active_window,
                region_signature=el.region_signature,
                enabled=el.enabled,
                interactive=el.interactive,
                automation_id=el.automation_id,
                class_name=el.class_name,
                is_consequential=el.is_consequential,
            )
        )
    return tuple(out)


def deduplicate_elements(elements: list[VisualElement], iou_threshold: float = 0.72) -> list[VisualElement]:
    """Merge duplicate/heavily overlapping detections, preferring UIA interactive elements over OCR text."""
    ranked = sorted(
        elements,
        key=lambda e: (
            1 if e.source == "uia" else 0,
            1 if e.interactive else 0,
            e.confidence,
            1 if e.name.strip() else 0,
        ),
        reverse=True,
    )
    kept: list[VisualElement] = []
    for cand in ranked:
        duplicate = False
        for idx, existing in enumerate(kept):
            if cand.box.iou(existing.box) >= iou_threshold:
                duplicate = True
                # Enrich unnamed UIA element with overlapping OCR text
                if not existing.name.strip() and cand.name.strip():
                    kept[idx] = VisualElement(
                        element_id=existing.element_id,
                        source="hybrid",
                        control_type=existing.control_type,
                        name=cand.name,
                        box=existing.box,
                        confidence=max(existing.confidence, cand.confidence),
                        frame_id=existing.frame_id,
                        frame_timestamp=existing.frame_timestamp,
                        active_window=existing.active_window,
                        region_signature=existing.region_signature,
                        enabled=existing.enabled,
                        interactive=existing.interactive,
                        automation_id=existing.automation_id,
                        class_name=existing.class_name,
                        is_consequential=is_consequential_control_name(cand.name),
                    )
                break
        if not duplicate:
            kept.append(cand)
    return kept


def match_elements_across_frames(
    prev_elements: tuple[VisualElement, ...] | list[VisualElement],
    curr_elements: tuple[VisualElement, ...] | list[VisualElement],
    *,
    max_shift_px: float = 120.0,
) -> list[tuple[VisualElement, VisualElement, float]]:
    """Track matching elements across two frames; returns list of (prev, curr, similarity)."""
    used_curr: set[int] = set()
    matches: list[tuple[VisualElement, VisualElement, float]] = []
    for prev in prev_elements:
        best_score = 0.0
        best_idx = -1
        p_name = prev.name.strip().lower()
        for ci, curr in enumerate(curr_elements):
            if ci in used_curr:
                continue
            if prev.control_type != curr.control_type and prev.source == curr.source:
                continue
            iou = prev.box.iou(curr.box)
            dist = prev.box.shift_distance(curr.box)
            c_name = curr.name.strip().lower()
            name_match = bool(p_name and c_name and p_name == c_name)
            if not name_match and iou < 0.35:
                continue
            if dist > max_shift_px and not (name_match and prev.box.width > 0):
                continue
            score = (0.55 if name_match else 0.0) + (0.35 * iou) + max(0.0, 0.10 * (1.0 - dist / max(1.0, max_shift_px)))
            if score > best_score:
                best_score = score
                best_idx = ci
        if best_idx >= 0 and best_score >= 0.45:
            used_curr.add(best_idx)
            matches.append((prev, curr_elements[best_idx], round(best_score, 3)))
    return matches


def render_set_of_mark_image(
    bgra_bytes: bytes,
    img_width: int,
    img_height: int,
    elements: tuple[VisualElement, ...] | list[VisualElement],
    *,
    screen_width: int = 0,
    screen_height: int = 0,
    quality: int = 72,
) -> bytes:
    """Draw crisp Set-of-Mark numeric badges and boxes onto a BGRA frame and encode JPEG."""
    if not bgra_bytes or img_width <= 0 or img_height <= 0:
        return b""
    if len(bgra_bytes) < img_width * img_height * 4:
        return b""

    scr_w = screen_width if screen_width > 0 else img_width
    scr_h = screen_height if screen_height > 0 else img_height

    base_img = QImage(bgra_bytes, img_width, img_height, img_width * 4, QImage.Format.Format_ARGB32)
    if base_img.isNull():
        return b""
    canvas = base_img.copy()

    has_qapp = QGuiApplication.instance() is not None
    painter = QPainter(canvas)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    if has_qapp:
        font = QFont("Segoe UI", 9, QFont.Weight.Bold)
        painter.setFont(font)

    try:
        for el in elements:
            img_box = el.box.to_image_box(scr_w, scr_h, img_width, img_height).clamp(img_width, img_height)
            if not img_box.is_valid:
                continue

            if el.is_consequential:
                color = QColor("#FFB020")  # amber: confirmation required
            elif el.control_type in {"TextField", "Dropdown", "Document"}:
                color = QColor("#22C55E")  # emerald: text inputs
            elif el.source == "ocr" and not el.interactive:
                color = QColor("#A855F7")  # purple: OCR text
            else:
                color = QColor("#00D9FF")  # cyan: clickable interactive element

            pen = QPen(color, 1.5)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(QRectF(img_box.left, img_box.top, img_box.width, img_box.height))

            label = str(el.element_id)
            badge_w = max(18, 8 + 7 * len(label))
            badge_h = 15
            bx = max(0, min(img_width - badge_w, img_box.left))
            by = max(0, img_box.top - badge_h if img_box.top >= badge_h else img_box.top)

            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(8, 13, 24, 230))
            painter.drawRoundedRect(QRectF(bx, by, badge_w, badge_h), 3.0, 3.0)
            painter.setPen(QPen(color, 1.0))
            painter.drawRoundedRect(QRectF(bx, by, badge_w, badge_h), 3.0, 3.0)
            if has_qapp:
                painter.setPen(QColor("#FFFFFF"))
                painter.drawText(QRectF(bx, by, badge_w, badge_h), Qt.AlignmentFlag.AlignCenter, label)
    finally:
        painter.end()

    qbuf = QBuffer()
    if not qbuf.open(QIODevice.OpenModeFlag.WriteOnly):
        return b""
    try:
        if not canvas.save(qbuf, "JPEG", max(30, min(95, int(quality)))):
            return b""
        return bytes(qbuf.data().data())
    finally:
        qbuf.close()


def format_elements_legend(elements: tuple[VisualElement, ...] | list[VisualElement], max_items: int = 45) -> str:
    """Format grounded elements compactly for multimodal AI planner prompts."""
    lines: list[str] = []
    for el in elements[:max_items]:
        cx, cy = el.box.center
        label = (el.name or "(unlabeled)").replace("\n", " ").strip()
        if len(label) > 48:
            label = label[:45] + "..."
        warn = " [CONFIRM]" if el.is_consequential else ""
        lines.append(f"[{el.element_id}] {el.control_type} \"{label}\" @({cx},{cy}) [{el.source}]{warn}")
    return "\n".join(lines)


def run_windows_ocr_on_bgra(
    bgra_bytes: bytes,
    width: int,
    height: int,
    *,
    timeout_sec: float = 12.0,
) -> list[dict[str, Any]]:
    """Run built-in Windows 11 WinRT OCR on a BGRA buffer, returning [{text, left, top, right, bottom}]."""
    if sys.platform != "win32" or not bgra_bytes or width <= 0 or height <= 0:
        return []
    img = QImage(bgra_bytes, width, height, width * 4, QImage.Format.Format_ARGB32)
    if img.isNull():
        return []

    tmp_png = None
    tmp_ps1 = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tf_png:
            tmp_png = Path(tf_png.name)
        if not img.save(str(tmp_png), "PNG"):
            return []
        with tempfile.NamedTemporaryFile(suffix=".ps1", mode="w", encoding="utf-8", delete=False) as tf_ps:
            tf_ps.write(_WINRT_OCR_SCRIPT)
            tmp_ps1 = Path(tf_ps.name)

        proc = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(tmp_ps1), "-ImagePath", str(tmp_png)],
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        raw = (proc.stdout or "").strip()
        if not raw:
            return []
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            parsed = [parsed]
        return parsed if isinstance(parsed, list) else []
    except Exception:
        return []
    finally:
        for p in (tmp_png, tmp_ps1):
            if p is not None:
                try:
                    p.unlink(missing_ok=True)
                except OSError:
                    pass


def detect_uia_elements_win32(
    *,
    max_elements: int = 80,
    max_depth: int = 6,
    screen_width: int = 1920,
    screen_height: int = 1080,
    target_hwnd: int = 0,
) -> list[dict[str, Any]]:
    """Walk the foreground (or explicit target_hwnd) Windows UI Automation tree safely on the caller's thread."""
    if sys.platform != "win32":
        return []
    try:
        import uiautomation as auto  # type: ignore[import-untyped]
    except ImportError:
        return []

    out: list[dict[str, Any]] = []
    try:
        with auto.UIAutomationInitializerInThread():
            root = auto.ControlFromHandle(int(target_hwnd)) if target_hwnd else auto.GetForegroundControl()
            if root is None and not target_hwnd:
                try:
                    desktop = auto.GetRootControl()
                    if desktop is not None:
                        for child in desktop.GetChildren():
                            name_low = str(getattr(child, "Name", "") or "").lower()
                            if name_low and "orbit ai" not in name_low and "program manager" not in name_low:
                                root = child
                                break
                except Exception:
                    pass
            if root is None:
                return []

            queue: list[tuple[Any, int]] = [(root, 0)]
            visited = 0
            while queue and len(out) < max_elements and visited < 500:
                ctrl, depth = queue.pop(0)
                visited += 1
                try:
                    if ctrl.IsOffscreen:
                        continue
                except Exception:
                    continue

                ctype = ""
                name = ""
                auto_id = ""
                class_name = ""
                enabled = True
                rect = None
                try:
                    ctype = str(ctrl.ControlTypeName or "")
                    name = str(ctrl.Name or "").strip()
                    auto_id = str(ctrl.AutomationId or "").strip()
                    class_name = str(ctrl.ClassName or "").strip()
                    enabled = bool(ctrl.IsEnabled)
                    rect = ctrl.BoundingRectangle
                except Exception:
                    rect = None

                is_inter = ctype in _INTERACTIVE_UIA_TYPES
                if rect is not None and (is_inter or (ctype == "TextControl" and name)):
                    box = BoundingBox(int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)).clamp(
                        screen_width, screen_height
                    )
                    if box.is_valid and box.area < (screen_width * screen_height * 0.85):
                        out.append(
                            {
                                "control_type": _FRIENDLY_TYPE_MAP.get(ctype, ctype.replace("Control", "") or "Element"),
                                "name": name,
                                "box": box,
                                "interactive": is_inter,
                                "enabled": enabled,
                                "automation_id": auto_id,
                                "class_name": class_name,
                                "confidence": 0.95 if is_inter else 0.85,
                            }
                        )

                if depth < max_depth:
                    try:
                        for child in ctrl.GetChildren():
                            queue.append((child, depth + 1))
                    except Exception:
                        pass
    except Exception:
        return out
    return out


class VisualGroundingService:
    """Detects UI elements + OCR text, assigns Set-of-Mark IDs, tracks elements, and verifies freshness."""

    def __init__(
        self,
        perception: ScreenPerceptionService | None = None,
        *,
        max_elements: int = 60,
        max_element_age_sec: float = 12.0,
        region_diff_threshold: float = 18.0,
        uia_detector: Callable[..., list[dict[str, Any]]] | None = None,
        ocr_provider: Callable[[bytes, int, int], list[dict[str, Any]]] | None = None,
        display_info_provider: Callable[[], dict[str, Any]] | None = None,
    ) -> None:
        self.perception = perception or ScreenPerceptionService()
        self._max_elements = max(5, int(max_elements))
        self._max_element_age_sec = max(1.0, float(max_element_age_sec))
        self._region_diff_threshold = max(4.0, float(region_diff_threshold))
        self._uia_detector = uia_detector or detect_uia_elements_win32
        self._ocr_provider = ocr_provider or run_windows_ocr_on_bgra
        self._display_info_provider = display_info_provider or get_win32_display_info
        self._logger = get_logger("visual_grounding")
        self._lock = threading.RLock()
        self._last_snapshot: GroundingSnapshot | None = None

    @property
    def last_snapshot(self) -> GroundingSnapshot | None:
        with self._lock:
            return self._last_snapshot

    def ground_frame(
        self,
        frame: ScreenFrame | None = None,
        *,
        use_ocr: bool = False,
        render_annotated: bool = True,
        region: tuple[int, int, int, int] | None = None,
    ) -> GroundingSnapshot:
        """Detect elements on ``frame`` (capturing fresh if omitted), assign Set-of-Mark IDs, and annotate."""
        if frame is None:
            frame = self.perception.capture_frame(force_encode=False, reason="ground")
        raw_bgra, img_w, img_h = self.perception.get_last_raw_bgra()
        disp = self._display_info_provider()
        scr_w = int(frame.screen_width or disp.get("width") or img_w or 1)
        scr_h = int(frame.screen_height or disp.get("height") or img_h or 1)
        dpi_scale = float(disp.get("scale") or 1.0)

        t_det0 = time.perf_counter()
        raw_uia = self._uia_detector(
            max_elements=self._max_elements * 2,
            screen_width=scr_w,
            screen_height=scr_h,
        )
        candidates: list[VisualElement] = []
        for item in raw_uia:
            box = item.get("box")
            if not isinstance(box, BoundingBox) or not box.is_valid:
                continue
            if region is not None:
                rl, rt, rw, rh = region
                reg_box = BoundingBox(rl, rt, rl + rw, rt + rh)
                if box.iou(reg_box) <= 0.0 and not reg_box.contains(*box.center):
                    continue
            name = str(item.get("name", "") or "").strip()
            img_box = box.to_image_box(scr_w, scr_h, img_w, img_h) if (img_w and img_h) else box
            reg_sig = compute_region_signature(
                raw_bgra, img_w, img_h, (img_box.left, img_box.top, img_box.width, img_box.height)
            ) if (raw_bgra and img_w and img_h) else ()
            candidates.append(
                VisualElement(
                    element_id=0,
                    source="uia",
                    control_type=str(item.get("control_type", "Element") or "Element"),
                    name=name,
                    box=box,
                    confidence=float(item.get("confidence", 0.9)),
                    frame_id=frame.frame_id,
                    frame_timestamp=frame.timestamp,
                    active_window=frame.active_window,
                    region_signature=reg_sig,
                    enabled=bool(item.get("enabled", True)),
                    interactive=bool(item.get("interactive", True)),
                    automation_id=str(item.get("automation_id", "") or ""),
                    class_name=str(item.get("class_name", "") or ""),
                    is_consequential=is_consequential_control_name(name),
                )
            )
        detect_ms = (time.perf_counter() - t_det0) * 1000.0

        ocr_ms = 0.0
        ocr_used = False
        if use_ocr and raw_bgra and img_w > 0 and img_h > 0:
            ocr_used = True
            t_ocr0 = time.perf_counter()
            ocr_items = self._ocr_provider(raw_bgra, img_w, img_h)
            ocr_ms = (time.perf_counter() - t_ocr0) * 1000.0
            for item in ocr_items:
                txt = str(item.get("text", "") or "").strip()
                if not txt:
                    continue
                img_b = BoundingBox(
                    int(item.get("left", 0)),
                    int(item.get("top", 0)),
                    int(item.get("right", 0)),
                    int(item.get("bottom", 0)),
                )
                scr_b = img_b.to_screen_box(img_w, img_h, scr_w, scr_h).clamp(scr_w, scr_h)
                if not scr_b.is_valid:
                    continue
                if region is not None:
                    rl, rt, rw, rh = region
                    reg_box = BoundingBox(rl, rt, rl + rw, rt + rh)
                    if scr_b.iou(reg_box) <= 0.0 and not reg_box.contains(*scr_b.center):
                        continue
                reg_sig = compute_region_signature(
                    raw_bgra, img_w, img_h, (img_b.left, img_b.top, img_b.width, img_b.height)
                )
                candidates.append(
                    VisualElement(
                        element_id=0,
                        source="ocr",
                        control_type="Text",
                        name=txt,
                        box=scr_b,
                        confidence=0.80,
                        frame_id=frame.frame_id,
                        frame_timestamp=frame.timestamp,
                        active_window=frame.active_window,
                        region_signature=reg_sig,
                        enabled=True,
                        interactive=True,
                        is_consequential=is_consequential_control_name(txt),
                    )
                )

        deduped = deduplicate_elements(candidates)
        # Prioritize interactive elements and cap count so Set-of-Mark overlays remain legible
        deduped = sorted(
            deduped,
            key=lambda e: (1 if e.interactive else 0, 1 if e.name else 0, e.confidence),
            reverse=True,
        )[: self._max_elements]
        grounded = assign_mark_ids(deduped)

        annotate_ms = 0.0
        annotated_bytes = b""
        if render_annotated and raw_bgra and img_w > 0 and img_h > 0:
            t_ann0 = time.perf_counter()
            annotated_bytes = render_set_of_mark_image(
                raw_bgra,
                img_w,
                img_h,
                grounded,
                screen_width=scr_w,
                screen_height=scr_h,
            )
            annotate_ms = (time.perf_counter() - t_ann0) * 1000.0

        snap = GroundingSnapshot(
            frame_id=frame.frame_id,
            timestamp=frame.timestamp,
            screen_width=scr_w,
            screen_height=scr_h,
            image_width=img_w,
            image_height=img_h,
            dpi_scale=dpi_scale,
            active_window=frame.active_window,
            frame_signature=frame.signature,
            elements=grounded,
            annotated_jpeg_bytes=annotated_bytes,
            ocr_used=ocr_used,
            detect_ms=round(detect_ms, 2),
            ocr_ms=round(ocr_ms, 2),
            annotate_ms=round(annotate_ms, 2),
        )
        with self._lock:
            self._last_snapshot = snap
        return snap

    def validate_element_freshness(
        self,
        element: VisualElement,
        *,
        snapshot: GroundingSnapshot | None = None,
        now_mono: float | None = None,
        use_region_capture: bool = True,
    ) -> tuple[bool, str]:
        """Validate that ``element`` is still current, in the same window, and visually unchanged."""
        now = time.monotonic() if now_mono is None else float(now_mono)
        age_s = now - element.frame_timestamp
        if age_s > self._max_element_age_sec:
            return False, f"Target coordinates expired (age {age_s:.1f}s > {self._max_element_age_sec:.1f}s)."

        if not element.box.is_valid:
            return False, "Target bounding box is invalid or empty."

        cur_win = self.perception._window_title_provider()
        if element.active_window and cur_win and cur_win != element.active_window:
            return False, f"Active window changed from '{element.active_window}' to '{cur_win}'."

        if use_region_capture and element.region_signature:
            region = element.box.as_region_tuple(pad=4)
            live_sig, _ms = self.perception.capture_region_signature(region)
            if live_sig and len(live_sig) == len(element.region_signature):
                avg_diff, _max_d, _ratio, _ham = compare_signatures(
                    element.region_signature, live_sig, 0, 0
                )
                if avg_diff >= self._region_diff_threshold:
                    return False, f"Target region changed on screen (delta={avg_diff:.1f} >= {self._region_diff_threshold:.1f})."
            elif snapshot is not None and snapshot.frame_signature:
                # Fallback full-frame signature comparison if region capture returned empty
                cur_frame = self.perception.capture_frame(force_encode=False, reason="freshness")
                avg_diff, _max_d, ratio, _ham = compare_signatures(
                    snapshot.frame_signature, cur_frame.signature, 0, 0
                )
                if ratio >= 0.25 or avg_diff >= 20.0:
                    return False, f"Screen changed significantly before click (ratio={ratio:.2f})."

        return True, "fresh"

    def find_element_by_text(
        self,
        snapshot: GroundingSnapshot,
        query: str,
        *,
        control_type: str = "",
    ) -> VisualElement | None:
        """Find best matching grounded element by label/OCR text and optional control type."""
        q = " ".join((query or "").strip().lower().split())
        if not q:
            return None
        ct = (control_type or "").strip().lower()
        best: VisualElement | None = None
        best_score = 0.0
        for el in snapshot.elements:
            if ct and ct not in el.control_type.lower():
                continue
            name_low = " ".join(el.name.lower().split())
            if not name_low:
                continue
            if name_low == q:
                score = 1.0
            elif q in name_low:
                score = 0.80 + (len(q) / max(1, len(name_low))) * 0.15
            elif name_low in q and len(name_low) >= 3:
                score = 0.65
            else:
                continue
            if el.interactive:
                score += 0.05
            if score > best_score:
                best_score = score
                best = el
        return best
