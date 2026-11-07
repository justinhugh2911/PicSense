"""
分析缓存与报告统计的回归测试
============================

覆盖两块新能力：

1. **SQLite 分析缓存**（`analysis_cache.py`）
   - 第二次分析未变化的文件应命中缓存，不再重复读取 EXIF
   - 文件内容/时间变了要重新分析
   - 提取配置（规则/权重/范围）变了要重新分析
   - 缓存数据库损坏时分析照常进行（只是不缓存）

2. **报告统计**（`core.MediaOrganizer.generate_analysis_report`）
   - 提取器提取率 / 采纳率
   - 年份分布
   - 最有用 / 从未命中的文件名规则
"""

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

from infra.analysis_cache import AnalysisCache, compute_config_signature
from infra.config import ConfigManager


def _write_config(base: Path, **overrides) -> ConfigManager:
    config = {
        "source_dir": "",
        "output_dir": str(base / "out"),
        "detail_file": "date_files.json",
        "error_file": "unparsed_files.json",
        "stats_file": "processing_stats.json",
        "supported_formats": [".jpg"],
        "progress_interval": 10,
        "file_operation": "copy",
        "exist_action": "skip",
        "language": "zh",
        "use_multiprocess": False,
        "use_analysis_cache": True,
        "scan_all_files": False,
        "max_years_past": 30,
        "classification_level": "day",
        "date_extractors": [
            {"name": "FileNameDateExtractor", "enabled": True, "config": {}},
        ],
    }
    config.update(overrides)
    (base / "config.json").write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
    if not (base / "patterns.json").exists():
        (base / "patterns.json").write_text(
            json.dumps({"FileNamePatterns": []}), encoding="utf-8")
    return ConfigManager(base_dir=str(base))


