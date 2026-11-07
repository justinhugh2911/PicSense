"""
在线更新检查（轻量版）的单元测试
================================

覆盖 ``infra/updater.py`` 的纯逻辑：版本比较、清单解析、异常收敛。

这里**不访问网络**：清单用本地文件模拟（``check_for_update`` 支持本地路径），
所以测试可离线、可重复。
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

from infra import updater


class TestParseVersion(unittest.TestCase):
    def test_plain(self):
        self.assertEqual(updater.parse_version("1.0.1"), (1, 0, 1))

    def test_leading_v_and_spaces(self):
        self.assertEqual(updater.parse_version("  v2.10.3  "), (2, 10, 3))

    def test_garbage_returns_empty(self):
        for bad in ("", "abc", None, "1.x.3", "v1.0.x", "latest"):
            with self.subTest(bad=bad):
                self.assertEqual(updater.parse_version(bad), ())

    def test_multi_component_is_allowed(self):
        """四段及以上版本号（``1.0.1.2``）是合法的，不能被判成垃圾。"""
        self.assertEqual(updater.parse_version("1.0.1.2.3-rc"), (1, 0, 1, 2, 3))

    def test_prerelease_suffix_is_stripped(self):
        """``1.0.1-rc1`` 与 ``1.0.1`` 比较时只看数字部分（保守策略，见模块文档）。"""
        self.assertEqual(updater.parse_version("1.0.1-rc1"), (1, 0, 1))
        self.assertEqual(updater.parse_version("1.0.1beta2"), (1, 0, 1))


class TestIsNewer(unittest.TestCase):
    def test_obvious_cases(self):
        self.assertTrue(updater.is_newer("1.0.1", "1.0.0"))
        self.assertFalse(updater.is_newer("1.0.0", "1.0.0"))
        self.assertFalse(updater.is_newer("0.9.9", "1.0.0"))

    def test_numeric_not_lexicographic(self):
        """``1.0.10`` 必须比 ``1.0.9`` 新（字符串比较会判反）。"""
        self.assertTrue(updater.is_newer("1.0.10", "1.0.9"))
        self.assertFalse(updater.is_newer("1.0.9", "1.0.10"))

    def test_padding(self):
        """``1.0`` 与 ``1.0.0`` 视为相同。"""
        self.assertFalse(updater.is_newer("1.0.0", "1.0"))
        self.assertFalse(updater.is_newer("1.0", "1.0.0"))

    def test_unparsable_is_never_newer(self):
        """解析不了时宁可漏报，也不要弹假更新提示。"""
        self.assertFalse(updater.is_newer("???", "1.0.0"))
        self.assertFalse(updater.is_newer("1.0.1", "???"))


class TestCheckForUpdate(unittest.TestCase):
    def _manifest(self, tmp, payload):
        path = Path(tmp) / "version.json"
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return str(path)

    def test_reports_available(self):
        with tempfile.TemporaryDirectory(prefix="bp_upd_") as tmp:
            source = self._manifest(tmp, {
                "version": "9.9.9", "url": "https://example.com/app.zip",
                "notes": "fix things", "published_at": "2026-01-01",
            })
            info = updater.check_for_update(source, current_version="1.000")
            self.assertTrue(info.available)
            self.assertEqual(info.remote_version, "9.9.9")
            self.assertEqual(info.download_url, "https://example.com/app.zip")
            self.assertIn("fix things", info.to_text())

    def test_reports_up_to_date(self):
        with tempfile.TemporaryDirectory(prefix="bp_upd2_") as tmp:
            source = self._manifest(tmp, {"version": "1.000"})
            info = updater.check_for_update(source, current_version="1.000")
            self.assertFalse(info.available)
            self.assertEqual(info.error, "")

    def test_empty_source_is_graceful(self):
        info = updater.check_for_update("", current_version="1.000")
        self.assertFalse(info.available)
        self.assertIn("update_url", info.error)

    def test_missing_file_is_graceful(self):
        info = updater.check_for_update(
            os.path.join(tempfile.gettempdir(), "definitely-not-here-12345.json"),
            current_version="1.000")
        self.assertFalse(info.available)
        self.assertTrue(info.error)

    def test_bad_json_is_graceful(self):
        with tempfile.TemporaryDirectory(prefix="bp_upd3_") as tmp:
            path = Path(tmp) / "version.json"
            path.write_text("{not json", encoding="utf-8")
            info = updater.check_for_update(str(path), current_version="1.000")
            self.assertFalse(info.available)
            self.assertTrue(info.error)

    def test_missing_version_field_is_graceful(self):
        with tempfile.TemporaryDirectory(prefix="bp_upd4_") as tmp:
            source = self._manifest(tmp, {"url": "https://example.com"})
            info = updater.check_for_update(source, current_version="1.000")
            self.assertFalse(info.available)
            self.assertIn("version", info.error)

    def test_file_scheme_supported(self):
        with tempfile.TemporaryDirectory(prefix="bp_upd5_") as tmp:
            source = "file://" + self._manifest(tmp, {"version": "2.0"})
            info = updater.check_for_update(source, current_version="1.000")
            self.assertTrue(info.available)


class TestWiring(unittest.TestCase):
    """菜单「检查更新」必须真的连上槽函数（历史上是死菜单）。"""

    def test_menu_action_is_connected(self):
        source = (PROJECT_DIR / "ui" / "main_window.py").read_text(encoding="utf-8")
        self.assertIn("action_update.triggered.connect", source,
                      "「帮助 → 检查更新」必须连上处理函数，否则点了没有任何反应")
        self.assertIn("_check_for_update", source)

    def test_version_is_single_sourced(self):
        """版本号只允许有一个来源：仓库根的 version.json（代码里不得写死）。"""
        source = (PROJECT_DIR / "ui" / "main_window.py").read_text(encoding="utf-8")
        self.assertIn("APP_VERSION", source)
        self.assertNotIn('APP_VERSION = "', source, "主窗口不应该定义版本号")

        updater_src = (PROJECT_DIR / "infra" / "updater.py").read_text(encoding="utf-8")
        self.assertIn("APP_VERSION_FILE", updater_src)
        self.assertNotIn('APP_VERSION = "1.', updater_src,
                         "版本号必须从 version.json 读，不能写死在代码里")


class TestReleaseManifest(unittest.TestCase):
    """
    ``tools/make_release.py`` 生成的清单必须能被客户端正确解析。

    这条链路是"发版"最容易出错的地方：手写 JSON 时版本号忘改、
    SHA-256 抄错一位，表现都是"用户下载到坏包"，事后极难排查。
    """

    def _make_artifact(self, tmp, content=b"fake installer bytes"):
        path = Path(tmp) / "app.zip"
        path.write_bytes(content)
        return path

    def test_manifest_roundtrip(self):
        from tools import make_release

        with tempfile.TemporaryDirectory(prefix="bp_rel_") as tmp:
            artifact = self._make_artifact(tmp)
            from infra import platform_utils

            key = platform_utils.platform_key()
            manifest = make_release.build_manifest(
                artifact, "https://dl.example.com/bp/", "fix bug", key, "9.9.9")
            manifest_path = Path(tmp) / "version.json"
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

            info = updater.check_for_update(str(manifest_path), current_version="1.000")
            self.assertTrue(info.available)
            self.assertEqual(info.remote_version, "9.9.9")
            self.assertEqual(info.download_url, "https://dl.example.com/bp/app.zip")
            self.assertEqual(info.size_bytes, artifact.stat().st_size)
            self.assertEqual(len(info.sha256), 64)
            self.assertEqual(info.platform, key)

    def test_sha256_matches_manual_computation(self):
        import hashlib

        from tools import make_release

        with tempfile.TemporaryDirectory(prefix="bp_rel2_") as tmp:
            payload = b"some installer payload"
            artifact = self._make_artifact(tmp, payload)
            expected = hashlib.sha256(payload).hexdigest()
            self.assertEqual(make_release.sha256_of(artifact), expected)

    def test_manifest_shows_sha_and_size_in_dialog_text(self):
        from tools import make_release

        with tempfile.TemporaryDirectory(prefix="bp_rel3_") as tmp:
            artifact = self._make_artifact(tmp)
            from infra import platform_utils

            manifest = make_release.build_manifest(
                artifact, "https://x/", "", platform_utils.platform_key(), "2.0")
            tmp_path = Path(tmp) / "v.json"
            tmp_path.write_text(json.dumps(manifest), encoding="utf-8")
            info = updater.check_for_update(str(tmp_path), current_version="1.0")
            text = info.to_text()
            self.assertIn("SHA-256", text)
            self.assertIn(manifest["sha256"], text)
            self.assertIn("Size", text)

    def test_zip_dir_creates_archive(self):
        from tools import make_release

        with tempfile.TemporaryDirectory(prefix="bp_rel4_") as tmp:
            source = Path(tmp) / "PicSense"
            source.mkdir()
            (source / "PicSense.exe").write_bytes(b"exe")
            (source / "sub").mkdir()
            (source / "sub" / "lib.dll").write_bytes(b"dll")

            import argparse

            args = argparse.Namespace(artifact=None, zip_dir=str(source), output_dir=tmp)
            archive = make_release.prepare_artifact(args)
            self.assertTrue(archive.is_file())
            import zipfile

            with zipfile.ZipFile(archive) as zf:
                names = zf.namelist()
            self.assertIn("PicSense.exe", names)
            self.assertIn("sub/lib.dll", names)

    def test_missing_artifact_is_reported(self):
        from tools import make_release

        import argparse

        args = argparse.Namespace(artifact="definitely-not-here.zip", zip_dir=None,
                                 output_dir=None)
        with self.assertRaises(SystemExit):
            make_release.prepare_artifact(args)


class TestInstallerHelpers(unittest.TestCase):
    """
    一键更新的辅助逻辑（下载 / 校验 / 启动安装）。

    这里**不启动真的安装程序、不访问网络**：用本地文件当“安装包”，
    回调参数只看 Inno Setup 约定的那几个开关。
    """

    def _info(self, url, payload=b"installer bytes", sha=None, size=None):
        import hashlib
        return updater.UpdateInfo(
            available=True, remote_version="9.9.9", download_url=url,
            sha256=hashlib.sha256(payload).hexdigest() if sha is None else sha,
            size_bytes=len(payload) if size is None else size,
        )

    def test_silent_args_match_inno_conventions(self):
        """静默参数不再用于一键更新，但常量仍按 Inno 约定保留（供其它工具引用）。"""
        for flag in ("/SILENT", "/CLOSEAPPLICATIONS",
                     "/FORCECLOSEAPPLICATIONS", "/RESTARTAPPLICATIONS"):
            self.assertIn(flag, updater.SILENT_INSTALL_ARGS)

    def test_active_installer_args_are_interactive(self):
        """真正传给安装程序的参数必须是非静默的（见 tests/test_release_flow.py）。"""
        self.assertEqual(updater.INSTALLER_ARGS,
                         ("/CLOSEAPPLICATIONS", "/NORESTART"))

    def test_looks_like_installer(self):
        self.assertTrue(updater.looks_like_installer(
            "https://x/PicSense_Setup_1.001.exe"))
        self.assertTrue(updater.looks_like_installer("https://x/a.EXE?v=1"))
        self.assertFalse(updater.looks_like_installer("https://x/a.zip"))
        self.assertFalse(updater.looks_like_installer(""))

    def test_default_installer_path_contains_version(self):
        info = updater.UpdateInfo(available=True, remote_version="1.002")
        self.assertIn("1.002", updater.default_installer_path(info))

    def test_download_verifies_sha_and_writes_file(self):
        payload = b"fake installer payload"
        with tempfile.TemporaryDirectory(prefix="bp_dl_") as tmp:
            src = Path(tmp) / "setup.exe"
            src.write_bytes(payload)
            target = Path(tmp) / "downloaded.exe"
            info = self._info("file://" + str(src), payload)
            ok, result = updater.download_installer(info, target_path=str(target))
            self.assertTrue(ok, result)
            self.assertEqual(target.read_bytes(), payload)

    def test_download_sha_mismatch_deletes_file(self):
        with tempfile.TemporaryDirectory(prefix="bp_dl2_") as tmp:
            src = Path(tmp) / "setup.exe"
            src.write_bytes(b"honest bytes")
            target = Path(tmp) / "downloaded.exe"
            info = self._info("file://" + str(src), b"honest bytes",
                              sha="0" * 64)
            ok, message = updater.download_installer(info, target_path=str(target))
            self.assertFalse(ok)
            self.assertIn("SHA-256", message)
            self.assertFalse(target.exists(), "校验失败必须删掉下载文件")

    def test_download_size_mismatch_is_rejected(self):
        with tempfile.TemporaryDirectory(prefix="bp_dl3_") as tmp:
            payload = b"12345"
            src = Path(tmp) / "setup.exe"
            src.write_bytes(payload)
            target = Path(tmp) / "downloaded.exe"
            info = self._info("file://" + str(src), payload, size=999)
            ok, message = updater.download_installer(info, target_path=str(target))
            self.assertFalse(ok)
            self.assertIn("大小", message)

    def test_launch_installer_missing_file_is_graceful(self):
        ok, message = updater.launch_installer("definitely-not-here.exe")
        self.assertFalse(ok)
        self.assertTrue(message)

    def test_open_download_page_uses_open_url(self):
        """必须走 open_url：open_path 会把 URL 当本地文件而永远失败。"""
        source = (PROJECT_DIR / "infra" / "updater.py").read_text(encoding="utf-8")
        self.assertIn("platform_utils.open_url", source)
        self.assertFalse(updater.open_download_page("")[0])

    def test_can_self_update_requires_frozen_windows(self):
        """源码运行 / 非 Windows 不允许一键覆盖安装（会搞坏开发目录）。"""
        from infra import platform_utils

        expected = platform_utils.IS_WINDOWS and platform_utils.is_frozen()
        self.assertEqual(updater.can_self_update(), expected)


class TestAboutDialogWiring(unittest.TestCase):
    """「关于」必须自动检查版本，并在发现新版本时提供下载/一键更新。"""

    def _source(self):
        return (PROJECT_DIR / "ui" / "main_window.py").read_text(encoding="utf-8")

    def test_about_starts_update_check(self):
        source = self._source()
        self.assertIn('_start_update_check(origin="about")', source)

    def test_about_reports_real_version(self):
        """关于文本不能再写死版本号（历史上写的是 2.1.0）。"""
        from resources.languages import ABOUT_TEXT

        for lang in ("zh", "en"):
            text = ABOUT_TEXT[lang]
            self.assertIn("{version}", text)
            self.assertNotIn("2.1.0", text)

    def test_install_and_page_entries_exist(self):
        source = self._source()
        self.assertIn("def _install_update", source)
        self.assertIn("def _open_update_page", source)
        self.assertIn("download_installer", source)


class TestManifestEncoding(unittest.TestCase):
    """
    清单编码兼容性。

    发版时最常见的翻车：用记事本 / PowerShell 改了 ``version.json``，
    文件头多出一个 UTF-8 BOM，客户端就报
    ``Unexpected UTF-8 BOM (decode using utf-8-sig)``。
    """

    def test_bom_file_is_accepted(self):
        payload = {"version": "9.9.9", "url": "https://x/a.exe"}
        with tempfile.TemporaryDirectory(prefix="bp_bom_") as tmp:
            path = Path(tmp) / "version.json"
            path.write_bytes(b"\xef\xbb\xbf" + json.dumps(payload).encode("utf-8"))
            info = updater.check_for_update(str(path), current_version="1.000")
            self.assertTrue(info.available, info.error)
            self.assertEqual(info.remote_version, "9.9.9")

    def test_crlf_file_is_accepted(self):
        payload = {"version": "9.9.9", "url": "https://x/a.exe"}
        with tempfile.TemporaryDirectory(prefix="bp_crlf_") as tmp:
            path = Path(tmp) / "version.json"
            path.write_bytes(json.dumps(payload).replace("\n", "\r\n").encode("utf-8"))
            info = updater.check_for_update(str(path), current_version="1.000")
            self.assertTrue(info.available, info.error)

    def test_make_release_writes_no_bom(self):
        from tools import make_release

        with tempfile.TemporaryDirectory(prefix="bp_bom2_") as tmp:
            artifact = Path(tmp) / "PicSense_Setup_9.9.9.exe"
            artifact.write_bytes(b"payload")
            out = Path(tmp) / "version.json"
            make_release.write_manifest(out, '{"version": "9.9.9"}\n')
            raw = out.read_bytes()
            self.assertFalse(raw.startswith(b"\xef\xbb\xbf"), "清单不能带 BOM")
            self.assertNotIn(b"\r\n", raw, "清单应使用 LF 换行")


class TestDeferredInstallCmdline(unittest.TestCase):
    """
    “退出后再拉起安装向导”的守护命令构造。

    回归防护：这个命令必须作为**一个字符串**交给 ``Popen``。一旦退回
    ``["cmd", "/c", ...]`` 列表写法，subprocess 会把 ``"`` 转义成 ``\\"``，
    cmd.exe 不认识就会把 ``start ""`` 误解析成 ``start \\``，弹出
    “Windows 找不到 '\\' 文件”——这正是用户实际碰到的故障。

    这里不真的启动安装程序，只做纯字符串 / mock 断言，离线且跨平台。
    """

    def test_cmdline_is_string_form_and_unescaped(self):
        cmd = updater.build_deferred_install_cmdline(
            r"C:\Temp\PicSense_Setup_1.002.exe")
        self.assertIsInstance(cmd, str)
        self.assertTrue(cmd.startswith('cmd /c "'), cmd)
        self.assertTrue(cmd.endswith('"'), cmd)
        # 核心回归点：绝不能出现被转义的引号 \"
        self.assertNotIn('\\"', cmd)

    def test_start_keeps_empty_title_and_quoted_path(self):
        path = r"C:\Program Files\Fake Dir\PicSense_Setup_1.002.exe"
        cmd = updater.build_deferred_install_cmdline(path)
        # start 的第一个 "" 是窗口标题，随后是被引号包住的路径（带空格也不会断）
        self.assertIn('start "" "%s"' % path, cmd)
        for flag in updater.INSTALLER_ARGS:
            self.assertIn(flag, cmd)

    def test_surrounding_quotes_on_path_are_normalized(self):
        """调用方不小心传了带引号的路径时，不能变成双重引号。"""
        cmd = updater.build_deferred_install_cmdline(
            '"C:\\Temp\\PicSense_Setup_1.002.exe"')
        self.assertIn('"C:\\Temp\\PicSense_Setup_1.002.exe"', cmd)
        self.assertNotIn('""C:', cmd)

    def test_schedule_passes_single_string_to_popen(self):
        from unittest import mock

        from infra import platform_utils

        path = r"C:\Temp\PicSense_Setup_1.002.exe"
        with mock.patch.object(platform_utils, "IS_WINDOWS", True), \
                mock.patch.object(updater.subprocess, "Popen") as popen:
            ok = updater.schedule_install_after_exit(path)
        self.assertTrue(ok)
        popen.assert_called_once()
        args, _kwargs = popen.call_args
        # 必须是单个字符串位置参数（不是列表），且不含被转义的引号
        self.assertEqual(len(args), 1)
        self.assertIsInstance(args[0], str)
        self.assertNotIn('\\"', args[0])
        self.assertIn('start "" "%s"' % path, args[0])

    def test_schedule_empty_path_is_noop(self):
        from unittest import mock

        from infra import platform_utils

        with mock.patch.object(platform_utils, "IS_WINDOWS", True), \
                mock.patch.object(updater.subprocess, "Popen") as popen:
            self.assertFalse(updater.schedule_install_after_exit("   "))
        popen.assert_not_called()

    def test_schedule_non_windows_returns_false(self):
        from unittest import mock

        from infra import platform_utils

        with mock.patch.object(platform_utils, "IS_WINDOWS", False), \
                mock.patch.object(updater.subprocess, "Popen") as popen:
            self.assertFalse(
                updater.schedule_install_after_exit(r"C:\Temp\x.exe"))
        popen.assert_not_called()

    def test_ui_layer_does_not_call_subprocess_directly(self):
        """约定：平台相关的 subprocess 只能在 infra 层，UI 层不得直接调用。"""
        source = (PROJECT_DIR / "ui" / "main_window.py").read_text(encoding="utf-8")
        self.assertIn("updater.schedule_install_after_exit", source)
        self.assertNotIn('["cmd", "/c"', source)


class TestMultiArchManifest(unittest.TestCase):
    """多架构清单：客户端按当前平台从 ``artifacts`` 里挑包。

    这正是用户指出的痛点：旧的扁平结构只能放一个 ``url``，一旦发了 Linux
    包，Windows / Linux 客户端就会抢到同一个下载地址。现在按 ``platform_key`` 分流。
    """

    def _write(self, tmp, payload, name="version.json"):
        path = Path(tmp) / name
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return str(path)

    def test_picks_current_platform_from_artifacts(self):
        from infra import platform_utils

        key = platform_utils.platform_key()
        other = "plan9-mips"          # 一个绝不可能匹配当前系统的键
        payload = {
            "version": "9.9.9",
            "artifacts": {
                other: {"url": "https://x/other.bin", "sha256": "a" * 64, "size_bytes": 1},
                key: {"url": "https://x/mine.exe", "sha256": "b" * 64, "size_bytes": 222},
            },
        }
        with tempfile.TemporaryDirectory(prefix="bp_ma1_") as tmp:
            info = updater.check_for_update(self._write(tmp, payload),
                                            current_version="1.0")
        self.assertTrue(info.available)
        self.assertEqual(info.download_url, "https://x/mine.exe")
        self.assertEqual(info.sha256, "b" * 64)
        self.assertEqual(info.size_bytes, 222)
        self.assertEqual(info.platform, key)
        self.assertEqual(info.platform_hint, "")

    def test_foreign_only_manifest_gives_hint_not_wrong_package(self):
        """清单里只有别的平台的包：宁可不下载，也绝不误下错平台的包。"""
        payload = {
            "version": "9.9.9",
            "artifacts": {
                "plan9-mips": {"url": "https://x/other.bin",
                               "sha256": "a" * 64, "size_bytes": 1},
            },
        }
        with tempfile.TemporaryDirectory(prefix="bp_ma2_") as tmp:
            info = updater.check_for_update(self._write(tmp, payload),
                                            current_version="1.0")
        self.assertTrue(info.available)          # 版本确实更新了
        self.assertEqual(info.download_url, "")  # 但没有本平台的包
        self.assertTrue(info.platform_hint, "应提示当前平台暂无安装包")
        self.assertIn("plan9-mips", info.to_text())

    def test_os_level_key_is_tolerated(self):
        """``artifacts`` 只写到操作系统层（"windows"/"linux"/"macos"）也能命中。"""
        from infra import platform_utils

        os_only = platform_utils.platform_key().split("-")[0]
        payload = {
            "version": "9.9.9",
            "artifacts": {os_only: {"url": "https://x/app",
                                    "sha256": "c" * 64, "size_bytes": 3}},
        }
        with tempfile.TemporaryDirectory(prefix="bp_ma3_") as tmp:
            info = updater.check_for_update(self._write(tmp, payload),
                                            current_version="1.0")
        self.assertEqual(info.download_url, "https://x/app")

    def test_flat_manifest_still_works(self):
        """没有 ``artifacts`` 的旧扁平清单必须照常解析（向后兼容）。"""
        payload = {
            "version": "9.9.9", "url": "https://x/old.exe",
            "sha256": "d" * 64, "size_bytes": 42, "platform": "windows-x64",
        }
        with tempfile.TemporaryDirectory(prefix="bp_ma4_") as tmp:
            info = updater.check_for_update(self._write(tmp, payload),
                                            current_version="1.0")
        self.assertTrue(info.available)
        self.assertEqual(info.download_url, "https://x/old.exe")
        self.assertEqual(info.size_bytes, 42)
        self.assertEqual(info.platform, "windows-x64")
        self.assertEqual(info.platform_hint, "")


class TestMakeReleaseMultiArch(unittest.TestCase):
    """发版工具生成 / 合并多架构清单。"""

    def _artifact(self, tmp, name="app.bin", content=b"payload"):
        path = Path(tmp) / name
        path.write_bytes(content)
        return path

    def test_build_manifest_emits_artifacts_and_flat_compat(self):
        from tools import make_release

        with tempfile.TemporaryDirectory(prefix="bp_mr1_") as tmp:
            artifact = self._artifact(tmp)
            expected_size = artifact.stat().st_size
            manifest = make_release.build_manifest(
                artifact, "https://dl/x/", "notes", "windows-x64", "9.9.9")
        self.assertIn("artifacts", manifest)
        entry = manifest["artifacts"]["windows-x64"]
        self.assertEqual(entry["url"], "https://dl/x/app.bin")
        self.assertEqual(len(entry["sha256"]), 64)
        self.assertEqual(entry["size_bytes"], expected_size)
        # 扁平兼容字段仍在（旧客户端用）
        self.assertEqual(manifest["url"], "https://dl/x/app.bin")
        self.assertEqual(manifest["platform"], "windows-x64")

    def test_guess_platform_matches_client_key(self):
        """发版工具的 guess_platform 必须等于客户端挑包用的 platform_key。"""
        from infra import platform_utils
        from tools import make_release

        self.assertEqual(make_release.guess_platform(), platform_utils.platform_key())

    def test_merge_accumulates_platforms_same_version(self):
        from tools import make_release

        win = {"version": "9.9.9",
               "artifacts": {"windows-x64": {"url": "w", "sha256": "a" * 64, "size_bytes": 1}},
               "url": "w", "sha256": "a" * 64, "size_bytes": 1, "platform": "windows-x64"}
        linux = {"version": "9.9.9",
                 "artifacts": {"linux-x64": {"url": "l", "sha256": "b" * 64, "size_bytes": 2}},
                 "url": "l", "sha256": "b" * 64, "size_bytes": 2, "platform": "linux-x64"}
        merged = make_release.merge_manifest(win, linux)
        self.assertEqual(set(merged["artifacts"]), {"windows-x64", "linux-x64"})
        # 扁平字段优先指向 windows（过渡期旧客户端基本都是 Windows）
        self.assertEqual(merged["platform"], "windows-x64")
        self.assertEqual(merged["url"], "w")

    def test_merge_different_version_replaces(self):
        from tools import make_release

        old = {"version": "1.0", "artifacts": {"windows-x64": {"url": "old"}}}
        new = {"version": "2.0", "artifacts": {"linux-x64": {"url": "new"}},
               "url": "new", "platform": "linux-x64", "sha256": "", "size_bytes": 0}
        merged = make_release.merge_manifest(old, new)
        self.assertEqual(merged["version"], "2.0")
        self.assertEqual(set(merged["artifacts"]), {"linux-x64"})


class TestPlatformKey(unittest.TestCase):
    """平台标识的形状与架构归一。"""

    def test_platform_key_shape(self):
        from infra import platform_utils

        key = platform_utils.platform_key()
        self.assertIn("-", key)
        os_part, _, arch = key.partition("-")
        self.assertTrue(os_part)
        self.assertTrue(arch)
        self.assertEqual(key, f"{os_part}-{arch}")

    def test_normalize_arch_aliases(self):
        from infra import platform_utils

        self.assertEqual(platform_utils._normalize_arch("AMD64"), "x64")
        self.assertEqual(platform_utils._normalize_arch("x86_64"), "x64")
        self.assertEqual(platform_utils._normalize_arch("aarch64"), "arm64")
        self.assertEqual(platform_utils._normalize_arch("arm64"), "arm64")
        self.assertEqual(platform_utils._normalize_arch("i686"), "x86")
        self.assertEqual(platform_utils._normalize_arch(""), "unknown")


if __name__ == "__main__":
    unittest.main(verbosity=2)
