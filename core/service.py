"""
业务服务层 - 处理核心业务逻辑
职责：文件分析、执行操作、数据管理
与GUI完全解耦，可独立测试
"""
import json
import logging
import os
from datetime import datetime
from typing import Callable, Dict, List, Optional, Tuple

from algorithm import layout_audit
from infra import platform_utils
from infra import safe_io
from infra.operations import (
    DEFAULT_EXIST_ACTION,
    DEFAULT_OPERATION,
    normalize_exist_action,
    normalize_operation,
)

logger = logging.getLogger(__name__)


def _exif_truth_date(path: str) -> Optional[str]:
    """
    读取文件的拍摄日期作为"真值"，用于判定一次布局变动是纠正还是改错。

    只读取 EXIF（相机写入的事实），读不到就返回 ``None`` —— 绝不拿文件时间凑数，
    否则"改错"的判定会建立在和识别器同源的猜测上。
    """
    try:
        from extractors.exif import read_date_from_exif
    except Exception:  # noqa: BLE001 - 缺少 PIL 等情况下降级为"无真值"
        return None
    try:
        value = read_date_from_exif(path)
    except Exception:  # noqa: BLE001 - 单个文件读取失败不影响整理
        return None
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d")
    return None


class BusinessService:
    """业务服务类 - 封装所有业务逻辑"""
    
    def __init__(self, config_manager):
        """
        初始化业务服务
        
        参数:
            config_manager: 配置管理器实例
        """
        self.config_manager = config_manager
        self.current_organizer = None
    
    def analyze_files(self, source_dir: str, output_dir: str, 
                     progress_callback: Callable[[int, int, str], None] = None) -> Dict:
        """
        分析文件并分类
        
        参数:
            source_dir: 源目录
            output_dir: 输出目录
            progress_callback: 进度回调函数
            
        返回:
            包含统计信息的字典
        """
        try:
            # ✅ 重新加载配置
            self.config_manager.reload_patterns()
            
            extractors_config = self.config_manager.get_extractors_config()
            
            # 统一入口：MultiprocessMediaProcessor 内部在 num_processes==1 或只有
            # 一个批次时会**串行执行同一个 worker**，所以单核/单文件场景不需要另写一套。
            # 旧实现有 _analyze_with_single_process 这条平行分支，两套打分逻辑曾选出不同日期。
            return self._analyze_with_multiprocess(
                source_dir, output_dir, extractors_config, progress_callback
            )
                
        except Exception as e:
            logger.error(f"分析文件时出错: {e}")
            raise
    
    def _resolve_num_processes(self) -> Optional[int]:
        """
        解析分析阶段应使用的进程数。

        历史缺陷（勿回退）：
            界面「配置 → 系统参数 → 多进程处理」这个开关、默认值、测试里都在读写
            ``use_multiprocess``，但核心层**从来没有读过它** ——
            用户把开关关掉，分析依然跑满 CPU，界面形同虚设。

        现在的语义：
            * ``use_multiprocess = false`` → 返回 1，`MultiprocessMediaProcessor`
              内部会走"串行跑同一个 worker"的分支（只有一份提取/判定实现，
              所以串行与并行的结果完全一致）；
            * 开启时按 ``multiprocess_num`` 决定，``0``/缺省表示自动（CPU 核数）。
        """
        try:
            if not bool(self.config_manager.get("General", "use_multiprocess", True)):
                logger.info("多进程开关已关闭（use_multiprocess=false），本次分析使用单进程")
                return 1
        except Exception as exc:  # noqa: BLE001 - 读配置失败按默认（启用）处理
            logger.warning("读取 use_multiprocess 失败，按启用处理: %s", exc)
        return self.config_manager.get("General", "multiprocess_num", None)

    def _analyze_with_multiprocess(self, source_dir: str, output_dir: str,
                                   extractors_config: list, 
                                   progress_callback: Callable) -> Dict:
        """使用多进程分析文件"""
        from core.organizer import MediaOrganizer
        from core.parallel_analyze import MultiprocessMediaProcessor

        logger.info("启用多进程处理")
        config = self.config_manager

        supported_formats = {str(ext).lower() for ext in config.config.get("supported_formats", [])}
        processor = MultiprocessMediaProcessor(
            source_dir=source_dir,
            output_dir=output_dir,
            extractors_config=extractors_config,
            supported_formats=supported_formats,
            progress_callback=progress_callback,
            num_processes=self._resolve_num_processes(),
            base_dir=str(config.base_dir),
            patterns_list=config.get_patterns(),
            max_years_past=config.get("General", "max_years_past", 30),
            future_date_buffer_days=config.get("General", "future_date_buffer_days", 0),
            batch_size=config.get("General", "multiprocess_batch_size", 100),
            scan_all_files=config.get("General", "scan_all_files", True),
            max_year_limit=config.get("General", "max_year_limit", 2100),
            config_manager=config,
        )

        results = processor.process_files()

        organizer = MediaOrganizer(
            source_dir=source_dir,
            output_dir=output_dir,
            detail_file=config.get("General", "detail_file"),
            error_file=config.get("General", "error_file"),
            stats_file=config.get("General", "stats_file"),
            supported_formats=supported_formats,
            progress_interval=config.get("General", "progress_interval", 10),
            extractors_config=extractors_config,
            max_years_past=config.get("General", "max_years_past", 30),
            use_modtime_as_fallback=config.get("General", "use_modtime_as_fallback", True),
            config_manager=config,
            scan_all_files=config.get("General", "scan_all_files", True),
        )

        # ✅ 用"本次真实扫描到的文件"作为原始列表，而不是由成功/失败反推：
        #    旧实现在批次异常时会丢掉整批文件，导致报告显示"全部成功"。
        organizer.original_media_files = list(results.get("media_files") or [])
        organizer.detail_config = {"files": {}}
        organizer.error_config = {"Unparsed": {}}
        organizer._reset_statistics()
        organizer.extractor_candidates = dict(processor.extractor_candidates)
        organizer.pattern_match_stats = dict(processor.pattern_match_stats)
        organizer.date_conflicts = list(getattr(processor, "date_conflicts", []))
        organizer.cache_summary = dict(results.get("cache_summary") or
                                       {"enabled": False, "hits": 0, "misses": 0})

        # 格式识别统计：processor 在 worker 里收集，这里交给 organizer 渲染报告
        # （失败文件也要算进去 —— 认不出格式正是"失败"的常见原因）
        for path, format_info in (getattr(processor, "format_stats_by_path", {}) or {}).items():
            organizer._record_format(path, format_info)

        # 记录/统计统一交给 organizer（与单进程路径共用同一实现）
        organizer.ingest_extraction_items(results["success"])

        for path, reason in results["failed"]:
            organizer._add_unparsed(os.path.basename(path), path, reason)
        for path, reason in (results.get("cached_failed") or []):
            organizer._add_unparsed(os.path.basename(path), path, reason)

        organizer._calculate_real_failed_files()
        organizer._update_stats()

        # ✅ 先移动失败文件到指定文件夹（如果配置了），再保存记录
        failed_folder = config.config.get('move_failed_files_folder', None)
        if failed_folder and os.path.isdir(failed_folder):
            logger.info("开始移动失败文件到: %s", failed_folder)
            organizer._move_failed_files_to_folder(failed_folder)
        elif failed_folder:
            logger.warning("配置的文件夹不存在: %s", failed_folder)

        organizer._save_configs()
        self.current_organizer = organizer

        return {
            "success_count": organizer.processed_count,
            "failed_count": organizer.failed_count,
            "total_count": len(organizer.original_media_files),
        }
    
    def sanitize_filename(self, filename: str) -> str:
        """
        清洗文件名，移除非法字符。

        委托给 :func:`platform_utils.sanitize_filename`，保证 Windows / Linux
        双方都不会产生对方无法创建的文件名（保留字、结尾点、超长等）。
        """
        return platform_utils.sanitize_filename(filename)

    def rename_file(self, file_path: str, new_name: str) -> Tuple[bool, str]:
        """
        重命名文件（跨平台安全）

        返回:
            (成功与否, 新路径或错误信息)
        """
        try:
            if not os.path.exists(file_path):
                return False, f"文件不存在: {file_path}"

            safe_name = self.sanitize_filename(new_name)
            if not safe_name:
                return False, "文件名无效"

            directory = os.path.dirname(file_path)
            new_path = os.path.join(directory, safe_name)

            if os.path.normcase(new_path) == os.path.normcase(file_path):
                # 只是大小写/分隔符差异，Windows 上需要特殊处理
                if os.path.basename(file_path) == safe_name:
                    return True, file_path

            if os.path.exists(new_path) and os.path.normcase(new_path) != os.path.normcase(file_path):
                return False, f"文件已存在: {safe_name}"

            # os.replace 在 Windows 与 Linux 上都是原子覆盖；
            # os.rename 在 Windows 上无法覆盖已存在的目标
            os.replace(file_path, new_path)
            return True, new_path
        except Exception as e:  # noqa: BLE001
            logger.error("重命名失败 %s -> %s: %s", file_path, new_name, e)
            return False, str(e)

    def generate_report(self, organizer, operation_type: str = DEFAULT_OPERATION) -> Tuple[bool, str]:
        """
        生成并保存分析报告

        受配置项 ``generate_report`` 控制（默认 True）。关掉后不写报告文件，
        但**不影响整理本身**——只是少一份排查材料。

        返回:
            (成功与否, 报告路径或错误信息)
        """
        try:
            if not organizer:
                return False, "没有可用的分析器实例"

            # 报告开关：关掉时直接返回，不产生任何文件
            if self.config_manager is not None:
                try:
                    if not bool(self.config_manager.get("General", "generate_report", True)):
                        logger.info("分析报告开关已关闭（generate_report=false），跳过生成")
                        return False, "报告生成已在配置中关闭"
                except Exception:  # noqa: BLE001 - 读配置失败就按默认生成
                    pass

            operation = normalize_operation(operation_type, DEFAULT_OPERATION)
            report_content = organizer.generate_analysis_report(operation)
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            report_filename = f"分析报告_{timestamp}.txt"

            # 优先写入输出目录；没有输出目录时写到程序目录（不要写到当前工作目录，
            # 否则从桌面启动时报告会散落在用户主目录里）
            output_dir = getattr(organizer, "output_dir", None) or str(platform_utils.app_dir())
            report_path = os.path.join(output_dir, report_filename)
            safe_io.atomic_write_text(report_path, report_content, encoding="utf-8")
            return True, report_path
        except Exception as e:  # noqa: BLE001
            logger.error("生成报告失败: %s", e)
            return False, str(e)

    def execute_operation(self, source_dir: str, output_dir: str,
                          operation_type: str = None, exist_action: str = None,
                          progress_callback: Callable[[int, int, str], None] = None) -> Dict:
        """
        执行文件操作（移动/复制/链接）

        参数:
            source_dir: 源目录
            output_dir: 输出目录
            operation_type: 操作类型 (link/copy/move)，None 时从配置读取
            exist_action: 同名处理方式 (skip/overwrite/rename)，None 时从配置读取
            progress_callback: 进度回调

        返回:
            操作结果统计
        """
        # ✅ 归一化：无论来自下拉框文案、配置文件还是调用方，都只会是 ASCII 标识符
        operation = normalize_operation(
            operation_type if operation_type is not None else self.config_manager.get("General", "file_operation"),
            self.config_manager.get_file_operation()
            if hasattr(self.config_manager, "get_file_operation")
            else DEFAULT_OPERATION,
        )
        action = normalize_exist_action(
            exist_action if exist_action is not None else self.config_manager.get("General", "exist_action"),
            self.config_manager.get_exist_action()
            if hasattr(self.config_manager, "get_exist_action")
            else DEFAULT_EXIST_ACTION,
        )

        # 依赖文件检查：有 organizer 说明刚分析完；否则回落到输出目录里的记录文件
        detail_file_name = self.config_manager.get("General", "detail_file") or "date_files.json"
        detail_file_path = os.path.join(output_dir, detail_file_name)
        if not self.current_organizer and not os.path.exists(detail_file_path):
            raise FileNotFoundError("请先分析文件，或在输出目录中提供 date_files.json 依赖文件")

        # 链接操作需要额外权限，提前给出可操作的提示而不是让每个文件各自失败
        if operation == "link":
            supported, hint = platform_utils.check_symlink_support()
            if not supported:
                raise PermissionError(f"无法执行链接操作：{hint}\n如需复制文件请切换操作类型为 copy。")

        from core.file_operations import MediaFileOperator

        operator = MediaFileOperator(
            detail_file=detail_file_path,
            output_base=output_dir,
            operation=operation,
            config_manager=self.config_manager,
        )
        # 用 EXIF 当"真值"：这样审计记录除了"新旧日期"，还能说明这次变动
        # 到底是在把旧分类纠正过来，还是把它改错了。
        operator.set_truth_resolver(_exif_truth_date)
        logger.info("执行操作 operation=%s exist_action=%s 分类级别=%s",
                    operation, action, self.config_manager.get_classification_level())
        if progress_callback:
            operator.set_progress_callback(progress_callback)

        results = operator.execute(exist_action=action)
        audit_report = getattr(operator, "last_audit_report", None)
        return {
            "success": True,
            "message": "操作完成",
            "operation": operation,
            "exist_action": action,
            "results": results,
            "audit_report": audit_report,
        }

    # ------------------------------------------------------------------ #
    # 布局变更审计（原日期/现日期、原路径/现路径）
    # ------------------------------------------------------------------ #
    def audit_layout_changes(self, output_dir: str,
                             level: Optional[str] = None,
                             with_truth: bool = True) -> Dict:
        """
        在**不动任何文件**的前提下，预演一次整理并给出审计结论。

        用途：先在界面上看清"这次重新整理会把哪些文件从哪个年月/年月日
        挪到另一个年月/年月日"，以及旧分类是对的、错的还是无法判定。

        参数:
            output_dir: 输出目录（date_files.json 所在目录）
            level: 目标分类级别；``None`` 时用配置里的值
            with_truth: 是否用 EXIF 作为真值来判定"纠正 / 改错"

        返回:
            ``layout_audit.build_report`` 的结构（含 records / summary）
        """
        detail_file_name = self.config_manager.get("General", "detail_file") or "date_files.json"
        detail_file_path = os.path.join(output_dir, detail_file_name)
        data, ok = safe_io.read_json_file(detail_file_path, default=None,
                                         quarantine_on_error=False)
        if not ok or not isinstance(data, dict):
            raise FileNotFoundError(f"无法读取分析记录: {detail_file_path}")

        target_level = level or self.config_manager.get_classification_level()
        records = layout_audit.records_from_detail_config(
            data,
            new_level=target_level,
            base_dir_override=output_dir,
            truth_resolver=_exif_truth_date if with_truth else None,
        )
        report = layout_audit.build_report(records)
        report["layout_level"] = target_level
        report["detail_file"] = detail_file_path
        logger.info("布局审计预演: %d 条记录（目标层级 %s）", len(records), target_level)
        return report

    def load_error_file(self, error_file_path: str) -> List[Tuple[str, str]]:
        """
        加载错误文件JSON
        
        参数:
            error_file_path: 错误文件路径
            
        返回:
            文件名和路径的列表 [(filename, filepath), ...]
        """
        if not os.path.exists(error_file_path):
            raise FileNotFoundError(f"文件不存在: {error_file_path}")
        
        failed_images = []
        
        with open(error_file_path, 'r', encoding='utf-8') as f:
            content = json.load(f)
        
        if isinstance(content, dict):
            # 加载 Unparsed 部分
            if "Unparsed" in content:
                for filename, file_info in content["Unparsed"].items():
                    if isinstance(file_info, dict):
                        file_path = file_info.get("path", "")
                        if file_path and os.path.exists(file_path):
                            failed_images.append((filename, file_path))
            
            # 加载其他日期的失败文件
            for date_key, files in content.items():
                if date_key == "Unparsed":
                    continue
                if isinstance(files, dict):
                    for date, file_info in files.items():
                        if isinstance(file_info, dict):
                            for filename, file_data in file_info.items():
                                file_path = file_data.get("path", "") if isinstance(file_data, dict) else file_data
                                if file_path and os.path.exists(file_path):
                                    display_name = f"{date}/{filename}"
                                    failed_images.append((display_name, file_path))
        
        return failed_images
    
    def get_structural_fingerprint(self, filename: str) -> str:
        """
        将文件名转换为结构指纹
        
        参数:
            filename: 文件名
            
        返回:
            结构指纹字符串 (如: LLL_DDDDDDDD_LLLLL)
        """
        name, _ = os.path.splitext(filename)
        if not name:
            return "EMPTY"
        
        fingerprint = []
        for char in name:
            if char.isdigit():
                fingerprint.append('D')
            elif char.isalpha():
                fingerprint.append('L')
            else:
                fingerprint.append('S')
        return ''.join(fingerprint)
    
    def sort_files_by_pattern(self, files_list: List[Tuple[str, str]]) -> List[Tuple[str, str]]:
        """
        根据文件名的结构模式智能排序
        
        参数:
            files_list: 文件列表 [(filename, filepath), ...]
            
        返回:
            排序后的文件列表
        """
        from collections import defaultdict
        
        # 统计每种结构指纹的文件
        structure_map = defaultdict(list)
        for filename, file_path in files_list:
            fp = self.get_structural_fingerprint(filename)
            structure_map[fp].append((filename, file_path))
        
        # 按每组文件数量降序排列
        sorted_groups = sorted(structure_map.items(), key=lambda x: len(x[1]), reverse=True)
        
        # 展平为列表
        sorted_files = []
        for fp, group in sorted_groups:
            sorted_files.extend(group)
        
        return sorted_files

    # ------------------------------------------------------------------ #
    # 重复文件（去重）—— 三级流水线，实现见 dedup.py
    # ------------------------------------------------------------------ #
    def _dedup_db_path(self) -> str:
        """
        去重指纹库路径。

        跟随程序数据目录（与 config.json / date_files.json 同级），这样打包后
        落在 exe 目录、源码运行落在项目根目录，与其它记录文件保持一致。
        """
        base_dir = getattr(self.config_manager, "base_dir", None) or platform_utils.app_dir()
        return str(platform_utils.default_db_path(base_dir))

    def find_duplicates(self, source_dir: str,
                        progress_callback: Callable[[int, int, str], None] = None) -> Dict:
        """
        查找重复文件（三级流水线：大小分组 → 模糊哈希 → 全量哈希确认）。

        参数:
            source_dir: 要扫描的源目录（递归）
            progress_callback: 进度回调 ``callback(current, total, message)``，可为 None

        返回:
            可 JSON 序列化的摘要::

                {
                  "success": True,
                  "source_dir": str,
                  "fingerprint_db": str,
                  "generated_at": str,
                  "total_groups": int,
                  "total_duplicate_files": int,
                  "total_wasted_bytes": int,
                  "stats": {...},        # 三级流水线各级统计 / 缓存命中数
                  "groups": [{hash, size, files, wasted_bytes}, ...],
                  "report_text": str,    # 中英双语报告，可直接交给 _show_report_dialog
                }

        说明:
            * 重复判定严格等于“大小相同且全量哈希相同”，模糊哈希只用于筛选候选；
            * 本方法**不修改任何被扫描的文件**，只做只读扫描 + 增量写指纹库。
        """
        from core.dedup import find_duplicates as _find_duplicates

        directory = str(source_dir or "").strip()
        if not directory:
            raise ValueError("请先选择要扫描的源目录 / source directory is required")
        if not os.path.isdir(directory):
            raise FileNotFoundError(f"源目录不存在或不是文件夹: {directory}")

        report = _find_duplicates(
            directory,
            progress_callback=progress_callback,
            db_path=self._dedup_db_path(),
        )
        logger.info(
            "重复文件扫描完成: %s 共 %s 个文件 / %d 组重复 / 浪费 %d 字节",
            report.source_dir, report.stats.get("scanned_files", 0),
            report.total_groups, report.total_wasted_bytes,
        )
        return {
            "success": True,
            "source_dir": report.source_dir,
            "fingerprint_db": report.fingerprint_db,
            "generated_at": report.generated_at,
            "total_groups": report.total_groups,
            "total_duplicate_files": report.total_duplicate_files,
            "total_wasted_bytes": report.total_wasted_bytes,
            "stats": dict(report.stats),
            "groups": [group.to_dict() for group in report.groups],
            "report_text": report.to_text(),
        }

    def resolve_duplicates(self, report, action: str,
                           target_dir: str = None, dry_run: bool = True,
                           keep_rule: str = "shortest_path") -> Dict:
        """
        处理重复文件：每组保留一个，其余移动到 ``target_dir`` 或删除。

        参数:
            report: :meth:`find_duplicates` 的返回值（dict）或 ``dedup.DuplicateReport``
            action: ``"move"`` 或 ``"delete"``（也接受“移动 / 删除”等别名）
            target_dir: ``action="move"`` 时的目标目录（不存在会自动创建）
            dry_run: 是否为预览模式（**默认 True**，必须显式传 False 才真的动文件）
            keep_rule: 每组保留哪一个，见 ``dedup.resolve_duplicates`` 的 docstring
                （默认 ``shortest_path``：保留路径最短 / 最旧的那一份）

        返回:
            ``dedup.resolve_duplicates`` 的明细字典（可 JSON 序列化，含
            moved / deleted / skipped / failed 计数、字节数、逐文件 details 与
            summary_text）。

        注意:
            删除不可撤销，**二次确认由调用方（GUI / CLI）负责**；
            本方法只执行并返回明细，不做任何交互。
        """
        from core.dedup import DuplicateReport, resolve_duplicates as _resolve_duplicates

        if isinstance(report, dict):
            report_obj = DuplicateReport.from_dict(report)
        elif isinstance(report, DuplicateReport):
            report_obj = report
        else:
            raise TypeError(
                "report 必须是 BusinessService.find_duplicates() 的返回值或 DuplicateReport"
            )

        result = _resolve_duplicates(
            report_obj,
            action=action,
            target_dir=target_dir,
            dry_run=bool(dry_run),
            keep=keep_rule,
        )
        logger.info(
            "重复文件处理: action=%s dry_run=%s 移动=%d 删除=%d 跳过=%d 失败=%d",
            result.get("action"), result.get("dry_run"), result.get("moved"),
            result.get("deleted"), result.get("skipped"), result.get("failed"),
        )
        return result
