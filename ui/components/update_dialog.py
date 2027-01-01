"""In-app update notification dialog for ORBIT AI."""

from __future__ import annotations

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from config.settings import APP_NAME
from services.update_service import UpdateCheckResult
from ui.theme import BRAND_BLACK, BRAND_GOLD, BRAND_PURPLE, BRAND_WHITE, PALETTE, build_stylesheet


class UpdateAvailableDialog(QDialog):
    """Branded non-intrusive update prompt showing release notes, progress, and safe action choices."""

    ACTION_DOWNLOAD = "download"
    ACTION_REMIND_LATER = "remind_later"
    ACTION_SKIP = "skip"
    ACTION_DISMISS = "dismiss"

    def __init__(
        self,
        result: UpdateCheckResult,
        theme: str = "orbit_obsidian",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.result_info = result
        self.user_action = self.ACTION_DISMISS

        self.setWindowTitle(f"{APP_NAME} — Update Available (v{result.latest_version})")
        self.setMinimumSize(560, 440)
        self.resize(600, 490)
        self.setStyleSheet(build_stylesheet(theme))

        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 18, 20, 18)
        outer.setSpacing(12)

        banner = QFrame()
        banner.setStyleSheet(
            f"QFrame {{ background-color: {BRAND_BLACK}; border: 1px solid {BRAND_PURPLE}; border-radius: 12px; }}"
        )
        b_layout = QVBoxLayout(banner)
        b_layout.setContentsMargins(16, 14, 16, 14)
        b_layout.setSpacing(4)

        source_label = "Update Manifest" if getattr(result, "source", "github") == "manifest" else "GitHub Releases"
        title_lbl = QLabel(f"New {APP_NAME} Update Available: v{result.latest_version}")
        title_lbl.setStyleSheet(f"color: {BRAND_GOLD}; font-size: 16px; font-weight: 700; background: transparent;")
        size_mb = f"  •  {result.asset_size / (1024 * 1024):.1f} MB" if result.asset_size > 0 else ""
        sub_lbl = QLabel(
            f"Installed: v{result.current_version}  →  Available: v{result.latest_version}"
            + (f"  •  {result.asset_name}" if result.asset_name else "")
            + size_mb
            + f"  •  {source_label}"
        )
        sub_lbl.setStyleSheet(f"color: {BRAND_WHITE}; font-size: 12px; background: transparent;")
        sub_lbl.setWordWrap(True)
        b_layout.addWidget(title_lbl)
        b_layout.addWidget(sub_lbl)
        outer.addWidget(banner)

        notes_heading = QLabel("RELEASE NOTES")
        notes_heading.setObjectName("SectionHeader")
        outer.addWidget(notes_heading)

        self.notes_view = QTextBrowser()
        self.notes_view.setOpenExternalLinks(True)
        body_md = result.release_notes.strip() or "See the official release page for full release notes."
        self.notes_view.setMarkdown(f"### {result.release_name or 'v' + result.latest_version}\n\n{body_md}")
        outer.addWidget(self.notes_view, stretch=1)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setVisible(False)
        outer.addWidget(self.progress_bar)

        has_sha = len((result.expected_sha256 or "").strip()) == 64
        can_auto_download = bool(result.asset_url) and has_sha
        safety_text = (
            f"SHA-256 verified update ({result.expected_sha256[:12]}...). "
            "Automatic backup & rollback protect your installation. SQLite data, settings, and Credential Manager entries are preserved."
            if can_auto_download
            else "No published SHA-256 digest found — automatic download is blocked for safety."
        )
        self.safety_lbl = QLabel(safety_text)
        self.safety_lbl.setStyleSheet(f"color: {PALETTE['text_muted']}; font-size: 11px;")
        self.safety_lbl.setWordWrap(True)
        outer.addWidget(self.safety_lbl)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)

        self.skip_btn = QPushButton("Skip Version")
        self.skip_btn.setObjectName("SecondaryIconButton")
        self.skip_btn.clicked.connect(self._on_skip)

        self.remind_btn = QPushButton("Remind Me Later")
        self.remind_btn.setObjectName("SecondaryIconButton")
        self.remind_btn.clicked.connect(self._on_remind_later)

        self.open_page_btn = QPushButton("Open Releases Page")
        self.open_page_btn.setObjectName("SecondaryIconButton")
        self.open_page_btn.setEnabled(bool(result.release_url))
        self.open_page_btn.clicked.connect(self._on_open_page)

        self.download_btn = QPushButton("Update Now")
        self.download_btn.setObjectName("PrimaryButton")
        self.download_btn.setEnabled(can_auto_download)
        self.download_btn.clicked.connect(self._on_download)

        btn_row.addWidget(self.skip_btn)
        btn_row.addWidget(self.remind_btn)
        btn_row.addWidget(self.open_page_btn)
        btn_row.addStretch(1)
        btn_row.addWidget(self.download_btn)
        outer.addLayout(btn_row)

    def set_progress(self, pct: int) -> None:
        self.progress_bar.setVisible(True)
        self.progress_bar.setValue(max(0, min(100, int(pct))))

    def _on_download(self) -> None:
        self.user_action = self.ACTION_DOWNLOAD
        self.accept()

    def _on_remind_later(self) -> None:
        self.user_action = self.ACTION_REMIND_LATER
        self.reject()

    def _on_skip(self) -> None:
        self.user_action = self.ACTION_SKIP
        self.reject()

    def _on_open_page(self) -> None:
        if self.result_info.release_url:
            QDesktopServices.openUrl(QUrl(self.result_info.release_url))
