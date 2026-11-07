"""
界面文案与多语言
================

**翻译的权威来源是外部 JSON 文件**：``i18n/<语言代码>.json``::

    {
      "_meta": {"name": "显示名（出现在语言菜单里）", "locale": "zh_CN"},
      "strings": {"app_title": "PicSense", ...}
    }

本模块在导入时把 ``i18n/`` 下所有 JSON 合并进 :data:`LANGUAGE_MAP`：

1. 文件里的键会**覆盖/新增**内置默认值 —— 改文案不需要动代码；
2. 新增一种语言只需放一个 ``i18n/xx.json``（``"_meta".name`` 会出现在「语言」菜单里），
   缺失的键自动回落到中文，不会出现空白；
3. JSON 缺失/损坏时退回下面的内置默认值，程序照样能用。

下面这份内置字典是**简体中文与英文的出厂默认值**（同时作为兜底）。
改完文案后可运行 ``python tools/export_i18n.py`` 重新导出 JSON。

Qt 自带对话框（文件选择、消息框标准按钮等）的本地化由 Qt 自己的 `.qm` 机制负责，
见 :func:`install_qt_translations` —— 这也是绝大多数 Qt 程序的做法。
"""

# --------------------------------------------------------------------------- #
# 外部翻译文件（i18n/*.json）
# --------------------------------------------------------------------------- #
I18N_DIR_NAME = "i18n"
FALLBACK_LANGUAGE = "zh"

#: 语言代码 → 出厂显示名（外部 JSON 的 "_meta".name 可覆盖）
CODE_DISPLAY_NAMES = {"zh": "中文", "en": "English"}

#: 外部 JSON 提供的语言元信息
_LANGUAGE_META = {}


def _app_dirs():
    """可能包含 i18n/ 的目录（Python 解包目录 + 源码目录 + exe 目录）。"""
    import os
    import sys

    candidates = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(meipass)
    candidates.append(os.path.dirname(os.path.abspath(__file__)))
    if getattr(sys, "frozen", False):
        candidates.append(os.path.dirname(sys.executable))
    seen = set()
    ordered = []
    for item in candidates:
        if item and item not in seen:
            seen.add(item)
            ordered.append(item)
    return ordered


def load_external_translations():
    """
    读取所有 ``i18n/*.json``。

    返回:
        ({语言代码: {键: 文案}}, {语言代码: {"name": 显示名, "locale": 区域代码}})
    """
    import json
    import os

    strings = {}
    metas = {}
    for base in _app_dirs():
        folder = os.path.join(base, I18N_DIR_NAME)
        if not os.path.isdir(folder):
            continue
        for name in sorted(os.listdir(folder)):
            if not name.lower().endswith(".json"):
                continue
            code = os.path.splitext(name)[0]
            try:
                with open(os.path.join(folder, name), "r", encoding="utf-8-sig") as handle:
                    data = json.load(handle)
            except Exception:
                # 单个翻译文件坏了不能影响程序启动
                continue
            if not isinstance(data, dict):
                continue
            payload = data.get("strings")
            if isinstance(payload, dict):
                strings.setdefault(code, {}).update(
                    {str(k): str(v) for k, v in payload.items()}
                )
            meta = data.get("_meta")
            if isinstance(meta, dict):
                metas.setdefault(code, {}).update(meta)
    return strings, metas


def available_languages():
    """
    返回 ``{语言代码: 显示名}``，用于构建「语言」菜单。

    始终包含中文与英文（即使外部 JSON 缺失）。
    """
    names = {}
    for code in LANGUAGE_MAP:
        names[code] = CODE_DISPLAY_NAMES.get(code, code)
    for code, meta in _LANGUAGE_META.items():
        display = meta.get("name")
        if display:
            names[code] = display
    return names


def language_locale(code: str) -> str:
    """返回 Qt 区域代码（如 ``zh_CN``），用于加载 Qt 自带翻译。"""
    meta = _LANGUAGE_META.get(code) or {}
    return str(meta.get("locale") or {"zh": "zh_CN", "en": "en_US"}.get(code, code))


def install_qt_translations(app, code: str):
    """
    加载 Qt 自带的 `.qm` 翻译，让文件对话框、消息框标准按钮等也跟着切换语言。

    返回:
        已安装的 QTranslator 列表（调用方需保持引用，否则会被回收）
    """
    import logging
    import os
    import sys

    logger = logging.getLogger(__name__)
    installed = []
    try:
        from PySide6.QtCore import QLibraryInfo, QLocale, QTranslator
    except Exception:  # noqa: BLE001
        return installed

    locale_name = language_locale(code)
    search_dirs = []
    try:
        qt_path = QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)
        if qt_path:
            search_dirs.append(qt_path)
    except Exception:  # noqa: BLE001
        pass
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        search_dirs.append(os.path.join(meipass, "PySide6", "translations"))
    search_dirs.append(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                   "PySide6", "translations"))

    for directory in search_dirs:
        for name in (f"qtbase_{locale_name}", f"qt_{locale_name}"):
            translator = QTranslator(app)
            if translator.load(name, directory):
                app.installTranslator(translator)
                installed.append(translator)
                logger.info("已加载 Qt 翻译: %s (%s)", name, directory)
                return installed
    logger.debug("未找到 Qt 翻译文件（locale=%s），标准对话框将跟随系统语言", locale_name)
    try:
        QLocale.setDefault(QLocale(locale_name))
    except Exception:  # noqa: BLE001
        pass
    return installed


def _merge_external_translations():
    """把 i18n/*.json 合并进 LANGUAGE_MAP（就地扩展，模块级对象保持不变）。"""
    strings, metas = load_external_translations()
    for code, mapping in strings.items():
        base = dict(LANGUAGE_MAP.get(code) or LANGUAGE_MAP.get(FALLBACK_LANGUAGE) or {})
        base.update(mapping)
        LANGUAGE_MAP[code] = base
    _LANGUAGE_META.update(metas)


