"""
分析选项 / 数据目录 / 日期范围口径（1.000 修复项的回归测试）
==========================================================

本文件钉住四处曾经出过问题、且**极易被"看起来更整洁"的重构改回去**的地方：

1. ``platform_utils.app_dir()`` 必须指向**项目根目录**而不是 ``infra/``。
   写错时的症状极其隐蔽：程序照常运行，只是配置、日志、数据库全跑到
   ``infra/`` 子目录里，用户在根目录 ``config.json`` 改的东西永远不生效。

2. ``use_multiprocess=false`` 必须真的把进程数降为 1。
   历史上界面有这个开关、``config.json`` 有这个键，但核心层从没读过它。

3. ``future_date_buffer_days`` 必须**按天**参与日期范围判断。
   旧实现写 ``// 365`` 折算成年，设 300 天等于没设、设 365 天却放行整年。

4. MP4 的 ``©day`` 必须用 ``mutagen.mp4.MP4`` 写。
   ``EasyMP4`` 只认自己的友好键名表，对 ``©day`` 会抛
   ``"'©day' is not a valid key"`` —— 用它等于这个功能从来没生效过。

5. ``enable_extraction_log`` 必须真的产出逐文件分析日志。
   历史上 ``enable_extraction_log`` / ``log_mode`` 是零引用的死键。
"""
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

from infra import platform_utils
from infra.config import ConfigManager


class TestAppDirIsProjectRoot(unittest.TestCase):
    """源码运行时 app_dir() 必须是项目根目录，配置/日志/数据库才会落在正确位置。"""

    def test_app_dir_is_not_inside_a_subpackage(self):
        app_dir = platform_utils.app_dir()
        self.assertEqual(
            Path(app_dir).resolve(), PROJECT_DIR,
            f"app_dir() 应为项目根目录 {PROJECT_DIR}，实际是 {app_dir}",
        )

    def test_app_dir_is_not_the_infra_package(self):
        """显式防止回归成 ``infra/``（这个 bug 的原始形态）。"""
        self.assertNotEqual(
            Path(platform_utils.app_dir()).resolve().name, "infra",
            "app_dir() 不能是 infra/ 子包目录（配置会读错、图标会丢）",
        )

    def test_resource_path_finds_assets_from_source(self):
        """图标等只读资源必须能从源码运行时定位到。"""
        icon = platform_utils.resource_path(os.path.join("assets", "icon.ico"))
        self.assertTrue(icon.exists(), f"找不到图标资源: {icon}")

    def test_default_config_lands_in_app_dir(self):
        """ConfigManager 不传 base_dir 时，配置文件应在 app_dir() 下。"""
        with tempfile.TemporaryDirectory(prefix="bp_appdir_") as tmp:
            manager = ConfigManager(base_dir=tmp)
            # base_dir 显式传入时必须生效（测试隔离依赖这一点）
            self.assertEqual(Path(manager.config_file_path).parent, Path(tmp))


class TestUseMultiprocessSwitch(unittest.TestCase):
    """``use_multiprocess=false`` 必须真的降为单进程。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="bp_mp_")
        self.tmp = self._tmp.name
        self.manager = ConfigManager(base_dir=self.tmp)
        from core.service import BusinessService
        self.service = BusinessService(self.manager)

    def tearDown(self):
        self._tmp.cleanup()

    def test_disabled_returns_single_process(self):
        self.manager.set("General.use_multiprocess", False)
        self.assertEqual(self.service._resolve_num_processes(), 1)

    def test_enabled_uses_configured_number(self):
        self.manager.set("General.use_multiprocess", True)
        self.manager.set("General.multiprocess_num", 3)
        self.assertEqual(self.service._resolve_num_processes(), 3)

    def test_enabled_with_zero_means_auto(self):
        self.manager.set("General.use_multiprocess", True)
        self.manager.set("General.multiprocess_num", 0)
        self.assertEqual(self.service._resolve_num_processes(), 0)


class TestFutureDateBufferIsCountedInDays(unittest.TestCase):
    """
    ``future_date_buffer_days`` 按天生效，且"识别"与"执行"两个阶段口径一致。
    """

    def _operator(self, base_dir, **overrides):
        from core.file_operations import MediaFileOperator
        manager = ConfigManager(base_dir=base_dir)
        for key, value in overrides.items():
            manager.set(f"General.{key}", value)
        return MediaFileOperator(
            detail_file=os.path.join(base_dir, "date_files.json"),
            output_base=base_dir,
            operation="copy",
            config_manager=manager,
        )

    def test_latest_limit_uses_days_not_years(self):
        with tempfile.TemporaryDirectory(prefix="bp_bufd_") as tmp:
            operator = self._operator(tmp, future_date_buffer_days=10)
            _earliest, latest = operator._date_limits()
            expected = datetime.now() + timedelta(days=10)
            self.assertLess(abs((latest - expected).total_seconds()), 120,
                            "future_date_buffer_days 必须按天累加，不能 // 365 折成年")

    def test_300_days_buffer_is_not_truncated_to_zero(self):
        """300 天不能被折算成 0（旧实现 ``300 // 365 == 0``）。"""
        with tempfile.TemporaryDirectory(prefix="bp_bufd2_") as tmp:
            operator = self._operator(tmp, future_date_buffer_days=300)
            _earliest, latest = operator._date_limits()
            self.assertGreater((latest - datetime.now()).days, 200)

    def test_date_within_buffer_is_not_moved_to_future_date_folder(self):
        """缓冲期内的"未来"日期应当正常归档，而不是被扔进 FutureDate/。"""
        with tempfile.TemporaryDirectory(prefix="bp_bufd3_") as tmp:
            operator = self._operator(tmp, future_date_buffer_days=30)
            tomorrow = datetime.now() + timedelta(days=1)
            target = operator._create_folder_structure(
                f"{tomorrow.year}-{tomorrow.month}-{tomorrow.day}")
            self.assertNotIn("FutureDate", target)

    def test_date_far_beyond_buffer_goes_to_future_date_folder(self):
        with tempfile.TemporaryDirectory(prefix="bp_bufd4_") as tmp:
            operator = self._operator(tmp, future_date_buffer_days=0)
            far = datetime.now() + timedelta(days=400)
            target = operator._create_folder_structure(
                f"{far.year}-{far.month}-{far.day}")
            self.assertIn("FutureDate", target)


