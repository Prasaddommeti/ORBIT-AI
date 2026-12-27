"""Branded startup splash screen using the official ORBIT AI logo."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPixmap
from PySide6.QtWidgets import QApplication, QSplashScreen

from config.settings import APP_TAGLINE, APP_VERSION
from ui.theme import BRAND_BLACK, BRAND_GOLD, BRAND_PURPLE, BRAND_WHITE


class OrbitSplashScreen(QSplashScreen):
    """Startup splash screen showcasing the official black, white, purple & gold ORBIT AI logo."""

    def __init__(self, assets_dir: Path, version: str = APP_VERSION, tagline: str = APP_TAGLINE) -> None:
        self._version = version
        self._tagline = tagline
        self._status_text = "Starting ORBIT AI..."
        self._progress = 0.0

        splash_path = assets_dir / "images" / "orbit_logo_splash.png"
        if splash_path.exists():
            pixmap = QPixmap(str(splash_path))
        else:
            pixmap = QPixmap(720, 400)
            pixmap.fill(QColor(BRAND_BLACK))

        super().__init__(
            pixmap,
            Qt.WindowType.SplashScreen
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, False)
        self.setFixedSize(pixmap.size())

    def set_status(self, message: str, progress: float = 0.0) -> None:
        """Update splash status message and progress bar fraction (0.0 to 1.0)."""
        self._status_text = message
        self._progress = max(0.0, min(1.0, float(progress)))
        self.repaint()
        app = QApplication.instance()
        if app is not None:
            app.processEvents()

    def drawContents(self, painter: QPainter) -> None:  # noqa: N802
        """Render subtle tagline, version, status text, and purple-to-gold progress bar."""
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        w = self.width()
        h = self.height()

        # Subtle purple-to-gold outer border
        painter.setPen(QColor(129, 52, 154, 150))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(0, 0, w - 1, h - 1)

        # Version pill top-right
        ver_font = QFont("Segoe UI", 9, QFont.Weight.DemiBold)
        painter.setFont(ver_font)
        painter.setPen(QColor(BRAND_GOLD))
        painter.drawText(
            QRect(0, 18, w - 26, 22),
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            f"v{self._version}",
        )

        # Tagline centered below logo
        tag_font = QFont("Segoe UI", 11, QFont.Weight.Normal)
        painter.setFont(tag_font)
        painter.setPen(QColor(BRAND_WHITE))
        painter.drawText(QRect(40, h - 102, w - 80, 26), Qt.AlignmentFlag.AlignCenter, self._tagline)

        # Status text bottom-left
        status_font = QFont("Segoe UI", 9, QFont.Weight.Medium)
        painter.setFont(status_font)
        painter.setPen(QColor(226, 220, 232))
        painter.drawText(
            QRect(60, h - 46, w - 120, 22),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            self._status_text,
        )

        # Progress bar track + purple->gold gradient fill
        bar_x, bar_y, bar_w, bar_h = 60, h - 63, w - 120, 4
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(255, 255, 255, 38))
        painter.drawRoundedRect(bar_x, bar_y, bar_w, bar_h, 2, 2)
        if self._progress > 0.0:
            fill_w = max(8, int(round(bar_w * self._progress)))
            grad = QLinearGradient(bar_x, 0, bar_x + bar_w, 0)
            grad.setColorAt(0.0, QColor(BRAND_PURPLE))
            grad.setColorAt(1.0, QColor(BRAND_GOLD))
            painter.setBrush(grad)
            painter.drawRoundedRect(bar_x, bar_y, fill_w, bar_h, 2, 2)
