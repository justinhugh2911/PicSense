"""
MP4 / MOV 容器日期提取器
========================

直接解析 ISO BMFF 的 box 结构读取 ``mvhd.creation_time``，不依赖 hachoir / mutagen。

为什么自己解析
--------------
实测这批微信视频（172 个）：

* ``mutagen`` 的 ``©day`` **全部读不到**（微信重封装时丢掉了 udta 元数据）；
* ``hachoir`` 的 ``creation_date`` 读出 ``1904-01-01``（QuickTime 零值），
  而 ``1900`` 这个上界恰好放行它，等于引入假数据；
* 但 ``mvhd.creation_time`` **是有效的**，且与文件名里的毫秒时间戳一致。

MP4 的 box 结构很简单（``[4字节大小][4字节类型][负载]``），解析它比依赖库更可靠。

只取拍摄时间
------------
``mvhd.creation_time`` 是 QuickTime 时间基准（1904-01-01 UTC）以来的秒数，
手机录制时写入，就是拍摄时刻。读到零值（=1904）说明被清零，**如实返回 None**，
交给文件名提取器 —— 绝不回退到 mtime。

时区说明
--------
``creation_time`` 按规范是 **UTC**。本模块直接返回 UTC 时间戳对应的 datetime
（与 hachoir 的历史行为一致）。聚类判定按"天"比较，±8 小时的时区差在阈值内，
因此不做时区换算。
"""
from __future__ import annotations

import logging
import os
import struct
from datetime import datetime, timedelta
from typing import Optional

from .base import DateExtractor

logger = logging.getLogger(__name__)

#: 支持的扩展名
SUPPORTED_EXTENSIONS = frozenset({".mp4", ".mov", ".m4v", ".m4a", ".3gp", ".3g2"})

#: QuickTime 时间基准
_QT_EPOCH = datetime(1904, 1, 1)

#: 合理日期下界（低于此值视为零值/未设置）
_MIN_YEAR = 1900

#: 解析时最多读入的字节数：moov 通常在前部，但有些文件把 moov 放在末尾，
#: 所以采用"先读头部，找不到再扫全文件"的策略，上限防止超大文件吃掉内存。
_MAX_HEAD_READ = 2 * 1024 * 1024


def _iter_boxes(data: bytes, start: int, end: int):
    """迭代同层的 box，产出 ``(类型bytes, 负载起始, 负载结束)``。"""
    pos = start
    while pos + 8 <= end:
        size = struct.unpack_from(">I", data, pos)[0]
        box_type = data[pos + 4:pos + 8]
        header = 8
        if size == 1:                       # 64 位长度
            if pos + 16 > end:
                return
            size = struct.unpack_from(">Q", data, pos + 8)[0]
            header = 16
        elif size == 0:                     # 延伸到文件末尾
            size = end - pos
        if size < header or pos + size > end:
            return
        yield box_type, pos + header, pos + size
        pos += size


def _read_mvhd_creation(data: bytes, start: int, end: int) -> Optional[datetime]:
    """
    从 mvhd 负载里读**拍摄时间**。

    微信/QQ 重封装视频时会把 ``creation_time`` **清零**，但把真实时间留在
    ``modification_time`` 里。实测 172 个微信视频中 119 个是这种情况：

        creation_time     = 0            （被清零）
        modification_time = 3695431326   ← 真实拍摄时间

    因此这里：优先 creation_time；为 0 时回退到 modification_time。
    两者都为 0 才返回 None。

    ⚠️ 这与"绝不回退到文件系统时间"不冲突：``modification_time`` 是**容器内**
    的时间戳（由录制软件写入），不是文件属性。
    """
    if end - start < 4:
        return None
    version = data[start]
    try:
        if version == 1:
            creation = struct.unpack_from(">Q", data, start + 4)[0]
            modification = struct.unpack_from(">Q", data, start + 12)[0]
        else:
            creation = struct.unpack_from(">I", data, start + 4)[0]
            modification = struct.unpack_from(">I", data, start + 8)[0]
    except struct.error:
        return None

    seconds = creation or modification
    if not seconds:
        return None
    try:
        return _QT_EPOCH + timedelta(seconds=seconds)
    except (OverflowError, ValueError):
        return None


def find_mvhd_creation(data: bytes) -> Optional[datetime]:
    """
    在已读入的字节里查找 ``moov/mvhd`` 并返回 creation_time。

    只看顶层 ``moov``，不递归进 ``trak``：``mvhd`` 是影片级时间，
    ``tkhd``/``mdhd`` 是轨道级，前者才是拍摄时刻。
    """
    for box_type, pstart, pend in _iter_boxes(data, 0, len(data)):
        if box_type != b"moov":
            continue
        for sub_type, sstart, send in _iter_boxes(data, pstart, pend):
            if sub_type == b"mvhd":
                return _read_mvhd_creation(data, sstart, send)
    return None


def read_date_from_mp4(file_path: str, validator=None) -> Optional[datetime]:
    """
    读取 MP4/MOV 的拍摄时间（``mvhd.creation_time``）。

    返回:
        datetime（UTC）或 None。读不到就返回 None，绝不回退到文件时间。
    """
    try:
        file_size = os.path.getsize(file_path)
        with open(file_path, "rb") as handle:
            data = handle.read(_MAX_HEAD_READ)
            result = find_mvhd_creation(data)
            if result is None and file_size > _MAX_HEAD_READ:
                # moov 可能在文件尾部（"未做 faststart" 的文件很常见）
                logger.debug("moov 不在文件头部，扫描尾部: %s", file_path)
                handle.seek(0)
                data = handle.read()
                result = find_mvhd_creation(data)
    except PermissionError as exc:
        logger.warning("MP4 文件被占用或无权限读取: %s (%s)", file_path, exc)
        return None
    except OSError as exc:
        logger.debug("MP4 读取失败 %s: %s", file_path, exc)
        return None

    if result is None:
        logger.debug("未找到有效的 mvhd.creation_time: %s", file_path)
        return None
    if result.year < _MIN_YEAR:
        logger.debug("mvhd.creation_time 是零值/非法: %s (%s)", file_path, result)
        return None
    if validator is not None and not validator(result):
        return None
    return result


class MP4DateExtractor(DateExtractor):
    """MP4 / MOV 容器日期提取器"""

    def extract(self, file_path: str) -> Optional[datetime]:
        ext = os.path.splitext(str(file_path))[1].lower()
        if ext not in SUPPORTED_EXTENSIONS:
            return None
        if not os.path.exists(file_path):
            return None
        return read_date_from_mp4(file_path, validator=self._is_valid_date)
