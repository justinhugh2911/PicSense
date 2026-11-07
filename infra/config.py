"""
配置管理模块
============

* ``config.json``   —— 系统配置（路径、操作类型、提取器权重等）
* ``patterns.json`` —— 文件名日期识别模式

设计要点：
1. 路径全部使用 ``pathlib``，Windows / Linux 通用；
2. 写入走 :mod:`safe_io` 的原子写，断电/崩溃不会产生半个 JSON；
3. 读取失败会把坏文件隔离为 ``config.json.corrupt-时间戳`` 再退回默认值，
   而不是直接覆盖用户配置；
4. 只有在**文件缺失**或**用户显式修改**时才写盘，避免启动过程反复 I/O。
"""
import copy
import logging
from pathlib import Path
from typing import Any, Dict, List

from infra import safe_io
from infra.operations import (
    DEFAULT_EXIST_ACTION,
    DEFAULT_OPERATION,
    normalize_exist_action,
    normalize_operation,
)
from infra.platform_utils import app_dir as get_app_dir  # 向后兼容：外部曾直接 import get_app_dir

logger = logging.getLogger(__name__)


class ConfigManager:
    """增强版配置管理器，使用JSON格式"""

    def __init__(self, config_file: str = "config.json", patterns_file: str = "patterns.json", base_dir=None):
        """
        初始化配置管理器

        参数:
            config_file: 系统配置文件路径
            patterns_file: 模式匹配配置文件路径
            base_dir: 基础目录（可选，优先级最高）
        """
        # ✅ 优先级：传入参数 > 自动检测
        if base_dir is not None:
            self.base_dir = Path(base_dir).resolve()
        else:
            self.base_dir = get_app_dir()
        
        self.config_file = config_file
        self.patterns_file = patterns_file
        
        # ✅ 使用 Path 对象构建路径（跨平台兼容）
        self.config_file_path = self.base_dir / self.config_file
        self.patterns_file_path = self.base_dir / self.patterns_file
        
        self.config: Dict[str, Any] = {}
        self.patterns: Dict[str, Any] = {}

        # 加载配置（文件缺失时自动创建默认文件）
        self._load_configs()

    # ------------------------------------------------------------------ #
    # 加载
    # ------------------------------------------------------------------ #
    def _load_configs(self):
        """
        加载系统配置与模式配置。

        文件不存在 → 创建默认值并写盘；
        文件损坏   → 由 safe_io 隔离为 ``*.corrupt-时间戳`` 后使用默认值。
        """
        # ---- 系统配置 ----
        if not self.config_file_path.exists():
            logger.warning("配置文件不存在，创建默认配置: %s", self.config_file_path)
            self._create_default_config()
            self._safe_save_config()
        else:
            data, ok = safe_io.read_json_file(self.config_file_path, default=None)
            if ok and isinstance(data, dict):
                self.config = data
                logger.info("已加载配置文件: %s", self.config_file_path)
            else:
                logger.error("系统配置不可用，使用默认配置: %s", self.config_file_path)
                self._create_default_config()
                self._safe_save_config()

        self._ensure_extractors_exist()

        # ---- 模式配置（必须先加载，后面的内嵌规则迁移要依据它判断是否需要重建）----
        if not self.patterns_file_path.exists():
            logger.info("patterns.json 不存在，创建默认模式配置: %s", self.patterns_file_path)
            self._create_default_patterns()
            self._safe_save_patterns()
        else:
            data, ok = safe_io.read_json_file(self.patterns_file_path, default=None)
            if ok and isinstance(data, dict):
                self.patterns = data
                pattern_count = len(self.patterns.get("FileNamePatterns", []))
                logger.info("已加载 %d 个文件名模式: %s", pattern_count, self.patterns_file_path)
            else:
                logger.error("模式配置不可用，使用默认模式: %s", self.patterns_file_path)
                self._create_default_patterns()
                self._safe_save_patterns()

        # ---- 配置值归一化 + 清理历史内嵌规则（需要 patterns 已就绪）----
        self._migrate_legacy_values()

    def _migrate_legacy_values(self):
        """
        修正历史版本写入配置文件的非法值。

        旧版"保存配置"会把界面文案直接写进 ``file_operation`` / ``exist_action``
        （例如 ``"复制"``、``"Overwrite"``），导致文件操作全部失败。
        这里统一归一化为 ASCII 标识符，并在发生变更时立即落盘。
        """
        changed = False
        raw_operation = self.config.get("file_operation")
        operation = normalize_operation(raw_operation, DEFAULT_OPERATION)
        if raw_operation != operation:
            logger.warning("配置项 file_operation=%r 非法，已修正为 %r", raw_operation, operation)
            self.config["file_operation"] = operation
            changed = True

        raw_action = self.config.get("exist_action")
        action = normalize_exist_action(raw_action, DEFAULT_EXIST_ACTION)
        if raw_action != action:
            logger.warning("配置项 exist_action=%r 非法，已修正为 %r", raw_action, action)
            self.config["exist_action"] = action
            changed = True

        if self._migrate_embedded_patterns():
            changed = True

        if self._migrate_drop_weights():
            changed = True

        if changed:
            self._safe_save_config()

    def _migrate_drop_weights(self) -> bool:
        """
        移除 ``date_extractors[].weight``（1.000 起权重机制已废弃）。

        日期改由"单文件时间点聚类"判定，权重不再参与任何计算。
        留着这些数字会让用户误以为调它能改变结果，因此启动时清掉。

        返回:
            配置是否被修改（需要落盘）
        """
        extractors = self.config.get("date_extractors")
        if not isinstance(extractors, list):
            return False
        removed = 0
        for extractor in extractors:
            if isinstance(extractor, dict) and "weight" in extractor:
                extractor.pop("weight", None)
                removed += 1
        if removed:
            logger.info("已移除 %d 个提取器配置里的 weight 字段（权重机制已废弃）", removed)
        return removed > 0

    def _migrate_embedded_patterns(self) -> bool:
        """
        把 config.json 里内嵌的文件名规则迁移到 patterns.json，并删除内嵌副本。

        历史上规则被同时存放在两处（config.json 的 date_extractors[].config.patterns
        与 patterns.json），而"魔术工具"只写后者，工厂又优先读前者 ——
        用户在工具里新增的规则永远不生效。现在只保留 patterns.json 一份。

        ⚠️ 只有在 patterns.json **没有有效规则**时才用内嵌副本补建，
        绝不能反过来覆盖用户已经维护好的 patterns.json。

        返回:
            配置是否被修改（需要落盘）
        """
        extractors = self.config.get("date_extractors")
        if not isinstance(extractors, list):
            return False

        # 以磁盘上的实际内容为准判断是否需要补建
        existing_patterns: List = []
        if self.patterns_file_path.exists():
            data, ok = safe_io.read_json_file(self.patterns_file_path, default=None,
                                             quarantine_on_error=False)
            if ok and isinstance(data, dict):
                existing_patterns = data.get("FileNamePatterns") or []

        changed = False
        for extractor in extractors:
            if not isinstance(extractor, dict):
                continue
            extractor_config = extractor.get("config")
            if not isinstance(extractor_config, dict) or "patterns" not in extractor_config:
                continue

            embedded = extractor_config.pop("patterns")
            changed = True
            logger.info("已从 config.json 移除内嵌的文件名规则（%s 条），统一由 patterns.json 管理",
                        len(embedded) if isinstance(embedded, list) else 0)

            if not existing_patterns and isinstance(embedded, list) and embedded:
                self.patterns = {"FileNamePatterns": embedded}
                existing_patterns = embedded
                self._safe_save_patterns()
                logger.warning("patterns.json 中没有规则，已用 config.json 内嵌的 %d 条规则重建",
                               len(embedded))

        return changed

    def _safe_save_config(self) -> bool:
        """保存配置，失败只记录日志（启动流程不能因磁盘问题崩溃）。"""
        try:
            self.save_config()
            return True
        except Exception as exc:  # noqa: BLE001
            logger.error("保存系统配置失败: %s", exc)
            return False

    def _safe_save_patterns(self) -> bool:
        try:
            self.save_patterns()
            return True
        except Exception as exc:  # noqa: BLE001
            logger.error("保存模式配置失败: %s", exc)
            return False

    # ------------------------------------------------------------------ #
    # 便捷访问器：文件操作类型（统一走 operations 模块的规范值）
    # ------------------------------------------------------------------ #
    def get_file_operation(self) -> str:
        """读取规范化的操作类型：link / copy / move。"""
        return normalize_operation(self.config.get("file_operation"), DEFAULT_OPERATION)


    def get_exist_action(self) -> str:
        """读取规范化的同名文件处理方式：skip / overwrite / rename。"""
        return normalize_exist_action(self.config.get("exist_action"), DEFAULT_EXIST_ACTION)


    def _ensure_extractors_exist(self):
        """
        补齐缺失的提取器条目。

        默认启用状态与 ``_create_default_config`` 保持一致：
        EXIF / 视频元数据 / 文件名 / HEIF / RAW 默认启用，
        **文件系统时间默认禁用**。

        旧实现把所有缺失项都按 ``enabled=True`` 补回，于是用户主动关掉
        "文件系统修改时间"提取器（想看到哪些文件识别不出日期）后，
        下次启动它又被悄悄打开 —— 所有文件突然都有日期了，行为无法预期。

        注意：``HEIFDateExtractor`` / ``RAWDateExtractor`` 只出现在这里而不在生产
        默认配置里会出现一个问题 —— 提取器**只**由配置列表创建，所以不补齐它们
        等于 HEIC 与 RAW 永远不会被识别。现在一并补齐。
        """
        required_extractors = [
            {"name": "EXIFDateExtractor", "enabled": True, "config": {}},
            {"name": "HEIFDateExtractor", "enabled": True, "config": {}},
            {"name": "RAWDateExtractor", "enabled": True, "config": {}},
            {"name": "MP4DateExtractor", "enabled": True, "config": {}},
            {"name": "VideoDateExtractor", "enabled": True, "config": {}},
            {"name": "ExifToolDateExtractor", "enabled": True, "config": {}},
            {"name": "FileNameDateExtractor", "enabled": True, "config": {}},
            {"name": "FileSystemDateExtractor", "enabled": False, "config": {}},
        ]

        extractors = self.config.get("date_extractors")
        if not isinstance(extractors, list):
            extractors = []
            self.config["date_extractors"] = extractors

        existing_names = {ext.get("name") for ext in extractors if isinstance(ext, dict)}
        for required in required_extractors:
            if required["name"] not in existing_names:
                extractors.append(required)
                logger.info("补齐缺失的提取器配置: %s（enabled=%s）",
                            required["name"], required["enabled"])
    
    def _create_default_config(self):
        """创建默认系统配置"""
        self.config = {
            "source_dir": "",
            "output_dir": "",
            "detail_file": "date_files.json",
            "error_file": "unparsed_files.json",
            "stats_file": "processing_stats.json",
            "supported_formats": [
                # 图片格式
                ".jpg", ".jpeg", ".png", ".tiff", ".tif", ".bmp", ".gif",
                ".webp", ".heic", ".heif", ".svg", ".ico", ".psd",
                ".raw", ".cr2", ".nef", ".arw", ".dng",  # RAW格式
                # 视频格式
                ".mp4", ".mov", ".avi", ".mkv", ".wmv", ".flv",
                ".webm", ".m4v", ".mpg", ".mpeg", ".3gp", ".3g2",
                ".m2ts", ".mts", ".ts", ".vob", ".rmvb", ".rm"
            ],
            "progress_interval": 10,
            "file_operation": "link",  # ✅ 默认首选链接
            "exist_action": "skip",
            "language": "zh",
            "use_modtime_as_fallback": True,
            "scan_all_files": False,  # 默认只处理已知媒体格式（开启会把任意文件都拖进分析）
            "use_multiprocess": True,  # 默认启用多进程（需要 Python 3.8+）
            "use_analysis_cache": True,  # 复用未变化文件的分析结果（SQLite）
            "multiprocess_num": 0,  # 多进程数量（0=自动检测 CPU 核心数）
            "multiprocess_batch_size": 150,  # 多进程每批处理文件数（建议50-200）
            "max_year_limit": 2050,  # 最大年份限制
            "max_years_past": 30,  # 最大允许的过去年数
            "future_date_buffer_days": 0,  # 未来日期缓冲天数（默认0=不允许，用户按需设置以应对时间不同步）
            "correct_mtime_on_operation": True,  # ✅ 执行操作时自动矫正文件修改时间（mtime）
            "classification_level": "day",  # 分类级别：year(年), month(年月), day(年月日)
            "move_failed_files_folder": None,  # ✅ 移动失败文件文件夹（None=不移动）
            # 字节头识别 + 任务分配：先认格式再派发，避免让 Pillow 去开 CR2 之类的无效尝试
            "use_format_dispatcher": True,
            # 分析完成后是否生成报告文件（关闭只影响报告，不影响整理本身）
            "generate_report": True,
            # 是否额外生成"逐文件分析日志"（每个文件选用了哪个日期、由哪个提取器、
            # 命中哪条规则、候选之间是否冲突）。默认关闭，避免日常使用产生大量文件。
            "enable_extraction_log": False,
            # 在线更新：版本清单地址。为空 = 用代码里固定的发布地址
            # （infra/updater.py 的 DEFAULT_UPDATE_URL），所以默认就能检查更新。
            # 写成 "none" 可完全关闭检查；只填到目录会自动补 /version.json。
            "update_url": "",
            # 发现新版本时是否自动把安装包下载好（默认 False = 用浏览器打开发布页）。
            # 注意：即使为 True，也只是“替你下载 + 弹安装向导”，不会静默覆盖，
            # 安装界面一定会显示，用户自己点“下一步”。
            "auto_install_update": False,
            # 识别模块配置
            # 判定方式：**单文件时间点聚类**（见 date_selection.py），不再使用权重。
            #   原理：复制/另存/转发只会产生**更晚**的时间戳，所以同一文件的所有
            #   候选时间里"最早的那个"最接近拍摄时刻。权重无法表达这条规律 ——
            #   实测同一对提取器在不同文件上谁对谁错完全相反，任何固定权重都不成立。
            #   文件系统时间默认禁用：一旦启用，所有文件都会"有日期"，真实失败会被掩盖。
            "date_extractors": [
                {
                    "name": "EXIFDateExtractor",
                    "enabled": True,
                    "config": {}
                },
                {
                    "name": "HEIFDateExtractor",
                    "enabled": True,
                    "config": {}
                },
                {
                    "name": "RAWDateExtractor",
                    "enabled": True,
                    "config": {}
                },
                {
                    "name": "MP4DateExtractor",
                    "enabled": True,
                    "config": {}
                },
                {
                    "name": "VideoDateExtractor",
                    "enabled": True,
                    "config": {}
                },
                {
                    "name": "ExifToolDateExtractor",
                    "enabled": True,
                    "config": {}
                },
                {
                    "name": "FileNameDateExtractor",
                    "enabled": True,
                    "config": {}
                },
                {
                    "name": "FileSystemDateExtractor",
                    "enabled": False,
                    "config": {}
                }
            ],
            # GUI设置
            "gui": {
                "window_size": "1200x800",
                "last_open_dir": "",
                "image_preview_size": [300, 300],
                "theme": "light"
            }
        }


    def _create_default_patterns(self):
        """
        创建默认的文件名规则（首次运行时写入 patterns.json）。

        设计原则：**只保留彼此不可替代的规则**。
        规则按顺序匹配、命中第一个就返回，所以"更具体的规则写在更通用的规则后面"
        等于永远不会执行 —— 那是纯粹的维护负担（用户实测有 15 条规则从未命中）。

        已删除的"影子规则"（曾被写在 13位时间戳 之后，因此永远轮不到）：
            微信导出 / 微信相机 / 小红书相机 / 分享文件 / OPPO信息 /
            175开头时间戳 / AI生成 / 预览文件 / DY
        它们全部要求 ``(\\d{13})``，而第 1 条 ``^(.*?)(\\d{13})(.*)$``
        的匹配范围是它们的**超集**，且取到的是同一个 13 位数字 → 结果完全相同。
        需要按平台区分统计时，请把具体规则**挪到通用规则之前**，而不是简单追加。
        """
        self.patterns = {
            "FileNamePatterns": [
                # 13位时间戳通用模式（支持前后缀）。
                # ⚠️ 这条必须排在最前面之外的所有 13 位时间戳规则之上，
                #    否则那些规则永远不会被使用（见上面的说明）。
                {
                    "name": "13位时间戳",
                    "pattern": "^(.*?)(\\d{13})(.*)$",
                    "timestamp_length": 13,
                    "group_mapping": {
                        "timestamp": 2
                    }
                },
                # 年月日格式模式
                {
                    "name": "年月日格式",
                    "pattern": "^图片\\ (\\d{4})\\-(\\d{1,2})\\-(\\d{1,2})(.*)$",
                    "group_mapping": {
                        "year": 1,
                        "month": 2,
                        "day": 3
                    },
                    "ignored_groups": [
                        4
                    ]
                },
                # 屏幕截图格式模式
                {
                    "name": "屏幕截图",
                    "pattern": "^屏幕截图\\ (\\d{4})\\-(\\d{2})\\-(\\d{2})(.*)$",
                    "group_mapping": {
                        "year": 1,
                        "month": 2,
                        "day": 3
                    },
                    "ignored_groups": [
                        4
                    ]
                },
                # 年月日时分秒格式模式
                {
                    "name": "年月日时分秒",
                    "pattern": "^(\\d{4})-(\\d{2})-(\\d{2})-(\\d{2})-(\\d{2})-(\\d{2})",
                    "group_mapping": {
                        "year": 1,
                        "month": 2,
                        "day": 3,
                        "hour": 4,
                        "minute": 5,
                        "second": 6
                    }
                },
                # 年月日时分秒格式（下划线分隔）
                {
                    "name": "年月日时分秒_下划线",
                    "pattern": "^(\\d{4})_(\\d{2})_(\\d{2})_(\\d{2})_(\\d{2})_(\\d{2})",
                    "group_mapping": {
                        "year": 1,
                        "month": 2,
                        "day": 3,
                        "hour": 4,
                        "minute": 5,
                        "second": 6
                    }
                },
                # Screenshot格式（Android截图）
                {
                    "name": "Android截图",
                    "pattern": "^Screenshot_(\\d{4})-(\\d{2})-(\\d{2})-(\\d{2})-(\\d{2})-(\\d{2})",
                    "group_mapping": {
                        "year": 1,
                        "month": 2,
                        "day": 3,
                        "hour": 4,
                        "minute": 5,
                        "second": 6
                    }
                },
                # 录屏文件模式
                {
                    "name": "录屏文件",
                    "pattern": "^Record_(\\d{4})-(\\d{2})-(\\d{2})-(\\d{2})-(\\d{2})-(\\d{2})",
                    "group_mapping": {
                        "year": 1,
                        "month": 2,
                        "day": 3,
                        "hour": 4,
                        "minute": 5,
                        "second": 6
                    }
                },
                # 10位时间戳模式（支持前后缀）
                {
                    "name": "10位时间戳",
                    "pattern": "^(.*?)(\\d{10})(.*)$",
                    "timestamp_length": 10,
                    "group_mapping": {
                        "timestamp": 2
                    }
                },
                # 16位时间戳模式（支持前后缀）
                {
                    "name": "16位时间戳",
                    "pattern": "^(.*?)(\\d{16})(.*)$",
                    "timestamp_length": 16,
                    "group_mapping": {
                        "timestamp": 2
                    }
                },
                # DY 抖音规则已删除：它要求的 (\d{13}) 已被上面的
                # "13位时间戳" 完全覆盖，且排在它后面 → 永远轮不到执行。
                # OOOO OPPO模式（精确日期提取）
                # 注意：这条**不能**删 —— 它的 7 个数字组连起来是 15 位，
                # 13位规则只会取前 13 位、解释成非法年份后放弃，
                # 所以这条是唯一能正确处理该命名的规则。
                {
                    "name": "OOOO",
                    "pattern": "^OplusInfoCollection_(\\d{2})(\\d{2})(\\d{2})(\\d{2})(\\d{2})(\\d{2})(\\d{3})(.*)$",
                    "group_mapping": {
                        "year": 1,
                        "month": 2,
                        "day": 3,
                        "hour": 4,
                        "minute": 5,
                        "second": 6
                    }
                }
            ]
        }
    
    def save_config(self):
        """原子保存系统配置到文件（失败时抛出，由调用方决定如何处理）。"""
        safe_io.atomic_write_json(self.config_file_path, self.config)
        logger.debug("配置已保存: %s", self.config_file_path)

    def save_patterns(self):
        """原子保存模式配置到文件。"""
        safe_io.atomic_write_json(self.patterns_file_path, self.patterns)
        logger.info("patterns.json 已保存: %s", self.patterns_file_path)

    def get(self, section: str, key: str, default: Any = None) -> Any:
        """
        获取配置项
        
        参数:
            section: 配置节
            key: 配置项键名
            default: 默认值
            
        返回:
            配置项值
        """
        # 对于向后兼容性，如果section是'General'，直接在config中查找键
        if section == "General":
            return self.config.get(key, default)
        # 如果section是'GUI'，在gui部分查找
        elif section == "GUI":
            return self.config.get("gui", {}).get(key, default)
        # 其他情况返回默认值
        else:
            return default
    
    def set(self, key_path: str, value: Any) -> bool:
        """
        设置配置项并立即落盘。

        参数:
            key_path: 配置项键路径，例如 "General.source_dir" 或 "GUI.window_size"
            value: 配置项值

        返回:
            是否成功写盘（内存中的值一定会被更新）
        """
        keys = key_path.split('.')
        if len(keys) < 2:
            logger.warning("非法配置键: %s", key_path)
            return False

        if keys[0] == "General":
            # 兼容旧版：General.xxx 直接对应顶层键
            self.config[keys[1]] = value
        elif keys[0] == "GUI":
            self.config.setdefault("gui", {})[keys[1]] = value
        else:
            node = self.config
            for key in keys[:-1]:
                if not isinstance(node.get(key), dict):
                    node[key] = {}
                node = node[key]
            node[keys[-1]] = value

        return self._safe_save_config()

    def get_extractors_config(self) -> List[Dict[str, Any]]:
        """
        获取提取器配置（**深拷贝**）。

        调用方（BusinessService / ExtractorFactory）会往每个提取器的 config 里
        注入派生字段（patterns、max_years_past 等）。如果这里返回引用，
        这些派生值会被下次 ``save_config()`` 一起写进 config.json，
        之后修改 patterns.json 就对单进程路径失效了。
        """
        return copy.deepcopy(self.config.get("date_extractors", []))
    
    def reload_patterns(self) -> bool:
        """
        重新从文件加载模式配置（确保获取最新内容）。

        返回:
            是否成功重载
        """
        if not self.patterns_file_path.exists():
            logger.warning("模式配置文件不存在: %s", self.patterns_file_path)
            return False
        data, ok = safe_io.read_json_file(self.patterns_file_path, default=None, quarantine_on_error=False)
        if not ok or not isinstance(data, dict):
            logger.error("重新加载模式配置失败: %s", self.patterns_file_path)
            return False
        self.patterns = data
        logger.info("已重新加载 %d 个文件名匹配模式", len(self.patterns.get("FileNamePatterns", [])))
        return True

    def get_classification_level(self) -> str:
        """
        获取分类级别
        
        返回:
            分类级别：'year', 'month', 或 'day'
        """
        level = self.config.get("classification_level", "day")
        if level not in ["year", "month", "day"]:
            return "day"  # 默认值
        return level
    
    def get_patterns(self) -> List[Dict[str, Any]]:
        """
        获取文件名模式列表
        
        返回:
            文件名模式列表
        """
        return self.patterns.get("FileNamePatterns", [])