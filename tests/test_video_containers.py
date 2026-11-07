"""
多容器视频提取测试（MKV / AVI / WMV / 无时间容器）
================================================

HEVC(H.265) 是**视频编码**不是容器，装在 MP4/MOV/MKV/TS 里，
读 ``mvhd`` 与编码无关 —— 所以现有 MP4 解析天然覆盖 HEVC，
不需要单独实现。这里验证其余容器格式。
"""
import os
import struct
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

from extractors import sniffer
from extractors.video import VideoDateExtractor, read_video_date
from extractors.video_containers import (ASF_EPOCH, MKV_EPOCH, read_asf_date,
                                         read_avi_date, read_mkv_date)


def build_mkv(dt: datetime) -> bytes:
    """EBML header + Segment/Info/DateUTC。"""
    nanos = int((dt - MKV_EPOCH).total_seconds() * 1_000_000_000)
    dateutc = b"\x44\x61" + b"\x88" + struct.pack(">q", nanos)
    info = b"\x15\x49\xa9\x66" + b"\x8E" + dateutc
    seg = b"\x18\x53\x80\x67" + b"\xFF" + info
    return b"\x1a\x45\xdf\xa3" + b"\x80" + seg


def build_avi(datestr: str) -> bytes:
    raw = datestr.encode() + b"\x00"
    idit = b"IDIT" + struct.pack("<I", len(raw)) + raw
    info = b"INFO" + idit
    lst = b"LIST" + struct.pack("<I", len(info)) + info
    body = b"AVI " + lst
    return b"RIFF" + struct.pack("<I", len(body)) + body


def build_asf(dt: datetime) -> bytes:
    ticks = int((dt - ASF_EPOCH).total_seconds() * 10_000_000)
    guid = b"\x30\x26\xb2\x75\x8e\x66\xcf\x11\xa6\xd9\x00\xaa\x00\x62\xce\x6c"
    header = bytearray(56)
    header[0:16] = guid
    struct.pack_into("<Q", header, 48, ticks)
    return bytes(header)


class TestVideoContainers(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="bp_vid_")
        self.tmp = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def _write(self, name: str, data: bytes) -> str:
        p = self.tmp / name
        p.write_bytes(data)
        return str(p)

    def test_mkv_dateutc(self):
        target = datetime(2022, 3, 15, 10, 30)
        p = self._write("a.mkv", build_mkv(target))
        self.assertEqual(read_mkv_date(p), target)
        self.assertEqual(sniffer.sniff_file(p).family, sniffer.MKV)

    def test_mkv_date_before_2001(self):
        """DateUTC 是有符号数，能表示 2001 年以前。"""
        target = datetime(1998, 6, 1, 9, 0)
        p = self._write("old.mkv", build_mkv(target))
        self.assertEqual(read_mkv_date(p), target)

    def test_webm_uses_same_parser(self):
        target = datetime(2023, 1, 2, 3, 4)
        p = self._write("a.webm", build_mkv(target))
        self.assertEqual(read_mkv_date(p), target)

    def test_avi_idit(self):
        p = self._write("a.avi", build_avi("2021-07-08 12:53:36"))
        self.assertEqual(read_avi_date(p), datetime(2021, 7, 8, 12, 53, 36))
        self.assertEqual(sniffer.sniff_file(p).family, sniffer.AVI)

    def test_avi_date_only(self):
        p = self._write("b.avi", build_avi("2020-02-29"))
        self.assertEqual(read_avi_date(p), datetime(2020, 2, 29))

    def test_wmv_asf_creation_date(self):
        target = datetime(2020, 5, 1, 18, 0)
        p = self._write("a.wmv", build_asf(target))
        self.assertEqual(read_asf_date(p), target)
        self.assertEqual(sniffer.sniff_file(p).family, sniffer.ASF)

    def test_no_date_containers_return_none(self):
        """TS/MPG/RM/FLV 容器层没有拍摄时间 —— 必须如实返回 None。"""
        cases = {
            ".ts": b"\x47" + b"\x00" * 200,
            ".mpg": b"\x00\x00\x01\xba" + b"\x00" * 100,
            ".rm": b".RMF" + b"\x00" * 100,
            ".flv": b"FLV\x01" + b"\x00" * 100,
        }
        for ext, sig in cases.items():
            with self.subTest(ext=ext):
                p = self._write("x" + ext, sig)
                self.assertIsNone(read_video_date(p))
                # 但格式必须被正确识别（进得了报告）
                self.assertNotEqual(sniffer.sniff_file(p).family, sniffer.UNKNOWN)

    def test_never_uses_mtime(self):
        p = self._write("x.ts", b"\x47" + b"\x00" * 200)
        os.utime(p, (1700000000, 1700000000))
        self.assertIsNone(VideoDateExtractor({"max_years_past": 30}).extract(p))


class TestHevcCoverage(unittest.TestCase):
    """
    HEVC(H.265) 是编码不是容器：装在 MP4 里时由 MP4DateExtractor 处理。

    这两种 ftyp brand 常见于 HEVC 视频，必须被识别为 MP4 族并路由到 MP4 提取器。
    """

    def test_hevc_mp4_brands_are_mp4_family(self):
        for brand in (b"isom", b"mp42", b"mp41", b"iso2"):
            with self.subTest(brand=brand):
                head = b"\x00\x00\x00\x18ftyp" + brand + b"\x00\x00\x00\x00"
                self.assertEqual(sniffer.sniff_bytes(head).family, sniffer.MP4)

    def test_hevc_in_mkv_still_mkv(self):
        self.assertEqual(sniffer.sniff_bytes(b"\x1a\x45\xdf\xa3" + b"\x00" * 8).family,
                         sniffer.MKV)


class TestExtractorRegistered(unittest.TestCase):
    def test_in_default_config(self):
        from core.organizer import default_extractors_config
        names = {c["name"] for c in default_extractors_config()}
        self.assertIn("VideoDateExtractor", names)

    def test_dispatcher_routes_mkv(self):
        from extractors.dispatcher import select_extractors
        chosen = select_extractors(
            sniffer.SniffResult(sniffer.MKV),
            ["VideoDateExtractor", "MP4DateExtractor",
             "RAWDateExtractor", "FileNameDateExtractor"])
        self.assertIn("VideoDateExtractor", chosen)
        self.assertNotIn("MP4DateExtractor", chosen)


if __name__ == "__main__":
    unittest.main(verbosity=2)
