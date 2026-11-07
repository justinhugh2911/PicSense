"""
打包完整性检查
==============

``PicSense.spec`` 里有一个**硬编码**的模块列表（_OUR_MODULES），用于在
``collect_submodules`` 失败时兜底。它必须与磁盘上的模块保持一致：

* **漏登记** → 打包成功但运行时 ``ModuleNotFoundError``（最难排查的一类故障）
* **多登记** → 无害，但会误导

这个测试在每次跑测试时自动校验，新增模块忘记登记会立刻失败。

历史教训：受限环境（CI 容器、安全沙箱）里 ``collect_submodules`` 会因为
命名管道被拒而抛 ``WinError 5``，此时**唯一**的保障就是这份硬编码列表。
"""
import os
import re
import unittest
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
SPEC_PATH = PROJECT_DIR / "PicSense.spec"

PACKAGES = ("infra", "algorithm", "core", "ui", "resources", "extractors")


def _declared_modules():
    """从 spec 里解析 _OUR_MODULES。"""
    source = SPEC_PATH.read_text(encoding="utf-8")
    match = re.search(r"_OUR_MODULES = \{(.*?)\n\}", source, re.S)
    assert match, "spec 里找不到 _OUR_MODULES"
    namespace = {}
    exec("_OUR_MODULES = {" + match.group(1) + "\n}", namespace)  # noqa: S102
    return namespace["_OUR_MODULES"]


class TestSpecModuleList(unittest.TestCase):
    def test_every_module_is_declared(self):
        declared = _declared_modules()
        problems = []
        for pkg in PACKAGES:
            folder = PROJECT_DIR / pkg
            actual = {f"{pkg}.{f[:-3]}" for f in os.listdir(folder)
                      if f.endswith(".py") and f != "__init__.py"}
            declared_set = set(declared.get(pkg, []))
            for name in sorted(actual - declared_set):
                problems.append(f"{name} 未在 PicSense.spec 的 _OUR_MODULES 中登记")
        self.assertEqual(problems, [],
                         "新增模块必须同步登记到 spec，否则打包后运行时会崩溃:\n"
                         + "\n".join(problems))

    def test_no_stale_entries(self):
        declared = _declared_modules()
        problems = []
        for pkg in PACKAGES:
            folder = PROJECT_DIR / pkg
            actual = {f"{pkg}.{f[:-3]}" for f in os.listdir(folder)
                      if f.endswith(".py") and f != "__init__.py"}
            for name in sorted(set(declared.get(pkg, [])) - actual):
                problems.append(f"{name} 在 spec 中登记但文件不存在")
        self.assertEqual(problems, [], "\n".join(problems))


class TestSpecBuildSafety(unittest.TestCase):
    """spec 里几处容易改错、改错就要出事的配置。"""

    def setUp(self):
        self.source = SPEC_PATH.read_text(encoding="utf-8")

    def test_hachoir_metadata_not_collected_wholesale(self):
        """全量收集会把 hachoir 的 Qt/Gtk GUI 打进来（且制造 PyQt4 缺失警告）。"""
        self.assertNotIn('_safe_collect_submodules("hachoir.metadata")', self.source)

    def test_hachoir_parser_has_static_fallback(self):
        """createParser 按格式动态导入 video/audio/image，必须静态带上。"""
        for mod in ("hachoir.parser.video", "hachoir.parser.guess"):
            self.assertIn(mod, self.source,
                          f"{mod} 必须出现在静态 hiddenimports 里，否则视频无法解析")

    def test_unused_heavy_packages_excluded(self):
        for name in ("pygame", "Crypto", "pycparser"):
            self.assertIn(f'"{name}"', self.source, f"{name} 应被排除以减小体积")

    def test_entry_point_exists(self):
        self.assertTrue((PROJECT_DIR / "enhanced_gui_pyside6_standalone.py").exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
