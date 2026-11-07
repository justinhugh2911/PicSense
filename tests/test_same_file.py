"""
安全文件操作：源与目标相同的情况
================================

文件已经躺在正确位置时，**不能执行任何操作**。这不是"优化"，而是防错：

* ``exist_action=rename``：目标"已存在"（其实是它自己）→ 生成 ``xxx (1).jpg``
  并把文件改过去，**文件被无端改名**；跑两次变成 ``xxx (1) (1).jpg``。
* ``exist_action=overwrite``：``os.replace(f, f)`` 在 Windows 上会**刷新 mtime**，
  白白破坏文件时间 —— 与本程序"不动用户文件时间"的原则直接冲突。
* 符号链接源：``os.replace`` 移动的是链接本身，不是内容。

同路径替换的 I/O 开销其实可以忽略（只是元数据事务），所以拦它的理由是
**避免副作用**，不是省时间。
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

from core.file_operations import MediaFileOperator, is_same_file


class TestIsSameFile(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="bp_same_")
        self.tmp = Path(self._tmp.name)
        self.a = self.tmp / "a.jpg"
        self.a.write_bytes(b"data")

    def tearDown(self):
        self._tmp.cleanup()

    def test_identical_path(self):
        self.assertTrue(is_same_file(str(self.a), str(self.a)))

    def test_different_spelling(self):
        """D:\\x\\a.jpg 与 D:\\x\\.\\a.jpg 是同一个文件。"""
        spelled = os.path.join(str(self.tmp), ".", "a.jpg")
        self.assertTrue(is_same_file(str(self.a), spelled))

    def test_different_file(self):
        b = self.tmp / "b.jpg"
        b.write_bytes(b"other")
        self.assertFalse(is_same_file(str(self.a), str(b)))

    def test_missing_target(self):
        self.assertFalse(is_same_file(str(self.a), str(self.tmp / "nope.jpg")))

    def test_empty_inputs(self):
        self.assertFalse(is_same_file("", str(self.a)))
        self.assertFalse(is_same_file(str(self.a), ""))


class TestNoOperationWhenAlreadyInPlace(unittest.TestCase):
    """已在正确位置 → skipped，且文件**分毫未动**。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="bp_inplace_")
        self.tmp = Path(self._tmp.name)
        self.f = self.tmp / "a.jpg"
        self.f.write_bytes(b"data")
        os.utime(self.f, (1700000000, 1700000000))
        self._before = self.f.stat()

    def tearDown(self):
        self._tmp.cleanup()

    def _operator(self):
        return MediaFileOperator(detail_file=str(self.tmp / "d.json"),
                                 output_base=str(self.tmp), operation="copy")

    def _assert_untouched(self):
        after = self.f.stat()
        self.assertEqual(after.st_mtime_ns, self._before.st_mtime_ns,
                         "文件修改时间被刷新了")
        self.assertEqual(after.st_size, self._before.st_size)

    def test_skip_does_nothing(self):
        status, _ = self._operator()._perform_file_operation(
            str(self.f), str(self.f), "skip")
        self.assertEqual(status, "skipped")
        self._assert_untouched()

    def test_overwrite_does_not_touch_mtime(self):
        """最容易被忽略的一条：os.replace(f, f) 会刷新 mtime。"""
        status, _ = self._operator()._perform_file_operation(
            str(self.f), str(self.f), "overwrite")
        self.assertEqual(status, "skipped")
        self._assert_untouched()

    def test_rename_does_not_create_copy(self):
        """不判定的话这里会把文件改成 a (1).jpg。"""
        status, _ = self._operator()._perform_file_operation(
            str(self.f), str(self.f), "rename")
        self.assertEqual(status, "skipped")
        self._assert_untouched()
        self.assertFalse((self.tmp / "a (1).jpg").exists(),
                         "已在正确位置却生成了副本")
        self.assertTrue(self.f.exists())

    def test_repeated_runs_are_stable(self):
        """跑两次也不该产生 a (1) (1).jpg 之类的级联改名。"""
        for _ in range(3):
            self._operator()._perform_file_operation(str(self.f), str(self.f), "rename")
        names = sorted(p.name for p in self.tmp.iterdir())
        self.assertIn("a.jpg", names)
        self.assertFalse(any("(1)" in n for n in names), f"出现了副本: {names}")


class TestNormalOperationStillWorks(unittest.TestCase):
    """别把正常情况也拦掉了。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="bp_norm_")
        self.tmp = Path(self._tmp.name)
        self.src = self.tmp / "src" / "a.jpg"
        self.src.parent.mkdir()
        self.src.write_bytes(b"data")

    def tearDown(self):
        self._tmp.cleanup()

    def test_move_to_new_location(self):
        dst = self.tmp / "dst" / "a.jpg"
        dst.parent.mkdir()
        op = MediaFileOperator(detail_file=str(self.tmp / "d.json"),
                               output_base=str(self.tmp), operation="copy")
        status, _ = op._perform_file_operation(str(self.src), str(dst), "skip")
        self.assertEqual(status, "success")
        self.assertTrue(dst.exists())

    def test_real_conflict_still_renamed(self):
        """不同文件占用同一目标名时，rename 策略必须照常生效。"""
        dst = self.tmp / "dst" / "a.jpg"
        dst.parent.mkdir()
        dst.write_bytes(b"existing")
        op = MediaFileOperator(detail_file=str(self.tmp / "d.json"),
                               output_base=str(self.tmp), operation="copy")
        status, _ = op._perform_file_operation(str(self.src), str(dst), "rename")
        self.assertEqual(status, "success")
        # 原目标保持不变，新文件落到 a (1).jpg（括号风格，与系统行为一致）
        self.assertEqual(dst.read_bytes(), b"existing")
        self.assertTrue((self.tmp / "dst" / "a (1).jpg").exists(),
                        f"未找到重命名后的文件: {list((self.tmp / 'dst').iterdir())}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
