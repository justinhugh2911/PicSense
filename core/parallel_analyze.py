"""
多进程媒体文件日期提取
======================

设计要点（与旧实现的关键差异）：

* **返回的是路径列表，不是以文件名为键的字典**。旧实现用 basename 作为
  ``success`` / ``failed`` 的键，两个目录下的同名文件会互相覆盖，
  其中一个既不搬运也不报错，从统计里彻底消失。
* **单进程与多进程共用同一套"最佳日期"打分**（:mod:`date_selection`）。
  旧实现里 worker 在收集过程中就固化分数，同一组提取结果会和单进程选出不同的日期。
* **批次异常不会丢文件**：异常时该批的每个文件都以 ``(path, None, None)`` 返回，
  从而进入失败清单，而不是从统计里凭空消失。
* 支持 ``scan_all_files``、过滤本程序自己的记录文件、扩展名大小写不敏感。
* 进度回调在父进程调用（不跨进程），且回调异常不会毁掉整批结果。
"""

from __future__ import annotations

import logging
import multiprocessing as mp
import os
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Tuple

from algorithm.date_selection import select_best_date
from extractors import sniffer
from extractors.dispatcher import FormatDispatcher
from extractors.filename import BUILTIN_PATTERN_NAME

logger = logging.getLogger(__name__)

#: 本程序自己的记录文件，绝不能被当作媒体文件扫描
CONFIG_FILENAMES = frozenset({
    "date_files.json", "unparsed_files.json", "processing_stats.json",
    "config.json", "patterns.json",
})

#: 工作进程的返回项：
#: ``(路径, 日期|None, 提取器|None, 规则名, 候选计数, 规则命中, 冲突候选)``
#: * ``候选计数`` = {提取器名: 给出有效候选的次数}，用于"提取率"
#: * ``规则命中`` = {规则名: 命中次数}，用于"规则使用情况"
#: * ``冲突候选`` = [(ISO 日期, 提取器名), ...]；不同提取器给出的日期相差超过 1 天时非空
WorkerItem = Tuple[str, Optional[datetime], Optional[str], str, Dict[str, int], Dict[str, int], list, tuple]