# 出厂默认值（外部 JSON 会覆盖/扩展它）
LANGUAGE_MAP = {
    "zh": {
        "app_title": "PicSense",
        "browse": "浏览...",
        "source_dir": "源目录:",
        "output_dir": "输出目录:",
        "analyze": "分析媒体文件",
        "execute": "执行文件操作",
        "ready": "就绪",
        "file_operation": "文件操作",
        "operation_type": "操作类型:",
        "existing_files": "同名文件:",
        "failed_images": "文件列表",
        "failed_list": "文件列表",
        "select_error_file": "选择错误文件列表",
        "select_dependency": "选择依赖文件",
        "image_preview": "图片预览",
        "date_adjustment": "日期调整",
        "year": "年:",
        "month": "月:",
        "day": "日:",
        "hour": "时:",
        "minute": "分:",
        "second": "秒:",
        "update_date": "更新日期",
        "rename": "重命名",
        "save": "保存",
        "logs": "日志",
        "save_config": "保存配置",
        "magic_tools":"魔术工具",
        "view_report": "查看分析报告",

        "exit": "退出",
        "config": "配置",
        "edit_extractors": "编辑识别器配置",
        "language": "语言",
        "help": "帮助",
        "user_guide": "使用说明",
        "about": "关于",
        "info": "信息",
        "warning": "警告",
        "error": "错误",
        "confirm": "确认",
        "ok": "确定",
        "cancel": "取消",
        "load_config": "加载配置",
        "copy": "复制",
        "move": "移动",
        "link": "链接",
        "skip": "跳过",
        "overwrite": "覆盖",
        "rename_action": "重命名",
        "select_image": "请选择一张图片",
        "theme": "主题",
        "light_theme": "亮色模式",
        "dark_theme": "暗色模式",
        "json_files": "JSON文件",
        "all_files": "所有文件",
        "complete": "完成",
        "failed": "失败",
        "encoding_not_supported": "无法读取错误文件，编码格式不支持",
        "large_preview": "大图预览",
        "select_image_first": "请先选择一个图片文件",
        "file_not_exist": "文件不存在",
        "cannot_load_preview": "无法加载图片预览",
        "language_saved": "语言设置已保存，界面已刷新",
        "file_not_found": "文件不存在 / File not found",
        "enter_new_name": "请输入新文件名: / Please enter new filename:",
        "file_exists": "文件已存在: / File exists:",
        "note": "注意",
        "folder_structure_note": "目录结构: 年/月/日",
        "folder_structure_desc": "目录结构说明: 文件将按年/月/日格式分类到相应文件夹中",
        "scan_all_files": "扫描所有文件（忽略格式）",
        "date_extractors": "日期提取器配置",
        "extractors_desc": "管理日期提取器的启用状态和权重。启用的提取器将参与日期提取过程，权重高的提取器结果会被优先考虑。",
        "extractor_name": "提取器名称",
        "extractor_class_name": "配置里的类名",
        "enabled": "启用",
        "general_settings": "通用设置",
        "supported_formats": "支持的文件格式:",
        "progress_interval": "进度显示间隔:",
        "use_modtime_fallback": "使用文件修改时间作为备选",
        "classification_level": "分类级别:",
        "classification_year": "年",
        "classification_month": "年月",
        "classification_day": "年月日",
        "gui_settings": "界面设置",
        "window_size": "窗口大小:",
        "preview_size": "预览图片大小:",
        "max_years_past": "最大允许过去年数:",
        "max_years_future": "最大允许未来年数:",
        "enable_selected": "启用选中项",
        "disable_selected": "禁用选中项",
        "select_item_first": "请先选择一项",
        "config_saved_successfully": "配置保存成功",
        "save_config_error": "保存配置时出错",
        "filesystem_extractor": "文件系统提取器",
        "exif_extractor": "EXIF提取器",
        "exiftool_extractor": "ExifTool提取器",
        "filename_extractor": "文件名提取器",
        "heif_extractor": "HEIF提取器",
        # ---- 提取器显示名（配置编辑器列表里用；键名见 EXTRACTOR_NAME_KEYS）----
        "extractor_name_EXIFDateExtractor": "EXIF 拍摄时间",
        "extractor_name_HEIFDateExtractor": "HEIF / HEIC 拍摄时间",
        "extractor_name_RAWDateExtractor": "RAW 相机元数据",
        "extractor_name_MP4DateExtractor": "MP4 / MOV 容器时间",
        "extractor_name_VideoDateExtractor": "其他视频容器时间",
        "extractor_name_ExifToolDateExtractor": "兜底元数据（hachoir）",
        "extractor_name_FileNameDateExtractor": "文件名规则",
        "extractor_name_FileSystemDateExtractor": "文件系统时间",
        # ---- 提取器说明（列表项的 tooltip）----
        "extractor_desc_EXIFDateExtractor": "读取 JPEG/PNG/TIFF/WEBP/AVIF 的 EXIF 拍摄时间（Pillow）。相机写入的时间，最可信。",
        "extractor_desc_HEIFDateExtractor": "读取 iPhone 等设备 HEIC/HEIF 里的 EXIF 拍摄时间（需要 pillow-heif）。",
        "extractor_desc_RAWDateExtractor": "读取 CR2/NEF/ARW/DNG 等 RAW 文件内嵌的 TIFF/IFD 拍摄时间（内置解析，不依赖 Pillow）。",
        "extractor_desc_MP4DateExtractor": "读取 MP4/MOV/M4V/3GP 的 moov/mvhd 容器创建时间（内置 ISO BMFF 解析）。",
        "extractor_desc_VideoDateExtractor": "读取 MKV/WebM/AVI/WMV 等其余容器的时间标签（内置 EBML/RIFF/ASF 解析）。",
        "extractor_desc_ExifToolDateExtractor": "兜底提取器：前几个都没结果时，用 hachoir 再试一次（不调用外部 exiftool.exe）。",
        "extractor_desc_FileNameDateExtractor": "从文件名里识别日期（如 IMG_20250315_120000、2024-07-01_080000），规则在 patterns.json 中维护。",
        "extractor_desc_FileSystemDateExtractor": "使用文件的修改时间。**默认关闭**：它任何时候都能给出结果，会让真正的失败被掩盖。",
        "theme_light": "亮色主题",
        "theme_dark": "暗色主题",
        "custom_theme_colors": "自定义主题颜色",
        "video_preview": "视频预览",
        "file_preview": "文件预览",
        "view": "视图",
        "show_log": "显示日志",
        "check_update": "检查更新",
        "instruction": "使用说明",
        "view_analysis_report": "查看分析报告",
        "view_regex_health": "查看正则表达式健康度",
        "quit": "退出",
        "chinese": "中文",
        "english": "English",
        "tip": "提示",
        "magic_tools_opened": "魔术工具窗口已打开，请勿重复点击！",
        "magic_tools_load_failed": "无法加载魔术工具模块",
        "magic_tools_run_error": "魔术工具运行出错",
        "file_exists_title": "文件已存在",
        "confirm_edit_exif": "确认修改 EXIF",
        "metadata_write_limit": "元数据写入限制",
        "success": "成功",
        "unsupported_format": "不支持的格式",
        "missing_dependency": "缺少依赖",
        "change_compliant_filename": "修改合规的文件名",
        "change_exif": "修改exif",
        "exif_updated": "EXIF 拍摄日期已更新为：",
        "metadata_not_supported": "无法修改文件元数据：",
        "record_date_anyway": "是否仍然记录该日期信息（仅用于本次会话）？",
        "date_recorded_not_written": "日期已记录（未写入文件）",
        "filename_cannot_empty": "文件名不能为空",
        "cover_confirm": "已存在，是否覆盖？",
        "rename_success": "文件已成功重命名为：",
        "rename_failed": "重命名失败：",
        "exif_write_failed": "EXIF 写入失败：",
        "date_invalid": "日期无效：",
        "random_chars_note": "将生成8位随机字符附加到文件名",
        "no_organizer_skip": "没有活动的 organizer，跳过 JSON 同步",
        "detail_file_path_invalid": "详细记录文件路径无效：",
        "detail_file_saved": "详细记录文件已保存：",
        "save_detail_file_failed": "保存详细记录文件失败：",
        "file_not_in_success_json": "文件不在成功 JSON 中，无需同步",
        "config_editor": "配置编辑器",
        "extractor_config_tab": "提取器配置",
        "pattern_tab": "文件名模式",
        "system_config_tab": "系统配置",
        "extractors_desc_full": "配置各个日期提取器的启用状态。\n日期由所有启用提取器给出的候选时间聚类判定（取最早的一簇），不再使用权重。\n名称已按界面语言显示，鼠标悬停可看到配置里的类名与说明。修改后请点击“保存配置”生效。",
        "patterns_desc": "文件名日期提取的正则表达式模式列表。\n这些模式存储在 FileNameDateExtractor 的配置中。\n请使用'魔术工具'进行模式的添加、删除和编辑。",
        "open_magic_tools": "打开魔术工具",
        "max_year_limit": "最大年份限制:",
        "enable_extraction_log": "启用提取日志:",
        "extraction_log_desc": "提示：记录每个文件的所有提取器结果和最终选择，用于调试和分析。\n日志文件较大，建议仅在需要时启用。\n• 用途：分析日期提取失败原因、调试验证规则\n• 注意：会产生大量日志数据，日常使用建议关闭",
        "multiprocess_desc": "提示：多进程可提升大批量文件处理速度，但会增加内存占用。\n建议文件数 > 1000 时启用。Python 版本需 ≥ 3.8。\n• 优势：充分利用多核CPU，大幅缩短处理时间\n• 注意：会消耗更多内存，小批量文件不建议开启",
        "supported_formats_label": "支持格式 (逗号分隔):",
        "progress_interval_label": "进度更新间隔:",
        "future_date_buffer_label": "未来日期缓冲天数:",
        "future_date_buffer_note": "提示：默认0=不允许未来日期。设置缓冲天数以应对设备时间不同步（如监控系统）。未来日期本质上不合理，此配置仅用于容错。\n• 场景：相机/监控设备时间设置错误\n• 建议：一般设置为0，特殊情况根据需要调整",
        "use_modtime_fallback_label": "使用文件修改时间作为后备:",
        "scan_all_files_label": "扫描所有文件:",
        "enable_multiprocess_label": "启用多进程处理:",
        "use_analysis_cache_label": "使用分析缓存(下次复用本次结果):",
        "use_format_dispatcher_label": "按字节头识别格式并分派提取器:",
        "generate_report_label": "生成分析报告:",
        "multiprocess_num_label": "多进程数量:",
        "multiprocess_batch_size_label": "每批处理文件数:",
        "auto_detect_suffix": " (0=自动)",
        "gui_theme_label": "GUI 主题:",
        "delete": "删除",
        "use_empty_config": "将使用空配置",
        
        # ✅ Tooltip 提示文本
        "tooltip_source_dir": "源目录：包含待整理文件的文件夹路径",
        "tooltip_output_dir": "输出目录：整理后的文件将保存到此文件夹",
        "tooltip_operation_type": "操作类型：复制（保留原文件）、移动（剪切）、链接（创建快捷方式）",
        "tooltip_exist_action": "同名文件处理：跳过（不处理）、覆盖（替换）、重命名（自动改名）",
        "tooltip_classification_level": "分类级别：按年、年月、或年月日创建文件夹结构",
        "tooltip_supported_formats": "支持的文件格式：逗号分隔的扩展名列表，如 .jpg,.png,.mp4",
        "tooltip_progress_interval": "进度更新间隔：每处理多少个文件更新一次进度显示",
        "tooltip_future_date_buffer": "未来日期缓冲：允许的最大未来天数，用于处理设备时间不同步",
        "tooltip_use_modtime_fallback": "使用修改时间备选：当无法提取日期时，使用文件系统修改时间",
        "tooltip_scan_all_files": "扫描所有文件：忽略格式限制，扫描所有文件（速度较慢）",
        "tooltip_enable_multiprocess": "启用多进程：使用多核 CPU 并行处理，提升大批量文件处理速度",
        "tooltip_use_analysis_cache": "开启时，未变化的文件会直接复用上次识别结果（省时间）；关闭时每次都全量重新识别（保证用的是最新结果）",
        "tooltip_use_format_dispatcher": "开启时先读文件头判断真实格式，只交给能处理它的提取器（更快、更准）；关闭时退回旧行为：所有提取器都试一遍",
        "tooltip_generate_report": "开启时分析完成后生成报告文件；关闭则不生成（不影响整理本身）",
        "tooltip_multiprocess_num": "多进程数量：同时运行的进程数，0=自动检测 CPU 核心数",
        "tooltip_multiprocess_batch_size": "每批处理文件数：每个进程一次性处理的文件数量",
        "tooltip_max_year_limit": "最大年份限制：文件名中年份的上限，超过此年份的将被忽略",
        "tooltip_enable_extraction_log": "开启后，每次分析会在 logs/ 下生成 extraction_时间.txt，记录每个文件采用了哪个日期、由哪个提取器/规则给出、候选之间是否冲突。用于事后核对识别结果，日常使用可关闭。",
        "tooltip_gui_theme": "界面主题：选择亮色或暗色主题",
        "tooltip_window_size": "窗口大小：主窗口的宽度和高度（像素）",
        "tooltip_preview_size": "预览图片大小：预览区域显示的图片最大尺寸（像素）",
        "tooltip_extractor_enabled": "启用/禁用此提取器：禁用的提取器不会参与日期提取",
        "tooltip_extractor_config": "提取器配置：JSON 格式的个性化配置，点击编辑按钮修改",
        "tooltip_pattern_regex": "正则表达式：用于匹配文件名的模式，支持捕获组提取日期",
        "tooltip_pattern_priority": "优先级：数值越高，越先尝试匹配。建议常用模式设置高优先级",
        "tooltip_pattern_example": "示例：展示此模式能匹配的文件名样例",
        "tooltip_correct_mtime": "矫正修改时间：将文件的修改时间（mtime）设置为提取的日期，便于资源管理器排序和查看",
        "tooltip_log_mode": "日志模式：精简模式快速但不记录MD5，详细模式会计算MD5并写入数据库（建议配合多进程使用）\n• 精简模式：适合日常使用，速度快\n• 详细模式：支持去重、统计分析，但性能开销大",
        
        # ✅ 移动失败文件功能
        "move_failed_files": "移动失败文件",
        "failed_folder_label": "失败文件文件夹:",
        "select_failed_folder": "选择失败文件文件夹...",
        "move_failed_on_save": "保存时移动失败文件到指定文件夹",
        "tooltip_failed_folder": "失败文件文件夹：分析完成后，自动将 unparsed_files.json 中的文件移动到此文件夹",
        "overwrite_confirm": "是否覆盖? / Overwrite?",
        "select_file_first": "请先选择一个文件",
        "date_valid": "日期格式正确，可以保存",
        "metadata_unsupported_format": "当前文件格式 ({ext}) 不支持元数据编辑。\n\n支持的图片格式：JPG, JPEG, TIFF, TIF\n支持的视频格式：MP4, MOV, AVI, MKV, WMV, FLV, WebM",
        "exif_unsupported_format": "当前文件格式 {ext} 不支持 EXIF 编辑\n\n仅支持: {formats}",
        "confirm_exif_title": "确认修改 EXIF",
        "confirm_exif_body": "将以下日期写入 EXIF 拍摄时间：",
        "confirm_video_title": "确认修改视频元数据",
        "confirm_video_body": "将以下日期写入视频元数据（不支持的格式只更新文件时间）：",
        "file_label": "文件：",
        "video_metadata_updated": "视频信息已更新",
        "video_metadata_limited": "✅ 文件修改时间已更新\n\n📅 {when}\n\n⚠️ 当前格式 ({ext}) 的元数据修改需要 ffmpeg / ExifTool 等外部工具。\n\n建议使用：\n1. ExifTool（推荐）\n2. FFmpeg\n3. MKVToolNix（针对 MKV）",
        "video_metadata_failed": "视频元数据写入失败：",
        "mutagen_missing": "需要安装 mutagen 库才能编辑 MP4 元数据。\n请运行: pip install mutagen",
        "partial_success": "部分成功",
        "cannot_open_file": "无法打开文件：",
        "close": "关闭",
        "file_list": "文件列表",
        "file_properties": "文件属性",
        "file_name": "文件名：",
        "file_size": "大小：",
        "full_path": "完整路径：",
        "modified_time": "修改时间：",
        "accessed_time": "访问时间：",
        "created_time": "创建时间：",
        "apply": "应用",
        "reveal_in_folder": "在文件夹中显示",
        "creation_not_supported": "当前系统（Linux/POSIX）不允许修改文件创建时间，该项为只读。",
        "name_invalid": "文件名不能为空。",
        "name_sanitized": "文件名包含非法字符，已自动替换，请确认后再次点击“应用”。",
        "time_update_failed": "读取文件时间失败：",
        "properties_saved": "文件属性已更新。",
        "rename_and_time": "改名 / 修改时间",
        "write_metadata": "写入元数据与时间",
        # 「视图」菜单里的两个分析开关
        "use_analysis_cache_action": "使用分析缓存",
        "enable_extraction_log_action": "生成分析日志",
        "disabled_short": "已关闭",
        # 检查更新
        "checking_update": "正在检查更新…",
        "update_available": "发现新版本",
        "update_open_download_hint": "是否现在用浏览器打开下载页面？（也可以在「关于」里直接点「一键更新」）",
        "version_label": "当前版本",
        "update_checking": "正在检查新版本…",
        "update_status_checking": "正在检查更新…（当前版本 {version}）",
        "update_status_uptodate": "已是最新版本（{version}）",
        "update_status_available": "发现新版本 {remote}（当前 {current}）",
        "update_status_failed": "检查更新失败：{error}",
        "update_status_unconfigured": "尚未配置更新地址：请在 config.json 里填 update_url（版本清单地址）",
        "update_status_installing": "正在下载安装包，完成后会自动安装…",
        "update_open_page": "打开发布页",
        "update_install_now": "一键更新（自动下载安装）",
        "update_recheck": "重新检查",
        "update_downloading": "正在下载安装包…",
        "update_downloading_progress": "正在下载安装包… {percent}%",
        "update_install_confirm": "将下载 {version} 的安装包并自动关闭本程序，然后打开安装向导。\n安装向导里请自己确认安装位置与选项。\n\n现在开始吗？",
        "update_install_launched": "安装包已下载到：\n{path}\n\n点击“确定”后本程序将关闭，请稍候约 1~2 秒，安装向导会自动弹出。\n若长时间未弹出，可手动打开上面的安装包完成安装。",
        "update_install_launch_failed": "无法启动安装程序：",
        "update_install_unavailable": "只有打包后的 Windows 版本支持一键更新，请改用「打开发布页」。",
        "update_install_download_failed": "更新包下载或校验失败：",
        # 清理空文件夹
        "cleanup_empty_dirs": "🧹 清理空文件夹",
        "cleanup_empty_dirs_btn": "清理空文件夹",
        "cleanup_empty_dirs_tip": "删除目标路径（输出目录）下的空文件夹，例如 A/B/C 全空时会一起删掉；目标路径本身保留",
        "cleanup_need_target": "请先设置输出目录（目标路径），再清理空文件夹",
        "cleanup_dir_missing": "目标路径不存在或不是文件夹：",
        "cleanup_scan_failed": "扫描失败：",
        "cleanup_none": "目标路径下没有空文件夹，无需清理。",
        "cleanup_confirm_title": "确认清理空文件夹",
        "cleanup_found": "在目标路径下找到 {n} 个空文件夹：",
        "cleanup_more": "还有",
        "cleanup_target_is": "目标路径（本目录不会被删除）：",
        "cleanup_root_kept": "只删除它内部的空子目录。",
        "cleanup_confirm_body": "确定要删除这些空文件夹吗？\n（只删除完全没有文件的目录，不会删除任何文件）",
        "cleanup_done": "已删除 {count} 个空文件夹。",
        "cleanup_partial_failed": "有 {count} 个目录无法删除（可能被占用或无权限）：",
        "cleanup_failed": "清理失败：",
        # 配置编辑器：逐文件分析日志
        "enable_extraction_log_label": "生成逐文件分析日志:",
        # 日志对话框按钮（main_window._show_log_dialog）
        "open_log_file": "打开日志文件",
        "export": "导出",
        "refresh": "刷新",
        "clear": "清空",
    },
    "en": {
        "app_title": "Enhanced Media Organizer",
        "browse": "Browse...",
        "source_dir": "Source Directory:",
        "output_dir": "Output Directory:",
        "analyze": "Analyze Media Files",
        "execute": "Execute File Operation",
        "ready": "Ready",
        "file_operation": "File Operation",
        "operation_type": "Operation Type:",
        "existing_files": "Existing Files:",
        "failed_images": "File List",
        "failed_list": "File List",
        "select_error_file": "Select Error File List",
        "select_dependency": "Select Dependency File",
        "image_preview": "Image Preview",
        "date_adjustment": "Date Adjustment",
        "year": "Year:",
        "month": "Month:",
        "day": "Day:",
        "hour": "Hour:",
        "minute": "Minute:",
        "second": "Second:",
        "update_date": "Update Date",
        "rename": "Rename",
        "save": "Save",
        "logs": "Logs",
        "save_config": "Save Config",
        "view_report": "View Analysis Report",
        "exit": "Exit",
        "config": "Config",
        "edit_extractors": "Edit Extractor Config",
        "language": "Language",
        "help": "Help",
        "user_guide": "User Guide",
        "about": "About",
        "info": "Info",
        "warning": "Warning",
        "error": "Error",
        "confirm": "Confirm",
        "ok": "OK",
        "cancel": "Cancel",
        "load_config": "Load Config",
        "copy": "Copy",
        "move": "Move",
        "link": "Link",
        "skip": "Skip",
        "overwrite": "Overwrite",
        "rename_action": "Rename",
        "select_image": "Please select an image",
        "theme": "Theme",
        "light_theme": "Light Theme",
        "dark_theme": "Dark Theme",
        "json_files": "JSON files",
        "all_files": "All files",
        "complete": "complete",
        "failed": "failed",
        "encoding_not_supported": "Cannot read error file, encoding not supported",
        "large_preview": "Large Preview",
        "select_image_first": "Please select an image file first",
        "file_not_exist": "File does not exist",
        "cannot_load_preview": "Cannot load image preview",
        "language_saved": "Language setting saved, UI refreshed",
        "file_not_found": "File not found / 文件不存在",
        "enter_new_name": "Please enter new filename: / 请输入新文件名:",
        "file_exists": "File exists: / 文件已存在:",
        "note": "Note",
        "folder_structure_note": "Folder Structure: Year/Month/Day",
        "folder_structure_desc": "Folder Structure Description: Files will be categorized to corresponding folders in Year/Month/Day format",
        "scan_all_files": "Scan All Files (Ignore Format)",
        "date_extractors": "Date Extractors Configuration",
        "extractors_desc": "Enable or disable date extractors. Enabled extractors participate in date extraction; the final date is chosen by clustering all candidates and taking the earliest event.",
        "extractor_name": "Extractor Name",
        "extractor_class_name": "Class name in config",
        "enabled": "Enabled",
        "general_settings": "General Settings",
        "supported_formats": "Supported Formats:",
        "progress_interval": "Progress Interval:",
        "use_modtime_fallback": "Use file modification time as fallback",
        "classification_level": "Classification Level:",
        "classification_year": "Year",
        "classification_month": "Year/Month",
        "classification_day": "Year/Month/Day",
        "gui_settings": "GUI Settings",
        "window_size": "Window Size:",
        "preview_size": "Preview Image Size:",
        "max_years_past": "Max Years Past:",
        "max_years_future": "Max Years Future:",
        "enable_selected": "Enable Selected",
        "disable_selected": "Disable Selected",
        "select_item_first": "Please select an item first",
        "config_saved_successfully": "Configuration saved successfully",
        "save_config_error": "Error saving configuration",
        "filesystem_extractor": "File System Extractor",
        "exif_extractor": "EXIF Extractor",
        "exiftool_extractor": "ExifTool Extractor",
        "filename_extractor": "Filename Extractor",
        "heif_extractor": "HEIF Extractor",
        # ---- Extractor display names (see EXTRACTOR_NAME_KEYS) ----
        "extractor_name_EXIFDateExtractor": "EXIF capture time",
        "extractor_name_HEIFDateExtractor": "HEIF / HEIC capture time",
        "extractor_name_RAWDateExtractor": "RAW camera metadata",
        "extractor_name_MP4DateExtractor": "MP4 / MOV container time",
        "extractor_name_VideoDateExtractor": "Other video container time",
        "extractor_name_ExifToolDateExtractor": "Fallback metadata (hachoir)",
        "extractor_name_FileNameDateExtractor": "Filename rules",
        "extractor_name_FileSystemDateExtractor": "File system time",
        # ---- Extractor descriptions (list item tooltips) ----
        "extractor_desc_EXIFDateExtractor": "Reads EXIF capture time from JPEG/PNG/TIFF/WEBP/AVIF (Pillow). Written by the camera, most trustworthy.",
        "extractor_desc_HEIFDateExtractor": "Reads EXIF capture time inside HEIC/HEIF from iPhone and similar (needs pillow-heif).",
        "extractor_desc_RAWDateExtractor": "Reads embedded TIFF/IFD capture time from CR2/NEF/ARW/DNG (built-in parser, no Pillow).",
        "extractor_desc_MP4DateExtractor": "Reads moov/mvhd container creation time from MP4/MOV/M4V/3GP (built-in ISO BMFF parser).",
        "extractor_desc_VideoDateExtractor": "Reads time tags from MKV/WebM/AVI/WMV and other containers (built-in EBML/RIFF/ASF parsers).",
        "extractor_desc_ExifToolDateExtractor": "Fallback: when the above yield nothing, try hachoir once more (does not call external exiftool.exe).",
        "extractor_desc_FileNameDateExtractor": "Parses dates out of the filename (e.g. IMG_20250315_120000, 2024-07-01_080000). Rules live in patterns.json.",
        "extractor_desc_FileSystemDateExtractor": "Uses the file modification time. **Disabled by default**: it always yields something and would mask real failures.",
        "theme_light": "Light Theme",
        "theme_dark": "Dark Theme",
        "custom_theme_colors": "Custom Theme Colors",
        "video_preview": "Video Preview",
        "file_preview": "File Preview",
        "view": "View",
        "show_log": "Show Log",
        "check_update": "Check Update",
        "instruction": "User Guide",
        "view_analysis_report": "View Analysis Report",
        "view_regex_health": "View Regex Health",
        "quit": "Quit",
        "chinese": "中文",
        "english": "English",
        "tip": "Tip",
        "magic_tools_opened": "Magic Tools window is already open, please do not click repeatedly!",
        "magic_tools_load_failed": "Cannot load magic tools module",
        "magic_tools_run_error": "Magic tools runtime error",
        "file_exists_title": "File Exists",
        "confirm_edit_exif": "Confirm Edit EXIF",
        "metadata_write_limit": "Metadata Write Limit",
        "success": "Success",
        "unsupported_format": "Unsupported Format",
        "missing_dependency": "Missing Dependency",
        "change_compliant_filename": "Change Compliant Filename",
        "change_exif": "Change EXIF",
        "exif_updated": "EXIF capture date updated to:",
        "metadata_not_supported": "Cannot modify file metadata:",
        "record_date_anyway": "Do you still want to record the date information (for this session only)?",
        "date_recorded_not_written": "Date recorded (not written to file)",
        "filename_cannot_empty": "Filename cannot be empty",
        "cover_confirm": "exists, overwrite?",
        "rename_success": "File has been successfully renamed to:",
        "rename_failed": "Rename failed:",
        "exif_write_failed": "EXIF write failed:",
        "date_invalid": "Invalid date:",
        "random_chars_note": "Will generate 8 random characters appended to filename",
        "no_organizer_skip": "No active organizer, skipping JSON sync",
        "detail_file_path_invalid": "Detail file path invalid:",
        "detail_file_saved": "Detail file saved:",
        "save_detail_file_failed": "Failed to save detail file:",
        "file_not_in_success_json": "File not in success JSON, no need to sync",
        "config_editor": "Config Editor",
        "extractor_config_tab": "Extractor Config",
        "pattern_tab": "Filename Patterns",
        "system_config_tab": "System Config",
        "extractors_desc_full": "Enable or disable date extractors.\nThe final date is chosen by clustering all candidates and taking the earliest event (no weights).\nNames are shown in the current UI language; hover to see the raw class name and a description. Click 'Save Config' to apply changes.",
        "patterns_desc": "Regular expression patterns for filename date extraction.\nThese patterns are stored in FileNameDateExtractor config.\nUse 'Magic Tools' to add, delete, and edit patterns.",
        "open_magic_tools": "Open Magic Tools",
        "max_year_limit": "Max Year Limit:",
        "enable_extraction_log": "Enable Extraction Log:",
        "extraction_log_desc": "Tip: Records all extractor results and final selection for each file, used for debugging and analysis.\nLog files can be large, enable only when needed.\n• Purpose: Analyze date extraction failures, debug and verify rules\n• Note: Generates large log data, recommended to disable for daily use",
        "multiprocess_desc": "Tip: Multiprocessing can improve batch file processing speed, but increases memory usage.\nRecommended for > 1000 files. Python version >= 3.8 required.\n• Advantage: Fully utilizes multi-core CPU, significantly reduces processing time\n• Note: Consumes more memory, not recommended for small batches",
        "supported_formats_label": "Supported Formats (comma-separated):",
        "progress_interval_label": "Progress Update Interval:",
        "future_date_buffer_label": "Future Date Buffer Days:",
        "future_date_buffer_note": "Tip: Default 0 means no future dates allowed. Set buffer days to handle device time desynchronization (e.g., surveillance systems). Future dates are inherently unreasonable, this config is for fault tolerance only.\n• Scenario: Camera/surveillance device time settings are incorrect\n• Recommendation: Generally set to 0, adjust as needed for special cases",
        "use_modtime_fallback_label": "Use File Modification Time as Fallback:",
        "scan_all_files_label": "Scan All Files:",
        "enable_multiprocess_label": "Enable Multiprocessing:",
        "use_analysis_cache_label": "Use Analysis Cache (reuse results next run):",
        "use_format_dispatcher_label": "Detect format by byte header and dispatch extractors:",
        "generate_report_label": "Generate analysis report:",
        "multiprocess_num_label": "Multiprocess Count:",
        "multiprocess_batch_size_label": "Batch Size:",
        "auto_detect_suffix": " (0=Auto)",
        "gui_theme_label": "GUI Theme:",
        "delete": "Delete",
        "use_empty_config": "Will use empty config",
        
        # ✅ Tooltip 提示文本
        "tooltip_source_dir": "Source Directory: Path to the folder containing files to organize",
        "tooltip_output_dir": "Output Directory: Organized files will be saved to this folder",
        "tooltip_operation_type": "Operation Type: Copy (keep original), Move (cut), Link (create shortcut)",
        "tooltip_exist_action": "Existing Files: Skip (ignore), Overwrite (replace), Rename (auto-rename)",
        "tooltip_classification_level": "Classification Level: Create folder structure by year, year-month, or year-month-day",
        "tooltip_supported_formats": "Supported Formats: Comma-separated file extensions, e.g., .jpg,.png,.mp4",
        "tooltip_progress_interval": "Progress Interval: Update progress display after processing N files",
        "tooltip_future_date_buffer": "Future Date Buffer: Maximum allowed future days for handling device time desync",
        "tooltip_use_modtime_fallback": "Use Modification Time Fallback: Use filesystem modification time when date extraction fails",
        "tooltip_scan_all_files": "Scan All Files: Ignore format restrictions and scan all files (slower)",
        "tooltip_enable_multiprocess": "Enable Multiprocessing: Use multi-core CPU for parallel processing, improves batch performance",
        "tooltip_use_analysis_cache": "On: unchanged files reuse last analysis result (saves time). Off: every file is re-analyzed (guarantees freshest result).",
        "tooltip_use_format_dispatcher": "On: read byte header to determine the real format and only run extractors that can handle it (faster, safer). Off: fall back to trying every extractor.",
        "tooltip_generate_report": "On: write an analysis report after each run. Off: no report file (processing is unaffected).",
        "tooltip_multiprocess_num": "Process Count: Number of parallel processes, 0=auto-detect CPU cores",
        "tooltip_multiprocess_batch_size": "Batch Size: Number of files each process handles at once",
        "tooltip_max_year_limit": "Max Year Limit: Upper limit for year in filenames, years beyond this will be ignored",
        "tooltip_enable_extraction_log": "When enabled, every analysis writes logs/extraction_<time>.txt listing the chosen date, which extractor/rule produced it, and whether candidates conflicted. Useful for auditing results; can be off for daily use.",
        "tooltip_gui_theme": "GUI Theme: Choose light or dark theme",
        "tooltip_window_size": "Window Size: Main window width and height in pixels",
        "tooltip_preview_size": "Preview Size: Maximum image size in preview area in pixels",
        "tooltip_extractor_enabled": "Enable/Disable Extractor: Disabled extractors won't participate in date extraction",
        "tooltip_extractor_config": "Extractor Config: JSON format personalized config, click edit button to modify",
        "tooltip_pattern_regex": "Regular Expression: Pattern to match filenames, supports capture groups for date extraction",
        "tooltip_pattern_priority": "Priority: Higher value tries to match first. Set high priority for common patterns",
        "tooltip_pattern_example": "Example: Shows filename samples that this pattern can match",
        "tooltip_correct_mtime": "Correct Modification Time: Set file's modification time (mtime) to extracted date for better file explorer sorting and viewing",
        "tooltip_log_mode": "Log Mode: Simple mode is fast but doesn't calculate MD5, detailed mode calculates MD5 and writes to database (recommended with multiprocessing)\n• Simple Mode: Suitable for daily use, fast speed\n• Detailed Mode: Supports deduplication and statistical analysis, but has high performance overhead",
        
        # ✅ Move Failed Files Feature
        "move_failed_files": "Move Failed Files",
        "failed_folder_label": "Failed Files Folder:",
        "select_failed_folder": "Select Failed Files Folder...",
        "move_failed_on_save": "Move failed files to specified folder on save",
        "tooltip_failed_folder": "Failed Files Folder: After analysis, automatically move files from unparsed_files.json to this folder",
        "overwrite_confirm": "Overwrite? / 是否覆盖?",
        "select_file_first": "Please select a file first",
        "date_valid": "Date is valid and can be saved",
        "metadata_unsupported_format": "Metadata editing is not supported for {ext}.\n\nSupported images: JPG, JPEG, TIFF, TIF\nSupported videos: MP4, MOV, AVI, MKV, WMV, FLV, WebM",
        "exif_unsupported_format": "EXIF editing is not supported for {ext}\n\nSupported: {formats}",
        "confirm_exif_title": "Confirm EXIF update",
        "confirm_exif_body": "Write the following date to EXIF DateTimeOriginal:",
        "confirm_video_title": "Confirm video metadata update",
        "confirm_video_body": "Write the following date to video metadata (unsupported formats only get the file timestamp updated):",
        "file_label": "File: ",
        "video_metadata_updated": "Video metadata updated",
        "video_metadata_limited": "✅ File timestamp updated\n\n📅 {when}\n\n⚠️ Editing metadata for {ext} needs an external tool (ffmpeg / ExifTool).\n\nSuggested tools:\n1. ExifTool (recommended)\n2. FFmpeg\n3. MKVToolNix (for MKV)",
        "video_metadata_failed": "Failed to write video metadata: ",
        "mutagen_missing": "The mutagen library is required to edit MP4 metadata.\nRun: pip install mutagen",
        "partial_success": "Partially completed",
        "cannot_open_file": "Cannot open file: ",
        "close": "Close",
        "file_list": "File list",
        "magic_tools": "Magic Tools",
        "file_properties": "File Properties",
        "file_name": "File name:",
        "file_size": "Size:",
        "full_path": "Full path:",
        "modified_time": "Modified:",
        "accessed_time": "Accessed:",
        "created_time": "Created:",
        "apply": "Apply",
        "reveal_in_folder": "Show in folder",
        "creation_not_supported": "This platform (Linux/POSIX) does not allow changing the file creation time; the field is read-only.",
        "name_invalid": "File name cannot be empty.",
        "name_sanitized": "The file name contained illegal characters and was auto-corrected. Please review and press Apply again.",
        "time_update_failed": "Failed to read file times: ",
        "properties_saved": "File properties updated.",
        "rename_and_time": "Rename / Change time",
        "write_metadata": "Write metadata & times",
        # View-menu analysis switches
        "use_analysis_cache_action": "Use analysis cache",
        "enable_extraction_log_action": "Write analysis log",
        "disabled_short": "disabled",
        # Check for updates
        "checking_update": "Checking for updates...",
        "update_available": "New version available",
        "update_open_download_hint": "Open the download page in your browser? (or use \"Update now\" in About)",
        "version_label": "Current version",
        "update_checking": "Checking for a new version...",
        "update_status_checking": "Checking for updates... (current {version})",
        "update_status_uptodate": "You are up to date ({version})",
        "update_status_available": "New version {remote} available (current {current})",
        "update_status_failed": "Update check failed: {error}",
        "update_status_unconfigured": "update_url is not configured (set it in config.json)",
        "update_status_installing": "Downloading the installer, it will be installed automatically...",
        "update_open_page": "Open download page",
        "update_install_now": "Update now (download & install)",
        "update_recheck": "Check again",
        "update_downloading": "Downloading installer...",
        "update_downloading_progress": "Downloading installer... {percent}%",
        "update_install_confirm": "Download {version} and close this app, then open the setup wizard?\nYou stay in control of the install options.\n\nContinue?",
        "update_install_launched": "The installer has been downloaded to:\n{path}\n\nAfter you click OK, this app will close and the setup wizard will pop up automatically in about 1-2 seconds.\nIf it does not appear, you can open the installer above manually.",
        "update_install_launch_failed": "Cannot start the installer: ",
        "update_install_unavailable": "One-click update is only available in the packaged Windows build. Please use \"Open download page\".",
        "update_install_download_failed": "Update package download/verification failed: ",
        # Clean up empty folders
        "cleanup_empty_dirs": "🧹 Clean Empty Folders",
        "cleanup_empty_dirs_btn": "Clean empty folders",
        "cleanup_empty_dirs_tip": "Delete empty folders under the target path (output dir); e.g. A/B/C all empty are removed together. The target path itself is kept",
        "cleanup_need_target": "Please set an output directory (target path) before cleaning",
        "cleanup_dir_missing": "Target path does not exist or is not a folder: ",
        "cleanup_scan_failed": "Scan failed: ",
        "cleanup_none": "No empty folders found under the target path.",
        "cleanup_confirm_title": "Confirm cleanup",
        "cleanup_found": "Found {n} empty folder(s) under the target path:",
        "cleanup_more": "and",
        "cleanup_target_is": "Target path (this folder will NOT be deleted):",
        "cleanup_root_kept": "Only empty subfolders inside it will be removed.",
        "cleanup_confirm_body": "Delete these empty folders?\n(Only folders with no files at all; no files will be deleted)",
        "cleanup_done": "Deleted {count} empty folder(s).",
        "cleanup_partial_failed": "{count} folder(s) could not be deleted (in use or no permission):",
        "cleanup_failed": "Cleanup failed: ",
        # Config editor: per-file extraction log
        "enable_extraction_log_label": "Write per-file extraction log:",
        # Log dialog buttons (main_window._show_log_dialog)
        "open_log_file": "Open Log File",
        "export": "Export",
        "refresh": "Refresh",
        "clear": "Clear",
    }
}