class TestAnalysisCacheUnit(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.files = self.tmp / "src"
        self.files.mkdir()

    def _make(self, name: str, content: bytes = b"x") -> Path:
        path = self.files / name
        path.write_bytes(content)
        return path

    def test_signature_changes_with_config(self):
        manager = _write_config(self.tmp)
        first = compute_config_signature(manager)
        self.assertEqual(first, compute_config_signature(manager))

        # 关掉一个提取器 → 参与识别的集合变了 → 指纹变化 → 缓存失效
        manager.config["date_extractors"][0]["enabled"] = False
        self.assertNotEqual(first, compute_config_signature(manager))

    def test_weight_no_longer_affects_signature(self):
        """权重已废弃：残留的 weight 字段不应再让整份缓存失效。"""
        manager = _write_config(self.tmp)
        first = compute_config_signature(manager)
        manager.config["date_extractors"][0]["weight"] = 9.9
        self.assertEqual(first, compute_config_signature(manager))

    def test_signature_changes_with_patterns(self):
        manager = _write_config(self.tmp)
        first = compute_config_signature(manager)
        manager.patterns = {"FileNamePatterns": [{"name": "x", "pattern": r"\d{4}"}]}
        self.assertNotEqual(first, compute_config_signature(manager))

    def test_store_and_lookup(self):
        path = self._make("a.jpg")
        stat = path.stat()
        cache = AnalysisCache(self.tmp / "c.db", "sig-1")
        try:
            self.assertIsNone(cache.lookup(str(path), stat.st_size, stat.st_mtime_ns))
            cache.store(str(path), stat.st_size, stat.st_mtime_ns,
                        __import__("datetime").datetime(2024, 5, 1), "E", "rule")
            hit = cache.lookup(str(path), stat.st_size, stat.st_mtime_ns)
            self.assertIsNotNone(hit)
            self.assertEqual(hit[1], "E")
            self.assertEqual(hit[2], "rule")
            self.assertEqual(cache.hits, 1)
        finally:
            cache.close()

    def test_different_signature_misses(self):
        path = self._make("a.jpg")
        stat = path.stat()
        cache = AnalysisCache(self.tmp / "c.db", "sig-A")
        import datetime
        cache.store(str(path), stat.st_size, stat.st_mtime_ns,
                    datetime.datetime(2024, 5, 1), "E", "")
        cache.commit()
        cache.close()

        other = AnalysisCache(self.tmp / "c.db", "sig-B")
        try:
            self.assertIsNone(
                other.lookup(str(path), stat.st_size, stat.st_mtime_ns),
                "配置指纹不同时必须重新分析",
            )
        finally:
            other.close()

    def test_size_change_misses(self):
        path = self._make("a.jpg", b"12345")
        stat = path.stat()
        cache = AnalysisCache(self.tmp / "c.db", "sig")
        import datetime
        cache.store(str(path), stat.st_size, stat.st_mtime_ns,
                    datetime.datetime(2024, 5, 1), "E", "")
        cache.commit()
        try:
            self.assertIsNone(cache.lookup(str(path), stat.st_size + 1, stat.st_mtime_ns),
                              "文件大小变化必须重新分析")
        finally:
            cache.close()

    def test_disabled_cache_is_noop(self):
        path = self._make("a.jpg")
        cache = AnalysisCache(self.tmp / "c.db", "sig", enabled=False)
        try:
            cached, pending = cache.split([str(path)])
            self.assertEqual(cached, {})
            self.assertEqual(pending, [str(path)])
            self.assertFalse((self.tmp / "c.db").exists(), "禁用时不应创建数据库文件")
        finally:
            cache.close()

    def test_corrupt_db_falls_back_gracefully(self):
        db = self.tmp / "analysis_cache.db"
        db.write_bytes(b"this is not a sqlite database")
        cache = AnalysisCache(db, "sig")
        try:
            # 要么标记为不可用，要么能读（都算"不崩溃"）
            cached, pending = cache.split([str(self.tmp / "none.jpg")])
            self.assertEqual(cached, {})
        finally:
            cache.close()

    def test_prune_missing_only_touches_source_dir(self):
        a = self._make("a.jpg")
        outside = self.tmp / "other"
        outside.mkdir()
        b = outside / "b.jpg"
        b.write_bytes(b"y")

        cache = AnalysisCache(self.tmp / "c.db", "sig")
        import datetime
        for path in (a, b):
            stat = path.stat()
            cache.store(str(path), stat.st_size, stat.st_mtime_ns,
                        datetime.datetime(2024, 5, 1), "E", "")
        cache.commit()

        a.unlink()
        b.unlink()
        removed = cache.prune_missing(str(self.files))
        try:
            # 只应清理 src 下的记录，other/ 下的记录保留
            self.assertGreaterEqual(removed, 1)
            rows = cache._conn.execute("SELECT path FROM file_dates").fetchall()
            paths = {row[0] for row in rows}
            self.assertNotIn(str(a), paths)
            self.assertIn(str(b), paths)
        finally:
            cache.close()


class TestCacheInAnalysis(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.src = self.tmp / "src"
        self.out = self.tmp / "out"
        self.src.mkdir()
        self.out.mkdir()
        (self.src / "IMG_20250315_120000.jpg").write_bytes(b"a")
        (self.src / "2024-07-01_080000.jpg").write_bytes(b"b")

    def _organizer(self, manager=None):
        from core.organizer import MediaOrganizer

        manager = manager or _write_config(self.tmp)
        return MediaOrganizer(
            source_dir=str(self.src),
            output_dir=str(self.out),
            supported_formats={".jpg"},
            scan_all_files=False,
            config_manager=manager,
        )

    def test_second_run_hits_cache(self):
        first = self._organizer()
        first.process_files()
        self.assertEqual(first.processed_count, 2)
        self.assertEqual(first.cache_summary.get("hits"), 0)

        second = self._organizer()
        second.process_files()
        self.assertEqual(second.processed_count, 2, "缓存命中也要计入成功")
        self.assertEqual(second.cache_summary.get("hits"), 2)
        self.assertEqual(second.cache_summary.get("misses"), 0)

    def test_changed_file_is_recomputed(self):
        self._organizer().process_files()

        time.sleep(0.01)
        (self.src / "IMG_20250315_120000.jpg").write_bytes(b"changed-content")

        again = self._organizer()
        again.process_files()
        self.assertEqual(again.cache_summary.get("hits"), 1)
        self.assertEqual(again.cache_summary.get("misses"), 1)

    def test_changed_config_invalidates_cache(self):
        self._organizer().process_files()

        manager = _write_config(self.tmp)
        # 改变"参与识别的提取器集合" → 缓存必须失效
        manager.config["date_extractors"][0]["enabled"] = False
        manager.save_config()

        again = self._organizer(manager)
        again.process_files()
        self.assertEqual(again.cache_summary.get("hits"), 0,
                         "参与识别的提取器变了就必须全部重新分析")

    def test_cache_can_be_disabled(self):
        manager = _write_config(self.tmp, use_analysis_cache=False)
        org = self._organizer(manager)
        org.process_files()
        self.assertFalse(org.cache_summary.get("enabled"))


class TestReportStatistics(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.src = self.tmp / "src"
        self.out = self.tmp / "out"
        self.src.mkdir()
        self.out.mkdir()

        patterns = [
            # 两位年份写法：内置快速扫描只认 4 位年份，因此只有这条规则能命中
            {"name": "命中规则", "pattern": r"HIT_(\d{2})-(\d{2})-(\d{2})",
             "group_mapping": {"year": 1, "month": 2, "day": 3}},
            {"name": "从不命中规则", "pattern": r"NEVER_(\d{4})-(\d{2})-(\d{2})",
             "group_mapping": {"year": 1, "month": 2, "day": 3}},
        ]
        (self.tmp / "patterns.json").write_text(
            json.dumps({"FileNamePatterns": patterns}, ensure_ascii=False), encoding="utf-8")

        self.manager = _write_config(self.tmp, use_analysis_cache=False)
        self.manager.patterns = {"FileNamePatterns": patterns}

        # 构造跨年份、且规则命中的文件
        #   HIT_24-05-01 走自定义规则（两位年份）
        #   其余走内置快速扫描（4 位年份）
        for name in ("HIT_24-05-01.jpg", "HIT_24-06-01.jpg",
                     "HIT_23-01-01.jpg", "2022-12-31_235959.jpg"):
            (self.src / name).write_bytes(b"x")

    def test_report_contains_new_sections(self):
        from core.organizer import MediaOrganizer

        organizer = MediaOrganizer(
            source_dir=str(self.src),
            output_dir=str(self.out),
            supported_formats={".jpg"},
            scan_all_files=False,
            config_manager=self.manager,
        )
        organizer.process_files()
        report = organizer.generate_analysis_report("copy")

        self.assertIn("提取器统计", report)
        self.assertIn("FileNameDateExtractor", report)
        self.assertIn("年份分布", report)
        self.assertIn("文件名规则使用情况", report)
        self.assertIn("最有用", report)

        # 年份分布要真的按年份分组
        self.assertIn("2024", report)
        self.assertIn("2023", report)
        self.assertIn("2022", report)

        # 从不命中的规则要出现在"从未命中"里
        self.assertIn("从未命中", report)
        self.assertIn("从不命中规则", report)

        # 命中规则应被统计，且内置扫描也要单独成行
        self.assertGreaterEqual(organizer.pattern_match_stats.get("命中规则", 0), 3)
        self.assertGreaterEqual(organizer.pattern_win_stats.get("命中规则", 0), 1)
        from extractors.filename import BUILTIN_PATTERN_NAME
        self.assertGreaterEqual(organizer.pattern_match_stats.get(BUILTIN_PATTERN_NAME, 0), 1,
                                "内置快速扫描必须被单独统计，否则报告会误判自定义规则全都无效")

    def test_year_distribution_counts(self):
        from core.organizer import MediaOrganizer

        organizer = MediaOrganizer(
            source_dir=str(self.src),
            output_dir=str(self.out),
            supported_formats={".jpg"},
            scan_all_files=False,
            config_manager=self.manager,
        )
        organizer.process_files()
        distribution = organizer._year_distribution()
        self.assertEqual(distribution.get(2024), 2)
        self.assertEqual(distribution.get(2023), 1)
        self.assertEqual(distribution.get(2022), 1)


class TestPatternsSingleSourceOfTruth(unittest.TestCase):
    """config.json 与 patterns.json 不能各存一份规则。"""

    def test_factory_prefers_patterns_json(self):
        tmp = Path(tempfile.mkdtemp())
        manager = _write_config(tmp)
        # 模拟用户在魔术工具里新增规则
        new_rule = {"name": "只有 patterns.json 有", "pattern": r"ONLY_(\d{4})(\d{2})(\d{2})",
                    "group_mapping": {"year": 1, "month": 2, "day": 3}}
        manager.patterns = {"FileNamePatterns": [new_rule]}
        manager.save_patterns()

        from extractors.factory import ExtractorFactory

        extractors = ExtractorFactory.create_extractors(
            manager.get_extractors_config(), base_dir=str(tmp), max_years_past=30)
        filename_extractor = next(e for e in extractors if e.name == "FileNameDateExtractor")
        names = [p.get("name") for p in filename_extractor.patterns]
        self.assertIn("只有 patterns.json 有", names)
        from datetime import datetime
        self.assertEqual(filename_extractor.extract("ONLY_20240105.jpg"),
                         datetime(2024, 1, 5))

    def test_embedded_patterns_are_migrated_out(self):
        tmp = Path(tempfile.mkdtemp())
        embedded = [{"name": "内嵌规则", "pattern": r"EMB_(\d{4})(\d{2})(\d{2})",
                     "group_mapping": {"year": 1, "month": 2, "day": 3}}]
        config = {
            "file_operation": "copy", "exist_action": "skip",
            "date_extractors": [
                {"name": "FileNameDateExtractor", "enabled": True, "config": {"patterns": embedded}},
            ],
        }
        (tmp / "config.json").write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
        (tmp / "patterns.json").write_text(
            json.dumps({"FileNamePatterns": embedded}, ensure_ascii=False), encoding="utf-8")

        ConfigManager(base_dir=str(tmp))

        saved = json.loads((tmp / "config.json").read_text(encoding="utf-8"))
        extractor = next(e for e in saved["date_extractors"]
                         if e["name"] == "FileNameDateExtractor")
        self.assertNotIn("patterns", extractor.get("config", {}),
                         "内嵌规则必须迁出，避免两份规则打架")
        # patterns.json 的规则不能被删
        kept = json.loads((tmp / "patterns.json").read_text(encoding="utf-8"))
        self.assertEqual(len(kept["FileNamePatterns"]), 1)

    def test_user_patterns_survive_migration(self):
        """config 里是旧快照、patterns.json 是用户新编辑的版本 → 必须保留用户的。"""
        tmp = Path(tempfile.mkdtemp())
        old = [{"name": "旧快照", "pattern": "x", "group_mapping": {"year": 1}}]
        new = [{"name": "旧快照", "pattern": "x", "group_mapping": {"year": 1}},
               {"name": "用户新增", "pattern": r"NEW_(\d{4})(\d{2})(\d{2})",
                "group_mapping": {"year": 1, "month": 2, "day": 3}}]
        config = {
            "date_extractors": [
                {"name": "FileNameDateExtractor", "enabled": True,
                 "config": {"patterns": old}},
            ],
        }
        (tmp / "config.json").write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
        (tmp / "patterns.json").write_text(
            json.dumps({"FileNamePatterns": new}, ensure_ascii=False), encoding="utf-8")

        ConfigManager(base_dir=str(tmp))

        kept = json.loads((tmp / "patterns.json").read_text(encoding="utf-8"))
        names = [p["name"] for p in kept["FileNamePatterns"]]
        self.assertIn("用户新增", names, "迁移绝不能覆盖用户新编辑的规则")


if __name__ == "__main__":
    unittest.main(verbosity=2)
