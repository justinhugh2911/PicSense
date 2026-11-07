"""
日期布局审计（layout_audit）回归测试
===================================

覆盖的核心承诺：
1. 旧路径里的年月/年月日**必须**能被解析出来（这是"旧分类对不对"的依据）；
2. 新旧日期不同 → 判定为"被改写"，相同 → 判定为"旧分类正确"；
3. 有 EXIF 真值时能区分"本次是纠正"还是"本次改错"；
4. 整理时**自动落盘**审计记录，且记录失败不能拖垮整理。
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

from algorithm import layout_audit
from core.file_operations import MediaFileOperator


class TestParsePathDate(unittest.TestCase):
    """旧路径只认 年/月/日 与 年/月 两种合法分层。"""

    def test_day_layout(self):
        found = layout_audit.parse_path_date(r"D:\out\2023\5\1\a.jpg")
        self.assertEqual(found.iso(), "2023-05-01")
        self.assertEqual(found.precision_label, "day")
        self.assertFalse(found.invalid)

    def test_day_layout_zero_padded(self):
        found = layout_audit.parse_path_date(r"D:\out\2023\05\01\a.jpg")
        self.assertEqual(found.iso(), "2023-05-01")
        self.assertFalse(found.invalid)

    def test_month_layout(self):
        found = layout_audit.parse_path_date(r"D:\out\2023\05\a.jpg")
        self.assertEqual(found.iso(), "2023-05-01")
        self.assertEqual(found.precision_label, "month")
        self.assertFalse(found.invalid)

    def test_flat_dir_has_no_date(self):
        found = layout_audit.parse_path_date(r"D:\out\incoming\e.jpg")
        self.assertFalse(found.found)
        self.assertFalse(found.invalid)

    def test_merged_year_month_is_invalid(self):
        """2023/2023-05 不是合法布局：年月被合并成一段 → 错目录。"""
        found = layout_audit.parse_path_date(r"D:\out\2023\2023-05\a.jpg")
        self.assertFalse(found.found, "合并写法不能解析出日期")
        self.assertTrue(found.invalid, "必须标记为错目录")

    def test_merged_full_date_is_invalid(self):
        """2023/2023-05/2023-05-01 不是合法分层 → 错目录。"""
        found = layout_audit.parse_path_date(r"D:\out\2023\2023-05\2023-05-01\a.jpg")
        self.assertFalse(found.found)
        self.assertTrue(found.invalid)

    def test_compact_date_is_invalid(self):
        """20240501 紧凑写法不是"数字形式的年月日"分层 → 错目录。"""
        found = layout_audit.parse_path_date(r"D:\out\2023\20240501\a.jpg")
        self.assertFalse(found.found)
        self.assertTrue(found.invalid)

    def test_resolution_names_are_not_years(self):
        self.assertFalse(layout_audit.parse_path_date(r"D:\out\1080p\a.jpg").found)
        self.assertFalse(layout_audit.parse_path_date(r"D:\out\1920x1080\a.jpg").found)

    def test_invalid_date_values_are_invalid(self):
        """2023/2/30：分层合法但日期不存在 → 错目录，而不是硬凑。"""
        found = layout_audit.parse_path_date(r"D:\out\2023\2\30\a.jpg")
        self.assertFalse(found.found)
        self.assertTrue(found.invalid)

    def test_year_only_dir_is_invalid(self):
        """只有年份的目录是错目录：老照片年份极易估错，不能当合法旧分类。"""
        found = layout_audit.parse_path_date(r"D:\out\2023\a.jpg")
        self.assertFalse(found.found)
        self.assertTrue(found.invalid)
        self.assertEqual(found.layout_state, layout_audit.LAYOUT_INVALID)

    def test_layout_state_values(self):
        self.assertEqual(layout_audit.parse_path_date(r"D:\o\2023\5\1\a.jpg").layout_state,
                         layout_audit.LAYOUT_VALID)
        self.assertEqual(layout_audit.parse_path_date(r"D:\o\2023\5\a.jpg").layout_state,
                         layout_audit.LAYOUT_VALID)
        self.assertEqual(layout_audit.parse_path_date(r"D:\o\2023\a.jpg").layout_state,
                         layout_audit.LAYOUT_INVALID)
        self.assertEqual(layout_audit.parse_path_date(r"D:\o\incoming\a.jpg").layout_state,
                         layout_audit.LAYOUT_ABSENT)


class TestPathIsNotAJudge(unittest.TestCase):
    """
    核心红线：旧路径**不是筛选器**。

    旧目录日期与本次识别日期同属推断，路径绝不能用来裁决谁对谁错。
    """

    def test_record_fields_are_positional_not_verdicts(self):
        record = layout_audit.build_record(r"D:\o\2023\5\1\a.jpg", "2022-3-15")
        self.assertEqual(record.old_dir_date, "2023-05-01", "只描述原所在目录")
        data = record.to_dict()
        for forbidden in ("old_date", "corrected", "wrong"):
            self.assertNotIn(forbidden, data,
                             f"记录字段 {forbidden} 暗示路径在裁决对错")

    def test_verdict_has_no_correctness_vocabulary(self):
        for name in ("VERDICT_SAME", "VERDICT_RELOCATED"):
            self.assertFalse(hasattr(layout_audit, name),
                             f"{name} 把「目录变了」说成「分类对错」，必须移除")
        for name in ("TRUTH_CORRECTED", "TRUTH_WRONG", "TRUTH_UNCLEAR"):
            self.assertFalse(hasattr(layout_audit, name),
                             f"{name} 替用户裁决对错，必须移除")


class TestVerdicts(unittest.TestCase):
    """判定：目录有没有变（纯事实），以及真值支持哪一边。"""

    BASE = r"D:\photos\out"

    def _build(self, path, new_date, truth=None, new_level="day"):
        return layout_audit.build_record(
            path=path, new_date=new_date, new_level=new_level, truth_date=truth)

    def test_same_date_stays(self):
        record = self._build(self.BASE + r"\2023\5\1\a.jpg", "2023-5-1")
        self.assertEqual(record.verdict, layout_audit.VERDICT_STAYED)
        self.assertEqual(record.shifted_days, 0)

    def test_month_dir_tolerates_same_month(self):
        """旧目录只到年月，新日期同月内 → 目录不挪窝。"""
        record = self._build(self.BASE + r"\2023\5\d.jpg", "2023-5-28",
                             new_level="month")
        self.assertEqual(record.verdict, layout_audit.VERDICT_STAYED)

    def test_different_date_moves(self):
        record = self._build(self.BASE + r"\2023\5\1\a.jpg", "2022-3-15")
        self.assertEqual(record.verdict, layout_audit.VERDICT_MOVED)
        self.assertLess(record.shifted_days, 0)

    def test_flat_dir_is_unknown(self):
        record = self._build(self.BASE + r"\incoming\g.jpg", "2020-1-1")
        self.assertEqual(record.verdict, layout_audit.VERDICT_UNKNOWN)

    def test_invalid_layout_is_always_unknown(self):
        """错目录绝不能参与"目录是否变化"的判定，一律 unknown。"""
        record = self._build(self.BASE + r"\2023\2023-05\2023-05-01\a.jpg", "2023-5-1")
        self.assertTrue(record.invalid_layout)
        self.assertEqual(record.verdict, layout_audit.VERDICT_UNKNOWN)
        self.assertIsNone(record.old_dir_date)

    def test_year_only_dir_is_invalid(self):
        """只有年份的目录是错目录（老照片年份极易估错）。"""
        record = self._build(self.BASE + r"\2023\a.jpg", "2023-6-1")
        self.assertEqual(record.layout_state, layout_audit.LAYOUT_INVALID)
        self.assertEqual(record.verdict, layout_audit.VERDICT_UNKNOWN)

    def test_truth_matching_new(self):
        record = self._build(self.BASE + r"\2023\5\1\a.jpg",
                             "2022-3-15", truth="2022-03-15")
        self.assertEqual(record.truth, layout_audit.TRUTH_MATCHES_NEW)
        # 但 verdict 仍然只说"目录变了"，不替用户判谁对
        self.assertEqual(record.verdict, layout_audit.VERDICT_MOVED)

    def test_truth_matching_old(self):
        record = self._build(self.BASE + r"\2023\5\1\b.jpg",
                             "2022-3-15", truth="2023-05-01")
        self.assertEqual(record.truth, layout_audit.TRUTH_MATCHES_OLD)

    def test_no_truth_is_unavailable(self):
        """没有真值 ≠ 两边都不符，必须分开报。"""
        record = self._build(self.BASE + r"\2023\5\1\c.jpg", "2022-3-15")
        self.assertEqual(record.truth, layout_audit.TRUTH_UNAVAILABLE)

    def test_truth_matching_neither_is_unrelated(self):
        record = self._build(self.BASE + r"\2023\5\1\d.jpg",
                             "2022-3-15", truth="2015-01-01")
        self.assertEqual(record.truth, layout_audit.TRUTH_UNRELATED)

    def test_level_change_is_recorded(self):
        """day -> month 必须能看见，否则用户不知道布局被改了。"""
        record = self._build(self.BASE + r"\2023\5\1\x.jpg",
                             "2023-5-1", new_level="month")
        self.assertEqual(record.level_change, "day->month")


class TestReport(unittest.TestCase):
    """汇总统计与可读报告。"""

    def test_report_counts(self):
        base = r"D:\out"
        records = [
            layout_audit.build_record(base + r"\2023\5\1\a.jpg", "2023-5-1"),
            layout_audit.build_record(base + r"\2023\5\1\b.jpg", "2022-1-1"),
            layout_audit.build_record(base + r"\flat\c.jpg", "2021-1-1"),
        ]
        report = layout_audit.build_report(records)
        self.assertEqual(report["summary"]["total"], 3)
        self.assertEqual(report["summary"]["verdicts"]["stayed"], 1)
        self.assertEqual(report["summary"]["verdicts"]["moved"], 1)
        self.assertEqual(report["summary"]["verdicts"]["unknown"], 1)
        self.assertEqual(report["summary"]["layout_states"]["valid"], 2)
        self.assertEqual(report["summary"]["layout_states"]["absent"], 1)

    def test_net_flow_shows_month_moves(self):
        """从 2023-05 挪到 2022-01：2023-05 应该有净流出。"""
        record = layout_audit.build_record(
            r"D:\out\2023\5\1\a.jpg", "2022-1-5")
        report = layout_audit.build_report([record])
        flow = report["net_flow_by_month"]
        self.assertEqual(flow.get("2022-01"), 1)
        self.assertEqual(flow.get("2023-05"), -1)

    def test_render_is_non_empty_and_mentions_verdicts(self):
        record = layout_audit.build_record(r"D:\out\2023\5\1\a.jpg", "2022-1-1")
        text = layout_audit.render_report_text(layout_audit.build_report([record]))
        self.assertIn("Layout Change Report", text)
        self.assertIn("a.jpg", text)
        # 报告只说事实，不能出现"纠正/改错"这类裁决词
        for forbidden in ("corrected", "made it wrong", "是纠正", "是改错"):
            self.assertNotIn(forbidden, text,
                             f"报告不应替用户裁决对错，却出现了 {forbidden!r}")


class TestNoPersistentStorage(unittest.TestCase):
    """差异化记录只进报告/日志，绝不落盘。"""

    def test_no_store_api_leaked(self):
        for name in ("append_run", "load_record_file", "DEFAULT_RECORD_FILE",
                     "default_record_path", "latest_run"):
            self.assertFalse(hasattr(layout_audit, name),
                             f"{name} 不应该存在：审计记录不永久保存")


class TestOperatorIntegration(unittest.TestCase):
    """整理过程中自动写审计：这是用户真正会用到的那条路径。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="bp_audit_op_")
        self.tmp = Path(self._tmp.name)
        self.out = self.tmp / "out"
        self.out.mkdir()

    def tearDown(self):
        self._tmp.cleanup()

    class _Config:
        def __init__(self, level="day"):
            self.level = level

        def get(self, section, key, default=None):
            return default

        def get_classification_level(self):
            return self.level

    def test_execute_produces_in_memory_audit(self):
        old = self.out / "2023" / "5" / "1" / "a.jpg"
        old.parent.mkdir(parents=True)
        old.write_bytes(b"x")
        detail = self.out / "date_files.json"
        detail.write_text(json.dumps({
            "files": {"2023-5-1": {"a.jpg": {"path": str(old), "extractor": "EXIFDateExtractor"}}}
        }), encoding="utf-8")

        operator = MediaFileOperator(
            detail_file=str(detail), output_base=str(self.out),
            operation="copy", config_manager=self._Config("day"),
        )
        operator.execute(exist_action="rename")

        report = operator.last_audit_report
        self.assertIsNotNone(report, "整理后必须能在内存里拿到布局报告")
        self.assertEqual(report["summary"]["total"], 1)
        # 同一日期 + 同一层级 → 目录不变
        self.assertEqual(report["summary"]["verdicts"]["stayed"], 1)
        self.assertEqual(report["summary"]["layout_states"]["valid"], 1)

    def test_nothing_is_written_to_disk_for_audit(self):
        """审计不落盘：整理前后目录里不应出现任何审计文件。"""
        old = self.out / "2023" / "5" / "1" / "a.jpg"
        old.parent.mkdir(parents=True)
        old.write_bytes(b"x")
        detail = self.out / "date_files.json"
        detail.write_text(json.dumps({
            "files": {"2023-5-1": {"a.jpg": {"path": str(old), "extractor": "X"}}}
        }), encoding="utf-8")

        before = {p.name for p in self.tmp.rglob("*")}
        MediaFileOperator(
            detail_file=str(detail), output_base=str(self.out),
            operation="copy", config_manager=self._Config(),
        ).execute(exist_action="rename")
        after = {p.name for p in self.tmp.rglob("*")}

        new_names = after - before
        for name in new_names:
            self.assertNotIn("layout", name.lower(),
                             f"不应产生审计文件: {name}")
            self.assertNotIn("audit", name.lower(),
                             f"不应产生审计文件: {name}")

    def test_audit_failure_does_not_break_operation(self):
        """审计是附加能力：即使汇总出错也不能让整理失败。"""
        old = self.out / "2023" / "a.jpg"
        old.parent.mkdir(parents=True)
        old.write_bytes(b"x")
        detail = self.out / "date_files.json"
        detail.write_text(json.dumps({
            "files": {"2023-1-1": {"a.jpg": {"path": str(old), "extractor": "X"}}}
        }), encoding="utf-8")

        operator = MediaFileOperator(
            detail_file=str(detail), output_base=str(self.out),
            operation="copy", config_manager=self._Config(),
        )

        import algorithm.layout_audit as audit_module
        original = audit_module.build_report

        def boom(*_args, **_kwargs):
            raise RuntimeError("汇总失败")

        audit_module.build_report = boom
        try:
            results = operator.execute(exist_action="rename")
        finally:
            audit_module.build_report = original

        self.assertEqual(len(results["success"]), 1)
        self.assertIsNone(operator.last_audit_report)


