"""
提取器路由（任务分配）
=====================

解决的问题
----------
以前每个提取器都会对所有文件**空跑一遍**：把 RAW 喂给 Pillow、把 JPEG 喂给
TIFF 解析器、把视频喂给 EXIF 读取器。这些调用必然失败，纯属浪费 ——
实测 Pillow 打开 CR2 直接抛异常，每个文件都要付出一次异常开销。

现在先用 :mod:`extractors.sniffer` 认准真实格式，再按格式族**只派给能处理它的
提取器**：

    JPEG  →  EXIF 提取器（Pillow）        ← 不需要 RAW 解析
    CR2   →  RAW 提取器（TIFF/IFD）       ← 不需要 Pillow
    HEIC  →  HEIF 提取器（pillow-heif）   ← 不需要 RAW 解析
    MP4   →  ExifTool 提取器（容器时间）

文件名的提取对所有格式都有效（它只看名字），因此始终参与。
"""
from __future__ import annotations

import logging
from typing import Dict, Iterable, List

from .sniffer import (AVIF, BMP, GIF, HEIF, ICO, JPEG, MP4, PNG,
                      PSD, RAW_FORMATS, SVG, TIFF, UNKNOWN, VIDEO_FORMATS, WEBP,
                      SniffResult)

logger = logging.getLogger(__name__)

#: 格式族 → 能处理它的提取器（按偏好顺序）。
#: 表中没有的格式（或 UNKNOWN）表示"没有专门提取器"，此时让全部提取器去试，
#: 宁可多试也不漏 —— 这正是"我们没预料到的格式"的兜底路径。
FAMILY_TO_EXTRACTORS: Dict[str, tuple] = {
    JPEG: ("EXIFDateExtractor",),
    PNG: ("EXIFDateExtractor",),
    TIFF: ("EXIFDateExtractor",),
    WEBP: ("EXIFDateExtractor",),
    AVIF: ("EXIFDateExtractor",),
    BMP: ("EXIFDateExtractor",),      # 无 EXIF，但让 Pillow 明确失败更省事
    GIF: ("EXIFDateExtractor",),
    PSD: ("EXIFDateExtractor",),
    ICO: ("EXIFDateExtractor",),
    HEIF: ("HEIFDateExtractor",),
    # SVG：矢量图，文本格式，**没有 EXIF**，Pillow 也打不开。
    # 故意派给空元组 —— 于是只有 ALWAYS_RUN（文件名/文件系统）参与，
    # 既不会白跑一遍 EXIF 解析，也不会被当成"未知格式"报警。
    SVG: (),
    # RAW：先用自己的解析器；ExifTool 的图片分支走 Pillow，对 RAW 无效，故不派
}

# RAW 格式族统一交给 RAWDateExtractor
for _family in RAW_FORMATS:
    FAMILY_TO_EXTRACTORS[_family] = ("RAWDateExtractor",)

# 视频：MP4 走专用 box 解析；其余容器走通用视频提取器
FAMILY_TO_EXTRACTORS[MP4] = ("MP4DateExtractor", "ExifToolDateExtractor")
for _family in VIDEO_FORMATS:
    if _family != MP4:
        FAMILY_TO_EXTRACTORS[_family] = ("VideoDateExtractor", "ExifToolDateExtractor")

#: 无论什么格式都要跑的提取器（只看文件名/文件属性，与内容无关）
#:
#: ``FileSystemDateExtractor`` 也在这里：它是用户**显式开启**的通用保底，
#: 一旦开启就应当对所有文件生效。派发器只负责"避免让格式专属解析器空跑"，
#: 没有权力替用户否决这个开关。
ALWAYS_RUN = ("FileNameDateExtractor", "FileSystemDateExtractor")


def select_extractors(sniffed: SniffResult, available: Iterable[str]) -> List[str]:
    """
    根据真实格式选出应当参与的提取器名称。

    参数:
        sniffed: 字节头嗅探结果
        available: 当前配置中启用的提取器名称

    返回:
        需要运行的提取器名称列表（保持 ``available`` 中的相对顺序）

    规则:
        1. 文件名提取器始终参与
        2. 有专门提取器的格式 → 只派给它们（+ 文件名）
        3. 没有专门提取器的格式（含 UNKNOWN）→ 全部可用提取器都试
    """
    available = list(available)
    if not available:
        return []

    targeted = FAMILY_TO_EXTRACTORS.get(sniffed.family)

    selected: List[str] = []
    for name in available:
        if name in ALWAYS_RUN:
            selected.append(name)
        elif targeted is None:
            # 没预料到的格式：全试，避免漏检
            selected.append(name)
        elif name in targeted:
            selected.append(name)
    return selected


def describe_routing(sniffed: SniffResult, selected: Iterable[str]) -> str:
    """生成人类可读的路由说明（用于日志排查）。"""
    return (f"格式={sniffed.family}({sniffed.confidence}) "
            f"派发={','.join(selected) or '-'}")


class FormatDispatcher:
    """
    把"文件 → 该用哪些提取器"的判断集中在一处。

    每次处理文件时调用 :meth:`plan`，它内部会读一次文件头（64 字节），
    代价很小，但能省掉整批无效的解析尝试。
    """

    def __init__(self, enabled: bool = True):
        #: 关掉后行为退化为"所有提取器对所有文件"（旧行为）
        self.enabled = enabled

    def plan(self, file_path: str, available: Iterable[str]):
        """
        返回 ``(sniffed, extractor_names)``。

        出错时保守地返回"全部提取器"，绝不因为嗅探失败而漏掉文件。
        """
        available = list(available)
        if not self.enabled:
            from .sniffer import SniffResult as _SR
            return _SR(UNKNOWN, "low", "嗅探已关闭"), available

        from .sniffer import sniff_file

        try:
            sniffed = sniff_file(file_path)
        except Exception as exc:  # noqa: BLE001 - 嗅探只是优化
            logger.debug("字节头嗅探失败 %s: %s", file_path, exc)
            from .sniffer import SniffResult as _SR
            sniffed = _SR(UNKNOWN, "low", f"嗅探异常: {exc}")

        return sniffed, select_extractors(sniffed, available)
