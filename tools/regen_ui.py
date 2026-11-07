#!/usr/bin/env python
"""
重新生成 ui/ui_generated.py（并在生成后自动精简导入）
====================================================

为什么需要这个脚本
------------------
本项目的界面有两份文件：

* ``PicSense.ui`` —— Designer 的源头，**改界面改这里**
* ``ui/ui_generated.py``   —— ``pyside6-uic`` 生成，程序真正 `import` 的

直接用 ``pyside6-uic`` 会带来一个副作用：它不管三七二十一导入一整套 Qt 类型
（本项目实测 26 个用不到），PyCharm / Pylance 会在「问题」面板里刷一片黄色警告。

于是有人（包括本项目的早期版本）会去手工删导入 —— 但下次重新生成又被覆盖，
而且删漏删错都没人发现。

本脚本把这两步合成一步：

    1. 调 pyside6-uic 生成到临时文件
    2. 用 AST 算出**真正被引用**的名字，只保留这些导入
    3. 原子写入 ui/ui_generated.py

用法::

    python tools/regen_ui.py            # 重新生成
    python tools/regen_ui.py --check    # 只检查是否同步（CI / 提交前用）

``--check`` 与 ``tools/verify.py`` 的「UI 同步」项口径一致：只比较
``class Ui_MainWindow`` 之后的内容，所以导入块的精简不会造成误报。
"""

from __future__ import annotations

import ast
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
UI_FILE = PROJECT_DIR / "PicSense.ui"
TARGET = PROJECT_DIR / "ui" / "ui_generated.py"

#: pyside6-uic 生成的三段导入（顺序固定：QtCore / QtGui / QtWidgets）
_MODULE_ORDER = ("PySide6.QtCore", "PySide6.QtGui", "PySide6.QtWidgets")


def find_uic() -> str | None:
    """定位 pyside6-uic（PATH 上不一定有，解释器旁边的 Scripts 目录里通常有）。"""
    found = shutil.which("pyside6-uic")
    if found:
        return found
    candidate = Path(sys.executable).parent / "Scripts" / "pyside6-uic.exe"
    if candidate.exists():
        return str(candidate)
    return None


def generate() -> str:
    """调用 pyside6-uic 生成到临时文件并返回源码文本。"""
    uic = find_uic()
    if uic is None:
        raise SystemExit(
            "找不到 pyside6-uic。\n"
            "安装：python -m pip install pyside6\n"
            "（注意 `python -m PySide6.scripts.uic` 不存在，那是 PySide2 的路径）"
        )
    if not UI_FILE.exists():
        raise SystemExit(f"找不到界面文件: {UI_FILE}")

    with tempfile.TemporaryDirectory(prefix="bp_uic_") as tmp:
        out = Path(tmp) / "generated.py"
        proc = subprocess.run([uic, str(UI_FILE), "-o", str(out)],
                              capture_output=True, text=True)
        if proc.returncode != 0 or not out.exists():
            raise SystemExit(
                "pyside6-uic 执行失败：\n" + (proc.stderr or proc.stdout).strip())
        return out.read_text(encoding="utf-8")


def used_names(source: str) -> set[str]:
    """用 AST 求出源码里**真正被引用**的标识符名（导入语句自身不算引用）。"""
    tree = ast.parse(source)
    return {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}


def trim_imports(source: str) -> str:
    """
    删除导入块里"从未被引用"的名字，保留其余原样。

    用 AST 定位导入语句（而不是正则），因此**带括号与不带括号两种写法都能处理**：
    uic 在控件多时输出 ``from X import (A, B,\\n    C)``，控件少时输出
    ``from X import A`` —— 只匹配括号形式会在后者上静默失效。

    只在导入语句所在的行范围内做替换，其余文本（横幅注释、class 定义）一个字节都不动，
    这样 ``--check`` 与"别人手工生成"的版本仍然可以按 body 比对。
    """
    needed = used_names(source)

    try:
        tree = ast.parse(source)
    except SyntaxError:
        return source

    nodes = [node for node in tree.body
             if isinstance(node, ast.ImportFrom)
             and node.module in _MODULE_ORDER]
    if not nodes:
        return source

    # 按模块分组，保持第一次出现的顺序；名字也保持原顺序
    grouped: dict[str, list[str]] = {}
    order: list[str] = []
    for node in nodes:
        for alias in node.names:
            local = alias.asname or alias.name
            if local not in needed:
                continue
            if node.module not in grouped:
                grouped[node.module] = []
                order.append(node.module)
            grouped[node.module].append(
                f"{alias.name} as {alias.asname}" if alias.asname else alias.name)

    rendered_blocks = []
    for module in order:
        names = grouped[module]
        if not names:
            continue
        rendered_blocks.append(_render_import(module, names))

    lines = source.splitlines()
    start = min(node.lineno for node in nodes) - 1
    end = max(node.end_lineno or node.lineno for node in nodes)

    new_lines = lines[:start] + rendered_blocks + lines[end:]
    trimmed = "\n".join(new_lines)
    if source.endswith("\n"):
        trimmed += "\n"

    # 删除替换后可能留下的连续空行，并保证 class 前恰好两个空行（PEP8）
    trimmed = re.sub(r"\n{3,}", "\n\n\n", trimmed)
    head, separator, tail = trimmed.partition("class Ui_MainWindow")
    if separator:
        trimmed = head.rstrip("\n") + "\n\n\n" + separator + tail
    return trimmed


