"""
配置编辑器对话框 - 独立模块
提供完整的配置编辑功能，包括：
1. 提取器配置（启用/禁用、权重、config JSON）
2. 文件名模式配置（patterns 列表的可视化编辑）
3. 系统通用配置（source_dir, output_dir, supported_formats等）
4. GUI 配置（theme, window_size等）
"""
import json
import logging
import os
import re

from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QFormLayout,
    QLabel, QLineEdit, QPushButton, QCheckBox,
    QSpinBox, QComboBox, QTabWidget,
    QWidget, QScrollArea, QMessageBox
)

from infra import safe_io
from ui.magic_tools import MagicToolsDialog
from resources.languages import extractor_description, extractor_display_name

logger = logging.getLogger(__name__)

# ✅ 导入多语言支持
try:
    from resources.languages import LANGUAGE_MAP
except ImportError:
    LANGUAGE_MAP = {"zh": {}, "en": {}}


class ConfigEditorDialog(QDialog):
    """配置编辑器对话框 - 完整版"""
    
    def __init__(self, parent=None, config_manager=None, base_dir=None):
        super().__init__(parent)
        self.config_manager = config_manager
        self.base_dir = base_dir
        
        # ✅ 从父窗口或配置中获取当前语言
        if parent and hasattr(parent, 'language'):
            self.language = parent.language
        else:
            self.language = config_manager.get("General", "language", "zh") if config_manager else "zh"
        
        self.setWindowTitle(self._get_text("app_title"))
        self.resize(1000, 750)
        
        # 防止重复加载标记
        self._config_loaded = False
        
        # 先初始化存储控件的字典
        self.extractor_widgets = []
        self.pattern_widgets = []
        self.system_fields = {}
        self.base_dir=base_dir
        
        self._init_ui()
        self._load_config()
    
    def _get_text(self, key: str) -> str:
        """获取多语言文本"""
        return LANGUAGE_MAP.get(self.language, {}).get(key, key)
    
    def _init_ui(self):
        """初始化 UI"""
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(15, 15, 15, 15)
        main_layout.setSpacing(10)
        
        # 创建标签页
        tab_widget = QTabWidget()
        
        # 提取器配置标签页
        extractor_tab = self._create_extractor_tab()
        tab_widget.addTab(extractor_tab, self._get_text("extractor_config_tab"))
        
        # 文件名模式标签页
        pattern_tab = self._create_pattern_tab()
        tab_widget.addTab(pattern_tab, self._get_text("pattern_tab"))
        
        # 系统配置标签页
        system_tab = self._create_system_tab()
        tab_widget.addTab(system_tab, self._get_text("system_config_tab"))
        
        main_layout.addWidget(tab_widget)
        
        # 按钮区域
        btn_layout = QHBoxLayout()
        btn_layout.addStretch()
        
        save_btn = QPushButton(self._get_text("save_config"))
        save_btn.setFixedHeight(35)
        save_btn.setMinimumWidth(100)
        save_btn.clicked.connect(self._save_config)
        btn_layout.addWidget(save_btn)
        
        cancel_btn = QPushButton(self._get_text("cancel"))
        cancel_btn.setFixedHeight(35)
        cancel_btn.setMinimumWidth(80)
        cancel_btn.clicked.connect(self.reject)
        btn_layout.addWidget(cancel_btn)
        
        main_layout.addLayout(btn_layout)
    
    def _create_extractor_tab(self):
        """创建提取器配置标签页"""
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(5, 5, 5, 5)
        layout.setSpacing(5)
        
        # 说明标签
        info_label = QLabel(self._get_text("extractors_desc_full"))
        info_label.setWordWrap(True)
        layout.addWidget(info_label)
        
        # 表格头部
        header_widget = QWidget()
        header_layout = QHBoxLayout(header_widget)
        header_layout.setContentsMargins(10, 5, 10, 5)
        
        header_layout.addWidget(QLabel(f"<b>{self._get_text('extractor_name')}</b>"), stretch=2)
        header_layout.addWidget(QLabel(f"<b>{self._get_text('enabled')}</b>"), stretch=1)
        header_layout.addWidget(QLabel(f"<b>{self._get_text('config')}</b>"), stretch=3)
        
        layout.addWidget(header_widget)
        
        # 分隔线
        line = QLabel()
        line.setFixedHeight(2)
        line.setStyleSheet("background-color: #ddd;")
        layout.addWidget(line)
        
        # 滚动区域
        scroll_area = QScrollArea()
        scroll_area.setWidgetResizable(True)
        scroll_content = QWidget()
        self.extractors_layout = QVBoxLayout(scroll_content)
        self.extractors_layout.setContentsMargins(5, 5, 5, 5)
        self.extractors_layout.setSpacing(5)
        scroll_area.setWidget(scroll_content)
        layout.addWidget(scroll_area)
        
        return widget
    
    def _create_pattern_tab(self):
        """创建文件名模式标签页"""
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(5, 5, 5, 5)
        layout.setSpacing(5)
        
        # 说明标签
        info_label = QLabel(self._get_text("patterns_desc"))
        info_label.setWordWrap(True)
        layout.addWidget(info_label)
        
        # 滚动区域显示模式列表（只读）
        scroll_area = QScrollArea()
        scroll_area.setWidgetResizable(True)
        scroll_content = QWidget()
        self.patterns_layout = QVBoxLayout(scroll_content)
        self.patterns_layout.setContentsMargins(5, 5, 5, 5)
        self.patterns_layout.setSpacing(5)
        scroll_area.setWidget(scroll_content)
        layout.addWidget(scroll_area)
        
        # 按钮 - 只保留打开魔术工具
        btn_container = QWidget()
        btn_layout = QHBoxLayout(btn_container)
        btn_layout.setContentsMargins(0, 0, 0, 0)
        
        magic_btn = QPushButton(self._get_text("open_magic_tools"))
        magic_btn.clicked.connect(self._open_magic_tools)
        btn_layout.addWidget(magic_btn)
        
        btn_layout.addStretch()
        
        layout.addWidget(btn_container)
        
        return widget
    
    def _refresh_patterns_after_save(self):
        """魔术工具保存后刷新模式列表"""
        # ✅ 使用公开方法重新加载 patterns.json（不再调用私有的 _load_configs）
        if self.config_manager is not None:
            self.config_manager.reload_patterns()
        # 重新加载模式显示
        self._load_patterns()
    
    def _create_system_tab(self):
        """创建系统配置标签页"""
        widget = QWidget()
        layout = QFormLayout(widget)
        layout.setSpacing(8)
        
        # 源目录
        source_input = QLineEdit()
        source_input.setToolTip(self._get_text("tooltip_source_dir"))
        layout.addRow(self._get_text("source_dir"), source_input)
        self.system_fields['source_dir'] = source_input
        
        # 输出目录
        output_input = QLineEdit()
        output_input.setToolTip(self._get_text("tooltip_output_dir"))
        layout.addRow(self._get_text("output_dir"), output_input)
        self.system_fields['output_dir'] = output_input
        
        # 支持的文件格式
        formats_input = QLineEdit()
        formats_input.setPlaceholderText(".jpg,.jpeg,.png,...")
        formats_input.setToolTip(self._get_text("tooltip_supported_formats"))
        layout.addRow(self._get_text("supported_formats_label"), formats_input)
        self.system_fields['supported_formats'] = formats_input
        
        # 进度更新间隔
        progress_spin = QSpinBox()
        progress_spin.setRange(1, 1000)
        progress_spin.setToolTip(self._get_text("tooltip_progress_interval"))
        layout.addRow(self._get_text("progress_interval_label"), progress_spin)
        self.system_fields['progress_interval'] = progress_spin
        
        # 最大过去年数
        past_spin = QSpinBox()
        past_spin.setRange(0, 100)
        past_spin.setToolTip(self._get_text("tooltip_max_year_limit"))
        layout.addRow(self._get_text("max_years_past"), past_spin)
        self.system_fields['max_years_past'] = past_spin
        
        # 未来日期缓冲天数
        buffer_spin = QSpinBox()
        buffer_spin.setRange(0, 365)
        buffer_spin.setValue(0)
        buffer_spin.setSuffix(self._get_text("auto_detect_suffix").replace(" (0=自动)", " 天") if self.language == "zh" else " days")
        buffer_spin.setToolTip(self._get_text("tooltip_future_date_buffer"))
        layout.addRow(self._get_text("future_date_buffer_label"), buffer_spin)
        self.system_fields['future_date_buffer_days'] = buffer_spin
        
        # ✅ 矫正修改时间
        correct_mtime_check = QCheckBox(self._get_text("enabled"))
        correct_mtime_check.setChecked(True)  # 默认开启
        correct_mtime_check.setToolTip(self._get_text("tooltip_correct_mtime"))
        layout.addRow("矫正修改时间", correct_mtime_check)
        self.system_fields['correct_mtime_on_operation'] = correct_mtime_check
        
        # 使用修改时间作为后备 - ✅ 已移除，该功能移到权重设置中
        # modtime_check = QCheckBox(self._get_text("enabled"))
        # layout.addRow(self._get_text("use_modtime_fallback_label"), modtime_check)
        # self.system_fields['use_modtime_as_fallback'] = modtime_check
        
        # 扫描所有文件
        scan_all_check = QCheckBox(self._get_text("enabled"))
        scan_all_check.setToolTip(self._get_text("tooltip_scan_all_files"))
        layout.addRow(self._get_text("scan_all_files_label"), scan_all_check)
        self.system_fields['scan_all_files'] = scan_all_check
        
        # 多进程处理
        multiprocess_check = QCheckBox(self._get_text("enabled"))
        multiprocess_check.setToolTip(self._get_text("tooltip_enable_multiprocess"))
        layout.addRow(self._get_text("enable_multiprocess_label"), multiprocess_check)
        self.system_fields['use_multiprocess'] = multiprocess_check

        # 分析缓存：关掉则每次都全量重新分析（保证用的是最新识别结果）
        cache_check = QCheckBox(self._get_text("enabled"))
        cache_check.setToolTip(self._get_text("tooltip_use_analysis_cache"))
        layout.addRow(self._get_text("use_analysis_cache_label"), cache_check)
        self.system_fields['use_analysis_cache'] = cache_check

        # 字节头识别 + 任务分配（关掉则退回旧行为：所有提取器都试一遍）
        dispatcher_check = QCheckBox(self._get_text("enabled"))
        dispatcher_check.setToolTip(self._get_text("tooltip_use_format_dispatcher"))
        layout.addRow(self._get_text("use_format_dispatcher_label"), dispatcher_check)
        self.system_fields['use_format_dispatcher'] = dispatcher_check

        # 是否生成分析报告文件
        report_check = QCheckBox(self._get_text("enabled"))
        report_check.setToolTip(self._get_text("tooltip_generate_report"))
        layout.addRow(self._get_text("generate_report_label"), report_check)
        self.system_fields['generate_report'] = report_check

        # 是否生成"逐文件分析日志"（谁给的日期、命中哪条规则、有无冲突）
        extraction_log_check = QCheckBox(self._get_text("enabled"))
        extraction_log_check.setToolTip(self._get_text("tooltip_enable_extraction_log"))
        layout.addRow(self._get_text("enable_extraction_log_label"), extraction_log_check)
        self.system_fields['enable_extraction_log'] = extraction_log_check
        
        # 多进程数量
        mp_num_spin = QSpinBox()
        mp_num_spin.setRange(0, 32)
        mp_num_spin.setValue(0)
        mp_num_spin.setSuffix(self._get_text("auto_detect_suffix"))
        mp_num_spin.setToolTip(self._get_text("tooltip_multiprocess_num"))
        layout.addRow(self._get_text("multiprocess_num_label"), mp_num_spin)
        self.system_fields['multiprocess_num'] = mp_num_spin
        
        # ✅ 多进程批次大小
        batch_size_spin = QSpinBox()
        batch_size_spin.setRange(10, 500)
        batch_size_spin.setValue(100)
        batch_size_spin.setSingleStep(10)
        batch_size_spin.setSuffix(" 个文件/批")
        batch_size_spin.setToolTip(self._get_text("tooltip_multiprocess_batch_size"))
        layout.addRow(self._get_text("multiprocess_batch_size_label"), batch_size_spin)
        self.system_fields['multiprocess_batch_size'] = batch_size_spin
        
        # 分类级别 - ✅ 新增（只保留年月和年月日）
        # ✅ 显示文本做本地化，真实值放在 userData 里，回读用 findData 精确匹配
        classification_combo = QComboBox()
        classification_combo.addItem(f"day - {self._get_text('classification_day')}", "day")
        classification_combo.addItem(f"month - {self._get_text('classification_month')}", "month")
        classification_combo.setToolTip(self._get_text("tooltip_classification_level"))
        layout.addRow(self._get_text("classification_level"), classification_combo)
        self.system_fields['classification_level'] = classification_combo
        
        # ✅ 移动失败文件功能
        failed_folder_layout = QHBoxLayout()
        failed_folder_input = QLineEdit()
        failed_folder_input.setPlaceholderText("留空则不移动")
        failed_folder_input.setToolTip(self._get_text("tooltip_failed_folder"))
        failed_folder_layout.addWidget(failed_folder_input)
        
        browse_failed_btn = QPushButton(self._get_text("select_failed_folder"))
        browse_failed_btn.clicked.connect(lambda: self._browse_failed_folder(failed_folder_input))
        failed_folder_layout.addWidget(browse_failed_btn)
        
        layout.addRow(self._get_text("failed_folder_label"), failed_folder_layout)
        self.system_fields['move_failed_files_folder'] = failed_folder_input
        
        # ✅ 为所有系统配置控件添加 Tooltip
        self._add_system_tooltips()
        
        return widget
    
    def _add_system_tooltips(self):
        """为系统配置控件添加 Tooltip（悬停提示）"""
        tooltips = {
            'source_dir': 'tooltip_source_dir',
            'output_dir': 'tooltip_output_dir',
            'supported_formats': 'tooltip_supported_formats',
            'progress_interval': 'tooltip_progress_interval',
            'max_years_past': 'tooltip_max_year_limit',
            'future_date_buffer_days': 'tooltip_future_date_buffer',
            'correct_mtime_on_operation': 'tooltip_correct_mtime',
            'scan_all_files': 'tooltip_scan_all_files',
            'use_multiprocess': 'tooltip_enable_multiprocess',
            'multiprocess_num': 'tooltip_multiprocess_num',
            'multiprocess_batch_size': 'tooltip_multiprocess_batch_size',
            'classification_level': 'tooltip_classification_level',
        }
        
        for field_name, tooltip_key in tooltips.items():
            if field_name in self.system_fields:
                widget = self.system_fields[field_name]
                tooltip_text = self._get_text(tooltip_key)
                if tooltip_text and tooltip_text != tooltip_key:  # 确保有翻译
                    widget.setToolTip(tooltip_text)
    
    def _browse_failed_folder(self, line_edit: QLineEdit):
        """浏览选择失败文件文件夹"""
        from PySide6.QtWidgets import QFileDialog
        folder = QFileDialog.getExistingDirectory(
            self,
            self._get_text("select_failed_folder"),
            self.base_dir if self.base_dir else ""
        )
        if folder:
            line_edit.setText(folder)
    
    def _clear_layout(self, layout):
        """彻底清理布局中的所有控件（同步销毁，跳过stretch项）"""
        if layout is None:
            return
        # 倒序遍历，避免索引错乱
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget:
                # 同步销毁控件（替代异步deleteLater）
                widget.setParent(None)
                widget.deleteLater()
            # 递归清理子布局
            elif item.layout():
                self._clear_layout(item.layout())
    
    def _load_config(self):
        """加载配置 - 防止重复调用"""
        if self._config_loaded:
            return
        
        try:
            # 加载提取器配置
            extractors_config = self.config_manager.get_extractors_config()
            
            # ========== 修复：彻底清理旧控件 ==========
            self._clear_layout(self.extractors_layout)
            self.extractor_widgets.clear()
            
            # 添加新控件
            for extractor in extractors_config:
                row_widget = QWidget()
                row_layout = QHBoxLayout(row_widget)
                row_layout.setContentsMargins(10, 8, 10, 8)
                row_layout.setSpacing(10)
                
                # 提取器名称：显示**翻译后的名字**，tooltip 里保留类名 + 说明。
                # 配置里存的仍然是类名（稳定标识符），翻译只作用于界面。
                raw_name = extractor.get('name', 'Unknown')
                display = extractor_display_name(raw_name, self.language)
                name_label = QLabel(display)
                tip_parts = [f"{self._get_text('extractor_class_name')}: {raw_name}"]
                description = extractor_description(raw_name, self.language)
                if description:
                    tip_parts.append(description)
                name_label.setToolTip("\n\n".join(tip_parts))
                row_layout.addWidget(name_label, stretch=2)
                
                # 启用复选框（唯一可调项：是否参与识别）
                # 权重已废弃：日期由"单文件时间点聚类"决定（见 date_selection.py），
                # 不再有"来源 A 恒胜来源 B"的固定偏好。
                enabled_check = QCheckBox()
                enabled_check.setChecked(extractor.get('enabled', True))
                enabled_check.setToolTip(self._get_text("tooltip_extractor_enabled"))
                row_layout.addWidget(enabled_check, stretch=1)

                # 配置JSON显示/编辑
                config_text = QLineEdit()
                config_dict = extractor.get('config', {})
                config_text.setText(json.dumps(config_dict, ensure_ascii=False) if config_dict else '{}')
                config_text.setPlaceholderText('{}')
                config_text.setToolTip(self._get_text("tooltip_extractor_config"))
                row_layout.addWidget(config_text, stretch=3)
                
                self.extractors_layout.addWidget(row_widget)
                self.extractor_widgets.append({
                    'name': extractor.get('name', ''),
                    'enabled': enabled_check,
                    'config': config_text
                })
            
            # 添加弹性空间（仅在所有控件添加后）
            self.extractors_layout.addStretch()
            
            # 加载文件名模式（同样修复清理逻辑）
            self._load_patterns()
            
            # 加载系统配置
            self._load_system_config()
            
            # 标记为已加载
            self._config_loaded = True
            
        except Exception as e:
            import traceback
            QMessageBox.critical(self, self._get_text("error"), f"{self._get_text('load_config')}{self._get_text('failed')}: {str(e)}\n\n{traceback.format_exc()}")
    
    def _load_patterns(self):
        """加载文件名模式 - 从 patterns.json 直接加载"""
        try:
            # ✅ 直接从 patterns.json 加载
            patterns_file = os.path.join(self.base_dir, 'patterns.json') if self.base_dir else 'patterns.json'
            
            if os.path.exists(patterns_file):
                with open(patterns_file, 'r', encoding='utf-8') as f:
                    content = f.read().strip()
                    if content:
                        patterns_data = json.loads(content)
                        patterns = patterns_data.get('FileNamePatterns', [])
                    else:
                        patterns = []
            else:
                # ✅ 不再 print（cp936 控制台下 emoji 会抛 UnicodeEncodeError 并被误报成加载失败）
                logger.warning(f"patterns.json 不存在: {patterns_file}")
                patterns = []
            
            # ========== 修复：使用通用清理方法 ==========
            self._clear_layout(self.patterns_layout)
            self.pattern_widgets.clear()
            
            # 添加新模式控件
            for pattern in patterns:
                self._add_pattern_row(pattern)
            
            # 仅添加一次stretch
            self.patterns_layout.addStretch()
            
            logger.info(f"加载了 {len(patterns)} 个文件名模式")
            
        except Exception as e:
            import traceback
            logger.error(f"加载文件名模式失败: {e}\n{traceback.format_exc()}")
            QMessageBox.warning(self, self._get_text("warning"), f"{self._get_text('load_config')}{self._get_text('failed')}: {str(e)}\n\n{traceback.format_exc()}")
    
    def _add_pattern_row(self, pattern: dict):
        """添加模式行（可编辑）"""
        row_widget = QWidget()
        row_widget.setStyleSheet("border: 1px solid #ccc; border-radius: 3px; padding: 5px;")
        row_layout = QVBoxLayout(row_widget)
        row_layout.setContentsMargins(8, 8, 8, 8)
        row_layout.setSpacing(5)
        
        # 第一行：名称和删除按钮
        name_layout = QHBoxLayout()
        name_label = QLabel(f"<b>{pattern.get('name', '未命名')}</b>")
        name_layout.addWidget(name_label)
        name_layout.addStretch()
        
        delete_btn = QPushButton("删除")
        delete_btn.setFixedHeight(28)
        name_layout.addWidget(delete_btn)
        
        row_layout.addLayout(name_layout)
        
        # 正则表达式（可编辑）
        pattern_input = QLineEdit()
        pattern_input.setText(pattern.get('pattern', ''))
        pattern_input.setPlaceholderText("正则表达式")
        row_layout.addWidget(QLabel("正则表达式:"))
        row_layout.addWidget(pattern_input)
        
        # Group Mapping JSON（可编辑）
        group_mapping = pattern.get('group_mapping', {})
        mapping_input = QLineEdit()
        mapping_input.setText(json.dumps(group_mapping, ensure_ascii=False) if group_mapping else '{}')
        mapping_input.setPlaceholderText('{"year": 1, "month": 2, ...}')
        row_layout.addWidget(QLabel("Group Mapping (JSON):"))
        row_layout.addWidget(mapping_input)
        
        # Ignored Groups JSON（可编辑）
        ignored_groups = pattern.get('ignored_groups', [])
        ignored_input = QLineEdit()
        ignored_input.setText(json.dumps(ignored_groups) if ignored_groups else '[]')
        ignored_input.setPlaceholderText('[4, 5]')
        row_layout.addWidget(QLabel("Ignored Groups (JSON数组):"))
        row_layout.addWidget(ignored_input)
        
        self.patterns_layout.insertWidget(self.patterns_layout.count() - 1, row_widget)
        
        # ✅ 保存 timestamp_length 以便后续使用
        widget_info = {
            'name': pattern.get('name', ''),
            'pattern': pattern_input,
            'group_mapping': mapping_input,
            'ignored_groups': ignored_input,
            'widget': row_widget
        }
        
        # 如果有 timestamp_length，也保存下来
        if 'timestamp_length' in pattern:
            widget_info['timestamp_length'] = pattern['timestamp_length']
        
        self.pattern_widgets.append(widget_info)
        
        # ✅ 删除时按「控件信息」定位当前下标，避免闭包捕获创建时下标导致删错行
        delete_btn.clicked.connect(lambda: self._delete_pattern(widget_info))
    
    def _delete_pattern(self, widget_info: dict):
        """删除模式
        
        参数:
            widget_info: 该行的控件信息字典（由 _add_pattern_row 创建）
        
        说明：按下标闭包会因删除后不重排而错位，这里改为用对象身份取当前下标；
        列表本身就是行顺序的唯一来源，删除后无需再维护/重排任何索引。
        """
        try:
            index = self.pattern_widgets.index(widget_info)
        except ValueError:
            logger.warning("要删除的模式已不在列表中，忽略本次删除")
            return
        
        reply = QMessageBox.question(
            self,
            self._get_text("confirm"),
            f"{self._get_text('confirm')} {self._get_text('delete')} '{self.pattern_widgets[index]['name']}'？",
            QMessageBox.Yes | QMessageBox.No
        )
        
        if reply == QMessageBox.Yes:
            # 从列表中移除
            removed = self.pattern_widgets.pop(index)
            # 从布局中摘除并销毁控件
            row_widget = removed.get('widget')
            if row_widget is not None:
                self.patterns_layout.removeWidget(row_widget)
                row_widget.setParent(None)
                row_widget.deleteLater()
            logger.info(f"已删除模式: {removed.get('name', '')}（剩余 {len(self.pattern_widgets)} 条）")
    
    def _load_system_config(self):
        """加载系统配置"""
        try:
            self.system_fields['source_dir'].setText(self.config_manager.get("General", "source_dir", ""))
            self.system_fields['output_dir'].setText(self.config_manager.get("General", "output_dir", ""))
            
            formats = self.config_manager.config.get('supported_formats', [])
            self.system_fields['supported_formats'].setText(','.join(formats))
            
            self.system_fields['progress_interval'].setValue(self.config_manager.get("General", "progress_interval", 10))
            self.system_fields['max_years_past'].setValue(self.config_manager.get("General", "max_years_past", 30))
            self.system_fields['future_date_buffer_days'].setValue(self.config_manager.get("General", "future_date_buffer_days", 0))
            
            # ✅ 矫正修改时间配置
            self.system_fields['correct_mtime_on_operation'].setChecked(
                self.config_manager.config.get('correct_mtime_on_operation', True)
            )
            
            # ✅ use_modtime_as_fallback 已移除，该功能移到权重设置中
            # self.system_fields['use_modtime_as_fallback'].setChecked(...)
            self.system_fields['scan_all_files'].setChecked(self.config_manager.config.get('scan_all_files', True))
            
            # 多进程配置
            self.system_fields['use_multiprocess'].setChecked(self.config_manager.get("General", "use_multiprocess", True))
            self.system_fields['use_analysis_cache'].setChecked(
                bool(self.config_manager.get("General", "use_analysis_cache", True)))
            self.system_fields['use_format_dispatcher'].setChecked(
                bool(self.config_manager.get("General", "use_format_dispatcher", True)))
            self.system_fields['generate_report'].setChecked(
                bool(self.config_manager.get("General", "generate_report", True)))
            self.system_fields['enable_extraction_log'].setChecked(
                bool(self.config_manager.get("General", "enable_extraction_log", False)))
            self.system_fields['multiprocess_num'].setValue(self.config_manager.get("General", "multiprocess_num", 0))
            self.system_fields['multiprocess_batch_size'].setValue(self.config_manager.get("General", "multiprocess_batch_size", 100))
            
            # ✅ 分类级别配置（默认 day）
            classification_level = self.config_manager.get_classification_level()
            classification_combo = self.system_fields['classification_level']
            # ✅ 用 userData 精确匹配（下拉项显示为 "day - 年月日"，按文本 findText("day") 永远匹配不到）
            classification_index = classification_combo.findData(classification_level)
            if classification_index < 0:
                classification_index = classification_combo.findData("day")
            if classification_index >= 0:
                classification_combo.setCurrentIndex(classification_index)
            logger.debug(f"回读分类级别: {classification_level} -> 下拉下标 {classification_index}")
            
            # ✅ 移动失败文件文件夹配置
            failed_folder = self.config_manager.config.get('move_failed_files_folder', None)
            if failed_folder:
                self.system_fields['move_failed_files_folder'].setText(failed_folder)
        except Exception as e:
            QMessageBox.warning(self, self._get_text("warning"), f"{self._get_text('load_config')}{self._get_text('failed')}: {str(e)}")
    
    def _open_magic_tools(self):
        """打开魔术工具对话框"""
        try:
            dialog = MagicToolsDialog(
                self,
                self.config_manager,
                source_dir=self.system_fields['source_dir'].text(),
                output_dir=self.system_fields['output_dir'].text(),
                base_dir=self.base_dir,  # ✅ 传递正确的运行目录
            )
            # ✅ 保存后刷新模式列表（信号连接让 _refresh_patterns_after_save 重新可达）
            dialog.pattern_saved.connect(lambda _p: self._refresh_patterns_after_save())
            dialog.exec()
        except ImportError as e:
            logger.error(f"无法加载魔术工具模块: {e}")
            QMessageBox.critical(
                self,
                self._get_text("error"),
                f"{self._get_text('magic_tools_load_failed')}: {str(e)}"
            )
        except Exception as e:
            import traceback
            logger.error(f"魔术工具运行出错: {e}\n{traceback.format_exc()}")
            QMessageBox.critical(
                self,
                self._get_text("error"),
                f"{self._get_text('magic_tools_run_error')}: {str(e)}\n\n{traceback.format_exc()}"
            )
    
    def _save_config(self):
        """保存配置"""
        try:
            # 保存提取器配置（JSON 解析失败会中止整个保存）
            if not self._save_extractors():
                logger.warning("提取器配置校验失败，已中止保存")
                return
            
            # 保存文件名模式（正则/JSON 校验不过的行会被跳过，写盘失败则中止）
            if not self._save_patterns():
                logger.warning("文件名模式写盘失败，已中止保存")
                return
            
            # 保存系统配置
            self._save_system_config()
            
            QMessageBox.information(
                self,
                self._get_text("success"),
                f"{self._get_text('config_saved_successfully')}\n\n{self._get_text('analyze')}{self._get_text('complete')}"
            )
            # ========== 修复：重置加载标记，下次打开可重新加载 ==========
            self._config_loaded = False
            self.accept()
            
        except Exception as e:
            import traceback
            logger.error(f"保存配置时出错: {e}\n{traceback.format_exc()}")
            QMessageBox.critical(
                self,
                self._get_text("error"),
                f"{self._get_text('save_config_error')}: {str(e)}\n\n{traceback.format_exc()}"
            )
    
    def _save_extractors(self) -> bool:
        """保存提取器配置
        
        返回:
            True = 可以继续保存；False = 校验失败，调用方必须中止保存
        """
        extractors_config = self.config_manager.get_extractors_config()
        name_to_index = {ext['name']: i for i, ext in enumerate(extractors_config)}
        
        for widget_info in self.extractor_widgets:
            extractor_name = widget_info['name']
            if extractor_name in name_to_index:
                index = name_to_index[extractor_name]
                
                try:
                    config_json = widget_info['config'].text().strip()
                    if config_json:
                        parsed_config = json.loads(config_json)
                    else:
                        parsed_config = {}
                except json.JSONDecodeError as e:
                    # ✅ 解析失败不再静默置空，直接中止保存并提示（避免把用户配置写坏）
                    logger.error(f"提取器 '{extractor_name}' 的 config JSON 解析失败: {e}")
                    QMessageBox.warning(
                        self,
                        self._get_text("warning"),
                        f"{self._get_text('extractor_name')} '{extractor_name}' {self._get_text('config')}{self._get_text('error')}: {str(e)}\n"
                        f"已中止保存，请修正 JSON 后重试。"
                    )
                    return False
                
                extractors_config[index]['enabled'] = widget_info['enabled'].isChecked()
                # 权重已废弃：日期由时间点聚类判定，写盘时移除历史遗留的 weight 字段
                extractors_config[index].pop('weight', None)
                extractors_config[index]['config'] = parsed_config
        
        self.config_manager.config['date_extractors'] = extractors_config
        return True
    
    def _save_patterns(self) -> bool:
        """保存文件名模式
        
        返回:
            True = 已写入 patterns.json；False = 写盘失败，调用方必须中止保存
        """
        patterns = []
        
        for idx, widget_info in enumerate(self.pattern_widgets):
            pattern_text = widget_info['pattern'].text().strip()
            
            # ✅ 保存前校验正则，失败的行跳过并在提示里指明第几行/哪条
            if pattern_text:
                try:
                    re.compile(pattern_text)
                except re.error as e:
                    logger.error(f"第 {idx + 1} 行模式 '{widget_info['name']}' 正则无效: {e}")
                    QMessageBox.warning(
                        self,
                        self._get_text("warning"),
                        f"第 {idx + 1} 行模式 '{widget_info['name']}' 的正则表达式无效：{str(e)}\n"
                        f"正则: {pattern_text}\n已跳过该条，其余模式继续保存。"
                    )
                    continue
            
            try:
                # ✅ 直接从用户输入读取所有字段
                pattern = {
                    'name': widget_info['name'],
                    'pattern': pattern_text,
                }
                
                # Group Mapping
                mapping_json = widget_info['group_mapping'].text().strip()
                if mapping_json:
                    pattern['group_mapping'] = json.loads(mapping_json)
                else:
                    pattern['group_mapping'] = {}
                
                # Ignored Groups
                ignored_json = widget_info['ignored_groups'].text().strip()
                if ignored_json:
                    pattern['ignored_groups'] = json.loads(ignored_json)
                else:
                    pattern['ignored_groups'] = []
                
                # ✅ 保留原有的 timestamp_length（如果存在）
                # 注意：只在用户没有修改 group_mapping 的情况下才保留
                if 'timestamp_length' in widget_info and widget_info['timestamp_length']:
                    pattern['timestamp_length'] = widget_info['timestamp_length']
                
                patterns.append(pattern)
            except json.JSONDecodeError as e:
                logger.error(f"第 {idx + 1} 行模式 '{widget_info['name']}' 的 JSON 格式错误: {e}")
                QMessageBox.warning(
                    self,
                    self._get_text("warning"),
                    f"模式 '{widget_info['name']}' 的JSON格式错误：{str(e)}\n将跳过此模式"
                )
        
        # ⚠️ 不要再把规则写进 config.json。
        # patterns.json 是规则的唯一权威来源（见 extractors/factory.py 的说明）；
        # 旧代码在这里把整份规则复制进 date_extractors[].config.patterns，
        # 造成了两个"真相"，魔术工具改了 patterns.json 也不生效。
        # 这里只清掉历史遗留的内嵌副本，真正的规则由 _save_patterns_to_file 写入。
        extractors = self.config_manager.get_extractors_config()
        for ext in extractors:
            if ext.get('name') == 'FileNameDateExtractor':
                ext.setdefault('config', {}).pop('patterns', None)
                break

        self.config_manager.config['date_extractors'] = extractors

        # 先写 patterns.json；写盘失败则中止，避免 config.json 先行落盘造成不一致
        return self._save_patterns_to_file(patterns)
    
    def _save_patterns_to_file(self, patterns: list) -> bool:
        """保存模式到 patterns.json 文件
        
        返回:
            True = 写盘成功；False = 写盘失败
        """
        try:
            from pathlib import Path
            
            # 确定 patterns.json 的路径
            if self.base_dir:
                patterns_file = Path(self.base_dir) / "patterns.json"
            else:
                patterns_file = Path(__file__).parent / "patterns.json"
            
            # 构建 patterns.json 的内容
            patterns_data = {
                "FileNamePatterns": patterns
            }
            
            # 写入文件（原子写）
            safe_io.atomic_write_json(patterns_file, patterns_data, indent=4)
            
            logger.info(f"patterns.json 已更新: {patterns_file}")
            return True
            
        except Exception as e:
            import traceback
            logger.error(f"保存 patterns.json 失败: {e}\n{traceback.format_exc()}")
            QMessageBox.critical(self, self._get_text("error"), f"保存 patterns.json 失败: {str(e)}")
            return False
    
    def _save_system_config(self):
        """保存系统配置"""
        self.config_manager.config['source_dir'] = self.system_fields['source_dir'].text()
        self.config_manager.config['output_dir'] = self.system_fields['output_dir'].text()
        
        formats_text = self.system_fields['supported_formats'].text()
        self.config_manager.config['supported_formats'] = [f.strip() for f in formats_text.split(',') if f.strip()]
        
        self.config_manager.config['progress_interval'] = self.system_fields['progress_interval'].value()
        self.config_manager.config['max_years_past'] = self.system_fields['max_years_past'].value()
        self.config_manager.config['future_date_buffer_days'] = self.system_fields['future_date_buffer_days'].value()
        
        # ✅ 矫正修改时间配置
        self.config_manager.config['correct_mtime_on_operation'] = self.system_fields['correct_mtime_on_operation'].isChecked()
        
        self.config_manager.config['scan_all_files'] = self.system_fields['scan_all_files'].isChecked()
        
        # 多进程配置
        self.config_manager.config['use_multiprocess'] = self.system_fields['use_multiprocess'].isChecked()
        self.config_manager.config['use_analysis_cache'] = \
            self.system_fields['use_analysis_cache'].isChecked()
        self.config_manager.config['use_format_dispatcher'] = \
            self.system_fields['use_format_dispatcher'].isChecked()
        self.config_manager.config['generate_report'] = \
            self.system_fields['generate_report'].isChecked()
        self.config_manager.config['enable_extraction_log'] = \
            self.system_fields['enable_extraction_log'].isChecked()
        self.config_manager.config['multiprocess_num'] = self.system_fields['multiprocess_num'].value()
        self.config_manager.config['multiprocess_batch_size'] = self.system_fields['multiprocess_batch_size'].value()
        
        # ✅ 分类级别配置（真实值存在 userData 里，直接读取）
        classification_level = self.system_fields['classification_level'].currentData()
        if classification_level not in ("year", "month", "day"):
            classification_level = "day"
        self.config_manager.config['classification_level'] = classification_level
        
        # ✅ 移动失败文件文件夹配置
        failed_folder = self.system_fields['move_failed_files_folder'].text().strip()
        self.config_manager.config['move_failed_files_folder'] = failed_folder if failed_folder else None

        # 保存到文件
        self.config_manager.save_config()