def _worker_extract_batch(args: Tuple[List[str], list, str, list, int, int, int, bool]) -> List[WorkerItem]:
    """
    工作进程函数：为一整批文件提取日期。

    参数:
        args: (file_paths_batch, extractors_config, base_dir, patterns_list,
               max_years_past, future_date_buffer_days, max_year_limit,
               dispatcher_enabled)

    返回:
        [(路径, 日期或None, 提取器名或None, 规则名, 候选计数, 规则命中, 冲突, 格式信息), ...]
        —— 长度与输入批次一致，任何异常都会为该文件返回失败项。
    """
    file_paths_batch, extractors_config, base_dir, patterns_list, \
        max_years_past, future_date_buffer_days, max_year_limit, dispatcher_enabled = args

    results: List[WorkerItem] = []

    # 提取器构建失败属于"整批失败"，但仍要为每个文件返回失败项
    try:
        from extractors.factory import ExtractorFactory

        # 深拷贝一份配置，避免把派生字段写回父进程的配置对象
        config_copy = [dict(cfg) for cfg in extractors_config]
        for cfg in config_copy:
            if cfg.get("name") == "FileNameDateExtractor" and patterns_list:
                cfg["config"] = dict(cfg.get("config") or {})
                cfg["config"]["patterns"] = patterns_list

        extractors = ExtractorFactory.create_extractors(
            config_copy,
            base_dir=base_dir,
            max_years_past=max_years_past,
            future_date_buffer_days=future_date_buffer_days,
        )
    except Exception as exc:  # noqa: BLE001
        logger.error("工作进程创建提取器失败，本批 %d 个文件按失败处理: %s", len(file_paths_batch), exc)
        return [(path, None, None, "", {}, {}, []) for path in file_paths_batch]

    # ✅ 日期范围必须精确到"天"，不能只看年份：
    #    只看年份会让"未来 100 天"的文件被当成合法日期（缓冲天数形同虚设）。
    now = datetime.now()
    try:
        past_years = max(0, int(max_years_past or 0))
    except (TypeError, ValueError):
        past_years = 30
    try:
        buffer_days = max(0, int(future_date_buffer_days or 0))
    except (TypeError, ValueError):
        buffer_days = 0
    min_date = datetime(now.year - past_years, 1, 1)
    max_date = now + timedelta(days=buffer_days)
    try:
        max_year_date = datetime(int(max_year_limit or 2100), 12, 31)
        if max_year_date < max_date:
            max_date = max_year_date
    except (TypeError, ValueError):
        pass

    # 文件名提取器（用来统计"每条规则命中次数"，与单进程路径保持一致）
    filename_extractor = next(
        (e for e in extractors if e.name == "FileNameDateExtractor" and hasattr(e, "match_stats")),
        None,
    )

    # 任务分配器：先认格式再派发，避免让 Pillow 去开 CR2 之类的无效尝试
    dispatcher = FormatDispatcher(enabled=dispatcher_enabled)

    for file_path in file_paths_batch:
        try:
            candidates: List[Tuple[datetime, str, float]] = []
            candidate_counts: Dict[str, int] = {}
            pattern_by_extractor: Dict[str, str] = {}
            pattern_hits: Dict[str, int] = {}

            stats_before = dict(getattr(filename_extractor, "match_stats", {}) or {})

            # ---- 任务分配：先认格式，只派给能处理它的提取器 ----
            # 节省来自"不再对所有格式空跑所有提取器"（例如不再让 Pillow 去开 CR2）。
            # 认不出的格式会退回"全部提取器都试"，绝不漏检。
            enabled_names = [e.name for e in extractors
                             if getattr(e, "enabled", True)]
            sniffed, planned_names = dispatcher.plan(file_path, enabled_names)
            planned = set(planned_names)

            for extractor in extractors:
                if not getattr(extractor, "enabled", True):
                    continue
                if extractor.name not in planned:
                    continue
                try:
                    date_obj = extractor.extract(file_path)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("提取器 %s 处理 %s 时出错: %s", extractor.name, file_path, exc)
                    continue
                if not date_obj:
                    continue
                if not (min_date <= date_obj <= max_date):
                    continue
                candidate_counts[extractor.name] = candidate_counts.get(extractor.name, 0) + 1
                pattern_by_extractor[extractor.name] = getattr(extractor, "last_matched_pattern", "") or ""
                # 第三项是旧权重占位，聚类判定不使用（见 date_selection.py）
                candidates.append((date_obj, extractor.name, 0.0))

            # 格式识别结果：无论有没有候选都要记录，
            # 否则"认不出格式所以没有候选"的文件反而进不了未知格式清单。
            format_info = (sniffed.family, sniffed.confidence,
                           sniffer.compare_with_extension(file_path, sniffed),
                           sniffer.hex_preview(file_path))

            # 本文件造成的规则命中增量（含内置快速扫描）
            if filename_extractor is not None:
                stats_after = getattr(filename_extractor, "match_stats", {}) or {}
                for name, total in stats_after.items():
                    delta = total - stats_before.get(name, 0)
                    if delta > 0:
                        pattern_hits[name] = pattern_hits.get(name, 0) + delta
                builtin = getattr(filename_extractor, "last_matched_pattern", "")
                if builtin == BUILTIN_PATTERN_NAME:
                    pattern_hits[builtin] = pattern_hits.get(builtin, 0) + 1

            # 不同提取器给出相差超过 1 天的日期 → 记进冲突清单供人工复核
            conflict = []
            if len(candidates) > 1:
                days = sorted({item[0].date() for item in candidates})
                if (days[-1] - days[0]).days > 1:
                    conflict = sorted((item[0].isoformat(sep=" "), item[1]) for item in candidates)

            best = select_best_date(candidates)
            if best:
                results.append((file_path, best[0], best[1],
                                pattern_by_extractor.get(best[1], ""), candidate_counts,
                                pattern_hits, conflict, format_info))
            else:
                results.append((file_path, None, None, "", candidate_counts,
                                pattern_hits, conflict, format_info))
        except Exception as exc:  # noqa: BLE001 - 单文件异常不能影响整批
            logger.error("处理文件 %s 时出错: %s", file_path, exc)
            results.append((file_path, None, None, "", {}, {}, [],
                            (sniffer.UNKNOWN, "low", "unknown", "")))

    return results


def extract_dates_serial(file_paths: List[str], extractors_config: list,
                         base_dir: str = None, patterns_list: list = None,
                         max_years_past: int = 30,
                         future_date_buffer_days: int = 0,
                         max_year_limit: int = 2100,
                         dispatcher_enabled: bool = True) -> List[WorkerItem]:
    """
    同步（不启进程）提取一批文件的日期。

    存在的意义：**全程序只有这一份"提取器组合 + 打分"实现**。
    单进程分析、多进程批次、以及脚本/测试都走这里，不再维护两套逻辑
    （历史上单进程与多进程曾各自实现打分，同一组输入会选出不同日期）。

    返回:
        与 :func:`_worker_extract_batch` 完全一致的列表。
    """
    return _worker_extract_batch((
        list(file_paths), extractors_config, base_dir, patterns_list,
        max_years_past, future_date_buffer_days, max_year_limit,
        dispatcher_enabled,
    ))


