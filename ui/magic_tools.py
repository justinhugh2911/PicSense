# -*- coding: utf-8 -*-
"""
魔术工具模块 - PySide6 版本（完全重写版）
用于文件名日期提取规则配置
严格按照 tkinter 版本逻辑实现
"""
import json
import logging
import os
import re
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

# ✅ 跨平台基础模块（打开文件 / 程序目录 / 原子写 JSON）
from infra import platform_utils
from infra import safe_io
# 配置日志
logger = logging.getLogger(__name__)

# ====================================================================== #
# 与真实提取器保持一致的判定常量
# ⚠️ 这三条规则来自 extractors/filename.py 与 extractors/base.py，
#    「测试」面板必须用同一套口径，否则面板会放过生产端认为无效的文件。
# ====================================================================== #
TIMESTAMP_MIN_YEAR = 2000            # 时间戳解释结果的最小可信年份（filename.py）
_DEFAULT_MAX_YEARS_PAST = 30         # 与 factory.py / base.py 默认值一致
_DEFAULT_FUTURE_BUFFER_DAYS = 0
# 尾部纯数字后缀（如 2023.05.06.12.30.45 里的 ".45"）属于日期，不能当扩展名去掉
_NUMERIC_SUFFIX_RE = re.compile(r"^\d+$")

from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QGridLayout,
    QLabel, QPushButton, QListWidget, QComboBox,
    QMessageBox, QFileDialog, QGroupBox, QFrame,
    QScrollArea, QWidget, QLineEdit, QApplication
)
from PySide6.QtCore import Qt, Signal, QTimer
from PySide6.QtGui import QFont

# ✅ 导入多语言支持
try:
    from resources.languages import LANGUAGE_MAP
except ImportError:
    LANGUAGE_MAP = {"zh": {}, "en": {}}