# --------------------------------------------------------------------------- #
# 提取器的显示名与说明
#
# 为什么需要这层映射
# ------------------
# 配置里的 ``date_extractors[].name`` 存的是**类名**（``EXIFDateExtractor``），
# 这是写进 config.json 的稳定标识符，**绝不能翻译** —— 一旦本地化，
# ``extractors.factory.EXTRACTOR_CLASSES`` 就查不到类，程序会变成
# "没有可用的提取器 → 所有文件都识别不出日期"。
#
# 所以：配置里永远存类名，界面上显示翻译后的名字。
# 键名统一为 ``extractor_name_<类名>`` / ``extractor_desc_<类名>``，
# 新增提取器时只需在 LANGUAGE_MAP 的 zh/en 里各补两条，无需改代码。
# --------------------------------------------------------------------------- #
EXTRACTOR_NAME_PREFIX = "extractor_name_"
EXTRACTOR_DESC_PREFIX = "extractor_desc_"


def _lookup(key: str, language: str) -> str:
    """按 当前语言 → 中文 → 空串 的顺序取文案。"""
    table = LANGUAGE_MAP.get(language) or {}
    value = table.get(key)
    if value:
        return value
    return (LANGUAGE_MAP.get("zh") or {}).get(key, "")


def extractor_display_name(class_name: str, language: str = "zh") -> str:
    """
    提取器类名 → 界面显示名（按语言翻译）。

    没有对应翻译时**回落到类名本身**，保证界面不会出现空白项。
    """
    name = str(class_name or "").strip()
    if not name:
        return ""
    return _lookup(EXTRACTOR_NAME_PREFIX + name, language) or name


