"""
界面生成链路的回归测试（.ui -> ui_generated.py）
===============================================

本项目的界面由两份文件组成：

* ``PicSense.ui``  —— Designer 源头（人改这个）
* ``ui/ui_generated.py``    —— uic 生成（程序加载这个）

这条链路有两个**只在"忘记同步"时才暴露**的坑，本文件各钉一条：

1. 改了 ``.ui`` 却没重新生成 → 程序照常运行，但界面停留在旧版本（最难发现）。
2. 直接跑 ``pyside6-uic`` 会导入一整套用不到的 Qt 类型（实测 26 个），
   让 IDE 里刷出一片警告；手工删又会在下次生成时被覆盖。

对应做法：统一用 ``python tools/regen_ui.py`` 生成（它内部调 uic + 精简导入），
并用 ``python tools/regen_ui.py --check`` 或 ``tools/verify.py`` 的「UI 同步」项做校验。
"""
import ast
import sys
import unittest
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

from tools import regen_ui

GENERATED = PROJECT_DIR / "ui" / "ui_generated.py"


class TestTrimImports(unittest.TestCase):
    """``trim_imports`` 必须只删"确实没用到"的名字。"""

    SAMPLE = (
        "# banner\n"
        "from PySide6.QtCore import (QCoreApplication, QDate, QLocale, Qt)\n"
        "from PySide6.QtGui import (QAction, QColor, QPixmap)\n"
        "from PySide6.QtWidgets import (QApplication, QWidget, QLabel)\n"
        "\n"
        "\n"
        "class Ui_MainWindow(object):\n"
        "    def setupUi(self, MainWindow):\n"
        "        widget = QWidget(MainWindow)\n"
        "        label = QLabel(widget)\n"
        "        widget.setObjectName(QCoreApplication.translate('c', u'x'))\n"
        "        Qt.AlignmentFlag.AlignCenter\n"
        "        QAction(widget)\n"
    )

    def test_keeps_only_used_names(self):
        trimmed = regen_ui.trim_imports(self.SAMPLE)
        # 用到的一定在
        for used in ("QCoreApplication", "Qt", "QAction", "QWidget", "QLabel"):
            self.assertIn(used, trimmed, f"{used} 被引用了，不该被删")
        # 没用到的必须消失
        for unused in ("QDate", "QLocale", "QColor", "QPixmap", "QApplication"):
            self.assertNotIn(unused, trimmed, f"{unused} 没被引用，应当删除")

    def test_body_is_untouched(self):
        """精简导入绝不能改动 class 之后的任何内容。"""
        before = regen_ui.body_of(self.SAMPLE)
        after = regen_ui.body_of(regen_ui.trim_imports(self.SAMPLE))
        self.assertEqual(before, after)

    def test_result_still_parses(self):
        """精简后的代码必须仍然是合法 Python。"""
        trimmed = regen_ui.trim_imports(self.SAMPLE)
        ast.parse(trimmed)  # 不抛异常即通过

    def test_completely_unused_module_is_dropped(self):
        sample = (
            "from PySide6.QtCore import QDate\n"
            "from PySide6.QtWidgets import QWidget\n"
            "\n"
            "\n"
            "class Ui_MainWindow(object):\n"
            "    def setupUi(self, w):\n"
            "        QWidget(w)\n"
        )
        trimmed = regen_ui.trim_imports(sample)
        self.assertNotIn("PySide6.QtCore", trimmed)
        self.assertIn("QWidget", trimmed)


class TestGeneratedFileIsClean(unittest.TestCase):
    """仓库里的 ui_generated.py 本身必须干净。"""

    def test_no_unused_imports(self):
        """生成物里不应残留未使用的导入（否则 IDE 会一直报）。"""
        try:
            from pyflakes.api import check
            from pyflakes.reporter import Reporter
        except ImportError:
            self.skipTest("未安装 pyflakes")

        import io

        buffer = io.StringIO()
        source = GENERATED.read_text(encoding="utf-8")
        check(source, str(GENERATED), Reporter(buffer, buffer))
        findings = [line for line in buffer.getvalue().splitlines() if line.strip()]
        self.assertEqual(findings, [], "ui_generated.py 存在静态检查问题:\n" + "\n".join(findings))

    def test_header_says_how_to_regenerate(self):
        """生成物顶部要告诉后来者"别手改，怎么重新生成"。"""
        head = "\n".join(GENERATED.read_text(encoding="utf-8").splitlines()[:8])
        self.assertIn("tools/regen_ui.py", head)

    def test_class_is_present(self):
        self.assertIn("class Ui_MainWindow", GENERATED.read_text(encoding="utf-8"))


class TestUiIsInSync(unittest.TestCase):
    """``.ui`` 与生成文件必须同步（改完 .ui 忘记生成 = 界面更新不生效）。"""

    def test_generated_matches_ui_file(self):
        try:
            fresh = regen_ui.trim_imports(regen_ui.generate())
        except SystemExit as exc:
            if "找不到 pyside6-uic" in str(exc):
                self.skipTest("环境里没有 pyside6-uic")
            raise

        current = GENERATED.read_text(encoding="utf-8")
        self.assertEqual(
            regen_ui.body_of(fresh), regen_ui.body_of(current),
            ".ui 与 ui_generated.py 不同步，请执行：python tools/regen_ui.py",
        )


class TestVerifyHasSyncCheck(unittest.TestCase):
    """``tools/verify.py`` 必须把 UI 同步做成固定检查项。"""

    def test_verify_includes_ui_sync(self):
        source = (PROJECT_DIR / "tools" / "verify.py").read_text(encoding="utf-8")
        self.assertIn("check_ui_sync", source)
        self.assertIn("UI 同步", source)

    def test_regen_script_supports_check_flag(self):
        source = (PROJECT_DIR / "tools" / "regen_ui.py").read_text(encoding="utf-8")
        self.assertIn("--check", source)


if __name__ == "__main__":
    unittest.main(verbosity=2)
