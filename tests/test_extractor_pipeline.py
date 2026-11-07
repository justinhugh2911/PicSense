"""
提取器筛选逻辑的可靠性测试
==========================

这一组用例回答的是"**日期识别到底可不可信**"，而不是"代码能不能跑"：

1. 拍摄元数据（EXIF）必须优先于文件名猜测 —— 改名过的照片不能被文件名里的
   数字覆盖真实拍摄时间
2. 没有元数据时必须**如实失败**，不能偷偷用文件修改时间糊弄过去
3. 提取器之间出现分歧时要留下可复核的冲突记录
4. 日期范围（过去年数 / 未来缓冲）按天生效，不按"年"近似
5. 扩展名大小写、`scan_all_files` 开关的行为必须可预期
"""

import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

from core.organizer import MediaOrganizer
from infra.config import ConfigManager

try:
    from PIL import Image
    HAS_PIL = True
except ImportError:  # pragma: no cover
    HAS_PIL = False

EXIF_DATE_TAG = 36867  # DateTimeOriginal


def make_jpeg(path: Path, exif_date: str = None) -> Path:
    """生成一张（可选带 EXIF 拍摄时间的）小 JPEG。"""
    image = Image.new("RGB", (8, 8), "red")
    if exif_date:
        exif = Image.Exif()
        exif[EXIF_DATE_TAG] = exif_date
        image.save(path, exif=exif)
    else:
        image.save(path)
    return path


class ExtractorPipelineBase(unittest.TestCase):
    extractors: list = None
    scan_all: bool = False

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.src = self.tmp / "src"
        self.out = self.tmp / "out"
        self.src.mkdir()
        self.out.mkdir()
        self.config = {
            "source_dir": str(self.src),
            "output_dir": str(self.out),
            "supported_formats": [".jpg"],
            "progress_interval": 100,
            "file_operation": "copy",
            "exist_action": "skip",
            "use_analysis_cache": False,
            "scan_all_files": self.scan_all,
            "max_years_past": 30,
            "future_date_buffer_days": 0,
            "classification_level": "day",
            "date_extractors": self.extractors or [
                {"name": "EXIFDateExtractor", "enabled": True, "config": {}},
                {"name": "FileNameDateExtractor", "enabled": True, "config": {}},
            ],
        }

    def build(self, **overrides):
        self.config.update(overrides)
        (self.tmp / "config.json").write_text(
            json.dumps(self.config, ensure_ascii=False), encoding="utf-8")
        (self.tmp / "patterns.json").write_text(
            json.dumps({"FileNamePatterns": []}), encoding="utf-8")
        manager = ConfigManager(base_dir=str(self.tmp))
        return MediaOrganizer(
            source_dir=str(self.src),
            output_dir=str(self.out),
            supported_formats=set(self.config["supported_formats"]),
            scan_all_files=self.config.get("scan_all_files", False),
            max_years_past=self.config.get("max_years_past", 30),
            config_manager=manager,
        )

    def recorded_dates(self, organizer) -> dict:
        """把 detail_config 展开成 {文件名: 'YYYY-M-D'}。"""
        result = {}
        for date_section, files in organizer.detail_config.get("files", {}).items():
            for filename in files:
                result[filename] = date_section
        return result


