"""
回归测试（纯标准库 unittest，不需要 pytest）
===========================================

运行::

    python -m unittest discover -s tests -v
    # 或
    python tools/verify.py

这些用例覆盖的都是**曾经真实出现过的缺陷**，请勿因为"看起来多余"而删除：

1. 界面下拉框的本地化文案被当成操作类型（导致文件操作全部失败的 P0）
2. 跨盘移动 / 链接操作的"先删除目标再写入"数据丢失
3. 记录 JSON 的非原子写入与损坏静默清空
4. 文件名里 YYYYMMDD 被全部判死（相机文件名命中率为 0）
5. 中英文字典键不一致、重复键覆盖
6. 文件名清洗在 Windows / Linux 上的差异
"""

import json
import os
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

from infra import operations
from infra import platform_utils
from infra import safe_io
from core.file_operations import MediaFileOperator, copy_file_safely, move_file_safely


class TestOperationMapping(unittest.TestCase):
    """操作类型必须只以 ASCII 标识符在内部传递。"""

    def test_localized_text_normalizes(self):
        self.assertEqual(operations.normalize_operation("链接"), "link")
        self.assertEqual(operations.normalize_operation("复制"), "copy")
        self.assertEqual(operations.normalize_operation("移动"), "move")
        self.assertEqual(operations.normalize_operation("Copy"), "copy")
        self.assertEqual(operations.normalize_operation("copy - 复制"), "copy")

    def test_unknown_falls_back_to_default(self):
        self.assertEqual(operations.normalize_operation("bogus"), operations.DEFAULT_OPERATION)
        self.assertEqual(operations.normalize_operation(None), operations.DEFAULT_OPERATION)
        self.assertEqual(operations.normalize_exist_action("bogus"), operations.DEFAULT_EXIST_ACTION)

    def test_combo_index_matches_ui_order(self):
        # 顺序必须与 PicSense.ui 中两个 QComboBox 的索引一致
        self.assertEqual([operations.operation_from_index(i) for i in range(3)],
                         ["link", "copy", "move"])
        self.assertEqual([operations.exist_action_from_index(i) for i in range(3)],
                         ["skip", "overwrite", "rename"])

    def test_index_roundtrip(self):
        for operation in operations.OPERATIONS:
            self.assertEqual(
                operations.operation_from_index(operations.operation_index(operation)),
                operation,
            )
        for action in operations.EXIST_ACTIONS:
            self.assertEqual(
                operations.exist_action_from_index(operations.exist_action_index(action)),
                action,
            )


class TestSanitizeFilename(unittest.TestCase):
    def test_illegal_chars_replaced(self):
        self.assertEqual(platform_utils.sanitize_filename('a<b>c:d"e/f\\g|h?i*j'),
                         "a_b_c_d_e_f_g_h_i_j")

    def test_windows_reserved_names(self):
        self.assertEqual(platform_utils.sanitize_filename("CON.txt"), "_CON.txt")
        self.assertEqual(platform_utils.sanitize_filename("com1.jpg"), "_com1.jpg")

    def test_trailing_dots_and_spaces(self):
        self.assertEqual(platform_utils.sanitize_filename("name.  "), "name")

    def test_path_traversal_rejected(self):
        self.assertEqual(platform_utils.sanitize_filename(".."), "untitled")
        self.assertEqual(platform_utils.sanitize_filename("."), "untitled")

    def test_length_limited(self):
        self.assertLessEqual(len(platform_utils.sanitize_filename("x" * 400)), 200)


