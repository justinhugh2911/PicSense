"""
``dedup`` 模块单元测试（纯标准库 unittest，不需要 pytest）
=========================================================

运行::

    python -m unittest tests.test_dedup -v
    # 或
    python -m unittest discover -s tests -t . -v

覆盖点（都对应真实会踩到的坑）：

1. 第 1 级：大小唯一的文件不会被判为重复；
2. 第 2 级：同大小但内容不同不会被判为重复；
3. 第 3 级：头部/尾部采样完全相同、只有中间部分不同的文件，
   **必须靠全量哈希**才能区分 —— 模糊哈希绝不能用来定性重复；
4. 空文件：多个空文件应视为重复，且不能崩；
5. 增量缓存：第二次运行命中缓存且不再重算哈希（用 monkeypatch 数调用次数）；
6. ``dry_run=True`` 不产生任何文件改动；
7. ``action="move"`` 真的移动、原文件消失、每组第一个文件仍在；
8. 受保护的记录文件（config.json / dedup_fingerprints.db 等）不参与去重、不会被删；
9. SQLite 指纹库的增删改查与按 full_hash 聚合；
10. BusinessService.find_duplicates / resolve_duplicates 的返回值可 JSON 序列化。
"""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

PROJECT_DIR = Path(__file__).resolve().parent.parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

from core import dedup  # noqa: E402
from core.service import BusinessService  # noqa: E402


def _write(path: Path, data: bytes) -> Path:
    """写文件（自动建父目录）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


class _DedupTestCase(unittest.TestCase):
    """公共夹具：临时目录 + 临时指纹库（绝不碰程序目录里的真指纹库）。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="bp_dedup_test_")
        self.tmp_path = Path(self._tmp.name)
        self.root = self.tmp_path / "src"
        self.root.mkdir()
        self.db_path = str(self.tmp_path / "data.db")

    def tearDown(self):
        self._tmp.cleanup()

    def find(self, **kwargs):
        """以临时指纹库调用 find_duplicates。"""
        kwargs.setdefault("db_path", self.db_path)
        return dedup.find_duplicates(str(self.root), **kwargs)

    @staticmethod
    def _group_of(report, name):
        """返回包含指定文件名的重复组（找不到返回 None）。"""
        for group in report.groups:
            if any(os.path.basename(path) == name for path in group.files):
                return group
        return None


# --------------------------------------------------------------------------- #
# 三级流水线
# --------------------------------------------------------------------------- #
class TestTier1SizeGrouping(_DedupTestCase):
    """第 1 级：按大小分组，大小唯一的文件直接排除。"""

    def test_unique_size_never_duplicate(self):
        _write(self.root / "a.bin", b"A" * 10)
        _write(self.root / "b.bin", b"B" * 20)
        _write(self.root / "c.bin", b"C" * 30)

        report = self.find()

        self.assertEqual(report.groups, [])
        self.assertEqual(report.total_duplicate_files, 0)
        self.assertEqual(report.stats["scanned_files"], 3)
        self.assertEqual(report.stats["tier1_excluded"], 3)
        self.assertEqual(report.stats["tier1_candidates"], 0)
        # 第 1 级就全排除了，不应该有任何哈希计算
        self.assertEqual(report.stats["tier2_excluded"], 0)
        self.assertEqual(report.stats["tier3_hashed"], 0)

    def test_same_size_enters_tier2(self):
        _write(self.root / "a.bin", b"A" * 10)
        _write(self.root / "b.bin", b"B" * 10)

        report = self.find()

        self.assertEqual(report.stats["tier1_excluded"], 0)
        self.assertEqual(report.stats["tier1_candidates"], 2)


class TestTier2SameSizeDifferentContent(_DedupTestCase):
    """第 2 级：同大小但内容不同 → 不算重复（且不应浪费全量哈希）。"""

    def test_same_size_different_content_not_duplicate(self):
        # 只有 100 字节：模糊哈希实际覆盖了全文，第 2 级就能排除
        _write(self.root / "a.bin", b"A" * 100)
        _write(self.root / "b.bin", b"B" * 100)

        report = self.find()

        self.assertEqual(report.groups, [])
        self.assertEqual(report.stats["tier2_excluded"], 2)
        self.assertEqual(report.stats["tier3_hashed"], 0)

    def test_big_files_different_head_not_duplicate(self):
        _write(self.root / "a.bin", b"A" * 200_000)
        _write(self.root / "b.bin", b"B" * 200_000)

        report = self.find()

        self.assertEqual(report.groups, [])
        self.assertEqual(report.stats["tier3_hashed"], 0)


