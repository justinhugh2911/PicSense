#!/usr/bin/env python
"""
项目自检脚本（打包前 / 提交前运行）
==================================

用法::

    python tools/verify.py            # 完整检查
    python tools/verify.py --quick    # 跳过单元测试（只做编译 + 静态检查 + 冒烟）

检查项：
1. 所有 .py 能否编译（语法错误）
2. pyflakes 静态检查（未定义名、未使用导入、重复键等）
3. 单元/回归测试（tests/）
4. 无头 GUI 冒烟：用 offscreen 平台构造主窗口，验证菜单、下拉框与配置读写

退出码：0 全部通过；非 0 表示有失败项。
"""

from __future__ import annotations

import io
import os
import py_compile
import sys
import tempfile
import traceback
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

EXIT_OK = 0
EXIT_FAIL = 1

#: 机器生成的文件（不参与静态检查）
GENERATED_FILES = {"ui_generated.py"}

# 允许存在但不致命的 pyflakes 类别（其余一律视为失败）
IGNORABLE_PYFLAKES = (
    "imported but unused",
    "redefinition of unused",
    "assigned to but never used",
    "is assigned to but never used",
    "f-string is missing placeholders",
)


def _print_header(title: str) -> None:
    print()
    print("=" * 70)
    print(title)
    print("=" * 70)