class MultiprocessMediaProcessor:
    """多进程媒体文件处理器"""

    def __init__(self, source_dir: str, output_dir: str = None,
                 extractors_config: list = None, supported_formats: set = None,
                 progress_callback=None, num_processes: int = None,
                 base_dir: str = None, patterns_list: list = None,
                 max_years_past: int = 30, future_date_buffer_days: int = 0,
                 batch_size: int = 100, scan_all_files: bool = True,
                 max_year_limit: int = 2100, config_manager=None,
                 dispatcher_enabled: bool = True):
        self.source_dir = source_dir
        self.output_dir = output_dir
        self.extractors_config = extractors_config or []
        self.supported_formats = supported_formats or set()
        self.progress_callback = progress_callback
        self.base_dir = base_dir or os.path.dirname(os.path.abspath(__file__))
        self.patterns_list = patterns_list or []
        self.max_years_past = max_years_past
        self.future_date_buffer_days = future_date_buffer_days
        self.batch_size = max(1, int(batch_size or 100))
        self.scan_all_files = scan_all_files
        self.max_year_limit = max_year_limit
        #: 是否按字节头识别出的真实格式派发提取器（关掉则退回"全部提取器都试"）
        self.dispatcher_enabled = dispatcher_enabled
        #: 用于生成分析缓存指纹（可选；为 None 时不做缓存）
        self.config_manager = config_manager

        # 本次扫描到的文件（供上层作为 original_media_files 使用，
        # 不要再用"成功+失败"反推，否则异常批次里的文件会彻底失联）
        self.media_files: List[str] = []

        #: {提取器名: 给出有效候选的次数}，供报告统计"提取率"
        self.extractor_candidates: Dict[str, int] = {}
        #: {规则名: 命中次数}，供报告统计"规则使用情况"
        self.pattern_match_stats: Dict[str, int] = {}
        #: 日期候选冲突：[(路径, [(ISO 日期, 提取器名), ...]), ...]
        self.date_conflicts: List[Tuple[str, list]] = []

        cpu = mp.cpu_count() or 1
        if num_processes is None or int(num_processes) <= 0:
            self.num_processes = cpu
        else:
            self.num_processes = max(1, min(int(num_processes), cpu))

        logger.info("多进程处理器初始化完成: 进程数=%d, 批大小=%d, 扫描全部=%s",
                    self.num_processes, self.batch_size, self.scan_all_files)

    def _get_media_files(self) -> List[str]:
        """扫描源目录，返回待处理的媒体文件（顺序稳定）。"""
        supported = {str(ext).lower() for ext in self.supported_formats}
        media_files: List[str] = []
        try:
            for root, _dirs, files in os.walk(self.source_dir):
                for name in files:
                    if name in CONFIG_FILENAMES:
                        continue
                    if self.scan_all_files or os.path.splitext(name)[1].lower() in supported:
                        media_files.append(os.path.join(root, name))
        except OSError as e:
            logger.error("遍历媒体文件时出错: %s", e)
        return sorted(media_files)

    def process_files(self) -> Dict[str, list]:
        """
        使用进程池提取所有文件的日期。

        返回:
            {
                "success": [(path, datetime, extractor, 规则名), ...],
                "failed":  [(path, reason), ...],
                "media_files": [path, ...],
                "cache_summary": {...},
            }
        """
        self.media_files = self._get_media_files()
        total_files = len(self.media_files)
        if total_files == 0:
            return {"success": [], "failed": [], "media_files": [],
                    "cache_summary": {"enabled": False, "hits": 0, "misses": 0}}

        # ✅ 分析缓存：先在父进程筛掉"文件属性没变"的那些，只把变化的送进进程池。
        #    多进程场景下缓存只由父进程读写，工作进程只算不写（避免 SQLite 并发写冲突）。
        cache = self._open_cache()
        cached, pending = cache.split(self.media_files) if cache else ({}, list(self.media_files))

        # 缓存命中的项只带 4 个字段，补齐成与 worker 一致的 8 元组
        # （末位格式信息为 None：命中缓存时没有再读字节头）
        success: List[Tuple] = [
            (path, date_obj, extractor_name, pattern_name, {}, {}, [], None)
            for path, (date_obj, extractor_name, pattern_name) in cached.items()
        ]
        failed: List[Tuple[str, str]] = []
        seen_paths = set(cached)

        #: {路径: 格式信息}，供报告统计"未知格式 / 后缀不符"
        self.format_stats_by_path: Dict[str, tuple] = {}

        if not pending:
            logger.info("所有 %d 个文件都命中分析缓存，无需重新提取", len(cached))
            self._report_progress(1, 1, total_files, final=True)
            if cache:
                cache.commit()
                cache.close()
            return {"success": success, "failed": failed,
                    "media_files": list(self.media_files),
                    "cache_summary": cache.summary() if cache else
                    {"enabled": False, "hits": 0, "misses": 0}}

        batches = [pending[i:i + self.batch_size]
                   for i in range(0, len(pending), self.batch_size)]
        logger.info("将 %d 个文件分为 %d 批处理（另 %d 个命中缓存），每批最多 %d 个，使用 %d 个进程",
                    len(pending), len(batches), len(cached), self.batch_size, self.num_processes)

        batch_tasks = [
            (batch, self.extractors_config, self.base_dir, self.patterns_list,
             self.max_years_past, self.future_date_buffer_days, self.max_year_limit,
             self.dispatcher_enabled)
            for batch in batches
        ]

        all_items: List[WorkerItem] = []
        completed_batches = 0

        # 单进程或批次很少时不必开进程池（避免 Windows 上 spawn 的额外开销）
        if self.num_processes == 1 or len(batches) <= 1:
            for task in batch_tasks:
                all_items.extend(_worker_extract_batch(task))
                completed_batches += 1
                self._report_progress(completed_batches, len(batches), len(pending))
        else:
            pool = mp.Pool(processes=self.num_processes)
            try:
                for batch_result in pool.imap_unordered(_worker_extract_batch, batch_tasks):
                    all_items.extend(batch_result)
                    completed_batches += 1
                    self._report_progress(completed_batches, len(batches), len(pending))
            except Exception as exc:  # noqa: BLE001
                logger.error("进程池执行失败，剩余文件按失败处理: %s", exc)
            finally:
                pool.terminate()
                pool.join()

        for item in all_items:
            # worker 现在返回 8 元组（末位是格式信息）；兼容历史 7 元组
            (path, date_obj, extractor_name, pattern_name, candidates,
             pattern_hits, conflict) = item[:7]
            format_info = item[7] if len(item) >= 8 else None
            seen_paths.add(path)
            self.extractor_candidates.update(
                {name: self.extractor_candidates.get(name, 0) + count
                 for name, count in (candidates or {}).items() if count}
            )
            self.pattern_match_stats.update(
                {name: self.pattern_match_stats.get(name, 0) + count
                 for name, count in (pattern_hits or {}).items() if count}
            )
            if conflict:
                self.date_conflicts.append((path, conflict))
            self.format_stats_by_path[path] = format_info
            if date_obj and extractor_name:
                success.append((path, date_obj, extractor_name, pattern_name, candidates,
                                pattern_hits, conflict, format_info))
                if cache:
                    cache.store_for_path(path, date_obj, extractor_name, pattern_name)
            else:
                failed.append((path, "日期无法识别"))

        # 理论上不该发生（worker 保证每文件一条结果），兜底防止文件凭空消失
        for path in pending:
            if path not in seen_paths:
                failed.append((path, "批次异常，未返回结果"))

        if cache:
            cache.commit()
            cache.prune_missing(self.source_dir)
            cache.trim()
            cache_summary = cache.summary()
            cache.close()
        else:
            cache_summary = {"enabled": False, "hits": 0, "misses": 0}

        logger.info("多进程处理完成: 成功 %d 个（其中缓存 %d）, 失败 %d 个",
                    len(success), len(cached), len(failed))
        self._report_progress(len(batches), len(batches), len(pending), final=True)
        return {"success": success, "failed": failed,
                "media_files": list(self.media_files),
                "cache_summary": cache_summary}

    def _open_cache(self):
        """创建分析缓存（在父进程/当前线程内创建，避免跨线程共享连接）。"""
        if not self.config_manager:
            return None
        try:
            from infra.analysis_cache import open_cache

            return open_cache(self.config_manager, self.base_dir, enabled=None)
        except Exception as exc:  # noqa: BLE001 - 缓存只是优化
            logger.warning("初始化分析缓存失败，本次不使用缓存: %s", exc)
            return None

    def _report_progress(self, completed_batches: int, total_batches: int,
                         total_files: int, final: bool = False) -> None:
        """上报进度；回调自身异常绝不能影响处理结果。"""
        if not self.progress_callback:
            return
        try:
            completed_files = min(completed_batches * self.batch_size, total_files)
            if final:
                completed_files = total_files
            message = (f"处理完成: {total_files} 个文件" if final
                       else f"已处理 {completed_files}/{total_files} 个文件 "
                            f"({completed_batches}/{total_batches} 批)")
            self.progress_callback(completed_files, total_files, message)
        except Exception as exc:  # noqa: BLE001
            logger.warning("进度回调执行出错（已忽略）: %s", exc)
