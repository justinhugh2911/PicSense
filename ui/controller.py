"""
GUI控制器 - 协调UI和业务逻辑
职责：处理用户交互、调用业务服务、更新UI状态

注意（历史 bug）：
    这里曾经用下拉框的**显示文案**去匹配 ``['copy','move','link']``，
    而文案是本地化的（"复制/移动/链接"），导致永远匹配失败、
    操作类型静默退化为配置文件里的值。现在统一使用
    :mod:`operations` 的索引↔标识符映射。
"""
import logging
import os
import threading

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QFileDialog, QMessageBox

from infra import platform_utils
from infra.operations import (
    DEFAULT_EXIST_ACTION,
    DEFAULT_OPERATION,
    exist_action_from_index,
    operation_from_index,
)

logger = logging.getLogger(__name__)


class GUIController(QObject):
    """GUI控制器 - 连接UI和业务逻辑"""
    
    # 信号定义
    progress_updated = Signal(int, int, str)  # position, total, message
    work_finished = Signal(object)  # result
    work_error = Signal(str)  # error message
    log_message = Signal(str)  # log text
    
    def __init__(self, business_service, ui_instance):
        """
        初始化控制器
        
        参数:
            business_service: 业务服务实例
            ui_instance: UI界面对象
        """
        super().__init__()
        self.business_service = business_service
        self.ui = ui_instance
        self.worker_thread = None

    # ------------------------------------------------------------------ #
    # 内部工具
    # ------------------------------------------------------------------ #
    def _text(self, key: str, fallback: str = "") -> str:
        """安全地取界面文案（UI 对象未提供 _get_text 时回落到 fallback）。"""
        getter = getattr(self.ui, "_get_text", None)
        if callable(getter):
            try:
                return getter(key)
            except Exception:  # noqa: BLE001
                pass
        return fallback or key

    def _current_operation(self) -> str:
        """从界面读取当前操作类型（索引优先，文案兜底）。"""
        combo = getattr(self.ui, "operation_combo", None)
        if combo is None or combo.count() == 0:
            return DEFAULT_OPERATION
        return operation_from_index(combo.currentIndex(), DEFAULT_OPERATION)

    def _current_exist_action(self) -> str:
        """从界面读取当前同名文件处理方式。"""
        combo = getattr(self.ui, "exist_action_combo", None)
        if combo is None or combo.count() == 0:
            return DEFAULT_EXIST_ACTION
        return exist_action_from_index(combo.currentIndex(), DEFAULT_EXIST_ACTION)

    def _is_busy(self) -> bool:
        worker = self.worker_thread
        return bool(worker and worker.is_alive())

    def is_busy(self) -> bool:
        """是否有后台任务在运行（主窗口关闭前用它决定是否允许退出）。"""
        return self._is_busy()

    def wait_for_worker(self, timeout: float = 0.0) -> bool:
        """
        等待后台任务结束。

        参数:
            timeout: 最长等待秒数

        返回:
            True 表示已结束（可以安全退出）
        """
        worker = self.worker_thread
        if worker is None:
            return True
        worker.join(timeout if timeout > 0 else None)
        return not worker.is_alive()

    def _start_worker(self, target, args) -> bool:
        """
        启动后台线程；已有任务在跑时拒绝（防止重复点击并发同一批文件）。

        返回:
            是否成功启动
        """
        if self._is_busy():
            logger.warning("上一次任务仍在运行，忽略本次请求")
            return False
        # daemon=True 让用户强制结束进程时不会被卡住；正常运行时应由主窗口的
        # closeEvent 阻止"任务进行中关窗"，避免在文件搬运中途被杀进程。
        self.worker_thread = threading.Thread(target=target, args=args, daemon=True)
        self.worker_thread.start()
        return True

    # ------------------------------------------------------------------ #
    # 目录/文件选择
    # ------------------------------------------------------------------ #
    def browse_source_dir(self):
        """浏览源目录"""
        directory = QFileDialog.getExistingDirectory(
            self.ui, 
            self._text("source_dir", "选择源目录")
        )
        if directory:
            self.ui.source_dir_input.setText(directory)
    
    def browse_output_dir(self):
        """浏览输出目录"""
        directory = QFileDialog.getExistingDirectory(
            self.ui,
            self._text("output_dir", "选择输出目录")
        )
        if directory:
            self.ui.output_dir_input.setText(directory)
    
    def browse_error_file(self):
        """浏览错误文件"""
        initial_dir = self.ui.output_dir_input.text() if self.ui.output_dir_input.text() else ""
        error_file, _ = QFileDialog.getOpenFileName(
            self.ui,
            self._text("select_error_file", "选择错误文件"),
            initial_dir,
            f"{self._text('json_files', 'JSON')} (*.json);;{self._text('all_files', '所有文件')} (*.*)"
        )
        
        if not error_file or not os.path.exists(error_file):
            return
        
        try:
            failed_images = self.business_service.load_error_file(error_file)
            
            if not failed_images:
                QMessageBox.information(
                    self.ui,
                    self._text("info", "信息"),
                    "没有找到失败的图片文件"
                )
                return
            
            sorted_images = self.business_service.sort_files_by_pattern(failed_images)
            
            self.ui.failed_images_list = sorted_images
            self.ui.failed_listbox.clear()
            for display_name, _ in sorted_images:
                self.ui.failed_listbox.addItem(display_name)
            
            self.log_message.emit(f"加载了 {len(sorted_images)} 个失败图片")
            
        except Exception as e:  # noqa: BLE001
            logger.exception("加载失败图片列表时出错")
            QMessageBox.critical(
                self.ui,
                self._text("error", "错误"),
                f"加载失败图片时出错：{e}"
            )
    
    def analyze_files(self):
        """分析文件"""
        source_dir = self.ui.source_dir_input.text().strip()
        if not source_dir or not os.path.isdir(source_dir):
            QMessageBox.critical(self.ui, self._text("error", "错误"), "请选择有效的源目录")
            return
        
        output_dir = self.ui.output_dir_input.text().strip()
        if not output_dir:
            QMessageBox.critical(self.ui, self._text("error", "错误"), "请设置输出目录")
            return

        self.ui._update_ui_state(False)
        if not self._start_worker(self._analyze_worker, (source_dir, output_dir)):
            self.ui._update_ui_state(True)
    
    def _analyze_worker(self, source_dir: str, output_dir: str):
        """分析工作线程"""
        try:
            result = self.business_service.analyze_files(
                source_dir=source_dir,
                output_dir=output_dir,
                progress_callback=lambda pos, total, msg: self.progress_updated.emit(pos, total, msg)
            )
            
            self.log_message.emit(f"{self._text('analyze', '分析')} {self._text('complete', '完成')}")
            self.work_finished.emit(result)
            
        except Exception as e:  # noqa: BLE001
            logger.exception("分析过程中出错")
            self.work_error.emit(f"分析过程中出错：{e}")
    
    def execute_operation(self):
        """执行文件操作"""
        source_dir = self.ui.source_dir_input.text().strip()
        output_dir = self.ui.output_dir_input.text().strip()
        
        if not source_dir or not output_dir:
            QMessageBox.critical(self.ui, self._text("error", "错误"), "请先设置源目录和输出目录")
            return
        
        operation_type = self._current_operation()
        exist_action = self._current_exist_action()

        # 链接操作在权限不足时提前失败，避免用户等完整批任务后才看到错误
        if operation_type == "link":
            supported, hint = platform_utils.check_symlink_support()
            if not supported:
                QMessageBox.warning(
                    self.ui,
                    self._text("warning", "警告"),
                    f"当前系统不允许创建符号链接，无法使用「链接」操作。\n\n{hint}\n\n"
                    f"请改用「复制」或「移动」。",
                )
                return

        operation_label = self._text(operation_type, operation_type)
        reply = QMessageBox.question(
            self.ui,
            self._text("confirm", "确认"),
            f"确定要对目标文件执行「{operation_label}」操作吗？\n"
            f"同名文件处理方式：{self._text(exist_action, exist_action)}",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.No:
            return
        
        self.ui._update_ui_state(False)
        if not self._start_worker(self._execute_worker, (source_dir, output_dir, operation_type, exist_action)):
            self.ui._update_ui_state(True)
    
    def _execute_worker(self, source_dir: str, output_dir: str,
                       operation_type: str, exist_action: str):
        """执行操作工作线程"""
        try:
            result = self.business_service.execute_operation(
                source_dir=source_dir,
                output_dir=output_dir,
                operation_type=operation_type,
                exist_action=exist_action,
                progress_callback=lambda pos, total, msg: self.progress_updated.emit(pos, total, msg)
            )
            
            self.log_message.emit("操作完成")
            self.work_finished.emit(result)
            
        except Exception as e:  # noqa: BLE001
            logger.exception("执行操作时出错")
            self.work_error.emit(f"执行操作时出错：{e}")
    
    
    def on_work_error(self, error_msg: str):
        """工作错误回调"""
        self.ui._update_ui_state(True)
        QMessageBox.critical(self.ui, self._text("error", "错误"), error_msg)
    
    def get_current_organizer(self):
        """
        获取当前的 organizer 实例
        
        返回:
            MediaOrganizer实例或None
        """
        return self.business_service.current_organizer
