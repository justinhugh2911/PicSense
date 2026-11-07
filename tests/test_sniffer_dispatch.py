"""
字节头嗅探 + 任务派发 测试
==========================

核心承诺：
1. 靠字节头判断**真实格式**，扩展名可随意撒谎；
2. 只把文件派给**能处理它**的提取器（不让 Pillow 去开 CR2）；
3. 认不出的格式**退回全试**，绝不漏检；
4. 三种异常分开统计：未知 / 后缀不符 / 可能损坏。
"""
import sys
import tempfile
import unittest
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

from extractors import sniffer
from extractors.dispatcher import FormatDispatcher, select_extractors
from extractors.sniffer import SniffResult


class TestSniffBytes(unittest.TestCase):
    """字节头识别：纯函数，不碰磁盘。"""

    def _family(self, head: bytes) -> str:
        return sniffer.sniff_bytes(head).family

    def test_jpeg(self):
        self.assertEqual(self._family(b"\xff\xd8\xff\xe0\x00\x10JFIF"), sniffer.JPEG)
        self.assertEqual(self._family(b"\xff\xd8\xff\xdb"), sniffer.JPEG)

    def test_png(self):
        self.assertEqual(self._family(b"\x89PNG\r\n\x1a\n"), sniffer.PNG)

    def test_gif(self):
        self.assertEqual(self._family(b"GIF87a..."), sniffer.GIF)
        self.assertEqual(self._family(b"GIF89a..."), sniffer.GIF)

    def test_bmp(self):
        self.assertEqual(self._family(b"BM\x00\x00"), sniffer.BMP)

    def test_tiff_family(self):
        # 普通 TIFF
        self.assertEqual(self._family(b"II*\x00\x08\x00\x00\x00"), sniffer.TIFF)
        self.assertEqual(self._family(b"MM\x00*\x00\x00\x00\x08"), sniffer.TIFF)
        # CR2：TIFF 头 + 偏移 8 处 "CR"
        cr2 = b"II*\x00\x10\x00\x00\x00CR\x02\x00" + b"\x00" * 10
        self.assertEqual(self._family(cr2), sniffer.RAW_CR2)

    def test_webp_vs_avi(self):
        self.assertEqual(self._family(b"RIFF\x00\x00\x00\x00WEBPVP8 "), sniffer.WEBP)
        self.assertEqual(self._family(b"RIFF\x00\x00\x00\x00AVI LIST"), sniffer.AVI)

    def test_isobmff_brands(self):
        """HEIC / AVIF / MP4 都以 ....ftyp 开头，靠 brand 区分。"""
        def ftyp(brand: bytes) -> bytes:
            return b"\x00\x00\x00\x18ftyp" + brand + b"\x00\x00\x00\x00"

        self.assertEqual(self._family(ftyp(b"heic")), sniffer.HEIF)
        self.assertEqual(self._family(ftyp(b"mif1")), sniffer.HEIF)
        self.assertEqual(self._family(ftyp(b"avif")), sniffer.AVIF)
        self.assertEqual(self._family(ftyp(b"isom")), sniffer.MP4)
        self.assertEqual(self._family(ftyp(b"mp42")), sniffer.MP4)
        self.assertEqual(self._family(ftyp(b"qt  ")), sniffer.MP4)

    def test_matroska_and_asf(self):
        self.assertEqual(self._family(b"\x1aE\xdf\xa3..."), sniffer.MKV)
        self.assertEqual(self._family(b"\x30\x26\xb2\x75\x8e\x66\xcf\x11"), sniffer.ASF)

    def test_psd_and_ico(self):
        self.assertEqual(self._family(b"8BPS\x00\x01"), sniffer.PSD)
        self.assertEqual(self._family(b"\x00\x00\x01\x00\x01\x00"), sniffer.ICO)

    def test_unknown(self):
        self.assertEqual(self._family(b"random garbage data"), sniffer.UNKNOWN)
        self.assertEqual(self._family(b""), sniffer.UNKNOWN)