@unittest.skipUnless(HAS_PIL, "需要 Pillow 生成测试图片")
class TestMetadataPriority(ExtractorPipelineBase):
    def test_exif_wins_over_conflicting_filename(self):
        """文件名写 2024，EXIF 写着 2022 —— 必须采信 EXIF。"""
        make_jpeg(self.src / "IMG_20240101_120000.jpg", "2022:03:04 05:06:07")
        organizer = self.build()
        organizer.process_files()

        dates = self.recorded_dates(organizer)
        self.assertEqual(list(dates), ["IMG_20240101_120000.jpg"])
        self.assertEqual(dates["IMG_20240101_120000.jpg"], "2022-3-4",
                         "拍摄元数据必须优先于文件名猜测")
        self.assertEqual(organizer.extractor_usage.get("EXIFDateExtractor"), 1)

    def test_conflict_is_recorded(self):
        make_jpeg(self.src / "IMG_20240101_120000.jpg", "2022:03:04 05:06:07")
        organizer = self.build()
        organizer.process_files()

        self.assertEqual(len(organizer.date_conflicts), 1)
        path, candidates = organizer.date_conflicts[0]
        self.assertTrue(path.endswith("IMG_20240101_120000.jpg"))
        values = {value[:10] for value, _name in candidates}
        self.assertIn("2022-03-04", values)
        self.assertIn("2024-01-01", values)

    def test_no_conflict_when_dates_agree(self):
        """EXIF 与文件名一致时不应误报冲突。"""
        make_jpeg(self.src / "IMG_20220304_050607.jpg", "2022:03:04 05:06:07")
        organizer = self.build()
        organizer.process_files()
        self.assertEqual(organizer.date_conflicts, [])

    def test_filename_used_when_no_exif(self):
        make_jpeg(self.src / "IMG_20200102_030405.jpg")
        organizer = self.build()
        organizer.process_files()
        self.assertEqual(self.recorded_dates(organizer).get("IMG_20200102_030405.jpg"),
                         "2020-1-2")
        self.assertEqual(organizer.extractor_usage.get("FileNameDateExtractor"), 1)

    def test_file_without_metadata_fails_honestly(self):
        """既没有 EXIF 也没有可用文件名 → 必须进失败清单，不能编一个日期出来。"""
        make_jpeg(self.src / "holiday.jpg", "2021:07:08 09:10:11")
        make_jpeg(self.src / "no_meta_at_all.jpg")
        organizer = self.build()
        organizer.process_files()

        dates = self.recorded_dates(organizer)
        self.assertIn("holiday.jpg", dates)
        self.assertNotIn("no_meta_at_all.jpg", dates)
        self.assertIn("no_meta_at_all.jpg", organizer.error_config["Unparsed"])

    def test_filesystem_extractor_opt_in(self):
        """文件系统时间默认关闭；显式启用后才会给"无元数据"的文件兜底。"""
        make_jpeg(self.src / "no_meta.jpg")
        organizer = self.build(date_extractors=[
            {"name": "FileNameDateExtractor", "enabled": True, "config": {}},
            {"name": "FileSystemDateExtractor", "enabled": True, "config": {}},
        ])
        organizer.process_files()
        self.assertIn("no_meta.jpg", self.recorded_dates(organizer))
        self.assertEqual(organizer.extractor_usage.get("FileSystemDateExtractor"), 1)


@unittest.skipUnless(HAS_PIL, "需要 Pillow 生成测试图片")
class TestDateRange(ExtractorPipelineBase):
    def test_too_old_date_rejected(self):
        """超过 max_years_past 的日期必须拒绝（否则会把 1970 年的错误解析写进归档）。"""
        make_jpeg(self.src / "old_19900101_120000.jpg")  # 1990 年
        organizer = self.build(max_years_past=5)
        organizer.process_files()
        self.assertNotIn("old_19900101_120000.jpg", self.recorded_dates(organizer))
        self.assertIn("old_19900101_120000.jpg", organizer.error_config["Unparsed"])

    def test_future_buffer_is_day_granular(self):
        """
        未来日期缓冲按**天**计算。

        旧实现用 ``future_date_buffer_days // 365`` 折算成年：
        设 100 天缓冲会被当成 0 天，未来 100 天的日期仍被判非法。
        """
        future = datetime.now() + timedelta(days=100)
        name = f"IMG_{future.strftime('%Y%m%d_%H%M%S')}.jpg"
        make_jpeg(self.src / name)

        strict = self.build(future_date_buffer_days=0)
        strict.process_files()
        self.assertIn(name, strict.error_config["Unparsed"], "缓冲为 0 时应拒绝未来日期")

        generous = self.build(future_date_buffer_days=200)
        generous.process_files()
        self.assertIn(name, self.recorded_dates(generous), "缓冲 200 天时应接受 100 天后的日期")


