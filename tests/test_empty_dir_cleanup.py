"""
空文件夹清理（删除类功能，护栏必须逐条钉死）
============================================

用户需求："目标路径下的空文件夹，比如只有 A/B/C 就直接把 A 删掉"。

这是本项目里**少数会删除东西**的功能之一，所以每条护栏都单独写用例：
根目录保留、不跟随符号链接、不碰隐藏目录、不碰受保护名、非空不动、预览无副作用。
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

from infra.dir_cleanup import remove_empty_dirs, scan_empty_dirs


class _Tree:
    """建一棵可控的测试目录树。"""

    def __init__(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="bp_empty_")
        self.root = Path(self._tmp.name) / "root"
        self.root.mkdir()

    def mkdir(self, *parts):
        path = self.root.joinpath(*parts)
        path.mkdir(parents=True, exist_ok=True)
        return path

    def mkfile(self, *parts, content="x"):
        path = self.root.joinpath(*parts)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path

    def cleanup(self):
        self._tmp.cleanup()

    def tree(self):
        """返回所有目录的相对路径集合（用于比较）。"""
        found = set()
        for dirpath, _dirs, _files in os.walk(self.root):
            found.add(os.path.relpath(dirpath, self.root))
        return found


class TestNestedEmptyChain(unittest.TestCase):
    """用户给的原话：只有 A/B/C，就直接把 A 删掉。"""

    def setUp(self):
        self.t = _Tree()

    def tearDown(self):
        self.t.cleanup()

    def test_nested_chain_removed_to_root(self):
        self.t.mkdir("A", "B", "C")
        result = remove_empty_dirs(str(self.t.root), dry_run=False)

        self.assertEqual(result.removed_count, 3)
        self.assertFalse((self.t.root / "A").exists(), "A 应被删除")
        self.assertFalse((self.t.root / "B").exists())
        self.assertFalse((self.t.root / "C").exists())

    def test_root_itself_is_never_deleted(self):
        """目标路径本身必须保留，即使它也是空的。"""
        self.t.mkdir("A", "B", "C")
        remove_empty_dirs(str(self.t.root), dry_run=False)
        self.assertTrue(self.t.root.is_dir(), "目标路径（根）绝不能被删")

    def test_single_empty_dir_removed(self):
        self.t.mkdir("only_empty")
        remove_empty_dirs(str(self.t.root), dry_run=False)
        self.assertFalse((self.t.root / "only_empty").exists())


class TestKeepsNonEmpty(unittest.TestCase):
    """有文件的分支一律不动。"""

    def setUp(self):
        self.t = _Tree()

    def tearDown(self):
        self.t.cleanup()

    def test_dir_with_file_kept(self):
        keep = self.t.mkfile("D", "E", "f.jpg")
        remove_empty_dirs(str(self.t.root), dry_run=False)
        self.assertTrue(keep.exists(), "有文件的目录不能删")
        self.assertTrue((self.t.root / "D").is_dir())
        self.assertTrue((self.t.root / "D" / "E").is_dir())

    def test_empty_sibling_removed_while_non_empty_parent_kept(self):
        """G 里有文件、也有空的子目录 J：J 删掉，G 保留。"""
        self.t.mkfile("G", "h.txt")
        self.t.mkdir("G", "J")
        self.t.mkdir("G", "H", "I")
        remove_empty_dirs(str(self.t.root), dry_run=False)

        self.assertTrue((self.t.root / "G").is_dir())
        self.assertTrue((self.t.root / "G" / "h.txt").exists())
        self.assertFalse((self.t.root / "G" / "J").exists())
        self.assertFalse((self.t.root / "G" / "H").exists())

    def test_no_file_is_ever_deleted(self):
        files = [self.t.mkfile("X", "a.jpg"),
                 self.t.mkfile("X", "Y", "b.png"),
                 self.t.mkfile("Z", "c.mp4")]
        remove_empty_dirs(str(self.t.root), dry_run=False)
        for path in files:
            self.assertTrue(path.exists(), f"文件不应被删除: {path}")


class TestProtectedDirectories(unittest.TestCase):
    """这些目录即使为空也不能碰。"""

    def setUp(self):
        self.t = _Tree()

    def tearDown(self):
        self.t.cleanup()

    def test_hidden_directories_kept(self):
        for name in (".git", ".thumbnails", ".svn"):
            self.t.mkdir(name, "inner")
        remove_empty_dirs(str(self.t.root), dry_run=False)
        for name in (".git", ".thumbnails", ".svn"):
            self.assertTrue((self.t.root / name).is_dir(),
                            f"{name} 属于隐藏目录，不应被删除")

    def test_logs_directory_kept(self):
        self.t.mkdir("logs", "sub")
        remove_empty_dirs(str(self.t.root), dry_run=False)
        self.assertTrue((self.t.root / "logs").is_dir(), "日志目录不应被清理")

    def test_recycle_bin_like_names_kept(self):
        for name in ("$RECYCLE.BIN", ".Trash-1000"):
            self.t.mkdir(name, "x")
        remove_empty_dirs(str(self.t.root), dry_run=False)
        for name in ("$RECYCLE.BIN", ".Trash-1000"):
            self.assertTrue((self.t.root / name).is_dir(),
                            f"{name} 不应被删除")


class TestDryRunIsSideEffectFree(unittest.TestCase):
    """预览不能改动磁盘，且预览数量要与实际删除一致。"""

    def setUp(self):
        self.t = _Tree()

    def tearDown(self):
        self.t.cleanup()

    def test_preview_does_not_delete(self):
        self.t.mkdir("A", "B", "C")
        self.t.mkdir("empty_only")
        before = self.t.tree()

        preview = scan_empty_dirs(str(self.t.root))
        self.assertEqual(self.t.tree(), before, "预览不能删除任何目录")
        self.assertGreater(preview.removed_count, 0)

    def test_preview_count_matches_actual(self):
        self.t.mkdir("A", "B", "C")
        self.t.mkdir("empty_only")
        self.t.mkfile("keep", "f.jpg")
        self.t.mkdir("logs")

        preview = scan_empty_dirs(str(self.t.root))
        actual = remove_empty_dirs(str(self.t.root), dry_run=False)
        self.assertEqual(preview.removed_count, actual.removed_count,
                         "预览数量与实际删除数量必须一致")
        self.assertEqual(preview.protected, preview.protected)

    def test_default_is_dry_run(self):
        """默认必须是预览（不能因为漏传参数就把目录删了）。"""
        self.t.mkdir("A", "B", "C")
        result = remove_empty_dirs(str(self.t.root))     # 不传 dry_run
        self.assertTrue(result.dry_run)
        self.assertTrue((self.t.root / "A" / "B" / "C").is_dir())


class TestSymlinksNotFollowed(unittest.TestCase):
    """符号链接绝不跟随，也绝不删除链接本身。"""

    def setUp(self):
        self.t = _Tree()

    def tearDown(self):
        self.t.cleanup()

    def test_symlink_target_not_touched(self):
        outside = Path(self.t._tmp.name) / "outside"
        (outside / "precious").mkdir(parents=True)
        (outside / "precious" / "data.bin").write_bytes(b"important")

        link = self.t.root / "link_to_outside"
        try:
            os.symlink(str(outside), str(link), target_is_directory=True)
        except (OSError, NotImplementedError, AttributeError):
            self.skipTest("当前环境不支持创建符号链接")

        remove_empty_dirs(str(self.t.root), dry_run=False)

        self.assertTrue((outside / "precious" / "data.bin").exists(),
                        "链接指向的目录里的文件绝不能被删除")
        self.assertTrue(link.is_symlink(), "链接本身也不应被删除")


class TestBadInput(unittest.TestCase):
    def test_missing_directory_raises(self):
        with self.assertRaises(FileNotFoundError):
            scan_empty_dirs(str(Path(tempfile.gettempdir()) / "definitely-not-here-xyz"))

    def test_empty_path_raises(self):
        with self.assertRaises(ValueError):
            scan_empty_dirs("")


class TestMenuWiring(unittest.TestCase):
    """界面入口必须存在（菜单项 + 快捷键）。"""

    def test_action_registered(self):
        source = (PROJECT_DIR / "ui" / "main_window.py").read_text(encoding="utf-8")
        self.assertIn("_cleanup_dirs_action", source)
        self.assertIn("action_cleanup_empty_dirs", source)
        self.assertIn("_cleanup_empty_dirs", source)
        self.assertIn("Ctrl+E", source, "应提供快捷键")

    def test_spec_includes_module(self):
        """新模块必须登记进打包清单，否则打包后运行会崩。"""
        spec = (PROJECT_DIR / "PicSense.spec").read_text(encoding="utf-8")
        self.assertIn("infra.dir_cleanup", spec)


if __name__ == "__main__":
    unittest.main(verbosity=2)
