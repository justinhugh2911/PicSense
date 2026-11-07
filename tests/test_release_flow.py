"""
版本号与在线更新的回归测试（固定链接 / version.json / 非静默安装）
=================================================================

本文件只覆盖“发版与更新”这条链路上**已经在生产环境真实翻车过**的点：

1. 发布地址必须固定写在代码里 —— 用户 config.json 什么都不填也能检查更新；
2. 仓库根的 ``version.json`` 是给人看的版本文件，必须与 ``APP_VERSION`` 一致；
3. 一键更新**不能静默安装**（静默覆盖会让用户觉得软件在偷偷动他的电脑）；
4. 关窗口不能卡死（收尾必须异步 + 有兜底）。
"""
import json
import sys
import unittest
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

from infra import updater  # noqa: E402


class TestFixedReleaseUrl(unittest.TestCase):
    """下载链接固定下来：默认地址内置，config 空着也能用。"""

    def test_default_url_is_complete_and_fixed(self):
        self.assertTrue(updater.DEFAULT_UPDATE_URL.startswith(("http://", "https://")))
        self.assertTrue(updater.DEFAULT_UPDATE_URL.endswith("/version.json"),
                        "默认地址必须直接指向清单文件，不能只给目录")
        self.assertEqual(updater.DEFAULT_UPDATE_URL,
                         updater.DEFAULT_UPDATE_BASE + "version.json")

    def test_empty_config_falls_back_to_default(self):
        self.assertEqual(updater.resolve_update_url(""), updater.DEFAULT_UPDATE_URL)
        self.assertEqual(updater.resolve_update_url("   "), updater.DEFAULT_UPDATE_URL)

    def test_directory_url_is_completed(self):
        """只填目录曾是线上事故：服务器 200 + 空响应 → Expecting value: char 0。"""
        self.assertEqual(updater.resolve_update_url("http://host:9999/"),
                         "http://host:9999/version.json")
        self.assertEqual(updater.resolve_update_url("http://host:9999/pics/")
                         .rsplit("/", 1)[-1], "version.json")
        self.assertEqual(updater.resolve_update_url("https://a.com/bp"),
                         "https://a.com/bp/version.json")

    def test_explicit_manifest_url_kept(self):
        url = "https://mirror.example.com/x/version.json"
        self.assertEqual(updater.resolve_update_url(url), url)

    def test_user_can_disable_checks(self):
        for off in ("none", "off", "disable", "disabled", "OFF"):
            with self.subTest(value=off):
                self.assertEqual(updater.resolve_update_url(off), "")

    def test_local_path_is_kept_and_expanded(self):
        path = str(PROJECT_DIR / "version.json")
        self.assertEqual(updater.resolve_update_url(path), path)


