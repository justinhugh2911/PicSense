"""
文件去重模块（三级流水线）
==========================

把参考脚本 ``A_DO_EASY/去重2.py`` 里经过验证的算法吸收进本项目，重新实现为
**纯标准库、可测试、无交互**的库模块。这里刻意不 import 那个脚本：它的模块名
含中文（无法 ``import``）、依赖 ``tqdm``（本项目不引入新依赖），并且 ``main()``
里既有 ``input()`` 交互又有硬编码路径，只能当脚本用。

三级流水线
----------
第 1 级：按文件大小分组（只 stat，不读内容）
    大小唯一的文件不可能有重复，直接排除。绝大多数照片/视频在这一级就被淘汰，
    代价是一次 ``os.scandir`` + ``stat``，零字节读取。

第 2 级：模糊哈希（头部 4KB + 尾部 4KB + 文件大小编入哈希）
    只读约 8 KB 就能排除"大小相同、内容不同"的文件。
    **模糊哈希只用于筛选候选，绝不用于判定重复** —— 两个文件可以有完全相同的
    头尾采样却是不同文件（中间部分不同），所以它只能把候选集缩小，不能定性。

第 3 级：全量哈希（SHA-256）
    只有模糊哈希相同的文件才会被完整读取，分块流式计算，内存占用与文件大小无关。
    重复判定严格等于 ``same size AND same full_hash``。

增量缓存（SQLite）
------------------
指纹库与分析缓存**共用同一个** ``<程序目录>/data.db``（表名 ``fingerprints``），
按路径记录 ``(size, mtime_ns, fuzzy_hash, full_hash, algorithm)``：

* ``(size, mtime_ns)`` 未变的文件不重复计算哈希（命中缓存）；
* 只写了完整哈希的行才算"完全命中"，只有模糊哈希的行只省第 2 级的 IO；
* SQLite 事务是原子的，避免了参考脚本"每次 JSON 全量重写"的写放大；
* 索引 ``full_hash`` 可以直接按内容哈希聚合出重复组（``iter_hash_groups``）。

> 历史上这里曾是独立的 ``dedup_fingerprints.db``；与分析缓存合并成单个
> ``data.db`` 后，用户目录里只剩一份数据库（含 -wal/-shm 也就 3 个文件），
> 备份和迁移都简单。旧库文件会在启动时被 ``platform_utils.cleanup_legacy_databases``
> 自动清理（内容都是可重建的缓存）。

文件搬运/删除的安全语义
-----------------------
* 搬运复用 :func:`file_ops.move_file_safely`（同分区原子 ``os.replace``，
  跨分区"复制 → 校验大小 → 原子替换 → 删源"，绝不预先删除既有目标）。
* 删除只在本模块里 ``os.remove``，且**删前重新 stat 校验大小**：报告可能是几分钟
  前生成的，期间文件被改写时宁可跳过也不误删。
* 每组第一个文件永远是保留项；受保护的记录文件（config.json / date_files.json /
  analysis_cache.db / dedup_fingerprints.db ...）一律跳过。
* ``delete`` 的二次确认由调用方（GUI / CLI）负责，本模块只负责执行并返回明细。

与参考脚本的主要差异（为什么这么改）
------------------------------------
1. **不生成 ``fuzzy_`` 伪哈希**：参考脚本在"第 2 级就已唯一"时给文件造一个
   ``fuzzy_{size}_{hash}`` 写进指纹库，等于把"候选"伪装成"内容哈希"，一旦后续
   逻辑按哈希聚合就会把不同内容当成同一份数据。本模块的指纹库只有真实哈希，
   没算过就是 NULL。
2. **指纹库从 JSON 换成 SQLite**：原子更新、按路径 O(log n) 查询、可以只更新
   变动行；JSON 方案每次都要重写整个文件。
3. **进度用回调而不是 tqdm**：GUI 线程安全，且不引入依赖。
4. **不 ``print`` 也不 ``input()``**：用 ``logging``；报告由 ``to_text()`` 生成，
   交互（是否真的删除）交给调用方。
5. **多进程换成流式单线程**：去重的瓶颈是磁盘 IO 而不是 CPU，进程池会放大
   磁盘随机读；而且多进程在打包环境（Windows freeze_support）下容易出问题。
   第 1、2 级已经把需要完整读取的文件压到极少，单线程足够。需要时可以后续
   再按批次并发，接口不变。
6. **空文件按普通文件处理**：多个空文件是真正的重复（size=0 且哈希相同），
   参考脚本也能处理，但本模块显式在报告里体现（浪费 0 字节）。

典型用法
--------
::

    from core import dedup
    report = dedup.find_duplicates(r"D:\\photos")
    print(report.to_text())
    # 只预览、不动文件：
    dedup.resolve_duplicates(report, action="move", target_dir=r"D:\\dup", dry_run=True)
"""

from __future__ import annotations

import hashlib
import logging
import os
import sqlite3
import struct
import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Dict, Iterable, List, NamedTuple, Optional, Sequence

from infra import platform_utils
from infra import safe_io
from core.file_operations import move_file_safely
from infra.operations import normalize_operation

logger = logging.getLogger(__name__)

# --------------------------------------------------------------------------- #
# 常量
# --------------------------------------------------------------------------- #
#: 全量哈希算法（``hashlib.new`` 支持的任意名字，如 md5 / sha256 / blake2b）
HASH_ALGORITHM = "sha256"

#: 模糊哈希的头部采样字节数（第 2 级）
SAMPLE_HEAD_BYTES = 4096

#: 模糊哈希的尾部采样字节数（第 2 级）
SAMPLE_TAIL_BYTES = 4096

#: 全量哈希的读取块大小（1MB，兼顾顺序读吞吐与内存）
CHUNK_SIZE = 1024 * 1024

#: 指纹库默认文件名
DEFAULT_DB_NAME = platform_utils.DATA_DB_NAME  # 与分析缓存共用 data.db

#: 空文件的模糊哈希（固定值，避免每次开文件）
EMPTY_FUZZY_HASH = hashlib.sha256(b"empty_file_size_0").hexdigest()

#: 本程序自己的数据文件：既不能被当作待去重的目标，也绝不能被删除/搬走
PROTECTED_FILENAMES = frozenset({
    "config.json",
    "patterns.json",
    "date_files.json",
    "unparsed_files.json",
    "processing_stats.json",
    platform_utils.DATA_DB_NAME,
})

#: SQLite 的伴生文件后缀（``xxx.db-wal`` / ``-shm`` / ``-journal``），
#: 扫描时必须一起跳过，否则会把本程序自己的库文件当成重复候选去读。
_SQLITE_SIDECAR_SUFFIXES = ("-wal", "-shm", "-journal")

#: 保留规则（``resolve_duplicates`` 的 ``keep`` 参数）
KEEP_RULES = ("shortest_path", "oldest", "newest", "first")

#: 结果明细最多返回多少条（避免极端情况下返回几十万个字典）
MAX_DETAILS = 2000

#: 进度回调签名：``callback(current, total, message)``
ProgressCallback = Callable[[int, int, str], None]