def extractor_description(class_name: str, language: str = "zh") -> str:
    """提取器类名 → 一句话说明（用于列表项的 tooltip）；没有翻译时返回空串。"""
    name = str(class_name or "").strip()
    if not name:
        return ""
    return _lookup(EXTRACTOR_DESC_PREFIX + name, language)


# 使用说明文本
USER_GUIDE_TEXT = {
    "zh": """
PicSense - 使用说明
=====================================

⚠️ 重要提示：创建硬链接操作必须以管理员权限运行！

1. 基本操作流程
   • 选择源目录：包含需要整理的照片和视频文件的文件夹
   • 选择输出目录：整理后的文件将按日期分类存放于此
   • 点击“分析媒体文件”按钮开始扫描和分析
   • 查看分析结果，确认无误后点击“执行操作”完成整理

2. 配置文件说明
   • config.json：系统主配置文件，存储路径、格式、提取器等设置
   • patterns.json：文件名日期匹配规则，支持自定义正则表达式
   • 可通过菜单“配置”→“编辑提取器配置”修改高级设置
   • 所有配置修改后立即生效，无需重启程序

3. 文件名日期识别规则
   程序支持以下常见时间戳格式：
   • YYYYMMDD_HHMMSS（例：20231201_143022.jpg）
   • YYYY-MM-DD-HHMMSS（例：2023-12-01-143022.mp4）
   • IMG_YYYYMMDD_HHMMSS（例：IMG_20231201_143022.png）
   • tg-YYYY-MM-DD-HHMMSS（例：tg-2023-12-01-143022.heic）
   • Unix时间戳（例：photo_1701234567890.jpg）
   • 可通过“魔术工具”创建自定义匹配规则

4. 日期提取策略
   • 多提取器协同工作：文件名、EXIF、文件修改时间等
   • 权重机制：高权重提取器结果优先采用
   • 智能验证：自动过滤无效日期（早于1970年或未来日期）
   • 后备方案：文件名无日期时使用文件修改时间

5. 失败文件处理
   • 无法识别日期的文件会列入“失败图片”列表
   • 双击失败文件可预览并手动调整日期
   • 支持批量修改日期和重命名操作
   • 可导出失败报告用于后续处理

6. 高级功能
   • 多进程处理：加速大批量文件分析（建议>1000文件时启用）
   • 提取日志：记录每个文件的详细提取过程（调试用）
   • 语言切换：支持中文/英文界面实时切换
   • 主题切换：支持浅色/深色/跟随系统主题

7. 注意事项
   • 首次使用前请检查配置文件中的路径设置
   • 大文件夹分析可能需要较长时间，请耐心等待
   • 建议先小范围测试，确认效果后再处理全部文件
   • 定期备份重要数据，防止误操作
    """,
    
    "en": """
Enhanced Media Organizer - User Guide
======================================

⚠️ Important: Creating hard links requires administrator privileges!

1. Basic Workflow
   • Select Source Directory: Folder containing photos and videos to organize
   • Select Output Directory: Organized files will be sorted by date here
   • Click "Analyze Media Files" to start scanning and analysis
   • Review results, then click "Execute" to complete organization

2. Configuration Files
   • config.json: Main system configuration (paths, formats, extractors)
   • patterns.json: Filename date matching rules with custom regex support
   • Access advanced settings via Menu → Config → Edit Extractor Config
   • All configuration changes take effect immediately without restart

3. Filename Date Recognition Rules
   The program supports these common timestamp formats:
   • YYYYMMDD_HHMMSS (e.g., 20231201_143022.jpg)
   • YYYY-MM-DD-HHMMSS (e.g., 2023-12-01-143022.mp4)
   • IMG_YYYYMMDD_HHMMSS (e.g., IMG_20231201_143022.png)
   • tg-YYYY-MM-DD-HHMMSS (e.g., tg-2023-12-01-143022.heic)
   • Unix Timestamp (e.g., photo_1701234567890.jpg)
   • Create custom matching rules via "Magic Tools"

4. Date Extraction Strategy
   • Multi-extractor collaboration: Filename, EXIF, container metadata
   • Decision: cluster all candidate dates and take the earliest event
   • Smart validation: Automatically filters placeholder dates (1904/1970) and future dates

5. Failed Files Handling
   • Files with unrecognized dates appear in "Failed Images" list
   • Double-click failed files to preview and manually adjust dates
   • Supports batch date modification and renaming operations
   • Can export failure reports for subsequent processing

6. Advanced Features
   • Multiprocessing: Accelerates large batch analysis (recommended for >1000 files)
   • Extraction Log: Records detailed extraction process per file (for debugging)
   • Language Switch: Real-time Chinese/English interface switching
   • Theme Switch: Light/Dark/System theme support

7. Important Notes
   • Check path settings in configuration file before first use
   • Large folder analysis may take time, please be patient
   • Test with small scope first before processing all files
   • Regularly backup important data to prevent accidental operations
    """
}

