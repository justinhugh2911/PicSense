"""
文件属性对话框
==============

在预览/失败列表里直接改文件名、修改时间与创建时间，不用离开程序。

设计约定：
* 对话框**只负责收集用户输入**，不直接动文件 —— 改名要同步 `date_files.json`，
  这些副作用由主窗口决定，避免 GUI 与业务层出现第二套改名逻辑。
* 创建时间的可编辑性由 :func:`platform_utils.supports_creation_time` 决定：
  Windows 可以真正修改；POSIX 的 ``ctime`` 由内核维护，界面上明确置灰并说明原因。
* 输入的文件名会先过 :func:`platform_utils.sanitize_filename`，非法字符当场提示。
"""

from __future__ import annotations

import logging
import os
from typing import Callable, Dict, Optional

from PySide6.QtCore import QDateTime, Qt
from PySide6.QtWidgets import (
    QDateTimeEdit,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
)

from infra import platform_utils
logger = logging.getLogger(__name__)


def _to_qdatetime(timestamp: float) -> QDateTime:
    """Unix 时间戳 → QDateTime（本地时区）。"""
    return QDateTime.fromSecsSinceEpoch(int(timestamp))


def _from_qdatetime(editor: QDateTimeEdit) -> float:
    """QDateTime → Unix 时间戳（秒）。"""
    return float(editor.dateTime().toSecsSinceEpoch())


class FilePropertiesDialog(QDialog):
    """
    文件属性编辑对话框。

    用法::

        dialog = FilePropertiesDialog(parent, path, get_text)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            changes = dialog.changes()      # {'name':..., 'mtime':..., 'atime':..., 'creation':...}
    """

    def __init__(self, parent, file_path: str, get_text: Callable[[str], str]):
        super().__init__(parent)
        self._path = str(file_path)
        self._text = get_text
        self._original_name = os.path.basename(self._path)
        self._creation_supported = platform_utils.supports_creation_time()

        self.setWindowTitle(self._text("file_properties"))
        self.resize(520, 320)

        self.name_edit = QLineEdit(self._original_name)
        self.size_label = QLabel("-")
        self.path_label = QLabel(self._path)
        self.path_label.setWordWrap(True)
        self.path_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        self.mtime_edit = QDateTimeEdit()
        self.mtime_edit.setDisplayFormat("yyyy-MM-dd HH:mm:ss")
        self.mtime_edit.setCalendarPopup(True)

        self.atime_edit = QDateTimeEdit()
        self.atime_edit.setDisplayFormat("yyyy-MM-dd HH:mm:ss")
        self.atime_edit.setCalendarPopup(True)

        self.ctime_edit = QDateTimeEdit()
        self.ctime_edit.setDisplayFormat("yyyy-MM-dd HH:mm:ss")
        self.ctime_edit.setCalendarPopup(True)

        self.hint_label = QLabel("")
        self.hint_label.setStyleSheet("color: #b06000;")

        # 创建时间在不支持的平台上置灰并说明
        if not self._creation_supported:
            self.ctime_edit.setEnabled(False)
            self.ctime_edit.setToolTip(self._text("creation_not_supported"))

        self._ok_button = None
        self._build_layout()
        self._load_times()

    # ------------------------------------------------------------------ #
    # 布局
    # ------------------------------------------------------------------ #
    def _build_layout(self) -> None:
        form = QFormLayout()
        form.addRow(self._text("file_name"), self.name_edit)
        form.addRow(self._text("file_size"), self.size_label)
        form.addRow(self._text("full_path"), self.path_label)
        form.addRow(self._text("modified_time"), self.mtime_edit)
        form.addRow(self._text("accessed_time"), self.atime_edit)
        form.addRow(self._text("created_time"), self.ctime_edit)

        reveal_btn = QPushButton(self._text("reveal_in_folder"))
        reveal_btn.clicked.connect(self._reveal)
        reveal_row = QHBoxLayout()
        reveal_row.addWidget(reveal_btn)
        reveal_row.addStretch()

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText(self._text("apply"))
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(self._text("cancel"))
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        self._ok_button = buttons.button(QDialogButtonBox.StandardButton.Ok)

        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addLayout(reveal_row)
        layout.addWidget(self.hint_label)
        layout.addStretch()
        layout.addWidget(buttons)

    # ------------------------------------------------------------------ #
    # 数据
    # ------------------------------------------------------------------ #
    def _load_times(self) -> None:
        try:
            times = platform_utils.get_file_times(self._path)
        except OSError as exc:
            self.hint_label.setText(f"{self._text('time_update_failed')}{exc}")
            if self._ok_button is not None:
                self._ok_button.setEnabled(False)
            return

        self.mtime_edit.setDateTime(_to_qdatetime(times["mtime"]))
        self.atime_edit.setDateTime(_to_qdatetime(times["atime"]))
        self.ctime_edit.setDateTime(_to_qdatetime(times["ctime"]))
        self.size_label.setText(self._format_size(times["size"]))

    @staticmethod
    def _format_size(size: float) -> str:
        for unit in ("B", "KB", "MB", "GB", "TB"):
            if size < 1024:
                return f"{size:.1f} {unit}" if unit != "B" else f"{int(size)} B"
            size /= 1024
        return f"{size:.1f} PB"

    # ------------------------------------------------------------------ #
    # 交互
    # ------------------------------------------------------------------ #
    def _reveal(self) -> None:
        ok, error = platform_utils.reveal_in_file_manager(self._path)
        if not ok:
            self.hint_label.setText(error)

    def _on_accept(self) -> None:
        """校验输入；不合法就留在对话框里继续改。"""
        name = self.name_edit.text().strip()
        if not name:
            self.hint_label.setText(self._text("name_invalid"))
            return
        safe = platform_utils.sanitize_filename(name)
        if safe != name:
            # 自动清洗后回填，让用户看到实际会用的名字
            self.name_edit.setText(safe)
            self.hint_label.setText(self._text("name_sanitized"))
            return
        if not self._creation_supported:
            self.hint_label.setText(self._text("creation_not_supported"))
        self.accept()

    # ------------------------------------------------------------------ #
    # 结果
    # ------------------------------------------------------------------ #
    def changes(self) -> Dict[str, Optional[float]]:
        """返回用户修改的内容（未变化的项为 None）。"""
        try:
            original = platform_utils.get_file_times(self._path)
        except OSError:
            original = {"mtime": None, "atime": None, "ctime": None}

        def diff(current: float, original_value: Optional[float]) -> Optional[float]:
            if original_value is None:
                return current
            return current if abs(current - original_value) >= 1 else None

        new_name = self.name_edit.text().strip()
        return {
            "name": new_name if new_name and new_name != self._original_name else None,
            "mtime": diff(_from_qdatetime(self.mtime_edit), original.get("mtime")),
            "atime": diff(_from_qdatetime(self.atime_edit), original.get("atime")),
            "creation": (diff(_from_qdatetime(self.ctime_edit), original.get("ctime"))
                         if self._creation_supported else None),
        }