class TestTier3FullHashConfirms(_DedupTestCase):
    """第 3 级：只有全量哈希相同才算重复。"""

    def test_identical_content_is_duplicate(self):
        payload = b"same-content-" * 800  # 10400 字节
        _write(self.root / "f1.bin", payload)
        _write(self.root / "f2.bin", payload)
        _write(self.root / "sub" / "f3.bin", payload)

        report = self.find()

        self.assertEqual(report.total_groups, 1)
        self.assertEqual(report.total_duplicate_files, 3)
        self.assertEqual(report.total_wasted_bytes, len(payload) * 2)
        group = report.groups[0]
        self.assertEqual(sorted(group.files),
                         sorted([str(self.root / "f1.bin"),
                                 str(self.root / "f2.bin"),
                                 str(self.root / "sub" / "f3.bin")]))
        self.assertEqual(group.hash, dedup.compute_full_hash(str(self.root / "f1.bin")))
        # 三个文件都进了第 3 级
        self.assertEqual(report.stats["tier3_hashed"], 3)

    def test_head_and_tail_equal_but_middle_differs(self):
        """
        头部 4KB 相同、尾部 4KB 也相同，只有中间不同。

        模糊哈希完全相同 → 必须进入第 3 级；全量哈希不同 → 不能判为重复。
        """
        head = b"H" * dedup.SAMPLE_HEAD_BYTES
        tail = b"T" * dedup.SAMPLE_TAIL_BYTES
        payload_a = head + b"1" * 4096 + tail
        payload_b = head + b"2" * 4096 + tail
        self.assertEqual(len(payload_a), len(payload_b))

        path_a = _write(self.root / "a.bin", payload_a)
        path_b = _write(self.root / "b.bin", payload_b)

        # 先确认前提成立：模糊哈希确实相同（否则这个用例没测到点子上）
        self.assertEqual(dedup.compute_fuzzy_hash(str(path_a)),
                         dedup.compute_fuzzy_hash(str(path_b)))

        report = self.find()

        self.assertEqual(report.groups, [])
        # 两个文件都被第 2 级放行，且都做了全量哈希
        self.assertEqual(report.stats["tier2_candidates"], 2)
        self.assertEqual(report.stats["tier3_hashed"], 2)

    def test_empty_files_are_duplicates(self):
        _write(self.root / "empty1.bin", b"")
        _write(self.root / "empty2.bin", b"")
        _write(self.root / "empty3.bin", b"")

        report = self.find()

        self.assertEqual(report.total_groups, 1)
        group = report.groups[0]
        self.assertEqual(group.size, 0)
        self.assertEqual(len(group.files), 3)
        # 空文件浪费 0 字节，但不能崩、也不能漏判
        self.assertEqual(group.wasted_bytes, 0)
        self.assertEqual(report.total_wasted_bytes, 0)
        self.assertEqual(group.hash, dedup.compute_full_hash(str(self.root / "empty1.bin")))

    def test_single_empty_file_is_not_duplicate(self):
        _write(self.root / "empty.bin", b"")
        _write(self.root / "other.bin", b"x" * 5)

        report = self.find()

        self.assertEqual(report.groups, [])
        self.assertEqual(report.stats["tier1_excluded"], 2)