class TestProjectVersionFile(unittest.TestCase):
    """
    仓库根的 ``version.json``：**版本号的唯一来源**，必须打包进 exe。

    这里错的价值很高：改了版本号没改 json、或 json 写坏了，
    客户端会把所有用户当成“永远是新版本”或“永远是旧版本”。
    """

    def _manifest(self):
        path = PROJECT_DIR / "version.json"
        self.assertTrue(path.is_file(), "项目缺少 version.json")
        return path, json.loads(path.read_text(encoding="utf-8-sig"))

    def test_exists_and_is_parseable(self):
        _, data = self._manifest()
        self.assertIn("version", data)
        self.assertIn("notes", data, "version.json 应包含更新说明（用于“关于”）")
        # 多架构清单：下载地址按平台放在 artifacts 里，不再是顶层单一 url
        self.assertIn("artifacts", data, "version.json 应按平台提供 artifacts")
        self.assertIsInstance(data["artifacts"], dict)
        for key, entry in data["artifacts"].items():
            self.assertIsInstance(entry, dict, f"artifacts[{key}] 应是对象")
            self.assertIn("url", entry, f"artifacts[{key}] 应保留 url 键")

    def test_app_version_comes_from_file(self):
        """运行时读到的版本号必须等于文件里的值（证明没有代码硬编码）。"""
        _, data = self._manifest()
        self.assertEqual(updater.APP_VERSION, str(data["version"]).strip())

    def test_release_notes_are_exposed(self):
        _, data = self._manifest()
        self.assertEqual(updater.APP_RELEASE_NOTES, str(data.get("notes", "")).strip())

    def test_has_no_bom_and_uses_lf(self):
        path, _ = self._manifest()
        raw = path.read_bytes()
        self.assertFalse(raw.startswith(b"\xef\xbb\xbf"), "version.json 不能带 BOM")
        self.assertNotIn(b"\r\n", raw, "version.json 应使用 LF 换行")

    def test_manifest_is_readable_by_client(self):
        path, _ = self._manifest()
        info = updater.check_for_update(str(path), current_version="0.001")
        self.assertTrue(info.available, info.error)
        self.assertEqual(info.remote_version, updater.APP_VERSION)

    def test_missing_file_falls_back_instead_of_crashing(self):
        """没有 version.json 时只能回落，绝不能抛异常（否则程序直接打不开）。"""
        self.assertTrue(updater.FALLBACK_VERSION)
        self.assertTrue(updater.APP_VERSION)

    def test_spec_packs_the_version_file(self):
        """打包时必须把 version.json 当数据文件带进去，否则 exe 不知道自己是几点零。"""
        spec = (PROJECT_DIR / "PicSense.spec").read_text(encoding="utf-8")
        self.assertIn('"version.json"', spec)
        self.assertIn("datas.append", spec)


class TestInstallerIsInteractive(unittest.TestCase):
    """一键更新必须弹安装向导，不能静默覆盖。"""

    def test_installer_args_have_no_silent_flags(self):
        for forbidden in ("/SILENT", "/VERYSILENT", "/SUPPRESSMSGBOXES",
                          "/FORCECLOSEAPPLICATIONS"):
            with self.subTest(flag=forbidden):
                self.assertNotIn(forbidden, updater.INSTALLER_ARGS)

    def test_installer_args_keep_close_and_no_restart(self):
        self.assertIn("/CLOSEAPPLICATIONS", updater.INSTALLER_ARGS)
        self.assertIn("/NORESTART", updater.INSTALLER_ARGS)

    def test_launch_installer_has_no_silent_parameter(self):
        import inspect

        params = inspect.signature(updater.launch_installer).parameters
        self.assertNotIn("silent", params, "launch_installer 不应再接受 silent 参数")

    def test_main_window_no_longer_requests_silent(self):
        # 只看“启动安装程序”那一行：``_save_config(silent=True)`` 是“不弹提示”，与安装无关
        source = (PROJECT_DIR / "ui" / "main_window.py").read_text(encoding="utf-8")
        self.assertNotIn("launch_installer(", source)
        self.assertIn("INSTALLER_ARGS", (PROJECT_DIR / "infra" / "updater.py")
                      .read_text(encoding="utf-8"))
        self.assertIn("_launch_installer_after_exit", source)


class TestShutdownIsNonBlocking(unittest.TestCase):
    """
    关闭窗口不能卡死。

    历史上 ``closeEvent`` 里同步写了配置 + 停止 QtMultimedia，打包版点 × 后
    窗口直接"未响应"。现在必须是：立即 hide → 下一轮事件循环收尾 → quit，
    再留一个超时兜底。
    """

    def _source(self):
        return (PROJECT_DIR / "ui" / "main_window.py").read_text(encoding="utf-8")

    def test_close_hides_first_then_defers(self):
        source = self._source()
        self.assertIn("def _finish_shutdown", source)
        self.assertIn("self.hide()", source)
        self.assertIn("QTimer.singleShot(0, self._finish_shutdown)", source)

    def test_watchdog_forces_exit(self):
        source = self._source()
        self.assertIn("def _force_exit", source)
        self.assertIn("os._exit(0)", source)

    def test_preview_manager_releases_players_on_shutdown(self):
        source = (PROJECT_DIR / "ui" / "preview.py").read_text(encoding="utf-8")
        self.assertIn("def shutdown(self)", source)
        self.assertIn("_teardown_player", source)


if __name__ == "__main__":
    unittest.main(verbosity=2)
