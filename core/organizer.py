"""
增强版媒体文件整理核心模块
支持模块化日期提取器和详细进度跟踪

数据安全约定（不要回退）：
* ``date_files.json`` / ``unparsed_files.json`` / ``processing_stats.json``
  一律通过 :mod:`safe_io` 原子写入，避免崩溃/断电留下半个 JSON；
* 读取损坏文件时先隔离为 ``*.corrupt-时间戳`` 再做处置，绝不静默覆盖用户历史；
* 失败文件集合按**完整路径**求差集，不再用 basename（同名文件会互相覆盖记录）。
"""
import logging
import os
import time
from datetime import datetime, timedelta
from typing import Callable, Dict, List, Set

from infra import safe_io
from infra.analysis_cache import open_cache
from extractors.factory import ExtractorFactory
from extractors.filename import BUILTIN_PATTERN_NAME
from core.parallel_analyze import extract_dates_serial

logger = logging.getLogger(__name__)


def _norm_path(path: str) -> str:
    """路径比较用的规范化形式（大小写、分隔符、相对段全部归一）。"""
    try:
        return os.path.normcase(os.path.abspath(str(path)))
    except (TypeError, ValueError):
        return str(path)


#: 没有显式配置时使用的默认提取器组合
#: （与 ConfigManager._create_default_config 中的默认值保持一致）
def default_extractors_config() -> List[Dict]:
    return [
        # 判定由 date_selection 的时间点聚类完成，这里只需决定"哪些提取器参与"
        {"name": "EXIFDateExtractor", "enabled": True, "config": {}},
        {"name": "HEIFDateExtractor", "enabled": True, "config": {}},
        {"name": "RAWDateExtractor", "enabled": True, "config": {}},
        {"name": "MP4DateExtractor", "enabled": True, "config": {}},
        {"name": "VideoDateExtractor", "enabled": True, "config": {}},
        {"name": "ExifToolDateExtractor", "enabled": True, "config": {}},
        {"name": "FileNameDateExtractor", "enabled": True, "config": {}},
        {"name": "FileSystemDateExtractor", "enabled": False, "config": {}},
    ]


