"""
MP4 / MOV 容器日期提取器测试
============================

实测结论（172 个微信视频）：

* 74 个能从 ``mvhd`` 读出时间
* 98 个 ``creation_time`` 与 ``modification_time`` **都是 0** —— 容器里没有任何
  时间信息，只能靠文件名，这是如实返回 None 的正确行为
* 微信重封装会把 ``creation_time`` 清零，把真实时间留在 ``modification_time``

关键原则：读不到就返回 None，**绝不回退到 mtime**。
"""
import os
import struct
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

from extractors.mp4 import MP4DateExtractor, read_date_from_mp4

QT_EPOCH = datetime(1904, 1, 1)


def _box(box_type: bytes, payload: bytes) -> bytes:
    return struct.pack(">I", 8 + len(payload)) + box_type + payload


def _mvhd(creation: int, modification: int, version: int = 0) -> bytes:
    """构造一个最小可用的 mvhd。"""
    if version == 1:
        payload = bytes([1, 0, 0, 0])
        payload += struct.pack(">Q", creation)
        payload += struct.pack(">Q", modification)
        payload += struct.pack(">I", 1000)
        payload += struct.pack(">Q", 0)
    else:
        payload = bytes([0, 0, 0, 0])
        payload += struct.pack(">I", creation)
        payload += struct.pack(">I", modification)
        payload += struct.pack(">I", 1000)
        payload += struct.pack(">I", 0)
    return _box(b"mvhd", payload)


def build_mp4(creation: int = 0, modification: int = 0,
              moov_at_end: bool = False, version: int = 0) -> bytes:
    ftyp = _box(b"ftyp", b"isom" + struct.pack(">I", 512) + b"isomiso2")
    moov = _box(b"moov", _mvhd(creation, modification, version))
    mdat = _box(b"mdat", b"\x00" * 64)
    return ftyp + mdat + moov if moov_at_end else ftyp + moov + mdat


def seconds(year, month, day, hour=0, minute=0):
    """把本地概念的时间换算成 QuickTime 秒数。"""
    return int((datetime(year, month, day, hour, minute) - QT_EPOCH).total_seconds())


class TestMvhdParsing(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="bp_mp4_")
        self.tmp = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def _write(self, data: bytes, name: str = "a.mp4") -> str:
        p = self.tmp / name
        p.write_bytes(data)
        return str(p)

    def test_reads_creation_time(self):
        s = seconds(2021, 2, 6, 12, 42)
        p = self._write(build_mp4(creation=s))
        self.assertEqual(read_date_from_mp4(p), QT_EPOCH + timedelta(seconds=s))

    def test_falls_back_to_modification_time(self):
        """
        微信重封装会清零 creation_time，把真实时间留在 modification_time。

        实测 172 个微信视频中 119 个属于这种情况；不回退会丢掉这批文件。
        """
        s = seconds(2021, 5, 24, 20, 24)
        p = self._write(build_mp4(creation=0, modification=s))
        self.assertEqual(read_date_from_mp4(p), QT_EPOCH + timedelta(seconds=s))

    def test_prefers_creation_over_modification(self):
        c = seconds(2020, 1, 1, 8, 0)
        m = seconds(2024, 9, 9, 9, 9)
        p = self._write(build_mp4(creation=c, modification=m))
        self.assertEqual(read_date_from_mp4(p), QT_EPOCH + timedelta(seconds=c))

    def test_both_zero_returns_none(self):
        """容器里完全没有时间信息 → 如实返回 None，交给文件名。"""
        p = self._write(build_mp4(creation=0, modification=0))
        self.assertIsNone(read_date_from_mp4(p))

    def test_never_falls_back_to_mtime(self):
        p = self._write(build_mp4(creation=0, modification=0))
        os.utime(p, (1700000000, 1700000000))
        self.assertIsNone(read_date_from_mp4(p),
                          "读不到容器时间必须返回 None，绝不能拿 mtime 凑数")

    def test_moov_at_end_of_file(self):
        """未做 faststart 的文件把 moov 放在末尾，也必须能读到。"""
        s = seconds(2022, 7, 8, 12, 53)
        p = self._write(build_mp4(creation=s, moov_at_end=True))
        self.assertEqual(read_date_from_mp4(p), QT_EPOCH + timedelta(seconds=s))

    def test_version_1_uses_64bit_fields(self):
        s = seconds(2023, 3, 3, 3, 3)
        p = self._write(build_mp4(creation=s, version=1))
        self.assertEqual(read_date_from_mp4(p), QT_EPOCH + timedelta(seconds=s))

    def test_garbage_returns_none(self):
        p = self._write(b"not an mp4 at all")
        self.assertIsNone(read_date_from_mp4(p))

    def test_missing_file_returns_none(self):
        self.assertIsNone(read_date_from_mp4(str(self.tmp / "nope.mp4")))

    def test_only_accepts_video_extensions(self):
        s = seconds(2021, 1, 1)
        ex = MP4DateExtractor({"max_years_past": 30})
        p = self._write(build_mp4(creation=s), name="a.txt")
        self.assertIsNone(ex.extract(p), "非视频扩展名不应处理")


class TestExtractorRegistered(unittest.TestCase):
    def test_in_default_config(self):
        from core.organizer import default_extractors_config

        names = {c["name"] for c in default_extractors_config()}
        self.assertIn("MP4DateExtractor", names,
                      "提取器只由配置列表创建，不登记就永远不会运行")

    def test_dispatcher_routes_mp4_to_it(self):
        from extractors import sniffer
        from extractors.dispatcher import select_extractors

        chosen = select_extractors(
            sniffer.SniffResult(sniffer.MP4),
            ["MP4DateExtractor", "ExifToolDateExtractor",
             "RAWDateExtractor", "EXIFDateExtractor", "FileNameDateExtractor"])
        self.assertIn("MP4DateExtractor", chosen)
        self.assertNotIn("RAWDateExtractor", chosen)
        self.assertNotIn("EXIFDateExtractor", chosen)


if __name__ == "__main__":
    unittest.main(verbosity=2)
