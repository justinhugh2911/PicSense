"""
提取器工厂模块
==============

职责：按配置创建日期提取器实例。

⚠️ 关键约定：**文件名规则只有一份权威来源 = `patterns.json`**

历史缺陷（已修复，勿回退）：
    `config.json` 的 ``date_extractors[FileNameDateExtractor].config.patterns``
    里曾经内嵌过一份完整的规则快照，而"魔术工具"只会写 ``patterns.json``。
    工厂里又是"内嵌配置优先，没有才读 patterns.json"：
        ``if not extractor_config.get("patterns") and patterns_config: ...``
    由于内嵌的那份永远非空，**用户在魔术工具里新增/修改的规则永远不会生效**，
    改完看不出任何变化，还找不到原因。

    现在：``patterns.json`` 存在且可解析时**始终以它为准**；
    只有在它缺失/损坏时才回落到内嵌配置（并打 WARNING 提示迁移）。
"""
import logging
import os
import sys
from typing import Any, Dict, List, Optional, Tuple

from infra.platform_utils import app_dir
from infra.safe_io import read_json_file

from .base import DateExtractor
from .exif import EXIFDateExtractor
from .exiftool import ExifToolDateExtractor
from .filename import FileNameDateExtractor
from .filesystem import FileSystemDateExtractor
from .heif import HEIFDateExtractor
from .mp4 import MP4DateExtractor
from .raw import RAWDateExtractor
from .video import VideoDateExtractor

logger = logging.getLogger(__name__)

#: 提取器名称 → 依赖的第三方库（缺失时给出可读提示，而不是静默失效）
EXTRACTOR_DEPENDENCIES = {
    "EXIFDateExtractor": "Pillow",
    "ExifToolDateExtractor": "Pillow + hachoir/mutagen（视频）",
    "FileNameDateExtractor": "无（内置）",
    "FileSystemDateExtractor": "无（内置）",
    "HEIFDateExtractor": "pillow-heif",
    "RAWDateExtractor": "无（内置 TIFF/IFD 解析）",
    "MP4DateExtractor": "无（内置 ISO BMFF 解析）",
    "VideoDateExtractor": "无（内置 MKV/AVI/ASF 解析）",
}

#: 已知的提取器类（新增提取器时在这里登记）
EXTRACTOR_CLASSES = {
    "EXIFDateExtractor": EXIFDateExtractor,
    "ExifToolDateExtractor": ExifToolDateExtractor,
    "FileNameDateExtractor": FileNameDateExtractor,
    "FileSystemDateExtractor": FileSystemDateExtractor,
    "HEIFDateExtractor": HEIFDateExtractor,
    "RAWDateExtractor": RAWDateExtractor,
    "MP4DateExtractor": MP4DateExtractor,
    "VideoDateExtractor": VideoDateExtractor,
}


