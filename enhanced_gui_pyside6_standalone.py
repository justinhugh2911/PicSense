"""
媒体文件整理器 Pro —— 程序入口
==============================

真正的界面代码位于 :mod:`ui.main_window`。本文件只做三件事：

1. 把项目根目录加入 ``sys.path``（双击运行 / PyInstaller 入口都依赖这一点）
2. 转发到 :func:`ui.main_window.main`
3. 保持旧的文件名不变，避免用户已有的快捷方式与打包配置失效

历史上所有代码都平铺在根目录，``enhanced_gui_pyside6_standalone.py`` 就是当时的
入口；重构为分层包结构后仍保留同名入口以维持向后兼容。
"""
import os
import sys

_PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))
if _PROJECT_DIR not in sys.path:
    sys.path.insert(0, _PROJECT_DIR)

from ui.main_window import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main() or 0)