class TestSafeIo(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def test_atomic_write_roundtrip(self):
        path = self.tmp / "a.json"
        safe_io.atomic_write_json(path, {"中文": 1})
        data, ok = safe_io.read_json_file(path)
        self.assertTrue(ok)
        self.assertEqual(data, {"中文": 1})

    def test_corrupt_file_quarantined_not_lost(self):
        path = self.tmp / "b.json"
        path.write_text("{broken", encoding="utf-8")
        data, ok = safe_io.read_json_file(path, default={"d": 1})
        self.assertFalse(ok)
        self.assertEqual(data, {"d": 1})
        quarantined = list(self.tmp.glob("b.json.corrupt-*"))
        self.assertEqual(len(quarantined), 1, "损坏文件必须被保留为 .corrupt-* 供人工恢复")
        self.assertEqual(quarantined[0].read_text(encoding="utf-8"), "{broken")

    def test_atomic_write_leaves_no_temp_file(self):
        path = self.tmp / "c.json"
        safe_io.atomic_write_json(path, {"x": 1})
        leftovers = [p.name for p in self.tmp.iterdir() if p.name.startswith(".")]
        self.assertEqual(leftovers, [])


class TestConfigMigration(unittest.TestCase):
    """旧版把界面文案写进了 config.json，必须能自动纠正。"""

    def test_legacy_localized_values_migrated(self):
        tmp = Path(tempfile.mkdtemp())
        (tmp / "config.json").write_text(json.dumps({
            "file_operation": "复制",
            "exist_action": "Overwrite",
            "date_extractors": [],
        }), encoding="utf-8")
        (tmp / "patterns.json").write_text(json.dumps({"FileNamePatterns": []}), encoding="utf-8")

        from infra import config as config_module
        manager = config_module.ConfigManager(base_dir=str(tmp))
        self.assertEqual(manager.get_file_operation(), "copy")
        self.assertEqual(manager.get_exist_action(), "overwrite")

        # 迁移结果必须落盘，否则下次启动又会读到脏值
        saved = json.loads((tmp / "config.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["file_operation"], "copy")
        self.assertEqual(saved["exist_action"], "overwrite")

    def test_extractors_config_is_deep_copy(self):
        tmp = Path(tempfile.mkdtemp())
        (tmp / "config.json").write_text(json.dumps({
            "date_extractors": [{"name": "FileNameDateExtractor", "config": {}}],
        }), encoding="utf-8")
        (tmp / "patterns.json").write_text(json.dumps({"FileNamePatterns": []}), encoding="utf-8")

        from infra import config as config_module
        manager = config_module.ConfigManager(base_dir=str(tmp))
        extractors = manager.get_extractors_config()
        extractors[0]["config"]["patterns"] = [{"name": "x"}]
        self.assertEqual(manager.config["date_extractors"][0]["config"], {},
                         "派生字段不能污染内存中的配置（否则会被 save_config 写进磁盘）")


class TestFileOperations(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.src = self.tmp / "src"
        self.dst = self.tmp / "dst"
        self.src.mkdir()
        self.dst.mkdir()

    def _write(self, path: Path, content: bytes = b"data") -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return path

    def test_copy_overwrites_atomically(self):
        source = self._write(self.src / "a.jpg", b"new")
        target = self._write(self.dst / "a.jpg", b"old")
        copy_file_safely(str(source), str(target))
        self.assertEqual(target.read_bytes(), b"new")
        self.assertFalse(Path(str(target) + ".part").exists())

    def test_move_overwrites_existing_target(self):
        source = self._write(self.src / "a.jpg", b"new")
        target = self._write(self.dst / "a.jpg", b"old")
        move_file_safely(str(source), str(target))
        self.assertEqual(target.read_bytes(), b"new")
        self.assertFalse(source.exists())

    def test_move_failure_keeps_existing_target(self):
        """移动失败时旧目标必须完好（旧实现会先删目标 → 数据永久丢失）。"""
        source = self._write(self.src / "a.jpg", b"new")
        target = self._write(self.dst / "a.jpg", b"old")

        original = os.replace

        def boom(*_args, **_kwargs):
            raise OSError(28, "No space left on device")  # ENOSPC，不是跨盘

        os.replace = boom
        try:
            with self.assertRaises(OSError):
                move_file_safely(str(source), str(target))
        finally:
            os.replace = original

        self.assertTrue(target.exists(), "旧目标不能被删除")
        self.assertEqual(target.read_bytes(), b"old")
        self.assertTrue(source.exists(), "源文件必须保留")

    def test_operator_rejects_unknown_operation_by_normalizing(self):
        operator = MediaFileOperator(str(self.dst / "date_files.json"), str(self.dst), "复制")
        self.assertEqual(operator.operation, "copy")

    def test_operator_skips_when_target_exists(self):
        self._write(self.src / "a.jpg")
        self._write(self.dst / "out" / "a.jpg")
        status, _ = MediaFileOperator(
            str(self.dst / "d.json"), str(self.dst), "copy"
        )._perform_file_operation(str(self.src / "a.jpg"),
                                  str(self.dst / "out" / "a.jpg"),
                                  "skip")
        self.assertEqual(status, "skipped")

    def test_operator_fails_cleanly_when_target_is_directory(self):
        source = self._write(self.src / "a.jpg")
        (self.dst / "a.jpg").mkdir()
        status, message = MediaFileOperator(
            str(self.dst / "d.json"), str(self.dst), "move"
        )._perform_file_operation(str(source), str(self.dst / "a.jpg"), "overwrite")
        self.assertEqual(status, "failed")
        self.assertIn("目录", message)
        self.assertTrue(source.exists())

    def test_classification_levels(self):
        class FakeConfig:
            def __init__(self, level):
                self.level = level

            def get(self, section, key, default=None):
                return default

            def get_classification_level(self):
                return self.level

        for level, expected_parts in (("year", 1), ("month", 2), ("day", 3)):
            operator = MediaFileOperator(str(self.dst / "d.json"), str(self.dst), "copy",
                                         FakeConfig(level))
            target_dir = Path(operator._create_folder_structure("2024-5-1"))
            self.assertEqual(len(target_dir.relative_to(self.dst).parts), expected_parts,
                             f"classification_level={level}")

    def test_operator_works_without_config_manager(self):
        """hasattr(self, 'config_manager') 永远是 True，旧实现在这里抛 AttributeError。"""
        self._write(self.src / "a.jpg")
        operator = MediaFileOperator(str(self.dst / "d.json"), str(self.dst), "copy", None)
        target_dir = Path(operator._create_folder_structure("2024-5-1"))
        self.assertTrue(target_dir.is_dir())


class TestFilenameExtraction(unittest.TestCase):
    """相机/手机常见命名必须能识别（旧实现全部返回 None）。"""

    @classmethod
    def setUpClass(cls):
        from extractors.filename import FileNameDateExtractor

        patterns = []
        patterns_file = PROJECT_DIR / "patterns.json"
        if patterns_file.exists():
            patterns = json.loads(patterns_file.read_text(encoding="utf-8")).get("FileNamePatterns", [])
        cls.extractor = FileNameDateExtractor({"patterns": patterns, "max_years_past": 30})

    def assertDate(self, filename, expected):
        actual = self.extractor.extract(filename)
        self.assertEqual(actual, expected, f"{filename} -> {actual}")

    def test_compact_yyyymmdd(self):
        for name in ("IMG_20250315_123456.jpg", "20250315_123456.jpg",
                     "VID_20250315_120000_1.mp4", "IMG-20250315-WA0001.jpg"):
            self.assertDate(name, datetime(2025, 3, 15))
        self.assertDate("20250115.jpg", datetime(2025, 1, 15))

    def test_time_of_day_preserved(self):
        self.assertDate("2025-03-15-12-30-45.mp4", datetime(2025, 3, 15, 12, 30, 45))
        self.assertDate("Screenshot_2025-03-15-12-30-45.png", datetime(2025, 3, 15, 12, 30, 45))
        self.assertDate("WeChat_20250315123045.mp4", datetime(2025, 3, 15, 12, 30, 45))

    def test_dotted_date_without_extension_stripped(self):
        self.assertDate("2023.05.06.12.30.45.jpg", datetime(2023, 5, 6, 12, 30, 45))

    def test_no_date_returns_none(self):
        self.assertIsNone(self.extractor.extract("photo(1).jpeg"))
        self.assertIsNone(self.extractor.extract("无日期文件.jpg"))
        self.assertIsNone(self.extractor.extract("DSC_0001.JPG"))

    def test_invalid_date_rejected(self):
        self.assertIsNone(self.extractor.extract("2025-13-45.jpg"))

    def test_bad_regex_does_not_break_extractor(self):
        from extractors.filename import FileNameDateExtractor

        extractor = FileNameDateExtractor({"patterns": [{"name": "bad", "pattern": "([a-z"}],
                                          "max_years_past": 30})
        # 不能抛异常：坏正则在构造时就被跳过并记录错误
        self.assertIsNone(extractor.extract("photo.jpg"))
        # 快速年份扫描仍然可用（不依赖配置的正则）
        self.assertEqual(extractor.extract("20250315.jpg"), datetime(2025, 3, 15))
        self.assertEqual(dict(extractor.match_stats), {})

    def test_match_stats_only_counts_success(self):
        from extractors.filename import FileNameDateExtractor

        # 用两位年份写法，确保只有配置的正则能命中（年份扫描只认 4 位年份）
        patterns = [{"name": "p", "pattern": r"IMG(\d{2})(\d{2})(\d{2})",
                     "group_mapping": {"year": 1, "month": 2, "day": 3}}]
        extractor = FileNameDateExtractor({"patterns": patterns, "max_years_past": 30})
        self.assertIsNone(extractor.extract("IMG259945.jpg"))    # 非法日期：不计数
        self.assertEqual(dict(extractor.match_stats), {})
        self.assertEqual(extractor.extract("IMG251231.jpg"), datetime(2025, 12, 31))
        self.assertEqual(dict(extractor.match_stats), {"p": 1})


class TestDateSelection(unittest.TestCase):
    """
    判定规则：单文件时间点聚类，取最早事件。

    权重机制已废弃 —— 它与候选值无关，无法表达"时间只单向变晚"这条物理规律。
    """

    def test_earliest_cluster_wins_regardless_of_weight(self):
        """权重完全被忽略：更早的事件永远胜出，哪怕它的"权重"最低。"""
        from algorithm.date_selection import select_best_date

        early = datetime(2024, 1, 1)
        late = datetime(2025, 3, 15, 10, 0)
        candidates = [
            (late, "E1", 1.0),
            (late, "E2", 1.0),
            (early, "E3", 3.0),
        ]
        self.assertEqual(select_best_date(candidates), (early, "E3"))

    def test_latest_is_never_chosen(self):
        """最晚的那个几乎必然是后处理动作，绝不能被采用。"""
        from algorithm.date_selection import select_best_date

        early = datetime(2024, 1, 1)
        late = datetime(2025, 3, 15, 10, 0)
        candidates = [(late, "E1", 9.0), (late, "E2", 9.0), (early, "E3", 0.1)]
        self.assertEqual(select_best_date(candidates), (early, "E3"))

    def test_same_day_cluster_is_one_event(self):
        """相差不到 1 天视为同一事件（时区/写入延迟都在这个范围内）。"""
        from algorithm.date_selection import select_best_date

        a = datetime(2025, 5, 1, 12, 0)
        b = datetime(2025, 5, 1, 4, 0)   # 8 小时时区差
        self.assertEqual(select_best_date([(a, "E1", 1.0), (b, "E2", 1.0)]),
                         (b, "E2"))

    def test_placeholder_values_rejected(self):
        """QuickTime 1904 零值 / Unix 1970 零值都不是真实日期。"""
        from algorithm.date_selection import select_best_date

        real = datetime(2021, 2, 6, 12, 42)
        self.assertEqual(
            select_best_date([(datetime(1904, 1, 1), "E1", 1.0), (real, "E2", 1.0)]),
            (real, "E2"))
        self.assertIsNone(select_best_date([(datetime(1904, 1, 1), "E1", 1.0)]))
        self.assertIsNone(select_best_date([(datetime(1970, 1, 1), "E1", 1.0)]))

    def test_single_result(self):
        from algorithm.date_selection import select_best_date

        only = (datetime(2025, 5, 1), "E1", 1.0)
        self.assertEqual(select_best_date([only]), (only[0], "E1"))

    def test_empty(self):
        from algorithm.date_selection import select_best_date

        self.assertIsNone(select_best_date([]))


class TestLanguages(unittest.TestCase):
    def test_key_parity(self):
        from resources.languages import LANGUAGE_MAP

        zh, en = LANGUAGE_MAP["zh"], LANGUAGE_MAP["en"]
        self.assertEqual(sorted(set(zh) - set(en)), [], "英文缺少这些键")
        self.assertEqual(sorted(set(en) - set(zh)), [], "中文缺少这些键")

    def test_overwrite_key_is_label_not_question(self):
        from resources.languages import LANGUAGE_MAP

        # 历史上 "overwrite" 键被重复定义，后一个（问句）覆盖了前一个（按钮文案），
        # 导致下拉框显示成"是否覆盖? / Overwrite?"
        for lang in ("zh", "en"):
            label = LANGUAGE_MAP[lang]["overwrite"]
            self.assertNotIn("?", label)
            self.assertIn("overwrite_confirm", LANGUAGE_MAP[lang])

    def test_no_duplicate_keys_in_source(self):
        source = (PROJECT_DIR / "resources" / "languages.py").read_text(encoding="utf-8")
        import ast

        tree = ast.parse(source)
        for node in ast.walk(tree):
            if isinstance(node, ast.Dict):
                keys = [ast.literal_eval(k) for k in node.keys
                        if isinstance(k, ast.Constant)]
                duplicates = {k for k in keys if keys.count(k) > 1}
                self.assertEqual(duplicates, set(), f"字典存在重复键: {duplicates}")


class TestCoreRecords(unittest.TestCase):
    """记录文件必须原子写入，损坏时隔离而不是静默清空。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.src = self.tmp / "src"
        self.out = self.tmp / "out"
        self.src.mkdir()
        self.out.mkdir()

    def _organizer(self):
        from core.organizer import MediaOrganizer

        return MediaOrganizer(
            source_dir=str(self.src),
            output_dir=str(self.out),
            supported_formats={".jpg"},
            scan_all_files=False,
        )

    def test_duplicate_basenames_are_reported_not_lost(self):
        name = "2025-03-15_120000.jpg"
        (self.src / "A").mkdir()
        (self.src / "B").mkdir()
        (self.src / "A" / name).write_bytes(b"a")
        (self.src / "B" / name).write_bytes(b"b")

        organizer = self._organizer()
        organizer.process_files()

        # 一个进入成功记录，另一个必须出现在失败清单里，绝不能凭空消失
        recorded = sum(len(files) for files in organizer.detail_config["files"].values())
        unparsed = organizer.error_config["Unparsed"]
        self.assertEqual(recorded, 1)
        self.assertEqual(len(unparsed), 1)
        self.assertEqual(organizer.failed_count, 1)
        self.assertEqual(organizer.processed_count + organizer.failed_count, 2)

    def test_records_are_written_atomically(self):
        (self.src / "2025-03-15_120000.jpg").write_bytes(b"x")
        organizer = self._organizer()
        organizer.process_files()

        detail = Path(organizer.detail_file)
        self.assertTrue(detail.exists())
        json.loads(detail.read_text(encoding="utf-8"))  # 必须是合法 JSON
        self.assertFalse(Path(str(detail) + ".part").exists())

    def test_corrupt_record_is_quarantined(self):
        detail = self.out / "date_files.json"
        detail.write_text("{broken", encoding="utf-8")
        organizer = self._organizer()
        self.assertTrue(organizer.config_load_errors, "损坏文件必须被记录下来告知用户")
        self.assertTrue(list(self.out.glob("date_files.json.corrupt-*")),
                        "损坏的记录文件必须被隔离保留")

    def test_second_run_does_not_accumulate_old_records(self):
        (self.src / "2025-03-15_120000.jpg").write_bytes(b"x")
        organizer = self._organizer()
        organizer.process_files()
        first = json.loads(Path(organizer.detail_file).read_text(encoding="utf-8"))

        # 删掉源文件后重新分析：旧记录必须消失（旧实现会一直累积）
        (self.src / "2025-03-15_120000.jpg").unlink()
        organizer2 = self._organizer()
        organizer2.process_files()
        second = json.loads(Path(organizer2.detail_file).read_text(encoding="utf-8"))
        self.assertEqual(first["files"] and True, True)
        self.assertEqual(second["files"], {})


class TestEndToEnd(unittest.TestCase):
    """
    端到端：分析 → 执行（复制）。
    覆盖 config → ExtractorFactory → MediaOrganizer → record JSON → MediaFileOperator 全链路。
    使用单进程模式（多进程需要能创建进程池，部分受限环境不支持）。
    """

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.src = self.tmp / "src"
        self.out = self.tmp / "out"
        self.src.mkdir()
        self.out.mkdir()

        config = {
            "source_dir": str(self.src),
            "output_dir": str(self.out),
            "detail_file": "date_files.json",
            "error_file": "unparsed_files.json",
            "stats_file": "processing_stats.json",
            "supported_formats": [".jpg", ".mp4"],
            "progress_interval": 10,
            "file_operation": "copy",
            "exist_action": "skip",
            "language": "zh",
            "use_multiprocess": False,
            "scan_all_files": False,
            "max_years_past": 30,
            "classification_level": "day",
            "date_extractors": [
                {"name": "FileNameDateExtractor", "enabled": True, "config": {}},
            ],
        }
        (self.tmp / "config.json").write_text(json.dumps(config), encoding="utf-8")
        (self.tmp / "patterns.json").write_text(
            json.dumps({"FileNamePatterns": []}), encoding="utf-8")

    def test_analyze_then_copy(self):
        from core.service import BusinessService
        from infra.config import ConfigManager

        (self.src / "IMG_20250315_120000.jpg").write_bytes(b"a")
        (self.src / "2024-07-01_080000.jpg").write_bytes(b"b")
        (self.src / "no_date_here.jpg").write_bytes(b"c")

        manager = ConfigManager(base_dir=str(self.tmp))
        service = BusinessService(manager)

        result = service.analyze_files(str(self.src), str(self.out))
        self.assertEqual(result["success_count"], 2)
        self.assertEqual(result["failed_count"], 1)

        detail = json.loads((self.out / "date_files.json").read_text(encoding="utf-8"))
        self.assertIn("2025-3-15", detail["files"])
        self.assertIn("2024-7-1", detail["files"])

        unparsed = json.loads((self.out / "unparsed_files.json").read_text(encoding="utf-8"))
        self.assertIn("no_date_here.jpg", unparsed["Unparsed"])

        # 执行复制
        outcome = service.execute_operation(str(self.src), str(self.out),
                                            operation_type=None, exist_action=None)
        results = outcome["results"]
        self.assertEqual(len(results["success"]), 2, results)
        self.assertEqual(results["failed"], [])
        self.assertEqual(outcome["operation"], "copy")

        copied = sorted(p.name for p in self.out.rglob("*.jpg"))
        self.assertEqual(copied, ["2024-07-01_080000.jpg", "IMG_20250315_120000.jpg"])
        # 源文件必须仍然存在（copy 不动源）
        self.assertTrue((self.src / "IMG_20250315_120000.jpg").exists())

        # 再次执行：同名策略 skip，应当全部跳过而不是失败
        again = service.execute_operation(str(self.src), str(self.out))
        self.assertEqual(len(again["results"]["success"]), 0)
        self.assertEqual(len(again["results"]["skipped"]), 2)

    def test_execute_without_records_raises_clear_error(self):
        from core.service import BusinessService
        from infra.config import ConfigManager

        manager = ConfigManager(base_dir=str(self.tmp))
        service = BusinessService(manager)
        with self.assertRaises(FileNotFoundError):
            service.execute_operation(str(self.src), str(self.out))


if __name__ == "__main__":
    unittest.main(verbosity=2)
