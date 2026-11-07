"""
通用视频容器日期提取器
======================

把各路容器的解析收拢到一个提取器里，按扩展名分派：

* ``.mp4 .mov .m4v .3gp .3g2`` → :mod:`extractors.mp4`（ISO BMFF box）
* ``.mkv .webm``               → EBML ``DateUTC``
* ``.avi``                     → RIFF ``IDIT``
* ``.wmv .asf``                → ASF 头 CreationDate
* 其余（ts/mpg/rm/flv/ogg）    → 容器层无拍摄时间，返回 None

**HEVC/H.265 不需要单独处理**：它是**视频编码**而不是容器，实际装在 MP4/MOV
（少数在 MKV/TS）里。读 ``mvhd`` 与编码无关，因此现有的 MP4 解析天然覆盖 HEVC。

⚠️ 绝不回退到文件系统时间。
"""
from __future__ import annotations

import logging
import os
from datetime import datetime
from typing import Optional

from .base import DateExtractor
from .mp4 import read_date_from_mp4
from .video_containers import (read_asf_date, read_avi_date, read_mkv_date,
                               unsupported_reason)

logger = logging.getLogger(__name__)

#: 由 MP4 解析器处理的扩展名
_MP4_EXTS = frozenset({".mp4", ".mov", ".m4v", ".m4a", ".3gp", ".3g2"})
_MKV_EXTS = frozenset({".mkv", ".webm"})
_AVI_EXTS = frozenset({".avi"})
_ASF_EXTS = frozenset({".wmv", ".asf"})
#: 容器层没有拍摄时间的格式（仍然登记，以便报告里说明原因）
_NO_DATE_EXTS = frozenset({".ts", ".m2ts", ".mts", ".mpg", ".mpeg", ".vob",
                           ".rm", ".rmvb", ".ogg", ".ogv", ".flv"})

SUPPORTED_EXTENSIONS = (_MP4_EXTS | _MKV_EXTS | _AVI_EXTS | _ASF_EXTS | _NO_DATE_EXTS)


def read_video_date(file_path: str) -> Optional[datetime]:
    """按扩展名分派到对应容器解析器。"""
    ext = os.path.splitext(str(file_path))[1].lower()
    if ext in _MP4_EXTS:
        return read_date_from_mp4(file_path)
    if ext in _MKV_EXTS:
        return read_mkv_date(file_path)
    if ext in _AVI_EXTS:
        return read_avi_date(file_path)
    if ext in _ASF_EXTS:
        return read_asf_date(file_path)
    if ext in _NO_DATE_EXTS:
        logger.debug("%s: %s", os.path.basename(str(file_path)), unsupported_reason(ext))
        return None
    return None


class VideoDateExtractor(DateExtractor):
    """通用视频容器日期提取器"""

    def extract(self, file_path: str) -> Optional[datetime]:
        ext = os.path.splitext(str(file_path))[1].lower()
        if ext not in SUPPORTED_EXTENSIONS:
            return None
        if not os.path.exists(file_path):
            return None
        dt = read_video_date(file_path)
        if dt is None:
            return None
        if not self._is_valid_date(dt):
            return None
        return dt
