"""Quick Actions shortcut bar for safe Windows desktop operations."""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QFrame, QGridLayout, QLabel, QPushButton, QVBoxLayout, QWidget

QUICK_ACTIONS = [
    ("open_chrome", "Open Chrome", "Launch Google Chrome explicitly"),
    ("open_browser", "Open Browser", "Open default Windows web browser"),
    ("open_explorer", "Open File Explorer", "Open Windows File Explorer"),
    ("open_vscode", "Open VS Code", "Launch Visual Studio Code"),
    ("take_screenshot", "Take Screenshot", "Capture screen to ORBIT AI screenshots folder"),
    ("system_info", "System Information", "Inspect live Windows hardware & runtime info"),
]


class QuickActionsWidget(QFrame):
    """Dashboard shortcut grid triggering allow-listed Windows quick actions."""

    action_triggered = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("PanelCard")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(10)

        header = QLabel("QUICK ACTIONS")
        header.setObjectName("SectionHeader")
        layout.addWidget(header)

        grid = QGridLayout()
        grid.setSpacing(8)
        self._buttons: dict[str, QPushButton] = {}

        for index, (action_id, label, tooltip) in enumerate(QUICK_ACTIONS):
            btn = QPushButton(label)
            btn.setObjectName("QuickActionButton")
            btn.setToolTip(tooltip)
            btn.clicked.connect(lambda _checked=False, aid=action_id: self.action_triggered.emit(aid))
            self._buttons[action_id] = btn
            row, col = divmod(index, 2)
            # Span last button evenly if odd count
            if index == len(QUICK_ACTIONS) - 1 and len(QUICK_ACTIONS) % 2 == 1:
                grid.addWidget(btn, row, 0, 1, 2)
            else:
                grid.addWidget(btn, row, col)

        layout.addLayout(grid)

    def get_button(self, action_id: str) -> QPushButton | None:
        """Return a quick-action button by action identifier."""
        return self._buttons.get(action_id)
