"""
其他视频容器的时间提取
======================

MP4/MOV 由 :mod:`extractors.mp4` 处理（box 结构，最可靠）。本模块覆盖其余主流
容器，全部**直接解析字节结构**，不依赖 hachoir/mutagen：

| 容器 | 扩展名 | 时间来源 |
|---|---|---|
| Matroska / WebM | .mkv .webm | EBML 的 ``Segment/Info/DateUTC``（纳秒，2001 基准） |
| AVI | .avi | RIFF ``INFO/IDIT``（日期字符串） |
| ASF / WMV | .wmv .asf | ASF 头对象的 CreationDate（100ns，1601 基准） |
| FLV | .flv | 脚本元数据 ``onMetaData`` 里的 ``creationdate`` |
| MPEG-TS | .ts .m2ts .mts | 容器层无时间戳，返回 None |
| MPEG-PS | .mpg .mpeg .vob | 容器层无时间戳，返回 None |
| RealMedia | .rm .rmvb | 容器层无可靠拍摄时间，返回 None |
| Ogg | .ogv .ogg | 无标准拍摄时间字段，返回 None |

⚠️ 一律**不读文件系统时间**。容器里没有拍摄时间就如实返回 None，
由文件名提取器接手。
"""
from __future__ import annotations

import logging
import struct
from datetime import datetime, timedelta
from typing import Optional

logger = logging.getLogger(__name__)

#: Matroska 的 DateUTC 基准（2001-01-01 UTC，纳秒）
MKV_EPOCH = datetime(2001, 1, 1)

#: ASF 的 CreationDate 基准（1601-01-01 UTC，100 纳秒）
ASF_EPOCH = datetime(1601, 1, 1)


def _plausible(dt: Optional[datetime]) -> bool:
    """低于 1900 视为零值/未设置。"""
    return dt is not None and dt.year >= 1900


# --------------------------------------------------------------------------- #
# Matroska / WebM（EBML）
# --------------------------------------------------------------------------- #
#: EBML 元素 ID（VINT 编码后的原始字节）
_MKV_SEGMENT = 0x18538067
_MKV_INFO = 0x1549A966
_MKV_DATE_UTC = 0x4461
#: 可能不存在的"时长/标题"等无关元素无需登记 —— 只按 ID 匹配目标即可


def _read_vint(data: bytes, pos: int, keep_marker: bool = False):
    """
    读 EBML 变长整数。

    返回 ``(值, 新的位置)``；数据不足时返回 ``(None, pos)``。
    """
    if pos >= len(data):
        return None, pos
    first = data[pos]
    length = 1
    mask = 0x80
    while length <= 8 and not (first & mask):
        mask >>= 1
        length += 1
    if length > 8 or pos + length > len(data):
        return None, pos
    value = first if keep_marker else (first & (mask - 1))
    for i in range(1, length):
        value = (value << 8) | data[pos + i]
    return value, pos + length


def read_mkv_date(file_path: str) -> Optional[datetime]:
    """
    从 Matroska/WebM 的 ``Segment/Info/DateUTC`` 读拍摄时间。

    DateUTC 是自 2001-01-01 UTC 起的**纳秒**数（有符号，可表示 2001 年以前）。
    """
    try:
        with open(file_path, "rb") as handle:
            data = handle.read(1024 * 1024)
    except OSError:
        return None

    pos = 0
    # EBML Header 是第一个元素，跳过它
    elem_id, pos_after = _read_vint(data, pos, keep_marker=True)
    if elem_id != 0x1A45DFA3:
        return None
    size, pos_after = _read_vint(data, pos_after)
    if size is None:
        return None
    pos = pos_after + size

    while pos < len(data):
        elem_id, after_id = _read_vint(data, pos, keep_marker=True)
        if elem_id is None:
            break
        size, after_size = _read_vint(data, after_id)
        if size is None:
            break

        if elem_id == _MKV_SEGMENT:
            pos = after_size            # 进入 Segment
            continue
        if elem_id == _MKV_INFO:
            info_start, info_end = after_size, after_size + size
            return _scan_mkv_info(data, info_start, info_end)
        if size > len(data):
            break
        pos = after_size + size

    return None