class TestScanScope(ExtractorPipelineBase):
    def test_non_media_skipped_by_default(self):
        (self.src / "note.txt").write_text("hello", encoding="utf-8")
        (self.src / "IMG_20200102_030405.jpg").write_bytes(b"x")
        organizer = self.build()
        organizer._get_media_files()  # 只调用扫描
        files = [Path(p).name for p in organizer._get_media_files()]
        self.assertEqual(files, ["IMG_20200102_030405.jpg"])

    def test_scan_all_files_includes_everything(self):
        (self.src / "note.txt").write_text("hello", encoding="utf-8")
        (self.src / "IMG_20200102_030405.jpg").write_bytes(b"x")
        organizer = self.build(scan_all_files=True)
        organizer.scan_all_files = True
        files = [Path(p).name for p in organizer._get_media_files()]
        self.assertIn("note.txt", files)
        self.assertIn("IMG_20200102_030405.jpg", files)

    def test_uppercase_extension_matches(self):
        """配置里写 .JPG 也必须匹配 .jpg 文件（扩展名比较统一小写）。"""
        (self.src / "IMG_20200102_030405.JPG").write_bytes(b"x")
        organizer = self.build(supported_formats=[".JPG"])
        organizer.supported_formats = {".jpg"}
        files = [Path(p).name for p in organizer._get_media_files()]
        self.assertEqual(files, ["IMG_20200102_030405.JPG"])

    def test_program_own_records_are_skipped(self):
        for name in ("date_files.json", "unparsed_files.json", "config.json"):
            (self.src / name).write_text("{}", encoding="utf-8")
        organizer = self.build(scan_all_files=True)
        organizer.scan_all_files = True
        files = [Path(p).name for p in organizer._get_media_files()]
        for name in ("date_files.json", "unparsed_files.json", "config.json"):
            self.assertNotIn(name, files, "本程序自己的记录文件不能被当成媒体文件")


class TestPatternPrecedence(unittest.TestCase):
    """规则优先级：内置快速扫描先跑，配置规则只处理它搞不定的命名。"""

    def test_builtin_scan_handles_common_names(self):
        import json as _json
        from extractors.filename import BUILTIN_PATTERN_NAME, FileNameDateExtractor

        patterns_file = PROJECT_DIR / "patterns.json"
        patterns = []
        if patterns_file.exists():
            patterns = _json.loads(patterns_file.read_text(encoding="utf-8")).get("FileNamePatterns", [])
        extractor = FileNameDateExtractor({"patterns": patterns, "max_years_past": 30})

        for name in ("IMG_20250315_123456.jpg", "20250115.jpg", "VID_20250315_120000.mp4"):
            self.assertIsNotNone(extractor.extract(name), name)
            self.assertEqual(extractor.last_matched_pattern, BUILTIN_PATTERN_NAME, name)

    def test_configured_rule_handles_two_digit_year(self):
        from extractors.filename import FileNameDateExtractor

        extractor = FileNameDateExtractor({
            "patterns": [{"name": "两位年份", "pattern": r"CUS_(\d{2})(\d{2})(\d{2})",
                          "group_mapping": {"year": 1, "month": 2, "day": 3}}],
            "max_years_past": 30,
        })
        self.assertEqual(extractor.extract("CUS_241115.jpg"), datetime(2024, 11, 15))
        self.assertEqual(extractor.last_matched_pattern, "两位年份")


class TestExifToolNeverFallsBackToFileTime(unittest.TestCase):
    """
    ``ExifToolDateExtractor`` 读不到容器时间时必须返回 None。

    旧实现在 hachoir/mutagen/PIL 全部失败后回退到 ``os.path.getmtime``，
    结果一批被批量复制的微信视频全部被归到"复制那一刻"（实测 8 个文件
    挤在 23:48~23:52），而且因为是合理日期，任何合理性检查都挡不住。
    """

    def test_video_without_metadata_returns_none(self):
        import os
        import tempfile
        from extractors.exiftool import ExifToolDateExtractor

        extractor = ExifToolDateExtractor({"max_years_past": 30})
        with tempfile.TemporaryDirectory(prefix="bp_exiftool_") as tmp:
            fake_video = Path(tmp) / "wx_camera_1612586526098.mp4"
            # 不是合法 mp4：所有容器解析都会失败
            fake_video.write_bytes(b"not a real video")
            os.utime(fake_video, (1700000000, 1700000000))  # 2023-11-15

            result = extractor.extract(str(fake_video))

            self.assertIsNone(
                result,
                "读不到容器时间时不能回退到文件系统时间；"
                f"却返回了 {result}（很可能就是 mtime）",
            )


if __name__ == "__main__":
    unittest.main(verbosity=2)
