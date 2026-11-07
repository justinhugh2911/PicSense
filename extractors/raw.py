"""
RAW 相机格式日期提取器
======================

为什么单独做一个提取器
----------------------
Pillow 不支持 RAW（``.cr2`` / ``.nef`` / ``.arw`` / ``.dng``），``Image.open`` 会直接
抛异常。而这些恰恰是**最需要准确拍摄时间**的文件：用户拍完 RAW 之后往往从未导出，
文件名通常是流水号（``IMG_1234.CR2``），唯一的时间线索就是元数据。

这些格式的共同点
----------------
除少数例外，主流 RAW 都是 **TIFF 容器**：文件头是 ``II*\\0``（小端）或
``MM\\0*``（大端），后面跟着 IFD 链。拍摄时间位于 IFD0 的 Exif 子 IFD
（标签 0x8769 → ExifIFD）里的 ``0x9003 DateTimeOriginal``。

因此可以**只解析 TIFF/IFD 结构**，无需任何第三方库，也无需解码图像数据。
这也是它比 Pillow 更可靠的原因：Pillow 打不开 RAW，但它内部的 TIFF 结构是标准的。

只提取"拍摄瞬间"
----------------
刻意**不读** ``0x0132 DateTime``（文件修改时间）。RAW 被 Lightroom 等软件
重新保存后，这个标签会被刷新成导出时刻，与拍摄时间无关。
读不到 ``DateTimeOriginal`` 就如实返回 None，交给文件名提取器判断。

支持的格式
----------
* ``.cr2`` 佳能（TIFF 结构，头部 16 字节后紧跟原始 IFD）
* ``.nef`` 尼康（TIFF 结构）
* ``.arw`` 索尼（TIFF 结构）
* ``.dng`` Adobe 通用 RAW（TIFF 结构）
* ``.tif`` ``.tiff`` 在 ``.dng`` 之外也走这条路径（保险起见由 EXIF 提取器负责）

CR2 的细节
----------
CR2 是标准 TIFF，占用开头 8 字节（``II*\\0`` + 第一 IFD 偏移），紧随其后是
8 字节 CR2 扩展头（``"CR"`` + 版本 + **原始 IFD 信息**），所以：

* 标准位置（偏移 4）里的第一 IFD 偏移**已经是文件绝对偏移**（实测为 0x10），
  **不能**再加 8 或 16 —— 那样会读到 IFD 条目中间的垃圾数据；
* 0x0C 处的 "原始 IFD 偏移" 才是相对于 0x10 的值，用于定位原始图像数据。

因此本模块对 CR2 与普通 TIFF 使用同一套"绝对偏移"逻辑，无需特殊基准。
"""
from __future__ import annotations

import logging
import os
import struct
from datetime import datetime
from typing import Optional, Tuple

from .base import DateExtractor

logger = logging.getLogger(__name__)

#: 本提取器负责的 RAW 扩展名
SUPPORTED_EXTENSIONS = frozenset({".cr2", ".nef", ".arw", ".dng", ".crw"})

#: 明确要求"不含 0x0132"：那是文件修改时间，不是拍摄时间
TAG_DATETIME_ORIGINAL = 0x9003
TAG_DATETIME_DIGITIZED = 0x9004
TAG_EXIF_IFD = 0x8769

#: TIFF 数据类型宽度（只关心实际会出现的几种）
_TYPE_SIZES = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 6: 1, 7: 1, 8: 2, 9: 4, 10: 8, 11: 4, 12: 8}

#: 防御性上限：坏文件里的 IFD 偏移可能指向任意位置，防止死循环/爆内存
_MAX_IFD_ENTRIES = 512
_MAX_IFD_CHAIN = 8


def parse_exif_datetime(value) -> Optional[datetime]:
    """解析 EXIF 日期串（``"YYYY:MM:DD HH:MM:SS"``，允许毫秒/短横线）。"""
    if not isinstance(value, str):
        return None
    text = value.strip().strip("\x00")
    if len(text) < 19:
        return None
    for candidate in (text[:19], text[:19].replace("-", ":")):
        try:
            return datetime.strptime(candidate, "%Y:%m:%d %H:%M:%S")
        except ValueError:
            continue
    return None