class ExtractorFactory:
    """日期提取器工厂"""

    @staticmethod
    def resolve_base_dir(base_dir: Optional[str] = None) -> str:
        """
        确定"程序根目录"（用于定位 ``patterns.json``）。

        旧实现在没有传入 base_dir 时用 ``os.getcwd()``：从桌面/资源管理器
        双击启动时 CWD 完全不可控，会导致读不到 patterns.json，
        文件名识别能力**静默消失**。现在一律回落到项目目录 / exe 目录。
        """
        if base_dir:
            return str(base_dir)
        if getattr(sys, "frozen", False):
            return str(app_dir())
        return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    @staticmethod
    def load_patterns(base_dir: str) -> Tuple[List[Dict[str, Any]], bool]:
        """
        读取 ``base_dir/patterns.json`` 中的文件名规则。

        返回:
            (规则列表, 是否成功读到文件)
            - 文件不存在 → ([], False)，调用方可回落到内嵌配置
            - 文件损坏    → ([], False)，并记录错误（不隔离，交由配置管理器处理）
        """
        patterns_file = os.path.join(base_dir, "patterns.json")
        if not os.path.exists(patterns_file):
            logger.debug("patterns.json 不存在: %s", patterns_file)
            return [], False

        data, ok = read_json_file(patterns_file, default=None, quarantine_on_error=False)
        if not ok or not isinstance(data, dict):
            logger.error("patterns.json 无法解析，本次将回退到 config.json 内嵌规则: %s", patterns_file)
            return [], False

        patterns = data.get("FileNamePatterns")
        if not isinstance(patterns, list):
            logger.error("patterns.json 的 FileNamePatterns 不是列表，已忽略: %s", patterns_file)
            return [], False
        return patterns, True

    @staticmethod
    def create_extractors(config_list: List[Dict[str, Any]],
                          base_dir: Optional[str] = None,
                          max_years_past: int = 30,
                          future_date_buffer_days: int = 0) -> List[DateExtractor]:
        """
        根据配置列表创建提取器实例（按配置顺序即优先级顺序）。

        注意：不会修改传入的 ``config_list`` —— 调用方可能把这份配置写回磁盘，
        派生字段（patterns / max_years_past 等）不能污染 config.json。
        """
        extractors: List[DateExtractor] = []
        resolved_base = ExtractorFactory.resolve_base_dir(base_dir)
        file_patterns, patterns_ok = ExtractorFactory.load_patterns(resolved_base)

        for config in config_list or []:
            if not isinstance(config, dict):
                logger.warning("忽略非字典的提取器配置项: %r", config)
                continue

            name = config.get("name")
            if not config.get("enabled", True):
                logger.debug("提取器 %s 已在配置中禁用，跳过", name)
                continue

            extractor_class = EXTRACTOR_CLASSES.get(name)
            if extractor_class is None:
                logger.warning("未知的提取器类型，已跳过: %r（可用: %s）",
                               name, ", ".join(sorted(EXTRACTOR_CLASSES)))
                continue

            extractor_config: Dict[str, Any] = dict(config.get("config") or {})
            extractor_config["max_years_past"] = max_years_past
            extractor_config["future_date_buffer_days"] = future_date_buffer_days

            # ✅ 文件名规则：patterns.json 是唯一权威来源
            if name == "FileNameDateExtractor":
                embedded = extractor_config.get("patterns") or []
                if patterns_ok and file_patterns:
                    if embedded and len(embedded) != len(file_patterns):
                        logger.info(
                            "检测到 config.json 内嵌规则(%d 条)与 patterns.json(%d 条)不一致，"
                            "以 patterns.json 为准", len(embedded), len(file_patterns),
                        )
                    extractor_config["patterns"] = file_patterns
                elif embedded:
                    logger.warning(
                        "patterns.json 不可用，暂时使用 config.json 内嵌的 %d 条规则；"
                        "请通过「魔术工具」或配置编辑器重新保存一次，把规则迁移到 patterns.json",
                        len(embedded),
                    )
                else:
                    extractor_config.setdefault("patterns", [])

            try:
                extractor = extractor_class(extractor_config)
            except ImportError as exc:
                logger.warning("提取器 %s 缺少依赖（%s），本次跳过: %s",
                               name, EXTRACTOR_DEPENDENCIES.get(name, "未知"), exc)
                continue
            except Exception as exc:  # noqa: BLE001 - 单个提取器失败不应影响其它提取器
                logger.error("创建提取器 %s 失败，已跳过: %s", name, exc, exc_info=True)
                continue

            extractor.name = str(name)
            extractor.enabled = True
            extractors.append(extractor)

        if not extractors:
            logger.error("没有创建出任何日期提取器：所有文件都会被判定为无法识别日期")
        else:
            logger.info("已创建 %d 个日期提取器: %s（规则来源 patterns.json=%s）",
                        len(extractors), ", ".join(e.name for e in extractors), patterns_ok)
        return extractors