# --------------------------------------------------------------------------- #
# 增量缓存
# --------------------------------------------------------------------------- #
class TestIncrementalCache(_DedupTestCase):
    """指纹库增量：size + mtime_ns 未变就不重算哈希。"""

    def test_second_run_hits_cache_and_skips_hashing(self):
        payload = b"cache-me-" * 1000
        _write(self.root / "c1.bin", payload)
        _write(self.root / "c2.bin", payload)

        first = self.find()
        self.assertEqual(first.total_groups, 1)
        self.assertEqual(first.stats["cache_hits"], 0)
        self.assertEqual(first.stats["tier3_hashed"], 2)
        self.assertTrue(Path(self.db_path).exists())

        with mock.patch.object(dedup, "compute_full_hash",
                               wraps=dedup.compute_full_hash) as full_spy, \
                mock.patch.object(dedup, "compute_fuzzy_hash",
                                  wraps=dedup.compute_fuzzy_hash) as fuzzy_spy:
            second = self.find()

        # 缓存命中 > 0，且完全没有重新计算哈希
        self.assertGreater(second.stats["cache_hits"], 0)
        self.assertEqual(second.stats["cache_hits"], 2)
        self.assertEqual(full_spy.call_count, 0)
        self.assertEqual(fuzzy_spy.call_count, 0)
        self.assertEqual(second.stats["tier3_hashed"], 0)
        # 结论必须与第一次一致
        self.assertEqual(second.total_groups, 1)
        self.assertEqual(second.groups[0].files, first.groups[0].files)

    def test_modified_file_is_rehashed(self):
        path = _write(self.root / "m1.bin", b"version-one" * 100)
        _write(self.root / "m2.bin", b"version-one" * 100)

        first = self.find()
        self.assertEqual(first.total_groups, 1)

        # 改写其中一个文件（大小保持一样，只有 mtime 变化）→ 缓存必须失效
        path.write_bytes(b"version-two" * 100)
        stat = path.stat()
        os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))

        second = self.find()
        self.assertEqual(second.total_groups, 0)

    def test_use_cache_false_does_not_touch_db(self):
        _write(self.root / "u1.bin", b"no-cache" * 100)
        _write(self.root / "u2.bin", b"no-cache" * 100)

        report = dedup.find_duplicates(str(self.root), db_path=self.db_path,
                                       use_cache=False)

        self.assertEqual(report.total_groups, 1)
        self.assertEqual(report.stats["cache_hits"], 0)
        self.assertFalse(Path(self.db_path).exists())

    def test_broken_callback_is_swallowed(self):
        _write(self.root / "p1.bin", b"progress" * 100)
        _write(self.root / "p2.bin", b"progress" * 100)

        def boom(current, total, message):
            raise RuntimeError("callback must not break dedup")

        report = self.find(progress_callback=boom)

        self.assertEqual(report.total_groups, 1)

    def test_progress_callback_receives_updates(self):
        _write(self.root / "q1.bin", b"progress" * 100)
        _write(self.root / "q2.bin", b"progress" * 100)
        calls = []

        report = self.find(progress_callback=lambda c, t, m: calls.append((c, t, m)))

        self.assertEqual(report.total_groups, 1)
        self.assertTrue(calls)
        # (current, total, message) 三元组形状
        self.assertEqual(len(calls[0]), 3)


# --------------------------------------------------------------------------- #
# 受保护文件 / 过滤
# --------------------------------------------------------------------------- #
class TestProtectedAndFilters(_DedupTestCase):
    def test_protected_program_files_are_skipped(self):
        payload = b"protected" * 100
        _write(self.root / "config.json", payload)
        _write(self.root / "data.db", payload)
        _write(self.root / "data.db-wal", payload)
        _write(self.root / "normal.bin", payload)

        report = self.find()

        scanned = {os.path.basename(path) for path in
                   [entry.path for entry in dedup.scan_files(str(self.root))]}
        self.assertNotIn("config.json", scanned)
        self.assertNotIn("data.db", scanned)
        # SQLite 的伴生文件同样属于本程序数据，不该被哈希
        self.assertNotIn("data.db-wal", scanned)
        self.assertEqual(report.groups, [])

    def test_exclude_names_and_extensions(self):
        payload = b"filter" * 100
        _write(self.root / "keep.jpg", payload)
        _write(self.root / "keep2.jpg", payload)
        _write(self.root / "skip.jpg", payload)   # 被 exclude_names 排除
        _write(self.root / "other.png", payload)  # 被扩展名过滤掉

        report = self.find(extensions=["jpg"], exclude_names=("skip.jpg",))

        self.assertEqual(report.total_groups, 1)
        names = sorted(os.path.basename(path) for path in report.groups[0].files)
        self.assertEqual(names, ["keep.jpg", "keep2.jpg"])
        self.assertEqual(report.stats["scanned_files"], 2)

    def test_missing_directory_raises(self):
        with self.assertRaises(FileNotFoundError):
            dedup.find_duplicates(str(self.tmp_path / "does-not-exist"),
                                  db_path=self.db_path)