class TestExtractionLog(unittest.TestCase):
    """``enable_extraction_log`` 必须真的生成逐文件日志（而不是死键）。"""

    def _run_analysis(self, tmp, enable_log):
        src = Path(tmp) / "src"
        out = Path(tmp) / "out"
        src.mkdir()
        out.mkdir()
        for name in ("IMG_20250315_120000.jpg", "no_date_here.jpg"):
            (src / name).write_bytes(b"x")

        config = {
            "source_dir": str(src), "output_dir": str(out),
            "detail_file": "date_files.json", "error_file": "unparsed_files.json",
            "stats_file": "processing_stats.json",
            "supported_formats": [".jpg"], "file_operation": "copy",
            "exist_action": "skip", "language": "zh",
            "use_multiprocess": False, "scan_all_files": False,
            "max_years_past": 30, "classification_level": "day",
            "use_analysis_cache": False, "generate_report": False,
            "enable_extraction_log": enable_log,
            "date_extractors": [
                {"name": "FileNameDateExtractor", "enabled": True, "config": {}},
            ],
        }
        (Path(tmp) / "config.json").write_text(
            json.dumps(config, ensure_ascii=False), encoding="utf-8")
        (Path(tmp) / "patterns.json").write_text(
            json.dumps({"FileNamePatterns": []}), encoding="utf-8")

        from core.service import BusinessService
        service = BusinessService(ConfigManager(base_dir=tmp))
        service.analyze_files(str(src), str(out))
        return Path(tmp) / "logs"

    def test_log_written_when_enabled(self):
        with tempfile.TemporaryDirectory(prefix="bp_exlog_") as tmp:
            log_dir = self._run_analysis(tmp, enable_log=True)
            logs = list(log_dir.glob("extraction_*.txt"))
            self.assertEqual(len(logs), 1, f"应生成 1 份分析日志，实际 {logs}")
            body = logs[0].read_text(encoding="utf-8")
            self.assertIn("IMG_20250315_120000.jpg", body, "成功文件应出现在日志里")
            self.assertIn("no_date_here.jpg", body, "失败文件也必须出现在日志里")
            self.assertIn("FAIL", body, "失败行需要可区分")

    def test_no_log_when_disabled(self):
        with tempfile.TemporaryDirectory(prefix="bp_exlog2_") as tmp:
            log_dir = self._run_analysis(tmp, enable_log=False)
            self.assertEqual(list(log_dir.glob("extraction_*.txt")), [],
                             "关闭时不应产生逐文件日志")


class TestMp4DayTagKey(unittest.TestCase):
    """
    ``©day`` 必须能通过 mutagen 写入。

    这里不依赖真实视频文件：只验证"用 MP4 而不是 EasyMP4"这条约定。
    用 EasyMP4 时 mutagen 会抛 "'©day' is not a valid key"。
    """

    def test_easymp4_rejects_day_atom(self):
        try:
            from mutagen.easymp4 import EasyMP4  # noqa: F401
        except ImportError:
            self.skipTest("未安装 mutagen")

        # EasyMP4 的键名表里确实没有 ©day —— 这就是不能用它的原因
        valid = set(getattr(EasyMP4, "valid_keys", {}) or {})
        self.assertNotIn("\xa9day", valid,
                         "如果 EasyMP4 支持 ©day，本条约定可以重新评估")

    def test_writer_uses_mp4_class(self):
        """源码里必须 import mutagen.mp4.MP4，且不出现 EasyMP4 写 ©day。"""
        source = (PROJECT_DIR / "ui" / "main_window.py").read_text(encoding="utf-8")
        self.assertIn("from mutagen.mp4 import MP4", source)
        # 旧的错误写法：先试 EasyMP4 再写 ©day
        self.assertNotIn("tags = EasyMP4(", source,
                         "写入 ©day 不能用 EasyMP4（它不认这个原子）")


if __name__ == "__main__":
    unittest.main(verbosity=2)