def check_compile() -> bool:
    """编译所有源文件。"""
    _print_header("1/5 语法编译检查")
    failures = []
    for path in sorted(PROJECT_DIR.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        try:
            py_compile.compile(str(path), cfile=str(path) + ".verifyc", doraise=True)
        except py_compile.PyCompileError as exc:
            failures.append((path, exc))
        finally:
            temp = Path(str(path) + ".verifyc")
            if temp.exists():
                temp.unlink(missing_ok=True)

    if failures:
        for path, exc in failures:
            print(f"  [FAIL] {path.relative_to(PROJECT_DIR)}")
            print(f"         {exc}")
        return False
    print(f"  OK：{len(list(PROJECT_DIR.rglob('*.py')))} 个文件全部编译通过")
    return True


def check_pyflakes() -> bool:
    """静态检查（需要 pyflakes，缺失时跳过而不是失败）。"""
    _print_header("2/5 静态检查（pyflakes）")
    try:
        from pyflakes.api import checkRecursive
        from pyflakes.reporter import Reporter
    except ImportError:
        print("  跳过：未安装 pyflakes（pip install pyflakes）")
        return True

    buffer = io.StringIO()
    checkRecursive([str(PROJECT_DIR)], Reporter(buffer, buffer))
    findings = [line for line in buffer.getvalue().splitlines()
                if line.strip() and not any(name in line for name in GENERATED_FILES)]
    if not findings:
        print("  OK：没有发现问题")
        return True

    fatal = [line for line in findings
             if not any(tag in line for tag in IGNORABLE_PYFLAKES)]
    shown = 0
    for line in findings:
        mark = "[FAIL]" if line in fatal else "[warn]"
        print(f"  {mark} {line}")
        shown += 1
        if shown >= 60:
            print("  ...（输出已截断）")
            break

    print(f"  共 {len(findings)} 条，其中致命 {len(fatal)} 条")
    return not fatal


def check_tests() -> bool:
    """
    运行单元测试。

    注意：这里用进程内的 unittest 运行器，而不是 subprocess 捕获输出。
    某些受限环境（沙箱 / 没有命名管道权限）下 subprocess 的管道会直接失败。
    """
    _print_header("3/5 单元/回归测试")
    import unittest

    loader = unittest.TestLoader()
    try:
        suite = loader.discover(str(PROJECT_DIR / "tests"), top_level_dir=str(PROJECT_DIR))
    except Exception:
        print("  [FAIL] 无法加载测试用例：")
        print(traceback.format_exc())
        return False

    stream = io.StringIO()
    runner = unittest.TextTestRunner(stream=stream, verbosity=0)
    result = runner.run(suite)
    print(f"  运行 {result.testsRun} 个用例，失败 {len(result.failures)}，错误 {len(result.errors)}")
    if result.wasSuccessful():
        print("  OK")
        return True

    for case, tb in result.failures + result.errors:
        print(f"  [FAIL] {case}")
        print("\n".join("         " + line for line in tb.strip().splitlines()[-8:]))
    return False


def check_gui_smoke() -> bool:
    """无头构造主窗口，验证界面/菜单/配置读写。"""
    _print_header("5/5 无头 GUI 冒烟测试")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    try:
        from PySide6.QtWidgets import QApplication
    except ImportError:
        print("  跳过：未安装 PySide6")
        return True

    import json
    import shutil

    temp_dir = Path(tempfile.mkdtemp(prefix="bp_verify_"))
    try:
        for name in ("config.json", "patterns.json"):
            source = PROJECT_DIR / name
            if source.exists():
                shutil.copy2(source, temp_dir / name)

        # 必须保持引用，否则 Qt 会崩溃
        QApplication.instance() or QApplication([])
        import ui.main_window as gui_module
        window = gui_module.EnhancedMediaOrganizerGUI(base_dir=str(temp_dir))

        problems = []
        # 三个曾经是空菜单的容器必须有 action
        for menu_name in ("menu_view_analysis_report", "menu_view_regular_expression", "menu_quit"):
            menu = getattr(window.ui, menu_name, None)
            if menu is None or not menu.actions():
                problems.append(f"{menu_name} 仍为空菜单")

        # 下拉框文案必须存在且数量正确
        if window.operation_combo.count() != 3:
            problems.append("操作类型下拉框选项数量异常")
        if window.exist_action_combo.count() != 3:
            problems.append("同名处理下拉框选项数量异常")

        # 保存配置必须写入 ASCII 标识符（本地化文案会导致文件操作全部失败）
        window.operation_combo.setCurrentIndex(2)
        window.exist_action_combo.setCurrentIndex(1)
        window._save_config(silent=True)
        saved = json.loads((temp_dir / "config.json").read_text(encoding="utf-8"))
        if saved.get("file_operation") != "move":
            problems.append(f"config.json 的 file_operation 应为 'move'，实际 {saved.get('file_operation')!r}")
        if saved.get("exist_action") != "overwrite":
            problems.append(f"config.json 的 exist_action 应为 'overwrite'，实际 {saved.get('exist_action')!r}")

        # 读回必须一致
        window.operation_combo.setCurrentIndex(0)
        window.exist_action_combo.setCurrentIndex(0)
        window._load_config()
        if (window.operation_combo.currentIndex(), window.exist_action_combo.currentIndex()) != (2, 1):
            problems.append("_load_config 未能按索引恢复下拉框状态")

        # 英文界面刷新不应抛异常
        window.language = "en"
        window._refresh_ui_texts()
        if window.operation_combo.itemText(0) != "Link":
            problems.append(f"英文界面刷新异常: {window.operation_combo.itemText(0)!r}")
        window.language = "zh"
        window._refresh_ui_texts()

        window.close()

        if problems:
            for item in problems:
                print(f"  [FAIL] {item}")
            return False
        print("  OK：窗口构造、菜单、下拉框、配置读写、多语言刷新均正常")
        return True
    except Exception:
        print("  [FAIL] 冒烟测试异常：")
        print(traceback.format_exc())
        return False
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


def check_ui_sync() -> bool:
    """
    检查 ``PicSense.ui`` 与 ``ui/ui_generated.py`` 是否同步。

    为什么需要这一项
    ----------------
    本项目的界面有两个文件：Designer 的 ``.ui``（源头）和 uic 生成的
    ``ui_generated.py``（程序真正加载的）。**改完 .ui 忘记重新生成**是最容易犯、
    又最难发现的错：程序能正常跑，只是界面停留在旧版本，改的属性全都不生效。

    具体实现复用 :mod:`tools.regen_ui`（进程内调用，不走 subprocess 管道 ——
    受限环境里管道会失败）。比较时只比 ``class Ui_MainWindow`` 之后的内容，
    所以"导入块被精简过"不会造成误报。

    失败时给出可直接执行的修复命令。
    """
    _print_header("4/5 UI 同步检查（.ui -> ui_generated.py）")

    ui_file = PROJECT_DIR / "PicSense.ui"
    generated = PROJECT_DIR / "ui" / "ui_generated.py"
    if not ui_file.exists() or not generated.exists():
        print(f"  跳过：缺少 {ui_file.name} 或 {generated.name}")
        return True

    try:
        from tools import regen_ui
    except ImportError as exc:
        print(f"  跳过：无法导入 tools.regen_ui（{exc}）")
        return True

    try:
        fresh = regen_ui.trim_imports(regen_ui.generate())
    except SystemExit as exc:      # 找不到 pyside6-uic / 生成失败
        message = str(exc)
        if "找不到 pyside6-uic" in message:
            print("  跳过：找不到 pyside6-uic，无法比对（这不是失败）")
            print("         需要时执行：python -m pip install pyside6")
            return True
        print(f"  [FAIL] 生成失败：{message}")
        return False
    except Exception:  # noqa: BLE001 - 任何异常都不该让自检崩掉
        print("  [FAIL] UI 同步检查异常：")
        print(traceback.format_exc())
        return False

    current = generated.read_text(encoding="utf-8")
    fresh_body = regen_ui.body_of(fresh)
    current_body = regen_ui.body_of(current)

    if fresh_body == current_body:
        print("  OK：ui_generated.py 与 .ui 一致")
        return True

    # 定位第一处差异，便于人工判断
    fresh_lines = fresh_body.splitlines()
    current_lines = current_body.splitlines()
    first_diff = 0
    for index in range(min(len(fresh_lines), len(current_lines))):
        if fresh_lines[index] != current_lines[index]:
            first_diff = index
            break
    print("  [FAIL] .ui 已改动，但 ui_generated.py 没有重新生成")
    print(f"         第 {first_diff + 1} 行起不一致：")
    fresh_line = fresh_lines[first_diff] if first_diff < len(fresh_lines) else "<文件结束>"
    current_line = current_lines[first_diff] if first_diff < len(current_lines) else "<文件结束>"
    print(f"           .ui 生成版: {fresh_line[:110]}")
    print(f"           仓库现有  : {current_line[:110]}")
    print("         修复：python tools/regen_ui.py")
    return False


def main(argv: list[str] | None = None) -> int:
    argv = argv if argv is not None else sys.argv[1:]
    quick = "--quick" in argv

    print(f"项目目录: {PROJECT_DIR}")
    print(f"Python: {sys.version.split()[0]}  ({sys.executable})")
    print(f"平台: {sys.platform}")

    results = {
        "编译": check_compile(),
        "静态检查": check_pyflakes(),
    }
    if not quick:
        results["单元测试"] = check_tests()
    results["UI 同步"] = check_ui_sync()
    results["GUI 冒烟"] = check_gui_smoke()

    _print_header("汇总")
    for name, ok in results.items():
        print(f"  {'PASS' if ok else 'FAIL'}  {name}")

    return EXIT_OK if all(results.values()) else EXIT_FAIL


if __name__ == "__main__":
    sys.exit(main())
