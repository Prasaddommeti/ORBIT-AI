"""Live Windows desktop screen perception pipeline with change detection and adaptive polling.

Uses thread-safe Win32 GDI (BitBlt + GetDIBits) capture with zero extra third-party dependencies,
fast downsampled grayscale grid + dHash change detection to skip redundant JPEG encoding and AI
vision calls when the screen is unchanged, and adaptive frame frequency during desktop tasks.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes
import sys
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable

from PySide6.QtCore import QBuffer, QIODevice, Qt
from PySide6.QtGui import QImage

from services.logging_service import get_logger

_DEFAULT_GRID_W = 32
_DEFAULT_GRID_H = 18
_SRCCOPY = 0x00CC0020
_DIB_RGB_COLORS = 0


if sys.platform == "win32":
    class _BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [
            ("biSize", ctypes.wintypes.DWORD),
            ("biWidth", ctypes.wintypes.LONG),
            ("biHeight", ctypes.wintypes.LONG),
            ("biPlanes", ctypes.wintypes.WORD),
            ("biBitCount", ctypes.wintypes.WORD),
            ("biCompression", ctypes.wintypes.DWORD),
            ("biSizeImage", ctypes.wintypes.DWORD),
            ("biXPelsPerMeter", ctypes.wintypes.LONG),
            ("biYPelsPerMeter", ctypes.wintypes.LONG),
            ("biClrUsed", ctypes.wintypes.DWORD),
            ("biClrImportant", ctypes.wintypes.DWORD),
        ]

    class _BITMAPINFO(ctypes.Structure):
        _fields_ = [
            ("bmiHeader", _BITMAPINFOHEADER),
            ("bmiColors", ctypes.wintypes.DWORD * 3),
        ]

    # Configure explicit 64-bit-safe Win32 GDI/User32 signatures to prevent HDC/HBITMAP OverflowError
    _USER32 = ctypes.windll.user32
    _GDI32 = ctypes.windll.gdi32
    _USER32.GetDC.argtypes = [ctypes.wintypes.HWND]
    _USER32.GetDC.restype = ctypes.wintypes.HDC
    _USER32.ReleaseDC.argtypes = [ctypes.wintypes.HWND, ctypes.wintypes.HDC]
    _USER32.ReleaseDC.restype = ctypes.c_int
    _USER32.GetSystemMetrics.argtypes = [ctypes.c_int]
    _USER32.GetSystemMetrics.restype = ctypes.c_int
    _USER32.GetForegroundWindow.argtypes = []
    _USER32.GetForegroundWindow.restype = ctypes.wintypes.HWND
    _GDI32.CreateCompatibleDC.argtypes = [ctypes.wintypes.HDC]
    _GDI32.CreateCompatibleDC.restype = ctypes.wintypes.HDC
    _GDI32.CreateCompatibleBitmap.argtypes = [ctypes.wintypes.HDC, ctypes.c_int, ctypes.c_int]
    _GDI32.CreateCompatibleBitmap.restype = ctypes.wintypes.HBITMAP
    _GDI32.SelectObject.argtypes = [ctypes.wintypes.HDC, ctypes.wintypes.HGDIOBJ]
    _GDI32.SelectObject.restype = ctypes.wintypes.HGDIOBJ
    _GDI32.DeleteObject.argtypes = [ctypes.wintypes.HGDIOBJ]
    _GDI32.DeleteObject.restype = ctypes.wintypes.BOOL
    _GDI32.DeleteDC.argtypes = [ctypes.wintypes.HDC]
    _GDI32.DeleteDC.restype = ctypes.wintypes.BOOL
    _GDI32.BitBlt.argtypes = [
        ctypes.wintypes.HDC,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.wintypes.HDC,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.wintypes.DWORD,
    ]
    _GDI32.BitBlt.restype = ctypes.wintypes.BOOL
    _GDI32.StretchBlt.argtypes = [
        ctypes.wintypes.HDC,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.wintypes.HDC,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.wintypes.DWORD,
    ]
    _GDI32.StretchBlt.restype = ctypes.wintypes.BOOL
    _GDI32.SetStretchBltMode.argtypes = [ctypes.wintypes.HDC, ctypes.c_int]
    _GDI32.SetStretchBltMode.restype = ctypes.c_int
    _GDI32.GetDIBits.argtypes = [
        ctypes.wintypes.HDC,
        ctypes.wintypes.HBITMAP,
        ctypes.wintypes.UINT,
        ctypes.wintypes.UINT,
        ctypes.c_void_p,
        ctypes.POINTER(_BITMAPINFO),
        ctypes.wintypes.UINT,
    ]
    _GDI32.GetDIBits.restype = ctypes.c_int


@dataclass(frozen=True, slots=True)
class ScreenFrame:
    """Point-in-time desktop perception snapshot with diff metrics and optional encoded image."""

    frame_id: int
    timestamp: float
    width: int
    height: int
    active_window: str
    cursor_pos: tuple[int, int]
    changed: bool
    change_score: float  # 0.0..1.0 ratio of changed grid tiles
    max_tile_diff: int  # 0..255 maximum tile luminance delta
    avg_diff: float  # 0.0..255 average grid luminance delta
    dhash: int
    signature: tuple[int, ...]
    image_bytes: bytes = b""
    mime_type: str = "image/jpeg"
    capture_ms: float = 0.0
    diff_ms: float = 0.0
    encode_ms: float = 0.0
    skipped_unchanged_total: int = 0
    reason: str = ""
    screen_width: int = 0  # physical desktop width (may exceed captured image width when downscaled)
    screen_height: int = 0  # physical desktop height
    region: tuple[int, int, int, int] | None = None  # (left, top, width, height) when region-captured


@dataclass(frozen=True, slots=True)
class PerceptionMetrics:
    """Aggregate runtime telemetry for desktop screen perception."""

    frames_captured: int
    frames_changed: int
    frames_skipped: int
    avg_capture_ms: float
    avg_diff_ms: float
    avg_encode_ms: float
    last_change_score: float
    current_interval_ms: int
    observing: bool


def compute_grid_signature(
    bgra_bytes: bytes,
    width: int,
    height: int,
    grid_w: int = _DEFAULT_GRID_W,
    grid_h: int = _DEFAULT_GRID_H,
) -> tuple[tuple[int, ...], int]:
    """Compute a compact luminance grid and 64-bit dHash directly from BGRA pixel bytes."""
    if not bgra_bytes or width <= 0 or height <= 0:
        return (), 0
    expected_min = width * height * 4
    if len(bgra_bytes) < expected_min:
        return (), 0

    row_stride = width * 4
    sig: list[int] = []
    # Stride-sample one representative pixel per cell (sub-millisecond on 1080p in pure Python).
    for gy in range(grid_h):
        y = ((gy * 2 + 1) * height) // (grid_h * 2)
        row_off = y * row_stride
        for gx in range(grid_w):
            x = ((gx * 2 + 1) * width) // (grid_w * 2)
            idx = row_off + x * 4
            b = bgra_bytes[idx]
            g = bgra_bytes[idx + 1]
            r = bgra_bytes[idx + 2]
            # Fast integer Rec.601 luminance approximation
            lum = (r * 77 + g * 150 + b * 29) >> 8
            sig.append(lum)

    # 64-bit dHash computed on a 9x8 coarse slice of the grid
    dhash = 0
    bit = 0
    for hy in range(8):
        sy = (hy * grid_h) // 8
        for hx in range(8):
            sx0 = (hx * (grid_w - 1)) // 8
            sx1 = ((hx + 1) * (grid_w - 1)) // 8
            left = sig[sy * grid_w + sx0]
            right = sig[sy * grid_w + sx1]
            if left > right:
                dhash |= 1 << bit
            bit += 1

    return tuple(sig), dhash


def compare_signatures(
    prev_sig: tuple[int, ...],
    curr_sig: tuple[int, ...],
    prev_dhash: int,
    curr_dhash: int,
    pixel_threshold: int = 12,
) -> tuple[float, int, float, int]:
    """Compare two grid signatures; return (avg_diff, max_diff, changed_ratio, dhash_hamming)."""
    if not prev_sig or not curr_sig or len(prev_sig) != len(curr_sig):
        return 255.0, 255, 1.0, 64

    total_diff = 0
    max_diff = 0
    changed_cells = 0
    for a, b in zip(prev_sig, curr_sig):
        d = a - b if a >= b else b - a
        total_diff += d
        if d > max_diff:
            max_diff = d
        if d >= pixel_threshold:
            changed_cells += 1

    n = len(curr_sig)
    avg_diff = total_diff / n
    changed_ratio = changed_cells / n
    hamming = (prev_dhash ^ curr_dhash).bit_count()
    return avg_diff, max_diff, changed_ratio, hamming


def get_win32_active_window_title() -> str:
    """Return the active foreground window title safely via Win32."""
    if sys.platform != "win32":
        return ""
    try:
        user32 = ctypes.windll.user32
        hwnd = int(user32.GetForegroundWindow() or 0)
        if not hwnd:
            return ""
        length = int(user32.GetWindowTextLengthW(hwnd) or 0)
        if length <= 0:
            return ""
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        return buf.value.strip()
    except Exception:
        return ""


def get_win32_cursor_pos() -> tuple[int, int]:
    """Return the current cursor (x, y) coordinates via Win32."""
    if sys.platform != "win32":
        return (0, 0)
    try:
        pt = ctypes.wintypes.POINT()
        if ctypes.windll.user32.GetCursorPos(ctypes.byref(pt)):
            return (int(pt.x), int(pt.y))
    except Exception:
        pass
    return (0, 0)


def get_win32_display_info() -> dict[str, Any]:
    """Return primary display pixel dimensions, virtual desktop bounds, and DPI scale."""
    if sys.platform != "win32":
        return {"width": 0, "height": 0, "virtual_left": 0, "virtual_top": 0, "virtual_width": 0, "virtual_height": 0, "dpi": 96, "scale": 1.0}
    user32 = _USER32
    dpi = 96
    try:
        dpi = int(user32.GetDpiForSystem() or 96)
    except Exception:
        dpi = 96
    return {
        "width": int(user32.GetSystemMetrics(0) or 0),
        "height": int(user32.GetSystemMetrics(1) or 0),
        "virtual_left": int(user32.GetSystemMetrics(76) or 0),
        "virtual_top": int(user32.GetSystemMetrics(77) or 0),
        "virtual_width": int(user32.GetSystemMetrics(78) or 0),
        "virtual_height": int(user32.GetSystemMetrics(79) or 0),
        "dpi": dpi,
        "scale": round(dpi / 96.0, 3),
    }


def capture_win32_screen(
    region: tuple[int, int, int, int] | None = None,
    *,
    max_width: int = 0,
) -> tuple[bytes, int, int]:
    """Capture the primary desktop (or a region tuple left, top, width, height) as top-down BGRA bytes.

    Uses 64-bit-safe Win32 GDI handles. When ``max_width > 0`` and source width exceeds it,
    performs fast hardware/GDI ``StretchBlt`` downscaling before ``GetDIBits`` to cut memory copy
    and encoding latency.
    """
    if sys.platform != "win32":
        return b"", 0, 0

    user32 = _USER32
    gdi32 = _GDI32

    if region is not None:
        left, top, src_w, src_h = (int(v) for v in region)
    else:
        left = 0
        top = 0
        src_w = int(user32.GetSystemMetrics(0) or 0)
        src_h = int(user32.GetSystemMetrics(1) or 0)

    if src_w <= 0 or src_h <= 0:
        return b"", 0, 0

    if max_width > 0 and src_w > max_width:
        dst_w = int(max_width)
        dst_h = max(1, int(round(src_h * (dst_w / src_w))))
    else:
        dst_w = src_w
        dst_h = src_h

    hdc_screen = user32.GetDC(None)
    if not hdc_screen:
        return b"", 0, 0

    hdc_mem = None
    hbmp = None
    old_obj = None
    try:
        hdc_mem = gdi32.CreateCompatibleDC(hdc_screen)
        if not hdc_mem:
            return b"", 0, 0
        hbmp = gdi32.CreateCompatibleBitmap(hdc_screen, dst_w, dst_h)
        if not hbmp:
            return b"", 0, 0
        old_obj = gdi32.SelectObject(hdc_mem, hbmp)

        if dst_w != src_w or dst_h != src_h:
            gdi32.SetStretchBltMode(hdc_mem, 3)  # COLORONCOLOR (fast downscale)
            ok = gdi32.StretchBlt(hdc_mem, 0, 0, dst_w, dst_h, hdc_screen, left, top, src_w, src_h, _SRCCOPY)
        else:
            ok = gdi32.BitBlt(hdc_mem, 0, 0, dst_w, dst_h, hdc_screen, left, top, _SRCCOPY)
        if not ok:
            return b"", 0, 0

        bmi = _BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = dst_w
        bmi.bmiHeader.biHeight = -dst_h  # negative => top-down DIB
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = 0  # BI_RGB

        buf_len = dst_w * dst_h * 4
        buf = ctypes.create_string_buffer(buf_len)
        rows = gdi32.GetDIBits(hdc_mem, hbmp, 0, dst_h, buf, ctypes.byref(bmi), _DIB_RGB_COLORS)
        if rows != dst_h:
            return b"", 0, 0
        return buf.raw, dst_w, dst_h
    finally:
        if hdc_mem and old_obj:
            gdi32.SelectObject(hdc_mem, old_obj)
        if hbmp:
            gdi32.DeleteObject(hbmp)
        if hdc_mem:
            gdi32.DeleteDC(hdc_mem)
        user32.ReleaseDC(None, hdc_screen)


def encode_jpeg_bytes(
    bgra_bytes: bytes,
    width: int,
    height: int,
    max_width: int = 1280,
    quality: int = 68,
) -> bytes:
    """Encode raw top-down BGRA bytes into resized JPEG bytes using thread-safe QImage."""
    if not bgra_bytes or width <= 0 or height <= 0:
        return b""
    expected = width * height * 4
    if len(bgra_bytes) < expected:
        return b""

    img = QImage(bgra_bytes, width, height, width * 4, QImage.Format.Format_ARGB32)
    if img.isNull():
        return b""
    # Convert/detach before scaling so QImage owns its buffer safely.
    if width > max_width > 0:
        scaled = img.scaledToWidth(max_width, Qt.TransformationMode.FastTransformation)
    else:
        scaled = img.copy()

    qbuf = QBuffer()
    if not qbuf.open(QIODevice.OpenModeFlag.WriteOnly):
        return b""
    try:
        saved = scaled.save(qbuf, "JPEG", max(25, min(95, int(quality))))
        if not saved:
            return b""
        return bytes(qbuf.data().data())
    finally:
        qbuf.close()


def compute_region_signature(
    bgra_bytes: bytes,
    width: int,
    height: int,
    region: tuple[int, int, int, int] | None = None,
    grid_w: int = 12,
    grid_h: int = 8,
) -> tuple[int, ...]:
    """Compute a compact luminance signature for a rectangular patch of a BGRA frame."""
    if not bgra_bytes or width <= 0 or height <= 0:
        return ()
    if region is None:
        left, top, rw, rh = 0, 0, width, height
    else:
        left, top, rw, rh = region
        left = max(0, min(width - 1, int(left)))
        top = max(0, min(height - 1, int(top)))
        rw = max(1, min(width - left, int(rw)))
        rh = max(1, min(height - top, int(rh)))
    row_stride = width * 4
    if len(bgra_bytes) < width * height * 4:
        return ()
    sig: list[int] = []
    for gy in range(grid_h):
        y = top + ((gy * 2 + 1) * rh) // (grid_h * 2)
        y = min(height - 1, max(0, y))
        row_off = y * row_stride
        for gx in range(grid_w):
            x = left + ((gx * 2 + 1) * rw) // (grid_w * 2)
            x = min(width - 1, max(0, x))
            idx = row_off + x * 4
            b = bgra_bytes[idx]
            g = bgra_bytes[idx + 1]
            r = bgra_bytes[idx + 2]
            sig.append((r * 77 + g * 150 + b * 29) >> 8)
    return tuple(sig)


class ScreenPerceptionService:
    """Efficient live desktop capture, change detection, and adaptive continuous observation."""

    def __init__(
        self,
        *,
        max_width: int = 1280,
        jpeg_quality: int = 68,
        pixel_diff_threshold: int = 12,
        min_changed_ratio: float = 0.015,
        min_avg_diff: float = 2.0,
        active_interval_ms: int = 450,
        idle_interval_ms: int = 1800,
        use_stretch_blt: bool = True,
        frame_grabber: Callable[[], tuple[bytes, int, int]] | None = None,
        region_grabber: Callable[[tuple[int, int, int, int]], tuple[bytes, int, int]] | None = None,
        window_title_provider: Callable[[], str] | None = None,
        cursor_pos_provider: Callable[[], tuple[int, int]] | None = None,
        encoder: Callable[[bytes, int, int, int, int], bytes] | None = None,
    ) -> None:
        self._max_width = max(320, int(max_width))
        self._jpeg_quality = max(25, min(95, int(jpeg_quality)))
        self._pixel_diff_threshold = max(4, int(pixel_diff_threshold))
        self._min_changed_ratio = max(0.001, float(min_changed_ratio))
        self._min_avg_diff = max(0.5, float(min_avg_diff))
        self._active_interval_ms = max(120, int(active_interval_ms))
        self._idle_interval_ms = max(self._active_interval_ms, int(idle_interval_ms))
        self._use_stretch_blt = bool(use_stretch_blt)
        self._custom_frame_grabber = frame_grabber is not None
        self._frame_grabber = frame_grabber or (
            (lambda: capture_win32_screen(max_width=self._max_width))
            if self._use_stretch_blt
            else capture_win32_screen
        )
        self._region_grabber = region_grabber or (lambda reg: capture_win32_screen(region=reg))
        self._window_title_provider = window_title_provider or get_win32_active_window_title
        self._cursor_pos_provider = cursor_pos_provider or get_win32_cursor_pos
        self._encoder = encoder or encode_jpeg_bytes
        self._logger = get_logger("screen_perception")

        self._lock = threading.RLock()
        self._frame_seq = 0
        self._last_frame: ScreenFrame | None = None
        self._last_encoded_frame: ScreenFrame | None = None
        self._last_raw_bgra: bytes = b""
        self._last_raw_dims: tuple[int, int] = (0, 0)
        self._frames_captured = 0
        self._frames_changed = 0
        self._frames_skipped = 0
        self._total_capture_ms = 0.0
        self._total_diff_ms = 0.0
        self._total_encode_ms = 0.0
        self._encode_count = 0
        self._last_change_score = 0.0
        self._current_interval_ms = self._active_interval_ms
        self._action_boost_until = 0.0

        self._obs_thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._paused = False
        self._on_change_cb: Callable[[ScreenFrame], None] | None = None

    @property
    def last_frame(self) -> ScreenFrame | None:
        with self._lock:
            return self._last_frame

    @property
    def is_observing(self) -> bool:
        return self._obs_thread is not None and self._obs_thread.is_alive()

    def reset_baseline(self) -> None:
        """Force the next capture to be treated as changed and encoded freshly."""
        with self._lock:
            self._last_frame = None
            self._last_encoded_frame = None
            self._current_interval_ms = self._active_interval_ms

    def notify_action_performed(self, boost_seconds: float = 2.5) -> None:
        """Temporarily increase observation frequency right after ORBIT executes an action."""
        with self._lock:
            self._action_boost_until = max(self._action_boost_until, time.monotonic() + max(0.3, boost_seconds))
            self._current_interval_ms = self._active_interval_ms
        self._wake_event.set()

    def set_adaptive_quality(self, changing_rapidly: bool) -> tuple[int, int]:
        """Adjust target image size and JPEG quality based on motion density."""
        if changing_rapidly:
            self._max_width = min(self._max_width, 1024)
            self._jpeg_quality = min(self._jpeg_quality, 60)
        else:
            self._max_width = 1280
            self._jpeg_quality = 68
        return self._max_width, self._jpeg_quality

    def capture_frame(
        self,
        *,
        force_encode: bool = False,
        reason: str = "poll",
    ) -> ScreenFrame:
        """Capture one desktop frame, detect change, and JPEG-encode ONLY if changed or forced."""
        t_cap0 = time.perf_counter()
        raw_bytes, width, height = self._frame_grabber()
        capture_ms = (time.perf_counter() - t_cap0) * 1000.0
        active_win = self._window_title_provider()
        cursor_pos = self._cursor_pos_provider()
        now = time.monotonic()

        if not raw_bytes or width <= 0 or height <= 0:
            with self._lock:
                self._frame_seq += 1
                seq = self._frame_seq
                skipped = self._frames_skipped
            return ScreenFrame(
                frame_id=seq,
                timestamp=now,
                width=0,
                height=0,
                active_window=active_win,
                cursor_pos=cursor_pos,
                changed=False,
                change_score=0.0,
                max_tile_diff=0,
                avg_diff=0.0,
                dhash=0,
                signature=(),
                image_bytes=b"",
                capture_ms=round(capture_ms, 2),
                diff_ms=0.0,
                encode_ms=0.0,
                skipped_unchanged_total=skipped,
                reason=reason or "empty_capture",
            )

        t_diff0 = time.perf_counter()
        sig, dhash = compute_grid_signature(raw_bytes, width, height)
        with self._lock:
            prev = self._last_frame
            if prev is None or not prev.signature:
                avg_diff, max_diff, changed_ratio, hamming = 255.0, 255, 1.0, 64
                changed = True
            else:
                avg_diff, max_diff, changed_ratio, hamming = compare_signatures(
                    prev.signature, sig, prev.dhash, dhash, self._pixel_diff_threshold
                )
                window_changed = bool(active_win and active_win != prev.active_window)
                changed = (
                    window_changed
                    or changed_ratio >= self._min_changed_ratio
                    or avg_diff >= self._min_avg_diff
                    or hamming >= 4
                )
        diff_ms = (time.perf_counter() - t_diff0) * 1000.0

        encode_ms = 0.0
        img_bytes = b""
        should_encode = changed or force_encode or (self._last_encoded_frame is None)
        if should_encode:
            target_w = self._max_width
            target_q = self._jpeg_quality
            if changed_ratio > 0.35:
                # Slightly tighter payload during heavy scrolling/video motion
                target_w = min(target_w, 1024)
                target_q = min(target_q, 60)
            t_enc0 = time.perf_counter()
            img_bytes = self._encoder(raw_bytes, width, height, target_w, target_q)
            encode_ms = (time.perf_counter() - t_enc0) * 1000.0

        with self._lock:
            self._frame_seq += 1
            seq = self._frame_seq
            self._frames_captured += 1
            self._total_capture_ms += capture_ms
            self._total_diff_ms += diff_ms
            if encode_ms > 0.0 or should_encode:
                self._total_encode_ms += encode_ms
                self._encode_count += 1
            if changed:
                self._frames_changed += 1
                self._current_interval_ms = self._active_interval_ms
            else:
                self._frames_skipped += 1
                if now >= self._action_boost_until:
                    self._current_interval_ms = min(
                        self._idle_interval_ms,
                        int(self._current_interval_ms * 1.45),
                    )
            self._last_change_score = round(changed_ratio, 4)

            if self._custom_frame_grabber:
                scr_w, scr_h = width, height
            else:
                disp = get_win32_display_info()
                scr_w = int(disp.get("width") or width)
                scr_h = int(disp.get("height") or height)

            frame = ScreenFrame(
                frame_id=seq,
                timestamp=now,
                width=width,
                height=height,
                active_window=active_win,
                cursor_pos=cursor_pos,
                changed=changed,
                change_score=round(changed_ratio, 4),
                max_tile_diff=max_diff,
                avg_diff=round(avg_diff, 2),
                dhash=dhash,
                signature=sig,
                image_bytes=img_bytes,
                capture_ms=round(capture_ms, 2),
                diff_ms=round(diff_ms, 2),
                encode_ms=round(encode_ms, 2),
                skipped_unchanged_total=self._frames_skipped,
                reason=reason,
                screen_width=scr_w,
                screen_height=scr_h,
            )
            self._last_frame = frame
            self._last_raw_bgra = raw_bytes
            self._last_raw_dims = (width, height)
            if img_bytes:
                self._last_encoded_frame = frame
            return frame

    def get_last_raw_bgra(self) -> tuple[bytes, int, int]:
        """Return the most recently captured raw BGRA frame buffer and its pixel dimensions."""
        with self._lock:
            return self._last_raw_bgra, self._last_raw_dims[0], self._last_raw_dims[1]

    def capture_region(self, region: tuple[int, int, int, int]) -> tuple[bytes, int, int, float]:
        """Capture a small screen region (left, top, width, height) in ~14-21ms without JPEG encoding."""
        t0 = time.perf_counter()
        raw, rw, rh = self._region_grabber(region)
        ms = (time.perf_counter() - t0) * 1000.0
        return raw, rw, rh, round(ms, 2)

    def capture_region_signature(self, region: tuple[int, int, int, int]) -> tuple[tuple[int, ...], float]:
        """Capture a local screen region and return (luminance_signature, elapsed_ms)."""
        raw, rw, rh, ms = self.capture_region(region)
        if not raw or rw <= 0 or rh <= 0:
            return (), ms
        return compute_region_signature(raw, rw, rh), ms

    def has_screen_changed_since(
        self,
        baseline: ScreenFrame | None,
        *,
        min_changed_ratio: float | None = None,
    ) -> tuple[bool, ScreenFrame]:
        """Observe current screen and report whether meaningful change occurred relative to baseline."""
        fresh = self.capture_frame(force_encode=False, reason="verify")
        if baseline is None or not baseline.signature:
            return fresh.width > 0, fresh
        if fresh.active_window and fresh.active_window != baseline.active_window:
            return True, fresh
        avg_diff, _max_diff, ratio, hamming = compare_signatures(
            baseline.signature, fresh.signature, baseline.dhash, fresh.dhash, self._pixel_diff_threshold
        )
        threshold = self._min_changed_ratio if min_changed_ratio is None else min_changed_ratio
        changed = ratio >= threshold or avg_diff >= self._min_avg_diff or hamming >= 3
        return changed, fresh

    def get_last_encoded_image(self) -> tuple[bytes, str] | None:
        """Return the most recently encoded JPEG frame bytes and MIME type when available."""
        with self._lock:
            if self._last_encoded_frame is not None and self._last_encoded_frame.image_bytes:
                return self._last_encoded_frame.image_bytes, self._last_encoded_frame.mime_type
        return None

    def metrics(self) -> PerceptionMetrics:
        with self._lock:
            n = max(1, self._frames_captured)
            ne = max(1, self._encode_count)
            return PerceptionMetrics(
                frames_captured=self._frames_captured,
                frames_changed=self._frames_changed,
                frames_skipped=self._frames_skipped,
                avg_capture_ms=round(self._total_capture_ms / n, 2),
                avg_diff_ms=round(self._total_diff_ms / n, 2),
                avg_encode_ms=round(self._total_encode_ms / ne, 2) if self._encode_count else 0.0,
                last_change_score=self._last_change_score,
                current_interval_ms=self._current_interval_ms,
                observing=self.is_observing,
            )

    def start_observation(self, on_change: Callable[[ScreenFrame], None] | None = None) -> None:
        """Start continuous adaptive desktop observation on a daemon background thread."""
        if self.is_observing:
            if on_change is not None:
                self._on_change_cb = on_change
            self._paused = False
            self._wake_event.set()
            return
        self._on_change_cb = on_change
        self._paused = False
        self._stop_event.clear()
        self._wake_event.clear()
        thr = threading.Thread(target=self._observation_loop, name="orbit-screen-perception", daemon=True)
        self._obs_thread = thr
        thr.start()
        self._logger.info(
            "Started live desktop perception (active=%dms, idle=%dms, max_width=%d).",
            self._active_interval_ms,
            self._idle_interval_ms,
            self._max_width,
        )

    def pause_observation(self) -> None:
        self._paused = True

    def resume_observation(self) -> None:
        self._paused = False
        self._wake_event.set()

    def stop_observation(self, timeout_sec: float = 1.5) -> None:
        self._stop_event.set()
        self._wake_event.set()
        thr = self._obs_thread
        if thr is not None and thr.is_alive() and thr is not threading.current_thread():
            thr.join(timeout=timeout_sec)
        self._obs_thread = None

    def _observation_loop(self) -> None:
        while not self._stop_event.is_set():
            if not self._paused:
                try:
                    frame = self.capture_frame(force_encode=False, reason="continuous")
                    if frame.changed and self._on_change_cb is not None:
                        self._on_change_cb(frame)
                except Exception as exc:
                    self._logger.debug("Screen perception poll error: %s", exc)

            with self._lock:
                wait_s = self._current_interval_ms / 1000.0
            self._wake_event.wait(timeout=wait_s)
            self._wake_event.clear()