# --------------------------------------------------------------------------- #
# 处理重复：dry_run / move / delete / keep 规则
# --------------------------------------------------------------------------- #
class TestResolveDryRun(_DedupTestCase):
    def test_dry_run_changes_nothing(self):
        payload = b"dry-run-" * 500
        _write(self.root / "a.bin", payload)
        _write(self.root / "b.bin", payload)
        _write(self.root / "sub" / "c.bin", payload)
        report = self.find()
        target = self.tmp_path / "moved"
        before = {str(path): path.stat().st_mtime_ns
                  for path in self.root.rglob("*") if path.is_file()}

        result = dedup.resolve_duplicates(report, action="move",
                                          target_dir=str(target), dry_run=True)

        self.assertTrue(result["dry_run"])
        self.assertEqual(result["moved"], 0)
        self.assertEqual(result["deleted"], 0)
        self.assertEqual(result["planned"], 2)
        self.assertEqual(result["planned_bytes"], len(payload) * 2)
        # 目标目录不会被创建，源文件全部原样还在
        self.assertFalse(target.exists())
        after = {str(path): path.stat().st_mtime_ns
                 for path in self.root.rglob("*") if path.is_file()}
        self.assertEqual(before, after)
        for group in report.groups:
            for path in group.files:
                self.assertTrue(os.path.exists(path))

    def test_dry_run_delete_changes_nothing(self):
        payload = b"dry-delete-" * 100
        _write(self.root / "a.bin", payload)
        _write(self.root / "b.bin", payload)
        report = self.find()

        result = dedup.resolve_duplicates(report, action="delete", dry_run=True)

        self.assertEqual(result["deleted"], 0)
        self.assertEqual(result["planned"], 1)
        self.assertTrue((self.root / "a.bin").exists())
        self.assertTrue((self.root / "b.bin").exists())


class TestResolveMove(_DedupTestCase):
    def test_move_removes_duplicates_and_keeps_first(self):
        payload = b"move-me-" * 600
        keeper = _write(self.root / "a.bin", payload)          # 路径最短 → 保留
        dup_b = _write(self.root / "sub" / "b.bin", payload)
        dup_c = _write(self.root / "sub2" / "c.bin", payload)
        report = self.find()
        self.assertEqual(report.total_groups, 1)
        target = self.tmp_path / "duplicates"

        result = dedup.resolve_duplicates(report, action="move",
                                          target_dir=str(target), dry_run=False)

        self.assertTrue(result["success"])
        self.assertEqual(result["moved"], 2)
        self.assertEqual(result["failed"], 0)
        self.assertEqual(result["moved_bytes"], len(payload) * 2)
        # 每组第一个文件仍在原位
        self.assertTrue(keeper.exists())
        self.assertEqual(report.groups[0].files[0], str(keeper))
        # 其余文件已从原位置消失，并出现在目标目录
        self.assertFalse(dup_b.exists())
        self.assertFalse(dup_c.exists())
        self.assertTrue((target / "b.bin").exists())
        self.assertTrue((target / "c.bin").exists())

    def test_move_never_touches_keeper_even_if_files_reordered(self):
        payload = b"reorder-" * 400
        keeper = _write(self.root / "a.bin", payload)
        dup = _write(self.root / "sub" / "b.bin", payload)
        report = self.find()

        # 故意把报告里的顺序反过来（保留项被挪到末尾）
        data = report.to_dict()
        data["groups"][0]["files"] = list(reversed(data["groups"][0]["files"]))
        target = self.tmp_path / "dups"

        result = dedup.resolve_duplicates(data, action="move",
                                          target_dir=str(target), dry_run=False)

        self.assertEqual(result["moved"], 1)
        self.assertTrue(keeper.exists())
        self.assertFalse(dup.exists())

    def test_move_keeps_existing_target_files(self):
        payload = b"collision-" * 300
        _write(self.root / "a.bin", payload)
        _write(self.root / "b.bin", payload)
        target = self.tmp_path / "dups"
        target.mkdir()
        existing = _write(target / "b.bin", b"do-not-overwrite")
        report = self.find()

        result = dedup.resolve_duplicates(report, action="move",
                                          target_dir=str(target), dry_run=False)

        self.assertEqual(result["moved"], 1)
        # 既有目标文件内容必须保持不变（file_ops 的安全语义）
        self.assertEqual(existing.read_bytes(), b"do-not-overwrite")
        self.assertTrue((target / "b (1).bin").exists())


