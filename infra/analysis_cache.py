"""
分析结果缓存（SQLite）
======================

解决的问题
----------
同一批照片被反复分析时（改完规则重跑、失败文件处理后重跑、定期整理），
每次都把 EXIF/视频元数据重新读一遍。1 万张照片的第二轮分析完全是浪费时间。

缓存的键是 ``(路径, 文件大小, 修改时间纳秒)`` 三元组 —— 任何一个变了就重新分析；
另外还绑定一个**配置指纹**（提取器组合/权重/max_years_past/文件名规则摘要），
用户改了规则或权重后，旧缓存自动失效，不会出现"规则改了但结果没变"的诡异现象。

为什么用 SQLite 而不是 JSON
--------------------------
* 十万级文件时 JSON 需要整体读入内存并整体重写，每次分析都要秒级 IO；
* SQLite 支持按键索引查询、增量写入、崩溃安全；
* 参考 ``A_DO_EASY/去重2.py`` 的增量思路，但把存储层换成了更合适的 SQLite。

并发说明
--------
SQLite 连接**不能跨线程共享**。本模块的 ``AnalysisCache`` 要求"在哪个线程用就在哪个
线程创建"：``MediaOrganizer.process_files`` / ``BusinessService`` 都在后台工作线程里
创建它，不做跨线程传递。多进程分析时只由**父进程**读写缓存，工作进程只算不写。
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sqlite3

from infra import platform_utils
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

DEFAULT_DB_NAME = platform_utils.DATA_DB_NAME  # 与去重指纹共用 data.db
#: 单次提交的行数（太少会拖慢，太多会加大崩溃时的丢失窗口）
COMMIT_BATCH = 200
#: 缓存条目上限，超出时按最久未更新清理（避免无限增长）
MAX_ROWS = 500_000


def compute_config_signature(config_manager) -> str:
    """
    计算"提取配置指纹"。

    包含：启用的提取器及其权重、文件名规则（名称+正则+映射）、
    日期范围参数。任何一项变化都会让旧缓存失效。

    ``config_manager`` 可以是 :class:`config.ConfigManager`，也可以传 ``None``
    （此时返回固定指纹，表示只按文件属性判断）。
    """
    if config_manager is None:
        return "no-config"

    payload = {"extractors": [], "patterns": [], "range": {}}
    try:
        extractors = config_manager.get_extractors_config()
    except Exception:  # noqa: BLE001
        extractors = []

    for extractor in sorted(extractors, key=lambda item: str(item.get("name"))):
        if not extractor.get("enabled", True):
            continue
        # 只记"谁参与识别"。权重已废弃（判定改由时间点聚类完成），
        # 把它放进签名会导致调权重时无谓地失效整份缓存。
        payload["extractors"].append({
            "name": extractor.get("name"),
        })

    try:
        patterns = config_manager.get_patterns()
    except Exception:  # noqa: BLE001
        patterns = []
    for pattern in patterns:
        payload["patterns"].append({
            "name": pattern.get("name"),
            "pattern": pattern.get("pattern"),
            "group_mapping": pattern.get("group_mapping"),
            "ignored_groups": pattern.get("ignored_groups"),
            "enabled": pattern.get("enabled", True),
        })

    for key in ("max_years_past", "future_date_buffer_days", "max_year_limit",
                "use_modtime_as_fallback"):
        try:
            payload["range"][key] = config_manager.get("General", key, None)
        except Exception:  # noqa: BLE001
            payload["range"][key] = None

    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


class AnalysisCache:
    """文件级日期提取结果缓存。"""

    def __init__(self, db_path: str | os.PathLike, signature: str, enabled: bool = True):
        self.db_path = Path(db_path)
        self.signature = signature
        self.enabled = enabled
        self._conn: Optional[sqlite3.Connection] = None
        self._pending = 0

        # 统计信息（报告里会用到）
        self.hits = 0
        self.misses = 0
        self.stored = 0
        self.error: Optional[str] = None

        if self.enabled:
            self._connect()

    # ------------------------------------------------------------------ #
    # 生命周期
    # ------------------------------------------------------------------ #
    def _connect(self) -> None:
        try:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            # check_same_thread 保持默认（True）：连接只在创建它的线程里使用
            conn = sqlite3.connect(str(self.db_path), timeout=10.0)
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS file_dates (
                    path       TEXT PRIMARY KEY,
                    size       INTEGER NOT NULL,
                    mtime_ns   INTEGER NOT NULL,
                    date_iso   TEXT NOT NULL,
                    extractor  TEXT,
                    pattern    TEXT,
                    signature  TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_file_dates_sig ON file_dates(signature)")
            conn.commit()
            self._conn = conn
            logger.debug("分析缓存已打开: %s", self.db_path)
        except Exception as exc:  # noqa: BLE001 - 缓存坏了也绝不能让分析失败
            self.enabled = False
            self.error = str(exc)
            logger.warning("分析缓存不可用，本次将不使用缓存: %s", exc)

    def close(self) -> None:
        """提交未写入的数据并关闭连接。"""
        if self._conn is None:
            return
        try:
            self._conn.commit()
        except Exception:  # noqa: BLE001
            pass
        try:
            self._conn.close()
        except Exception:  # noqa: BLE001
            pass
        self._conn = None

    def __enter__(self) -> "AnalysisCache":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()

    # ------------------------------------------------------------------ #
    # 读
    # ------------------------------------------------------------------ #
    @staticmethod
    def file_stat(path: str) -> Optional[Tuple[int, int]]:
        """返回 (size, mtime_ns)；文件不可读时返回 None。"""
        try:
            stat = os.stat(path)
        except OSError:
            return None
        return stat.st_size, stat.st_mtime_ns

    def lookup(self, path: str, size: int, mtime_ns: int) -> Optional[Tuple[datetime, str, str]]:
        """
        查询单个文件的缓存结果。

        返回:
            (日期, 提取器名, 规则名) 或 None（未命中 / 已失效）
        """
        if not self.enabled or self._conn is None:
            return None
        try:
            row = self._conn.execute(
                "SELECT date_iso, extractor, pattern FROM file_dates "
                "WHERE path=? AND size=? AND mtime_ns=? AND signature=?",
                (path, int(size), int(mtime_ns), self.signature),
            ).fetchone()
        except Exception as exc:  # noqa: BLE001
            logger.warning("读取分析缓存失败，本次禁用缓存: %s", exc)
            self.enabled = False
            return None

        if not row:
            self.misses += 1
            return None

        try:
            date_obj = datetime.fromisoformat(row[0])
        except (TypeError, ValueError):
            self.misses += 1
            return None

        self.hits += 1
        return date_obj, row[1] or "", row[2] or ""

    def split(
        self, media_files: Sequence[str]
    ) -> Tuple[Dict[str, Tuple[datetime, str, str]], List[str]]:
        """
        把文件列表拆成（缓存命中的结果, 需要重新分析的文件）。

        返回:
            ({路径: (日期, 提取器, 规则)}, [待分析路径...])
        """
        cached: Dict[str, Tuple[datetime, str, str]] = {}
        pending: List[str] = []
        if not self.enabled or self._conn is None:
            return cached, list(media_files)

        for path in media_files:
            stat = self.file_stat(path)
            if stat is None:
                pending.append(path)
                continue
            hit = self.lookup(path, stat[0], stat[1])
            if hit is None:
                pending.append(path)
            else:
                cached[path] = hit
        if cached:
            logger.info("分析缓存命中 %d/%d 个文件（配置指纹 %s）",
                        len(cached), len(media_files), self.signature)
        return cached, pending

    # ------------------------------------------------------------------ #
    # 写
    # ------------------------------------------------------------------ #
    def store(self, path: str, size: int, mtime_ns: int,
              date_obj: datetime, extractor: str, pattern: str = "") -> None:
        """写入一条缓存（批量提交，失败只记日志）。"""
        if not self.enabled or self._conn is None:
            return
        try:
            self._conn.execute(
                "INSERT OR REPLACE INTO file_dates "
                "(path, size, mtime_ns, date_iso, extractor, pattern, signature, updated_at) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (path, int(size), int(mtime_ns), date_obj.isoformat(sep=" "),
                 extractor, pattern, self.signature,
                 datetime.now().isoformat(timespec="seconds")),
            )
            self._pending += 1
            self.stored += 1
            if self._pending >= COMMIT_BATCH:
                self._conn.commit()
                self._pending = 0
        except Exception as exc:  # noqa: BLE001
            logger.warning("写入分析缓存失败（不影响本次分析）: %s", exc)
            self.enabled = False

    def store_for_path(self, path: str, date_obj: datetime, extractor: str,
                       pattern: str = "") -> None:
        """按路径自动取 size/mtime 后写入缓存。"""
        stat = self.file_stat(path)
        if stat is None:
            return
        self.store(path, stat[0], stat[1], date_obj, extractor, pattern)

    def commit(self) -> None:
        if self._conn is not None:
            try:
                self._conn.commit()
                self._pending = 0
            except Exception:  # noqa: BLE001
                pass

    # ------------------------------------------------------------------ #
    # 维护
    # ------------------------------------------------------------------ #
    def prune_missing(self, source_dir: str) -> int:
        """
        清理 ``source_dir`` 下"文件已不存在"的缓存行。

        只清理本次扫描根目录内的记录，避免多目录使用时互相删缓存。

        返回:
            删除的行数
        """
        if not self.enabled or self._conn is None:
            return 0
        prefix = os.path.normcase(os.path.abspath(source_dir))
        try:
            rows = self._conn.execute(
                "SELECT path FROM file_dates WHERE signature=?", (self.signature,)
            ).fetchall()
        except Exception:  # noqa: BLE001
            return 0

        stale = [
            (path,) for (path,) in rows
            if os.path.normcase(os.path.abspath(path)).startswith(prefix)
            and not os.path.exists(path)
        ]
        if not stale:
            return 0
        try:
            self._conn.executemany("DELETE FROM file_dates WHERE path=?", stale)
            self._conn.commit()
        except Exception as exc:  # noqa: BLE001
            logger.warning("清理分析缓存失败: %s", exc)
            return 0
        logger.info("已清理 %d 条失效的分析缓存记录", len(stale))
        return len(stale)

    def trim(self, max_rows: int = MAX_ROWS) -> int:
        """缓存行数超过上限时，删除最久未更新的记录。"""
        if not self.enabled or self._conn is None:
            return 0
        try:
            total = self._conn.execute("SELECT COUNT(*) FROM file_dates").fetchone()[0]
            if total <= max_rows:
                return 0
            self._conn.execute(
                "DELETE FROM file_dates WHERE path IN ("
                "  SELECT path FROM file_dates ORDER BY updated_at ASC LIMIT ?)",
                (total - max_rows,),
            )
            self._conn.commit()
            logger.info("分析缓存超过 %d 条，已清理最旧的 %d 条", max_rows, total - max_rows)
            return total - max_rows
        except Exception as exc:  # noqa: BLE001
            logger.warning("裁剪分析缓存失败: %s", exc)
            return 0

    def summary(self) -> Dict[str, object]:
        """返回统计信息（写进分析报告）。"""
        return {
            "enabled": self.enabled,
            "hits": self.hits,
            "misses": self.misses,
            "stored": self.stored,
            "db_path": str(self.db_path),
            "error": self.error,
        }


def open_cache(config_manager, base_dir: str | os.PathLike,
               enabled: Optional[bool] = None) -> AnalysisCache:
    """
    按配置创建缓存实例。

    * 配置项 ``use_analysis_cache``（默认 True）控制是否启用
    * 数据库固定放在程序目录（不是输出目录），因为它是"源文件→日期"的全局缓存
    """
    if enabled is None:
        enabled = True
        if config_manager is not None:
            try:
                enabled = bool(config_manager.get("General", "use_analysis_cache", True))
            except Exception:  # noqa: BLE001
                enabled = True

    signature = compute_config_signature(config_manager)
    db_path = platform_utils.default_db_path(base_dir)
    if enabled:
        # 一次性清掉历史上分散的独立数据库（都是可重建的缓存）
        platform_utils.cleanup_legacy_databases(base_dir)
    return AnalysisCache(db_path, signature, enabled=enabled)