class TestDetailConfigIntegration(unittest.TestCase):
    """date_files.json 就是"上一次布局"的快照，可以据此预演。"""

    def test_records_from_detail_config(self):
        detail = {
            "files": {
                "2023-5-1": {"a.jpg": {"path": r"D:\out\2023\5\1\a.jpg",
                                       "extractor": "EXIFDateExtractor"}},
                "2022-7-15": {"b.jpg": {"path": r"D:\out\2022\7\b.jpg",
                                        "extractor": "FileNameDateExtractor"}},
            }
        }
        records = layout_audit.records_from_detail_config(
            detail, new_level="month", base_dir_override=r"D:\out")
        self.assertEqual(len(records), 2)

        by_name = {os.path.basename(r.path): r for r in records}
        # 原目录是 年/月/日，新布局是 年/月 → 层级不同，文件必然挪窝
        self.assertEqual(by_name["a.jpg"].verdict, layout_audit.VERDICT_MOVED)
        self.assertEqual(by_name["a.jpg"].old_dir_date, "2023-05-01")
        self.assertEqual(by_name["a.jpg"].new_date, "2023-5-1")
        self.assertEqual(by_name["a.jpg"].level_change, "day->month")
        # 原目录是 年/月，新布局也是 年/月 → 同月不动
        self.assertEqual(by_name["b.jpg"].verdict, layout_audit.VERDICT_STAYED)
        self.assertEqual(by_name["b.jpg"].level_change, "")

    def test_records_mark_cross_year_move(self):
        """原目录 2023-06-01、新日期 2021-6-1 → 目录改变（仍不判对错）。"""
        detail = {"files": {"2021-6-1": {"a.jpg": {
            "path": r"D:\out\2023\6\1\a.jpg", "extractor": "EXIFDateExtractor"}}}}
        records = layout_audit.records_from_detail_config(
            detail, new_level="day", base_dir_override=r"D:\out")
        self.assertEqual(records[0].verdict, layout_audit.VERDICT_MOVED)
        self.assertEqual(records[0].old_dir_date, "2023-06-01")
        self.assertEqual(records[0].new_date, "2021-6-1")

    def test_records_carry_truth_from_resolver(self):
        detail = {"files": {"2022-3-15": {"a.jpg": {
            "path": r"D:\out\2023\5\1\a.jpg"}}}}
        records = layout_audit.records_from_detail_config(
            detail, new_level="day", base_dir_override=r"D:\out",
            truth_resolver=lambda _p: "2022-03-15")
        # 真值支持新日期 —— 但只报告"匹配新日期"，不说"旧分类是错的"
        self.assertEqual(records[0].truth, layout_audit.TRUTH_MATCHES_NEW)
        self.assertEqual(records[0].verdict, layout_audit.VERDICT_MOVED)


if __name__ == "__main__":
    unittest.main()