class MagicToolsDialog(QDialog):
    """PySide6 版本的魔术工具对话框（完全重写版）"""
    
    # 信号定义
    pattern_saved = Signal(dict)
    
    def __init__(self, parent, config_manager, source_dir=None, output_dir=None, base_dir=None):
        super().__init__(parent)
        
        # ✅ 获取当前语言
        if parent and hasattr(parent, 'language'):
            self.language = parent.language
        else:
            self.language = config_manager.get("General", "language", "zh") if config_manager else "zh"
        
        # 防止白色闪烁
        self.setWindowOpacity(0)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        
        self.config_manager = config_manager
        self.source_dir = source_dir
        self.output_dir = output_dir
        self.base_dir = base_dir  # ✅ 直接使用传入的路径
        
        # 当前选中的文件
        self.current_filename = ""
        self.current_char_buttons = []
        
        # ✅ 当前文件列表类型
        self.current_file_list_type = "source"  # source, success, json
        
        # ✅ 缓存：文件名 -> 完整路径（加载列表时构建，双击预览时优先复用，避免全盘 os.walk）
        self._path_cache: Dict[str, str] = {}
        
        # ✅ 缓存：文件名 -> 结构指纹 / 结构指纹 -> 文件列表（避免每次点击都全量重算）
        self._fingerprint_cache: Dict[str, str] = {}
        self._structure_groups: Dict[str, List[str]] = {}
        self._structure_groups_ready = False
        
        # 当前选择状态
        self.selection_mode = None
        self.selected_parts = {}
        self.pattern_name = ""
        
        # 必现和忽视字符部分
        self.required_parts = []
        self.ignored_parts = []
        
        # 颜色映射
        self.color_map = {
            'year': '#FFB6C1',
            'month': '#98FB98',
            'day': '#87CEEB',
            'hour': '#DDA0DD',
            'minute': '#F0E68C',
            'second': '#FFA07A',
            'timestamp': '#98FB98',
            'required': '#FFFF00',
            'ignored': '#D3D3D3'
        }
        
        # 按钮引用
        self.year_btn = None
        self.month_btn = None
        self.day_btn = None
        self.hour_btn = None
        self.minute_btn = None
        self.second_btn = None
        self.timestamp_btn = None
        self.required_btn = None
        self.ignored_btn = None
        self.clear_btn = None
        self.test_btn = None
        self.complete_btn = None
        self.save_button = None
        
        # 界面组件
        self.file_listbox = None
        self.filename_label = None
        self.char_scroll = None
        self.char_container = None
        self.char_layout_inner = None
        self.matched_listbox = None
        self.unmatched_listbox = None
        self.test_result_label = None
        self.pattern_name_input = None
        self.regex_label = None
        self.timestamp_length_combo = None
        
        # 创建 UI
        self._setup_ui()
        self._load_initial_files()
        
        # 淡入显示
        QTimer.singleShot(0, self._finish_initialization)
    
    def _get_text(self, key: str) -> str:
        """获取多语言文本"""
        return LANGUAGE_MAP.get(self.language, {}).get(key, key)
    
    def _get_config_value(self, key: str, default: Any = None) -> Any:
        """读取配置项（ConfigManager 用 'General' 节；兼容只有 .config 的桩对象）"""
        if self.config_manager is None:
            return default
        
        getter = getattr(self.config_manager, 'get', None)
        if callable(getter):
            try:
                value = getter('General', key, None)
            except Exception as e:  # noqa: BLE001 - 配置读取失败绝不能让界面崩
                logger.warning(f"读取配置 {key} 失败: {e}")
                value = None
            if value is not None:
                return value
        
        config = getattr(self.config_manager, 'config', None)
        if isinstance(config, dict) and config.get(key) is not None:
            return config.get(key)
        return default
    
    def _update_file_list_label(self):
        """更新文件列表类型标签"""
        count = self.file_listbox.count()
        if self.current_file_list_type == "source":
            label_text = f"源目录文件 ({count})"
        elif self.current_file_list_type == "success":
            label_text = f"成功文件 ({count})"
        elif self.current_file_list_type == "json":
            label_text = f"JSON文件列表 ({count})"
        else:
            label_text = f"文件列表 ({count})"
        
        if hasattr(self, 'file_list_type_label'):
            self.file_list_type_label.setText(label_text)
    
    def _update_window_title(self):
        """更新窗口标题，显示当前文件列表类型"""
        type_map = {
            "source": "源目录",
            "success": "成功文件",
            "json": "JSON列表"
        }
        current_type = type_map.get(self.current_file_list_type, "未知")
        title = f"{self._get_text('magic_tools')} - {current_type} - 文件名日期提取规则配置"
        self.setWindowTitle(title)
    
    def _finish_initialization(self):
        """完成初始化，淡入显示"""
        from PySide6.QtCore import QPropertyAnimation, QEasingCurve
        
        self._opacity_animation = QPropertyAnimation(self, b"windowOpacity")
        self._opacity_animation.setDuration(100)
        self._opacity_animation.setStartValue(0)
        self._opacity_animation.setEndValue(1)
        self._opacity_animation.setEasingCurve(QEasingCurve.Type.InOutQuad)
        self._opacity_animation.start()
        
        self.activateWindow()
        self.raise_()
    
    def _setup_ui(self):
        """设置用户界面"""
        self._update_window_title()
        self.setMinimumSize(1000, 700)
        
        # 获取父窗口尺寸
        if self.parent():
            parent_width = self.parent().width()
            parent_height = self.parent().height()
            parent_x = self.parent().x()
            parent_y = self.parent().y()
            
            if parent_width > 1 and parent_height > 1:
                magic_width = min(int(parent_width * 0.95), 1500)
                magic_height = min(int(parent_height * 0.95), 1000)
                pos_x = parent_x + (parent_width - magic_width) // 2
                pos_y = parent_y + (parent_height - magic_height) // 2
                self.setGeometry(pos_x, pos_y, magic_width, magic_height)
            else:
                self.resize(1400, 900)
        else:
            self.resize(1400, 900)
        
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(10, 10, 10, 10)
        main_layout.setSpacing(10)
        
        # 使用 QGridLayout，固定比例 1:3
        grid_layout = QGridLayout()
        grid_layout.setContentsMargins(0, 0, 0, 0)
        grid_layout.setSpacing(10)
        
        # 左侧：文件列表
        left_widget = self._create_left_panel()
        grid_layout.addWidget(left_widget, 0, 0)
        
        # 右侧：主内容区域
        right_widget = self._create_right_panel()
        grid_layout.addWidget(right_widget, 0, 1)
        
        # 设置列拉伸因子（1:3）
        grid_layout.setColumnStretch(0, 1)
        grid_layout.setColumnStretch(1, 3)
        
        main_layout.addLayout(grid_layout)
    
    def _create_left_panel(self) -> QWidget:
        """创建左侧面板"""
        left_frame = QGroupBox(self._get_text("file_list"))
        layout = QVBoxLayout(left_frame)
        
        # ✅ 文件列表类型标签
        self.file_list_type_label = QLabel("源目录文件 (0)")
        self.file_list_type_label.setStyleSheet("font-weight: bold; color: #4a9eff;")
        layout.addWidget(self.file_list_type_label)
        
        # 文件夹选择按钮
        btn_layout = QHBoxLayout()
                
        # ✅ 1. 加载源目录（输入文件夹）
        load_src_btn = QPushButton("加载源目录")
        load_src_btn.clicked.connect(self._load_source_directory)
        load_src_btn.setToolTip("从输入的源目录加载媒体文件")
        btn_layout.addWidget(load_src_btn)
                
        # ✅ 2. 加载失败文件（输出目录的 unparsed_files.json）
        load_failed_btn = QPushButton("分析失败文件")
        load_failed_btn.clicked.connect(self._load_failed_files)
        load_failed_btn.setToolTip("从输出目录的 unparsed_files.json 加载失败文件")
        btn_layout.addWidget(load_failed_btn)
                
        # ✅ 3. 自定义选择 JSON 文件
        browse_json_btn = QPushButton("选择JSON文件")
        browse_json_btn.clicked.connect(self._browse_json_file)
        browse_json_btn.setToolTip("手动选择任意 JSON 配置文件")
        btn_layout.addWidget(browse_json_btn)
                
        layout.addLayout(btn_layout)
        
        # 文件列表
        self.file_listbox = QListWidget()
        self.file_listbox.itemClicked.connect(self._on_file_select)
        self.file_listbox.itemDoubleClicked.connect(self._on_file_double_click)  # 双击预览
        self.file_listbox.setMinimumHeight(200)
        layout.addWidget(self.file_listbox)
        
        return left_frame
    
    def _create_right_panel(self) -> QWidget:
        """创建右侧面板"""
        right_widget = QWidget()
        main_layout = QVBoxLayout(right_widget)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(10)
        
        # 文件名显示区域
        filename_frame = QGroupBox("文件名字符分解")
        filename_layout = QVBoxLayout(filename_frame)
        
        self.filename_label = QLabel("请选择一个文件")
        self.filename_label.setFont(QFont("Courier", 12))
        filename_layout.addWidget(self.filename_label)
        
        # ✅ 预识别结果显示
        self.pattern_hint_label = QLabel("")
        self.pattern_hint_label.setFont(QFont("Microsoft YaHei", 9))
        self.pattern_hint_label.setStyleSheet("color: #4a9eff; padding: 5px;")
        self.pattern_hint_label.setWordWrap(True)
        filename_layout.addWidget(self.pattern_hint_label)
        
        main_layout.addWidget(filename_frame)
        
        # 控制按钮区域
        control_frame = QGroupBox("日期元素选择")
        control_layout = QVBoxLayout(control_frame)
        
        # 日期元素按钮行
        date_btn_layout = self._create_date_buttons()
        control_layout.addLayout(date_btn_layout)
        
        # 操作按钮行
        action_btn_layout = self._create_action_buttons()
        control_layout.addLayout(action_btn_layout)
        
        main_layout.addWidget(control_frame)
        
        # 字符展示区域
        char_frame = QGroupBox("字符选择区域")
        char_layout = QVBoxLayout(char_frame)
        
        self.char_scroll = QScrollArea()
        self.char_scroll.setWidgetResizable(True)
        self.char_scroll.setMinimumHeight(200)
        
        self.char_container = QWidget()
        self.char_layout_inner = QVBoxLayout(self.char_container)
        self.char_layout_inner.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self.char_layout_inner.setContentsMargins(5, 5, 5, 5)
        self.char_layout_inner.setSpacing(2)
        
        self.char_scroll.setWidget(self.char_container)
        char_layout.addWidget(self.char_scroll)
        
        main_layout.addWidget(char_frame)
        
        # 测试结果区域
        test_frame = QGroupBox("测试结果")
        test_layout = QHBoxLayout(test_frame)
        
        # 匹配的文件列表
        matched_frame = QGroupBox("匹配的文件")
        matched_layout = QVBoxLayout(matched_frame)
        self.matched_listbox = QListWidget()
        matched_layout.addWidget(self.matched_listbox)
        test_layout.addWidget(matched_frame)
        
        # 不匹配的文件列表
        unmatched_frame = QGroupBox("不匹配的文件")
        unmatched_layout = QVBoxLayout(unmatched_frame)
        self.unmatched_listbox = QListWidget()
        unmatched_layout.addWidget(self.unmatched_listbox)
        test_layout.addWidget(unmatched_frame)
        
        main_layout.addWidget(test_frame)
        
        # 测试结果统计
        self.test_result_label = QLabel("请先点击测试按钮以查看结果")
        self.test_result_label.setWordWrap(True)  # 含正则 + 示例日期，必须换行显示
        main_layout.addWidget(self.test_result_label)
        
        # 模式名称输入和保存
        save_frame = QFrame()
        save_layout = QHBoxLayout(save_frame)
        save_layout.setContentsMargins(0, 0, 0, 0)
        
        save_layout.addWidget(QLabel("模式名称:"))
        self.pattern_name_input = QLineEdit()
        self.pattern_name_input.setPlaceholderText("自定义模式")
        self.pattern_name_input.textChanged.connect(self._validate_pattern_name)
        save_layout.addWidget(self.pattern_name_input)
        
        self.save_button = QPushButton("添加")
        self.save_button.setEnabled(False)
        self.save_button.clicked.connect(self._save_current_pattern)
        save_layout.addWidget(self.save_button)
        
        main_layout.addWidget(save_frame)
        
        # 正则表达式显示
        self.regex_label = QLabel("")
        self.regex_label.setFont(QFont("Courier", 9))
        self.regex_label.setStyleSheet("color: blue;")
        self.regex_label.setWordWrap(True)
        main_layout.addWidget(self.regex_label)
        
        return right_widget
    
    def _create_date_buttons(self) -> QHBoxLayout:
        """创建日期元素按钮"""
        layout = QHBoxLayout()
        
        # 年月日时分秒按钮
        self.year_btn = QPushButton("年")
        self.year_btn.clicked.connect(lambda: self._select_element('year'))
        layout.addWidget(self.year_btn)
        
        self.month_btn = QPushButton("月")
        self.month_btn.clicked.connect(lambda: self._select_element('month'))
        layout.addWidget(self.month_btn)
        
        self.day_btn = QPushButton("日")
        self.day_btn.clicked.connect(lambda: self._select_element('day'))
        layout.addWidget(self.day_btn)
        
        self.hour_btn = QPushButton("时")
        self.hour_btn.clicked.connect(lambda: self._select_element('hour'))
        layout.addWidget(self.hour_btn)
        
        self.minute_btn = QPushButton("分")
        self.minute_btn.clicked.connect(lambda: self._select_element('minute'))
        layout.addWidget(self.minute_btn)
        
        self.second_btn = QPushButton("秒")
        self.second_btn.clicked.connect(lambda: self._select_element('second'))
        layout.addWidget(self.second_btn)
        
        # 时间戳按钮
        self.timestamp_btn = QPushButton("时间戳")
        self.timestamp_btn.clicked.connect(lambda: self._select_element('timestamp'))
        layout.addWidget(self.timestamp_btn)
        
        # 时间戳长度选择
        length_frame = QFrame()
        length_layout = QHBoxLayout(length_frame)
        length_layout.setContentsMargins(0, 0, 0, 0)
        length_layout.setSpacing(2)
        
        length_layout.addWidget(QLabel("长度:"))
        self.timestamp_length_combo = QComboBox()
        self.timestamp_length_combo.addItems(["10", "13", "16"])
        self.timestamp_length_combo.setCurrentText("13")
        self.timestamp_length_combo.setFixedWidth(80)  # 固定宽度，防止被压缩
        length_layout.addWidget(self.timestamp_length_combo)
        
        layout.addWidget(length_frame)
        
        # 必现字符按钮
        self.required_btn = QPushButton("必现字符")
        self.required_btn.clicked.connect(lambda: self._select_element('required'))
        layout.addWidget(self.required_btn)
        
        # 忽视字符按钮
        self.ignored_btn = QPushButton("忽视字符")
        self.ignored_btn.clicked.connect(lambda: self._select_element('ignored'))
        layout.addWidget(self.ignored_btn)
        
        layout.addStretch()
        
        return layout
    
    def _create_action_buttons(self) -> QHBoxLayout:
        """创建操作按钮"""
        layout = QHBoxLayout()
        
        self.clear_btn = QPushButton("清除")
        self.clear_btn.clicked.connect(self._clear_selection)
        layout.addWidget(self.clear_btn)
        
        self.test_btn = QPushButton("测试")
        self.test_btn.clicked.connect(self._test_regex)
        layout.addWidget(self.test_btn)
        
        self.complete_btn = QPushButton("完成")
        self.complete_btn.setEnabled(False)
        self.complete_btn.clicked.connect(self._complete_selection)
        layout.addWidget(self.complete_btn)
        
        layout.addStretch()
        
        return layout
    
    def _load_initial_files(self):
        """加载初始文件列表"""
        if self.source_dir and os.path.isdir(self.source_dir):
            self.current_file_list_type = "source"
            self._load_files_from_folder(self.source_dir)
            self._update_window_title()
        elif self.output_dir and os.path.isdir(self.output_dir):
            self.current_file_list_type = "success"
            self._load_files_from_folder(self.output_dir)
            self._update_window_title()
    
    def _load_source_directory(self):
        """直接加载源目录（无对话框）"""
        if self.source_dir and os.path.isdir(self.source_dir):
            logger.info(f"加载源目录: {self.source_dir}")
            self.current_file_list_type = "source"
            self._load_files_from_folder(self.source_dir)
            self._update_window_title()
            # ✅ 修复焦点问题：将焦点设回文件列表
            self.file_listbox.setFocus()
        else:
            QMessageBox.warning(
                self, 
                self._get_text("warning"), 
                "源目录未设置或不存在\n请在主程序中设置源目录。"
            )
    
    def _load_failed_files(self):
        """直接加载失败文件（从输出目录的 unparsed_files.json）"""
        # ✅ 必须使用输出目录的失败文件 JSON
        if self.output_dir and os.path.isdir(self.output_dir):
            # ✅ 失败文件名从配置读取（与主程序 core.py 保持一致）
            error_file_name = self._get_config_value('error_file', 'unparsed_files.json')
            if not isinstance(error_file_name, str) or not error_file_name.strip():
                error_file_name = 'unparsed_files.json'
            error_file_name = error_file_name.strip()
            json_file = os.path.join(self.output_dir, error_file_name)
            
            if os.path.exists(json_file):
                logger.info(f"加载失败文件: {json_file}")
                self._load_files_from_json(json_file)
                # ✅ 修复焦点问题：将焦点设回文件列表
                self.file_listbox.setFocus()
            else:
                QMessageBox.warning(
                    self, 
                    self._get_text("warning"), 
                    f"输出目录中未找到失败文件:\n{json_file}\n\n请先执行文件分析操作生成失败文件列表。"
                )
        else:
            QMessageBox.warning(
                self, 
                self._get_text("warning"), 
                "输出目录未设置或不存在\n请在主程序中设置输出目录并执行分析操作。"
            )
    
    def _browse_json_file(self):
        """浏览 JSON 文件"""
        initial_dir = self.output_dir if self.output_dir and os.path.isdir(self.output_dir) else ""
        json_file, _ = QFileDialog.getOpenFileName(
            self,
            "选择JSON配置文件",
            initial_dir,
            "JSON files (*.json);;All files (*.*)"
        )
        
        if json_file and os.path.exists(json_file):
            self._load_files_from_json(json_file)
            # ✅ 修复焦点问题
            self.file_listbox.setFocus()
    
    def _load_files_from_json(self, json_file):
        """从 JSON 文件加载文件列表"""
        try:
            # ✅ utf-8-sig：兼容记事本 / 部分导出工具写入的 BOM，否则 json.loads 直接失败
            with open(json_file, 'r', encoding='utf-8-sig') as f:
                content = f.read().strip()
                if not content:
                    QMessageBox.warning(self, self._get_text("error"), "JSON文件为空")
                    return
                data = json.loads(content)
            
            self.file_listbox.clear()
            files_set = set()
            
            # ✅ 支持多种 JSON 结构
            
            # 1. Unparsed 结构（失败文件）：dict{文件名: 信息} 与 list[文件名] 两种都要认
            if isinstance(data, dict) and "Unparsed" in data:
                unparsed = data["Unparsed"]
                if isinstance(unparsed, dict):
                    candidates = unparsed.keys()
                elif isinstance(unparsed, list):
                    candidates = [item for item in unparsed if isinstance(item, str)]
                else:
                    candidates = []
                for filename in candidates:
                    if filename and self._is_media_file(filename):
                        files_set.add(os.path.basename(filename))
            
            # 2. files 结构（成功文件，按日期分组）
            if isinstance(data, dict) and isinstance(data.get("files"), dict):
                for date_key, files in data["files"].items():
                    if isinstance(files, dict):
                        for filename in files.keys():
                            if self._is_media_file(filename):
                                files_set.add(filename)
            
            # 3. 简单列表结构
            if isinstance(data, list):
                for item in data:
                    if isinstance(item, str) and self._is_media_file(item):
                        files_set.add(item)
            
            # 4. 嵌套字典结构（带 path 字段）
            if isinstance(data, dict):
                for key, value in data.items():
                    if isinstance(value, dict):
                        for sub_key, sub_value in value.items():
                            if isinstance(sub_value, dict) and "path" in sub_value:
                                filename = os.path.basename(sub_value["path"])
                                if self._is_media_file(filename):
                                    files_set.add(filename)
                            elif isinstance(sub_value, str) and self._is_media_file(sub_value):
                                files_set.add(os.path.basename(sub_value))
                    elif isinstance(value, str) and self._is_media_file(value):
                        files_set.add(os.path.basename(value))
            
            # ✅ 添加文件到列表
            for filename in sorted(files_set):
                self.file_listbox.addItem(filename)
            
            # ✅ JSON 里只有文件名，没有可靠路径：清空路径缓存，双击时再按需 os.walk 补齐
            self._path_cache = {}
            self._invalidate_structure_cache()
            self._reset_current_file()
            
            # ✅ 更新标签和窗口标题
            self.current_file_list_type = "json"
            self._update_file_list_label()
            self._update_window_title()
            
            # ✅ 显示加载结果
            count = len(files_set)
            if count > 0:
                QMessageBox.information(
                    self,
                    self._get_text("info"),
                    f"成功加载 {count} 个文件\n来源: {os.path.basename(json_file)}"
                )
            else:
                QMessageBox.warning(
                    self,
                    self._get_text("warning"),
                    "未找到媒体文件\n请检查 JSON 文件格式是否正确"
                )
                
        except json.JSONDecodeError as e:
            QMessageBox.critical(self, self._get_text("error"), f"JSON格式错误: {str(e)}")
        except Exception as e:
            import traceback
            QMessageBox.critical(self, self._get_text("error"), f"加载JSON文件时出错: {str(e)}\n\n{traceback.format_exc()}")
    
    def _get_supported_formats(self) -> set:
        """读取配置中支持的媒体格式；配置为空时退回内置默认值"""
        default_formats = {'.jpg', '.jpeg', '.png', '.tiff', '.bmp', '.gif', '.webp',
                           '.mp4', '.mov', '.avi', '.mkv', '.wmv', '.flv', '.webm',
                           '.heic', '.heif'}
        
        configured = self._get_config_value('supported_formats')
        if isinstance(configured, str):
            # ✅ 兼容 "" 与 ".jpg,.png" / ".jpg;.png" / ".jpg .png" 这类手写配置
            configured = [part for part in re.split(r'[;,\s]+', configured) if part]
        elif isinstance(configured, dict):
            configured = list(configured.keys())
        elif configured is None:
            configured = []
        elif not isinstance(configured, (list, tuple, set, frozenset)):
            configured = []
        if not configured:
            return default_formats
        
        normalized = set()
        for fmt in configured:
            ext = str(fmt).strip().lower()
            if not ext:
                continue
            normalized.add(ext if ext.startswith('.') else f".{ext}")
        return normalized or default_formats
    
    def _load_files_from_folder(self, folder):
        """从文件夹加载文件列表"""
        self.file_listbox.clear()
        
        # ✅ 格式从配置读取（与主程序一致）
        supported_formats = self._get_supported_formats()
        
        # ✅ 同时构建 文件名 -> 完整路径 缓存，双击预览时无需再全盘 os.walk
        path_cache: Dict[str, str] = {}
        for root, _dirs, files in os.walk(folder):
            for file in files:
                if os.path.splitext(file)[1].lower() in supported_formats:
                    self.file_listbox.addItem(file)
                    path_cache.setdefault(file, os.path.join(root, file))
        
        self._path_cache = path_cache
        self._invalidate_structure_cache()
        self._reset_current_file()
        
        # ✅ 加载完成后更新标签
        self._update_file_list_label()
    
    def _is_media_file(self, filename: str) -> bool:
        """检查文件是否为媒体文件"""
        media_extensions = self._get_supported_formats()
        _, ext = os.path.splitext(str(filename).lower())
        return ext in media_extensions
    
    def _on_file_select(self, item):
        """处理文件选择事件"""
        # ✅ 关闭所有已存在的预览对话框
        self._close_all_preview_dialogs()
        
        if item is None:
            return
        self.current_filename = item.text()
        self._display_filename_chars()
        
        # ✅ 显示预识别结果
        self._show_pattern_hint()
    
    def _reset_current_file(self):
        """文件列表整体换掉后清空"当前文件"，避免字符区与列表对不上"""
        self.current_filename = ""
        self._display_filename_chars()
    
    def _replace_list_item(self, old_name: str, new_name: str) -> bool:
        """把列表中 old_name 的条目改名为 new_name（按文本查找，不依赖选中行）"""
        for row in range(self.file_listbox.count()):
            item = self.file_listbox.item(row)
            if item is not None and item.text() == old_name:
                item.setText(new_name)
                return True
        logger.warning(f"文件列表中未找到待更新的条目: {old_name}")
        return False
    
    def _close_all_preview_dialogs(self):
        """关闭所有预览对话框（按自定义属性识别，不再依赖窗口标题文案）"""
        for widget in QApplication.topLevelWidgets():
            if not isinstance(widget, QDialog):
                continue
            # ✅ 只处理预览对话框（图片/视频预览创建时都设置了 media_preview 属性）
            if not widget.property("media_preview"):
                continue
            logger.debug(f"关闭预览对话框: {widget.windowTitle()}")
            widget.close()
            widget.deleteLater()
    
    def _invalidate_structure_cache(self):
        """文件列表变化后失效指纹/分组缓存"""
        self._fingerprint_cache = {}
        self._structure_groups = {}
        self._structure_groups_ready = False
    
    def _get_cached_fingerprint(self, filename: str) -> str:
        """获取结构指纹（带缓存，同一文件只计算一次）"""
        fingerprint = self._fingerprint_cache.get(filename)
        if fingerprint is None:
            fingerprint = self._get_structural_fingerprint(filename)
            self._fingerprint_cache[filename] = fingerprint
        return fingerprint
    
    def _build_structure_groups(self):
        """一次性为整个文件列表建立 结构指纹 -> 文件列表 分组缓存"""
        structure_map: Dict[str, List[str]] = {}
        for i in range(self.file_listbox.count()):
            filename = self.file_listbox.item(i).text()
            structure_map.setdefault(self._get_cached_fingerprint(filename), []).append(filename)
        self._structure_groups = structure_map
        self._structure_groups_ready = True
    
    def _get_structural_fingerprint(self, filename: str) -> str:
        """将文件名转换为结构指纹（忽略扩展名）"""
        name = self._filename_stem(filename)
        if not name:
            return "EMPTY"
        
        fingerprint = []
        for char in name:
            if char.isdigit():
                fingerprint.append('D')
            elif char.isalpha():
                fingerprint.append('L')
            else:
                fingerprint.append('S')
        return ''.join(fingerprint)
    
    def _generate_regex_from_fingerprint(self, fingerprint: str) -> str:
        """根据结构指纹生成正则表达式"""
        regex_parts = []
        i = 0
        while i < len(fingerprint):
            char = fingerprint[i]
            if char == 'D':
                # 计算连续数字的长度
                count = 1
                while i + count < len(fingerprint) and fingerprint[i + count] == 'D':
                    count += 1
                regex_parts.append(f'\\d{{{count}}}')
                i += count
            elif char == 'L':
                # 计算连续字母的长度
                count = 1
                while i + count < len(fingerprint) and fingerprint[i + count] == 'L':
                    count += 1
                regex_parts.append(f'[a-zA-Z]{{{count}}}')
                i += count
            elif char == 'S':
                # 符号需要转义
                regex_parts.append('[^a-zA-Z0-9]')
                i += 1
            else:
                i += 1
        
        return '^' + ''.join(regex_parts) + r'\..*$'
    
    def _show_pattern_hint(self):
        """显示预识别结果提示"""
        if not self.current_filename:
            self.pattern_hint_label.setText("")
            return
        
        # 获取当前文件列表中的所有文件名
        all_filenames = []
        for i in range(self.file_listbox.count()):
            filename = self.file_listbox.item(i).text()
            all_filenames.append(filename)
        
        if len(all_filenames) < 3:
            self.pattern_hint_label.setText("文件数量不足，无法进行模式识别")
            return
        
        # ✅ 结构指纹分组只建一次，之后点击文件直接复用
        if not self._structure_groups_ready:
            self._build_structure_groups()
        structure_map = self._structure_groups
        
        # 找到当前文件的结构组
        current_fp = self._get_cached_fingerprint(self.current_filename)
        group_files = structure_map.get(current_fp, [])
        
        if len(group_files) >= 3:
            # 有相似结构的文件
            hint_text = f"🔍 智能识别：发现 {len(group_files)} 个相同结构的文件\n"
            hint_text += f"   结构模式: {current_fp}\n"
            
            # ✅ 使用 pattern_analyzer 生成智能正则表达式
            try:
                from algorithm.pattern_analyzer import generate_smart_regex_variants
                regexes = generate_smart_regex_variants(group_files)
                
                if regexes:
                    # ✅ 找到能匹配当前文件的正则表达式
                    matched_regex = None
                    for regex in regexes:
                        try:
                            test_str = self.current_filename
                            if re.match(regex, test_str):
                                matched_regex = regex
                                break
                        except Exception as e:
                            logger.warning(f"正则表达式无效，跳过: {regex}, 错误: {e}")
                            continue
                    
                    # 如果没有找到匹配的，使用第一个
                    if not matched_regex:
                        matched_regex = regexes[0]
                    
                    hint_text += f"   正则建议: {matched_regex}"
            except Exception as e:
                logger.warning(f"生成正则表达式失败: {e}")
                # 降级使用简单方法
                regex = self._generate_regex_from_fingerprint(current_fp)
                hint_text += f"   正则建议: {regex}"
            
            self.pattern_hint_label.setText(hint_text)
        else:
            # 没有足够相似的文件
            self.pattern_hint_label.setText("⚠️ 未检测到相似结构的文件")
    
    def _on_file_double_click(self, item):
        """双击文件预览（沿用主界面模式）"""
        # ✅ 先关闭所有已存在的预览对话框
        self._close_all_preview_dialogs()
        
        filename = item.text() if item is not None else self.current_filename
        if not filename:
            return
        
        # 构建完整路径：优先查加载列表时建立的缓存，未命中才回退扫描
        file_path = self._path_cache.get(filename)
        if not file_path or not os.path.exists(file_path):
            file_path = None
            # ✅ 列表可能来自源目录，也可能来自输出目录/JSON（失败文件就落在输出目录）
            for base_dir in (self.source_dir, self.output_dir):
                if file_path:
                    break
                if not (base_dir and os.path.isdir(base_dir)):
                    continue
                for root, _dirs, files in os.walk(base_dir):
                    if filename in files:
                        file_path = os.path.join(root, filename)
                        self._path_cache[filename] = file_path
                        break
        
        if not file_path or not os.path.exists(file_path):
            QMessageBox.warning(self, self._get_text("warning"), f"{self._get_text('file_not_exist')}: {filename}")
            return
        
        file_ext = os.path.splitext(file_path)[1].lower()
        supported_video_formats = ['.mp4', '.mov', '.avi', '.mkv', '.wmv', '.flv', '.webm']
        supported_image_formats = ['.jpg', '.jpeg', '.png', '.tiff', '.bmp', '.gif', '.webp','.heic']
        
        # ✅ 视频和图片都使用预览管理器（双击全屏逻辑）
        if file_ext in supported_video_formats or file_ext in supported_image_formats:
            self._show_large_preview(filename, file_path)
        else:
            # 其他文件类型：调用系统应用打开
            self._open_file_with_system_app(file_path)

    def _open_file_with_system_app(self, file_path):
        """使用系统应用打开文件（跨平台，统一走 platform_utils）"""
        ok, err = platform_utils.open_path(file_path)
        if not ok:
            logger.error(f"使用系统应用打开文件失败: {file_path}, 错误: {err}")
            QMessageBox.critical(self, self._get_text("error"), f"{self._get_text('cannot_load_preview')}: {err}")
    
    def _show_large_preview(self, filename, file_path):
        """
        显示大图/视频预览（使用全屏独立播放器逻辑）
        ✅ 图片：显示大图
        ✅ 视频：使用独立的全屏播放器
        """
        try:
            file_ext = os.path.splitext(file_path)[1].lower()
            video_formats = ['.mp4', '.mov', '.avi', '.mkv', '.wmv', '.flv', '.webm']
            
            # ✅ 视频文件：使用全屏独立播放器
            if file_ext in video_formats:
                self._show_video_large_preview(filename, file_path)
                return
            
            # ✅ 图片文件：显示大图
            from PIL import Image
            import io
            from PySide6.QtWidgets import QDialog, QLabel, QVBoxLayout, QHBoxLayout, QLineEdit, QPushButton
            from PySide6.QtGui import QPixmap
            from PySide6.QtCore import Qt
            
            # 加载图片
            try:
                img_byte_array = io.BytesIO()
                # ✅ 用 with 确保文件句柄及时释放（避免 Windows 上文件被占用无法重命名/删除）
                with Image.open(file_path) as image:
                    image.save(img_byte_array, format='PNG')
                img_byte_array.seek(0)
                
                pixmap = QPixmap()
                if not pixmap.loadFromData(img_byte_array.read()):
                    raise Exception("无法加载图片数据")
            except Exception as e:
                # PIL 加载失败，调用系统查看器
                logger.warning(f"PIL 加载图片失败，调用系统查看器: {file_path}, 错误: {e}")
                self._open_file_with_system_app(file_path)
                return
            
            # 创建预览对话框
            preview_dialog = QDialog(self)
            preview_dialog.setWindowTitle(f"{filename} - 点击图片任意位置关闭")
            preview_dialog.setModal(False)
            preview_dialog.setWindowFlags(Qt.WindowType.Window | Qt.WindowType.WindowStaysOnTopHint)
            # ✅ 标记为媒体预览对话框，_close_all_preview_dialogs 靠该属性识别（不再匹配标题文案）
            preview_dialog.setProperty("media_preview", True)
            
            # 计算合适的大小（primaryScreen() 在无显示环境下可能为 None）
            screen = QApplication.primaryScreen()
            if screen is not None:
                screen_geometry = screen.geometry()
                max_width = max(200, int(screen_geometry.width() * 0.9))
                max_height = max(200, int(screen_geometry.height() * 0.9))
            else:
                max_width, max_height = 1600, 1000
            
            # 缩放图片
            scaled_pixmap = pixmap.scaled(
                max_width,
                max_height,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation
            )
            
            preview_dialog.setFixedSize(scaled_pixmap.width(), scaled_pixmap.height() + 50)
            
            # 主布局
            main_layout = QVBoxLayout(preview_dialog)
            main_layout.setContentsMargins(0, 0, 0, 0)
            main_layout.setSpacing(0)
            
            # 图片显示
            image_label = QLabel()
            image_label.setPixmap(scaled_pixmap)
            image_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            image_label.setStyleSheet("background-color: black;")
            image_label.setCursor(Qt.CursorShape.PointingHandCursor)
            main_layout.addWidget(image_label)
            
            # 底部编辑区域
            bottom_widget = QWidget()
            bottom_widget.setStyleSheet("""
                QWidget {
                    background-color: rgba(40, 40, 40, 220);
                    border-top: 1px solid #555555;
                }
            """)
            bottom_layout = QHBoxLayout(bottom_widget)
            bottom_layout.setContentsMargins(10, 8, 10, 8)
            bottom_layout.setSpacing(10)
            
            # 文件名编辑框
            filename_input = QLineEdit()
            filename_input.setText(filename)
            filename_input.setStyleSheet("""
                QLineEdit {
                    background-color: #2b2b2b;
                    color: #ffffff;
                    border: 1px solid #555555;
                    border-radius: 3px;
                    padding: 5px;
                    font-size: 12px;
                }
                QLineEdit:focus {
                    border: 1px solid #4a9eff;
                }
            """)
            
            original_filename = filename
            
            # 按钮容器
            button_container = QWidget()
            button_layout = QHBoxLayout(button_container)
            button_layout.setContentsMargins(0, 0, 0, 0)
            button_layout.setSpacing(8)
            
            submit_btn = QPushButton("提交")
            submit_btn.setEnabled(False)
            submit_btn.setStyleSheet("""
                QPushButton {
                    background-color: #4a9eff;
                    color: white;
                    border: none;
                    border-radius: 3px;
                    padding: 5px 15px;
                    font-weight: bold;
                }
                QPushButton:hover {
                    background-color: #3a8eef;
                }
                QPushButton:disabled {
                    background-color: #555555;
                    color: #999999;
                }
            """)
            
            cancel_btn = QPushButton("取消")
            cancel_btn.setStyleSheet("""
                QPushButton {
                    background-color: #666666;
                    color: white;
                    border: none;
                    border-radius: 3px;
                    padding: 5px 15px;
                }
                QPushButton:hover {
                    background-color: #777777;
                }
            """)
            
            button_layout.addWidget(submit_btn)
            button_layout.addWidget(cancel_btn)
            
            bottom_layout.addWidget(filename_input, stretch=1)
            bottom_layout.addWidget(button_container)
            main_layout.addWidget(bottom_widget)
            
            # 监听文件名变化
            def on_filename_changed(text):
                new_name = text.strip()
                if new_name and new_name != original_filename:
                    submit_btn.setEnabled(True)
                else:
                    submit_btn.setEnabled(False)
            
            filename_input.textChanged.connect(on_filename_changed)
            
            # 点击图片关闭
            def close_on_click(event):
                if event.pos().y() < image_label.height():
                    preview_dialog.close()
            
            image_label.mousePressEvent = close_on_click
            
            # 提交按钮功能
            def on_submit():
                new_filename = filename_input.text().strip()
                if not new_filename:
                    QMessageBox.warning(preview_dialog, self._get_text("warning"), self._get_text("filename_cannot_empty"))
                    return
                
                # ✅ 只允许改名，不允许带目录（否则 "..\\其他目录\\x.jpg" 会把文件搬出原目录）
                if (os.path.basename(new_filename) != new_filename
                        or os.sep in new_filename
                        or (os.altsep and os.altsep in new_filename)):
                    QMessageBox.warning(
                        preview_dialog,
                        self._get_text("warning"),
                        f"文件名不能包含路径分隔符:\n{new_filename}"
                    )
                    return
                
                # ✅ 与提取器口径一致：纯数字后缀（如 .45）算不上扩展名，仍需要补原扩展名
                if self._filename_stem(new_filename) == new_filename:
                    ext = os.path.splitext(original_filename)[1]
                    new_filename = new_filename + ext
                
                file_dir = os.path.dirname(file_path)
                new_path = os.path.join(file_dir, new_filename)
                new_path = os.path.normpath(new_path)
                
                # ✅ 目标已存在则不覆盖，直接报错，避免静默改坏别的文件
                if os.path.normcase(new_path) != os.path.normcase(file_path) and os.path.exists(new_path):
                    QMessageBox.warning(
                        preview_dialog,
                        self._get_text("warning"),
                        f"目标文件已存在，未执行重命名:\n{new_filename}"
                    )
                    return
                
                try:
                    os.replace(file_path, new_path)
                    logger.info(f"文件重命名成功: {file_path} -> {new_path}")
                    QMessageBox.information(preview_dialog, self._get_text("success"), f"{self._get_text('rename_success')}\n{new_filename}")
                    preview_dialog.close()
                    
                    # ✅ 同步更新当前文件名与路径/指纹缓存
                    self.current_filename = new_filename
                    self._path_cache.pop(original_filename, None)
                    self._path_cache[new_filename] = new_path
                    self._invalidate_structure_cache()
                    
                    # 更新文件列表：按文件名定位列表项（不能只信 currentRow，
                    # 用户可能在别的行上双击）
                    self._replace_list_item(original_filename, new_filename)
                    
                    # ✅ 必须重建字符区：否则字符按钮还是旧名字，
                    #    用户按旧下标选择，生成的规则却作用在新名字上
                    self._display_filename_chars()
                    self._show_pattern_hint()
                except Exception as e:
                    QMessageBox.critical(preview_dialog, self._get_text("error"), f"{self._get_text('rename_failed')} {str(e)}")
            
            submit_btn.clicked.connect(on_submit)
            
            # 取消按钮
            def on_cancel():
                preview_dialog.close()
            
            cancel_btn.clicked.connect(on_cancel)
            
            # ESC 键关闭
            def key_press_event(event):
                if event.key() == Qt.Key.Key_Escape:
                    preview_dialog.close()
                else:
                    QDialog.keyPressEvent(preview_dialog, event)
            
            preview_dialog.keyPressEvent = key_press_event
            
            preview_dialog.adjustSize()
            preview_dialog.show()
            
        except Exception as e:
            import traceback
            QMessageBox.critical(self, self._get_text("error"), f"{self._get_text('cannot_load_preview')}: {str(e)}\n\n{traceback.format_exc()}")
    
    def _show_video_large_preview(self, filename: str, file_path: str) -> None:
        """
        显示视频全屏预览（使用独立播放器）
        ✅ 与主界面双击全屏相同的逻辑
        
        参数:
            filename: 文件名
            file_path: 文件路径
        """
        try:
            from PySide6.QtMultimedia import QMediaPlayer, QAudioOutput, QMediaDevices
            from PySide6.QtMultimediaWidgets import QVideoWidget
            from PySide6.QtCore import QUrl
            from PySide6.QtWidgets import QDialog, QVBoxLayout
            
            # ✅ 检查音频设备
            audio_devices = QMediaDevices.audioOutputs()
            if not audio_devices:
                logger.warning("未检测到音频输出设备")
            
            # 创建预览对话框
            preview_dialog = QDialog(self)
            preview_dialog.setWindowTitle(f"{filename} - 点击关闭")
            preview_dialog.setModal(False)
            preview_dialog.setWindowFlags(
                Qt.WindowType.Window | 
                Qt.WindowType.WindowStaysOnTopHint
            )
            # ✅ 关闭即销毁 + 打上媒体预览标记（_close_all_preview_dialogs 靠它识别）
            preview_dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            preview_dialog.setProperty("media_preview", True)
            
            # ✅ 计算合适的大小（80% 屏幕；无显示环境下 primaryScreen() 可能为 None）
            screen = QApplication.primaryScreen()
            if screen is not None:
                screen_geometry = screen.geometry()
                max_width = max(200, int(screen_geometry.width() * 0.8))
                max_height = max(200, int(screen_geometry.height() * 0.8))
            else:
                max_width, max_height = 1280, 800
            
            preview_dialog.resize(max_width, max_height)
            
            # 主布局
            main_layout = QVBoxLayout(preview_dialog)
            main_layout.setContentsMargins(0, 0, 0, 0)
            main_layout.setSpacing(0)
            
            # ✅ 创建视频部件
            video_widget = QVideoWidget()
            video_widget.setStyleSheet("background-color: black;")
            main_layout.addWidget(video_widget)
            
            # ✅ 创建独立的全屏播放器
            fullscreen_media_player = QMediaPlayer()
            fullscreen_audio_output = QAudioOutput()
            fullscreen_audio_output.setVolume(1.0)
            
            if audio_devices:
                audio_output_device = audio_devices[0]
                logger.info(f"全屏预览使用音频设备: {audio_output_device.description()}")
            
            fullscreen_media_player.setAudioOutput(fullscreen_audio_output)
            fullscreen_media_player.setVideoOutput(video_widget)
            fullscreen_media_player.setSource(QUrl.fromLocalFile(file_path))
            
            # ✅ 连接信号：当媒体加载完成后自动播放
            def on_media_loaded(status):
                from PySide6.QtMultimedia import QMediaPlayer
                if status == QMediaPlayer.MediaStatus.LoadedMedia:
                    logger.info(f"全屏媒体加载完成，开始播放: {filename}")
                    fullscreen_media_player.play()
            
            fullscreen_media_player.mediaStatusChanged.connect(on_media_loaded)
            
            # ✅ 连接错误信号
            def on_error(error, error_string):
                logger.error(f"全屏视频播放错误 [{error}]: {error_string}")
            
            fullscreen_media_player.errorOccurred.connect(on_error)
            
            # ✅ 关闭时统一清理：停止播放器 -> 释放资源 -> 销毁对话框
            def close_event(event):
                try:
                    fullscreen_media_player.stop()
                    fullscreen_media_player.setSource(QUrl())
                    fullscreen_media_player.deleteLater()
                    fullscreen_audio_output.deleteLater()
                except Exception as e:
                    logger.warning(f"清理视频播放器失败: {e}")
                preview_dialog.deleteLater()
                QDialog.closeEvent(preview_dialog, event)
            
            preview_dialog.closeEvent = close_event
            
            # ✅ 点击窗口任意位置关闭（close() 会触发 closeEvent 完成清理）
            def close_on_click(event):
                preview_dialog.close()
            
            preview_dialog.mousePressEvent = close_on_click
            video_widget.mousePressEvent = close_on_click
            
            # ✅ ESC 键关闭
            def key_press_event(event):
                if event.key() == Qt.Key.Key_Escape:
                    preview_dialog.close()
                else:
                    QDialog.keyPressEvent(preview_dialog, event)
            
            preview_dialog.keyPressEvent = key_press_event
            
            # 显示对话框
            preview_dialog.show()
            logger.info(f"已打开全屏视频预览: {file_path}")
            
        except Exception as e:
            import traceback
            logger.error(f"显示视频预览失败: {e}\n{traceback.format_exc()}")
            QMessageBox.critical(
                self,
                self._get_text("error"),
                f"无法播放视频: {str(e)}\n\n将尝试使用系统播放器打开"
            )
            self._open_file_with_system_app(file_path)
    
    def _clear_layout_widgets(self, layout):
        """清空布局中的所有控件"""
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget:
                widget.deleteLater()
    
    def _display_filename_chars(self):
        """显示文件名字符分解（关键修复版本）"""
        # 强制清空所有旧按钮
        self._clear_layout_widgets(self.char_layout_inner)
        
        # 切换文件时清空所有配置（用户不要了）
        self.selected_parts.clear()
        self.required_parts.clear()
        self.ignored_parts.clear()
        self.selection_mode = None
        self.current_char_buttons.clear()
        
        # 重置按钮状态
        self._reset_button_states()
        self._enable_all_date_buttons()
        if self.complete_btn:
            self.complete_btn.setEnabled(False)
        
        # 清空测试结果列表
        self.matched_listbox.clear()
        self.unmatched_listbox.clear()
        self.test_result_label.setText("请先点击测试按钮以查看结果")
        self.regex_label.clear()
        
        if not self.current_filename:
            self.filename_label.setText("请选择一个文件")
            return
        
        # ✅ 去扩展名规则与真实提取器完全一致（纯数字后缀不算扩展名）
        name_without_ext = self._filename_stem(self.current_filename)
        self.filename_label.setText(f"文件名: {name_without_ext}")
        
        # ✅ 每行最多显示 20 个字符（索引 = Python 字符下标，与正则用法一致；
        #    中文/emoji 都按"字符"算，不会出现字符与字节错位）
        max_chars_per_row = 20
        total_chars = len(name_without_ext)
        
        # 按行组织字符按钮
        for row_num in range((total_chars + max_chars_per_row - 1) // max_chars_per_row):
            row_start = row_num * max_chars_per_row
            row_end = min(row_start + max_chars_per_row, total_chars)
            
            # 创建行框架
            row_frame = QFrame()
            row_frame.setFixedHeight(35)  # 固定行高，防止按钮变形
            row_layout = QHBoxLayout(row_frame)
            row_layout.setContentsMargins(5, 2, 5, 2)
            row_layout.setSpacing(1)
            row_layout.setAlignment(Qt.AlignmentFlag.AlignLeft)
            
            # 添加该行的字符按钮
            for i in range(row_start, row_end):
                char = name_without_ext[i]
                btn = QPushButton(char)
                btn.setFixedSize(35, 25)  # 严格固定尺寸
                btn.setFont(QFont("Courier", 15))
                btn.clicked.connect(lambda checked, idx=i: self._on_char_click(idx))
                row_layout.addWidget(btn)
                self.current_char_buttons.append(btn)
            
            self.char_layout_inner.addWidget(row_frame)
        
        # 强制刷新布局
        self.char_container.updateGeometry()
        self.char_scroll.repaint()
    
    def _paint_range(self, start: int, end: int, color: str, bold: bool = True):
        """给 [start, end) 区间的字符按钮上色（越界自动裁剪）"""
        style = f"""
            QPushButton {{
                background-color: {color};
                color: black;
                border: 1px solid #cccccc;
                padding: 0px;
                margin: 0px;
                {'font-weight: bold;' if bold else ''}
            }}
        """
        limit = len(self.current_char_buttons)
        for i in range(max(0, start), min(end, limit)):
            self.current_char_buttons[i].setStyleSheet(style)
    
    def _apply_existing_selections(self):
        """按当前选择状态重绘所有字符按钮
        
        ✅ 状态是唯一真相：先全部恢复默认样式再按 selected_parts /
        required_parts / ignored_parts 重画，避免"取消选择后颜色残留"。
        """
        for btn in self.current_char_buttons:
            btn.setStyleSheet("")
        
        # 日期元素 / 时间戳
        for part_type, (start, end) in self.selected_parts.items():
            self._paint_range(start, end, self.color_map.get(part_type, 'white'))
        
        # 必现字符部分
        for start, end in self.required_parts:
            self._paint_range(start, end, self.color_map['required'])
        
        # 忽视字符部分
        for start, end in self.ignored_parts:
            self._paint_range(start, end, self.color_map['ignored'])
    
    def _on_char_click(self, char_index: int):
        """处理字符点击事件"""
        if self.selection_mode is None:
            return
        
        if self.selection_mode == 'timestamp':
            self._handle_timestamp_selection(char_index)
        elif self.selection_mode in ['required', 'ignored']:
            self._handle_special_selection(char_index)
        else:
            self._handle_date_part_selection(char_index)
    
    def _handle_timestamp_selection(self, char_index: int):
        """处理时间戳选择"""
        name_without_ext = self._filename_stem(self.current_filename)
        
        try:
            desired_length = int(self.timestamp_length_combo.currentText())
        except (TypeError, ValueError):
            QMessageBox.warning(self, self._get_text("warning"), "请选择有效的时间戳长度")
            return
        
        if desired_length <= 0 or not (0 <= char_index < len(name_without_ext)):
            return
        
        start_pos = char_index
        
        if not name_without_ext[start_pos].isdigit():
            QMessageBox.warning(self, self._get_text("warning"), "时间戳必须以数字开始")
            return
        
        end_pos = start_pos
        while (end_pos < len(name_without_ext) and 
               name_without_ext[end_pos].isdigit() and 
               end_pos - start_pos < desired_length):
            end_pos += 1
        
        if end_pos - start_pos != desired_length:
            QMessageBox.warning(self, self._get_text("warning"), 
                              f"未找到从位置{start_pos}开始的{desired_length}位连续数字")
            return
        
        # ✅ 时间戳区间内不能夹着必现/忽视字符（否则生成的规则区间重叠、必然错位）
        for start, end in list(self.required_parts) + list(self.ignored_parts):
            if start < end_pos and end > start_pos:
                QMessageBox.warning(
                    self, self._get_text("warning"),
                    "时间戳区间内还有必现/忽视字符\n请先点击「清除」再重新选择"
                )
                return
        
        # ✅ 时间戳与年月日互斥：真实提取器遇到 timestamp 组就不会再看年月日，
        #    这里必须把旧的年月日选择清掉，否则界面显示与生成的规则不一致。
        cleared = sorted(key for key in self.selected_parts if key != 'timestamp')
        self.selected_parts.clear()
        self.selected_parts['timestamp'] = (start_pos, end_pos)
        
        # ✅ 先按状态重绘（旧的时间戳高亮会被一起清掉，不再残留）
        self._apply_existing_selections()
        self._disable_date_buttons()
        self.complete_btn.setEnabled(True)
        
        if cleared:
            QMessageBox.information(
                self, self._get_text("info"),
                f"时间戳与年月日互斥，已自动清除: {', '.join(cleared)}"
            )
    
    def _collect_occupied_indices(self, exclude_part: str = None) -> set:
        """收集已被占用的字符下标（用于阻止选择区间跨越别的部分）"""
        occupied = set()
        for part_type, (start, end) in self.selected_parts.items():
            if part_type == exclude_part:
                continue
            occupied.update(range(start, end))
        for start, end in self.required_parts:
            occupied.update(range(start, end))
        for start, end in self.ignored_parts:
            occupied.update(range(start, end))
        return occupied
    
    def _handle_special_selection(self, char_index: int):
        """处理必现/忽视字符选择"""
        # 检查是否已被选择
        for part_type, (start, end) in self.selected_parts.items():
            if start <= char_index < end:
                QMessageBox.warning(self, self._get_text("warning"), f"字符位置 {char_index} 已被选择为 {part_type}")
                return
        
        # 检查必现部分
        for start, end in self.required_parts:
            if start <= char_index < end:
                if self.selection_mode == 'required':
                    new_required_parts = []
                    for s, e in self.required_parts:
                        if s <= char_index < e:
                            if s < char_index:
                                new_required_parts.append((s, char_index))
                            if char_index + 1 < e:
                                new_required_parts.append((char_index + 1, e))
                        else:
                            new_required_parts.append((s, e))
                    self.required_parts = new_required_parts
                    self._apply_existing_selections()
                    return
                else:
                    QMessageBox.warning(self, self._get_text("warning"), f"字符位置 {char_index} 已被选择为必现字符")
                    return
        
        # 检查忽视部分
        for start, end in self.ignored_parts:
            if start <= char_index < end:
                if self.selection_mode == 'ignored':
                    new_ignored_parts = []
                    for s, e in self.ignored_parts:
                        if s <= char_index < e:
                            if s < char_index:
                                new_ignored_parts.append((s, char_index))
                            if char_index + 1 < e:
                                new_ignored_parts.append((char_index + 1, e))
                        else:
                            new_ignored_parts.append((s, e))
                    self.ignored_parts = new_ignored_parts
                    self._apply_existing_selections()
                    return
                else:
                    QMessageBox.warning(self, self._get_text("warning"), f"字符位置 {char_index} 已被选择为忽视字符")
                    return
        
        # 添加到相应部分，然后统一重绘
        if self.selection_mode == 'required':
            self.required_parts.append((char_index, char_index + 1))
            self.required_parts.sort(key=lambda x: x[0])
        elif self.selection_mode == 'ignored':
            self.ignored_parts.append((char_index, char_index + 1))
            self.ignored_parts.sort(key=lambda x: x[0])
        else:
            return
        self._apply_existing_selections()
    
    def _handle_date_part_selection(self, char_index: int):
        """处理日期部分选择"""
        if self.selection_mode is None or self.selection_mode == 'timestamp':
            return
        
        # ✅ 时间戳已占用时不再叠加年月日（真实提取器看到 timestamp 组就忽略年月日）
        if 'timestamp' in self.selected_parts:
            QMessageBox.warning(
                self, self._get_text("warning"),
                "已选择时间戳，时间戳与年月日互斥\n请先点击「清除」后再选择年月日"
            )
            return
        
        # 检查是否被别的日期元素占用
        for part_type, (start, end) in self.selected_parts.items():
            if part_type == self.selection_mode:
                continue
            if start <= char_index < end:
                QMessageBox.warning(self, self._get_text("warning"), f"字符位置 {char_index} 已被选择为 {part_type}")
                return
        
        # 检查必现或忽视部分
        for start, end in self.required_parts:
            if start <= char_index < end:
                QMessageBox.warning(self, self._get_text("warning"), f"字符位置 {char_index} 已被选择为必现字符")
                return
        
        for start, end in self.ignored_parts:
            if start <= char_index < end:
                QMessageBox.warning(self, self._get_text("warning"), f"字符位置 {char_index} 已被选择为忽视字符")
                return
        
        # ✅ 同一元素再点一次是"扩展区间"，但绝不允许跨越已被别的部分占用的字符，
        #    否则区间会互相重叠，生成出 `(\d{7})(.*)` 这种谁也匹配不上的正则。
        current = self.selected_parts.get(self.selection_mode)
        if current is None:
            new_start, new_end = char_index, char_index + 1
        else:
            start, end = current
            new_start = min(start, char_index)
            new_end = max(end, char_index + 1)
        
        occupied = self._collect_occupied_indices(exclude_part=self.selection_mode)
        crossing = [i for i in range(new_start, new_end) if i in occupied]
        if crossing:
            QMessageBox.warning(
                self, self._get_text("warning"),
                f"{self.selection_mode} 的选择区间不能跨越已被占用的字符（位置 {crossing[0]}）"
            )
            return
        
        self.selected_parts[self.selection_mode] = (new_start, new_end)
        self._apply_existing_selections()
        self._check_completion_conditions()
    
    def _select_element(self, element_type: str):
        """选择元素类型"""
        self.selection_mode = element_type
        
        # 重置所有按钮样式（清空自定义样式，恢复默认）
        self._reset_button_styles()
        
        # 高亮对应按钮 - 只修改背景色，使用 palette 方式避免覆盖其他样式
        btn_map = {
            'year': self.year_btn,
            'month': self.month_btn,
            'day': self.day_btn,
            'hour': self.hour_btn,
            'minute': self.minute_btn,
            'second': self.second_btn,
            'timestamp': self.timestamp_btn,
            'required': self.required_btn,
            'ignored': self.ignored_btn
        }
        
        if element_type in btn_map and btn_map[element_type]:
            btn = btn_map[element_type]
            # 只设置背景色属性，不覆盖完整样式表
            btn.setStyleSheet("background-color: #4A90E2; color: white;")
    
    def _reset_button_styles(self):
        """重置所有按钮样式"""
        buttons = [
            self.year_btn, self.month_btn, self.day_btn,
            self.hour_btn, self.minute_btn, self.second_btn,
            self.timestamp_btn, self.required_btn, self.ignored_btn
        ]
        for btn in buttons:
            if btn:
                btn.setStyleSheet("")
    
    def _reset_button_states(self):
        """重置按钮状态"""
        self._reset_button_styles()
    
    def _disable_date_buttons(self):
        """禁用日期按钮"""
        buttons = [
            self.year_btn, self.month_btn, self.day_btn,
            self.hour_btn, self.minute_btn, self.second_btn,
            self.required_btn, self.ignored_btn
        ]
        for btn in buttons:
            if btn:
                btn.setEnabled(False)
    
    def _enable_all_date_buttons(self):
        """启用所有日期按钮"""
        buttons = [
            self.year_btn, self.month_btn, self.day_btn,
            self.hour_btn, self.minute_btn, self.second_btn,
            self.required_btn, self.ignored_btn
        ]
        for btn in buttons:
            if btn:
                btn.setEnabled(True)
    
    def _check_completion_conditions(self):
        """检查完成条件（年/月/日齐全，或已选时间戳）"""
        # 局部量故意不叫 required_parts：那是"必现字符"列表，语义完全不同
        core_date_parts = ['year', 'month', 'day']
        all_required_present = all(part in self.selected_parts for part in core_date_parts)
        has_timestamp = 'timestamp' in self.selected_parts
        
        self.complete_btn.setEnabled(all_required_present or has_timestamp)
    
    def _clear_selection(self):
        """清除当前选择（数据 + 高亮 + 测试结果，全部回到初始状态）"""
        # 清空选择数据
        self.selected_parts.clear()
        self.required_parts.clear()
        self.ignored_parts.clear()
        self.selection_mode = None
        
        # 重置按钮
        self._reset_button_states()
        self._enable_all_date_buttons()
        self.complete_btn.setEnabled(False)
        
        # ✅ 字符按钮恢复默认样式（setStyleSheet("") 才会跟随主题，
        #    旧实现硬写 color: white，浅色主题下文字会"消失"）
        self._apply_existing_selections()
        
        # ✅ 旧的测试结果也必须清掉，否则界面显示的是上一次选择的结果
        self.matched_listbox.clear()
        self.unmatched_listbox.clear()
        self.test_result_label.setText("请先点击测试按钮以查看结果")
        self.regex_label.clear()
    
    def _test_regex(self):
        """测试生成的正则表达式（判定口径与真实提取器一致）"""
        if not self.selected_parts and not self.required_parts and not self.ignored_parts:
            QMessageBox.warning(self, self._get_text("warning"), "请先选择日期元素或设置必现/忽视字符")
            return
        
        try:
            regex_pattern, group_mapping, ignored_groups = self._generate_improved_regex_pattern()
            report = self._evaluate_pattern_on_samples(regex_pattern, group_mapping, ignored_groups)
        except Exception as e:  # noqa: BLE001 - Qt 槽内异常不能把界面留在半更新状态
            import traceback
            logger.error(f"测试正则表达式失败: {e}\n{traceback.format_exc()}")
            QMessageBox.critical(self, self._get_text("error"), f"测试正则表达式失败: {str(e)}")
            return
        
        self.matched_listbox.clear()
        self.unmatched_listbox.clear()
        
        for filename in report["matched"]:
            self.matched_listbox.addItem(filename)
        
        # 正则命中但日期不合法（如 13 月 / 45 日）的文件，真实提取器同样提不出日期，
        # 因此一并放进"不匹配"，避免面板给出过于乐观的结论。
        for filename in report["invalid_date"] + report["unmatched"]:
            self.unmatched_listbox.addItem(filename)
        
        total_count = len(report["matched"]) + len(report["invalid_date"]) + len(report["unmatched"])
        
        if report["error"]:
            self.test_result_label.setText(f"正则表达式无效，无法测试: {report['error']}")
            QMessageBox.warning(self, self._get_text("warning"), f"正则表达式无效: {report['error']}")
            return
        
        result_text = (f"正则表达式: {regex_pattern} | "
                      f"匹配: {len(report['matched'])}, "
                      f"不匹配: {len(report['invalid_date']) + len(report['unmatched'])}, "
                      f"总计: {total_count}")
        if report["invalid_date"]:
            result_text += f"（其中正则命中但日期无效: {len(report['invalid_date'])}）"
        if report["samples"]:
            sample_text = "; ".join(
                f"{name} → {dt.strftime('%Y-%m-%d %H:%M:%S')}"
                for name, dt in report["samples"]
            )
            result_text += f"\n示例识别结果: {sample_text}"
        
        self.test_result_label.setText(result_text)
    
    # ------------------------------------------------------------------ #
    # 与真实提取器对齐的助手（extractors/filename.py + extractors/base.py）
    # 「测试」面板必须用与生产端完全相同的口径判定，否则面板通过、实际提不出日期。
    # ⚠️ 以下逻辑是对 filename.py 的镜像实现，改动前请先对照该文件。
    # ------------------------------------------------------------------ #
    @staticmethod
    def _filename_stem(filename: str) -> str:
        """取"不含扩展名"的文件名
        
        与 filename.py 的 ``_get_filename_without_extension`` 完全一致：
        只去掉"看起来是扩展名"的后缀，``2023.05.06.12.30.45`` 里的 ``.45``
        属于日期，必须保留（旧实现统一 splitext，会把它当扩展名切掉）。
        """
        basename = os.path.basename(str(filename))
        stem, ext = os.path.splitext(basename)
        if not ext:
            return basename
        if _NUMERIC_SUFFIX_RE.match(ext[1:]):
            return basename
        return stem
    
    @staticmethod
    def _build_datetime(year, month, day, hour='0', minute='0', second='0') -> Optional[datetime]:
        """校验收敛的构造入口：字段非法就返回 None，绝不抛异常（镜像 filename.py）"""
        try:
            y, mo, d = int(year), int(month), int(day)
            h, mi, s = int(hour or 0), int(minute or 0), int(second or 0)
        except (TypeError, ValueError):
            return None
        
        if not (1 <= mo <= 12 and 1 <= d <= 31):
            return None
        if not (0 <= h <= 23 and 0 <= mi <= 59 and 0 <= s <= 59):
            return None
        
        try:
            return datetime(y, mo, d, h, mi, s)
        except ValueError:
            return None
    
    @staticmethod
    def _group_value(groups: list, mapping: Dict[str, int], key: str, default: str = '') -> str:
        """从（已过滤的）捕获组列表中取值（镜像 filename.py）"""
        index = mapping.get(key, 0)
        if 0 < index <= len(groups):
            return groups[index - 1] or default
        return default
    
    @staticmethod
    def _adjusted_to_raw_index(adjusted_index: int, total_groups: int,
                               ignored_groups: List[int]) -> int:
        """把"过滤后的组序号"换算回"原始 match.groups() 的序号"（1 基，镜像 filename.py）"""
        seen = 0
        for raw_index in range(1, total_groups + 1):
            if raw_index in ignored_groups:
                continue
            seen += 1
            if seen == adjusted_index:
                return raw_index
        return 0
    
    def _is_valid_date(self, dt: datetime) -> bool:
        """年份范围校验（镜像 extractors/base.py 的 _is_valid_date）

        规则：``[当前年份 - max_years_past, 现在 + future_date_buffer_days]``。
        """
        if not dt:
            return False
        try:
            max_years_past = int(self._get_config_value('max_years_past', _DEFAULT_MAX_YEARS_PAST))
        except (TypeError, ValueError):
            max_years_past = _DEFAULT_MAX_YEARS_PAST
        try:
            buffer_days = int(self._get_config_value('future_date_buffer_days',
                                                     _DEFAULT_FUTURE_BUFFER_DAYS) or 0)
        except (TypeError, ValueError):
            buffer_days = _DEFAULT_FUTURE_BUFFER_DAYS
        
        now = datetime.now()
        min_date = datetime(now.year - max_years_past, 1, 1)
        max_date = now + timedelta(days=buffer_days)
        return min_date <= dt <= max_date
    
    def _datetime_from_timestamp(self, match, stem: str, groups, filtered_groups,
                                 ignored_groups: List[int],
                                 adjusted_index: int) -> Optional[datetime]:
        """把时间戳捕获组转成 datetime（镜像 filename.py）
        
        关键：捕获到的数字必须是"独立数字串"。否则 ``photo_1678888888888``
        里的前 10 位会被当成秒级时间戳，得出 1970/2009 之类的荒谬日期。
        """
        try:
            if not (0 < adjusted_index <= len(filtered_groups)):
                return None
            raw = filtered_groups[adjusted_index - 1]
            if not raw or not raw.isdigit():
                return None
            
            # 换算回原始组号，再检查该数字串在文件名中的边界
            raw_index = self._adjusted_to_raw_index(adjusted_index, len(groups), ignored_groups)
            if raw_index:
                start, end = match.span(raw_index)
                if start > 0 and stem[start - 1].isdigit():
                    return None
                if end < len(stem) and stem[end].isdigit():
                    return None
            
            length = len(raw)
            if length == 13:
                timestamp = int(raw) / 1000
            elif length >= 16:
                timestamp = int(raw) / 1_000_000
            elif length >= 12:  # 毫秒但少了 1-2 位
                timestamp = int(raw) / 1000
            else:               # 10 位及以下视作秒
                timestamp = int(raw)
            
            dt = datetime.fromtimestamp(timestamp).replace(microsecond=0)
            if dt.year < TIMESTAMP_MIN_YEAR:
                return None
            return dt
        except (ValueError, OSError, OverflowError):
            return None
    
    def _judge_match(self, match, stem: str,
                     group_mapping: Dict[str, int],
                     ignored_groups: List[int]) -> Optional[datetime]:
        """把一次正则匹配转换成 datetime（镜像 filename.py 的 _datetime_from_match）
        
        返回 None 表示"虽然正则命中，但真实提取器产不出日期"。
        年份范围校验由调用方用 _is_valid_date 完成（与提取器流程一致）。
        """
        groups = match.groups()
        filtered_groups = [group for index, group in enumerate(groups)
                           if (index + 1) not in ignored_groups]
        
        adjusted_mapping: Dict[str, int] = {}
        for key, original_index in group_mapping.items():
            new_index = original_index
            for ignored in ignored_groups:
                if ignored < original_index:
                    new_index -= 1
            if 0 < new_index <= len(filtered_groups):
                adjusted_mapping[key] = new_index
        
        # ---- 时间戳 ----
        if 'timestamp' in adjusted_mapping:
            dt = self._datetime_from_timestamp(
                match, stem, groups, filtered_groups, ignored_groups,
                adjusted_mapping['timestamp'],
            )
            if dt is not None:
                return dt
            # 时间戳解析失败则继续尝试按年月日解析（与提取器一致）
        
        # ---- 年月日 ----
        year = self._group_value(filtered_groups, adjusted_mapping, 'year')
        if not year:
            return None
        
        # ✅ 两位年份补全：先按当前世纪补，超出当前年份则回退一个世纪
        if len(year) == 2:
            current_year = datetime.now().year
            century = current_year // 100
            full_year = int(f"{century}{year}")
            if full_year > current_year:
                full_year = int(f"{century - 1}{year}")
            year = str(full_year)
        
        month = self._group_value(filtered_groups, adjusted_mapping, 'month')
        day = self._group_value(filtered_groups, adjusted_mapping, 'day')
        if not (month and day):
            return None
        
        hour = self._group_value(filtered_groups, adjusted_mapping, 'hour', '00')
        minute = self._group_value(filtered_groups, adjusted_mapping, 'minute', '00')
        second = self._group_value(filtered_groups, adjusted_mapping, 'second', '00')
        
        return self._build_datetime(year, month, day, hour, minute, second)
    
    def _evaluate_pattern_on_samples(self, pattern: str,
                                     group_mapping: Dict[str, int],
                                     ignored_groups: List[int]) -> Dict[str, Any]:
        """在样本文件上评估模式（判定口径 = 真实文件名提取器）
        
        返回 {'matched', 'invalid_date', 'unmatched', 'samples', 'error'}：
        - matched:      正则命中 **且** 能解出通过 _is_valid_date 的日期
        - invalid_date: 正则命中但日期非法（13 月 / 45 日 / 年份越界 / 时间戳边界不符…）
        - unmatched:    正则不命中
        """
        report: Dict[str, Any] = {"matched": [], "invalid_date": [],
                                  "unmatched": [], "samples": [], "error": None}
        total_count = self.file_listbox.count()
        
        try:
            compiled_pattern = re.compile(pattern, re.IGNORECASE)
        except re.error as e:
            logger.warning(f"正则表达式无效，无法测试: {pattern}, 错误: {e}")
            report["error"] = str(e)
            report["unmatched"] = [self.file_listbox.item(i).text() for i in range(total_count)]
            return report
        
        for i in range(total_count):
            filename = self.file_listbox.item(i).text()
            stem = self._filename_stem(filename)
            
            try:
                match = compiled_pattern.search(stem)
            except Exception as e:  # noqa: BLE001
                logger.warning(f"测试正则表达式失败: {filename}, 错误: {e}")
                report["unmatched"].append(filename)
                continue
            
            if not match:
                report["unmatched"].append(filename)
                continue
            
            dt = self._judge_match(match, stem, group_mapping or {}, ignored_groups or [])
            if dt is not None and self._is_valid_date(dt):
                report["matched"].append(filename)
                if len(report["samples"]) < 3:
                    report["samples"].append((filename, dt))
            else:
                report["invalid_date"].append(filename)
        
        return report
    
    def _generate_improved_regex_pattern(self) -> Tuple[str, Dict[str, int], List[int]]:
        """改进的正则表达式生成方法
        
        ✅ 生成正则的同时同步维护捕获组编号（填充用的 (.*) 也是捕获组），
        返回 (pattern, group_mapping, ignored_groups)：
        - group_mapping: 日期元素/时间戳 -> 组号（提取器按组号取值）
        - ignored_groups: 需要忽略的组号（填充段 + 忽视字符段）
        ⚠️ 调用方禁止再顺序推导组号，必须直接使用这里返回的 mapping。
        """
        name_without_ext = self._filename_stem(self.current_filename)
        
        if 'timestamp' in self.selected_parts:
            start, end = self.selected_parts['timestamp']
            length = end - start
            
            temp_selected_parts = [{
                'start': start, 'end': end, 'type': 'timestamp',
                'length': length, 'text': name_without_ext[start:end]
            }]
            
            for start_req, end_req in self.required_parts:
                temp_selected_parts.append({
                    'start': start_req, 'end': end_req, 'type': 'required',
                    'text': name_without_ext[start_req:end_req]
                })
            
            for start_ign, end_ign in self.ignored_parts:
                temp_selected_parts.append({
                    'start': start_ign, 'end': end_ign, 'type': 'ignored',
                    'text': name_without_ext[start_ign:end_ign]
                })
            
            temp_selected_parts.sort(key=lambda x: x['start'])
            
            full_pattern = [r'^']
            current_pos = 0
            
            # ✅ 同步记录捕获组编号：每追加一个捕获组就自增
            group_mapping: Dict[str, int] = {}
            ignored_groups: List[int] = []
            group_counter = 0
            
            for part in temp_selected_parts:
                if part['start'] < current_pos:
                    # ✅ 防御：区间重叠会生成互相矛盾的组（用户界面已阻止，这里兜底）
                    logger.warning(f"忽略重叠的选择区间: {part}")
                    continue
                if part['start'] > current_pos:
                    full_pattern.append(r'(.*)')
                    group_counter += 1
                    ignored_groups.append(group_counter)
                
                if part['type'] == 'timestamp':
                    full_pattern.append(r'(\d{' + str(part['length']) + r'})')
                    group_counter += 1
                    group_mapping['timestamp'] = group_counter
                elif part['type'] == 'required':
                    escaped_chars = re.escape(part['text'])
                    full_pattern.append(f"({escaped_chars})")
                    group_counter += 1
                elif part['type'] == 'ignored':
                    full_pattern.append(r'(.*)')
                    group_counter += 1
                    ignored_groups.append(group_counter)
                
                current_pos = part['end']
            
            if current_pos < len(name_without_ext):
                full_pattern.append(r'(.*)')
                group_counter += 1
                ignored_groups.append(group_counter)
            
            full_pattern.append(r'$')
            
            return ''.join(full_pattern), group_mapping, ignored_groups
        else:
            all_selected_parts = []
            
            # 顺序只用于"同一 start 时的稳定排序"，长度一律取实际选中长度
            for part_name in ('year', 'month', 'day', 'hour', 'minute', 'second'):
                if part_name in self.selected_parts:
                    start, end = self.selected_parts[part_name]
                    all_selected_parts.append({
                        'start': start, 'end': end, 'type': 'date',
                        'subtype': part_name, 'length': end - start,
                        'text': name_without_ext[start:end]
                    })
            
            for start, end in self.required_parts:
                all_selected_parts.append({
                    'start': start, 'end': end, 'type': 'required',
                    'text': name_without_ext[start:end]
                })
            
            for start, end in self.ignored_parts:
                all_selected_parts.append({
                    'start': start, 'end': end, 'type': 'ignored',
                    'text': name_without_ext[start:end]
                })
            
            all_selected_parts.sort(key=lambda x: x['start'])
            
            if not all_selected_parts:
                return r'^.*$', {}, []
            
            full_pattern = [r'^']
            current_pos = 0
            
            # ✅ 同步记录捕获组编号：每追加一个捕获组就自增
            group_mapping: Dict[str, int] = {}
            ignored_groups: List[int] = []
            group_counter = 0
            
            for part in all_selected_parts:
                if part['start'] < current_pos:
                    # ✅ 防御：区间重叠会生成互相矛盾的组（用户界面已阻止，这里兜底）
                    logger.warning(f"忽略重叠的选择区间: {part}")
                    continue
                if part['start'] > current_pos:
                    full_pattern.append(r'(.*)')
                    group_counter += 1
                    ignored_groups.append(group_counter)
                
                if part['type'] == 'date':
                    actual_length = part['length']
                    if actual_length <= 0:
                        default_len_map = {
                            'year': 4, 'month': 2, 'day': 2,
                            'hour': 2, 'minute': 2, 'second': 2
                        }
                        actual_length = default_len_map.get(part['subtype'], 2)
                    full_pattern.append(r'(\d{' + str(actual_length) + r'})')
                    group_counter += 1
                    group_mapping[part['subtype']] = group_counter
                elif part['type'] == 'required':
                    escaped_chars = re.escape(part['text'])
                    full_pattern.append(f"({escaped_chars})")
                    group_counter += 1
                elif part['type'] == 'ignored':
                    full_pattern.append(r'(.*)')
                    group_counter += 1
                    ignored_groups.append(group_counter)
                
                current_pos = part['end']
            
            if current_pos < len(name_without_ext):
                full_pattern.append(r'(.*)')
                group_counter += 1
                ignored_groups.append(group_counter)
            
            full_pattern.append(r'$')
            
            return ''.join(full_pattern), group_mapping, ignored_groups
    
    def _complete_selection(self):
        """完成选择（只预览正则，不写盘）"""
        if not self.selected_parts and not self.required_parts and not self.ignored_parts:
            QMessageBox.warning(self, self._get_text("warning"), "请先选择日期元素或设置必现/忽视字符")
            return
        
        try:
            regex_pattern, group_mapping, _ignored_groups = self._generate_improved_regex_pattern()
        except Exception as e:  # noqa: BLE001 - Qt 槽内异常不能把界面留在半更新状态
            logger.error(f"生成正则表达式失败: {e}")
            QMessageBox.critical(self, self._get_text("error"), f"生成正则表达式失败: {str(e)}")
            return
        
        if not group_mapping:
            self.regex_label.setText("当前选择不含年/月/日或时间戳，生成的规则无法提取日期")
            return
        self.regex_label.setText(f"生成的正则表达式: {regex_pattern}")
    
    def _validate_pattern_name(self):
        """验证模式名称"""
        pattern_name = self.pattern_name_input.text().strip()
        self.save_button.setEnabled(bool(pattern_name))
    
    def _save_current_pattern(self):
        """保存当前模式"""
        self.pattern_name = self.pattern_name_input.text().strip()
        if not self.pattern_name:
            QMessageBox.warning(self, self._get_text("warning"), "模式名称不能为空")
            return
        
        # ✅ 正则与组号一次生成，保存时直接使用，禁止二次推导
        try:
            regex_pattern, group_mapping, ignored_groups = self._generate_improved_regex_pattern()
        except Exception as e:  # noqa: BLE001
            logger.error(f"生成正则表达式失败: {e}")
            QMessageBox.critical(self, self._get_text("error"), f"生成正则表达式失败: {str(e)}")
            return
        
        # ✅ 没有日期组（只选了必现/忽视字符）的规则在真实提取器里永远提不出日期，拒绝保存
        if not group_mapping:
            QMessageBox.warning(
                self, self._get_text("warning"),
                "当前选择不含年/月/日或时间戳\n这样的规则无法提取日期，请先选择日期元素（或时间戳）"
            )
            return
        
        confirm = QMessageBox.question(
            self,
            "确认",
            f"模式名称: {self.pattern_name}\n确定保存以下正则表达式?\n{regex_pattern}",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        
        if confirm != QMessageBox.StandardButton.Yes:
            return
        
        status = self._save_pattern_to_config(regex_pattern, group_mapping, ignored_groups)
        if status == "aborted":
            return
        
        action_text = "已覆盖同名模式" if status == "replaced" else "已添加新模式"
        QMessageBox.information(
            self,
            "成功",
            f"正则表达式已保存到配置（{action_text}）:\n"
            f"模式名称: {self.pattern_name}\n{regex_pattern}"
        )
        
        self.pattern_name_input.clear()
        self.regex_label.clear()
    
    def _save_pattern_to_config(self, pattern: str,
                                group_mapping: Dict[str, int],
                                ignored_groups: List[int]) -> str:
        """将模式保存到 patterns.json 文件
        
        参数:
            pattern: 生成的正则表达式
            group_mapping: 日期元素/时间戳 -> 组号（由 _generate_improved_regex_pattern 同步给出）
            ignored_groups: 需要忽略的组号（填充段 + 忽视字符段）
        
        返回:
            "saved"（新增）/ "replaced"（覆盖同名）/ "aborted"（已提示用户，未写盘）
        """
        # ✅ 程序目录回退（不再使用 os.getcwd()，避免打包后写错目录）
        target_dir = self.base_dir or str(platform_utils.app_dir())
        try:
            target_dir = os.fspath(target_dir)
        except TypeError:
            target_dir = str(platform_utils.app_dir())
        if not os.path.isdir(target_dir):
            # ✅ base_dir 传错/被删时不要"顺手创建"一个目录把 rules 写到没人读取的地方
            fallback_dir = str(platform_utils.app_dir())
            logger.warning(f"base_dir 不存在，patterns.json 回退到程序目录: {target_dir} -> {fallback_dir}")
            target_dir = fallback_dir
        patterns_file_path = os.path.join(target_dir, 'patterns.json')
        
        # ✅ 文件不存在则新建；文件存在但解析失败则中止保存，避免把已有规则整体覆盖掉
        patterns_data, read_ok = safe_io.read_json_file(
            patterns_file_path, default=None, quarantine_on_error=False
        )
        if patterns_data is None:
            if os.path.exists(patterns_file_path) and not read_ok:
                logger.error(f"patterns.json 解析失败，已中止保存: {patterns_file_path}")
                QMessageBox.critical(
                    self, "错误",
                    f"patterns.json 内容无法解析，已中止保存以免覆盖原有规则:\n{patterns_file_path}"
                )
                return "aborted"
            patterns_data = {"FileNamePatterns": []}
        elif not isinstance(patterns_data, dict):
            # ✅ 顶层不是字典（例如被写成了一个 list）——直接覆盖会毁掉用户数据
            logger.error(f"patterns.json 顶层不是字典，已中止保存: {patterns_file_path}")
            QMessageBox.critical(
                self, "错误",
                f"patterns.json 顶层结构不是对象，已中止保存以免覆盖原有规则:\n"
                f"{patterns_file_path}\n请先手工备份并修正该文件。"
            )
            return "aborted"
        
        if "FileNamePatterns" not in patterns_data:
            patterns_data["FileNamePatterns"] = []
        elif not isinstance(patterns_data["FileNamePatterns"], list):
            # ✅ FileNamePatterns 不是数组时 append 会抛 AttributeError（旧实现的崩溃点）
            logger.error(f"patterns.json 的 FileNamePatterns 不是数组，已中止保存: {patterns_file_path}")
            QMessageBox.critical(
                self, "错误",
                f"patterns.json 的 FileNamePatterns 不是数组，已中止保存以免覆盖原有规则:\n"
                f"{patterns_file_path}\n请先手工备份并修正该文件。"
            )
            return "aborted"
        
        new_pattern = {
            "name": self.pattern_name,
            "pattern": pattern,
            # ✅ 直接使用生成阶段同步得到的组号，不再顺序累加推导
            "group_mapping": dict(group_mapping)
        }
        if ignored_groups:
            new_pattern["ignored_groups"] = list(ignored_groups)
        
        if 'timestamp' in self.selected_parts:
            # ✅ 时间戳长度取实际选中长度（与下拉框当前值无关）
            timestamp_start, timestamp_end = self.selected_parts['timestamp']
            new_pattern["timestamp_length"] = timestamp_end - timestamp_start
        
        # ✅ 同名模式原地替换：编辑已有规则后再保存不会产生重复条目
        existing_index = None
        for index, item in enumerate(patterns_data["FileNamePatterns"]):
            if isinstance(item, dict) and item.get("name") == self.pattern_name:
                existing_index = index
                break
        
        if existing_index is None:
            patterns_data["FileNamePatterns"].append(new_pattern)
            status = "saved"
        else:
            patterns_data["FileNamePatterns"][existing_index] = new_pattern
            status = "replaced"
        
        try:
            safe_io.atomic_write_json(patterns_file_path, patterns_data, indent=4)
        except Exception as e:
            logger.error(f"保存模式配置文件时出错: {patterns_file_path}, 错误: {e}")
            QMessageBox.critical(self, "错误", f"保存模式配置文件时出错: {str(e)}")
            return "aborted"
        
        logger.info(f"模式已保存({status}): {self.pattern_name} -> {patterns_file_path}")
        self.pattern_saved.emit(new_pattern)
        return status