#: ``action="delete"`` 认可的同义词
_DELETE_ALIASES = frozenset({"delete", "remove", "unlink", "trash", "删除", "移除"})


# --------------------------------------------------------------------------- #
# 进度回调
# --------------------------------------------------------------------------- #
def _emit_progress(callback: Optional[ProgressCallback], current: int, total: int,
                   message: str) -> None:
    """
    安全地上报进度。

    回调由调用方（GUI）提供，**任何异常都必须被吞掉并记日志**：一个画进度条的
    回调出错不该让整批去重任务失败。
    """
    if callback is None:
        return
    try:
        callback(int(current), int(total), str(message))
    except Exception as exc:  # noqa: BLE001 - 故意兜底：回调异常不得中断去重
        logger.debug("进度回调异常（已忽略）/ progress callback failed: %s", exc)


def default_fingerprint_db_path() -> str:
    """指纹库默认路径：``<app_dir>/dedup_fingerprints.db``。"""
    return str(platform_utils.default_db_path())


# --------------------------------------------------------------------------- #
# 哈希计算
# --------------------------------------------------------------------------- #
def compute_fuzzy_hash(
    file_path: str,
    size: Optional[int] = None,
    head_bytes: int = SAMPLE_HEAD_BYTES,
    tail_bytes: int = SAMPLE_TAIL_BYTES,
) -> Optional[str]:
    """
    第 2 级：模糊哈希 = SHA-256(文件大小 || 头部采样 || 尾部采样)。

    只读取约 ``head_bytes + tail_bytes`` 字节，因此比全量哈希快几个数量级；
    文件大小编入哈希，避免"不同大小、头尾恰好相同"的碰撞。

    参数:
        file_path: 文件路径
        size: 已知的文件大小（省一次 stat）；None 时自行 stat
        head_bytes: 头部采样字节数
        tail_bytes: 尾部采样字节数

    返回:
        十六进制哈希；空文件返回固定的 :data:`EMPTY_FUZZY_HASH`；
        读取失败返回 ``None``（该文件会被排除在重复判定之外）。

    注意:
        这个值**不能**用来判定重复，只能用来把候选集缩小。
    """
    try:
        if size is None:
            size = os.path.getsize(file_path)
        if size <= 0:
            return EMPTY_FUZZY_HASH

        hasher = hashlib.sha256()
        hasher.update(struct.pack(">Q", int(size)))
        with open(file_path, "rb") as handle:
            hasher.update(handle.read(head_bytes))
            if size > head_bytes:
                # 头部已读完时不必重复读，偏移至少落在头部之后
                handle.seek(max(int(size) - tail_bytes, head_bytes))
                hasher.update(handle.read(tail_bytes))
        return hasher.hexdigest()
    except OSError as exc:
        logger.warning("模糊哈希计算失败 / fuzzy hash failed %s: %s", file_path, exc)
        return None
    except struct.error as exc:  # size 超过 2**64（理论上不可能）
        logger.warning("文件大小异常 / invalid size %s: %s", file_path, exc)
        return None


def compute_full_hash(
    file_path: str,
    algorithm: str = HASH_ALGORITHM,
    chunk_size: int = CHUNK_SIZE,
) -> Optional[str]:
    """
    第 3 级：全量哈希（分块流式读取，内存占用与文件大小无关）。

    参数:
        file_path: 文件路径
        algorithm: ``hashlib.new`` 支持的算法名
        chunk_size: 每次读取的字节数

    返回:
        十六进制哈希；读取失败或算法不可用时返回 ``None``。
    """
    try:
        hasher = hashlib.new(algorithm)
    except ValueError as exc:
        logger.error("不支持的哈希算法 / unsupported algorithm %r: %s", algorithm, exc)
        return None

    try:
        with open(file_path, "rb") as handle:
            for chunk in iter(lambda: handle.read(chunk_size), b""):
                hasher.update(chunk)
        return hasher.hexdigest()
    except OSError as exc:
        logger.warning("全量哈希计算失败 / full hash failed %s: %s", file_path, exc)
        return None


# --------------------------------------------------------------------------- #
# 文件扫描
# --------------------------------------------------------------------------- #
class FileEntry(NamedTuple):
    """一次 stat 得到的文件信息（size / mtime_ns 一致才算缓存有效）。"""

    path: str
    size: int
    mtime_ns: int


def _protected_scan_names() -> set:
    """
    扫描时要跳过的文件名集合（小写）。

    除了 :data:`PROTECTED_FILENAMES` 本身，还要带上 SQLite 的伴生文件
    （``dedup_fingerprints.db-wal`` / ``-shm`` / ``-journal``）：
    它们同样属于"本程序自己的数据"，既不该被哈希，也不该出现在重复报告里。
    """
    names = set()
    for name in PROTECTED_FILENAMES:
        lowered = name.lower()
        names.add(lowered)
        for suffix in _SQLITE_SIDECAR_SUFFIXES:
            names.add(lowered + suffix)
    return names


def _normalize_extensions(extensions: Optional[Iterable[str]]) -> Optional[frozenset]:
    """把扩展名列表归一化成 ``{'.jpg', '.png'}`` 形式；空值返回 None（不过滤）。"""
    if not extensions:
        return None
    result = set()
    for extension in extensions:
        text = str(extension or "").strip().lower()
        if not text:
            continue
        if not text.startswith("."):
            text = "." + text
        result.add(text)
    return frozenset(result) or None


def scan_files(
    source_dir: str,
    extensions: Optional[Iterable[str]] = None,
    exclude_names: Iterable[str] = (),
    exclude_dirs: Optional[Iterable[str]] = None,
    follow_symlinks: bool = False,
) -> List[FileEntry]:
    """
    递归扫描目录，返回 ``[FileEntry(path, size, mtime_ns), ...]``。

    * 不跟随符号链接目录（避免环和重复统计），``follow_symlinks=True`` 可打开；
    * 跳过 :data:`PROTECTED_FILENAMES`（含 SQLite 伴生文件）与 ``exclude_names``
      指定的文件名；
    * 跳过 ``exclude_dirs`` 指定的目录（绝对路径或相对 ``source_dir``）；
    * 单个目录/文件不可读时记日志继续（一个坏目录不该让整次扫描失败）。
    """
    root = os.path.abspath(os.fspath(source_dir))
    extension_set = _normalize_extensions(extensions)

    excluded_names = _protected_scan_names()
    for name in exclude_names or ():
        text = str(name or "").strip()
        if text:
            excluded_names.add(os.path.basename(text).lower())

    excluded_dirs = set()
    for directory in exclude_dirs or ():
        text = str(directory or "").strip()
        if not text:
            continue
        if not os.path.isabs(text):
            text = os.path.join(root, text)
        excluded_dirs.add(os.path.normcase(os.path.abspath(text)))

    entries: List[FileEntry] = []
    stack = [root]
    while stack:
        current = stack.pop()
        if os.path.normcase(current) in excluded_dirs:
            continue
        try:
            with os.scandir(current) as iterator:
                for entry in iterator:
                    try:
                        if entry.is_dir(follow_symlinks=follow_symlinks):
                            if entry.is_symlink() and not follow_symlinks:
                                continue
                            stack.append(entry.path)
                            continue
                        if not entry.is_file(follow_symlinks=follow_symlinks):
                            continue
                        if entry.name.lower() in excluded_names:
                            continue
                        if extension_set is not None:
                            if os.path.splitext(entry.name)[1].lower() not in extension_set:
                                continue
                        stat_result = entry.stat(follow_symlinks=follow_symlinks)
                    except OSError as exc:
                        logger.debug("跳过无法访问的目录项 / skip unreadable entry %s: %s",
                                     getattr(entry, "path", current), exc)
                        continue
                    entries.append(FileEntry(
                        path=os.path.abspath(entry.path),
                        size=int(stat_result.st_size),
                        mtime_ns=int(stat_result.st_mtime_ns),
                    ))
        except OSError as exc:
            logger.warning("无法读取目录 / cannot read directory %s: %s", current, exc)

    entries.sort(key=lambda item: item.path)
    return entries


