"""
日志清理测试
============

日志不能无限增长。两条规则同时生效：

1. **按时间**：早于 N 天的历史日志删除
2. **按体积**：目录内日志总量超阈值时，从最旧的开始删

关键约束：只处理本程序自己的日志文件（``app.log*``），
同一目录里的其它文件绝不能碰。
"""
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

from infra.log_setup import LOG_FILE_NAME, purge_old_logs


class TestPurgeOldLogs(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="bp_log_")
        self.dir = Path(self._tmp.name)
        self.now = time.time()

    def tearDown(self):
        self._tmp.cleanup()

    def _mk(self, name: str, size: int, days_old: float) -> Path:
        p = self.dir / name
        p.write_bytes(b"x" * size)
        stamp = self.now - days_old * 86400
        os.utime(p, (stamp, stamp))
        return p

    def test_deletes_by_age(self):
        self._mk(LOG_FILE_NAME, 100, 0)
        self._mk("app.log.1", 100, 1)
        self._mk("app.log.2", 100, 40)   # 超过 30 天
        self._mk("app.log.3", 100, 50)

        result = purge_old_logs(self.dir, max_days=30, max_total_bytes=0)
        self.assertIn("app.log.2", result["deleted"])
        self.assertIn("app.log.3", result["deleted"])
        self.assertNotIn("app.log.1", result["deleted"], "1 天前的日志不该删")

    def test_deletes_by_size_oldest_first(self):
        self._mk("app.log", 100, 10)      # 最旧
        self._mk("app.log.1", 100, 5)
        self._mk("app.log.2", 100, 1)     # 最新

        result = purge_old_logs(self.dir, max_days=0, max_total_bytes=150)
        self.assertIn("app.log", result["deleted"], "应先删最旧的")
        self.assertTrue(result["freed_bytes"] > 0)

    def test_never_touches_foreign_files(self):
        self._mk(LOG_FILE_NAME, 100, 100)
        self._mk("other.txt", 5000, 100)
        self._mk("notes.log", 5000, 100)   # 名字不含 app.log

        purge_old_logs(self.dir, max_days=1, max_total_bytes=100)
        self.assertTrue((self.dir / "other.txt").exists(),
                        "同目录的其它文件绝不能被删")
        self.assertTrue((self.dir / "notes.log").exists(),
                        "只清理 app.log 系列")

    def test_zero_thresholds_disable_cleanup(self):
        self._mk(LOG_FILE_NAME, 100, 400)
        self._mk("app.log.1", 100, 400)
        result = purge_old_logs(self.dir, max_days=0, max_total_bytes=0)
        self.assertEqual(result["deleted"], [])
        self.assertEqual(result["kept"], 2)

    def test_missing_directory_is_safe(self):
        result = purge_old_logs(self.dir / "does-not-exist",
                                max_days=30, max_total_bytes=1000)
        self.assertEqual(result["deleted"], [])

    def test_empty_directory(self):
        result = purge_old_logs(self.dir, max_days=30, max_total_bytes=1000)
        self.assertEqual(result, {"deleted": [], "freed_bytes": 0, "kept": 0})


class TestLayoutAuditGoesToLog(unittest.TestCase):
    """
    布局审计改为写日志：旧实现在主线程逐个文件读 EXIF，上千个文件会卡死界面。
    """

    def test_audit_does_not_read_exif_by_default(self):
        """GUI 调用时必须传 with_truth=False（纯路径比对，毫秒级）。"""
        source = (PROJECT_DIR / "ui" / "main_window.py").read_text(encoding="utf-8")
        self.assertIn("with_truth=False", source,
                      "布局审计必须关闭逐文件 EXIF 读取，否则会卡死界面")
        self.assertNotIn(
            "self._show_report_dialog(\"日期布局审计",
            source,
            "布局审计已改为写日志，不应再弹窗")


if __name__ == "__main__":
    unittest.main(verbosity=2)
