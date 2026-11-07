"""
空文件夹清理
============

整理完照片后，源目录里常常留下大量"被搬空了"的日期目录
（``2024\\5\\1`` 里的文件都链接/移动走了，只剩空壳）。
本模块负责把它们找出来、按需删除。

行为定义（很重要，决定了"删到哪一层"）
--------------------------------------
给定 **目标路径**（用户选的那个根目录）和它下面的一堆空目录::

    目标/A/B/C          ← C 空，B 只有 C，A 只有 B，A 也是空
    目标/D/E/f.jpg      ← E 里有文件，不算空
    目标/G/h.txt        ← G 里有文件，不算空

清理后的结果是 **目标/A、目标/B、目标/C 全部消失**，而 ``目标`` 本身保留。
也就是"自底向上、能删到哪就删到哪，但绝不动指定的根目录"。

安全护栏（按同样重要的顺序）
----------------------------
1. **绝不删除目标路径本身**，无论它多空。
2. **不跟随符号链接**：链接指向的目录内容不算"这里有东西"，链接本身也不会被删。
   否则一次链接误操作会顺藤摸到源目录去删东西。
3. **不进入、也不删除**本程序自己的数据目录（``logs`` / 目标下若是程序目录），
   以及以 ``.`` 开头的隐藏目录（``.git`` / ``.thumbnails`` 之类通常有用途）。
4. **不跨进回收站**（``$RECYCLE.BIN`` / ``.Trash*``）。
5. 只删**真空目录**：判断标准是"目录里除了子目录之外没有任何条目"，
   也就是用 ``os.rmdir`` 真正删一次 —— 它不是真空就会抛 ``OSError``，
   我们据此跳过，而不是自己靠 ``listdir`` 去猜（那种写法在并发/权限场景下会误判）。
6. 预览（``dry_run=True``）与执行用的是**同一套遍历**，所以预览数量与实际删除一致。

对外接口
--------
``scan_empty_dirs(root)`` → ``CleanupResult``（纯扫描，不动文件）
``remove_empty_dirs(root, dry_run=True)`` → ``CleanupResult``
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from typing import List, Set, Tuple

logger = logging.getLogger(__name__)

#: 这些目录名即使为空也绝不处理（程序数据 / 版本控制 / 回收站）
PROTECTED_DIR_NAMES = frozenset({
    "$RECYCLE.BIN", "System Volume Information",
    ".git", ".svn", ".hg", ".thumbnails", ".cache",
    "logs",
})

#: 以这些前缀开头的目录名一律跳过
PROTECTED_PREFIXES = (".Trash", "~$")

#: 扫描的最大目录层数（防止指到盘符根目录时遍历整个硬盘）
MAX_DEPTH = 32


@dataclass
class CleanupResult:
    """一次清理（或预览）的结果。"""

    root: str
    #: 被删除（或将被删除）的空目录，自底向上的顺序
    removed: List[str] = field(default_factory=list)
    #: 因为不是空目录而保留的目录（只用于统计，不逐条展示）
    kept_non_empty: int = 0
    #: 被护栏挡下的目录（符号链接/隐藏目录/受保护名）
    protected: List[str] = field(default_factory=list)
    #: 删除失败的目录及其原因
    failed: List[Tuple[str, str]] = field(default_factory=list)
    #: 是否只是预览
    dry_run: bool = True
    #: 扫描是否因目录层数超限而提前停止
    truncated: bool = False

    @property
    def removed_count(self) -> int:
        return len(self.removed)

    def to_text(self) -> str:
        """生成给对话框用的纯文本。"""
        title = "预览结果 / Preview" if self.dry_run else "清理结果 / Result"
        lines = [
            f"目标路径 / Target: {self.root}",
            "",
            f"{title}:",
            f"  空目录 / Empty dirs : {self.removed_count}",
            f"  保留（非空）/ Kept  : {self.kept_non_empty}",
        ]
        if self.protected:
            lines.append(f"  跳过（受保护）/ Skipped: {len(self.protected)}")
        if self.failed:
            lines.append(f"  删除失败 / Failed  : {len(self.failed)}")
        if self.truncated:
            lines.append("  ⚠️ 目录过深，已停止继续深入 / depth limit reached")
        if not self.dry_run and self.removed_count == 0 and not self.failed:
            lines += ["", "没有需要清理的空目录 / nothing to clean"]
        return "\n".join(lines)


def _is_protected_name(name: str) -> bool:
    """目录名是否属于"即使为空也不碰"的那一类。"""
    if name in PROTECTED_DIR_NAMES:
        return True
    if name.startswith("."):
        return True
    for prefix in PROTECTED_PREFIXES:
        if name.startswith(prefix):
            return True
    return False


def _walk_post_order(root: str, result: CleanupResult) -> List[str]:
    """
    自底向上遍历目录，返回**所有**子目录（不含 root 本身）。

    用迭代而不是递归：极深目录树（用户可能指到一个盘符）递归会爆栈。
    ``os.scandir`` 的 ``follow_symlinks=False`` 保证不跟随链接。
    """
    ordered: List[str] = []
    stack: List[Tuple[str, int]] = [(root, 0)]
    while stack:
        directory, depth = stack.pop()
        if depth > MAX_DEPTH:
            result.truncated = True
            continue
        try:
            entries = list(os.scandir(directory))
        except OSError as exc:
            result.failed.append((directory, f"无法读取: {exc}"))
            continue
        for entry in entries:
            try:
                # 不跟随符号链接/联接点：它们指向别处，不属于这里
                if entry.is_symlink():
                    continue
                if not entry.is_dir(follow_symlinks=False):
                    continue
            except OSError:
                continue
            if _is_protected_name(entry.name):
                result.protected.append(entry.path)
                continue
            ordered.append(entry.path)
            stack.append((entry.path, depth + 1))
    # 反转后就是"子目录排在父目录之前"的顺序（自底向上）
    ordered.reverse()
    return ordered


def _dir_has_payload(path: str) -> bool:
    """
    目录里除了子目录之外，是否还有任何条目（文件/链接等）。

    只用来区分"因为有文件而不为空"和"因为全是空子目录而暂时非空"，
    从而给 ``kept_non_empty`` 一个有意义的口径。
    """
    try:
        with os.scandir(path) as entries:
            for entry in entries:
                try:
                    if entry.is_dir(follow_symlinks=False) and not entry.is_symlink():
                        continue
                except OSError:
                    return True
                return True
    except OSError:
        return True
    return False


def _normalize_root(root: str) -> str:
    """把用户输入规范化成绝对路径并去掉结尾分隔符。"""
    text = str(root or "").strip().strip('"').strip("'")
    if not text:
        raise ValueError("目标路径为空 / target path is empty")
    expanded = os.path.expanduser(text)
    absolute = os.path.abspath(expanded)
    # 保留盘符根（C:\）与 POSIX 根（/）的形态
    if len(absolute) > 3 or not os.path.splitdrive(absolute)[0]:
        absolute = absolute.rstrip(os.sep)
    if not os.path.isdir(absolute):
        raise FileNotFoundError(f"目录不存在: {absolute}")
    return absolute


def scan_empty_dirs(root: str) -> CleanupResult:
    """
    只扫描、不删除：列出"如果现在清理，会被删掉哪些空目录"。

    不调用 :func:`remove_empty_dirs` 是为了让预览**完全不产生副作用**。
    这里通过"自底向上判断每个目录是否只剩空子目录"来推导同一结果。
    """
    root = _normalize_root(root)
    result = CleanupResult(root=root, removed=[], dry_run=True)

    # 先自底向上收集目录，并记录"哪些目录已经被判定为空"，
    # 这样父目录看到子目录"已空"时才知道自己也可能变空。
    empty: Set[str] = set()
    stack: List[Tuple[str, int]] = [(root, 0)]
    all_dirs: List[str] = []
    while stack:
        directory, depth = stack.pop()
        if depth > MAX_DEPTH:
            result.truncated = True
            continue
        try:
            entries = list(os.scandir(directory))
        except OSError as exc:
            result.failed.append((directory, f"无法读取: {exc}"))
            continue
        for entry in entries:
            try:
                if entry.is_symlink():
                    continue
                if not entry.is_dir(follow_symlinks=False):
                    continue
            except OSError:
                continue
            if _is_protected_name(entry.name):
                result.protected.append(entry.path)
                continue
            all_dirs.append(entry.path)
            stack.append((entry.path, depth + 1))

    # 反向（子目录在前）逐个判定：目录里没有任何非目录条目，
    # 且所有子目录都已被判定为空 → 它也将变成空目录
    for path in reversed(all_dirs):
        try:
            with os.scandir(path) as entries:
                payload = False
                for entry in entries:
                    try:
                        if (entry.is_dir(follow_symlinks=False)
                                and not entry.is_symlink()
                                and not _is_protected_name(entry.name)
                                and entry.path in empty):
                            continue  # 这个子目录会被清掉
                    except OSError:
                        payload = True
                        break
                    payload = True
                    break
        except OSError:
            payload = True
        if payload:
            result.kept_non_empty += 1
        else:
            empty.add(path)
            result.removed.append(path)

    result.removed.reverse()  # 输出时按自顶向下展示，便于阅读
    return result


def remove_empty_dirs(root: str, dry_run: bool = True) -> CleanupResult:
    """
    删除目标路径下的空目录（**目标路径本身不删**）。

    参数:
        root: 目标路径；它下面的空目录才会被处理
        dry_run: True 时只预览（默认），必须显式传 False 才真的删

    返回:
        :class:`CleanupResult`
    """
    if dry_run:
        return scan_empty_dirs(root)

    root = _normalize_root(root)
    result = CleanupResult(root=root, removed=[], dry_run=False)

    candidates = _walk_post_order(root, result)
    for path in candidates:
        if _dir_has_payload(path):
            result.kept_non_empty += 1
            continue
        try:
            # rmdir 是唯一的"真空目录"判定：非空会抛 OSError，不会误删内容
            os.rmdir(path)
        except FileNotFoundError:
            continue          # 已经被前面的步骤连带删掉了
        except OSError as exc:
            # 常见原因：目录里还有子目录没删干净（权限/占用），如实记录
            if os.path.isdir(path):
                result.kept_non_empty += 1
            else:
                result.failed.append((path, str(exc)))
            continue
        result.removed.append(path)
        logger.info("已删除空目录: %s", path)

    result.removed.reverse()
    logger.info("空目录清理完成: 删除 %d 个，保留 %d 个，失败 %d 个",
                result.removed_count, result.kept_non_empty, len(result.failed))
    return result