# --------------------------------------------------------------------------- #
# SQLite 指纹库
# --------------------------------------------------------------------------- #
class FingerprintStore:
    """
    指纹库（SQLite）。

    表结构::

        fingerprints(path PK, size, mtime_ns, fuzzy_hash, full_hash,
                     algorithm, updated_at)
        meta(key PK, value)

    * ``path`` 是主键，按路径查 ``(size, mtime_ns, fuzzy_hash, full_hash)`` 是 O(log n)；
    * ``full_hash`` 建索引，可直接按内容哈希聚合出重复组（:meth:`iter_hash_groups`）；
    * 所有写入走事务（``with self._conn``），要么全成功要么全回滚。

    也可当作上下文管理器使用::

        with FingerprintStore(db_path) as store:
            store.get_many(paths)
    """

    _SCHEMA = """
    CREATE TABLE IF NOT EXISTS fingerprints (
        path       TEXT PRIMARY KEY,
        size       INTEGER NOT NULL,
        mtime_ns   INTEGER NOT NULL,
        fuzzy_hash TEXT,
        full_hash  TEXT,
        algorithm  TEXT NOT NULL DEFAULT 'sha256',
        updated_at REAL NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_dedup_full_hash ON fingerprints(full_hash);
    CREATE INDEX IF NOT EXISTS idx_dedup_size ON fingerprints(size);
    CREATE TABLE IF NOT EXISTS meta (
        key   TEXT PRIMARY KEY,
        value TEXT NOT NULL
    );
    """

    def __init__(self, db_path: Optional[str] = None):
        """
        参数:
            db_path: 数据库路径；None 时用 :func:`default_fingerprint_db_path`
        """
        self.db_path = os.path.abspath(str(db_path or default_fingerprint_db_path()))
        parent = os.path.dirname(self.db_path) or "."
        safe_io.ensure_dir(parent)

        self._conn = sqlite3.connect(self.db_path, timeout=15.0)
        try:
            self._conn.row_factory = sqlite3.Row
            try:
                # WAL 让"读不阻塞写"，网络盘/只读介质上可能不支持，失败就退回默认
                self._conn.execute("PRAGMA journal_mode=WAL")
            except sqlite3.Error as exc:
                logger.debug("无法启用 WAL（忽略）/ cannot enable WAL: %s", exc)
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.executescript(self._SCHEMA)
            self._conn.commit()
            self._conn.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES('schema_version', '1')"
            )
            self._conn.commit()
        except BaseException:
            self._conn.close()
            raise

    # -- 上下文管理 ----------------------------------------------------- #
    def __enter__(self) -> "FingerprintStore":
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        self.close()

    def close(self) -> None:
        """关闭连接（可重复调用）。"""
        connection = getattr(self, "_conn", None)
        if connection is None:
            return
        try:
            connection.close()
        except sqlite3.Error as exc:  # pragma: no cover - 关闭失败无处可报
            logger.debug("关闭指纹库失败 / close failed: %s", exc)
        finally:
            self._conn = None  # type: ignore[assignment]

    # -- 读 ------------------------------------------------------------- #
    def get(self, path: str) -> Optional[Dict[str, Any]]:
        """按路径取一条记录；不存在返回 None。"""
        connection = self._conn
        if connection is None:
            return None
        row = connection.execute(
            "SELECT path, size, mtime_ns, fuzzy_hash, full_hash, algorithm"
            " FROM fingerprints WHERE path = ?",
            (str(path),),
        ).fetchone()
        return dict(row) if row is not None else None

    def get_many(self, paths: Iterable[str]) -> Dict[str, Dict[str, Any]]:
        """
        批量取记录（分批 ``IN`` 查询，避免撞上 SQLite 的变量个数上限）。

        返回 ``{path: {...}}``，查不到的路径不会出现在结果里。
        """
        connection = self._conn
        if connection is None:
            return {}
        result: Dict[str, Dict[str, Any]] = {}
        path_list = [str(path) for path in paths]
        for start in range(0, len(path_list), 500):
            chunk = path_list[start:start + 500]
            if not chunk:
                continue
            placeholders = ",".join("?" * len(chunk))
            cursor = connection.execute(
                "SELECT path, size, mtime_ns, fuzzy_hash, full_hash, algorithm"
                f" FROM fingerprints WHERE path IN ({placeholders})",
                chunk,
            )
            for row in cursor:
                result[row["path"]] = dict(row)
        return result

    def count(self) -> int:
        """指纹库里的记录总数。"""
        connection = self._conn
        if connection is None:
            return 0
        row = connection.execute("SELECT COUNT(*) FROM fingerprints").fetchone()
        return int(row[0]) if row else 0

    def iter_hash_groups(self, min_count: int = 2) -> List[tuple]:
        """
        按 ``(size, full_hash)`` 聚合出可能重复的组。

        返回 ``[(size, full_hash, [path, ...]), ...]``，只包含文件数 ``>= min_count``
        的组。仅用于核对/调试：判定重复仍然由 :func:`find_duplicates` 负责。
        """
        connection = self._conn
        if connection is None:
            return []
        cursor = connection.execute(
            "SELECT path, size, full_hash FROM fingerprints"
            " WHERE full_hash IS NOT NULL AND full_hash <> ''"
            " ORDER BY size, full_hash, path"
        )
        groups: List[tuple] = []
        current_key = None
        current_paths: List[str] = []
        for row in cursor:
            key = (int(row["size"]), row["full_hash"])
            if current_key is not None and key != current_key:
                if len(current_paths) >= min_count:
                    groups.append((current_key[0], current_key[1], current_paths))
                current_paths = []
            current_key = key
            current_paths.append(row["path"])
        if current_key is not None and len(current_paths) >= min_count:
            groups.append((current_key[0], current_key[1], current_paths))
        return groups

    # -- 写 ------------------------------------------------------------- #
    def save_many(self, records: Iterable[Dict[str, Any]]) -> int:
        """
        批量写入/更新记录（单事务，原子）。

        每条记录需含 ``path`` / ``size`` / ``mtime_ns``，可选 ``fuzzy_hash`` /
        ``full_hash`` / ``algorithm``。后写入的记录覆盖先写入的同一路径。

        模糊/全量哈希用 ``COALESCE`` 合并：新值为 None 时保留旧值，
        避免"这次读取失败"把之前算好的哈希擦掉。
        """
        connection = self._conn
        if connection is None:
            return 0

        now = time.time()
        rows = []
        for record in records:
            path = record.get("path")
            if not path:
                continue
            rows.append((
                str(path),
                int(record.get("size") or 0),
                int(record.get("mtime_ns") or 0),
                record.get("fuzzy_hash"),
                record.get("full_hash"),
                str(record.get("algorithm") or HASH_ALGORITHM),
                now,
            ))
        if not rows:
            return 0

        with connection:
            connection.executemany(
                "INSERT INTO fingerprints"
                " (path, size, mtime_ns, fuzzy_hash, full_hash, algorithm, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT(path) DO UPDATE SET"
                "   size = excluded.size,"
                "   mtime_ns = excluded.mtime_ns,"
                "   fuzzy_hash = COALESCE(excluded.fuzzy_hash, fingerprints.fuzzy_hash),"
                "   full_hash = COALESCE(excluded.full_hash, fingerprints.full_hash),"
                "   algorithm = excluded.algorithm,"
                "   updated_at = excluded.updated_at",
                rows,
            )
        return len(rows)

    def delete_many(self, paths: Iterable[str]) -> int:
        """删除若干路径的记录（用于"文件已被删掉"后的清理）。"""
        connection = self._conn
        if connection is None:
            return 0
        path_list = [str(path) for path in paths]
        if not path_list:
            return 0
        removed = 0
        with connection:
            for start in range(0, len(path_list), 500):
                chunk = path_list[start:start + 500]
                placeholders = ",".join("?" * len(chunk))
                cursor = connection.execute(
                    f"DELETE FROM fingerprints WHERE path IN ({placeholders})", chunk
                )
                removed += cursor.rowcount or 0
        return removed

    def update_path(self, old_path: str, new_path: str,
                    mtime_ns: Optional[int] = None) -> bool:
        """
        文件被移动后同步指纹库（避免下次重复计算同一个文件）。

        参数:
            old_path: 旧路径
            new_path: 新路径
            mtime_ns: 新的修改时间（``move_file_safely`` 保留 mtime，通常不用传）

        返回:
            是否更新了记录
        """
        connection = self._conn
        if connection is None:
            return False
        with connection:
            if mtime_ns is None:
                cursor = connection.execute(
                    "UPDATE OR REPLACE fingerprints SET path = ? WHERE path = ?",
                    (str(new_path), str(old_path)),
                )
            else:
                cursor = connection.execute(
                    "UPDATE OR REPLACE fingerprints SET path = ?, mtime_ns = ? WHERE path = ?",
                    (str(new_path), int(mtime_ns), str(old_path)),
                )
        return bool(cursor.rowcount)