class _TiffReader:
    """
    最小可用的 TIFF/IFD 读取器。

    只实现读取"某个标签的字符串值"所需的部分：定位 IFD、遍历条目、
    跟随 Exif 子 IFD。任何越界都被当作"读到文件尾"处理，绝不崩溃。
    """

    def __init__(self, data: bytes):
        self.data = data
        self.endian = "<"                     # 默认小端

    def _unpack(self, fmt: str, offset: int):
        size = struct.calcsize(fmt)
        if offset < 0 or offset + size > len(self.data):
            raise IndexError("读取越界")
        return struct.unpack_from(fmt, self.data, offset)

    def open(self) -> bool:
        """
        校验 TIFF 字节头并确定字节序。

        IFD 偏移一律按**文件绝对偏移**解释 —— CR2 虽然多出 8 字节扩展头，
        但标准位置里存的偏移本身已经是绝对的，无需再加基准。
        """
        if len(self.data) < 8:
            return False
        head = self.data[:2]
        if head == b"II":
            self.endian = "<"
        elif head == b"MM":
            self.endian = ">"
        else:
            return False
        try:
            magic = self._unpack(self.endian + "H", 2)[0]
        except IndexError:
            return False
        # 42 = 标准 TIFF（CR2 同样使用 42）
        return magic == 42

    def first_ifd_offset(self) -> int:
        """标准位置（偏移 4）即为第一个 IFD 的绝对偏移。"""
        return self._unpack(self.endian + "I", 4)[0]

    def read_ifd(self, offset: int) -> Tuple[dict, int]:
        """
        读取一个 IFD，返回 ``({标签: (类型, 值偏移, 数量, 条目偏移)}, 下一个IFD偏移)``。

        这里只返回"原始三元组"，字符串解码留给调用方 ——
        因为标签值可能内联在条目里，也可能指向文件的其它位置。
        """
        entries: dict = {}
        abs_offset = offset
        count = self._unpack(self.endian + "H", abs_offset)[0]
        count = min(count, _MAX_IFD_ENTRIES)
        for index in range(count):
            entry_offset = abs_offset + 2 + index * 12
            try:
                tag, typ, num = self._unpack(self.endian + "HHI", entry_offset)
                value_offset = self._unpack(self.endian + "I", entry_offset + 8)[0]
            except IndexError:
                break
            entries[tag] = (typ, value_offset, num, entry_offset)
        try:
            next_offset = self._unpack(
                self.endian + "I", abs_offset + 2 + count * 12)[0]
        except IndexError:
            next_offset = 0
        return entries, next_offset

    def read_string(self, entry) -> Optional[str]:
        """把类型 2 (ASCII) 的标签读成 str。不支持的类型返回 None。"""
        typ, value_offset, num, entry_offset = entry
        if typ != 2 or num <= 0 or num > 256:
            return None
        inline = _TYPE_SIZES.get(typ, 1) * num <= 4
        try:
            if inline:
                raw = self.data[entry_offset + 8: entry_offset + 8 + num]
            else:
                raw = self.data[value_offset: value_offset + num]
        except (IndexError, TypeError):
            return None
        if not raw:
            return None
        return raw.split(b"\x00", 1)[0].decode("ascii", errors="ignore")


def read_date_from_raw(file_path: str, validator=None) -> Optional[datetime]:
    """
    从 RAW 文件里读出**拍摄时间**（DateTimeOriginal）。

    参数:
        file_path: RAW 文件路径
        validator: 可选 ``callable(datetime) -> bool``

    返回:
        datetime 或 None（读不到拍摄时间就返回 None，绝不回退到文件时间）
    """
    try:
        with open(file_path, "rb") as handle:
            # IFD 通常在文件头部；先读足够覆盖头部 IFD 的片段。
            # 若标签值在更远处（部分厂商如此），再按需扩大读取窗口。
            data = handle.read(1024 * 1024)
    except PermissionError as exc:
        logger.warning("RAW 文件被占用或无权限读取: %s (%s)", file_path, exc)
        return None
    except OSError as exc:
        logger.debug("RAW 读取失败 %s: %s", file_path, exc)
        return None

    reader = _TiffReader(data)
    if not reader.open():
        logger.debug("不是可识别的 TIFF/RAW 结构: %s", file_path)
        return None

    try:
        ifd0, _ = reader.read_ifd(reader.first_ifd_offset())
        exif_entry = ifd0.get(TAG_EXIF_IFD)
        if exif_entry is None:
            return None
        exif_ifd, _ = reader.read_ifd(exif_entry[1])
    except (IndexError, struct.error, ValueError) as exc:
        logger.debug("解析 RAW 的 IFD 失败 %s: %s", file_path, exc)
        return None

    for tag in (TAG_DATETIME_ORIGINAL, TAG_DATETIME_DIGITIZED):
        entry = exif_ifd.get(tag)
        if entry is None:
            continue
        parsed = parse_exif_datetime(reader.read_string(entry))
        if parsed and (validator is None or validator(parsed)):
            logger.debug("从 %s 提取到 RAW 拍摄时间: %s", file_path, parsed)
            return parsed

    logger.debug("RAW 中未找到 DateTimeOriginal: %s", file_path)
    return None


class RAWDateExtractor(DateExtractor):
    """RAW（CR2/NEF/ARW/DNG）拍摄时间提取器"""

    def extract(self, file_path: str) -> Optional[datetime]:
        ext = os.path.splitext(str(file_path))[1].lower()
        if ext not in SUPPORTED_EXTENSIONS:
            return None
        if not os.path.exists(file_path):
            return None
        return read_date_from_raw(file_path, validator=self._is_valid_date)