def _render_import(module: str, names: list[str]) -> str:
    """把一组名字渲染成 import 语句（能放下就单行，超长再折行）。"""
    one_line = f"from {module} import {', '.join(names)}"
    if len(one_line) <= 79:
        return one_line

    prefix = f"from {module} import ("
    chunks: list[str] = []
    current = ""
    for index, name in enumerate(names):
        suffix = ", " if index < len(names) - 1 else ")"
        piece = name + suffix
        if current and len(current) + len(piece) > 79:
            chunks.append(current.rstrip())      # 不要在行尾留空格
            current = "    " + piece
        else:
            current += piece
    chunks.append(current.rstrip())
    return "\n".join([prefix + chunks[0].lstrip()] + chunks[1:])


#: 生成文件顶部插入的说明（不参与 body 比对，纯提示）
_HEADER_NOTE = (
    "#\n"
    "# 本文件由 tools/regen_ui.py 生成：内部调用 pyside6-uic，再精简掉未使用的导入。\n"
    "# 修改界面请改 PicSense.ui（Designer），然后执行：\n"
    "#     python tools/regen_ui.py\n"
    "# 直接改本文件会在下次生成时被覆盖。\n"
)


def add_header_note(source: str) -> str:
    """在 uic 的注释横幅之后插入一段"如何重新生成"的说明。"""
    marker = "# 直接改本文件会在下次生成时被覆盖。\n"
    if marker in source:
        return source
    lines = source.splitlines(keepends=True)
    # 跳过文件开头的 `#` 注释块（uic 的 WARNING 横幅）
    index = 0
    while index < len(lines) and lines[index].lstrip().startswith("#"):
        index += 1
    return "".join(lines[:index]) + _HEADER_NOTE + "".join(lines[index:])


def body_of(source: str) -> str:
    """只取 ``class Ui_MainWindow`` 之后的内容（与 verify.py 口径一致）。"""
    lines = source.splitlines()
    for index, line in enumerate(lines):
        if line.startswith("class Ui_MainWindow"):
            return "\n".join(lines[index:])
    return source


def main(argv: list[str] | None = None) -> int:
    argv = argv if argv is not None else sys.argv[1:]
    check_only = "--check" in argv

    fresh = generate()
    trimmed = add_header_note(trim_imports(fresh))

    if check_only:
        if not TARGET.exists():
            print(f"[FAIL] 目标文件不存在: {TARGET}")
            return 1
        current = TARGET.read_text(encoding="utf-8")
        if body_of(current) == body_of(trimmed):
            print("OK：ui_generated.py 与 .ui 一致")
            return 0
        print("[FAIL] .ui 已改动，但 ui_generated.py 没有重新生成")
        print("       修复：python tools/regen_ui.py")
        return 1

    TARGET.parent.mkdir(parents=True, exist_ok=True)
    TARGET.write_text(trimmed, encoding="utf-8", newline="\n")

    before = len(_all_import_names(fresh))
    after = len(_all_import_names(trimmed))
    print(f"已生成: {TARGET.relative_to(PROJECT_DIR)}")
    print(f"  导入名: {before} -> {after}（精简 {before - after} 个未使用项）")
    print("  下一步：python tools/verify.py")
    return 0


def _all_import_names(source: str) -> list[str]:
    """统计 Qt 导入里的名字（仅用于生成时提示"精简了多少"）。"""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    names: list[str] = []
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.module in _MODULE_ORDER:
            names.extend(alias.asname or alias.name for alias in node.names)
    return names


if __name__ == "__main__":
    sys.exit(main())
