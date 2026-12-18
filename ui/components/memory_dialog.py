"""Long-term memory inspection, editing, and deletion dialog for ORBIT AI."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from core.app_controller import AppController
from ui.theme import PALETTE, build_stylesheet


class MemoryManagerDialog(QDialog):
    """Allows the user to inspect, add, edit, and delete persisted ORBIT AI memories."""

    def __init__(self, controller: AppController, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.controller = controller
        self.setWindowTitle("ORBIT AI — Long-Term Memory Manager")
        self.resize(620, 440)
        self.setStyleSheet(build_stylesheet(controller.settings.theme))

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)

        header = QLabel("USER-APPROVED LONG-TERM MEMORIES")
        header.setObjectName("SectionHeader")
        layout.addWidget(header)

        subtitle = QLabel(
            "Memories listed below are stored locally in SQLite and shared with ORBIT AI when memory is enabled. "
            "Passwords, tokens, and API keys are automatically blocked."
        )
        subtitle.setObjectName("SecondaryText")
        subtitle.setWordWrap(True)
        layout.addWidget(subtitle)

        self.list_widget = QListWidget()
        self.list_widget.setObjectName("ActivityList")
        self.list_widget.setWordWrap(True)
        layout.addWidget(self.list_widget, stretch=1)

        btn_row = QHBoxLayout()
        self.add_btn = QPushButton("Add Memory")
        self.add_btn.setObjectName("PrimaryButton")
        self.add_btn.clicked.connect(self._add_memory)

        self.edit_btn = QPushButton("Edit Selected")
        self.edit_btn.setObjectName("SecondaryIconButton")
        self.edit_btn.clicked.connect(self._edit_selected)

        self.delete_btn = QPushButton("Delete Selected")
        self.delete_btn.setObjectName("DangerOutlineButton")
        self.delete_btn.clicked.connect(self._delete_selected)

        self.clear_btn = QPushButton("Clear All")
        self.clear_btn.setObjectName("DangerOutlineButton")
        self.clear_btn.clicked.connect(self._clear_all)

        self.close_btn = QPushButton("Close")
        self.close_btn.setObjectName("SecondaryIconButton")
        self.close_btn.clicked.connect(self.accept)

        btn_row.addWidget(self.add_btn)
        btn_row.addWidget(self.edit_btn)
        btn_row.addWidget(self.delete_btn)
        btn_row.addWidget(self.clear_btn)
        btn_row.addStretch(1)
        btn_row.addWidget(self.close_btn)
        layout.addLayout(btn_row)

        self.refresh()

    def refresh(self) -> None:
        self.list_widget.clear()
        memories = self.controller.list_memories()
        if not memories:
            placeholder = QListWidgetItem("No saved memories yet.")
            placeholder.setFlags(Qt.ItemFlag.NoItemFlags)
            self.list_widget.addItem(placeholder)
            return

        for mem in memories:
            item = QListWidgetItem(f"[{mem.category}] {mem.content}")
            item.setData(Qt.ItemDataRole.UserRole, mem.id)
            item.setData(Qt.ItemDataRole.UserRole + 1, mem.content)
            item.setData(Qt.ItemDataRole.UserRole + 2, mem.category)
            self.list_widget.addItem(item)

    def _selected_memory(self) -> tuple[int, str, str] | None:
        item = self.list_widget.currentItem()
        if item is None:
            return None
        mem_id = item.data(Qt.ItemDataRole.UserRole)
        if mem_id is None:
            return None
        return (
            int(mem_id),
            str(item.data(Qt.ItemDataRole.UserRole + 1) or ""),
            str(item.data(Qt.ItemDataRole.UserRole + 2) or "general"),
        )

    def _add_memory(self) -> None:
        text, ok = QInputDialog.getText(self, "Add Memory", "Fact or preference for ORBIT AI:")
        if not ok or not text.strip():
            return
        try:
            self.controller.add_user_memory(text.strip(), category="general")
            self.refresh()
        except ValueError as exc:
            QMessageBox.warning(self, "Memory Blocked", str(exc))

    def _edit_selected(self) -> None:
        selected = self._selected_memory()
        if selected is None:
            return
        mem_id, old_text, category = selected
        new_text, ok = QInputDialog.getText(self, "Edit Memory", "Update memory text:", text=old_text)
        if not ok or not new_text.strip():
            return
        try:
            self.controller.update_user_memory(mem_id, new_text.strip(), category=category)
            self.refresh()
        except ValueError as exc:
            QMessageBox.warning(self, "Memory Blocked", str(exc))

    def _delete_selected(self) -> None:
        selected = self._selected_memory()
        if selected is None:
            return
        mem_id, content, _ = selected
        reply = QMessageBox.question(
            self,
            "Delete Memory",
            f"Delete this memory?\n\n{content}",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            self.controller.delete_user_memory(mem_id)
            self.refresh()

    def _clear_all(self) -> None:
        if not self.controller.list_memories():
            return
        reply = QMessageBox.question(
            self,
            "Clear All Memories",
            "Delete ALL saved long-term memories from local SQLite storage?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            self.controller.clear_all_memories()
            self.refresh()