# 关于信息文本
ABOUT_TEXT = {
    "zh": """
PicSense
====================

版本：{version}
发布日期：{published_at}

本版说明：
{notes}

简介：
一个功能强大的照片和视频自动整理工具，能够智能识别文件日期并按年/月/日分类存储。
支持多种日期来源（文件名、EXIF、修改时间），具备完善的失败文件处理机制。

核心特性：
• 智能日期识别：支持5+种常见时间戳格式
• 多提取器协同：文件名、EXIF、修改时间等多源验证
• 批量处理能力：支持多进程加速，适合大规模文件整理
• 灵活的配置系统：JSON配置文件，实时生效无需重启
• 友好的用户界面：PySide6现代化GUI，支持中英文切换
• 完善的错误处理：失败文件预览、手动调整、报告导出

技术栈：
• 开发语言：Python 3.10+
• GUI框架：PySide6 (Qt for Python)
• 图像处理：Pillow, piexif
• 视频处理：ffmpeg-python (可选)
• 数据库：SQLite (提取日志)

作者信息：
开发者：专业定制版
项目类型：开源工具
许可证：MIT License

注意事项：
• 创建硬链接需要管理员权限
• 首次使用请检查配置文件路径设置
• 建议先小范围测试再处理全部文件
• 定期备份重要数据防止误操作

联系方式：
如有问题或建议，欢迎反馈！
    """,
    
    "en": """
Enhanced Media Organizer
========================

Version: {version}
Released: {published_at}

Release notes:
{notes}

Description:
A powerful automatic photo and video organization tool that intelligently recognizes file dates 
and sorts them by year/month/day. Supports multiple date sources (filename, EXIF, modification time) 
with comprehensive failed file handling mechanisms.

Key Features:
• Smart Date Recognition: Supports 5+ common timestamp formats
• Multi-Extractor Collaboration: Filename, EXIF, modification time verification
• Batch Processing: Multiprocessing support for large-scale file organization
• Flexible Configuration: JSON config files, real-time updates without restart
• User-Friendly Interface: Modern PySide6 GUI with Chinese/English switching
• Comprehensive Error Handling: Failed file preview, manual adjustment, report export

Technology Stack:
• Language: Python 3.10+
• GUI Framework: PySide6 (Qt for Python)
• Image Processing: Pillow, piexif
• Video Processing: ffmpeg-python (optional)
• Database: SQLite (extraction logs)

Author Information:
Developer: Professional Custom Edition
Project Type: Open Source Tool
License: MIT License

Important Notes:
• Creating hard links requires administrator privileges
• Check configuration file path settings before first use
• Test with small scope before processing all files
• Regularly backup important data to prevent accidental operations

Contact:
Feel free to provide feedback for questions or suggestions!
    """
}


# ---- 合并外部翻译（必须在所有内置字典定义之后执行）----
_merge_external_translations()