class TestResolveDelete(_DedupTestCase):
    def test_delete_removes_only_duplicates(self):
        payload = b"delete-me-" * 700
        keeper = _write(self.root / "a.bin", payload)
        dup = _write(self.root / "sub" / "b.bin", payload)
        report = self.find()

        result = dedup.resolve_duplicates(report, action="delete", dry_run=False)

        self.assertTrue(result["success"])
        self.assertEqual(result["deleted"], 1)
        self.assertEqual(result["deleted_bytes"], len(payload))
        self.assertTrue(keeper.exists())
        self.assertFalse(dup.exists())
        self.assertEqual(report.groups[0].files[0], str(keeper))

    def test_keep_rule_changes_which_file_survives(self):
        payload = b"keep-rule-" * 300
        # 短路径但字典序靠后 / 长路径但字典序靠前
        short_path = _write(self.root / "z.bin", payload)
        long_path = _write(self.root / "a" / "long_name.bin", payload)
        report = self.find()

        # 默认：保留路径最短的
        dry_default = dedup.resolve_duplicates(report, action="delete", dry_run=True)
        kept_default = {item["kept"] for item in dry_default["details"]}
        self.assertEqual(kept_default, {str(short_path)})

        # keep="first"：保留字典序最小的
        dry_first = dedup.resolve_duplicates(report, action="delete", dry_run=True,
                                             keep="first")
        kept_first = {item["kept"] for item in dry_first["details"]}
        self.assertEqual(kept_first, {str(long_path)})

    def test_protected_names_are_skipped(self):
        payload = b"protected-delete-" * 100
        # 用一个会被正常扫描到的名字构造重复，然后手工把受保护名字塞进报告
        keeper = _write(self.root / "a.bin", payload)
        victim = _write(self.root / "b.bin", payload)
        report = self.find()
        data = report.to_dict()
        data["groups"][0]["files"] = [str(keeper), str(self.tmp_path / "config.json")]

        result = dedup.resolve_duplicates(data, action="delete", dry_run=False)

        self.assertEqual(result["deleted"], 0)
        self.assertEqual(result["skipped"], 1)
        self.assertTrue(keeper.exists())
        self.assertTrue(victim.exists())  # 没被列进报告的不会被碰

    def test_size_changed_since_report_is_skipped(self):
        payload = b"mutable-" * 500
        _write(self.root / "a.bin", payload)
        victim = _write(self.root / "b.bin", payload)
        report = self.find()

        # 报告生成后文件被改写（大小变了）→ 必须跳过，不能误删
        victim.write_bytes(b"changed-content")

        result = dedup.resolve_duplicates(report, action="delete", dry_run=False)

        self.assertEqual(result["deleted"], 0)
        self.assertEqual(result["skipped"], 1)
        self.assertTrue(victim.exists())

    def test_invalid_arguments(self):
        payload = b"bad-args-" * 200
        _write(self.root / "a.bin", payload)
        _write(self.root / "b.bin", payload)
        report = self.find()

        with self.assertRaises(ValueError):
            dedup.resolve_duplicates(report, action="nuke", dry_run=True)
        with self.assertRaises(ValueError):
            dedup.resolve_duplicates(report, action="move", target_dir=None, dry_run=True)
        with self.assertRaises(ValueError):
            dedup.resolve_duplicates(report, action="delete", dry_run=True, keep="bogus")
        with self.assertRaises(TypeError):
            dedup.resolve_duplicates(["not-a-report"], action="delete", dry_run=True)


