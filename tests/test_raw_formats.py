"""
RAW / 图片格式提取器测试
========================

覆盖四件事：

1. **RAW 能读出拍摄时间**（Pillow 打不开 RAW，必须自己解析 TIFF/IFD）
2. **绝不提取"文件修改时间"**（306 DateTime / mtime 都不是拍摄时刻）
3. 只认 ``DateTimeOriginal``，读不到就如实返回 None
4. HEIF / RAW 提取器必须真的被创建（否则等于没有）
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

from extractors.raw import read_date_from_raw, parse_exif_datetime
from extractors.exif import DATE_TAG_IDS as EXIF_TAGS
from extractors.heif import DATE_TAG_IDS as HEIF_TAGS


def build_tiff(datetime_original=None, datetime_value=None, big_endian=False) -> bytes:
    """
    构造一个最小但结构正确的 TIFF。

    布局：
        0x00  头（II*\\0 / MM\\0*...）
        0x08  IFD0：两个条目（0x8769 → ExifIFD，0x0132 DateTime）
               + 指向 ExifIFD 的 next 偏移
        ...   ExifIFD：DateTimeOriginal / DateTimeDigitized
        ...   字符串数据区
    """
    endian = ">" if big_endian else "<"
    head = b"MM\x00*" if big_endian else b"II*\x00"

    datetime_value = datetime_value or "2020:01:01 00:00:00"
    dt_bytes = datetime_value.encode("ascii") + b"\x00"
    dto_bytes = (datetime_original or "").encode("ascii") + b"\x00"

    ifd0_off = 8
    entries_ifd0 = 2 if datetime_original is not None else 1
    ifd0_size = 2 + entries_ifd0 * 12 + 4
    exif_off = ifd0_off + ifd0_size

    # 只放 DateTimeOriginal 一个条目
    exif_entries = 1
    exif_size = 2 + exif_entries * 12 + 4

    data_start = exif_off + exif_size
    dto_off = data_start
    dt_off = dto_off + len(dto_bytes)

    # ---- IFD0 ----
    out = bytearray()
    out += head
    out += struct.pack(endian + "I", ifd0_off)

    assert len(out) == ifd0_off
    out += struct.pack(endian + "H", entries_ifd0)
    out += struct.pack(endian + "HHI", 0x8769, 4, 1)
    out += struct.pack(endian + "I", exif_off)
    if datetime_original is not None:
        # 0x0132 DateTime —— 必须被忽略
        out += struct.pack(endian + "HHI", 0x0132, 2, len(dt_bytes))
        out += struct.pack(endian + "I", dt_off)
    out += struct.pack(endian + "I", 0)

    # ---- ExifIFD ----
    assert len(out) == exif_off
    out += struct.pack(endian + "H", exif_entries)
    if datetime_original is not None:
        out += struct.pack(endian + "HHI", 0x9003, 2, len(dto_bytes))
        out += struct.pack(endian + "I", dto_off)
    out += struct.pack(endian + "I", 0)

    out += b"\x00" * (data_start - len(out))
    if datetime_original is not None:
        out += dto_bytes
    out += dt_bytes
    return bytes(out)


class TestRawExtraction(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="bp_raw_")
        self.tmp = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def _write(self, name, data):
        p = self.tmp / name
        p.write_bytes(data)
        return str(p)

    def test_cr2_extracts_datetime_original(self):
        p = self._write("a.CR2", build_tiff("2021:05:20 08:30:00"))
        self.assertEqual(read_date_from_raw(p), datetime(2021, 5, 20, 8, 30))

    def test_big_endian_tiff_supported(self):
        """部分厂商写大端 TIFF，必须一样能读。"""
        p = self._write("a.NEF", build_tiff("2019:11:02 14:05:09", big_endian=True))
        self.assertEqual(read_date_from_raw(p), datetime(2019, 11, 2, 14, 5, 9))

    def test_datetime_tag_is_ignored(self):
        """
        0x0132 DateTime 是"文件修改时间"，绝不能当成拍摄时间。

        构造一个只有 DateTime、没有 DateTimeOriginal 的文件 → 必须返回 None。
        """
        p = self._write("b.CR2", build_tiff(None, datetime_value="2030:12:31 23:59:59"))
        self.assertIsNone(read_date_from_raw(p),
                          "读不到 DateTimeOriginal 时必须返回 None，不能退回 DateTime")

    def test_not_a_tiff_returns_none(self):
        p = self._write("c.CR2", b"not a raw file at all")
        self.assertIsNone(read_date_from_raw(p))

    def test_missing_file_returns_none(self):
        self.assertIsNone(read_date_from_raw(str(self.tmp / "nope.CR2")))

    def test_never_falls_back_to_mtime(self):
        """文件系统时间不是拍摄时间，任何情况下都不能被返回。"""
        p = self._write("d.CR2", build_tiff(None))
        os.utime(p, (1700000000, 1700000000))
        self.assertIsNone(read_date_from_raw(p))

    def test_parse_exif_datetime_variants(self):
        self.assertEqual(parse_exif_datetime("2023:03:15 12:30:45"),
                         datetime(2023, 3, 15, 12, 30, 45))
        self.assertEqual(parse_exif_datetime("2023:03:15 12:30:45.123"),
                         datetime(2023, 3, 15, 12, 30, 45))
        self.assertIsNone(parse_exif_datetime("garbage"))


class TestNoFileTimeTags(unittest.TestCase):
    """
    回归：所有 EXIF 标签清单都不得包含 306 (DateTime)。

    306 的语义是"文件最后修改时间"，一次重写就会刷新，
    与拍摄时刻无关；把它当候选等于把整批文件推向导出时刻。
    """

    def test_exif_tags_exclude_datetime(self):
        self.assertNotIn(306, EXIF_TAGS, "EXIFDateExtractor 不得读取 DateTime(306)")

    def test_heif_tags_exclude_datetime(self):
        self.assertNotIn(306, HEIF_TAGS, "HEIFDateExtractor 不得读取 DateTime(306)")

    def test_exif_tags_include_original(self):
        self.assertIn(36867, EXIF_TAGS)
        self.assertIn(36867, HEIF_TAGS)


class TestExifSubIfd(unittest.TestCase):
    """
    回归：DateTimeOriginal 在 **Exif 子 IFD(0x8769)** 里，不在 IFD0。

    ``img.getexif()`` 只返回 IFD0。真实相机 JPEG（例如佳能 IMG_xxxx.JPG）
    的 IFD0 里只有 ``306 DateTime``，拍摄时间在子 IFD 里。

    旧实现只查 IFD0，因此**读不到任何真实相机照片的拍摄时间**；它之所以
    "看起来能用"，是因为当时标签表里还留着 306（值恰好与拍摄时间相同）。
    删除 306 后整批相机 JPEG 立刻变成"无法识别"，这个 bug 才暴露。
    """

    def test_iter_exif_dicts_yields_root_and_sub_ifd(self):
        from extractors.exif import _iter_exif_dicts, EXIF_SUB_IFD_TAG

        class FakeExif(dict):
            def get_ifd(self, tag):
                assert tag == EXIF_SUB_IFD_TAG
                return {36867: "2026:10:02 11:17:02"}

        ifds = list(_iter_exif_dicts(FakeExif({306: "2030:01:01 00:00:00"})))
        self.assertEqual(len(ifds), 2, "必须同时产出 IFD0 与 Exif 子 IFD")
        # IFD0 里没有拍摄时间
        self.assertIsNone(ifds[0].get(36867))
        # 子 IFD 里才有
        self.assertEqual(ifds[1].get(36867), "2026:10:02 11:17:02")

    def test_sub_ifd_missing_does_not_crash(self):
        from extractors.exif import _iter_exif_dicts

        class NoSubIfd(dict):
            def get_ifd(self, tag):
                raise KeyError(tag)

        ifds = list(_iter_exif_dicts(NoSubIfd({306: "2030:01:01 00:00:00"})))
        self.assertEqual(len(ifds), 1, "没有子 IFD 时应只返回 IFD0，且不抛异常")

    def test_real_jpeg_with_sub_ifd_is_read(self):
        """
        端到端：构造一张**只有子 IFD 带 DateTimeOriginal** 的 JPEG。

        模拟真实相机文件（IFD0 只有 306，拍摄时间在 0x8769 子 IFD）。
        """
        try:
            from PIL import Image
        except ImportError:  # pragma: no cover
            self.skipTest("Pillow 不可用")

        from extractors.exif import read_date_from_exif

        tmpdir = tempfile.mkdtemp(prefix="bp_subifd_")
        path = os.path.join(tmpdir, "cam.JPG")
        img = Image.new("RGB", (8, 8), "red")
        exif = img.getexif()
        exif[306] = "2030:12:31 23:59:59"           # IFD0：文件修改时间（必须被忽略）
        exif_ifd = exif.get_ifd(0x8769)
        exif_ifd[36867] = "2021:05:20 08:30:00"     # 子 IFD：真正的拍摄时间
        img.save(path, exif=exif)

        result = read_date_from_exif(path)
        self.assertEqual(result, datetime(2021, 5, 20, 8, 30),
                         "必须从 Exif 子 IFD 读出拍摄时间，而不是 IFD0 的 306")


class TestExtractorsAreRegistered(unittest.TestCase):
    """提取器只由配置列表创建：没进默认配置 = 永远不会运行。"""

    def test_default_config_builds_heif_and_raw(self):
        from core.organizer import default_extractors_config
        from extractors.factory import ExtractorFactory

        names = {c["name"] for c in default_extractors_config()}
        self.assertIn("HEIFDateExtractor", names)
        self.assertIn("RAWDateExtractor", names)

        extractors = ExtractorFactory.create_extractors(default_extractors_config())
        built = {e.name for e in extractors}
        self.assertIn("RAWDateExtractor", built)
        self.assertIn("HEIFDateExtractor", built)


class TestAviFIsCovered(unittest.TestCase):
    def test_avif_in_supported_extensions(self):
        from extractors.exif import SUPPORTED_EXTENSIONS

        self.assertIn(".avif", SUPPORTED_EXTENSIONS)


if __name__ == "__main__":
    unittest.main(verbosity=2)