class MediaOrganizer:
    """PicSense"""

    def __init__(
            self,
            source_dir: str,
            output_dir: str = None,
            detail_file: str = "date_files.json",
            error_file: str = "unparsed_files.json",
            stats_file: str = "processing_stats.json",
            supported_formats: Set[str] = None,
            progress_interval: int = 10,
            extractors_config: List[Dict] = None,
            max_years_past: int = 30,  # 最大允许的过去年数
            use_modtime_as_fallback: bool = True,   # 是否使用修改时间作为备选
            config_manager = None,   # 配置管理器
            scan_all_files: bool = False  # 是否扫描所有文件，不考虑格式
    ):
        """
        初始化媒体文件整理器
        
        参数:
            source_dir: 源文件目录路径
            output_dir: 输出目录路径(默认为脚本所在目录)
            detail_file: 详细记录文件名
            error_file: 错误记录文件名
            stats_file: 统计信息文件名
            supported_formats: 支持的文件格式集合
            progress_interval: 进度显示间隔(文件数)
            extractors_config: 日期提取器配置列表
            scan_all_files: 是否扫描所有文件，不考虑格式
        """
        # 基本路径设置
        self.source_dir = source_dir
        self.script_dir = os.path.dirname(os.path.abspath(__file__))
        self.output_dir = output_dir or self.script_dir

        # 程序目录（配置、分析缓存所在位置）
        self.app_dir = (str(config_manager.base_dir) if config_manager is not None
                        and hasattr(config_manager, "base_dir") else self.script_dir)

        # 配置文件路径
        self.detail_file = os.path.join(self.output_dir, detail_file)
        self.error_file = os.path.join(self.output_dir, error_file)
        self.stats_file = os.path.join(self.output_dir, stats_file)
        
        # 配置文件名列表，避免处理这些文件
        # 注意：除了三个记录文件，还必须包含 config.json / patterns.json 与缓存数据库，
        # 否则开启 scan_all_files 时它们会被当成媒体文件搬走（旧实现就漏了这几个）
        self.config_files = {
            detail_file, error_file, stats_file,
            "config.json", "patterns.json",
            "data.db", "data.db-wal", "data.db-shm",
        }
        
        # 原始媒体文件列表，用于最终计算真正的失败文件
        self.original_media_files = []

        # 处理参数
        self.supported_formats = supported_formats or {
            '.jpg', '.jpeg', '.png', '.tiff', '.bmp', '.gif',
            '.mp4', '.mov', '.avi', '.mkv', '.heic', '.webp'
        }
        self.progress_interval = progress_interval
        self.scan_all_files = scan_all_files  # 新增：是否扫描所有文件

        # 初始化配置
        self.detail_config = {}
        self.error_config = {"Unparsed": {}}
        self.stats_config = {"Statistics": {}}
        self._init_configs()

        # 性能统计
        self.start_time = time.time()
        self.processed_count = 0
        self.failed_count = 0

        # ✅ 时间范围限制（必须在创建提取器之前初始化）
        self.max_years_past = max_years_past
        
        # 配置管理器
        self.config_manager = config_manager
        
        # 从配置中加载时间范围限制（覆盖默认值）
        if self.config_manager:
            self.max_years_past = self.config_manager.get('General', 'max_years_past', max_years_past)

        # 日期提取器（此时 self.max_years_past 已正确初始化）
        target_base_dir = None
        if config_manager and hasattr(config_manager, 'base_dir'):
            target_base_dir = config_manager.base_dir
        else:
            target_base_dir = os.path.dirname(os.path.abspath(__file__))
        
        # ✅ 加载 future_date_buffer_days
        future_date_buffer_days = 0
        if self.config_manager:
            future_date_buffer_days = self.config_manager.get('General', 'future_date_buffer_days', 0)

        # 没有显式配置时：
        #   1. 优先用 ConfigManager 里的 date_extractors（用户在界面/编辑器里配的）
        #   2. 连 ConfigManager 都没有时，才退回内置默认组合
        # 旧实现直接空列表，结果是"没有任何提取器 → 所有文件都识别不出日期"，
        # 而这种失败在日志里几乎看不出来。
        if extractors_config:
            effective_config = extractors_config
        elif self.config_manager is not None:
            try:
                effective_config = self.config_manager.get_extractors_config()
            except Exception as exc:  # noqa: BLE001
                logger.warning("读取提取器配置失败，使用内置默认组合: %s", exc)
                effective_config = default_extractors_config()
        else:
            effective_config = default_extractors_config()

        self.extractors = ExtractorFactory.create_extractors(
            effective_config,
            base_dir=target_base_dir,
            max_years_past=self.max_years_past,
            future_date_buffer_days=future_date_buffer_days,
        )
        if not self.extractors:
            logger.error("没有可用的日期提取器，所有文件都会被判定为无法识别日期")

        # 进度回调
        self.progress_callback = None

        # 日志记录
        self.analysis_log = []
        #: 逐文件分析明细（仅当 ``enable_extraction_log`` 打开时才落盘）
        self.extraction_log_lines: List[str] = []

        # 是否使用修改时间作为备选 - 现在由FileSystemDateExtractor处理
        self.use_modtime_as_fallback = use_modtime_as_fallback

        # ------------------------------------------------------------------ #
        # 统计信息（供分析报告使用）
        # ------------------------------------------------------------------ #
        #: {提取器名: 被最终采纳的次数}
        self.extractor_usage: Dict[str, int] = {}
        #: {提取器名: 给出过有效候选的次数}
        self.extractor_candidates: Dict[str, int] = {}
        #: {提取器名: 给出过**至少一个**候选的文件数}
        #: 一个提取器可能对同一文件给出多个候选（文件名命中多条规则），
        #: 所以"候选数/总文件数"会超过 100%（实测 190%），不能当覆盖率用。
        self.extractor_hit_files: Dict[str, int] = {}
        #: {提取器名: 抛异常或没给出任何结果的次数}
        self.extractor_failures: Dict[str, int] = {}
        #: {规则名: 命中并产出有效日期的次数}
        self.pattern_match_stats: Dict[str, int] = {}
        #: {规则名: 最终被采纳的次数}
        self.pattern_win_stats: Dict[str, int] = {}
        #: 分析缓存统计
        self.cache_summary: Dict[str, object] = {"enabled": False, "hits": 0, "misses": 0}
        #: 提取器给出**互相矛盾**的日期（相差超过容差）的文件
        #: [(路径, [候选日期...]), ...] —— 判断"识别结果可不可信"最直接的信号
        self.date_conflicts: List[tuple] = []

        #: 字节头识别结果统计
        #: {"by_family": {格式族: 计数}, "unknown": [(路径, 十六进制头)], ...}
        self.format_stats: Dict[str, object] = {
            "by_family": {},
            "unknown": [],       # 字节头认不出、扩展名也不支持 → 确实是未知格式
            "mismatch": [],      # 后缀与内容不符（扩展名撒谎）
            "corrupt": [],       # 扩展名是已知格式，但内容认不出（可能损坏）
        }
        #: 已经计入 format_stats 的路径（去重）
        #:
        #: 为什么需要它：一个文件的格式信息会被两条路径各上报一次 ——
        #: ``BusinessService`` 遍历 ``processor.format_stats_by_path``、
        #: ``ingest_extraction_items`` 处理成功项。不去重的话
        #: "格式识别"整张表会翻倍（实测 15193 个文件被统计成 30386 次，
        #: "未知格式/后缀不符"清单里同一文件也会出现两次）。
        self._format_recorded_paths: Set[str] = set()

    # ------------------------------------------------------------------ #
    # 格式识别记录
    # ------------------------------------------------------------------ #
    def _record_format(self, path: str, format_info) -> None:
        """
        记录一个文件的字节头识别结果。

        ``format_info`` 形如 ``(格式族, 置信度, 与后缀的关系, 十六进制头)``。

        分类刻意分成三种，因为它们该做的处置完全不同：
          * ``unknown``  —— 字节头和扩展名都不认识：可能是新格式，**需要人工看**
          * ``mismatch`` —— 后缀撒谎（.jpg 其实是 PNG）：内容能认，按内容处理
          * ``corrupt``  —— 后缀说自己是某格式，内容却认不出：文件可能损坏
        """
        if not format_info:
            return

        # 同一文件只统计一次（见 __init__ 里 _format_recorded_paths 的说明）
        key = _norm_path(path)
        if key in self._format_recorded_paths:
            return
        self._format_recorded_paths.add(key)

        try:
            family, confidence, relation, hex_head = format_info
        except (TypeError, ValueError):
            return

        by_family = self.format_stats["by_family"]
        by_family[family] = by_family.get(family, 0) + 1

        if relation == "unknown":
            self.format_stats["unknown"].append((path, hex_head))
        elif relation == "mismatch":
            self.format_stats["mismatch"].append((path, family, hex_head))
        elif relation == "corrupt":
            self.format_stats["corrupt"].append((path, hex_head))

    # ------------------------------------------------------------------ #
    # 统计记录
    # ------------------------------------------------------------------ #
    def _record_candidates(self, candidates: Dict[str, int]) -> None:
        """
        累加"某提取器给出了有效候选"的计数。

        **每个文件调用一次**（由 ``ingest_extraction_items`` 调用），
        所以这里同时能统计"有候选的文件数"——那才是覆盖率该用的分母。
        """
        for name, count in (candidates or {}).items():
            if count:
                self.extractor_candidates[name] = self.extractor_candidates.get(name, 0) + count
                self.extractor_hit_files[name] = self.extractor_hit_files.get(name, 0) + 1

    def _record_winner(self, extractor_name: str, pattern_name: str = "") -> None:
        """记录某个提取器/规则最终被采纳。"""
        if not extractor_name:
            return
        self.extractor_usage[extractor_name] = self.extractor_usage.get(extractor_name, 0) + 1
        if pattern_name:
            self.pattern_win_stats[pattern_name] = self.pattern_win_stats.get(pattern_name, 0) + 1

    def _reset_statistics(self) -> None:
        """每次分析前清空统计（避免多轮累积）。"""
        self.extractor_usage = {}
        self.extractor_candidates = {}
        self.extractor_hit_files = {}
        self.extractor_failures = {}
        self.pattern_match_stats = {}
        self.pattern_win_stats = {}
        self.cache_summary = {"enabled": False, "hits": 0, "misses": 0}
        self.date_conflicts = []
        self._format_recorded_paths = set()
        self.format_stats = {
            "by_family": {},
            "unknown": [],
            "mismatch": [],
            "corrupt": [],
        }

    def _cache_switch_state(self) -> str:
        """读取配置里的缓存开关（用于报告，不改行为）。"""
        if not self.config_manager:
            return "unknown"
        try:
            return str(bool(self.config_manager.get("General", "use_analysis_cache", True))).lower()
        except Exception:  # noqa: BLE001
            return "unknown"

    def _dispatcher_enabled(self) -> bool:
        """
        是否启用"按字节头格式派发提取器"（默认开启）。

        关掉后行为退回旧版：所有提取器对所有文件都试一遍。
        留着这个开关，是为了在某个格式被误判时能一键绕过。
        """
        if not self.config_manager:
            return True
        try:
            return bool(self.config_manager.get("General", "use_format_dispatcher", True))
        except Exception:  # noqa: BLE001
            return True

    # ------------------------------------------------------------------ #
    # 格式识别报告
    # ------------------------------------------------------------------ #
    def _format_report(self) -> List[str]:
        """
        生成"格式识别"区块。

        三类文件必须分开列，因为处置方式完全不同：
          * 未知格式 —— 字节头和扩展名都不认识。**我们自己的签名表可能漏了**，
                       所以要**全量列出**，并附字节头十六进制供人工判断；
          * 后缀不符 —— 内容能认，只是扩展名撒谎（改过名），按内容处理即可；
          * 可能损坏 —— 扩展名声称是某格式，内容却认不出来。
        """
        stats = self.format_stats or {}
        by_family = stats.get("by_family") or {}
        unknown = stats.get("unknown") or []
        mismatch = stats.get("mismatch") or []
        corrupt = stats.get("corrupt") or []

        if not by_family and not unknown:
            return []

        lines: List[str] = ["格式识别 / Detected Formats:"]

        # 按格式族统计
        for family in sorted(by_family, key=lambda f: by_family[f], reverse=True):
            lines.append(f"  {family:<10}{by_family[family]:>6}")

        # 未知格式：全量列出（这是发现"签名表漏了"的唯一途径）
        if unknown:
            lines.append("-" * 60)
            lines.append(f"⚠️ 未知格式 / Unknown formats: {len(unknown)} 个")
            lines.append("   （字节头与扩展名都无法识别；可能是新格式，也可能是本程序未覆盖）")
            # 按扩展名聚合，便于快速判断"是不是整类文件"
            by_ext: Dict[str, list] = {}
            for path, hex_head in unknown:
                ext = os.path.splitext(os.path.basename(str(path)))[1].lower() or "(无扩展名)"
                by_ext.setdefault(ext, []).append((path, hex_head))
            for ext in sorted(by_ext, key=lambda e: len(by_ext[e]), reverse=True):
                sample = by_ext[ext][0][1]
                lines.append(f"   {ext:<12} {len(by_ext[ext]):>5} 个   字节头示例: {sample}")
            lines.append("   完整清单（全量）:")
            for path, hex_head in unknown:
                lines.append(f"     - {path}  [{hex_head}]")

        # 后缀与内容不符：内容能认，不值得刷屏，只给前 10 条
        if mismatch:
            lines.append("-" * 60)
            lines.append(f"后缀与内容不符 / Extension mismatch: {len(mismatch)} 个")
            lines.append("   （扩展名撒谎，已按字节头的真实格式处理）")
            for path, family, hex_head in mismatch[:10]:
                lines.append(f"   - {os.path.basename(str(path))}  → 实际是 {family}  [{hex_head}]")
            if len(mismatch) > 10:
                lines.append(f"   ... 还有 {len(mismatch) - 10} 个")

        # 可能损坏
        if corrupt:
            lines.append("-" * 60)
            lines.append(f"可能损坏 / Possibly corrupted: {len(corrupt)} 个")
            lines.append("   （扩展名是已知媒体格式，但字节头认不出来）")
            for path, hex_head in corrupt[:10]:
                lines.append(f"   - {os.path.basename(str(path))}  [{hex_head}]")
            if len(corrupt) > 10:
                lines.append(f"   ... 还有 {len(corrupt) - 10} 个")

        lines.append("-" * 60)
        return lines

    def _open_analysis_cache(self):
        """
        创建分析缓存；不可用时返回 None（分析照常进行，只是不缓存）。

        缓存连接必须**在使用它的线程里创建**（SQLite 连接不能跨线程），
        而 ``process_files`` 正好在后台工作线程里执行，所以放在这里。

        是否启用由配置项 ``use_analysis_cache`` 决定（默认 True）：
        关掉后每次都全量重新分析，用于"我要确保用的是最新识别结果"的场景。
        """
        if not self.config_manager:
            return None
        try:
            return open_cache(self.config_manager, self.app_dir, enabled=None)
        except Exception as exc:  # noqa: BLE001 - 缓存只是优化，不能影响主流程
            logger.warning("初始化分析缓存失败，本次不使用缓存: %s", exc)
            return None

    # ------------------------------------------------------------------ #
    # 提取参数（供统一提取入口使用）
    # ------------------------------------------------------------------ #
    def _effective_extractors_config(self) -> List[Dict]:
        """当前生效的提取器配置（优先 config_manager，其次内置默认）。"""
        if self.config_manager is not None:
            try:
                return self.config_manager.get_extractors_config()
            except Exception as exc:  # noqa: BLE001
                logger.warning("读取提取器配置失败，使用内置默认: %s", exc)
        return default_extractors_config()

    def _patterns_for_extractors(self) -> List[Dict]:
        """当前生效的文件名规则（patterns.json 为唯一来源）。"""
        if self.config_manager is not None:
            try:
                return self.config_manager.get_patterns()
            except Exception:  # noqa: BLE001
                return []
        return []

    def _future_buffer_days(self) -> int:
        if self.config_manager is None:
            return 0
        try:
            return int(self.config_manager.get("General", "future_date_buffer_days", 0) or 0)
        except (TypeError, ValueError):
            return 0

    def _max_year_limit(self) -> int:
        if self.config_manager is None:
            return 2100
        try:
            return int(self.config_manager.get("General", "max_year_limit", 2100) or 2100)
        except (TypeError, ValueError):
            return 2100

    # ------------------------------------------------------------------ #
    # 结果落库（单进程 / 多进程 / 缓存命中 共用）
    # ------------------------------------------------------------------ #
    def ingest_extraction_items(self, items, store_in_cache=None) -> None:
        """
        把提取结果写入记录与统计。

        参数:
            items: ``[(路径, 日期|None, 提取器|None, 规则名, 候选计数, 规则命中, 冲突), ...]``
                   —— 就是 :func:`multiprocess_processor.extract_dates_serial`
                   与 ``MultiprocessMediaProcessor.process_files()["success"]`` 的元素形状
            store_in_cache: 可选的 ``AnalysisCache``；非 None 时把成功结果写进缓存

        单进程分析、多进程分析、缓存命中三条路径都走这里，
        避免"记录/统计"逻辑出现三份实现而逐渐分叉。
        """
        for item in items:
            # 兼容 7 元组（旧缓存命中项）与 8 元组（含格式信息）
            if len(item) >= 8:
                path, date_obj, extractor_name, pattern_name, candidates, \
                    pattern_hits, conflict, format_info = item[:8]
            else:
                path, date_obj, extractor_name, pattern_name, candidates, \
                    pattern_hits, conflict = item[:7]
                format_info = None
            if conflict:
                # 提取器之间日期互相矛盾：记录供报告展示，由用户复核
                self.date_conflicts.append((path, list(conflict)))

            # 逐文件分析明细（只在开了 enable_extraction_log 时才收集，避免无谓开销）
            if self._extraction_log_enabled():
                self._record_extraction_detail(path, date_obj, extractor_name,
                                               pattern_name, conflict, format_info)

            self._record_candidates(candidates or {})
            for name, count in (pattern_hits or {}).items():
                if count:
                    self.pattern_match_stats[name] = self.pattern_match_stats.get(name, 0) + count

            self._record_format(path, format_info)

            if not date_obj or not extractor_name:
                continue

            self._record_winner(extractor_name, pattern_name)
            if self._save_file_record(date_obj, path, extractor_name):
                self.processed_count += 1
            if store_in_cache is not None:
                store_in_cache.store_for_path(path, date_obj, extractor_name, pattern_name)

    def set_progress_callback(self, callback: Callable[[int, int, str], None]):
        """
        设置进度回调函数
        
        参数:
            callback: 进度回调函数，接受(position, total, message)参数
        """
        self.progress_callback = callback

    # ------------------------------------------------------------------ #
    # 逐文件分析日志（配置项 enable_extraction_log）
    # ------------------------------------------------------------------ #
    def _extraction_log_enabled(self) -> bool:
        """
        是否生成逐文件分析日志。

        历史缺陷（勿回退）：
            ``config.json`` 里早就有 ``enable_extraction_log`` / ``log_mode`` 两个键，
            但**全项目没有一行代码读它们** —— 属于上一个版本遗留的死键，
            用户在配置里怎么改都毫无作用，界面上自然也找不到对应的勾选框。
            现在这个开关是真实可用的（界面上有勾选框，见 视图 菜单与配置编辑器）。
        """
        if self.config_manager is None:
            return False
        try:
            return bool(self.config_manager.get("General", "enable_extraction_log", False))
        except Exception:  # noqa: BLE001 - 读配置失败就当关闭
            return False

    def _record_extraction_detail(self, path: str, date_obj, extractor_name,
                                  pattern_name, conflict, format_info,
                                  reason: str = "") -> None:
        """把单个文件的判定过程记成一行（供 :meth:`_write_extraction_log` 落盘）。"""
        try:
            if date_obj and extractor_name:
                chosen = date_obj.strftime("%Y-%m-%d %H:%M:%S") if isinstance(date_obj, datetime) \
                    else str(date_obj)
                line = f"OK    | {chosen} | {extractor_name}"
                if pattern_name:
                    line += f" | 规则={pattern_name}"
                line += f" | {path}"
            else:
                why = reason or "无提取器给出有效日期"
                line = f"FAIL  | -                  | - | 原因={why} | {path}"

            if format_info:
                family = None
                if isinstance(format_info, dict):
                    family = format_info.get("family") or format_info.get("format")
                elif isinstance(format_info, (tuple, list)) and format_info:
                    family = format_info[0]
                if family:
                    line += f" | 格式={family}"

            if conflict:
                line += " | ⚠️ 候选冲突: " + ", ".join(
                    f"{d}" for d in list(conflict)[:6])
            self.extraction_log_lines.append(line)
        except Exception as exc:  # noqa: BLE001 - 日志失败绝不能影响分析
            logger.debug("记录逐文件分析明细失败 %s: %s", path, exc)

    def _write_extraction_log(self) -> None:
        """
        把逐文件分析明细写成一份独立的 txt（放在程序目录的 logs/ 下）。

        失败文件清单在 ``unparsed_files.json``，但"为什么选了这个日期、谁给的、
        有没有冲突"这些信息以前只在内存里、报告关掉就没了。开启本开关后可以
        留下一份可归档的取证记录。
        """
        if not self._extraction_log_enabled():
            return

        # 失败文件从**最终**的 Unparsed 清单生成（而不是在 _add_unparsed 里追加）：
        # _add_unparsed 会被"按路径求差集"再调用一轮，在那里记账会写出重复行。
        failure_lines = []
        for key, info in (self.error_config.get("Unparsed") or {}).items():
            if isinstance(info, dict):
                path = info.get("path", "")
                reason = info.get("reason", "日期无法识别")
            else:
                path, reason = str(info), "日期无法识别"
            failure_lines.append(f"FAIL  | -                  | - | 原因={reason} | {path}")

        if not self.extraction_log_lines and not failure_lines:
            return

        try:
            log_dir = self.app_dir if isinstance(self.app_dir, str) else str(self.app_dir)
            target_dir = os.path.join(log_dir, "logs")
            os.makedirs(target_dir, exist_ok=True)
            stamp = time.strftime("%Y%m%d_%H%M%S")
            target = os.path.join(target_dir, f"extraction_{stamp}.txt")

            header = [
                "=" * 78,
                "逐文件分析日志 / Per-file extraction log",
                "=" * 78,
                f"生成时间 / generated_at : {time.strftime('%Y-%m-%d %H:%M:%S')}",
                f"源目录   / source       : {self.source_dir}",
                f"输出目录 / output       : {self.output_dir}",
                f"缓存开关 / cache        : {self._cache_switch_state()}",
                f"成功 / success          : {self.processed_count}",
                f"失败 / failed           : {self.failed_count}",
                "-" * 78,
                "结果 | 采用日期 | 提取器 | 规则/格式 | 文件路径",
                "-" * 78,
            ]
            safe_io.atomic_write_text(
                target,
                "\n".join(header + self.extraction_log_lines + failure_lines) + "\n",
                encoding="utf-8",
            )
            logger.info("逐文件分析日志已写出: %s", target)
            self.analysis_log.append(f"逐文件分析日志: {target}")
        except Exception as exc:  # noqa: BLE001 - 附加功能，不能拖垮分析
            logger.error("写出逐文件分析日志失败: %s", exc)

    def _init_configs(self):
        """初始化配置文件（损坏时隔离并告警，而不是静默丢弃历史）。"""
        # 创建输出目录
        os.makedirs(self.output_dir, exist_ok=True)

        # 本次运行读取记录文件时遇到的问题（供上层提示用户）
        self.config_load_errors: List[str] = []

        config_files = [
            (self.detail_file, "detail_config", {"files": {}}),
            (self.error_file, "error_config", {"Unparsed": {}}),
            (self.stats_file, "stats_config", {"Statistics": {}}),
        ]

        for path, config_attr, empty_value in config_files:
            if not os.path.exists(path):
                setattr(self, config_attr, empty_value)
                continue

            data, ok = safe_io.read_json_file(path, default=None)
            if ok and isinstance(data, dict):
                setattr(self, config_attr, data)
            else:
                # 损坏文件已被 safe_io 隔离为 *.corrupt-时间戳，原始数据仍可人工恢复
                message = f"记录文件无法解析，已隔离并重新开始: {os.path.basename(path)}"
                logger.error(message)
                self.config_load_errors.append(message)
                setattr(self, config_attr, empty_value)

        # 确保必要的 section 存在
        if not isinstance(self.error_config.get("Unparsed"), dict):
            self.error_config["Unparsed"] = {}
        if not isinstance(self.stats_config.get("Statistics"), dict):
            self.stats_config["Statistics"] = {}
        if not isinstance(self.detail_config.get("files"), dict):
            self.detail_config["files"] = {}

    # ------------------------------------------------------------------ #
    # 日期范围
    # ------------------------------------------------------------------ #
    def _allowed_date_range(self) -> tuple[datetime, datetime]:
        """
        允许的日期范围。

        ``future_date_buffer_days`` 按**天**计算（旧实现用 ``// 365`` 折算成"年"，
        设成 300 天会被当成 0 天，未来日期全被判非法）。
        """
        max_years_past = self.max_years_past
        buffer_days = 0
        if self.config_manager:
            buffer_days = self.config_manager.get('General', 'future_date_buffer_days', 0) or 0
        try:
            buffer_days = int(buffer_days)
        except (TypeError, ValueError):
            buffer_days = 0

        now = datetime.now()
        min_date = datetime(now.year - max_years_past, 1, 1)
        max_date = now + timedelta(days=buffer_days)
        return min_date, max_date

    def _is_date_in_range(self, date_obj: datetime) -> bool:
        """
        检查日期是否在允许范围内。

        规则：``[当前年份 - max_years_past, 现在 + future_date_buffer_days]``
        """
        min_date, max_date = self._allowed_date_range()
        is_valid = min_date <= date_obj <= max_date

        logger.debug("[CoreValidator] 检查日期 %s, 允许范围: [%s, %s], result=%s",
                     date_obj.date(), min_date.date(), max_date.date(),
                     '✅ PASS' if is_valid else '❌ FAIL')
        return is_valid



    def _save_file_record(self, date_obj: datetime, file_path: str, extractor_name: str) -> bool:
        """
        记录文件到日期节点，并记录使用的提取器。

        ``date_files.json`` 以 **文件名** 作为键（执行阶段直接用它当目标文件名），
        因此同名但不同目录的文件无法共存。旧实现让后者直接覆盖前者，
        导致其中一个文件既不被搬运、也不进失败清单 —— 彻底"消失"。
        现在检测到同名不同路径时，把后来者放入 Unparsed 并标注原因，
        让用户能看见并自行处理。

        返回:
            是否成功写入成功记录（False 表示因重名冲突转入失败清单）
        """
        day_section = f"{date_obj.year}-{date_obj.month}-{date_obj.day}"
        files = self.detail_config.setdefault("files", {}).setdefault(day_section, {})

        filename = os.path.basename(file_path)
        existing = files.get(filename)
        if isinstance(existing, dict) and _norm_path(existing.get("path", "")) != _norm_path(file_path):
            reason = f"同名文件冲突（已有 {existing.get('path')}）"
            logger.warning("文件 %s 与已记录文件同名，转入失败清单: %s", file_path, reason)
            self._add_unparsed(filename, file_path, reason)
            return False

        files[filename] = {
            "path": file_path,
            "extractor": extractor_name,
        }
        return True

    def _add_unparsed(self, filename: str, file_path: str, reason: str) -> None:
        """把文件加入未解析清单（键保证唯一，且始终是可用的文件名）。"""
        unparsed = self.error_config.setdefault("Unparsed", {})
        key = filename
        index = 2
        while key in unparsed and _norm_path(unparsed[key].get("path", "")) != _norm_path(file_path):
            stem, suffix = os.path.splitext(filename)
            key = f"{stem} ({index}){suffix}"
            index += 1
        unparsed[key] = {"path": file_path, "extractor": "Unknown", "reason": reason}

    
    
    def _get_media_files(self) -> List[str]:
        """
        获取所有支持的媒体文件。

        扩展名比较统一小写（配置里若写成 ".JPG" 也能匹配）。
        """
        media_files = []
        supported = {str(ext).lower() for ext in self.supported_formats}
        try:
            for root, _dirs, files in os.walk(self.source_dir):
                for name in files:
                    if name in self.config_files:
                        continue
                    if self.scan_all_files or os.path.splitext(name)[1].lower() in supported:
                        media_files.append(os.path.join(root, name))
        except OSError as e:
            logger.error("遍历媒体文件时出错: %s", e)
        return sorted(media_files)

    def _save_configs(self) -> bool:
        """
        原子保存三个记录文件。

        旧实现用 ``open(path, 'w')`` 先截断再写，进程被杀/断电就会留下半个 JSON；
        现在走 :func:`safe_io.atomic_write_json`，读者要么看到旧内容，要么看到完整新内容。

        返回:
            是否全部保存成功
        """
        ok = True
        configs_to_save = [
            (self.detail_file, self.detail_config, "成功文件记录"),
            (self.error_file, self.error_config, "失败文件记录"),
            (self.stats_file, self.stats_config, "统计信息"),
        ]
        for path, config, label in configs_to_save:
            try:
                safe_io.atomic_write_json(path, config, indent=2)
                logger.debug("已保存 %s: %s", label, path)
            except Exception as e:  # noqa: BLE001
                ok = False
                logger.error("保存 %s 失败 %s: %s", label, path, e)

        # 三个记录文件落盘后，再写可选的逐文件分析日志
        self._write_extraction_log()
        return ok

    def _update_stats(self):
        """更新统计信息"""
        stats = self.stats_config.setdefault("Statistics", {})
        stats["processed_count"] = self.processed_count
        stats["failed_count"] = self.failed_count
        stats["elapsed_time"] = time.time() - self.start_time
    
    def _calculate_real_failed_files(self):
        """
        计算真正的失败文件：原始文件列表 − 成功处理的文件列表。

        按**完整路径**求差集：旧实现用 basename，两个目录下的同名文件
        （``A/dup.jpg`` 与 ``B/dup.jpg``）会被当成同一个，导致其中一个既不搬运、
        也不进失败清单，从统计里彻底消失。
        """
        successful_paths: Set[str] = set()
        for date_section, files_dict in self.detail_config.get("files", {}).items():
            for filename, record in files_dict.items():
                path = record.get("path") if isinstance(record, dict) else None
                if path:
                    successful_paths.add(_norm_path(path))
                else:
                    # 老格式记录（键就是文件名，没有 path 字段）
                    logger.debug("记录 %s/%s 缺少 path 字段，按文件名参与比较", date_section, filename)

        old_unparsed = self.error_config.get("Unparsed", {})
        kept_reasons = {
            _norm_path(info.get("path", "")): info.get("reason", "日期无法识别")
            for info in old_unparsed.values()
            if isinstance(info, dict)
        }

        # 重建 Unparsed：原始列表中未被成功记录的所有文件
        self.error_config["Unparsed"] = {}
        for file_path in self.original_media_files:
            if _norm_path(file_path) in successful_paths:
                continue
            filename = os.path.basename(file_path)
            reason = kept_reasons.get(_norm_path(file_path), "日期无法识别")
            self._add_unparsed(filename, file_path, reason)

        self.failed_count = len(self.error_config["Unparsed"])
        total_original = len(self.original_media_files)
        removed = max(0, len(old_unparsed) - self.failed_count)
        logger.info("失败文件计算完成: 原始 %d / 成功 %d / 失败 %d（清理历史重复 %d）",
                    total_original, len(successful_paths), self.failed_count, removed)


    def _move_failed_files_to_folder(self, target_folder: str) -> None:
        """
        把失败文件移动到指定文件夹（多进程）。

        关键点：**只移除确认已经搬走的条目**。
        旧实现无论成功与否都清空 ``Unparsed``，于是权限不足/被占用而没搬成功的
        文件当场失联，再也没有下一次机会。
        """
        unparsed = self.error_config.get("Unparsed") or {}
        if not unparsed:
            logger.info("没有失败文件需要移动")
            return

        try:
            from core.parallel_operations import MultiprocessFileOperator

            operator = MultiprocessFileOperator(
                num_processes=None,  # 自动检测
                batch_size=100,
                progress_callback=None,
            )
            result = operator.move_failed_files(unparsed, target_folder, "移动失败文件")
            logger.info("移动完成: 成功 %s / 失败 %s / 跳过 %s",
                        result.get('success'), result.get('failed'), result.get('skipped'))
            self.analysis_log.append(
                f"已移动 {result.get('success', 0)} 个失败文件到: {target_folder}"
            )
        except Exception as e:  # noqa: BLE001
            logger.exception("移动失败文件时出错: %s", e)
            # 出错时不动 Unparsed，保留记录等用户下次再试
            return

        # 按磁盘实际情况核对：源文件已不存在 → 认为搬运成功，可以从记录里移除
        remaining = {}
        moved = 0
        for filename, info in unparsed.items():
            source_path = info.get('path', '') if isinstance(info, dict) else str(info)
            if source_path and os.path.exists(source_path):
                remaining[filename] = info
            else:
                moved += 1

        self.error_config["Unparsed"] = remaining
        self.failed_count = len(remaining)
        logger.info("按磁盘核对后: 已搬走 %d 个，仍失败 %d 个", moved, len(remaining))
        if remaining:
            self.analysis_log.append(f"仍有 {len(remaining)} 个失败文件未能移动，记录已保留")

    def process_files(self):
        """扫描源目录、提取日期并写出记录文件。"""
        logger.info("开始处理媒体文件...")
        self.analysis_log.append("开始处理媒体文件...")

        # ✅ 重置状态：每次分析都从零开始，避免多轮结果累积
        #    （旧实现沿用上次加载的 detail_config，第二轮会保留第一轮的旧记录，
        #     而记录里存的是源路径，文件一旦被 move 走，再执行就全部报"源文件不存在"）
        self.detail_config = {"files": {}}
        self.error_config["Unparsed"] = {}
        self._reset_statistics()
        self.processed_count = 0
        self.failed_count = 0
        self.start_time = time.time()

        # 获取媒体文件列表
        media_files = self._get_media_files()
        self.original_media_files = media_files.copy()
        total_files = len(media_files)

        if total_files == 0:
            logger.info("未找到支持的媒体文件")
            self.analysis_log.append("未找到支持的媒体文件")
            self._save_configs()
            return

        logger.info("找到 %d 个媒体文件", total_files)
        self.analysis_log.append(f"找到 {total_files} 个媒体文件")

        # 分析缓存：未变化的文件直接复用上次结果，避免重复读 EXIF/视频元数据
        cache = self._open_analysis_cache()
        cached, pending = cache.split(media_files) if cache else ({}, list(media_files))

        # 1) 缓存命中的文件直接用上次结果
        if cached:
            self.ingest_extraction_items(
                [(path, date_obj, extractor_name, pattern_name, {}, {}, [])
                 for path, (date_obj, extractor_name, pattern_name) in cached.items()],
                store_in_cache=None,
            )

        # 2) 其余文件跑一遍提取器
        #    与多进程分析共用同一个实现（extract_dates_serial → _worker_extract_batch），
        #    避免"单进程一套打分、多进程另一套打分"的历史问题。
        pending_total = len(pending)
        items = []
        if pending_total:
            items = extract_dates_serial(
                pending,
                self._effective_extractors_config(),
                base_dir=self.app_dir,
                patterns_list=self._patterns_for_extractors(),
                max_years_past=self.max_years_past,
                future_date_buffer_days=self._future_buffer_days(),
                max_year_limit=self._max_year_limit(),
                dispatcher_enabled=self._dispatcher_enabled(),
            )
            # 分批上报进度（一次性跑完，但进度仍要动，否则大目录看起来像卡死）
            step = max(1, pending_total // 20)
            for index in range(0, pending_total, step):
                done = len(cached) + min(index + step, pending_total)
                if self.progress_callback:
                    self.progress_callback(done, total_files,
                                           f"已处理 {done}/{total_files} 个文件")

        self.ingest_extraction_items(items, store_in_cache=cache)

        # 收尾缓存：提交、记录统计、清理失效项
        if cache:
            cache.commit()
            self.cache_summary = cache.summary()
            cache.prune_missing(self.source_dir)
            cache.trim()
            cache.close()
        if cached:
            self.analysis_log.append(
                f"分析缓存命中了 {len(cached)} 个未变化的文件（节省重复读取）"
            )

        # 失败文件 = 原始文件 − 成功记录
        self._calculate_real_failed_files()
        self._update_stats()

        # 先移动失败文件（若配置了），再保存记录，保证落盘的 Unparsed 是真实剩余项
        failed_folder = None
        if self.config_manager:
            failed_folder = self.config_manager.config.get('move_failed_files_folder', None)
        if failed_folder:
            if os.path.isdir(failed_folder):
                logger.info("开始移动失败文件到: %s", failed_folder)
                self._move_failed_files_to_folder(failed_folder)
            else:
                logger.warning("配置的失败文件文件夹不存在: %s", failed_folder)

        if not self._save_configs():
            message = "记录文件保存失败，请检查输出目录权限与磁盘空间"
            logger.error(message)
            self.analysis_log.append(message)

        logger.info("处理完成: 成功 %d 个, 失败 %d 个", self.processed_count, self.failed_count)
        self.analysis_log.append(f"处理完成: 成功 {self.processed_count} 个, 失败 {self.failed_count} 个")

    def generate_analysis_report(self, operation_type: str = "copy", include_detailed_results: bool = False) -> str:
        """
        生成分析报告
        
        参数:
            operation_type: 操作类型
            include_detailed_results: 是否包含详细的提取器结果
            
        返回:
            分析报告文本
        """
        elapsed_time = time.time() - self.start_time
        hours, rem = divmod(elapsed_time, 3600)
        minutes, seconds = divmod(rem, 60)
        total_files = max(self.processed_count + self.failed_count, 1)

        report_lines = [
            "=" * 60,
            "媒体文件整理分析报告 / Media Organizer Analysis Report",
            "=" * 60,
            f"源目录 / Source Directory: {self.source_dir}",
            f"输出目录 / Output Directory: {self.output_dir}",
            f"操作类型 / Operation Type: {operation_type}",
            f"扫描所有文件 / Scan All Files: {self.scan_all_files}",
            "-" * 60,
            f"总文件数 / Total Files: {self.processed_count + self.failed_count}",
            f"成功处理 / Successfully Processed: {self.processed_count}",
            f"处理失败 / Failed to Process: {self.failed_count}",
            f"处理时间 / Processing Time: {int(hours):02d}:{int(minutes):02d}:{int(seconds):02d}",
            "-" * 60,
        ]

        # ---- 分析缓存（是否复用上次结果）----
        cache = self.cache_summary or {}
        cache_switch = self._cache_switch_state()
        if cache.get("enabled"):
            hits = int(cache.get("hits") or 0)
            misses = int(cache.get("misses") or 0)
            saved = (hits / (hits + misses) * 100) if (hits + misses) else 0.0
            report_lines.extend([
                "分析缓存 / Analysis Cache:",
                "  开关 / Switch: 已启用 (use_analysis_cache=true)",
                f"  缓存命中 / Cache hits: {hits}    重新分析 / Recomputed: {misses}"
                f"    （节省 {saved:.1f}% 的重复读取）",
                "-" * 60,
            ])
        elif cache.get("error"):
            report_lines.extend([
                f"分析缓存不可用 / Analysis cache unavailable: {cache['error']}",
                "-" * 60,
            ])
        else:
            # 关闭时也明确写出来，否则用户看不出"为什么每次都全量分析"
            report_lines.extend([
                "分析缓存 / Analysis Cache:",
                f"  开关 / Switch: 已关闭 (use_analysis_cache={cache_switch})",
                f"  本次全部重新分析 / All {total_files} files recomputed",
                "-" * 60,
            ])

        # ---- 提取器统计（覆盖率 / 平均候选数 / 采纳率）----
        if self.extractor_usage or self.extractor_candidates or self.extractor_failures:
            report_lines.append("提取器统计 / Extractor Statistics:")
            report_lines.append(
                f"  {'提取器 / Extractor':<30}{'候选':>6}{'采纳':>6}{'失败':>6}"
                f"{'覆盖率':>9}{'均候选':>8}{'采纳率':>9}"
            )
            # 三个指标的口径（都按**文件**算，都不超过 100%）：
            #   覆盖率 = 该提取器给出过至少一个候选的文件数 / 总文件数
            #   均候选 = 候选总数 / 有候选的文件数（>1 说明同一提取器内部就有分歧）
            #   采纳率 = 该提取器的候选被最终采纳的文件数 / 有候选的文件数
            #
            # 注：旧报告把"候选数/总文件数"当覆盖率，同一文件命中多条规则时
            #     会算出 190% 这种数字（看起来像 bug）。候选数是"计数"不是"文件数"，
            #     必须除以"有候选的文件数"才是合理的平均值。
            #
            # 另外要把**已启用但零候选**的提取器也列出来（补 0 行）：
            # 它们原本会从表里彻底消失，用户根本看不出"HEIF 提取器开着却一个都没识别到"
            # —— 那种沉默比报错更难排查。
            configured = {getattr(extractor, "name", "") for extractor in (self.extractors or [])}
            names = (set(self.extractor_candidates) | set(self.extractor_usage)
                     | set(self.extractor_failures) | set(self.extractor_hit_files)
                     | {name for name in configured if name})
            for name in sorted(names, key=lambda n: self.extractor_usage.get(n, 0), reverse=True):
                candidates = self.extractor_candidates.get(name, 0)
                wins = self.extractor_usage.get(name, 0)
                fails = self.extractor_failures.get(name, 0)
                hit_files = self.extractor_hit_files.get(name, 0)
                coverage = hit_files / total_files * 100 if total_files else 0.0
                per_file = candidates / hit_files if hit_files else 0.0
                win_rate = wins / hit_files * 100 if hit_files else 0.0
                report_lines.append(
                    f"  {name:<30}{candidates:>6}{wins:>6}{fails:>6}"
                    f"{coverage:>8.1f}%{per_file:>8.2f}{win_rate:>8.1f}%"
                )
            report_lines.append(
                "  覆盖率=有候选的文件数/总文件数；均候选=候选数/有候选的文件数（>1 表示该提取器内部就有分歧）；"
                "采纳率=被采纳的文件数/有候选的文件数")
            report_lines.append("  判定方式 / Decision: 单文件时间点聚类，取最早事件（权重已废弃）")
            report_lines.append("-" * 60)

        # ---- 年份分布 ----
        year_counts = self._year_distribution()
        if year_counts:
            report_lines.append("年份分布 / Files per Year:")
            total_recorded = sum(year_counts.values()) or 1
            for year in sorted(year_counts):
                count = year_counts[year]
                bar = "█" * min(40, max(1, int(count / total_recorded * 40)))
                report_lines.append(f"  {year}: {count:>6} ({count / total_recorded * 100:5.1f}%) {bar}")
            report_lines.extend([f"  合计 / Total: {sum(year_counts.values())}", "-" * 60])

        # ---- 格式识别（字节头）----
        report_lines.extend(self._format_report())

        # ---- 可信度：日期候选冲突（聚类如何取舍）----
        if self.date_conflicts:
            report_lines.append(
                f"⚠️ 日期候选冲突 / Conflicting candidates: {len(self.date_conflicts)} 个文件"
            )
            report_lines.append(
                "   判定方式：按天聚类，取**最早的那一簇**"
                "（复制/另存只会让时间变晚，故最早者最接近拍摄时刻）"
            )
            for path, candidates in self.date_conflicts[:10]:
                detail = "; ".join(f"{value} <- {name}" for value, name in candidates)
                report_lines.append(f"   - {os.path.basename(path)}: {detail}")
            if len(self.date_conflicts) > 10:
                report_lines.append(f"   ... 还有 {len(self.date_conflicts) - 10} 个文件")
            report_lines.append("-" * 60)

        # ---- 文件名规则统计（最有价值 / 最该清理）----
        report_lines.extend(self._pattern_usage_report())

        # 添加失败文件列表
        if self.error_config.get("Unparsed"):
            report_lines.append("遗漏/失败文件列表 / Omitted/Failed Files List:")
            for filename in list(self.error_config["Unparsed"].keys())[:20]:  # 限制显示前20个
                file_info = self.error_config["Unparsed"][filename]
                if isinstance(file_info, dict) and "path" in file_info:
                    report_lines.append(f"  {filename} (路径/Path: {file_info['path']})")
                else:
                    report_lines.append(f"  {filename}")
            if len(self.error_config["Unparsed"]) > 20:
                report_lines.append(f"  ... 还有 {len(self.error_config['Unparsed']) - 20} 个文件 / and {len(self.error_config['Unparsed']) - 20} more files")
            report_lines.append("-" * 60)
        else:
            report_lines.append("没有遗漏/失败的文件 / No omitted/failed files")
            report_lines.append("-" * 60)
        
        # 添加处理日志
        report_lines.append("处理日志 / Processing Log:")
        for log_entry in self.analysis_log:
            report_lines.append(f"  {log_entry}")
        
        report_lines.append("=" * 60)

        return "\n".join(report_lines)

    # ------------------------------------------------------------------ #
    # 报告辅助
    # ------------------------------------------------------------------ #
    def _year_distribution(self) -> Dict[int, int]:
        """按年份统计成功识别的文件数量。"""
        counts: Dict[int, int] = {}
        for date_section, files in self.detail_config.get("files", {}).items():
            try:
                year = int(str(date_section).split("-")[0])
            except (ValueError, IndexError):
                continue
            counts[year] = counts.get(year, 0) + len(files)
        return counts

    def _configured_patterns(self) -> List[Dict]:
        """读取当前生效的文件名规则（只用于展示正则原文）。"""
        if self.config_manager is None:
            return []
        try:
            return self.config_manager.get_patterns() or []
        except Exception:  # noqa: BLE001
            return []

    def _pattern_usage_report(self) -> List[str]:
        """
        生成"文件名规则使用情况"报告。

        价值判断口径：
        * **命中次数** —— 该规则匹配成功且产出了合法日期（参与了竞争）
        * **采纳次数** —— 该规则产出的日期最终被选中（真正决定了归档结果）
        * **最没用** = 配置里存在、但一次都没命中（或只命中却从未被采纳）的规则

        只统计"被采纳"其实会漏掉一类规则：它命中了、但总被更高权重的规则盖住。
        这类规则不是坏规则，报告会单独标注，避免用户误删。
        """
        lines: List[str] = []
        configured = self._configured_patterns()
        regex_by_name = {p.get("name"): p.get("pattern", "") for p in configured}

        names = set(self.pattern_match_stats) | set(self.pattern_win_stats)
        zero_hit = [p.get("name") for p in configured if p.get("name") not in names]

        if not names and not zero_hit:
            return lines

        total_matches = sum(self.pattern_match_stats.values())
        lines.append("文件名规则使用情况 / Filename Pattern Usage:")
        lines.append(
            f"  {'规则 / Pattern':<28}{'命中':>6}{'采纳':>6}{'命中占比':>10}"
        )

        ranked = sorted(
            names,
            key=lambda n: (self.pattern_win_stats.get(n, 0), self.pattern_match_stats.get(n, 0)),
            reverse=True,
        )
        for name in ranked:
            hits = self.pattern_match_stats.get(name, 0)
            wins = self.pattern_win_stats.get(name, 0)
            share = hits / total_matches * 100 if total_matches else 0.0
            lines.append(f"  {str(name)[:28]:<28}{hits:>6}{wins:>6}{share:>9.1f}%")

        # 最有价值：采纳次数最多的前 3 条
        useful = [n for n in ranked if self.pattern_win_stats.get(n, 0) > 0][:3]
        if useful:
            lines.append("")
            lines.append("  ✅ 最有用 / Most useful（按采纳次数）:")
            for index, name in enumerate(useful, 1):
                lines.append(
                    f"     {index}. {name}  采纳 {self.pattern_win_stats.get(name, 0)} 次"
                    f" / 命中 {self.pattern_match_stats.get(name, 0)} 次"
                )
                if regex_by_name.get(name):
                    lines.append(f"        正则: {regex_by_name[name]}")

        # 从未命中：可以安全删除或需要修正
        if zero_hit:
            lines.append("")
            lines.append(f"  ⚠️ 从未命中 / Never matched（{len(zero_hit)} 条，建议删除或修正）:")
            for name in zero_hit[:10]:
                lines.append(f"     - {name}")
                if regex_by_name.get(name):
                    lines.append(f"       正则: {regex_by_name[name]}")
            if len(zero_hit) > 10:
                lines.append(f"     ... 还有 {len(zero_hit) - 10} 条")

        # 命中但从未被采纳：不是坏规则，只是被更高权重覆盖
        shadowed = [n for n in ranked
                    if self.pattern_match_stats.get(n, 0) > 0 and self.pattern_win_stats.get(n, 0) == 0]
        if shadowed:
            lines.append("")
            lines.append("  ℹ️ 命中了但未被采纳 / Matched but never chosen"
                         "（被更高权重的提取器或规则覆盖，不是坏规则）:")
            for name in shadowed[:10]:
                lines.append(f"     - {name}  命中 {self.pattern_match_stats.get(name, 0)} 次")

        # 最低价值：命中次数最少的几条（明确的规则数≥3 才列出，避免只有一两条时噪音）
        configured_only = [n for n in names if n != BUILTIN_PATTERN_NAME]
        if len(configured_only) >= 3:
            least = sorted(configured_only, key=lambda n: self.pattern_match_stats.get(n, 0))[:3]
            lines.append("")
            lines.append("  🔻 最没用 / Least useful（命中次数最少）:")
            for name in least:
                lines.append(
                    f"     - {name}  命中 {self.pattern_match_stats.get(name, 0)} 次"
                    f" / 采纳 {self.pattern_win_stats.get(name, 0)} 次"
                )

        lines.append("-" * 60)
        return lines