def _scan_mkv_info(data: bytes, start: int, end: int) -> Optional[datetime]:
    """在 Info 元素内找 DateUTC。"""
    pos = start
    while pos < end and pos < len(data):
        elem_id, after_id = _read_vint(data, pos, keep_marker=True)
        if elem_id is None:
            return None
        size, after_size = _read_vint(data, after_id)
        if size is None:
            return None

        if elem_id == _MKV_DATE_UTC:
            if size == 8 and after_size + 8 <= len(data):
                nanos = struct.unpack_from(">q", data, after_size)[0]
                try:
                    dt = MKV_EPOCH + timedelta(microseconds=nanos / 1000)
                except (OverflowError, ValueError):
                    return None
                return dt if _plausible(dt) else None
            return None
        pos = after_size + size
    return None


# --------------------------------------------------------------------------- #
# AVI（RIFF）
# --------------------------------------------------------------------------- #
def read_avi_date(file_path: str) -> Optional[datetime]:
    """
    从 AVI 的 ``LIST INFO`` 里读 ``IDIT``（日期字符串）。

    只读文件前 1 MB —— INFO 块通常在头部。读不到返回 None。
    """
    try:
        with open(file_path, "rb") as handle:
            data = handle.read(1024 * 1024)
    except OSError:
        return None

    if len(data) < 12 or data[:4] != b"RIFF" or data[8:12] != b"AVI ":
        return None

    pos = 12
    while pos + 8 <= len(data):
        chunk_id = data[pos:pos + 4]
        size = struct.unpack_from("<I", data, pos + 4)[0]
        if chunk_id == b"LIST" and data[pos + 8:pos + 12] == b"INFO":
            end = min(pos + 8 + size, len(data))
            return _scan_avi_info(data, pos + 12, end)
        pos += 8 + size + (size & 1)
    return None


def _scan_avi_info(data: bytes, start: int, end: int) -> Optional[datetime]:
    pos = start
    while pos + 8 <= end:
        chunk_id = data[pos:pos + 4]
        size = struct.unpack_from("<I", data, pos + 4)[0]
        if chunk_id == b"IDIT":
            raw = data[pos + 8:pos + 8 + size].split(b"\x00", 1)[0]
            return _parse_loose_date(raw.decode("ascii", errors="ignore"))
        pos += 8 + size + (size & 1)
    return None


def _parse_loose_date(text: str) -> Optional[datetime]:
    """AVI 的 IDIT 格式很不统一，尝试几种常见写法。"""
    if not text:
        return None
    text = text.strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%Y:%m:%d %H:%M:%S",
                "%a %b %d %H:%M:%S %Y", "%d/%m/%Y %H:%M:%S", "%m/%d/%Y %H:%M:%S"):
        try:
            dt = datetime.strptime(text, fmt)
            return dt if _plausible(dt) else None
        except ValueError:
            continue
    return None


# --------------------------------------------------------------------------- #
# ASF / WMV
# --------------------------------------------------------------------------- #
def read_asf_date(file_path: str) -> Optional[datetime]:
    """
    从 ASF 头对象读 CreationDate（自 1601-01-01 起的 100 纳秒数）。

    头对象布局：16 字节 GUID + 8 字节大小 + 4 字节对象数 + 2 字节保留，
    之后是 16 字节文件 ID、8 字节文件大小、8 字节 CreationDate。
    """
    try:
        with open(file_path, "rb") as handle:
            data = handle.read(256)
    except OSError:
        return None
    if len(data) < 56 or not data.startswith(b"\x30\x26\xb2\x75\x8e\x66\xcf\x11"):
        return None
    ticks = struct.unpack_from("<Q", data, 48)[0]
    if not ticks:
        return None
    try:
        dt = ASF_EPOCH + timedelta(microseconds=ticks / 10)
    except (OverflowError, ValueError):
        return None
    return dt if _plausible(dt) else None


# --------------------------------------------------------------------------- #
# 无容器时间戳的格式
# --------------------------------------------------------------------------- #
def unsupported_reason(ext: str) -> str:
    """给"容器层没有拍摄时间"的格式一个明确说明（用于日志/报告）。"""
    return {
        ".ts": "MPEG-TS 容器不含拍摄时间",
        ".m2ts": "M2TS 容器不含拍摄时间",
        ".mts": "MTS 容器不含拍摄时间",
        ".mpg": "MPEG-PS 容器不含拍摄时间",
        ".mpeg": "MPEG-PS 容器不含拍摄时间",
        ".vob": "VOB 容器不含拍摄时间",
        ".rm": "RealMedia 无可靠拍摄时间",
        ".rmvb": "RealMedia 无可靠拍摄时间",
        ".ogg": "Ogg 无标准拍摄时间字段",
        ".ogv": "Ogg 无标准拍摄时间字段",
        ".flv": "FLV 拍摄时间依赖脚本元数据",
    }.get(ext.lower(), "未知容器")