# --------------------------------------------------------------------------- #
# 报告数据结构
# --------------------------------------------------------------------------- #
def _format_bytes(value: Any) -> str:
    """人类可读的字节数（``1536`` → ``1.50 KB``）。"""
    try:
        size = float(value)
    except (TypeError, ValueError):
        return str(value)
    units = ("B", "KB", "MB", "GB", "TB", "PB")
    index = 0
    while abs(size) >= 1024.0 and index < len(units) - 1:
        size /= 1024.0
        index += 1
    if index == 0:
        return f"{int(size)} {units[index]}"
    return f"{size:.2f} {units[index]}"


def _sort_files_by_rule(paths: Sequence[str], rule: str,
                        mtime_lookup: Dict[str, int]) -> List[str]:
    """
    按保留规则排序，**第 0 个是保留项**。

    * ``shortest_path``（默认）：路径最短优先（通常是最"靠上层"的那份），
      长度相同再取 mtime 最早、最后按路径字典序 —— 保证结果稳定可复现；
    * ``oldest``：修改时间最早优先；
    * ``newest``：修改时间最新优先；
    * ``first``：按路径字典序（确定性，便于脚本复现）。
    """
    items = [
        (str(path), len(str(path)), int(mtime_lookup.get(path) or 0))
        for path in paths
    ]
    if rule == "oldest":
        items.sort(key=lambda item: (item[2], item[1], item[0]))
    elif rule == "newest":
        items.sort(key=lambda item: (-item[2], item[1], item[0]))
    elif rule == "first":
        items.sort(key=lambda item: item[0])
    else:  # shortest_path
        items.sort(key=lambda item: (item[1], item[2], item[0]))
    return [item[0] for item in items]


@dataclass
class DuplicateGroup:
    """
    一组重复文件。

    ``files[0]`` 是默认保留项（按 ``shortest_path`` 规则排好），
    ``files[1:]`` 是候选待处理项。``hash`` 是**全量哈希**，不是模糊哈希。
    """

    hash: str = ""
    size: int = 0
    files: List[str] = field(default_factory=list)

    @property
    def wasted_bytes(self) -> int:
        """这一组里除了保留项之外占用的字节数（= size × (数量 - 1)）。"""
        return max(0, int(self.size) * (len(self.files) - 1))

    @property
    def keep_file(self) -> str:
        """默认保留的文件（组内第一个）；组为空时返回空串。"""
        return self.files[0] if self.files else ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "hash": self.hash,
            "size": int(self.size),
            "files": list(self.files),
            "wasted_bytes": self.wasted_bytes,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "DuplicateGroup":
        return cls(
            hash=str(data.get("hash") or ""),
            size=int(data.get("size") or 0),
            files=[str(path) for path in (data.get("files") or []) if path],
        )


