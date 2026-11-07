"""
PySide6 媒体文件整理器 Pro
==========================

功能概览:
1. 中英文界面（所有文案集中在 languages.py）
2. 左右分栏布局：左侧文件列表，右侧日期调整与预览
3. 图片/视频内嵌预览与大图预览
4. 支持修改文件时间戳、EXIF、MP4 元数据
5. 日期识别规则由 magic_tools（魔术工具）可视化配置

跨平台说明（Windows / Linux）:
    所有平台差异一律通过 ``platform_utils`` 处理，本文件**不得**出现
    ``os.startfile`` / ``platform.system()`` 之类的分支。

作者：专业定制版
日期：2026-03-24（2026-07 重构：清理死代码、修复操作类型映射、补充跨平台层）
"""
import logging
import os
import sys
import warnings
from datetime import datetime
from typing import List, Optional, Tuple

# 入口脚本位于 ui/ 子包内：把**项目根目录**加入 sys.path，
# 使 `infra` / `core` / `algorithm` / `resources` / `extractors` 等包可被导入。
# （旧版把脚本所在目录加入 sys.path；模块移入子包后必须以根目录为准）
_PACKAGE_DIR = os.path.dirname(os.path.abspath(__file__))
_PROJECT_DIR = os.path.dirname(_PACKAGE_DIR)
if _PROJECT_DIR not in sys.path:
    sys.path.insert(0, _PROJECT_DIR)

from PySide6.QtCore import QTimer, Qt, Slot
from PySide6.QtGui import QAction, QFont, QIcon
from PySide6.QtWidgets import (
    QApplication, QDialog, QFileDialog, QHBoxLayout, QInputDialog, QLabel,
    QListWidgetItem, QMainWindow, QMenu, QMessageBox, QProgressBar, QPushButton,
    QTextBrowser, QVBoxLayout, QWidget,
)

from algorithm import layout_audit
from infra import platform_utils
from infra import safe_io
from core.service import BusinessService
from infra.config import ConfigManager
from ui.controller import GUIController
from ui.preview import ImagePreviewManager
from resources.languages import (
    ABOUT_TEXT,
    LANGUAGE_MAP,
    USER_GUIDE_TEXT,
    available_languages,
    install_qt_translations,
)
from infra.log_setup import install_excepthook, setup_logging
from infra.updater import APP_VERSION
from infra import updater as updater_module  # 供 main() 取 APP_NAME（避免与局部 import 冲突）
from infra.operations import (
    DEFAULT_EXIST_ACTION,
    DEFAULT_OPERATION,
    exist_action_from_index,
    exist_action_index,
    operation_from_index,
    operation_index,
)

logger = logging.getLogger(__name__)

# ✅ Qt Designer 生成的界面类：这是本程序唯一的界面来源。
# 旧版本在导入失败时会回退到一套手工搭建的重复界面（约 370 行），
# 那套界面长期无人维护、缺少大量控件与菜单，已删除。
# 现在导入失败会直接给出明确错误，而不是显示一个残缺窗口。
try:
    from ui.ui_generated import Ui_MainWindow
except ImportError as exc:  # pragma: no cover - 仅打包/部署缺文件时触发
    raise ImportError(
        "缺少界面模块 ui/ui_generated.py（应由 PicSense.ui 生成）。\n"
        "请确认该文件位于 ui/ 目录，或重新生成：\n"
        "    pyside6-uic PicSense.ui -o ui/ui_generated.py"
    ) from exc

# 抑制 PIL 的 iCCP 警告
warnings.filterwarnings("ignore", "(?s).*iCCP.*", category=UserWarning)

# 抑制 Qt/libpng 的 iCCP 警告
os.environ.setdefault('QT_LOGGING_RULES', 'qt.imageformats.png.warning=false')

# ✅ Windows multiprocessing 支持 - 必须在导入其他模块之前设置
if sys.platform == 'win32':
    import multiprocessing

    multiprocessing.freeze_support()


def _write_mp4_day(file_path: str, dt: datetime) -> Tuple[bool, str]:
    """
    原地写入 MP4/MOV 的 ``©day`` 元数据（不重新编码视频流）。

    用 mutagen 只改 box 里的 atoms，像素/码流不动。

    ⚠️ 必须用 ``mutagen.mp4.MP4``，**不能用** ``EasyMP4``：
        ``EasyMP4`` 只接受它自己那张"友好键名"表（title/artist/album…），
        对 ``©day`` 这类原生原子会直接抛 ``"'©day' is not a valid key"``。
        历史实现先试 EasyMP4、成功打开就用它写 —— 于是**永远写不进去**，
        表现为"视频元数据写入失败"。

    历史缺陷（勿回退）：
        「写入元数据与时间」(Ctrl+Shift+S) 的视频分支曾经调用一个恒返回 False
        的桩函数 ``_modify_video_metadata``，于是对 MP4/MOV 永远弹"元数据修改
        限制/部分成功"，而真正能写 ``©day`` 的实现只挂在另一个按钮上。
    """
    try:
        from mutagen.mp4 import MP4
    except ImportError:
        return False, "缺少 mutagen 库，无法写入 MP4 元数据。请执行: pip install mutagen"

    value = dt.strftime("%Y-%m-%dT%H:%M:%S")
    try:
        tags = MP4(file_path)
        if tags.tags is None:
            tags.add_tags()          # 没有 moov/udta 标签块时先建一个
        tags['\xa9day'] = [value]
        tags.save()
        return True, f"MP4 ©day 已写入：{value}"
    except Exception as exc:  # noqa: BLE001 - 单个文件失败不能中断流程
        logger.error("MP4 元数据写入失败 %s: %s", file_path, exc)
        # 少数（合法但封装特殊的）MP4 会让 mutagen 解析 moov 时报
        # "unpack requires a buffer of 8 bytes"。这种情况下元数据写不进去，
        # 但文件修改时间由调用方已经改好，如实说明而不是让用户以为全失败。
        hint = ""
        if "unpack requires" in str(exc):
            hint = "（该文件的 moov 结构 mutagen 无法解析，属库限制）"
        return False, f"MP4 元数据写入失败：{exc}{hint}\n文件修改时间已更新"


def _modify_video_metadata(file_path: str, dt: datetime, format_info: dict) -> Tuple[bool, str]:
    """
    修改视频元数据。

    * MP4 / MOV / M4V：写 ``©day``（mutagen，真正的元数据）
    * 其余容器（AVI/MKV/WMV…）：容器层没有标准的"拍摄时间"字段可写，
      由调用方保证已经改过文件时间戳，这里如实说明限制 —— 不再假装成功。
    """
    format_name = format_info.get('name', 'Video')
    file_ext = os.path.splitext(file_path)[1].lower()

    if file_ext in ('.mp4', '.mov', '.m4v'):
        return _write_mp4_day(file_path, dt)

    if format_info.get('support') == 'none':
        return False, (f"{format_name}（{file_ext}）没有可写的拍摄时间元数据字段，"
                       f"仅更新了文件修改时间")
    return False, (
        f"{format_name}（{file_ext}）的元数据写入需要 ffmpeg / ExifTool 等外部工具，"
        f"本次仅更新了文件修改时间"
    )


def _write_exif_data(file_path: str, dt: datetime, format_name: str) -> Tuple[bool, str]:
    """
    原地写入图片 EXIF 日期（无损，不重新编码像素数据）。

    使用 ``piexif.insert`` 而不是"Pillow 打开再保存"：后者会重新编码 JPEG
    导致画质下降，部分格式还会直接破坏文件。

    返回:
        (是否成功, 提示信息)
    """
    try:
        import piexif
    except ImportError:
        return False, "缺少 piexif 库，无法写入 EXIF。请执行: pip install piexif"

    try:
        try:
            exif_dict = piexif.load(file_path)
        except Exception:  # noqa: BLE001 - 文件没有 EXIF 段或格式不支持，新建即可
            exif_dict = {"0th": {}, "Exif": {}, "GPS": {}, "1st": {}}

        exif_datetime = dt.strftime("%Y:%m:%d %H:%M:%S").encode('ascii')
        exif_dict.setdefault("0th", {})[piexif.ImageIFD.DateTime] = exif_datetime
        exif_dict.setdefault("Exif", {})[piexif.ExifIFD.DateTimeOriginal] = exif_datetime
        exif_dict["Exif"][piexif.ExifIFD.DateTimeDigitized] = exif_datetime
        exif_dict.setdefault("GPS", {})

        piexif.insert(piexif.dump(exif_dict), file_path)
        return True, (f"{format_name} EXIF 数据已成功更新\n"
                      f"已更新字段：DateTime, DateTimeOriginal, DateTimeDigitized")

    except piexif.InvalidImageDataError:
        return False, f"{format_name} 文件格式无效或损坏"
    except Exception as e:  # noqa: BLE001
        logger.error("EXIF 写入失败 %s: %s", file_path, e)
        return False, f"EXIF 写入失败：{e}"


