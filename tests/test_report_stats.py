"""
分析报告的统计口径（去重 / 覆盖率 / SVG 识别）
==============================================

这些是"报告看起来能读、但数字是错的"类问题 —— 比崩溃更危险，因为
用户会据此判断识别质量。本文件钉住三条：

1. **格式统计不能重复计数**：一个文件的格式信息会被两条路径各上报一次
   （``BusinessService`` 遍历 ``format_stats_by_path`` + ``ingest_extraction_items``
   处理成功项）。不去重时"格式识别"整张表会翻倍 —— 实测 15193 个文件被统计成
   30386 次，"未知格式/后缀不符"清单里同一文件也出现两次。

2. **覆盖率不能超过 100%**：旧实现用"候选数/总文件数"，而一个文件可能有多个
   候选（文件名命中多条规则），实测算出 190.0%。候选数是计数不是文件数，
   必须除以"有候选的文件数"。

3. **SVG 要能被识别**：它是纯文本 XML，没有二进制魔数，曾被整批报成"未知格式"
   （用户实测 7 个 .svg 文件各出现两次 = 14 条告警）。
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

from extractors.dispatcher import select_extractors
from extractors.sniffer import SVG, UNKNOWN, SniffResult, sniff_bytes


class TestSvgDetection(unittest.TestCase):
    """SVG 是文本格式，要靠 `<svg` 关键字识别（前面可能有 BOM/声明/DOCTYPE）。"""

    def test_plain_svg(self):
        head = b'<svg xmlns="http://www.w3.org/2000/svg" width="36">'
        self.assertEqual(sniff_bytes(head).family, SVG)

    def test_svg_with_xml_declaration(self):
        head = (b'<?xml version="1.0" encoding="UTF-8"?>\n'
                b'<svg xmlns="http://www.w3.org/2000/svg">')
        self.assertEqual(sniff_bytes(head).family, SVG)

    def test_svg_with_doctype_and_bom(self):
        head = (b'\xef\xbb\xbf<?xml version="1.0"?>'
                b'<!DOCTYPE svg PUBLIC "-//W3C//DTD SVG 1.1//EN" "x">'
                b'<svg width="32">')
        self.assertEqual(sniff_bytes(head).family, SVG)

    def test_non_svg_xml_is_not_svg(self):
        """别把任何 XML 都当 SVG。"""
        head = b'<?xml version="1.0"?><root><item/></root>'
        self.assertEqual(sniff_bytes(head).family, UNKNOWN)

    def test_binary_formats_unaffected(self):
        self.assertEqual(sniff_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 30).family, "JPEG")
        self.assertEqual(sniff_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 30).family, "PNG")

    def test_svg_dispatches_only_generic_extractors(self):
        """SVG 没有 EXIF，不应白跑 EXIF 解析；文件名/文件系统仍应参与。"""
        available = ["EXIFDateExtractor", "HEIFDateExtractor",
                     "FileNameDateExtractor", "FileSystemDateExtractor"]
        selected = select_extractors(SniffResult(SVG, "high", "文本 <svg"), available)
        self.assertEqual(selected, ["FileNameDateExtractor", "FileSystemDateExtractor"])


class TestFormatStatsNotDoubleCounted(unittest.TestCase):
    """同一文件被上报两次格式信息时，只能统计一次。"""

    def _organizer(self, tmp):
        from core.organizer import MediaOrganizer

        return MediaOrganizer(
            source_dir=tmp, output_dir=tmp,
            config_manager=None, extractors_config=[],
        )

    def test_same_path_recorded_once(self):
        with tempfile.TemporaryDirectory(prefix="bp_fmt_") as tmp:
            organizer = self._organizer(tmp)
            info = ("JPEG", "high", "mismatch", "FFD8FF")
            organizer._record_format(os.path.join(tmp, "a.jpg"), info)
            organizer._record_format(os.path.join(tmp, "a.jpg"), info)
            organizer._record_format(os.path.join(tmp, "a.jpg"), info)

            by_family = organizer.format_stats["by_family"]
            self.assertEqual(by_family.get("JPEG"), 1)
            self.assertEqual(len(organizer.format_stats["mismatch"]), 1)

    def test_normalized_path_forms_are_same_file(self):
        """``a/./b.jpg`` 与 ``a/b.jpg`` 必须认成同一个文件。"""
        with tempfile.TemporaryDirectory(prefix="bp_fmt2_") as tmp:
            organizer = self._organizer(tmp)
            info = ("PNG", "high", "ok", "89504E47")
            organizer._record_format(os.path.join(tmp, "a.jpg"), info)
            organizer._record_format(os.path.join(tmp, "sub", "..", "a.jpg"), info)
            self.assertEqual(organizer.format_stats["by_family"].get("PNG"), 1)

    def test_reset_clears_the_dedup_set(self):
        """第二轮分析必须能重新统计同一路径。"""
        with tempfile.TemporaryDirectory(prefix="bp_fmt3_") as tmp:
            organizer = self._organizer(tmp)
            info = ("JPEG", "high", "ok", "FFD8FF")
            organizer._record_format(os.path.join(tmp, "a.jpg"), info)
            organizer._reset_statistics()
            organizer._record_format(os.path.join(tmp, "a.jpg"), info)
            self.assertEqual(organizer.format_stats["by_family"].get("JPEG"), 1)


class TestCoverageNeverExceeds100(unittest.TestCase):
    """覆盖率必须 ≤100%，均候选按"有候选的文件数"平均。"""

    def _render_stats(self, candidates, hit_files, wins, total_files):
        from core.organizer import MediaOrganizer

        with tempfile.TemporaryDirectory(prefix="bp_cov_") as tmp:
            organizer = MediaOrganizer(source_dir=tmp, output_dir=tmp,
                                       config_manager=None, extractors_config=[])
            organizer._reset_statistics()
            organizer.extractor_candidates = dict(candidates)
            organizer.extractor_hit_files = dict(hit_files)
            organizer.extractor_usage = dict(wins)
            # processed_count 决定报告里的 total_files
            organizer.processed_count = total_files
            return organizer.generate_analysis_report("copy")

    def test_multi_candidate_does_not_exceed_100_percent(self):
        """
        真实数据形状：15193 个文件、文件名提取器给出 28870 个候选。
        旧实现会打印 190.0%，新实现覆盖率必须是 100%（每个文件都有候选），
        均候选 = 28870/15193 ≈ 1.90。
        """
        report = self._render_stats(
            candidates={"FileNameDateExtractor": 28870},
            hit_files={"FileNameDateExtractor": 15193},
            wins={"FileNameDateExtractor": 9801},
            total_files=15193,
        )
        self.assertNotIn("190.0%", report, "覆盖率不应超过 100%")
        row = next(line for line in report.splitlines()
                   if "FileNameDateExtractor" in line)
        self.assertIn("100.0%", row, f"覆盖率应为 100%：{row}")
        self.assertIn("1.90", row, f"均候选应为 1.90：{row}")

    def test_partial_coverage(self):
        """只有一半文件有候选 → 覆盖率 50%。"""
        report = self._render_stats(
            candidates={"EXIFDateExtractor": 500},
            hit_files={"EXIFDateExtractor": 500},
            wins={"EXIFDateExtractor": 200},
            total_files=1000,
        )
        row = next(line for line in report.splitlines() if "EXIFDateExtractor" in line)
        self.assertIn("50.0%", row, f"覆盖率应为 50%：{row}")

    def test_zero_total_files_is_safe(self):
        report = self._render_stats(
            candidates={"X": 5}, hit_files={"X": 3}, wins={"X": 1},
            total_files=0,
        )
        self.assertIn("0.0%", report)  # 不能 ZeroDivisionError

    def test_enabled_but_silent_extractors_are_listed(self):
        """
        已启用但**零候选**的提取器必须出现在表里（补 0 行）。

        真实案例：用户报告里 6373 个 HEIC 文件，但 HEIFDateExtractor 因为
        一行数据都没有而整行消失 —— 从报告上完全看不出"它开着却什么都没识别到"，
        这种沉默比报错更难排查。
        """
        from core.organizer import MediaOrganizer

        with tempfile.TemporaryDirectory(prefix="bp_cov2_") as tmp:
            organizer = MediaOrganizer(source_dir=tmp, output_dir=tmp,
                                       config_manager=None)
            organizer._reset_statistics()
            organizer.extractor_candidates = {"EXIFDateExtractor": 100}
            organizer.extractor_hit_files = {"EXIFDateExtractor": 100}
            organizer.extractor_usage = {"EXIFDateExtractor": 50}
            organizer.processed_count = 100
            report = organizer.generate_analysis_report("copy")

        # 默认提取器组合里启用了这些，它们必须有 0 行
        for name in ("HEIFDateExtractor", "MP4DateExtractor", "VideoDateExtractor"):
            self.assertIn(name, report,
                          f"{name} 已启用但零候选，报告中应仍列出（便于发现异常）")


class TestEndToEndFormatCounts(unittest.TestCase):
    """跑一次真实分析：格式统计合计必须等于文件总数。"""

    def test_sum_of_family_counts_equals_file_count(self):
        from infra.config import ConfigManager
        from core.service import BusinessService

        samples = {
            "a.jpg": b"\xff\xd8\xff\xe0" + b"\x00" * 60,              # JPEG
            "b.jpg": b"\x89PNG\r\n\x1a\n" + b"\x00" * 60,             # 假 JPEG，真 PNG
            "c.png": b"\x00\x00\x00\x1cftypheic" + b"\x00" * 60,      # 假 PNG，真 HEIF
            "d.svg": b'<svg xmlns="http://www.w3.org/2000/svg">',     # SVG
            "e.mp4": b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 60,      # MP4
            "f.xyz": b"\x01\x02\x03\x04" * 20,                        # 真未知
        }
        with tempfile.TemporaryDirectory(prefix="bp_e2e_") as tmp:
            src = Path(tmp) / "src"
            out = Path(tmp) / "out"
            src.mkdir()
            out.mkdir()
            for name, head in samples.items():
                (src / name).write_bytes(head)

            config = {
                "source_dir": str(src), "output_dir": str(out),
                "detail_file": "date_files.json", "error_file": "unparsed_files.json",
                "stats_file": "processing_stats.json",
                "supported_formats": [".jpg", ".png", ".svg", ".mp4", ".xyz"],
                "file_operation": "copy", "exist_action": "skip", "language": "zh",
                "use_multiprocess": False, "scan_all_files": False,
                "max_years_past": 30, "classification_level": "day",
                "use_analysis_cache": False, "generate_report": False,
                "date_extractors": [
                    {"name": "FileNameDateExtractor", "enabled": True, "config": {}},
                ],
            }
            (Path(tmp) / "config.json").write_text(
                json.dumps(config, ensure_ascii=False), encoding="utf-8")
            (Path(tmp) / "patterns.json").write_text(
                json.dumps({"FileNamePatterns": []}), encoding="utf-8")

            service = BusinessService(ConfigManager(base_dir=tmp))
            result = service.analyze_files(str(src), str(out))
            organizer = service.current_organizer

            by_family = organizer.format_stats["by_family"]
            self.assertEqual(sum(by_family.values()), result["total_count"],
                             f"格式统计合计应等于文件数，实际 {by_family}")
            self.assertEqual(by_family.get("SVG"), 1, "SVG 应被识别，而不是算进 UNKNOWN")
            self.assertEqual(len(organizer.format_stats["unknown"]), 1,
                             "只有 f.xyz 是真未知格式")
            self.assertEqual(len(organizer.format_stats["mismatch"]), 2,
                             "b.jpg→PNG 与 c.png→HEIF 应各记一次")


if __name__ == "__main__":
    unittest.main(verbosity=2)