# --------------------------------------------------------------------------- #
# 报告 / 指纹库
# --------------------------------------------------------------------------- #
class TestReportAndStore(_DedupTestCase):
    def test_report_text_is_bilingual(self):
        payload = b"report-" * 400
        _write(self.root / "a.bin", payload)
        _write(self.root / "b.bin", payload)

        report = self.find()
        text = report.to_text()

        self.assertIn("重复文件报告 / Duplicate File Report", text)
        self.assertIn("重复组数 / Duplicate Groups", text)
        self.assertIn("第1级排除（大小唯一）", text)
        self.assertIn("保留 / Keep:", text)
        # 可 JSON 往返
        restored = dedup.DuplicateReport.from_dict(json.loads(json.dumps(report.to_dict())))
        self.assertEqual(restored.total_groups, report.total_groups)
        self.assertEqual(restored.total_wasted_bytes, report.total_wasted_bytes)
        self.assertEqual(restored.groups[0].files, report.groups[0].files)

    def test_report_text_without_duplicates(self):
        _write(self.root / "unique.bin", b"only-one")
        text = self.find().to_text()
        self.assertIn("未发现重复文件 / No duplicate files found", text)

    def test_store_roundtrip_and_hash_groups(self):
        store = dedup.FingerprintStore(self.db_path)
        try:
            store.save_many([
                {"path": "p:/a.bin", "size": 10, "mtime_ns": 111,
                 "fuzzy_hash": "f1", "full_hash": "h1", "algorithm": "sha256"},
                {"path": "p:/b.bin", "size": 10, "mtime_ns": 222,
                 "fuzzy_hash": "f1", "full_hash": "h1", "algorithm": "sha256"},
                {"path": "p:/c.bin", "size": 20, "mtime_ns": 333,
                 "fuzzy_hash": "f2", "full_hash": "h2", "algorithm": "sha256"},
            ])
            self.assertEqual(store.count(), 3)
            row = store.get("p:/a.bin")
            self.assertEqual((row["size"], row["mtime_ns"], row["full_hash"]),
                             (10, 111, "h1"))
            self.assertEqual(set(store.get_many(["p:/a.bin", "p:/c.bin"])),
                             {"p:/a.bin", "p:/c.bin"})

            # 按 full_hash 聚合，只有 h1 有 2 个文件
            groups = store.iter_hash_groups(min_count=2)
            self.assertEqual(groups, [(10, "h1", ["p:/a.bin", "p:/b.bin"])])

            # COALESCE：新值为 None 时不能把已有哈希擦掉
            store.save_many([{"path": "p:/a.bin", "size": 10, "mtime_ns": 444,
                              "fuzzy_hash": None, "full_hash": None}])
            row = store.get("p:/a.bin")
            self.assertEqual(row["mtime_ns"], 444)
            self.assertEqual(row["full_hash"], "h1")

            # 移动后的路径同步 + 删除清理
            self.assertTrue(store.update_path("p:/b.bin", "p:/moved.bin",
                                              mtime_ns=555))
            self.assertIsNone(store.get("p:/b.bin"))
            self.assertEqual(store.get("p:/moved.bin")["mtime_ns"], 555)
            self.assertEqual(store.delete_many(["p:/a.bin"]), 1)
            self.assertIsNone(store.get("p:/a.bin"))
        finally:
            store.close()
        store.close()  # 可重复关闭


# --------------------------------------------------------------------------- #
# BusinessService 集成
# --------------------------------------------------------------------------- #
class _StubConfigManager:
    """最小配置管理器：BusinessService 去重路径只需要 base_dir。"""

    def __init__(self, base_dir):
        self.base_dir = base_dir

    def get(self, section, key, default=None):
        return default


class TestBusinessServiceIntegration(_DedupTestCase):
    def setUp(self):
        super().setUp()
        self.service = BusinessService(_StubConfigManager(str(self.tmp_path)))

    def test_find_and_resolve_returns_json_serializable_dicts(self):
        payload = b"service-" * 500
        keeper = _write(self.root / "a.bin", payload)
        dup = _write(self.root / "sub" / "b.bin", payload)

        summary = self.service.find_duplicates(str(self.root))

        # 必须是可 JSON 序列化的纯数据
        json.dumps(summary)
        self.assertTrue(summary["success"])
        self.assertEqual(summary["total_groups"], 1)
        self.assertEqual(summary["total_duplicate_files"], 2)
        self.assertEqual(summary["total_wasted_bytes"], len(payload))
        self.assertIn("重复文件报告 / Duplicate File Report", summary["report_text"])
        # 指纹库落在 base_dir 下
        self.assertEqual(Path(summary["fingerprint_db"]),
                         self.tmp_path / "data.db")
        self.assertTrue(Path(summary["fingerprint_db"]).exists())

        preview = self.service.resolve_duplicates(summary, action="move",
                                                  target_dir=str(self.tmp_path / "out"),
                                                  dry_run=True)
        json.dumps(preview)
        self.assertEqual(preview["moved"], 0)
        self.assertEqual(preview["planned"], 1)
        self.assertTrue(dup.exists())

        real = self.service.resolve_duplicates(summary, action="move",
                                               target_dir=str(self.tmp_path / "out"),
                                               dry_run=False)
        json.dumps(real)
        self.assertEqual(real["moved"], 1)
        self.assertTrue(keeper.exists())
        self.assertFalse(dup.exists())

    def test_find_duplicates_rejects_empty_or_invalid_dir(self):
        with self.assertRaises(ValueError):
            self.service.find_duplicates("")
        with self.assertRaises(FileNotFoundError):
            self.service.find_duplicates(str(self.tmp_path / "nope"))

    def test_resolve_duplicates_rejects_wrong_report_type(self):
        with self.assertRaises(TypeError):
            self.service.resolve_duplicates(12345, action="delete", dry_run=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