class EnhancedMediaOrganizerGUI(QMainWindow):
    """增强版媒体文件整理 GUI"""

    def __init__(self, base_dir: Optional[str] = None):
        """
        参数:
            base_dir: 配置与记录文件所在目录。默认取程序目录；
                      自动化测试可传入临时目录，避免污染用户的 config.json。
        """
        super().__init__()

        # 界面（唯一来源：ui_generated.Ui_MainWindow，由 PicSense.ui 生成）
        self.ui = Ui_MainWindow()
        self.ui.setupUi(self)

        # ✅ 程序目录（打包后为 exe 同级目录，源码运行时为脚本目录）
        self.base_dir = str(base_dir or platform_utils.app_dir())

        # 配置管理器
        self.config_manager = ConfigManager(base_dir=self.base_dir)
        self.language = self.config_manager.get("General", "language") or "zh"
        if self.language not in LANGUAGE_MAP:
            self.language = "zh"

        # ✅ 业务服务层 + GUI 控制器
        self.business_service = BusinessService(self.config_manager)
        self.controller = GUIController(self.business_service, self)
        self.controller.progress_updated.connect(self._update_progress)
        self.controller.work_finished.connect(self._on_work_finished)
        self.controller.work_error.connect(self.controller.on_work_error)
        self.controller.log_message.connect(self._add_log)

        # ✅ 图片/视频预览管理器
        self.preview_manager = ImagePreviewManager(self)

        # 失败图片管理
        self.failed_images_list: List[Tuple[str, str]] = []
        self.current_failed_index = -1
        self.current_failed_image: Optional[Tuple[str, str]] = None
        self.selected_detail_file: Optional[str] = None

        # UI 组件引用（预览视图会被管理器替换为 QLabel / QVideoWidget）
        self.preview_scene = None
        self.preview_view = None

        # ✅ Qt 自带翻译（必须保持引用，否则 QTranslator 会被回收）
        self._qt_translators = []

        # ✅ 防重复点击标记
        self._magic_tools_opening = False

        # ✅ 跟踪大图预览窗口
        self._large_preview_dialog = None

        # ✅ 日志消息列表
        self.log_messages: List[str] = []

        # ✅ 最新分析报告路径
        self.latest_report_path: Optional[str] = None

        # ✅ 性能优化：先显示 UI，再异步加载耗时配置
        self._init_ui()
        self.show()  # 立即显示窗口

        # ✅ 使用 QTimer 将剩余初始化推迟到事件循环空闲时执行
        QTimer.singleShot(0, self._post_init)

    def _post_init(self):
        """后置初始化 - 在 UI 显示后执行，不阻塞启动"""
        self._load_config()

    def _init_ui(self):
        """初始化 UI（基于 Qt Designer 生成的界面）"""
        self.setWindowTitle(self._get_text("app_title"))

        # ✅ 映射 UI 控件到实例变量（保持业务逻辑不变）
        self.source_dir_input = self.ui.lineEdit_input
        self.output_dir_input = self.ui.lineEdit_output
        self.analyze_btn = self.ui.pushButton_run
        self.progress_bar = self.ui.progressBar
        self.progress_label = self.ui.label_progressBar

        self.operation_combo = self.ui.comboBox_mode
        self.exist_action_combo = self.ui.comboBox_same_name_mode
        self.dependency_btn = self.ui.pushButton_choose_dependent
        self.execute_btn = self.ui.pushButton_do_file

        self.browse_error_btn = self.ui.pushButton_choose_json
        self.failed_listbox = self.ui.listWidget

        # 日期调整控件
        self.year_input = self.ui.spinBox_year
        self.month_input = self.ui.spinBox_month
        self.day_input = self.ui.spinBox_day
        self.hour_input = self.ui.spinBox_hour
        self.minute_input = self.ui.spinBox_minute
        self.second_input = self.ui.spinBox_second

        self.change_exif_btn = self.ui.pushButton_modify_exif
        self.change_name_btn = self.ui.pushButton_modify_greatname

        # 预览相关 - 直接使用 UI 中定义好的 StackedWidget
        self.stacked_widget = self.ui.stackedWidget_reshow
        self.preview_view = self.ui.graphicsView_pic
        self.video_preview_view = self.ui.graphicsView_video

        # 说明：.ui 里的两个 QGraphicsView 页面马上会被下面的 QLabel / QVideoWidget
        # 替换掉，所以不需要为它们创建 QGraphicsScene（旧代码创建后被立即 deleteLater，
        # 属于纯属浪费的初始化）。

        # ✅ 关键：将 UI 中的 StackedWidget 交给预览管理器，并初始化内部控件
        self.preview_manager._stacked_widget = self.stacked_widget

        # 替换 UI 中的页面为管理器需要的控件
        from PySide6.QtMultimediaWidgets import QVideoWidget

        # 1. 图片页：替换为 QLabel
        image_label = QLabel()
        image_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        image_label.setStyleSheet("background-color: #2b2b2b;")
        self.stacked_widget.insertWidget(0, image_label)  # 插入到第一页
        self.stacked_widget.removeWidget(self.ui.page_pic)  # 移除旧的 QGraphicsView 页面
        self.ui.page_pic.deleteLater()
        self.preview_manager._image_label = image_label

        # 2. 视频页：替换为 QVideoWidget
        video_widget = QVideoWidget()
        video_widget.setStyleSheet("background-color: black;")
        self.stacked_widget.insertWidget(1, video_widget)  # 插入到第二页
        self.stacked_widget.removeWidget(self.ui.page_video)  # 移除旧的 QGraphicsView 页面
        self.ui.page_video.deleteLater()
        self.preview_manager._video_widget = video_widget

        # 默认显示图片页
        self.stacked_widget.setCurrentIndex(0)

        # ✅ 连接信号
        self.ui.pushButton_choose_input.clicked.connect(self._browse_source_dir)
        self.ui.pushButton_choose_output.clicked.connect(self._browse_output_dir)
        self.analyze_btn.clicked.connect(self._analyze_files)
        self.dependency_btn.clicked.connect(self._select_dependency_file)
        self.execute_btn.clicked.connect(self._execute_operation)
        self.browse_error_btn.clicked.connect(self._browse_error_file)
        self.failed_listbox.itemClicked.connect(self._on_failed_image_select)
        self.failed_listbox.itemDoubleClicked.connect(self._on_listbox_double_click)
        self.change_exif_btn.clicked.connect(self._show_metadata_editor)
        self.change_name_btn.clicked.connect(self._change_file_name)

        # ✅ 处理 UI 中尚未包含的组件（如魔术工具、日志查看器等）
        self._create_missing_components()

    def _create_missing_components(self):
        """
        连接菜单信号，并补全 .ui 文件中**存在但为空**的菜单。

        ``PicSense.ui`` 里定义了三个顶级菜单
        （menu_view_analysis_report / menu_view_regular_expression / menu_quit），
        但没有任何 action，用户在界面上能看到三个空菜单，
        而且"查看分析报告""正则报告""退出"在本版本中完全无法访问。
        这里用代码补齐，避免直接改 .ui（.ui 由 Designer 维护，容易被重新生成覆盖）。
        """
        # 1. 已有 action 的信号连接
        self.ui.action_edit_config.triggered.connect(self._edit_extractors_config)
        self.ui.action_save_config.triggered.connect(self._save_config)
        self.ui.action_load_config.triggered.connect(self._load_config)
        self.ui.magin_tool.triggered.connect(self._magic_tools)
        self.ui.action_view_log.triggered.connect(self._show_log_dialog)
        self.ui.action_chinese.triggered.connect(lambda: self._switch_language("zh"))
        self.ui.action_english.triggered.connect(lambda: self._switch_language("en"))

        # i18n/ 目录里新增的语言自动出现在「语言」菜单（无需改代码）
        for code, display in sorted(available_languages().items()):
            if code in ("zh", "en"):
                continue
            action = QAction(display, self)
            action.setObjectName(f"action_language_{code}")
            action.triggered.connect(lambda _checked=False, c=code: self._switch_language(c))
            self.ui.menu_language.addAction(action)
        self.ui.action_instruction.triggered.connect(self._show_user_guide)
        self.ui.action_about.triggered.connect(self._show_about)
        # 「帮助 → 检查更新」：.ui 里早就有这个 action，但一直没连槽函数，
        # 点了完全没反应（属于"看起来有、其实没有"的功能）。这里接上真实实现。
        self.ui.action_update.triggered.connect(self._check_for_update)

        # 2. 补全空菜单
        self._report_action = QAction(self)
        self._report_action.setShortcut("Ctrl+R")
        self._report_action.triggered.connect(self._view_analysis_report)
        self.ui.menu_view_analysis_report.addAction(self._report_action)

        self._pattern_report_action = QAction(self)
        self._pattern_report_action.setShortcut("Ctrl+P")
        self._pattern_report_action.triggered.connect(self._view_pattern_analysis_report)
        self.ui.menu_view_regular_expression.addAction(self._pattern_report_action)

        self._large_preview_action = QAction(self)
        self._large_preview_action.setShortcut("Ctrl+L")
        self._large_preview_action.triggered.connect(self._show_large_preview)
        self.ui.menu_view.addAction(self._large_preview_action)

        # 文件属性（改名 / 修改时间），快捷键 Ctrl+I
        self._properties_action = QAction(self)
        self._properties_action.setShortcut("Ctrl+I")
        self._properties_action.triggered.connect(self._show_file_properties)
        self.ui.menu_view.addAction(self._properties_action)

        # 写入元数据 + 文件时间（EXIF / PNG 文本块 / MP4 ©day；所有格式都会改时间戳）
        self._write_metadata_action = QAction(self)
        self._write_metadata_action.setText(self._get_text("write_metadata"))
        self._write_metadata_action.setShortcut("Ctrl+Shift+S")
        self._write_metadata_action.triggered.connect(self._save_image_info)
        self.ui.menu_view.addAction(self._write_metadata_action)

        # ✅ 查找重复文件（dedup.py 三级流水线）：只查找 + 出报告，不提供一键删除
        self._dedup_action = QAction(self)
        self._dedup_action.setObjectName("action_find_duplicates")
        self._dedup_action.setText("🔍 查找重复文件 / Find Duplicates")
        self._dedup_action.setStatusTip("按内容查找完全相同的文件（不会修改任何文件）")
        self._dedup_action.setShortcut("Ctrl+D")
        self._dedup_action.triggered.connect(self._find_duplicates)
        self.ui.menu_view.addAction(self._dedup_action)

        # ✅ 日期布局变更审计：原日期/现日期、原路径/现路径，
        #    以及"旧分类到底是对是错、本次是纠正还是改错"
        self._audit_action = QAction(self)
        self._audit_action.setObjectName("action_layout_audit")
        self._audit_action.setText("📅 日期布局审计 / Layout Change Audit")
        self._audit_action.setStatusTip("预演重新整理，列出会改变年/月/日目录的文件及其原因（不移动任何文件）")
        self._audit_action.setShortcut("Ctrl+Alt+A")
        self._audit_action.triggered.connect(self._show_layout_audit)
        self.ui.menu_view.addAction(self._audit_action)

        # ✅ 清理空文件夹：整理/搬运之后，源目录会剩下大量被搬空的日期目录
        #    （2024\5\1 空了、2024\5 只剩它、2024 只剩它 → 一起删）。
        self._cleanup_dirs_action = QAction(self)
        self._cleanup_dirs_action.setObjectName("action_cleanup_empty_dirs")
        self._cleanup_dirs_action.setText(self._get_text("cleanup_empty_dirs"))
        self._cleanup_dirs_action.setStatusTip(self._get_text("cleanup_empty_dirs_tip"))
        self._cleanup_dirs_action.setShortcut("Ctrl+E")
        self._cleanup_dirs_action.triggered.connect(self._cleanup_empty_dirs)
        self.ui.menu_view.addAction(self._cleanup_dirs_action)

        # 工具条式的快捷按钮：直接放在「执行」按钮旁边，不用翻菜单
        try:
            self.cleanup_dirs_btn = QPushButton(self._get_text("cleanup_empty_dirs_btn"))
            self.cleanup_dirs_btn.setObjectName("pushButton_cleanup_empty_dirs")
            self.cleanup_dirs_btn.setToolTip(self._get_text("cleanup_empty_dirs_tip"))
            parent_layout = self.execute_btn.parentWidget().layout()
            if parent_layout is not None:
                parent_layout.addWidget(self.cleanup_dirs_btn)
                self.cleanup_dirs_btn.clicked.connect(self._cleanup_empty_dirs)
            else:
                self.cleanup_dirs_btn = None
        except Exception:  # noqa: BLE001 - 放不进布局也不影响菜单里的入口
            logger.debug("未能创建「清理空文件夹」按钮，仅保留菜单项", exc_info=True)
            self.cleanup_dirs_btn = None

        self._exit_action = QAction(self)
        self._exit_action.setShortcut("Ctrl+Q")
        self._exit_action.triggered.connect(self.close)
        self.ui.menu_quit.addAction(self._exit_action)

        # ------------------------------------------------------------------ #
        # 分析选项（可勾选，勾选状态直接写回 config.json）
        #
        # 这两个开关本来只藏在「配置 → 编辑配置 → 系统参数」里，用户根本找不到：
        #   * 使用分析缓存：`use_analysis_cache`（关掉则每次都全量重新识别）
        #   * 生成分析日志：`enable_extraction_log`（逐文件记录"谁给的日期、有无冲突"）
        # 现在放到「视图」菜单里，一眼可见、随时可切。
        # ------------------------------------------------------------------ #
        self.ui.menu_view.addSeparator()

        self._cache_action = QAction(self)
        self._cache_action.setObjectName("action_use_analysis_cache")
        self._cache_action.setCheckable(True)
        self._cache_action.setStatusTip(
            "文件大小与修改时间未变时复用上次的识别结果；关闭则每次全量重新识别")
        self._cache_action.toggled.connect(self._toggle_analysis_cache)
        self.ui.menu_view.addAction(self._cache_action)

        self._extraction_log_action = QAction(self)
        self._extraction_log_action.setObjectName("action_enable_extraction_log")
        self._extraction_log_action.setCheckable(True)
        self._extraction_log_action.setStatusTip(
            "分析完成后在 logs/ 下生成逐文件分析日志（采用日期 / 提取器 / 规则 / 冲突）")
        self._extraction_log_action.toggled.connect(self._toggle_extraction_log)
        self.ui.menu_view.addAction(self._extraction_log_action)

        self._sync_analysis_option_actions()

        # 3. 视频预览页的 QGraphicsView 已在 _init_ui 中替换为 QVideoWidget
        self.video_preview_scene = None

        # 4. 右键菜单：失败列表与预览区都能直接改属性（改名/时间）
        for widget in (self.failed_listbox, self.stacked_widget):
            if widget is None:
                continue
            widget.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            widget.customContextMenuRequested.connect(
                lambda pos, w=widget: self._show_preview_context_menu(w.mapToGlobal(pos))
            )

        # 5. 首次启动时同步一次多语言文案（.ui 中只有中文默认值）
        self._refresh_ui_texts()

    def _get_text(self, key: str) -> str:
        """
        取当前语言的文案。

        找不到时按 当前语言 → 中文 → key 本身 的顺序回退，
        保证界面不会因为漏译而显示空白。
        """
        current = LANGUAGE_MAP.get(self.language) or {}
        if key in current:
            return current[key]
        fallback = LANGUAGE_MAP.get("zh", {})
        return fallback.get(key, key)

    def _switch_language(self, language: str):
        """切换界面语言并立即刷新所有文案（同时写回配置）。"""
        if language not in LANGUAGE_MAP:
            logger.warning("未知语言: %s", language)
            return
        self.language = language
        self.config_manager.set("General.language", language)
        # Qt 自带对话框（文件/目录选择、消息框按钮）由 Qt 的 .qm 翻译负责
        self._qt_translators = install_qt_translations(QApplication.instance(), language)
        self._refresh_ui_texts()
        QMessageBox.information(self, self._get_text("info"), self._get_text("language_saved"))

    def _set_text_if_present(self, attr_name: str, key: str, widget=None) -> None:
        """
        安全地设置控件文案。

        旧实现把几十个 ``self.ui.xxx.setText(...)`` 放在同一个 try 里，
        任何一个控件缺失都会让**整个**界面文案刷新失败（比如 action_update 在
        重生成 .ui 后消失就导致语言切换报错）。这里逐个容错。
        """
        widget = widget if widget is not None else getattr(self.ui, attr_name, None)
        if widget is None:
            return
        try:
            widget.setText(self._get_text(key))
        except Exception:  # noqa: BLE001
            logger.debug("设置文案失败: %s -> %s", attr_name, key, exc_info=True)

    def _refresh_ui_texts(self):
        """刷新主界面所有 UI 文本（逐控件容错，不会因单个控件缺失而中断）。"""
        self.setWindowTitle(self._get_text("app_title"))

        # ---- 菜单项 ----
        for attr, key in (
            ("action_edit_config", "edit_extractors"),
            ("action_save_config", "save_config"),
            ("action_load_config", "load_config"),
            ("magin_tool", "magic_tools"),
            ("action_view_log", "show_log"),
            ("action_chinese", "chinese"),
            ("action_english", "english"),
            ("action_instruction", "instruction"),
            ("action_about", "about"),
            ("action_update", "check_update"),
        ):
            self._set_text_if_present(attr, key)

        # 代码补全的 action（.ui 中不存在）
        self._set_text_if_present("", "view_analysis_report", getattr(self, "_report_action", None))
        self._set_text_if_present("", "view_regex_health", getattr(self, "_pattern_report_action", None))
        self._set_text_if_present("", "large_preview", getattr(self, "_large_preview_action", None))
        self._set_text_if_present("", "rename_and_time", getattr(self, "_properties_action", None))
        self._set_text_if_present("", "write_metadata", getattr(self, "_write_metadata_action", None))
        self._set_text_if_present("", "use_analysis_cache_action", getattr(self, "_cache_action", None))
        self._set_text_if_present("", "enable_extraction_log_action", getattr(self, "_extraction_log_action", None))
        self._set_text_if_present("", "cleanup_empty_dirs", getattr(self, "_cleanup_dirs_action", None))
        cleanup_btn = getattr(self, "cleanup_dirs_btn", None)
        if cleanup_btn is not None:
            self._set_text_if_present("", "cleanup_empty_dirs_btn", cleanup_btn)
        self._set_text_if_present("", "quit", getattr(self, "_exit_action", None))

        # ---- 菜单标题 ----
        for attr, key in (
            ("menu_config", "config"),
            ("menu_view", "view"),
            ("menu_language", "language"),
            ("menu_help", "help"),
            ("menu_view_analysis_report", "view_analysis_report"),
            ("menu_view_regular_expression", "view_regex_health"),
            ("menu_quit", "quit"),
        ):
            menu = getattr(self.ui, attr, None)
            if menu is not None:
                try:
                    menu.setTitle(self._get_text(key))
                except Exception:  # noqa: BLE001
                    logger.debug("设置菜单标题失败: %s", attr, exc_info=True)

        # ---- 按钮 / 标签 ----
        for attr, key in (
            ("pushButton_choose_input", "browse"),
            ("label_input", "source_dir"),
            ("pushButton_choose_output", "browse"),
            ("label_output", "output_dir"),
            ("pushButton_run", "analyze"),
            ("label_progressBar", "ready"),
            ("label_operate_mode", "operation_type"),
            ("label_same_name", "existing_files"),
            ("pushButton_do_file", "execute"),
            ("pushButton_choose_dependent", "select_dependency"),
            ("pushButton_choose_json", "select_error_file"),
            ("label_year", "year"),
            ("label_month", "month"),
            ("label_day", "day"),
            ("label_hour", "hour"),
            ("label_minute", "minute"),
            ("label_second", "second"),
            ("pushButton_modify_exif", "change_exif"),
            ("pushButton_modify_greatname", "change_compliant_filename"),
        ):
            self._set_text_if_present(attr, key)

        # ---- GroupBox 标题 ----
        for attr, key in (
            ("groupBox_operation", "file_operation"),
            ("groupBox_failed", "failed_images"),
            ("groupBox_date", "date_adjustment"),
            ("groupBox_preview", "image_preview"),
        ):
            box = getattr(self.ui, attr, None)
            if box is not None:
                try:
                    box.setTitle(self._get_text(key))
                except Exception:  # noqa: BLE001
                    logger.debug("设置分组标题失败: %s", attr, exc_info=True)

        # ---- 下拉框选项（顺序必须与 operations.OPERATIONS / EXIST_ACTIONS 一致）----
        self._retranslate_combos()

        # ---- 进度条格式 ----
        try:
            self.progress_bar.setFormat("%p%")
        except Exception:  # noqa: BLE001
            pass

        # ---- 状态栏 ----
        try:
            if self.progress_label.text() in ("就绪", "Ready"):
                self.progress_label.setText(self._get_text("ready"))
        except Exception:  # noqa: BLE001
            pass

    def _retranslate_combos(self):
        """
        按当前语言重写两个下拉框的显示文案，并保持用户已选项不变。

        注意：这里只改**显示**，不改变索引与语义；
        操作类型与同名策略的映射由 operations 模块负责。
        """
        operation_keys = ("link", "copy", "move")
        action_keys = ("skip", "overwrite", "rename_action")
        for combo, keys in ((self.operation_combo, operation_keys),
                            (self.exist_action_combo, action_keys)):
            if combo is None:
                continue
            current = combo.currentIndex()
            for index, key in enumerate(keys):
                if index < combo.count():
                    combo.setItemText(index, self._get_text(key))
            combo.setCurrentIndex(current)

    def _magic_tools(self):
        """魔术工具 - 文件名日期提取规则配置（PySide6 完整版本）"""
        # ✅ 防重复点击检查
        if self._magic_tools_opening:
            QMessageBox.warning(
                self,
                self._get_text("tip"),
                self._get_text("magic_tools_opened")
            )
            return

        try:
            # 打包环境下直接从 PicSense 包的资源路径导入
            from ui.magic_tools import MagicToolsDialog

            # ✅ 设置标记为正在打开
            self._magic_tools_opening = True

            # 创建魔术工具对话框 - 传入 base_dir
            dialog = MagicToolsDialog(
                self,
                self.config_manager,
                source_dir=self.source_dir_input.text(),
                output_dir=self.output_dir_input.text(),
                base_dir=self.base_dir  # ✅ 传递正确的运行目录
            )

            # 连接信号
            dialog.pattern_saved.connect(self._on_pattern_saved)

            # ✅ 对话框关闭时重置标记
            dialog.finished.connect(lambda: setattr(self, '_magic_tools_opening', False))

            # 显示对话框
            dialog.exec()
        except ImportError as e:
            # ✅ 异常时也重置标记
            self._magic_tools_opening = False
            QMessageBox.critical(
                self,
                self._get_text("error"),
                f"{self._get_text('magic_tools_load_failed')}: {str(e)}\n请确保 magic_tools_pyside6.py 文件存在"
            )
        except Exception as e:
            # ✅ 异常时也重置标记
            self._magic_tools_opening = False
            import traceback
            QMessageBox.critical(
                self,
                self._get_text("error"),
                f"{self._get_text('magic_tools_run_error')}: {str(e)}\n\n{traceback.format_exc()}"
            )

    def _on_pattern_saved(self, pattern: dict):
        """处理模式保存事件 - 静默记录，不弹窗干扰"""
        timestamp = datetime.now().strftime("%H:%M:%S")
        log_message = f"[{timestamp}] 新图案已保存: {pattern.get('name', 'Unknown')}"
        self.log_messages.append(log_message)
        self._add_log(log_message)  # 直接添加到日志区，不弹对话框

    def _browse_source_dir(self):
        """浏览源目录 - 委托给控制器"""
        self.controller.browse_source_dir()

    def _browse_output_dir(self):
        """浏览输出目录 - 委托给控制器"""
        self.controller.browse_output_dir()

    def _browse_error_file(self):
        """浏览错误文件 - 委托给控制器"""
        self.controller.browse_error_file()


    def _analyze_files(self):
        """分析文件 - 委托给控制器（控制器内部管理 UI 锁与线程）"""
        self.controller.analyze_files()

    def _execute_operation(self):
        """执行操作 - 委托给控制器（控制器内部管理 UI 锁与线程）"""
        self.controller.execute_operation()

    @Slot(int, int, str)
    def _update_progress(self, position: int, total: int, message: str):
        """更新进度"""
        if total > 0:
            self.progress_bar.setValue(int((position / total) * 100))
        self.progress_label.setText(message)

    @Slot(object)
    def _on_work_finished(self, result=None):
        """工作完成 - 更新 UI 状态 + 生成分析报告"""
        self._update_ui_state(True)

        summary = ""
        if isinstance(result, dict):
            success = result.get("success_count")
            failed = result.get("failed_count")
            if success is not None:
                summary = f"\n\n成功: {success}    失败: {failed if failed is not None else '-'}"

        self.progress_label.setText(self._get_text('complete'))
        try:
            self.statusBar().showMessage(self._get_text('complete'))
        except Exception:  # noqa: BLE001
            pass
        QMessageBox.information(
            self, self._get_text("info"), f"操作成功完成{summary}"
        )

        # 文件操作结束后，把"哪些文件换了年月/年月日目录"写进日志（不弹窗）
        if isinstance(result, dict) and result.get("audit_report"):
            try:
                text = layout_audit.render_report_text(
                    result["audit_report"], language=self.language)
                logger.info("===== 日期布局变更（操作后） =====")
                for line in text.splitlines():
                    logger.info("[layout-audit] %s", line)
                logger.info("===== 布局变更结束 =====")
            except Exception as e:  # noqa: BLE001
                logger.exception("记录布局变更失败: %s", e)

        organizer = self.controller.get_current_organizer()
        if not organizer:
            return
        try:
            # 使用 operations 模块把界面文案转换成稳定标识符
            operation_type = self._current_operation()
            success, report_path = self.business_service.generate_report(organizer, operation_type)
            if success:
                self.latest_report_path = report_path
                self._add_log(f"✅ 分析报告已生成: {os.path.basename(report_path)}")
            else:
                logger.error("生成报告失败: %s", report_path)
        except Exception as e:  # noqa: BLE001
            logger.exception("处理报告时发生异常: %s", e)

    # ------------------------------------------------------------------ #
    # 日期布局变更审计
    # ------------------------------------------------------------------ #
    def _show_layout_audit(self):
        """
        把"日期布局变更审计"写入日志（不再弹窗）。

        为什么改成日志
        --------------
        旧实现同步调用 ``audit_layout_changes``，它会**逐个文件**读取 EXIF
        作为真值（``_exif_truth_date``），上千个文件时足以让主线程卡死。

        现在改为：关掉逐文件 EXIF 读取（``with_truth=False``），只做纯路径比对，
        再把结果写进日志。既不会卡，也不打扰用户 —— 需要时去日志里翻即可。
        """
        output_dir = self.output_dir_input.text().strip()
        if not output_dir or not os.path.isdir(output_dir):
            QMessageBox.warning(self, self._get_text("warning"),
                                "请先选择有效的输出文件夹 / Please choose a valid output folder")
            return

        try:
            # with_truth=False：不读 EXIF，纯路径比对，毫秒级完成
            report = self.business_service.audit_layout_changes(
                output_dir, with_truth=False)
        except FileNotFoundError as e:
            logger.warning("布局审计跳过：%s", e)
            QMessageBox.information(self, self._get_text("info"), str(e))
            return
        except Exception as e:  # noqa: BLE001
            logger.exception("布局审计失败: %s", e)
            QMessageBox.critical(self, self._get_text("error"),
                                 f"布局审计失败 / Audit failed:\n{e}")
            return

        text = layout_audit.render_report_text(report, language=self.language)

        # 写进日志（每条加前缀，便于在日志文件里检索）
        logger.info("===== 日期布局审计 =====")
        for line in text.splitlines():
            logger.info("[layout-audit] %s", line)
        logger.info("===== 布局审计结束 =====")

        summary = report.get("summary", {})
        verdicts = summary.get("verdicts", {})
        QMessageBox.information(
            self, self._get_text("info"),
            "布局审计已写入日志 / Audit written to log\n\n"
            f"记录 {summary.get('total', 0)} 个文件\n"
            f"目录未变: {verdicts.get('stayed', 0)}    "
            f"目录改变: {verdicts.get('moved', 0)}    "
            f"无法比较: {verdicts.get('unknown', 0)}\n\n"
            "查看方式：视图 → 显示日志"
        )

    # ------------------------------------------------------------------ #
    # 当前界面选择 → 稳定标识符
    # ------------------------------------------------------------------ #
    def _current_operation(self) -> str:
        """当前下拉框对应的操作类型（link / copy / move）。"""
        combo = getattr(self, "operation_combo", None)
        if combo is None:
            return DEFAULT_OPERATION
        return operation_from_index(combo.currentIndex(), DEFAULT_OPERATION)

    def _current_exist_action(self) -> str:
        """当前下拉框对应的同名处理策略（skip / overwrite / rename）。"""
        combo = getattr(self, "exist_action_combo", None)
        if combo is None:
            return DEFAULT_EXIST_ACTION
        return exist_action_from_index(combo.currentIndex(), DEFAULT_EXIST_ACTION)

    @Slot(str)
    def _add_log(self, message: str):
        """添加一条界面日志（同时写入标准日志，便于排查）。"""
        self.log_messages.append(message)
        if len(self.log_messages) > 1000:
            self.log_messages = self.log_messages[-1000:]
        logger.info("%s", message)

    def _set_widgets_enabled(self, widget: QWidget, enabled: bool):
        """递归设置控件及其子控件的可用状态"""
        if not widget:
            return
        widget.setEnabled(enabled)
        for child in widget.findChildren(QWidget):
            # 进度条保持可用，让用户能看到进度
            if not isinstance(child, QProgressBar):
                child.setEnabled(enabled)

    def _update_ui_state(self, enabled: bool):
        """更新 UI 状态 - 分析/操作期间锁定界面，避免并发冲突"""
        self._set_widgets_enabled(self.ui.centralwidget, enabled)
        # 进度条与进度标签保持可用
        self.ui.progressBar.setEnabled(True)
        self.ui.label_progressBar.setEnabled(True)
        # 菜单中的动作也一并锁定，防止处理过程中重复触发
        try:
            self.ui.menubar.setEnabled(enabled)
        except Exception:  # noqa: BLE001
            pass

    def _select_dependency_file(self):
        """选择依赖文件（date_files.json）"""
        initial_dir = self.output_dir_input.text() or ""
        detail_file, _ = QFileDialog.getOpenFileName(
            self, self._get_text("select_dependency"), initial_dir,
            f"{self._get_text('json_files')} (*.json);;{self._get_text('all_files')} (*.*)"
        )
        if not detail_file or not os.path.exists(detail_file):
            return
        self.selected_detail_file = detail_file
        # 复制到输出目录并命名为配置中的 detail_file，业务层只认这个位置
        target_name = self.config_manager.get("General", "detail_file") or "date_files.json"
        output_dir = self.output_dir_input.text().strip()
        message = f"已选择依赖文件：{os.path.basename(detail_file)}"
        if output_dir and os.path.isdir(output_dir):
            try:
                target = os.path.join(output_dir, target_name)
                if os.path.normcase(os.path.abspath(detail_file)) != os.path.normcase(os.path.abspath(target)):
                    import shutil

                    shutil.copy2(detail_file, target)
                message += f"\n已同步到输出目录：{target_name}"
            except Exception as e:  # noqa: BLE001
                logger.exception("复制依赖文件失败")
                message += f"\n⚠️ 同步到输出目录失败：{e}"
        QMessageBox.information(self, self._get_text("info"), message)

    def _on_failed_image_select(self, item: QListWidgetItem):
        """选择失败图片 - 增加健壮性检查"""
        # ✅ 如果大图预览已打开，关闭它
        self.preview_manager.close_large_preview()

        row = self.failed_listbox.row(item)
        if 0 <= row < len(self.failed_images_list):
            self.current_failed_index = row
            self.current_failed_image = self.failed_images_list[row]
            filename, file_path = self.current_failed_image

            # ✅ image_info_label 已移除，文件名由 preview_manager 更新到状态栏
            try:
                self._display_image_preview(file_path)
                self._analyze_file_for_date(file_path)
            except Exception as e:
                logger.error(f"处理选中项时出错: {e}")
        else:
            logger.warning(f"选择了无效的列表索引: {row}")

    @Slot(QListWidgetItem)
    def _on_listbox_double_click(self, item=None):
        """
        双击失败列表项：打开大图预览。

        注意：``itemDoubleClicked`` 信号带一个 ``QListWidgetItem`` 参数。
        旧签名 ``def _on_listbox_double_click(self)`` 不带参数，PySide6 找不到
        可接受 1 个参数的重载 → 双击列表时只打印 "TypeError: too many arguments"
        并且**什么都不做**。这里声明被 @Slot 装饰的带参签名才能可靠触发。
        """
        if not self.current_failed_image:
            QMessageBox.warning(self, self._get_text("warning"), self._get_text("select_image_first"))
            return

        filename, file_path = self.current_failed_image
        file_path = os.path.normpath(file_path)

        if not os.path.exists(file_path):
            QMessageBox.critical(self, self._get_text("error"), f"{self._get_text('file_not_exist')}: {file_path}")
            return

        # ✅ 委托给预览管理器（支持图片和视频）
        self.preview_manager.show_large_preview(filename, file_path)

    def _show_large_preview(self):
        """显示大图/视频 - 委托给预览管理器"""
        target = self._current_target_file()
        if not target:
            QMessageBox.warning(self, self._get_text("warning"), self._get_text("select_image_first"))
            return

        filename, file_path = target
        file_path = os.path.normpath(file_path)

        if not os.path.exists(file_path):
            QMessageBox.critical(self, self._get_text("error"), f"{self._get_text('file_not_exist')}: {file_path}")
            return

        # ✅ 委托给预览管理器（支持图片和视频）
        self.preview_manager.show_large_preview(filename, file_path)

    def _display_image_preview(self, file_path):
        """显示预览 - 委托给媒体预览管理器"""
        # ✅ 新 UI 模式下使用 _image_label，旧模式使用 preview_view
        if self.ui and self.preview_manager._image_label:
            self.preview_manager.display_image_preview(file_path, self.preview_manager._image_label)
        else:
            self.preview_manager.display_image_preview(file_path, self.preview_view)

    def _analyze_file_for_date(self, file_path):
        """分析文件日期"""
        try:
            from extractors.factory import ExtractorFactory
            extractors_config = self.config_manager.get_extractors_config()
            max_years_past = self.config_manager.get("General", "max_years_past", 30)
            future_date_buffer_days = self.config_manager.get("General", "future_date_buffer_days", 0)
            extractors = ExtractorFactory.create_extractors(
                extractors_config,
                base_dir=self.base_dir,
                max_years_past=max_years_past,
                future_date_buffer_days=future_date_buffer_days
            )

            date_obj = None
            for extractor in extractors:
                if extractor.enabled:
                    date_obj = extractor.extract(file_path)
                    if date_obj:
                        min_date = datetime(1970, 1, 1)
                        max_date = datetime(2100, 12, 31)
                        if min_date <= date_obj <= max_date:
                            break

            if date_obj:
                self.year_input.setValue(date_obj.year)
                self.month_input.setValue(date_obj.month)
                self.day_input.setValue(date_obj.day)
                self.hour_input.setValue(date_obj.hour)
                self.minute_input.setValue(date_obj.minute)
                self.second_input.setValue(date_obj.second)
            else:
                # 未提取到日期，设置默认值
                self.year_input.setValue(1970)
                self.month_input.setValue(1)
                self.day_input.setValue(1)
                self.hour_input.setValue(0)
                self.minute_input.setValue(0)
                self.second_input.setValue(0)
        except Exception as e:
            logger.error(f"分析文件日期时出错：{e}")


    def _show_metadata_editor(self):
        """显示元数据编辑器对话框（支持图片和视频）"""
        if not self.current_failed_image:
            QMessageBox.warning(self, self._get_text("warning"), self._get_text("select_file_first"))
            return

        filename, file_path = self.current_failed_image
        file_ext = os.path.splitext(file_path)[1].lower()

        video_formats = ['.mp4', '.mov', '.avi', '.mkv', '.wmv', '.flv', '.webm',
                         '.m4v', '.mpg', '.mpeg', '.3gp', '.3g2']
        image_formats = ['.jpg', '.jpeg', '.tiff', '.tif']

        if file_ext in image_formats:
            self._edit_image_exif(filename, file_path)
        elif file_ext in video_formats:
            self._edit_video_metadata(filename, file_path)
        else:
            QMessageBox.information(
                self,
                self._get_text("unsupported_format"),
                self._get_text("metadata_unsupported_format").format(ext=file_ext),
            )

    def _edit_image_exif(self, filename: str, file_path: str):
        """编辑图片 EXIF 数据"""
        import importlib.util

        if importlib.util.find_spec("piexif") is None:
            QMessageBox.critical(
                self,
                self._get_text("missing_dependency"),
                "需要安装 piexif 库才能编辑 EXIF 数据。\n请运行: pip install piexif",
            )
            return

        # 检查是否为支持的图片格式
        file_ext = os.path.splitext(file_path)[1].lower()
        supported_formats = ['.jpg', '.jpeg', '.tiff', '.tif']

        if file_ext not in supported_formats:
            QMessageBox.warning(
                self,
                self._get_text("unsupported_format"),
                self._get_text("exif_unsupported_format").format(
                    ext=file_ext, formats=", ".join(supported_formats)
                ),
            )
            return

        year = self.year_input.value()
        month = self.month_input.value()
        day = self.day_input.value()
        hour = self.hour_input.value()
        minute = self.minute_input.value()
        second = self.second_input.value()

        try:
            dt_obj = datetime(year, month, day, hour, minute, second)
        except ValueError as e:
            QMessageBox.critical(self, self._get_text("error"), f"{self._get_text('date_invalid')}{e}")
            return

        exif_datetime = dt_obj.strftime("%Y:%m:%d %H:%M:%S")

        # ⚠️ 确认框必须在任何实际写入之前弹出：
        # 旧实现在用户点"取消"之前就已经 os.utime() 改了文件时间戳，
        # 等于"取消"也产生了副作用。
        reply = QMessageBox.question(
            self,
            self._get_text("confirm_exif_title"),
            f"{self._get_text('confirm_exif_body')}\n\n{exif_datetime}\n\n{self._get_text('file_label')}{filename}",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.No:
            return

        # 1) 写入 EXIF（原地写入，无损，不重新编码像素）
        success, message = _write_exif_data(file_path, dt_obj, "JPEG/TIFF")

        # 2) 同步文件时间戳（失败不影响 EXIF 结果）
        timestamp = dt_obj.timestamp()
        try:
            os.utime(file_path, (timestamp, timestamp))
        except Exception as e:  # noqa: BLE001
            logger.warning("更新文件修改时间失败 %s: %s", file_path, e)

        if success:
            self._add_log(f"✅ EXIF 拍摄日期已更新：{filename} -> {exif_datetime}")
            QMessageBox.information(self, self._get_text("success"),
                                    f"{self._get_text('exif_updated')}\n{exif_datetime}")
        else:
            logger.error("EXIF 写入失败 %s: %s", file_path, message)
            QMessageBox.critical(self, self._get_text("error"), message)

    def _edit_video_metadata(self, filename: str, file_path: str):
        """编辑视频元数据（MP4/MOV 用 mutagen，其它格式只能改时间戳）"""
        year = self.year_input.value()
        month = self.month_input.value()
        day = self.day_input.value()
        hour = self.hour_input.value()
        minute = self.minute_input.value()
        second = self.second_input.value()

        try:
            dt_obj = datetime(year, month, day, hour, minute, second)
        except ValueError as e:
            QMessageBox.critical(self, self._get_text("error"), f"{self._get_text('date_invalid')}{e}")
            return

        video_datetime = dt_obj.strftime("%Y-%m-%dT%H:%M:%S")

        # 同样地：确认之前不修改任何东西
        reply = QMessageBox.question(
            self,
            self._get_text("confirm_video_title"),
            f"{self._get_text('confirm_video_body')}\n\n{video_datetime.replace('T', ' ')}\n\n"
            f"{self._get_text('file_label')}{filename}",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.No:
            return

        # 无论元数据是否成功，先把文件时间戳改成目标日期（这是所有格式都支持的）
        timestamp = dt_obj.timestamp()
        try:
            os.utime(file_path, (timestamp, timestamp))
        except Exception as e:  # noqa: BLE001
            logger.warning("更新视频修改时间失败 %s: %s", file_path, e)

        file_ext = os.path.splitext(file_path)[1].lower()
        try:
            if file_ext in ('.mp4', '.mov', '.m4v'):
                self._edit_mp4_metadata(file_path, video_datetime, filename)
            else:
                QMessageBox.information(
                    self,
                    self._get_text("partial_success"),
                    self._get_text("video_metadata_limited").format(
                        ext=file_ext, when=video_datetime.replace('T', ' ')
                    ),
                )
                self._add_log(f"✅ 仅更新修改时间：{filename} -> {video_datetime}")
        except Exception as e:  # noqa: BLE001
            logger.exception("视频元数据写入失败")
            QMessageBox.critical(self, self._get_text("error"),
                                 f"{self._get_text('video_metadata_failed')}{e}")

    def _edit_mp4_metadata(self, file_path: str, video_datetime: str, filename: str):
        """
        编辑 MP4/MOV 文件的 ``©day`` 元数据。

        旧实现把"EasyMP4 成功"和"降级到 MP4 成功"两条分支的代码
        （写标签 + 改 mtime + 弹窗 + 记日志）整段复制了一遍，这里合并为一条路径。

        ⚠️ 必须直接用 ``mutagen.mp4.MP4``：``EasyMP4`` 不认 ``©day``
            这个原生原子（会抛 ``"'©day' is not a valid key"``），
            旧实现"优先 EasyMP4"导致这条路**从来没有成功过**。
        """
        try:
            from mutagen.mp4 import MP4
        except ImportError:
            QMessageBox.critical(
                self,
                self._get_text("missing_dependency"),
                self._get_text("mutagen_missing"),
            )
            return

        try:
            tags = MP4(file_path)
            if tags.tags is None:
                tags.add_tags()
            tags['\xa9day'] = [video_datetime]
            tags.save()

            dt = datetime.fromisoformat(video_datetime)
            timestamp = dt.timestamp()
            try:
                os.utime(file_path, (timestamp, timestamp))
            except Exception as e:  # noqa: BLE001
                logger.warning("更新文件修改时间失败 %s: %s", file_path, e)

            logger.info("MP4 元数据与修改时间已更新: %s", filename)
            self._add_log(f"✅ 视频元数据+修改时间已更新：{filename} -> {video_datetime}")
            QMessageBox.information(
                self, self._get_text("success"),
                f"✅ {self._get_text('video_metadata_updated')}\n\n"
                f"{video_datetime}\n"
                f"©day + mtime",
            )
        except Exception as e:  # noqa: BLE001
            logger.exception("MP4 元数据写入失败")
            QMessageBox.critical(self, self._get_text("error"),
                                 f"{self._get_text('video_metadata_failed')}{e}")

    def _show_file_properties(self):
        """
        文件属性：在预览/失败列表上直接改名、改修改时间与创建时间。

        改名与"写记录文件"由主窗口负责（复用 `_sync_rename_to_detail_json`），
        时间戳交给 platform_utils（Windows 可改创建时间，POSIX 只改 mtime/atime）。
        """
        target = self._current_target_file()
        if not target:
            QMessageBox.warning(self, self._get_text("warning"), self._get_text("select_image_first"))
            return

        filename, file_path = target
        if not os.path.exists(file_path):
            QMessageBox.critical(self, self._get_text("error"),
                                 f"{self._get_text('file_not_exist')}: {file_path}")
            return

        from ui.file_dialogs import FilePropertiesDialog

        dialog = FilePropertiesDialog(self, file_path, self._get_text)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return

        changes = dialog.changes()
        new_path = file_path
        new_name = filename
        problems = []

        # 1) 改名（先改名，后续时间戳作用在新路径上）
        if changes.get("name"):
            success, result = self.business_service.rename_file(file_path, changes["name"])
            if success:
                new_path = result
                new_name = os.path.basename(result)
                self.failed_images_list[self.current_failed_index] = (new_name, new_path)
                item = self.failed_listbox.item(self.current_failed_index)
                if item is not None:
                    item.setText(new_name)
                self.current_failed_image = (new_name, new_path)
                self._sync_rename_to_detail_json(filename, new_name, new_path)
                self._add_log(f"文件属性-改名：{filename} -> {new_name}")
            else:
                problems.append(f"改名失败：{result}")

        # 2) 文件时间
        if changes.get("mtime") is not None or changes.get("atime") is not None \
                or changes.get("creation") is not None:
            ok, message = platform_utils.set_file_times(
                new_path,
                mtime=changes.get("mtime"),
                atime=changes.get("atime"),
                creation=changes.get("creation"),
            )
            if ok:
                self._add_log(f"文件属性-时间：{new_name} -> {message}")
            else:
                problems.append(message)

        if new_path != file_path:
            self._display_image_preview(new_path)

        if problems:
            QMessageBox.warning(self, self._get_text("warning"), "\n".join(problems))
        else:
            QMessageBox.information(self, self._get_text("info"),
                                    self._get_text("properties_saved"))

    def _current_target_file(self):
        """
        当前操作对象：(显示名, 完整路径)。

        优先用失败列表里选中的项；没有选中时退回"预览里正在显示的文件"，
        这样用户可以直接在预览上右键改属性。
        """
        if self.current_failed_image:
            return self.current_failed_image
        current = getattr(self.preview_manager, "_current_playing_file", None)
        if current and os.path.exists(str(current)):
            return os.path.basename(str(current)), str(current)
        return None

    def _show_preview_context_menu(self, global_pos):
        """预览区右键菜单：改名/时间、在文件夹中显示、用系统程序打开。"""
        target = self._current_target_file()
        menu = QMenu(self)
        props_action = menu.addAction(self._get_text("rename_and_time"))
        props_action.setEnabled(bool(target))
        reveal_action = menu.addAction(self._get_text("reveal_in_folder"))
        reveal_action.setEnabled(bool(target))
        open_action = menu.addAction(self._get_text("large_preview"))
        open_action.setEnabled(bool(target))

        chosen = menu.exec(global_pos)
        if chosen is None:
            return
        if chosen is props_action:
            self._show_file_properties()
        elif chosen is reveal_action and target:
            ok, error = platform_utils.reveal_in_file_manager(target[1])
            if not ok:
                QMessageBox.warning(self, self._get_text("warning"), error)
        elif chosen is open_action:
            self._show_large_preview()

    def _change_file_name(self):
        """修改文件名 - 委托给业务服务层"""
        if not self.current_failed_image:
            QMessageBox.warning(self, self._get_text("warning"), self._get_text("select_image_first"))
            return

        filename, file_path = self.current_failed_image
        new_name, ok = QInputDialog.getText(self, self._get_text("rename"), self._get_text("enter_new_name"), text=filename)

        if not ok or not new_name or new_name == filename:
            return

        success, result = self.business_service.rename_file(file_path, new_name)
        if not success:
            QMessageBox.critical(self, self._get_text("error"), f"{self._get_text('rename_failed')}{result}")
            return

        new_filename = os.path.basename(result)
        # 更新 UI 列表
        self.failed_images_list[self.current_failed_index] = (new_filename, result)
        item = self.failed_listbox.item(self.current_failed_index)
        if item is not None:
            item.setText(new_filename)
        self.current_failed_image = (new_filename, result)

        # 同步更新 detail JSON 中的文件名和路径
        self._sync_rename_to_detail_json(filename, new_filename, result)

        self._display_image_preview(result)
        self._add_log(f"重命名文件：{filename} -> {new_filename}")
        QMessageBox.information(self, self._get_text("info"), self._get_text("rename_success"))

    def _sync_rename_to_detail_json(self, old_filename: str, new_filename: str, new_path: str):
        """
        同步更新 detail JSON 中的文件名和路径
        
        Args:
            old_filename: 旧文件名
            new_filename: 新文件名
            new_path: 新文件路径
        """
        organizer = self.controller.get_current_organizer()
        if not organizer or not hasattr(organizer, 'detail_config'):
            logger.warning("没有活动的 organizer，跳过 JSON 同步")
            return
        
        detail_config = organizer.detail_config
        
        if "files" not in detail_config:
            return
        
        # 遍历所有日期，查找并更新文件名
        updated = False
        for date_section, files_dict in detail_config["files"].items():
            if old_filename in files_dict:
                # 保存旧记录
                old_record = files_dict[old_filename]
                
                # 删除旧记录
                del files_dict[old_filename]
                
                # 添加新记录（保持其他字段不变，只更新 path）
                old_record["path"] = new_path
                files_dict[new_filename] = old_record
                
                updated = True
                logger.info(f"✅ JSON 已同步：{date_section}/{old_filename} -> {new_filename}")
                
                # ✅ 同步更新失败列表中的显示文本
                self._update_failed_list_display(old_filename, new_filename, date_section, new_path)
                break
        
        if updated:
            # 用 organizer 自己的 detail_file 路径（= 输出目录/date_files.json），
            # 旧实现从 config 里取 "detail_file" 再要求是绝对路径，
            # 而配置里存的通常只是文件名 → 重命名后记录永远同步不到磁盘。
            try:
                detail_path = getattr(organizer, "detail_file", None)
                if not detail_path:
                    output_dir = getattr(organizer, "output_dir", "") or self.output_dir_input.text().strip()
                    file_name = self.config_manager.get("General", "detail_file") or "date_files.json"
                    detail_path = os.path.join(output_dir, file_name) if output_dir else None
                if detail_path:
                    safe_io.atomic_write_json(detail_path, detail_config, indent=2)
                    logger.info("详细记录文件已同步: %s", detail_path)
                else:
                    logger.warning("无法确定详细记录文件路径，跳过同步")
            except Exception as e:  # noqa: BLE001
                logger.exception("保存详细记录文件失败: %s", e)
        else:
            logger.debug(f"文件 {old_filename} 不在成功 JSON 中，无需同步")
    
    def _update_failed_list_display(self, old_filename: str, new_filename: str, date_section: str, new_path: str = None):
        """
        更新失败列表中显示的日期/文件名格式
        
        Args:
            old_filename: 旧文件名（可能包含日期前缀）
            new_filename: 新文件名
            date_section: 日期部分（如 2025-04-05）
            new_path: 新文件路径（可选）
        """
        # 遍历列表，查找匹配的项
        for i in range(self.failed_listbox.count()):
            item = self.failed_listbox.item(i)
            if item:
                display_text = item.text()
                
                # 检查是否是 日期/文件名 格式
                if '/' in display_text:
                    parts = display_text.split('/', 1)
                    if len(parts) == 2:
                        list_date, list_filename = parts
                        
                        # 如果文件名匹配
                        if list_filename == old_filename or display_text == old_filename:
                            # 更新为新的显示格式：日期/新文件名
                            new_display_text = f"{date_section}/{new_filename}"
                            item.setText(new_display_text)
                            
                            # 如果这是当前选中的项，也要更新 current_failed_image
                            if i == self.current_failed_index:
                                actual_path = new_path if new_path else self.current_failed_image[1]
                                self.current_failed_image = (new_display_text, actual_path)
                                logger.info(f"✅ 当前选中项已更新路径：{actual_path}")
                            
                            logger.info(f"✅ 列表显示已更新：{display_text} -> {new_display_text}")
                            break

    def _save_image_info(self):
        """保存图片信息（修改文件元数据 + 修改日期）"""
        if not self.current_failed_image:
            QMessageBox.warning(self, self._get_text("warning"), "请先选择一个文件")
            return

        filename, file_path = self.current_failed_image
        file_path = os.path.normpath(file_path)

        if not os.path.exists(file_path):
            QMessageBox.critical(self, self._get_text("error"), f"文件不存在: {file_path}")
            return

        year = self.year_input.value()
        month = self.month_input.value()
        day = self.day_input.value()
        hour = self.hour_input.value()
        minute = self.minute_input.value()
        second = self.second_input.value()

        try:
            dt = datetime(year, month, day, hour, minute, second)
        except ValueError as e:
            QMessageBox.critical(self, self._get_text("error"), f"日期格式不正确：{str(e)}")
            return

        # ✅ 1. 首先更新文件的修改时间（所有文件格式都支持）
        try:
            timestamp = dt.timestamp()
            os.utime(file_path, (timestamp, timestamp))
            logger.info(f"✅ 文件修改时间已更新：{filename} -> {dt}")
        except Exception as e:
            logger.warning(f"更新文件修改时间失败：{e}")

        # ✅ 2. 尝试修改元数据（图片和部分视频）
        file_ext = os.path.splitext(file_path)[1].lower()
        success, message = self._modify_file_metadata(file_path, file_ext, dt)

        if success:
            QMessageBox.information(self, self._get_text("info"),
                                  f"✅ 文件信息已更新:\n\n"
                                  f"📅 日期：{dt.strftime('%Y-%m-%d %H:%M:%S')}\n"
                                  f"📝 元数据：{message}")
            self._add_log(f"✅ 更新元数据+修改时间：{filename} -> {dt}")
        else:
            # 元数据修改失败，但至少修改时间已更新
            QMessageBox.information(
                self,
                "部分成功",
                f"✅ 文件修改时间已更新\n\n"
                f"📅 {dt.strftime('%Y-%m-%d %H:%M:%S')}\n\n"
                f"⚠️ 元数据修改限制：\n{message}\n\n"
                f"提示：某些格式不支持元数据写入，但修改时间已更新。"
            )
            self._add_log(f"✅ 仅更新修改时间：{filename} -> {dt}")

    def _modify_file_metadata(self, file_path: str, file_ext: str, dt: datetime) -> Tuple[bool, str]:
        """
        修改文件元数据

        Returns:
            (success: bool, message: str)
        """
        # 支持的图片格式及其元数据支持情况
        image_formats_support = {
            '.jpg': {'support': 'full', 'method': 'exif', 'name': 'JPEG'},
            '.jpeg': {'support': 'full', 'method': 'exif', 'name': 'JPEG'},
            '.png': {'support': 'partial', 'method': 'text_chunk', 'name': 'PNG'},
            '.tiff': {'support': 'full', 'method': 'exif', 'name': 'TIFF'},
            '.tif': {'support': 'full', 'method': 'exif', 'name': 'TIFF'},
            '.webp': {'support': 'partial', 'method': 'exif', 'name': 'WebP'},
            '.bmp': {'support': 'none', 'method': None, 'name': 'BMP'},
            '.gif': {'support': 'none', 'method': None, 'name': 'GIF'},
            '.heic': {'support': 'limited', 'method': 'exif', 'name': 'HEIC'},
            '.heif': {'support': 'limited', 'method': 'exif', 'name': 'HEIF'},
        }

        # 支持的视频格式
        video_formats_support = {
            '.mp4': {'support': 'partial', 'method': 'moov_atom', 'name': 'MP4'},
            '.mov': {'support': 'partial', 'method': 'moov_atom', 'name': 'MOV'},
            '.avi': {'support': 'none', 'method': None, 'name': 'AVI'},
            '.mkv': {'support': 'none', 'method': None, 'name': 'MKV'},
            '.wmv': {'support': 'none', 'method': None, 'name': 'WMV'},
        }

        # 检查是否为图片格式
        if file_ext in image_formats_support:
            format_info = image_formats_support[file_ext]
            return self._modify_image_metadata(file_path, dt, format_info)

        # 检查是否为视频格式
        elif file_ext in video_formats_support:
            format_info = video_formats_support[file_ext]
            return _modify_video_metadata(file_path, dt, format_info)

        else:
            return False, f"不支持的文件格式：{file_ext}"

    def _modify_image_metadata(self, file_path: str, dt: datetime, format_info: dict) -> Tuple[bool, str]:
        """修改图片元数据"""
        format_name = format_info['name']
        method = format_info['method']

        try:
            if method == 'exif':
                return _write_exif_data(file_path, dt, format_name)
            elif method == 'text_chunk':
                return self._write_png_text_chunk(file_path, dt)
            else:
                return False, f"{format_name} 格式不支持元数据写入"

        except ImportError as e:
            return False, f"缺少必要的库：{str(e)}\n请安装: pip install piexif"
        except Exception as e:
            return False, f"写入元数据时出错：{str(e)}"

    def _write_png_text_chunk(self, file_path: str, dt: datetime) -> Tuple[bool, str]:
        """
        写入 PNG 文本块（PNG 没有 EXIF，只有 tEXt/iTXt 元数据）。

        历史 bug：临时文件名是 ``xxx.png.temp``，而 ``PIL.Image.save()`` 在没有
        显式 ``format`` 时按扩展名猜格式，"".temp" 无法识别 →
        每次都抛 ``unknown file extension: .temp``，PNG 元数据写入从未成功过。
        现在显式传 ``format="PNG"``，并用同目录的临时文件 + ``os.replace`` 保证原子替换。
        """
        try:
            from PIL import Image, PngImagePlugin
        except ImportError:
            return False, "缺少 Pillow 库，无法写入 PNG 元数据。请执行: pip install pillow"

        temp_path = f"{file_path}.tmp.png"  # 同目录、扩展名合法，便于 PIL 与 os.replace
        try:
            with Image.open(file_path) as img:
                img.load()
                metadata = dict(img.info or {})
                metadata['Creation Time'] = dt.strftime("%Y-%m-%d %H:%M:%S")
                metadata['Modify Date'] = dt.strftime("%Y-%m-%d %H:%M:%S")

                png_info = PngImagePlugin.PngInfo()
                for key, value in metadata.items():
                    if isinstance(value, str):
                        png_info.add_text(key, value)

                img.save(temp_path, format="PNG", pnginfo=png_info)

            os.replace(temp_path, file_path)
            return True, "PNG 文本元数据已更新（文件已重新编码）"
        except Exception as e:  # noqa: BLE001
            logger.error("PNG 元数据写入失败 %s: %s", file_path, e)
            return False, f"PNG 元数据写入失败：{e}"
        finally:
            try:
                if os.path.exists(temp_path):
                    os.remove(temp_path)
            except OSError:
                pass

    def _open_file_with_system_app(self, file_path):
        """
        用系统默认程序打开文件。

        旧实现在这里单独写了一份 Windows/macOS/Linux 分支，而且用
        ``subprocess.call``（阻塞 UI 线程）。现在统一走 platform_utils。
        """
        ok, error = platform_utils.open_path(file_path)
        if not ok:
            QMessageBox.critical(self, self._get_text("error"),
                                 f"{self._get_text('cannot_open_file')}{error}")

    def _save_config(self, silent: bool = False):
        """
        保存界面配置。

        重要：配置里只允许存**稳定标识符**（link/copy/move、skip/overwrite/rename），
        不能存界面文案。旧实现存的是 "复制"/"跳过"，导致下次启动执行文件操作时
        被判定为未知操作类型、所有文件处理失败。
        """
        config = self.config_manager
        saved = True
        saved &= config.set("General.source_dir", self.source_dir_input.text().strip())
        saved &= config.set("General.output_dir", self.output_dir_input.text().strip())
        saved &= config.set("General.file_operation", self._current_operation())
        saved &= config.set("General.exist_action", self._current_exist_action())
        saved &= config.set("GUI.window_size", f"{self.width()}x{self.height()}")

        if not silent:
            if saved:
                QMessageBox.information(self, self._get_text("info"),
                                        self._get_text("config_saved_successfully"))
            else:
                QMessageBox.warning(self, self._get_text("warning"),
                                    self._get_text("save_config_error"))

    def _load_config(self):
        """从配置恢复界面状态（路径、下拉框选项、窗口尺寸）。"""
        config = self.config_manager
        self.source_dir_input.setText(config.get("General", "source_dir") or "")
        self.output_dir_input.setText(config.get("General", "output_dir") or "")

        # 直接按索引恢复，不再依赖 itemText().startswith() 匹配本地化文案
        self.operation_combo.setCurrentIndex(operation_index(config.get_file_operation()))
        self.exist_action_combo.setCurrentIndex(exist_action_index(config.get_exist_action()))

        # 恢复窗口尺寸（忽略非法值）
        size = config.get("GUI", "window_size") or ""
        if isinstance(size, str) and "x" in size:
            try:
                width, height = (int(part) for part in size.lower().split("x", 1))
                if width >= 800 and height >= 600:
                    self.resize(width, height)
            except (ValueError, TypeError):
                logger.debug("忽略非法的窗口尺寸配置: %r", size)

    # ------------------------------------------------------------------ #
    # 分析选项（使用缓存 / 生成分析日志）——「视图」菜单里的两个勾选项
    # ------------------------------------------------------------------ #
    def _sync_analysis_option_actions(self):
        """把配置里的开关状态同步到两个可勾选菜单项（不触发 toggled 写回）。"""
        cache_on = True
        log_on = False
        try:
            cache_on = bool(self.config_manager.get("General", "use_analysis_cache", True))
            log_on = bool(self.config_manager.get("General", "enable_extraction_log", False))
        except Exception:  # noqa: BLE001 - 读配置失败按默认
            logger.debug("读取分析选项失败", exc_info=True)

        for action, value in ((self._cache_action, cache_on),
                              (self._extraction_log_action, log_on)):
            if action is None:
                continue
            blocked = action.blockSignals(True)
            try:
                action.setChecked(value)
            finally:
                action.blockSignals(blocked)

    def _set_analysis_option(self, key: str, value: bool, label: str):
        """把单个开关写回 config.json（失败只记日志，不打断用户）。"""
        try:
            self.config_manager.set(f"General.{key}", bool(value))
        except Exception as exc:  # noqa: BLE001
            logger.error("保存分析选项 %s 失败: %s", key, exc)
            QMessageBox.warning(self, self._get_text("warning"),
                                f"保存配置失败：{exc}")
            return
        state = self._get_text("enabled") if value else self._get_text("disabled_short")
        self._add_log(f"⚙️ {label}: {state}")

    def _toggle_analysis_cache(self, checked: bool):
        """「使用分析缓存」勾选变化 → 立刻写配置（下次分析生效）。"""
        self._set_analysis_option("use_analysis_cache", checked,
                                  self._get_text("use_analysis_cache_action"))

    def _toggle_extraction_log(self, checked: bool):
        """「生成分析日志」勾选变化 → 立刻写配置（下次分析生效）。"""
        self._set_analysis_option("enable_extraction_log", checked,
                                  self._get_text("enable_extraction_log_action"))

    # ------------------------------------------------------------------ #
    # 帮助 → 检查更新 / 关于（检查 → 浏览器打开发布页 / 一键静默安装）
    # ------------------------------------------------------------------ #
    def _ensure_update_bridge(self):
        """
        创建（并缓存）更新检查的后台线程桥。

        网络请求绝不能放在 GUI 线程里（一个慢 DNS 就能让窗口"未响应"）。
        这里用局部 import 创建信号桥，避免改动模块顶部的 Qt 导入，
        也避免和 controller 的 work_finished 信号（已被"分析完成"占用）混淆。
        """
        bridge = getattr(self, "_update_bridge", None)
        if bridge is not None:
            return bridge

        from PySide6.QtCore import QObject, Signal

        class _UpdateBridge(QObject):
            finished = Signal(object)

        bridge = _UpdateBridge(self)
        bridge.finished.connect(self._on_update_checked)
        self._update_bridge = bridge
        return bridge

    def _update_source(self) -> str:
        """
        版本清单地址。

        优先级：【config.json 的 update_url】>【代码里固定的发布地址】。
        发布地址固定写在 ``infra.updater.DEFAULT_UPDATE_URL``，
        所以用户的 config.json 什么都不用填就能检查更新；
        想让某个用户完全关掉检查，把它写成 ``"none"`` 即可。
        """
        from infra import updater

        configured = ""
        try:
            configured = str(self.config_manager.get("General", "update_url", "") or "")
        except Exception:  # noqa: BLE001 - 读配置失败按"未配置"处理
            logger.debug("读取 update_url 失败", exc_info=True)
        return updater.resolve_update_url(configured)

    def _update_auto_install(self) -> bool:
        """
        发现新版本时是否直接下载安装包（config.json → auto_install_update）。

        注意“自动”仅指**自动把安装包下载好**，安装向导一定会弹出来让用户看，
        见 :meth:`_install_update`。
        """
        try:
            return bool(self.config_manager.get("General", "auto_install_update", False))
        except Exception:  # noqa: BLE001
            logger.debug("读取 auto_install_update 失败", exc_info=True)
            return False

    def _start_update_check(self, origin: str = "menu"):
        """
        后台检查新版本。

        参数:
            origin: ``"menu"``（帮助→检查更新）或 ``"about"``（关于对话框）。
                    两者只是结果展示方式不同，检查逻辑完全一致。
        """
        from infra import updater

        self._update_origin = origin
        source = self._update_source()

        if not source:
            text = self._get_text("update_status_unconfigured")
            if origin == "about":
                self._set_about_status(text)
            else:
                QMessageBox.information(
                    self, self._get_text("check_update"),
                    f"{self._get_text('version_label')}: {updater.APP_VERSION}\n\n{text}",
                )
            return

        if origin == "about":
            self._set_about_status(
                self._get_text("update_status_checking").format(version=updater.APP_VERSION))
        self.statusBar().showMessage(self._get_text("checking_update"), 4000)

        bridge = self._ensure_update_bridge()
        updater.check_in_background(
            source,
            lambda info: bridge.finished.emit(info),
            current_version=updater.APP_VERSION,
        )

    def _check_for_update(self):
        """「帮助 → 检查更新」：后台拉取版本清单，弹窗告知结果。"""
        self._start_update_check(origin="menu")

    @Slot(object)
    def _on_update_checked(self, info=None):
        """后台线程检查完成 → 在主线程处理（弹窗 / 刷新关于对话框）。"""
        from infra import updater

        self.statusBar().clearMessage()
        origin = getattr(self, "_update_origin", "menu")
        about = origin == "about"

        if info is None:
            message = self._get_text("update_status_failed").format(
                error="没有收到结果 / no result")
            if about:
                self._set_about_status(message)
            else:
                QMessageBox.warning(self, self._get_text("warning"), message)
            return

        if getattr(info, "error", ""):
            # 检查失败不打扰菜单用户（已有弹窗），关于对话框里就地显示原因
            if about:
                self._set_about_status(
                    self._get_text("update_status_failed").format(error=info.error))
            else:
                QMessageBox.warning(self, self._get_text("warning"), info.to_text())
            return

        if not getattr(info, "available", False):
            up_to_date = self._get_text("update_status_uptodate").format(
                version=updater.APP_VERSION)
            if about:
                self._set_about_status(up_to_date)
            else:
                QMessageBox.information(self, self._get_text("check_update"), info.to_text())
            return

        # ---- 发现新版本 ----
        self._last_update_info = info
        if about:
            self._set_about_status(
                self._get_text("update_status_available").format(
                    remote=info.remote_version, current=info.current_version))
            self._set_about_buttons_enabled(True)
            if (self._update_auto_install()
                    and updater.can_self_update()
                    and updater.looks_like_installer(info.download_url)):
                # 用户显式开了 auto_install_update：直接把安装包准备好，
                # 但**不静默** —— 安装向导照常弹出来（见 _install_update）
                self._install_update(info, confirm=False)
            elif info.download_url:
                # 默认行为：直接用浏览器打开发布页（用户可以自己下载安装包）
                self._open_update_page(info)
        else:
            self._prompt_update(info)

    def _prompt_update(self, info):
        """菜单入口：列出新版本信息，让用户选择「一键更新 / 打开发布页 / 稍后」。"""
        from infra import updater

        box = QMessageBox(self)
        box.setWindowTitle(self._get_text("update_available"))
        box.setText(info.to_text())
        box.setInformativeText(self._get_text("update_open_download_hint"))

        install_btn = None
        if updater.can_self_update() and updater.looks_like_installer(info.download_url):
            install_btn = box.addButton(self._get_text("update_install_now"),
                                        QMessageBox.ButtonRole.AcceptRole)
        page_btn = box.addButton(self._get_text("update_open_page"),
                                 QMessageBox.ButtonRole.ActionRole)
        later_btn = box.addButton(self._get_text("close"),
                                  QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(install_btn or page_btn)
        box.setEscapeButton(later_btn)
        box.exec()

        clicked = box.clickedButton()
        if install_btn is not None and clicked is install_btn:
            self._install_update(info, confirm=True)
        elif clicked is page_btn:
            self._open_update_page(info)

    def _open_update_page(self, info) -> None:
        """用默认浏览器打开发布页（下载地址）。"""
        from infra import updater

        url = getattr(info, "download_url", "") or ""
        if not url:
            return
        ok, error = updater.open_download_page(url)
        if not ok:
            logger.warning("打开发布页失败: %s", error)
            QMessageBox.critical(self, self._get_text("error"),
                                 f"{self._get_text('cannot_open_file')}{error}")

    def _install_update(self, info, confirm: bool = True) -> None:
        """
        一键更新：下载安装包 → 校验 SHA-256 → **关闭本程序 → 启动安装程序（正常向导）**。

        为什么一定要先关自己：安装程序要覆盖 ``PicSense.exe``，文件被占用就覆盖不了。
        自己先退出去，比“安装程序去强关它”（/FORCECLOSEAPPLICATIONS）干净得多。

        为什么不静默：静默安装会在用户没看到任何界面的情况下换掉整个程序，
        非常容易让人反感。这里只是“替用户把包下好、双击一下”，
        删不删旧版本、装到哪、要不要快捷方式 —— 全部由用户自己确认。
        """
        from infra import updater

        if info is None or not getattr(info, "download_url", ""):
            return

        if not updater.can_self_update():
            QMessageBox.information(self, self._get_text("check_update"),
                                    self._get_text("update_install_unavailable"))
            self._open_update_page(info)
            return

        if not updater.looks_like_installer(info.download_url):
            # 发布的是 zip 等非安装包，没法交给安装程序 → 退回浏览器下载
            QMessageBox.information(self, self._get_text("check_update"),
                                    self._get_text("update_install_unavailable"))
            self._open_update_page(info)
            return

        if confirm:
            reply = QMessageBox.question(
                self, self._get_text("update_install_now"),
                self._get_text("update_install_confirm").format(version=info.remote_version),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return

        self._download_and_install(info)

    def _download_and_install(self, info) -> None:
        """在后台线程下载安装包（带进度条），完成后启动安装并退出。"""
        import threading

        from PySide6.QtCore import QObject, Signal
        from PySide6.QtWidgets import QProgressDialog

        from infra import updater

        dialog = QProgressDialog(self._get_text("update_downloading"), "", 0, 0, self)
        dialog.setWindowTitle(self._get_text("update_install_now"))
        dialog.setWindowModality(Qt.WindowModality.WindowModal)
        dialog.setMinimumDuration(0)
        dialog.setAutoClose(False)
        dialog.setAutoReset(False)
        # 不提供取消：删掉半个安装包对用户没有任何好处，不如一次装完
        dialog.setCancelButton(None)
        dialog.show()
        self._download_dialog = dialog

        class _DownloadBridge(QObject):
            progress = Signal(int, int)
            finished = Signal(bool, str)

        bridge = _DownloadBridge(self)
        self._download_bridge = bridge
        bridge.progress.connect(self._on_update_download_progress)
        bridge.finished.connect(lambda ok, result: self._on_update_download_finished(ok, result, info))

        target = updater.default_installer_path(info)

        def _worker():
            ok, result = updater.download_installer(
                info, target_path=target,
                progress=lambda done, total: bridge.progress.emit(int(done), int(total)),
            )
            bridge.finished.emit(bool(ok), str(result))

        self._set_about_status(self._get_text("update_status_installing"))
        threading.Thread(target=_worker, daemon=True, name="update-download").start()

    @Slot(int, int)
    def _on_update_download_progress(self, done: int, total: int) -> None:
        """下载进度回到主线程后刷新进度条（未知总大小时用不确定模式）。"""
        dialog = getattr(self, "_download_dialog", None)
        if dialog is None:
            return
        try:
            if total > 0:
                percent = max(0, min(100, int(done * 100 / total)))
                dialog.setRange(0, 100)
                dialog.setValue(percent)
                dialog.setLabelText(
                    self._get_text("update_downloading_progress").format(percent=percent))
            else:
                dialog.setRange(0, 0)
        except RuntimeError:  # 对话框已被销毁
            self._download_dialog = None

    def _on_update_download_finished(self, ok: bool, result: str, info) -> None:
        """安装包下载/校验结束 → 先关自己，再启动安装向导。"""
        dialog = getattr(self, "_download_dialog", None)
        if dialog is not None:
            try:
                dialog.close()
            except RuntimeError:
                pass
            self._download_dialog = None
        self._download_bridge = None

        if not ok:
            logger.warning("更新包下载失败: %s", result)
            QMessageBox.critical(
                self, self._get_text("error"),
                f"{self._get_text('update_install_download_failed')}\n{result}")
            self._set_about_status(
                self._get_text("update_status_failed").format(error=result))
            return

        QMessageBox.information(
            self, self._get_text("update_install_now"),
            self._get_text("update_install_launched").format(path=result))

        # 关键顺序：【先退自己 → 等进程真的消失 → 再启动安装程序】
        #
        # 反过来（先启安装程序、自己还占着 exe）在打包版里会出很恶心的时序问题：
        # 安装程序正在校验/覆盖 ``PicSense.exe``，而我们还在退出收尾
        # （保存配置、释放 Qt 多媒体资源），两边抢同一个 exe / 同一个目录 ——
        # 轻则安装向导报“文件被占用”，重则用户体验到“点完更新就卡死”。
        #
        # 这里把“启动安装程序”放到一个独立的守护进程里：它先延时约 1 秒
        # （等本进程退出、释放对 PicSense.exe 的占用），再拉起安装向导 ——
        # 用户看到的就是“关闭 → 稍候片刻 → 安装界面”。
        logger.info("准备更新：退出后启动安装程序 %s", result)
        self._pending_installer_path = result
        from PySide6.QtCore import QTimer

        QTimer.singleShot(0, self.close)

    def _launch_installer_after_exit(self, installer_path: str) -> None:
        """
        启动一个“等本进程退出后再拉起安装程序”的守护进程。

        为什么要守护：Windows 上程序无法在退出前把自己的 exe 交出去给安装程序，
        而先启安装程序又有抢占。

        具体实现（``ping`` 延时 + ``start ""`` 独立拉起 + cmd 引号处理）都在
        :func:`infra.updater.schedule_install_after_exit` 里。UI 层**不直接碰**
        ``subprocess``（项目约定：平台相关代码只在 infra / platform_utils）。
        """
        from infra import updater

        updater.schedule_install_after_exit(installer_path)

    # ------------------------------------------------------------------ #
    # 清理空文件夹（视图 → 清理空文件夹 / Ctrl+E）
    # ------------------------------------------------------------------ #
    def _cleanup_empty_dirs(self):
        """
        删除**目标路径**（输出目录）下的空文件夹。

        典型场景：整理完照片后，源目录/输出目录里剩下 ``2024\\5\\1`` 这种
        被搬空的日期目录。本功能会把它们从最深处一路删到只留下目标路径本身。

        安全设计（详见 :mod:`infra.dir_cleanup`）：
          * **目标路径本身永不删除**，无论它多空；
          * 不跟随符号链接，不碰 ``.git`` / ``logs`` / 回收站等目录；
          * 只删"真正空"的目录（用 ``os.rmdir`` 判定，非空会失败并跳过）；
          * 先**预览**再确认，预览与执行走同一套遍历，数量一致。
        """
        from infra import dir_cleanup

        target = (self.output_dir_input.text() or "").strip()
        if not target:
            QMessageBox.warning(self, self._get_text("warning"),
                                self._get_text("cleanup_need_target"))
            return
        if not os.path.isdir(target):
            QMessageBox.warning(self, self._get_text("warning"),
                                f"{self._get_text('cleanup_dir_missing')}\n{target}")
            return

        # ---- 1) 先预览（完全不产生副作用）----
        try:
            preview = dir_cleanup.scan_empty_dirs(target)
        except Exception as exc:  # noqa: BLE001
            logger.exception("扫描空文件夹失败")
            QMessageBox.critical(self, self._get_text("error"),
                                 f"{self._get_text('cleanup_scan_failed')}{exc}")
            return

        if preview.removed_count == 0:
            QMessageBox.information(
                self, self._get_text("cleanup_empty_dirs"),
                f"{self._get_text('cleanup_none')}\n\n{target}")
            return

        # ---- 2) 展示前 N 条 + 询问是否删除 ----
        sample_limit = 15
        listed = "\n".join(os.path.relpath(p, preview.root)
                           for p in preview.removed[:sample_limit])
        more = "" if preview.removed_count <= sample_limit else \
            f"\n… {self._get_text('cleanup_more')} {preview.removed_count - sample_limit}"

        reply = QMessageBox.question(
            self,
            self._get_text("cleanup_confirm_title"),
            f"{self._get_text('cleanup_found').format(n=preview.removed_count)}\n\n"
            f"{self._get_text('cleanup_target_is')}\n{preview.root}\n"
            f"{self._get_text('cleanup_root_kept')}\n\n"
            f"{listed}{more}\n\n{self._get_text('cleanup_confirm_body')}",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,          # 默认选"否"，防止误触
        )
        if reply != QMessageBox.StandardButton.Yes:
            self._add_log(f"清理空文件夹：已取消（预览到 {preview.removed_count} 个）")
            return

        # ---- 3) 执行 ----
        try:
            result = dir_cleanup.remove_empty_dirs(target, dry_run=False)
        except Exception as exc:  # noqa: BLE001
            logger.exception("清理空文件夹失败")
            QMessageBox.critical(self, self._get_text("error"),
                                 f"{self._get_text('cleanup_failed')}{exc}")
            return

        self._add_log(f"🧹 清理空文件夹：删除 {result.removed_count} 个（{result.root}）")
        lines = [self._get_text("cleanup_done").format(count=result.removed_count)]
        if result.failed:
            lines.append("")
            lines.append(self._get_text("cleanup_partial_failed").format(
                count=len(result.failed)))
            for path, reason in result.failed[:5]:
                lines.append(f"  {os.path.basename(path)}: {reason}")
        QMessageBox.information(self, self._get_text("cleanup_empty_dirs"),
                                "\n".join(lines))

    def closeEvent(self, event):  # noqa: N802 - Qt 命名约定
        """
        关闭窗口：先让窗口“立刻消失”，再在事件循环里做收尾。

        历史现象（打包版尤其明显）：点右上角 × 后窗口卡住、变成"未响应"。
        原因不是某一个操作慢，而是**在 closeEvent 里同步做了 I/O**：

            * ``_save_config()``  → 5 次配置写盘（每次都原子写 + fsync）
            * ``preview_manager.close_large_preview()`` → 停止 QtMultimedia 播放器、
              内核解码器释放（第一次用时还要等 DirectShow / MediaFoundation 初始化）

        这些全在 GUI 线程上，只要其中有一步等 1 秒，Windows 就会把窗口标成
        "未响应" —— 用户看到的就是卡死。现在的做法：

            1. 关窗时立刻 ``hide()``（用户马上看到窗口没了，不再以为卡死）
            2. 用 ``QTimer.singleShot(0, ...)`` 把收尾推到下一轮事件循环
            3. 收尾完成后 ``QApplication.quit()`` 正常退出
            4. 若 8 秒内仍未退出（驱动级卡死等极端情况），
               ``os._exit(0)`` 兜底 —— 宁可少存一次窗口尺寸，也不能留个死窗口

        任务进行中仍然先询问用户，避免在文件搬运中途被杀进程。
        """
        if not getattr(self, "_shutdown_started", False):
            if self.controller.is_busy():
                reply = QMessageBox.question(
                    self,
                    self._get_text("warning"),
                    "有任务正在处理文件，此时退出可能中断文件复制/移动，导致文件不完整。\n\n"
                    "是否等待任务完成后再退出？",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.Yes,
                )
                if reply == QMessageBox.StandardButton.Yes:
                    event.ignore()
                    try:
                        self.statusBar().showMessage("任务进行中，完成后自动退出…")
                    except Exception:  # noqa: BLE001
                        pass
                    self._wait_then_close()
                    return
                logger.warning("用户选择在任务进行中退出：不再等待批次结束（可能留下半个文件）")

            self._shutdown_started = True
            # ① 让窗口立刻消失：用户看到的是"关了"，而不是一个白屏未响应窗口
            self.hide()
            # ② 收尾放到下一轮事件循环，绝不阻塞 paint / close 的返回
            QTimer.singleShot(0, self._finish_shutdown)
            # ③ 事件交给 Qt 正常处理，而不是 ignore。
            #
            # 曾经写成 event.ignore()，后果是：任何会反复发 close 事件的场景
            # （QApplication.closeAllWindows、任务栏右键关闭、安装程序的
            # WM_CLOSE、甚至部分窗口管理器的双击图标）都会变成
            # “窗口没了但进程永久驻留”—— 用户眼里就是“关不掉”。
            # 这里 accept 之后 Qt 会正常关闭窗口；真正的退出由 _finish_shutdown
            # 里的 QApplication.quit() 负责，两者不矛盾：窗口已 hide，
            # 且 lastWindowClosed 不会因为 hide 而提前触发。
            event.accept()
            return

        super().closeEvent(event)

    def _finish_shutdown(self):
        """
        真正做退出前的清理。**每一项都必须有超时意识**：
        这里已经不在 closeEvent 里，但仍在 GUI 线程，慢操作会让进程迟迟不退。
        """
        import time

        started = time.monotonic()
        logger.info("开始退出收尾")

        # 更新场景：先把“退出后拉起安装程序”的守护进程安排好，
        # 再走配置保存 / 预览释放 —— 这样即使后面某步慢，安装程序也会按时出现。
        pending_installer = getattr(self, "_pending_installer_path", "")
        if pending_installer:
            self._pending_installer_path = ""
            self._launch_installer_after_exit(pending_installer)

        steps = (
            ("保存配置", self._shutdown_save_config),
            ("关闭预览", self._shutdown_close_preview),
            ("停止后台线程", self._shutdown_stop_workers),
        )
        for name, action in steps:
            begin = time.monotonic()
            try:
                action()
            except Exception:  # noqa: BLE001 - 收尾失败也一定要能退出
                logger.exception("退出收尾步骤失败: %s", name)
            logger.info("退出收尾「%s」耗时 %.0f ms", name, (time.monotonic() - begin) * 1000)

        logger.info("退出收尾完成，总耗时 %.0f ms", (time.monotonic() - started) * 1000)
        QApplication.quit()

        # 兜底：quit() 之后事件循环若因驱动/线程卡住没有真正退出，
        # 8 秒后强制结束进程。走到这里时配置与预览都已处理完，不会丢数据。
        watchdog = QTimer(self)
        watchdog.setSingleShot(True)
        watchdog.timeout.connect(self._force_exit)
        watchdog.start(8000)
        self._shutdown_watchdog = watchdog

    def _shutdown_save_config(self):
        """退出时保存界面状态（写盘次数已收敛：只写必要项）。"""
        self._save_config(silent=True)

    def _shutdown_close_preview(self):
        """
        关闭预览并**释放多媒体资源**。

        只关大图窗口是不够的：小预览/中等预览的 QMediaPlayer 仍持有解码器与
        音频设备，进程退出时 Qt 会等它们析构，表现为"关不掉"。这里显式释放。
        """
        manager = getattr(self, "preview_manager", None)
        if manager is None:
            return
        try:
            manager.close_large_preview()
        except Exception:  # noqa: BLE001
            logger.debug("关闭大图预览失败", exc_info=True)
        release = getattr(manager, "shutdown", None)
        if callable(release):
            release()

    def _shutdown_stop_workers(self):
        """等后台任务短暂收尾（不无限等：daemon 线程会随进程结束）。"""
        controller = getattr(self, "controller", None)
        if controller is not None and controller.is_busy():
            controller.wait_for_worker(timeout=2.0)

    def _force_exit(self):
        """极端兜底：事件循环没有按期退出时强杀自己（确保用户不会看到一个死窗口）。"""
        logger.error("退出超时（8 秒），强制结束进程")
        # 如果用户点的是“更新”，安装程序必须被拉起来，否则用户会有“更新后程序没了”的恐慌
        pending_installer = getattr(self, "_pending_installer_path", "")
        if pending_installer:
            self._pending_installer_path = ""
            self._launch_installer_after_exit(pending_installer)
        for stream in (sys.stdout, sys.stderr):
            try:
                if stream is not None:
                    stream.flush()
            except Exception:  # noqa: BLE001 - 打包为无控制台程序时 stream 可能是 None
                pass
        os._exit(0)

    def _wait_then_close(self):
        """轮询等待后台任务结束，结束后自动关闭窗口。"""
        if self.controller.is_busy():
            QTimer.singleShot(500, self._wait_then_close)
            return
        self.close()

    def _edit_extractors_config(self):
        """编辑提取器配置 - 使用独立配置编辑器"""
        from ui.config_editor import ConfigEditorDialog
        dialog = ConfigEditorDialog(self, self.config_manager,base_dir=self.base_dir)
        dialog.exec()

    def _view_analysis_report(self):
        """查看分析报告（优先生成的最新报告，其次当前 organizer，最后依赖文件）"""
        if self.latest_report_path and os.path.exists(self.latest_report_path):
            try:
                with open(self.latest_report_path, 'r', encoding='utf-8') as f:
                    report_content = f.read()
                self._show_report_dialog(self._get_text("view_report"), report_content)
                return
            except Exception as e:  # noqa: BLE001
                logger.error("读取报告文件失败: %s", e)

        organizer = self.controller.get_current_organizer()
        if organizer:
            logger.info("organizer 统计 - 成功: %s, 失败: %s",
                        organizer.processed_count, organizer.failed_count)
            analysis_report = organizer.generate_analysis_report(self._current_operation())
            self._show_report_dialog(self._get_text("view_report"), analysis_report)
            return

        # 没有 organizer 时，尝试用输出目录里的依赖文件重建一份
        detail_file_name = self.config_manager.get("General", "detail_file") or "date_files.json"
        output_dir = self.output_dir_input.text().strip()
        if not output_dir:
            QMessageBox.information(self, self._get_text("info"),
                                    "请先设置输出目录并执行分析操作")
            return

        detail_file_path = os.path.join(output_dir, detail_file_name)
        if not os.path.exists(detail_file_path):
            QMessageBox.information(self, self._get_text("info"),
                                    "请先执行分析操作或选择依赖文件")
            return

        try:
            from core.organizer import MediaOrganizer

            # MediaOrganizer 会在 __init__ 中自动加载输出目录里的记录文件
            temp_organizer = MediaOrganizer(
                source_dir="",
                output_dir=output_dir,
                config_manager=self.config_manager,
            )
            logger.info("使用临时 organizer（从依赖文件加载），记录: 成功 %s / 失败 %s",
                        temp_organizer.processed_count, temp_organizer.failed_count)
            analysis_report = temp_organizer.generate_analysis_report(self._current_operation())
            self._show_report_dialog(self._get_text("view_report"), analysis_report)
        except Exception as e:  # noqa: BLE001
            logger.exception("加载依赖文件失败")
            QMessageBox.critical(
                self, self._get_text("error"),
                f"加载依赖文件失败: {e}",
            )

    def _show_user_guide(self):
        """用户指南"""
        self._show_text_dialog(self._get_text("user_guide"),
                               USER_GUIDE_TEXT.get(self.language, USER_GUIDE_TEXT.get("zh", "")))

    def _about_text(self) -> str:
        """
        关于文本。

        版本号与更新说明全部来自:**仓库根的 ``version.json``**（打包时为 ``sys._MEIPASS/version.json``）——
        代码里不再写死任何版本。

        ``ABOUT_TEXT`` 里曾经写死过 ``版本：2.1.0``，早就和真实版本对不上了；
        现在用 ``{version}`` / ``{notes}`` / ``{published_at}`` 占位，统一填进去。
        """
        from infra import updater

        raw = ABOUT_TEXT.get(self.language, ABOUT_TEXT.get("zh", ""))
        notes = updater.APP_RELEASE_NOTES or "-"
        return (str(raw)
                .replace("{version}", APP_VERSION)
                .replace("{notes}", notes)
                .replace("{published_at}", updater.APP_PUBLISHED_AT or "-"))

    def _show_about(self):
        """
        关于对话框：展示程序信息，并**自动检查版本**。

        发现新版本时：
          * ``auto_install_update = true`` → 直接下载并静默安装（Inno Setup 覆盖安装）；
          * 否则（默认）→ 用默认浏览器打开发布页。
        底部始终提供「一键更新 / 打开发布页 / 重新检查」，由用户自己决定。
        """
        from infra import updater

        self._close_about_dialog()

        dialog = QDialog(self)
        dialog.setWindowTitle(self._get_text("about"))
        dialog.resize(780, 640)

        layout = QVBoxLayout(dialog)
        browser = QTextBrowser()
        browser.setPlainText(self._about_text())
        layout.addWidget(browser)

        status = QLabel(self._get_text("update_status_checking").format(
            version=updater.APP_VERSION))
        status.setWordWrap(True)
        layout.addWidget(status)

        install_btn = QPushButton(self._get_text("update_install_now"))
        install_btn.setEnabled(False)
        install_btn.clicked.connect(self._install_update_from_last)

        page_btn = QPushButton(self._get_text("update_open_page"))
        page_btn.setEnabled(False)
        page_btn.clicked.connect(self._open_update_page_from_last)

        recheck_btn = QPushButton(self._get_text("update_recheck"))
        recheck_btn.clicked.connect(lambda: self._start_update_check(origin="about"))

        close_btn = QPushButton(self._get_text("close"))
        close_btn.clicked.connect(dialog.close)

        button_row = QHBoxLayout()
        button_row.addWidget(install_btn)
        button_row.addWidget(page_btn)
        button_row.addStretch(1)
        button_row.addWidget(recheck_btn)
        button_row.addWidget(close_btn)
        layout.addLayout(button_row)

        self._about_dialog = dialog
        self._about_status = status
        self._about_install_btn = install_btn
        self._about_page_btn = page_btn
        self._last_update_info = None

        dialog.finished.connect(self._on_about_closed)
        dialog.show()

        # 弹窗后立刻开始检查（后台线程，不阻塞界面）
        self._start_update_check(origin="about")

    def _on_about_closed(self, *_args):
        """关于窗口关闭 → 清掉引用，避免下一次检查去更新一个已销毁的控件。"""
        self._about_dialog = None
        self._about_status = None
        self._about_install_btn = None
        self._about_page_btn = None

    def _close_about_dialog(self):
        """重复点击「关于」时先关掉上一个窗口（避免堆出好几个）。"""
        dialog = getattr(self, "_about_dialog", None)
        if dialog is None:
            return
        try:
            dialog.close()
        except RuntimeError:  # 已被 Qt 销毁
            pass
        self._on_about_closed()

    def _set_about_status(self, text: str) -> None:
        """更新关于窗口底部的状态行（窗口已关闭时静默忽略）。"""
        label = getattr(self, "_about_status", None)
        if label is None:
            return
        try:
            label.setText(text)
        except RuntimeError:
            self._about_status = None

    def _set_about_buttons_enabled(self, enabled: bool) -> None:
        """有新版本时才允许点「一键更新 / 打开发布页」。"""
        for name in ("_about_install_btn", "_about_page_btn"):
            button = getattr(self, name, None)
            if button is None:
                continue
            try:
                button.setEnabled(enabled)
            except RuntimeError:
                setattr(self, name, None)

    def _install_update_from_last(self) -> None:
        """关于窗口的「一键更新」按钮。"""
        info = getattr(self, "_last_update_info", None)
        if info is not None:
            self._install_update(info, confirm=True)

    def _open_update_page_from_last(self) -> None:
        """关于窗口的「打开发布页」按钮。"""
        info = getattr(self, "_last_update_info", None)
        if info is not None:
            self._open_update_page(info)

    def _show_text_dialog(self, title: str, text: str):
        """纯文本对话框（用于使用说明 / 关于）"""
        dialog = QDialog(self)
        dialog.setWindowTitle(title)
        dialog.resize(800, 600)

        layout = QVBoxLayout(dialog)
        text_browser = QTextBrowser()
        text_browser.setPlainText(text)
        layout.addWidget(text_browser)

        close_btn = QPushButton(self._get_text("close"))
        close_btn.clicked.connect(dialog.close)
        layout.addWidget(close_btn)

        dialog.exec()
    
    def _show_report_dialog(self, title: str, content: str):
        """报告对话框：支持复制到剪贴板、另存为文件"""
        report_window = QDialog(self)
        report_window.setWindowTitle(title)
        report_window.resize(900, 700)

        layout = QVBoxLayout(report_window)

        text_browser = QTextBrowser()
        text_browser.setPlainText(content)
        # 等宽字体：Windows 用 Consolas，Linux 用 DejaVu Sans Mono，
        # 两者都没有时用 Qt 的通用等宽族（旧代码写死 Consolas，Linux 上会退化成比例字体）
        monospace = QFont("Consolas")
        if not monospace.exactMatch():
            monospace = QFont("DejaVu Sans Mono")
            if not monospace.exactMatch():
                monospace = QFont()
                monospace.setStyleHint(QFont.StyleHint.Monospace)
        monospace.setPointSize(10)
        text_browser.setFont(monospace)
        layout.addWidget(text_browser)

        btn_layout = QHBoxLayout()

        copy_btn = QPushButton("📋 复制")

        def copy_to_clipboard():
            QApplication.clipboard().setText(content)
            copy_btn.setText("✅ 已复制")
            QTimer.singleShot(2000, lambda: copy_btn.setText("📋 复制"))

        copy_btn.clicked.connect(copy_to_clipboard)

        save_btn = QPushButton("💾 另存为...")

        def save_as():
            file_path, _ = QFileDialog.getSaveFileName(
                report_window,
                "保存报告",
                f"分析报告_{datetime.now().strftime('%Y%m%d_%H%M%S')}.txt",
                "Text files (*.txt);;All files (*.*)",
            )
            if not file_path:
                return
            try:
                safe_io.atomic_write_text(file_path, content, encoding="utf-8")
                QMessageBox.information(report_window, self._get_text("success"),
                                        f"报告已保存到:\n{file_path}")
            except Exception as e:  # noqa: BLE001
                logger.exception("保存报告失败")
                QMessageBox.critical(report_window, self._get_text("error"), f"保存失败: {e}")

        save_btn.clicked.connect(save_as)
        
        close_btn = QPushButton(self._get_text("close"))
        close_btn.clicked.connect(report_window.close)
        
        btn_layout.addWidget(copy_btn)
        btn_layout.addWidget(save_btn)
        btn_layout.addStretch()
        btn_layout.addWidget(close_btn)
        layout.addLayout(btn_layout)
        
        report_window.exec()
    
    # ------------------------------------------------------------------ #
    # 查找重复文件（dedup.py 三级流水线：大小分组 → 模糊哈希 → 全量哈希）
    #
    # 设计约束：
    # * 扫描必须在后台线程里跑（几十万文件的 stat + 哈希能把界面冻住几分钟）；
    # * Qt 控件只能在主线程操作，所以后台线程只发信号，主线程槽函数再更新界面；
    # * 本版本**不提供**"一键删除重复"的 UI（风险太高），只出报告 + 提示如何
    #   处理；真正批量处理走 BusinessService.resolve_duplicates（默认 dry_run）。
    # ------------------------------------------------------------------ #
    def _ensure_dedup_bridge(self):
        """
        创建（并缓存）"查找重复文件"的后台线程桥。

        这里刻意**不复用** controller 的 ``work_finished`` 信号：那个信号已经被
        "分析完成"占用（``_on_work_finished`` 会弹"操作成功完成"并尝试生成分析
        报告）。桥接对象用局部 import 创建，避免改动模块顶部的 Qt 导入。
        """
        bridge = getattr(self, "_dedup_bridge", None)
        if bridge is not None:
            return bridge

        from PySide6.QtCore import QObject, Signal

        class _DedupBridge(QObject):
            """后台线程 → 主线程的信号桥（跨线程 AutoConnection 会自动排队）。"""

            finished = Signal(object)
            failed = Signal(str)
            progress = Signal(int, int, str)

        bridge = _DedupBridge(self)
        bridge.finished.connect(self._on_dedup_finished)
        bridge.failed.connect(self._on_dedup_failed)
        bridge.progress.connect(self._update_progress)
        self._dedup_bridge = bridge
        return bridge

    def _find_duplicates(self):
        """
        视图 → 查找重复文件。

        用源目录输入框里的路径调用 ``BusinessService.find_duplicates``，
        在后台线程里执行，完成后用 ``_show_report_dialog`` 显示报告。
        """
        source_dir = self.source_dir_input.text().strip()
        if not source_dir:
            QMessageBox.information(
                self, self._get_text("info"),
                "请先选择要扫描的源目录\nPlease choose a source directory first",
            )
            return
        if not os.path.isdir(source_dir):
            QMessageBox.warning(
                self, self._get_text("warning"),
                f"源目录不存在或不是文件夹：\n{source_dir}",
            )
            return
        if self.controller.is_busy():
            QMessageBox.information(
                self, self._get_text("info"),
                "已有任务正在运行，请等待完成后再查找重复文件\n"
                "Another task is running, please wait",
            )
            return

        bridge = self._ensure_dedup_bridge()
        self._update_ui_state(False)
        try:
            self.progress_bar.setValue(0)
        except Exception:  # noqa: BLE001 - 进度条缺失不该阻断任务
            logger.debug("重置进度条失败", exc_info=True)
        self.progress_label.setText("正在查找重复文件...")
        if not self.controller._start_worker(self._find_duplicates_worker,
                                             (source_dir, bridge)):
            self._update_ui_state(True)
            return
        self._add_log(f"🔍 开始查找重复文件: {source_dir}")

    def _find_duplicates_worker(self, source_dir: str, bridge):
        """后台线程：查找重复文件（不得触碰任何 Qt 控件，只能发信号）。"""
        try:
            summary = self.business_service.find_duplicates(
                source_dir,
                progress_callback=lambda current, total, message: bridge.progress.emit(
                    int(current), int(total), str(message)
                ),
            )
        except Exception as exc:  # noqa: BLE001 - 后台线程异常必须回传主线程
            logger.exception("查找重复文件失败")
            bridge.failed.emit(str(exc))
            return
        bridge.finished.emit(summary)

    @Slot(object)
    def _on_dedup_finished(self, summary=None):
        """查找重复文件完成：恢复界面 + 用现成的报告对话框展示结果与后续建议。"""
        self._update_ui_state(True)
        try:
            self.progress_bar.setValue(100)
        except Exception:  # noqa: BLE001
            logger.debug("更新进度条失败", exc_info=True)
        self.progress_label.setText(self._get_text("complete"))

        if not isinstance(summary, dict):
            summary = {}
        report_text = str(summary.get("report_text") or "（没有生成报告 / no report）")
        self._add_log(
            "✅ 重复文件查找完成: "
            f"{summary.get('total_groups', 0)} 组 / "
            f"{summary.get('total_duplicate_files', 0)} 个文件"
        )

        hint = "\n".join([
            "",
            "=" * 60,
            "下一步 / Next Steps:",
            "  1. 本功能只查找并报告，不会自动删除或移动任何文件。",
            "     This feature only reports; it never deletes or moves files.",
            "  2. 每组第一个文件（“保留 / Keep”）是建议保留项，请勿删除。",
            "  3. 建议先点「另存为」把本报告存成 txt，再按路径到文件管理器中人工核对、清理。",
            "  4. 需要批量处理时可通过 BusinessService.resolve_duplicates() 执行",
            "     （默认 dry_run=True 只预览，确认无误后再传 False）。",
            "  5. 重要目录请先备份：删除不可撤销。",
            "=" * 60,
        ])
        self._show_report_dialog("🔍 重复文件报告 / Duplicate File Report",
                                 report_text + "\n" + hint)

    @Slot(str)
    def _on_dedup_failed(self, message: str):
        """查找重复文件失败：恢复界面并提示错误。"""
        self._update_ui_state(True)
        self.progress_label.setText(self._get_text("error"))
        logger.error("查找重复文件失败: %s", message)
        QMessageBox.critical(self, self._get_text("error"),
                             f"查找重复文件失败：\n{message}")

    def _view_pattern_analysis_report(self):
        """
        查看正则表达式匹配模式报告
        ✅ 分析 patterns.json 中的模式重复、冲突和使用情况
        """
        try:
            # 获取所有模式
            patterns = self.config_manager.get_patterns()
            
            if not patterns:
                QMessageBox.information(
                    self,
                    "提示",
                    "当前没有配置任何文件名匹配模式\n\n请在魔术工具中添加模式"
                )
                return
            
            # 生成报告内容
            report_lines = [
                "=" * 70,
                "🔍 正则表达式模式分析报告 / Pattern Analysis Report",
                "=" * 70,
                f"模式总数 / Total Patterns: {len(patterns)}",
                f"启用模式 / Enabled: {sum(1 for p in patterns if p.get('enabled', True))}",
                f"禁用模式 / Disabled: {sum(1 for p in patterns if not p.get('enabled', True))}",
                "-" * 70,
                ""
            ]
            
            # ✅ 1. 检测重复的正则表达式
            report_lines.append("【1】重复正则表达式检测 / Duplicate Patterns Detection")
            report_lines.append("-" * 70)
            
            regex_map = {}  # {regex: [pattern_names]}
            for pattern in patterns:
                regex = pattern.get('pattern', '')
                name = pattern.get('name', 'Unknown')
                if regex not in regex_map:
                    regex_map[regex] = []
                regex_map[regex].append(name)
            
            duplicates_found = False
            for regex, names in regex_map.items():
                if len(names) > 1:
                    duplicates_found = True
                    report_lines.append("⚠️ 重复的正则表达式:")
                    report_lines.append(f"   正则: {regex}")
                    report_lines.append(f"   被以下模式使用: {', '.join(names)}")
                    report_lines.append("   建议: 合并为单一模式或删除冗余模式")
                    report_lines.append("")
            
            if not duplicates_found:
                report_lines.append("✅ 未发现重复的正则表达式")
                report_lines.append("")
            
            # ✅ 2. 检测潜在的冲突（相同捕获组结构）
            report_lines.append("【2】潜在冲突检测 / Potential Conflicts Detection")
            report_lines.append("-" * 70)
            
            # 按捕获组数量分组
            group_count_map = {}  # {group_count: [patterns]}
            for pattern in patterns:
                if not pattern.get('enabled', True):
                    continue
                regex = pattern.get('pattern', '')
                name = pattern.get('name', 'Unknown')
                group_mapping = pattern.get('group_mapping', {})
                group_count = len(group_mapping)
                
                if group_count not in group_count_map:
                    group_count_map[group_count] = []
                group_count_map[group_count].append((name, regex, group_mapping))
            
            conflicts_found = False
            for count, pattern_list in group_count_map.items():
                if len(pattern_list) > 3:  # 超过3个模式有相同的捕获组数量，可能冲突
                    conflicts_found = True
                    report_lines.append(f"⚠️ 有 {len(pattern_list)} 个模式具有 {count} 个捕获组:")
                    for name, regex, mapping in pattern_list[:5]:  # 只显示前5个
                        report_lines.append(f"   - {name}: {regex[:60]}...")
                    report_lines.append("   建议: 检查这些模式是否会匹配相同的文件名")
                    report_lines.append("")
            
            if not conflicts_found:
                report_lines.append("✅ 未发现明显的模式冲突")
                report_lines.append("")
            
            # ✅ 3. 模式使用情况统计（如果有实际匹配数据）
            report_lines.append("【3】模式使用情况 / Pattern Usage Statistics")
            report_lines.append("-" * 70)
            
            # 尝试从 organizer 获取实际匹配统计
            organizer = self.controller.get_current_organizer()
            
            if organizer and hasattr(organizer, 'pattern_match_stats') and organizer.pattern_match_stats:
                stats = organizer.pattern_match_stats
                total_matches = sum(stats.values())
                
                report_lines.append(f"总匹配次数 / Total Matches: {total_matches}")
                report_lines.append("")
                
                # 按匹配次数降序排列
                sorted_patterns = sorted(stats.items(), key=lambda x: x[1], reverse=True)
                
                for pattern_name, count in sorted_patterns:
                    percentage = (count / total_matches * 100) if total_matches > 0 else 0
                    report_lines.append(f"  【{pattern_name}】")
                    report_lines.append(f"    匹配次数: {count} ({percentage:.1f}%)")
                    
                    # 显示对应的正则表达式
                    for p in patterns:
                        if p.get('name') == pattern_name:
                            regex = p.get('pattern', '')
                            report_lines.append(f"    正则: {regex}")
                            break
                    
                    report_lines.append("")
            else:
                report_lines.append("ℹ️ 暂无实际匹配数据")
                report_lines.append("   提示: 请先执行文件分析以收集模式使用统计")
                report_lines.append("")
            
            # ✅ 4. 优化建议
            report_lines.append("【4】优化建议 / Optimization Suggestions")
            report_lines.append("-" * 70)
            
            suggestions = []
            
            # 检查是否有禁用的模式
            disabled_patterns = [p for p in patterns if not p.get('enabled', True)]
            if disabled_patterns:
                suggestions.append(f"• 有 {len(disabled_patterns)} 个禁用的模式，可以考虑删除以保持配置整洁")
            
            # 检查是否有过于通用的模式
            for pattern in patterns:
                regex = pattern.get('pattern', '')
                name = pattern.get('name', '')
                if '\\d{10}' in regex or '\\d{13}' in regex or '\\d{16}' in regex:
                    if '.*?' in regex or '(.*)' in regex:
                        suggestions.append(f"• 模式 '{name}' 使用了通配符 + 时间戳，可能会匹配过多文件，建议增加前缀限制")
            
            # 权重机制已废弃：日期由单文件时间点聚类判定，无需再提示调权重
            
            if suggestions:
                for suggestion in suggestions:
                    report_lines.append(suggestion)
            else:
                report_lines.append("✅ 当前配置良好，暂无优化建议")
            
            report_lines.append("")
            report_lines.append("=" * 70)
            report_lines.append("💡 使用说明:")
            report_lines.append("  - 在魔术工具中可以测试单个模式的匹配效果")
            report_lines.append("  - 定期运行此报告以发现配置问题")
            report_lines.append("  - 根据实际匹配统计调整模式优先级")
            report_lines.append("=" * 70)
            
            report_content = "\n".join(report_lines)
            
            # 显示报告
            self._show_report_dialog("🔍 正则表达式模式分析报告", report_content)
            
        except Exception as e:
            import traceback
            logger.error(f"生成模式分析报告失败: {e}")
            QMessageBox.critical(
                self,
                "错误",
                f"生成模式分析报告失败: {str(e)}\n\n{traceback.format_exc()}"
            )
    
    def _show_log_dialog(self):
        """显示日志对话框（可刷新、清空、导出为文件、打开日志文件）"""
        log_dialog = QDialog(self)
        log_dialog.setWindowTitle(self._get_text("logs"))
        log_dialog.resize(800, 600)

        layout = QVBoxLayout(log_dialog)
        log_count_label = QLabel("共 0 条日志")
        layout.addWidget(log_count_label)

        log_text = QTextBrowser()
        layout.addWidget(log_text)

        def refresh_logs():
            log_count_label.setText(f"共 {len(self.log_messages)} 条日志")
            if self.log_messages:
                log_text.setPlainText("\n".join(self.log_messages))
                scrollbar = log_text.verticalScrollBar()
                scrollbar.setValue(scrollbar.maximum())
            else:
                log_text.setPlainText(
                    "暂无日志记录\n\n"
                    "建议查看磁盘上的日志文件（见下方「打开日志文件」）。"
                )

        def clear_logs():
            self.log_messages.clear()
            log_text.setPlainText("日志已清空")
            log_count_label.setText("共 0 条日志")

        def export_logs():
            default_name = f"log_{datetime.now().strftime('%Y%m%d_%H%M%S')}.txt"
            target, _ = QFileDialog.getSaveFileName(
                log_dialog, "导出日志", default_name, "Text files (*.txt)"
            )
            if not target:
                return
            try:
                safe_io.atomic_write_text(target, "\n".join(self.log_messages), encoding="utf-8")
                QMessageBox.information(log_dialog, self._get_text("info"),
                                        f"日志已导出：\n{target}")
            except Exception as e:  # noqa: BLE001
                logger.exception("导出日志失败")
                QMessageBox.critical(log_dialog, self._get_text("error"), f"导出失败：{e}")

        def open_log_file():
            # 真正的运行日志（含未捕获异常堆栈）由 log_setup 写入文件
            from infra import log_setup
            log_file = log_setup.get_log_file()
            if not log_file or not os.path.exists(str(log_file)):
                QMessageBox.information(log_dialog, self._get_text("info"),
                                        "尚未产生日志文件。")
                return
            ok, error = platform_utils.open_path(str(log_file))
            if not ok:
                QMessageBox.critical(log_dialog, self._get_text("error"),
                                     f"{self._get_text('cannot_open_file')}{error}")

        btn_layout = QHBoxLayout()
        refresh_btn = QPushButton(self._get_text("refresh"))
        clear_btn = QPushButton(self._get_text("clear"))
        export_btn = QPushButton(self._get_text("export"))
        open_file_btn = QPushButton(self._get_text("open_log_file"))
        close_btn = QPushButton(self._get_text("close"))

        refresh_btn.clicked.connect(refresh_logs)
        clear_btn.clicked.connect(clear_logs)
        export_btn.clicked.connect(export_logs)
        open_file_btn.clicked.connect(open_log_file)
        close_btn.clicked.connect(log_dialog.close)

        btn_layout.addWidget(refresh_btn)
        btn_layout.addWidget(clear_btn)
        btn_layout.addWidget(export_btn)
        btn_layout.addWidget(open_file_btn)
        btn_layout.addStretch()
        btn_layout.addWidget(close_btn)
        layout.addLayout(btn_layout)

        refresh_logs()
        log_dialog.exec()


def main(argv: Optional[List[str]] = None) -> int:
    """
    程序入口。

    职责（都在这里，不要在 import 期做）：
    1. 初始化日志（文件 + stderr），让打包后的 GUI 也有可查的错误记录
    2. 安装全局异常钩子，未捕获异常会写日志并弹窗，而不是静默退出
    3. 设置应用元信息（影响 QStandardPaths、任务栏名称等）
    4. Windows 多进程支持必须在创建 QApplication 之前调用
    """
    # ✅ Windows 打包后启用 multiprocessing 支持
    if sys.platform == "win32":
        import multiprocessing

        multiprocessing.freeze_support()

    log_file = setup_logging()
    install_excepthook(show_dialog=True)
    logger.info("启动 %s %s（平台=%s）", updater_module.APP_NAME, APP_VERSION,
                platform_utils.platform_name())

    app = QApplication(argv if argv is not None else sys.argv)
    app.setApplicationName(updater_module.APP_NAME)
    app.setApplicationDisplayName(updater_module.APP_NAME)
    app.setOrganizationName(updater_module.APP_NAME)
    app.setApplicationVersion(APP_VERSION)

    # 窗口 / 任务栏图标（打包后 exe 自带图标，但窗口图标仍需显式设置）
    icon_path = platform_utils.resource_path(os.path.join("assets", "icon.ico"))
    if not os.path.exists(str(icon_path)):
        icon_path = platform_utils.resource_path(os.path.join("assets", "icon.png"))
    if os.path.exists(str(icon_path)):
        app.setWindowIcon(QIcon(str(icon_path)))
    else:
        logger.debug("未找到图标文件: %s", icon_path)

    try:
        window = EnhancedMediaOrganizerGUI()
        window.show()
        return app.exec()
    except Exception:  # noqa: BLE001 - 启动期异常必须留下可读的日志
        logger.exception("程序启动失败")
        QMessageBox.critical(None, "启动失败",
                             f"程序启动失败，详细信息见日志：\n{log_file}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