class TestExtensionCompare(unittest.TestCase):
    """后缀与内容的关系：match / mismatch / corrupt / unknown。"""

    def test_match(self):
        sniffed = SniffResult(sniffer.JPEG)
        self.assertEqual(sniffer.compare_with_extension("a.jpg", sniffed), "match")
        # .jpeg 属于同一族
        self.assertEqual(sniffer.compare_with_extension("a.jpeg", sniffed), "match")

    def test_mismatch(self):
        """扩展名撒谎：.jpg 里装的其实是 PNG。"""
        sniffed = SniffResult(sniffer.PNG)
        self.assertEqual(sniffer.compare_with_extension("a.jpg", sniffed), "mismatch")

    def test_corrupt(self):
        """.jpg 但内容认不出来 —— 可能是损坏文件。"""
        sniffed = SniffResult(sniffer.UNKNOWN)
        self.assertEqual(sniffer.compare_with_extension("a.jpg", sniffed), "corrupt")

    def test_unknown(self):
        """扩展名不常见 + 内容也认不出 = 真的是未知格式。"""
        sniffed = SniffResult(sniffer.UNKNOWN)
        self.assertEqual(sniffer.compare_with_extension("a.xyz", sniffed), "unknown")


class TestDispatcher(unittest.TestCase):
    """任务分配：只派给能处理该格式的提取器。"""

    ALL = ["EXIFDateExtractor", "HEIFDateExtractor", "RAWDateExtractor",
           "ExifToolDateExtractor", "FileNameDateExtractor",
           "FileSystemDateExtractor"]

    def test_jpeg_does_not_get_raw_extractor(self):
        chosen = select_extractors(SniffResult(sniffer.JPEG), self.ALL)
        self.assertIn("EXIFDateExtractor", chosen)
        self.assertNotIn("RAWDateExtractor", chosen, "普通图片不该走 RAW 解析")
        self.assertNotIn("HEIFDateExtractor", chosen)

    def test_cr2_does_not_get_pillow_extractor(self):
        chosen = select_extractors(SniffResult(sniffer.RAW_CR2), self.ALL)
        self.assertIn("RAWDateExtractor", chosen)
        self.assertNotIn("EXIFDateExtractor", chosen,
                         "Pillow 打不开 RAW，派给它纯属浪费")

    def test_heic_gets_heif_extractor(self):
        chosen = select_extractors(SniffResult(sniffer.HEIF), self.ALL)
        self.assertIn("HEIFDateExtractor", chosen)
        self.assertNotIn("RAWDateExtractor", chosen)

    def test_video_gets_container_extractor(self):
        chosen = select_extractors(SniffResult(sniffer.MP4), self.ALL)
        self.assertIn("ExifToolDateExtractor", chosen)

    def test_filename_always_runs(self):
        for family in (sniffer.JPEG, sniffer.RAW_CR2, sniffer.MP4, sniffer.UNKNOWN):
            chosen = select_extractors(SniffResult(family), self.ALL)
            self.assertIn("FileNameDateExtractor", chosen,
                          f"{family}: 文件名提取只依赖名字，任何格式都该参与")

    def test_unknown_falls_back_to_all(self):
        """认不出的格式必须全试 —— 宁可浪费也不能漏检。"""
        chosen = select_extractors(SniffResult(sniffer.UNKNOWN), self.ALL)
        self.assertEqual(set(chosen), set(self.ALL))

    def test_dispatcher_can_be_disabled(self):
        dispatcher = FormatDispatcher(enabled=False)
        _, chosen = dispatcher.plan("whatever.jpg", self.ALL)
        self.assertEqual(set(chosen), set(self.ALL),
                         "关闭派发后应退回旧行为：所有提取器都跑")


class TestSniffRealFiles(unittest.TestCase):
    """在真实文件上验证：CR2 必须被认成 CR2 而不是普通 TIFF。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="bp_sniff_")
        self.tmp = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_fake_cr2_detected(self):
        # TIFF 头 + CR2 标识（结构上足以让嗅探器识别）
        data = b"II*\x00\x10\x00\x00\x00CR\x02\x00" + b"\x00" * 64
        p = self.tmp / "x.CR2"
        p.write_bytes(data)
        self.assertEqual(sniffer.sniff_file(str(p)).family, sniffer.RAW_CR2)

    def test_renamed_jpeg_still_detected(self):
        """把 JPEG 改名成 .dat，字节头依然能认出它是 JPEG。"""
        p = self.tmp / "photo.dat"
        p.write_bytes(b"\xff\xd8\xff\xe0\x00\x10JFIF" + b"\x00" * 32)
        sniffed = sniffer.sniff_file(str(p))
        self.assertEqual(sniffed.family, sniffer.JPEG)
        self.assertEqual(sniffer.compare_with_extension(str(p), sniffed), "match")


if __name__ == "__main__":
    unittest.main(verbosity=2)