@dataclass
class DuplicateReport:
    """
    去重报告。

    字段:
        source_dir: 扫描的根目录
        groups: :class:`DuplicateGroup` 列表（按浪费空间降序）
        stats: 三级流水线的各级统计（见 :func:`find_duplicates` 的说明）
        fingerprint_db: 本次使用的指纹库路径
        generated_at: 生成时间（人类可读字符串）

    属性:
        total_groups / total_duplicate_files / total_wasted_bytes
    """

    source_dir: str = ""
    groups: List[DuplicateGroup] = field(default_factory=list)
    stats: Dict[str, Any] = field(default_factory=dict)
    fingerprint_db: str = ""
    generated_at: str = ""

    def __post_init__(self) -> None:
        if not self.generated_at:
            self.generated_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    @property
    def total_groups(self) -> int:
        """重复组数。"""
        return len(self.groups)

    @property
    def total_duplicate_files(self) -> int:
        """涉及重复的文件总数（含每组保留的那一个）。"""
        return sum(len(group.files) for group in self.groups)

    @property
    def total_wasted_bytes(self) -> int:
        """可释放的总字节数（每组 size × (数量 - 1) 之和）。"""
        return sum(group.wasted_bytes for group in self.groups)

    @property
    def removable_files(self) -> List[str]:
        """所有"可以被处理掉"的文件（每组除保留项之外的全部）。"""
        removable: List[str] = []
        for group in self.groups:
            removable.extend(group.files[1:])
        return removable

    def to_dict(self) -> Dict[str, Any]:
        """可 JSON 序列化的字典。"""
        return {
            "source_dir": self.source_dir,
            "generated_at": self.generated_at,
            "fingerprint_db": self.fingerprint_db,
            "total_groups": self.total_groups,
            "total_duplicate_files": self.total_duplicate_files,
            "total_wasted_bytes": self.total_wasted_bytes,
            "stats": dict(self.stats),
            "groups": [group.to_dict() for group in self.groups],
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "DuplicateReport":
        """从 :meth:`to_dict` 的结果（或任何同形状的 dict）还原。"""
        if not isinstance(data, dict):
            raise TypeError("DuplicateReport.from_dict 需要一个 dict")
        groups_data = data.get("groups") or []
        groups = [
            DuplicateGroup.from_dict(item) if isinstance(item, dict) else item
            for item in groups_data
            if isinstance(item, (dict, DuplicateGroup))
        ]
        stats = data.get("stats")
        return cls(
            source_dir=str(data.get("source_dir") or ""),
            groups=[group for group in groups if isinstance(group, DuplicateGroup)],
            stats=dict(stats) if isinstance(stats, dict) else {},
            fingerprint_db=str(data.get("fingerprint_db") or ""),
            generated_at=str(data.get("generated_at") or ""),
        )

    def to_text(self, max_groups: int = 20) -> str:
        """
        生成中英双语的可读报告（风格与 ``file_ops.generate_report`` 一致）。

        参数:
            max_groups: 最多列出多少组明细（其余只统计，避免报告过长）
        """
        stats = self.stats or {}
        lines = [
            "=" * 60,
            "重复文件报告 / Duplicate File Report",
            "=" * 60,
            f"扫描目录 / Source Directory: {self.source_dir or '-'}",
            f"哈希算法 / Hash Algorithm: {stats.get('hash_algorithm', HASH_ALGORITHM)}",
            f"指纹库 / Fingerprint Database: {self.fingerprint_db or '-'}",
            f"生成时间 / Generated At: {self.generated_at}",
            "-" * 60,
            f"扫描文件数 / Scanned Files: {stats.get('scanned_files', 0)}",
            f"重复组数 / Duplicate Groups: {self.total_groups}",
            f"重复文件数 / Duplicate Files: {self.total_duplicate_files}",
            f"可释放空间 / Wasted Space: {_format_bytes(self.total_wasted_bytes)}"
            f" ({self.total_wasted_bytes} 字节 / bytes)",
            "-" * 60,
            "三级流水线 / Three-tier Pipeline:",
            f"  第1级排除（大小唯一）/ tier 1 excluded (unique size): "
            f"{stats.get('tier1_excluded', 0)}",
            f"  第2级排除（模糊唯一）/ tier 2 excluded (unique fuzzy hash): "
            f"{stats.get('tier2_excluded', 0)}",
            f"  第3级全量哈希 / tier 3 full hashed: {stats.get('tier3_hashed', 0)}",
            f"  缓存命中 / cache hits: {stats.get('cache_hits', 0)}"
            f" (模糊 / fuzzy only: {stats.get('fuzzy_cache_hits', 0)})",
            f"  哈希失败 / hash errors: {stats.get('hash_errors', 0)}",
            f"  耗时 / Elapsed: {float(stats.get('elapsed_seconds', 0.0)):.3f}s",
            "-" * 60,
        ]

        if not self.groups:
            lines.append("✅ 未发现重复文件 / No duplicate files found")
        else:
            lines.append("分组详情 / Duplicate Groups:")
            shown = 0
            for index, group in enumerate(self.groups, 1):
                if max_groups > 0 and shown >= max_groups:
                    remaining = len(self.groups) - shown
                    lines.append(f"... 还有 {remaining} 组未显示 / and {remaining} more groups")
                    break
                shown += 1
                lines.append("")
                lines.append(
                    f"[{index}] 大小 / Size: {_format_bytes(group.size)}"
                    f" ({group.size} 字节 / bytes)"
                    f" | 浪费 / Wasted: {_format_bytes(group.wasted_bytes)}"
                )
                lines.append(f"    哈希 / Hash: {group.hash}")
                lines.append(f"    保留 / Keep: {group.keep_file}")
                for path in group.files[1:6]:
                    lines.append(f"    重复 / Dup : {path}")
                if len(group.files) > 6:
                    lines.append(
                        f"    ... 还有 {len(group.files) - 6} 个 / and "
                        f"{len(group.files) - 6} more files"
                    )

        lines.append("=" * 60)
        return "\n".join(lines)


# --------------------------------------------------------------------------- #
# 查找重复
# --------------------------------------------------------------------------- #
def find_duplicates(
    source_dir: str,
    extensions: Optional[Iterable[str]] = None,
    exclude_names: Iterable[str] = (),
    progress_callback: Optional[ProgressCallback] = None,
    use_cache: bool = True,
    db_path: Optional[str] = None,
    hash_algorithm: str = HASH_ALGORITHM,
    sample_head_bytes: int = SAMPLE_HEAD_BYTES,
    sample_tail_bytes: int = SAMPLE_TAIL_BYTES,
    exclude_dirs: Optional[Iterable[str]] = None,
    follow_symlinks: bool = False,
) -> DuplicateReport:
    """
    扫描 ``source_dir`` 并找出重复文件（三级流水线）。

    参数:
        source_dir: 要扫描的根目录（递归）
        extensions: 只扫描这些扩展名（``["jpg", ".png"]``），None 表示全部
        exclude_names: 额外要跳过的文件名（本程序自己的数据文件永远跳过）
        progress_callback: 进度回调 ``callback(current, total, message)``，可为 None；
            回调抛出的任何异常都会被吞掉并记日志
        use_cache: 是否读写 SQLite 指纹库（False = 纯计算，不落盘）
        db_path: 指纹库路径，默认 ``<app_dir>/dedup_fingerprints.db``
        hash_algorithm: 全量哈希算法（默认 SHA-256）
        sample_head_bytes / sample_tail_bytes: 第 2 级的头/尾采样字节数
        exclude_dirs: 额外排除的目录（绝对路径或相对 ``source_dir``）
        follow_symlinks: 是否跟随符号链接（默认 False，避免目录环）

    返回:
        :class:`DuplicateReport`，其中 ``stats`` 至少包含::

            scanned_files      扫描到的文件数
            size_groups        按大小分组后的组数
            tier1_excluded     第1级排除的文件数（大小唯一）
            tier1_candidates   进入第2级（同大小）的文件数
            tier2_excluded     第2级排除的文件数（模糊哈希唯一）
            tier2_candidates   进入第3级的文件数（模糊哈希相同）
            tier3_hashed       第3级实际计算全量哈希的文件数
            cache_hits         完全命中缓存（size+mtime 未变且已知全量哈希）的文件数
            fuzzy_cache_hits   只命中模糊哈希（省第2级 IO）的文件数
            hash_errors        哈希读取失败的文件数
            elapsed_seconds    耗时
            hash_algorithm / db_path / use_cache / cache_available

    重复判定:
        **严格等于 ``same size AND same full_hash``**。模糊哈希只用于筛选候选。

    异常:
        目录不存在时抛 :class:`FileNotFoundError`（调用方负责提示用户）。
    """
    started = time.perf_counter()
    root = os.path.abspath(os.fspath(source_dir))
    if not os.path.isdir(root):
        raise FileNotFoundError(
            f"源目录不存在或不是目录 / Source directory not found: {root}"
        )

    fingerprint_db = os.path.abspath(str(db_path or default_fingerprint_db_path()))
    excluded_names = {str(name) for name in (exclude_names or ())}
    excluded_names.add(os.path.basename(fingerprint_db))

    stats: Dict[str, Any] = {
        "scanned_files": 0,
        "size_groups": 0,
        "tier1_excluded": 0,
        "tier1_candidates": 0,
        "tier2_excluded": 0,
        "tier2_candidates": 0,
        "tier3_hashed": 0,
        "cache_hits": 0,
        "fuzzy_cache_hits": 0,
        "hash_errors": 0,
        "hash_algorithm": hash_algorithm,
        "db_path": fingerprint_db,
        "use_cache": bool(use_cache),
        "cache_available": False,
        "elapsed_seconds": 0.0,
    }

    # ---------------- 扫描 ---------------- #
    _emit_progress(progress_callback, 0, 0, "正在扫描文件 / Scanning files...")
    entries = scan_files(
        root,
        extensions=extensions,
        exclude_names=excluded_names,
        exclude_dirs=exclude_dirs,
        follow_symlinks=follow_symlinks,
    )
    stats["scanned_files"] = len(entries)

    # ---------------- 第 1 级：按大小分组 ---------------- #
    by_size: Dict[int, List[FileEntry]] = defaultdict(list)
    for entry in entries:
        by_size[entry.size].append(entry)

    candidates: List[FileEntry] = []
    tier1_excluded = 0
    for items in by_size.values():
        if len(items) > 1:
            candidates.extend(items)
        else:
            tier1_excluded += len(items)

    stats["size_groups"] = len(by_size)
    stats["tier1_excluded"] = tier1_excluded
    stats["tier1_candidates"] = len(candidates)

    store: Optional[FingerprintStore] = None
    try:
        # ---------------- 看缓存 ---------------- #
        cached_rows: Dict[str, Dict[str, Any]] = {}
        if use_cache and candidates:
            try:
                store = FingerprintStore(fingerprint_db)
                stats["cache_available"] = True
            except (sqlite3.Error, OSError, ValueError) as exc:
                logger.warning(
                    "打开指纹库失败，本次不使用缓存 / cannot open fingerprint DB: %s", exc
                )
                store = None
            if store is not None:
                try:
                    cached_rows = store.get_many([entry.path for entry in candidates])
                except sqlite3.Error as exc:
                    logger.warning("读取指纹库失败（忽略）/ cannot read fingerprint DB: %s", exc)
                    cached_rows = {}

        known_fuzzy: Dict[str, str] = {}
        known_full: Dict[str, str] = {}
        records: List[Dict[str, Any]] = []
        cache_hits = 0
        fuzzy_cache_hits = 0

        for entry in candidates:
            row = cached_rows.get(entry.path)
            if not row:
                continue
            # 增量条件：size + mtime_ns 完全一致，且算法一致，才敢复用哈希。
            # 注意必须显式判 None：空文件 size == 0，用 `or` 兜底会把 0 当成"缺失"，
            # 导致每次运行都重算空文件的哈希（曾经真的踩到过）。
            row_size = row.get("size")
            row_mtime = row.get("mtime_ns")
            if row_size is None or int(row_size) != entry.size:
                continue
            if row_mtime is None or int(row_mtime) != entry.mtime_ns:
                continue
            if str(row.get("algorithm") or "") != hash_algorithm:
                continue
            fuzzy_hash = row.get("fuzzy_hash")
            full_hash = row.get("full_hash")
            if fuzzy_hash:
                known_fuzzy[entry.path] = fuzzy_hash
            if fuzzy_hash and full_hash:
                known_full[entry.path] = full_hash
                cache_hits += 1
            elif fuzzy_hash:
                fuzzy_cache_hits += 1

        stats["cache_hits"] = cache_hits
        stats["fuzzy_cache_hits"] = fuzzy_cache_hits

        # ---------------- 第 2 级：模糊哈希 ---------------- #
        fuzzy_targets = [entry for entry in candidates if entry.path not in known_fuzzy]
        total_fuzzy = len(fuzzy_targets)
        for index, entry in enumerate(fuzzy_targets, 1):
            _emit_progress(
                progress_callback, index, total_fuzzy,
                f"第2级 模糊哈希 / Tier 2 fuzzy hash: {index}/{total_fuzzy}",
            )
            digest = compute_fuzzy_hash(
                entry.path, entry.size, sample_head_bytes, sample_tail_bytes
            )
            if digest is None:
                stats["hash_errors"] += 1
                continue
            known_fuzzy[entry.path] = digest
            records.append({
                "path": entry.path,
                "size": entry.size,
                "mtime_ns": entry.mtime_ns,
                "fuzzy_hash": digest,
                "full_hash": None,
                "algorithm": hash_algorithm,
            })

        fuzzy_groups: Dict[tuple, List[FileEntry]] = defaultdict(list)
        for entry in candidates:
            digest = known_fuzzy.get(entry.path)
            if digest is None:
                continue  # 读不到的文件不参与重复判定（宁可漏报，不可错报）
            fuzzy_groups[(entry.size, digest)].append(entry)

        tier2_excluded = 0
        tier2_candidates = 0
        tier3_targets: List[FileEntry] = []
        for items in fuzzy_groups.values():
            if len(items) < 2:
                tier2_excluded += len(items)
                continue
            tier2_candidates += len(items)
            for entry in items:
                if entry.path not in known_full:
                    tier3_targets.append(entry)

        stats["tier2_excluded"] = tier2_excluded
        stats["tier2_candidates"] = tier2_candidates

        # ---------------- 第 3 级：全量哈希 ---------------- #
        total_full = len(tier3_targets)
        tier3_hashed = 0
        for index, entry in enumerate(tier3_targets, 1):
            _emit_progress(
                progress_callback, index, total_full,
                f"第3级 全量哈希 / Tier 3 full hash: {index}/{total_full}",
            )
            digest = compute_full_hash(entry.path, hash_algorithm)
            if digest is None:
                stats["hash_errors"] += 1
                continue
            known_full[entry.path] = digest
            tier3_hashed += 1
            records.append({
                "path": entry.path,
                "size": entry.size,
                "mtime_ns": entry.mtime_ns,
                "fuzzy_hash": known_fuzzy.get(entry.path),
                "full_hash": digest,
                "algorithm": hash_algorithm,
            })

        stats["tier3_hashed"] = tier3_hashed

        # ---------------- 按全量哈希确认重复 ---------------- #
        mtime_lookup = {entry.path: entry.mtime_ns for entry in candidates}
        content_groups: Dict[tuple, List[FileEntry]] = defaultdict(list)
        for entry in candidates:
            digest = known_full.get(entry.path)
            if not digest:
                continue
            content_groups[(entry.size, digest)].append(entry)

        groups: List[DuplicateGroup] = []
        for (size, digest), items in content_groups.items():
            if len(items) < 2:
                continue
            ordered = _sort_files_by_rule(
                [item.path for item in items], "shortest_path", mtime_lookup
            )
            groups.append(DuplicateGroup(hash=digest, size=size, files=ordered))
        groups.sort(key=lambda group: (-group.wasted_bytes, -group.size, group.hash))

        # ---------------- 落盘（指纹库） ---------------- #
        if store is not None and records:
            try:
                store.save_many(records)
            except sqlite3.Error as exc:
                logger.warning("写入指纹库失败（忽略）/ cannot write fingerprint DB: %s", exc)

        stats["elapsed_seconds"] = round(time.perf_counter() - started, 3)

        report = DuplicateReport(
            source_dir=root,
            groups=groups,
            stats=stats,
            fingerprint_db=fingerprint_db,
        )
        _emit_progress(
            progress_callback, len(entries), len(entries),
            "完成 / Done: "
            f"{report.total_groups} 组 / groups, "
            f"{report.total_duplicate_files} 个文件 / files",
        )
        logger.info(
            "去重扫描完成 / dedup scan finished: 目录=%s 文件=%d 组=%d 浪费=%s"
            " (第1级排除 %d / 第2级排除 %d / 第3级哈希 %d / 缓存命中 %d)",
            root, len(entries), report.total_groups,
            _format_bytes(report.total_wasted_bytes),
            tier1_excluded, tier2_excluded, tier3_hashed, cache_hits,
        )
        return report
    finally:
        if store is not None:
            try:
                store.close()
            except sqlite3.Error:  # pragma: no cover - 关闭失败无处可报
                pass


# --------------------------------------------------------------------------- #
# 处理重复
# --------------------------------------------------------------------------- #
def _normalize_action(action: Any) -> str:
    """
    把 ``action`` 归一化成 ``"move"`` / ``"delete"``。

    复用 :func:`operations.normalize_operation`，因此 ``"move"`` / ``"移动"`` /
    ``"剪切"`` / ``"cut"`` 都识别为移动；删除额外支持 ``"delete"`` / ``"删除"`` 等。
    """
    text = str(action or "").strip()
    if not text:
        raise ValueError("action 不能为空，必须是 'move' 或 'delete' / action is required")
    if normalize_operation(text, "") == "move":
        return "move"
    if text.lower() in _DELETE_ALIASES:
        return "delete"
    raise ValueError(
        f"不支持的 action: {action!r}（只支持 'move' 或 'delete'）"
        f" / unsupported action: {action!r}"
    )


def resolve_duplicates(
    report: Any,
    action: str = "move",
    target_dir: Optional[str] = None,
    dry_run: bool = True,
    keep: str = "shortest_path",
    progress_callback: Optional[ProgressCallback] = None,
    sync_fingerprint_db: bool = True,
) -> Dict[str, Any]:
    """
    按报告处理重复文件：每组保留一个，其余 ``move`` 到 ``target_dir`` 或 ``delete``。

    保留规则（``keep`` 参数，决定每一组里谁留下）
    --------------------------------------------
    * ``shortest_path``（**默认**）：保留**路径最短**的那份 —— 通常是最"靠上层"、
      最容易被其它目录引用的副本；路径长度相同时保留**修改时间最早**（最旧），
      再相同则按路径字典序（保证多次运行结果稳定可复现）。
    * ``oldest``：保留修改时间最早的；
    * ``newest``：保留修改时间最新的；
    * ``first``：按路径字典序保留第一个（适合脚本化、可复现的场景）。

    安全语义
    --------
    * **绝不删除/移动每组第一个文件**（即保留项），即使调用方传进来的 ``files``
      顺序被改过 —— 本函数会按 ``keep`` 规则重新排序后自己取第一项；
    * 跳过本程序自己的数据文件（:data:`PROTECTED_FILENAMES`）；
    * 跳过已不存在的文件，以及**大小与报告不一致**的文件（报告可能是几分钟前
      生成的，文件被改写过时宁可跳过也不误删）；
    * ``dry_run=True``（默认）只返回计划，**不碰任何文件**；
    * ``delete`` 的二次确认由调用方负责；本函数只做实际删除并返回明细；
    * ``move`` 复用 :func:`file_ops.move_file_safely`（原子替换，不预先删除目标）；
      目标重名时自动改用 ``platform_utils.unique_path`` 生成 ``name (1).ext``。

    参数:
        report: :class:`DuplicateReport` 或它的 :meth:`DuplicateReport.to_dict` 结果
        action: ``"move"`` 或 ``"delete"``（也接受 ``"移动"`` / ``"删除"`` 等别名）
        target_dir: ``action="move"`` 时的目标目录（不存在会自动创建）
        dry_run: 是否只预览（默认 True，必须显式传 False 才真的动文件）
        keep: 保留规则，见上
        progress_callback: 进度回调 ``callback(current, total, message)``
        sync_fingerprint_db: 是否把删除/移动的结果同步进指纹库（失败只记日志）

    返回:
        可 JSON 序列化的明细字典::

            {
              "success": bool,          # 整体是否执行成功（有失败项时为 False）
              "action": "move"|"delete",
              "dry_run": bool,
              "keep_rule": str,
              "target_dir": str,
              "group_count": int,
              "planned": int,           # dry_run 下"将要处理"的数量
              "moved": int,             # 实际移动成功数
              "deleted": int,           # 实际删除成功数
              "skipped": int,
              "failed": int,
              "moved_bytes": int,
              "deleted_bytes": int,
              "planned_bytes": int,
              "details": [ {group_hash, size, kept, source, target, status, message} ],
              "summary_text": str,
            }

    异常:
        ``action`` 非法、``move`` 缺少 ``target_dir``、``keep`` 非法时抛 ``ValueError``；
        ``report`` 类型不对抛 ``TypeError``。
    """
    if isinstance(report, dict):
        report_obj = DuplicateReport.from_dict(report)
    elif isinstance(report, DuplicateReport):
        report_obj = report
    else:
        raise TypeError("report 必须是 DuplicateReport 或它的 to_dict() 结果")

    action_name = _normalize_action(action)
    if keep not in KEEP_RULES:
        raise ValueError(
            f"不支持的保留规则: {keep!r}（可选: {', '.join(KEEP_RULES)}）"
            f" / unsupported keep rule: {keep!r}"
        )

    target_root = os.path.abspath(os.fspath(target_dir)) if target_dir else ""
    if action_name == "move":
        if not target_root:
            raise ValueError("action='move' 时必须提供 target_dir / target_dir is required")
        if not dry_run:
            try:
                safe_io.ensure_dir(target_root)
            except OSError as exc:
                raise ValueError(
                    f"无法创建目标目录 / cannot create target directory {target_root}: {exc}"
                ) from exc

    protected_names = {name.lower() for name in PROTECTED_FILENAMES}
    if report_obj.fingerprint_db:
        protected_names.add(os.path.basename(report_obj.fingerprint_db).lower())

    details: List[Dict[str, Any]] = []
    planned = moved = deleted = skipped = failed = 0
    moved_bytes = deleted_bytes = planned_bytes = 0
    moved_pairs: List[tuple] = []
    deleted_paths: List[str] = []

    total_work = sum(max(0, len(group.files) - 1) for group in report_obj.groups)
    done = 0

    def _record(status: str, group: DuplicateGroup, kept: str, source: str,
                target: str = "", message: str = "") -> None:
        if len(details) < MAX_DETAILS:
            details.append({
                "group_hash": group.hash,
                "size": int(group.size),
                "kept": kept,
                "source": source,
                "target": target,
                "status": status,
                "message": message,
            })
        elif len(details) == MAX_DETAILS:
            details.append({
                "status": "truncated",
                "message": f"明细超过 {MAX_DETAILS} 条，后续已省略 / details truncated",
            })

    for group in report_obj.groups:
        # 去重 + 去掉空值，防止报告里同一个路径出现两次
        unique_paths: List[str] = []
        seen_paths = set()
        for path in group.files or []:
            text = str(path or "")
            key = os.path.normcase(text)
            if not text or key in seen_paths:
                continue
            seen_paths.add(key)
            unique_paths.append(text)

        if len(unique_paths) < 2:
            skipped += 1
            _record("skipped", group, unique_paths[0] if unique_paths else "",
                    "", message="组内文件不足 2 个 / fewer than 2 files in group")
            continue

        # 重新按规则排序，绝不信任传入顺序
        mtime_lookup: Dict[str, int] = {}
        for path in unique_paths:
            try:
                mtime_lookup[path] = int(os.stat(path).st_mtime_ns)
            except OSError:
                mtime_lookup[path] = 0
        ordered = _sort_files_by_rule(unique_paths, keep, mtime_lookup)
        keeper = ordered[0]

        for path in ordered[1:]:
            done += 1
            _emit_progress(
                progress_callback, done, total_work,
                f"处理重复文件 / Resolving duplicates: {done}/{total_work}",
            )

            if os.path.normcase(path) == os.path.normcase(keeper):
                # 双保险：保留项永远不处理
                skipped += 1
                _record("skipped", group, keeper, path, message="保留项不处理 / keeper")
                continue

            name = os.path.basename(path)
            if name.lower() in protected_names:
                skipped += 1
                _record("skipped", group, keeper, path,
                        message="受保护的记录文件 / protected program file")
                continue

            if not os.path.isfile(path):
                skipped += 1
                _record("skipped", group, keeper, path,
                        message="文件不存在 / file no longer exists")
                continue

            try:
                current_size = os.path.getsize(path)
            except OSError as exc:
                skipped += 1
                _record("skipped", group, keeper, path,
                        message=f"无法读取文件大小 / cannot stat: {exc}")
                continue
            if current_size != int(group.size):
                skipped += 1
                _record("skipped", group, keeper, path,
                        message="文件大小与报告不一致（可能已被修改）"
                                " / size changed since reporting")
                continue

            if action_name == "move":
                target = os.path.join(target_root, name)
                if os.path.normcase(os.path.dirname(path)) == os.path.normcase(target_root):
                    skipped += 1
                    _record("skipped", group, keeper, path,
                            message="源文件已在目标目录 / already inside target directory")
                    continue
                if os.path.exists(target):
                    try:
                        target = str(platform_utils.unique_path(target))
                    except (OSError, FileExistsError) as exc:
                        failed += 1
                        _record("failed", group, keeper, path,
                                message=f"无法生成可用的目标文件名 / cannot pick target: {exc}")
                        continue

                if dry_run:
                    planned += 1
                    planned_bytes += int(group.size)
                    _record("planned", group, keeper, path, target,
                            message="预览：将移动 / dry-run: would move")
                    continue

                try:
                    move_file_safely(path, target)
                except Exception as exc:  # noqa: BLE001 - 单文件失败不中断整批
                    failed += 1
                    logger.error("移动重复文件失败 / move failed %s -> %s: %s", path, target, exc)
                    _record("failed", group, keeper, path, target, message=str(exc))
                    continue
                moved += 1
                moved_bytes += int(group.size)
                moved_pairs.append((path, target))
                _record("moved", group, keeper, path, target,
                        message="已移动 / moved")
            else:  # delete
                if dry_run:
                    planned += 1
                    planned_bytes += int(group.size)
                    _record("planned", group, keeper, path, "",
                            message="预览：将删除 / dry-run: would delete")
                    continue

                try:
                    os.remove(path)
                except OSError as exc:
                    failed += 1
                    logger.error("删除重复文件失败 / delete failed %s: %s", path, exc)
                    _record("failed", group, keeper, path, message=str(exc))
                    continue
                deleted += 1
                deleted_bytes += int(group.size)
                deleted_paths.append(path)
                _record("deleted", group, keeper, path, "",
                        message="已删除 / deleted")

    # 同步指纹库：删掉的记录移除，移动过的路径改名（失败只记日志，不影响结果）
    if not dry_run and sync_fingerprint_db and report_obj.fingerprint_db:
        if os.path.exists(report_obj.fingerprint_db) and (deleted_paths or moved_pairs):
            try:
                with FingerprintStore(report_obj.fingerprint_db) as store:
                    if deleted_paths:
                        store.delete_many(deleted_paths)
                    for old_path, new_path in moved_pairs:
                        store.update_path(old_path, new_path)
            except (sqlite3.Error, OSError) as exc:
                logger.warning(
                    "同步指纹库失败（忽略）/ cannot sync fingerprint DB: %s", exc
                )

    handled = moved + deleted
    summary_lines = [
        "=" * 60,
        f"重复文件处理结果 / Duplicate Resolve Result ({action_name})",
        "=" * 60,
        f"预览模式 / Dry run: {'是 / yes' if dry_run else '否 / no'}",
        f"保留规则 / Keep Rule: {keep}",
        f"目标目录 / Target Directory: {target_root or '-'}",
        "-" * 60,
        f"重复组数 / Groups: {report_obj.total_groups}",
        f"计划处理 / Planned: {planned}",
        f"已移动 / Moved: {moved} ({_format_bytes(moved_bytes)})",
        f"已删除 / Deleted: {deleted} ({_format_bytes(deleted_bytes)})",
        f"跳过 / Skipped: {skipped}",
        f"失败 / Failed: {failed}",
    ]
    if dry_run:
        summary_lines.append(
            f"预览可释放空间 / Space that could be freed: {_format_bytes(planned_bytes)}"
        )
    summary_lines.append("=" * 60)

    return {
        "success": failed == 0,
        "action": action_name,
        "dry_run": bool(dry_run),
        "keep_rule": keep,
        "target_dir": target_root,
        "group_count": report_obj.total_groups,
        "planned": planned,
        "moved": moved,
        "deleted": deleted,
        "skipped": skipped,
        "failed": failed,
        "moved_bytes": moved_bytes,
        "deleted_bytes": deleted_bytes,
        "planned_bytes": planned_bytes,
        "handled": handled,
        "details": details,
        "summary_text": "\n".join(summary_lines),
    }
