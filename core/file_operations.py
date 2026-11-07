"""
媒体文件操作模块
================

支持复制（copy）、移动（move）、符号链接（link）三种操作，以及同名文件的
跳过（skip）/ 覆盖（overwrite）/ 重命名（rename）三种处理策略。

跨平台要点：
* 覆盖目标文件时使用 ``os.replace``（Windows 与 Linux 都是原子覆盖），
  而不是 ``os.rename`` —— 后者在 Windows 上目标存在时会抛 ``FileExistsError``，
  旧代码因此让"覆盖"策略在 Windows 上永远失败。
* 创建符号链接前先探测权限（Windows 需要开发者模式或管理员），
  失败时给出可操作的提示，而不是一句 "Operation not permitted"。
* 文件名中的非法字符按 Windows + POSIX 的并集清洗，保证产物跨平台可用。
"""
import errno
import logging
import os
import shutil
from datetime import datetime, timedelta
from pathlib import Path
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


# --------------------------------------------------------------------------- #
# 安全文件操作原语（单进程与多进程共用）
#
# 全部遵循同一条原则：**绝不预先删除既有目标**。
# 旧实现跨盘移动时先 os.remove(target) 再 shutil.move，
# 一旦 move 失败（磁盘满/占用/进程被杀）旧目标已删、新文件未写完 —— 数据永久丢失。
# --------------------------------------------------------------------------- #
def is_cross_device_error(exc: OSError) -> bool:
    """
    判断 OSError 是否属于"跨磁盘/跨设备"。

    绝不能把所有 OSError 都当跨盘处理 —— 权限不足、目标被占用、
    磁盘满同样会抛 OSError，误判会走到危险的降级分支。
    """
    if getattr(exc, "errno", None) == errno.EXDEV:
        return True
    if getattr(exc, "winerror", None) == 17:  # ERROR_NOT_SAME_DEVICE
        return True
    message = str(exc).lower()
    return ("cross-device" in message or "not same disk drive" in message
            or "invalid cross-device" in message)


def is_same_file(source: str, target: str) -> bool:
    """
    判断源与目标是否指向**同一个文件**（而不只是路径长得像）。

    为什么必须先判这个再做任何写操作
    --------------------------------
    文件已经躺在正确位置时，继续执行操作有百害而无一利：

    * ``exist_action=rename``：目标"已存在"（其实是它自己），于是生成
      ``xxx (1).jpg`` 并 ``os.replace`` 过去 —— **文件被无端改名**，
      跑两次就变成 ``xxx (1) (1).jpg``；
    * ``exist_action=overwrite``：``os.replace(f, f)`` 在 Windows 上会
      **刷新 mtime**，等于白白破坏文件时间，与本程序"不动用户文件时间"的原则冲突；
    * 符号链接源：``os.replace`` 移动的是链接本身而不是内容。

    I/O 上同路径替换几乎不耗资源（只是元数据事务），所以这里拦它的理由
    不是省时间，而是**避免无意义的副作用**。

    判定顺序（成本从低到高）：
      1. 规范化路径字符串比较 —— 纯字符串运算，覆盖绝大多数情况；
      2. 目标不存在 → 不可能是同一个文件，直接返回；
      3. ``os.path.samefile`` 比较 inode/文件索引 —— 覆盖硬链接、符号链接、
         以及 ``D:\\a\\b`` 与 ``D:\\a\\.\\b`` 这类写法差异。
    """
    if not source or not target:
        return False

    # 1) 快速路径：规范化后的路径完全相同
    try:
        if os.path.normcase(os.path.abspath(source)) == os.path.normcase(os.path.abspath(target)):
            return True
    except (TypeError, ValueError):
        pass

    # 2) 目标不存在 → 两个路径必然指向不同对象
    if not os.path.exists(target):
        return False

    # 3) 真正比较文件身份（能识别硬链接/符号链接/写法差异）
    try:
        return os.path.samefile(source, target)
    except OSError:
        return False


def partial_path(target: str) -> str:
    """目标文件同目录下的临时文件名（同分区，保证 os.replace 原子）。"""
    return f"{target}.part"


def remove_quietly(path: str) -> None:
    """删除文件，忽略不存在/无权限等错误。"""
    try:
        if os.path.exists(path) or os.path.islink(path):
            os.remove(path)
    except OSError:
        pass


def _commit_temp(source: str, target: str, temp: str) -> None:
    """把 temp 原子替换为 target，并校验大小，避免半截文件被当成成功。"""
    source_size = os.path.getsize(source)
    temp_size = os.path.getsize(temp)
    if source_size != temp_size:
        raise OSError(f"文件大小校验失败（源 {source_size} 字节 / 临时 {temp_size} 字节）")
    os.replace(temp, target)


def copy_file_safely(source: str, target: str) -> None:
    """
    复制文件：先写 ``target.part`` 再原子替换。

    避免"目标被就地截断后失败"留下半个文件；目标已存在时旧内容在替换完成前始终完好。
    """
    temp = partial_path(target)
    try:
        shutil.copy2(source, temp)
        _commit_temp(source, target, temp)
    finally:
        remove_quietly(temp)


def move_file_safely(source: str, target: str) -> None:
    """
    移动文件，绝不预先删除已存在的目标。

    * 同分区：``os.replace`` 原子移动
    * 跨分区（EXDEV / WinError 17）：复制到 ``.part`` → 校验大小 → 原子替换 → 最后删源
    * 其它 OSError（权限、占用、磁盘满）直接抛出
    """
    try:
        os.replace(source, target)
        return
    except OSError as exc:
        if not is_cross_device_error(exc):
            raise

    logger.debug("跨设备移动，改用「复制 → 校验 → 原子替换 → 删源」: %s → %s", source, target)
    temp = partial_path(target)
    try:
        shutil.copy2(source, temp)
        _commit_temp(source, target, temp)
    finally:
        remove_quietly(temp)
    try:
        os.remove(source)
    except OSError as exc:
        logger.error("目标已写入但源文件删除失败 %s: %s", source, exc)
        raise


def link_file_safely(source: str, target: str) -> None:
    """
    创建符号链接（失败不回退为复制）。

    先在临时名字上建链接再原子替换，避免"旧文件已删、链接没建成"的数据丢失窗口。
    使用绝对源路径，避免链接随工作目录变化失效。
    """
    supported, hint = platform_utils.check_symlink_support()
    if not supported:
        raise OSError(f"当前环境无法创建符号链接。{hint}")

    temp = f"{target}.symlink"
    remove_quietly(temp)
    os.symlink(os.path.abspath(source), temp)
    try:
        os.replace(temp, target)
    except OSError:
        remove_quietly(temp)
        raise


def perform_file_operation(source: str, target: str, operation: str) -> None:
    """按操作类型执行一次文件操作（link / copy / move）。"""
    operation = normalize_operation(operation, DEFAULT_OPERATION)
    if operation == "copy":
        copy_file_safely(source, target)
    elif operation == "move":
        move_file_safely(source, target)
    elif operation == "link":
        link_file_safely(source, target)
    else:  # pragma: no cover - normalize_operation 已兜底
        raise ValueError(f"未知的操作类型: {operation}")


class MediaFileOperator:
    """媒体文件操作器"""

    # 这些文件是本程序自身的记录文件，绝不能被当作媒体文件搬运
    PROTECTED_FILENAMES = frozenset({
        "date_files.json",
        "unparsed_files.json",
        "processing_stats.json",
        "config.json",
        "patterns.json",
    })

    def __init__(self, detail_file: str, output_base: str, operation: str = DEFAULT_OPERATION,
                 config_manager=None):
        """
        初始化文件操作器

        参数:
            detail_file: 详细记录文件路径
            output_base: 输出基础目录
            operation: 操作类型 (link / copy / move)，本地化文案会被自动归一化
            config_manager: 配置管理器（可选）
        """
        self.detail_file = detail_file
        self.output_base = output_base
        self.operation = normalize_operation(operation, DEFAULT_OPERATION)
        self.config_manager = config_manager
        self.detail_config: Dict = {}
        self.progress_callback: Callable[[int, int, str], None] = None

        # 本次整理的布局变更报告：**只放内存**，由调用方决定是弹报告还是写日志。
        # 刻意不落盘 —— 差异化的对错判定是一次性的，不应永久保存。
        self.last_audit_report: Optional[Dict] = None


        # 受保护的记录文件 = 默认名字 + 用户在配置里自定义的名字。
        # 否则把 detail_file 改成 records.json 之后，它就会被当成媒体文件搬运。
        self.config_files = set(self.PROTECTED_FILENAMES)
        self.config_files.add(os.path.basename(str(detail_file)))
        if config_manager is not None:
            for key in ("detail_file", "error_file", "stats_file"):
                try:
                    name = config_manager.get("General", key)
                except Exception:  # noqa: BLE001
                    name = None
                if name:
                    self.config_files.add(os.path.basename(str(name)))

        self._load_detail_config()

    def set_progress_callback(self, callback: Callable[[int, int, str], None]):
        """
        设置进度回调函数

        参数:
            callback: 进度回调函数，接受(position, total, message)参数
        """
        self.progress_callback = callback

    def _load_detail_config(self):
        """加载详细记录配置（损坏时隔离并当作空记录，不阻断后续操作）。"""
        data, ok = safe_io.read_json_file(self.detail_file, default=None)
        if ok and isinstance(data, dict):
            self.detail_config = data
        else:
            self.detail_config = {}
            if Path(self.detail_file).exists():
                logger.error("详细记录文件无法解析: %s", self.detail_file)
            else:
                logger.warning("详细记录文件不存在: %s", self.detail_file)

    # ------------------------------------------------------------------ #
    # 目录结构
    # ------------------------------------------------------------------ #
    def _classification_level(self) -> str:
        """读取分类级别；没有配置管理器时安全退回 "day"。"""
        if self.config_manager is None:
            return "day"
        try:
            level = self.config_manager.get_classification_level()
        except Exception as exc:  # noqa: BLE001
            logger.warning("读取分类级别失败，使用 day: %s", exc)
            return "day"
        return level if level in ("year", "month", "day") else "day"

    def _date_limits(self) -> Tuple[datetime, datetime]:
        """
        本次允许的日期范围 ``[最早, 最晚]``（**按天**计算）。

        历史缺陷（勿回退）：
            这里曾用 ``max_year = current_year + (future_date_buffer_days // 365)``
            把"天"折算成"年"，与 :meth:`extractors.base.DateExtractor._is_valid_date`
            的按天判定完全不一致 —— 设 ``future_date_buffer_days=300`` 时被当成 0 年，
            设 365 天却把整个明年放行。同一份配置在"识别"和"执行"两个阶段的含义不同，
            结果就是提取器认为合法的日期，在执行时被"超出日期范围"静默跳过。

        现在两个阶段共用同一种口径：``[今年-max_years_past 年 1 月 1 日, 今天+缓冲天数]``。
        """
        max_years_past = 30
        buffer_days = 0
        if self.config_manager is not None:
            try:
                max_years_past = int(self.config_manager.get("General", "max_years_past", 30))
            except Exception as exc:  # noqa: BLE001
                logger.warning("读取 max_years_past 失败，使用默认 30: %s", exc)
            try:
                buffer_days = int(self.config_manager.get("General", "future_date_buffer_days", 0) or 0)
            except Exception as exc:  # noqa: BLE001
                logger.warning("读取 future_date_buffer_days 失败，使用默认 0: %s", exc)

        now = datetime.now()
        earliest = datetime(now.year - max(0, max_years_past), 1, 1)
        latest = now + timedelta(days=max(0, buffer_days))
        return earliest, latest

    @staticmethod
    def _parse_date_section(date_section: str) -> Optional[datetime]:
        """把 ``date_files.json`` 的日期键（``2024-5-1`` / ``2024-05-01``）解析成 datetime。"""
        text = str(date_section).strip()
        for fmt in ("%Y-%m-%d", "%Y-%m-%d ", "%Y-%m-%d 00:00:00"):
            try:
                return datetime.strptime(text, fmt)
            except ValueError:
                continue
        parts = text.split("-")
        if len(parts) >= 3:
            try:
                return datetime(int(parts[0]), int(parts[1]), int(parts[2]))
            except (ValueError, IndexError):
                return None
        return None

    def _create_folder_structure(self, date_str: str) -> str:
        """
        创建文件夹结构

        参数:
            date_str: 日期字符串 (YYYY-M-D / YYYY-MM-DD)

        返回:
            目标文件夹路径
        """
        date_obj = self._parse_date_section(date_str)

        if date_obj is None:
            target_dir = os.path.join(self.output_base, "UnknownDate")
            os.makedirs(target_dir, exist_ok=True)
            logger.warning("无法解析日期 %r，归入 UnknownDate", date_str)
            return target_dir

        # 超出"今天 + future_date_buffer_days"才算真正的未来日期。
        # 缓冲天数内的（相机时钟略快）应当正常归档，而不是被扔进 FutureDate。
        _earliest, latest = self._date_limits()
        if date_obj.date() > latest.date():
            target_dir = os.path.join(self.output_base, "FutureDate")
            os.makedirs(target_dir, exist_ok=True)
            logger.warning("检测到未来日期 %s，文件将放入 FutureDate（允许缓冲至 %s）",
                           date_str, latest.date())
            return target_dir

        level = self._classification_level()
        parts = [str(date_obj.year)]
        if level == "month":
            parts.append(str(date_obj.month))
        elif level == "day":
            parts.extend([str(date_obj.month), str(date_obj.day)])

        target_dir = os.path.join(self.output_base, *parts)
        os.makedirs(target_dir, exist_ok=True)
        return target_dir

    # ------------------------------------------------------------------ #
    # 单文件操作
    # ------------------------------------------------------------------ #
    def _resolve_target(self, target: str, exist_action: str) -> Tuple[str, str]:
        """
        根据同名处理策略解析最终目标路径。

        返回:
            (目标路径, 跳过原因)；跳过原因非空表示该文件被有意跳过（不是错误）
        """
        if not os.path.exists(target):
            return target, ""

        if exist_action == "skip":
            return target, "目标文件已存在，跳过 / Target exists, skipped"
        if exist_action == "overwrite":
            return target, ""
        if exist_action == "rename":
            return str(platform_utils.unique_path(target)), ""
        return target, f"未知的同名文件处理方式 / Unknown exist action: {exist_action}"

    def _perform_file_operation(self, source: str, target: str,
                                exist_action: str = DEFAULT_EXIST_ACTION) -> Tuple[str, str]:
        """
        执行单个文件操作

        参数:
            source: 源文件路径
            target: 目标文件路径
            exist_action: 同名文件处理方式 (skip / overwrite / rename)

        返回:
            (状态, 消息)，状态取值 ``success`` / ``skipped`` / ``failed``
        """
        exist_action = normalize_exist_action(exist_action, DEFAULT_EXIST_ACTION)

        if not os.path.exists(source):
            return "failed", f"源文件不存在 / Source file not exist: {source}"

        target_filename = os.path.basename(target)
        if target_filename in self.config_files:
            return "skipped", f"跳过配置文件 / Skipped config file: {target_filename}"

        # ✅ 目标恰好是"同名目录"时，shutil.move 会把文件塞进这个目录里并返回成功，
        #    文件实际位置错误却没有任何提示。必须先挡住。
        if os.path.isdir(target):
            return "failed", f"目标路径是目录，已跳过 / Target is a directory: {target}"

        # ✅ 源与目标是同一个文件 → 文件已经在正确位置，不做任何操作。
        #    必须在 _resolve_target **之前**判断：否则 overwrite 会刷新 mtime，
        #    rename 会把文件改成 "xxx (1).jpg"（跑两次变 "(1) (1)"）。
        #    进度条上这会表现为"这一段突然加快"——因为本来就不该有任何工作。
        if is_same_file(source, target):
            return "skipped", (f"已在正确位置，无需操作 / Already in place: "
                               f"{os.path.basename(source)}")

        target, skip_reason = self._resolve_target(target, exist_action)
        if skip_reason:
            return "skipped", f"{skip_reason}: {target}"

        try:
            if self.operation == "copy":
                copy_file_safely(source, target)
            elif self.operation == "move":
                move_file_safely(source, target)
            elif self.operation == "link":
                link_file_safely(source, target)
            else:  # 理论上不可达：__init__ 已归一化
                return "failed", f"未知的操作类型 / Unknown operation: {self.operation}"
        except Exception as exc:  # noqa: BLE001 - 单个文件失败不应中断整批
            logger.error("文件操作失败 %s → %s: %s", source, target, exc)
            return "failed", f"操作失败 / Failed: {exc}"

        return "success", f"成功 / Success: {target}"

    # ------------------------------------------------------------------ #
    # 批量执行
    # ------------------------------------------------------------------ #
    def execute(self, exist_action: str = DEFAULT_EXIST_ACTION) -> Dict[str, List[str]]:
        """
        按 date_files.json 中的记录批量执行文件操作

        参数:
            exist_action: 同名文件处理方式

        返回:
            操作结果统计 {"success": [...], "failed": [...], "skipped": [...]}
        """
        exist_action = normalize_exist_action(exist_action, DEFAULT_EXIST_ACTION)
        logger.info("开始执行文件操作: %s（同名策略: %s）", self.operation, exist_action)

        # 读取日期范围限制（按天计算，与提取器的判定口径保持一致）
        earliest, latest = self._date_limits()
        logger.info("✅ 日期范围限制: [%s, %s]", earliest.date(), latest.date())

        
        # 结果统计
        results = {
            "success": [],
            "failed": [],
            "skipped": []
        }

        # 获取所有文件记录
        file_records = []
        skipped_out_of_range = 0  # ✅ 统计因超出日期范围而跳过的文件
        
        if "files" in self.detail_config:
            for date_section, files in self.detail_config["files"].items():
                # ✅ 检查日期是否在允许范围内（按完整日期比较，不再只看年份）
                parsed = self._parse_date_section(date_section)
                if parsed is None:
                    logger.warning("解析日期节失败，跳过: %s", date_section)
                    continue
                if not (earliest <= parsed <= latest):
                    logger.warning("⚠️ 跳过超出日期范围的文件组: %s (%d 个文件)",
                                   date_section, len(files))
                    skipped_out_of_range += len(files)
                    continue  # 跳过这个日期组的所有文件

                for filename, record in files.items():
                    # 解析记录，获取文件路径和提取器名称（仅支持新格式）
                    if isinstance(record, dict):
                        # 新格式：包含path和extractor字段
                        file_path = record.get("path", "")
                        extractor_name = record.get("extractor", "Unknown")
                        # 只有当文件路径有效时才添加到处理列表
                        if file_path:
                            file_records.append((date_section, filename, file_path, extractor_name))

        total_files = len(file_records)
        logger.info(f"找到 {total_files} 个文件记录（已跳过 {skipped_out_of_range} 个超出日期范围的文件）")

        if total_files == 0:
            logger.info("没有文件需要处理")
            return results

        # 处理每个文件
        level = self._classification_level()
        audit_records: List[layout_audit.ChangeRecord] = []
        for i, (date_section, filename, file_path, extractor_name) in enumerate(file_records):
            try:
                target_dir = self._create_folder_structure(date_section)
                # 目标文件名同样需要清洗，避免源文件名带非法字符导致跨平台失败
                safe_filename = platform_utils.sanitize_filename(filename)
                target_path = os.path.join(target_dir, safe_filename)

                status, message = self._perform_file_operation(file_path, target_path, exist_action)
                results[status].append(f"{filename} ({extractor_name}): {message}")
                audit_records.append(self._build_audit_record(
                    file_path, target_dir, date_section, extractor_name, status, level))
            except Exception as e:
                logger.error("处理文件 %s 时出错: %s", filename, e)
                results["failed"].append(f"{filename}: 处理出错 / Processing error: {e}")
                audit_records.append(self._build_audit_record(
                    file_path, None, date_section, extractor_name,
                    "failed", level, note=str(e)))

            # 更新进度（每 10 个文件或最后一个）
            if self.progress_callback and ((i + 1) % 10 == 0 or i == total_files - 1):
                self.progress_callback(i + 1, total_files, f"已处理 {i + 1}/{total_files} 个文件")

        self._write_audit(audit_records, level)

        logger.info(
            "操作完成: 成功 %d / 跳过 %d / 失败 %d",
            len(results["success"]), len(results["skipped"]), len(results["failed"]),
        )
        return results

    # ------------------------------------------------------------------ #
    # 日期 / 路径变更审计
    # ------------------------------------------------------------------ #
    def _build_audit_record(self, file_path: str, target_dir: Optional[str],
                            date_section: str, extractor_name: str,
                            status: str, level: str,
                            note: str = "") -> "layout_audit.ChangeRecord":
        """
        记录"原路径 → 现路径 / 原日期 → 现日期"，并判定旧分类是对是错。

        旧日期直接从 file_path 的目录结构解析（2023/2023-05/2023-05-01），
        无需额外读取文件，所以即使 EXIF 不可用也能留下可追溯的结论。
        """
        truth = None
        if hasattr(self, "_truth_resolver"):
            try:
                truth = self._truth_resolver(file_path)
            except Exception as exc:  # noqa: BLE001 - 真值探测失败不影响整理
                logger.debug("探测真值日期失败 %s: %s", file_path, exc)

        return layout_audit.build_record(
            path=file_path,
            new_date=date_section,
            target_dir=target_dir,
            extractor=extractor_name,
            operation=self.operation,
            status=status,
            note=note,
            new_level=level,
            truth_date=truth,
        )

    def set_truth_resolver(self, resolver) -> None:
        """
        注入"真值日期"探测器（通常是 EXIF 读取函数）。

        有了它，审计不仅能说"日期变了"，还能说"这次是纠正还是改错"。
        """
        self._truth_resolver = resolver

    def _write_audit(self, records: List["layout_audit.ChangeRecord"], level: str) -> None:
        """
        汇总本次布局变更并**写进日志**（不落盘、不建文件）。

        差异化对错判定只对这一次整理有意义，所以只存在于内存与日志里，
        由 GUI 决定是否展示给用户。
        """
        if not records:
            return
        try:
            report = layout_audit.build_report(records)
            report["layout_level"] = level
            report["operation"] = self.operation
            report["output_base"] = self.output_base
            self.last_audit_report = report
            verdicts = report["summary"]["verdicts"]
            logger.info(
                "布局变更: 未变 %d / 被改写 %d / 旧日期未知 %d",
                verdicts["same"], verdicts["relocated"], verdicts["unknown"],
            )
            # 明细进日志，便于事后在日志文件里核对（这是"日志"而非"永久记录"）
            for line in layout_audit.render_report_text(report).splitlines():
                logger.debug("[layout-audit] %s", line)
        except Exception as exc:  # noqa: BLE001 - 审计是附加能力，不能拖垮整理
            logger.error("汇总布局变更失败: %s", exc)


    def generate_report(self, results: Dict[str, List[str]]) -> str:
        """
        生成操作报告
        
        参数:
            results: 操作结果统计
            
        返回:
            报告文本
        """
        total_success = len(results["success"])
        total_failed = len(results["failed"])
        total_skipped = len(results["skipped"])
        total_processed = total_success + total_failed + total_skipped

        report_lines = [
            "=" * 50,
            "媒体文件操作报告 / Media File Operation Report",
            "=" * 50,
            f"操作类型 / Operation Type: {self.operation}",
            f"输出目录 / Output Directory: {self.output_base}",
            "-" * 50,
            f"总处理文件数 / Total Processed Files: {total_processed}",
            f"成功 / Success: {total_success}",
            f"失败 / Failed: {total_failed}",
            f"跳过 / Skipped: {total_skipped}",
            "-" * 50,
        ]

        # 添加详细结果（限制显示数量以避免报告过长）
        if results["success"]:
            report_lines.append("成功文件 / Success Files:")
            for item in results["success"][:20]:  # 限制显示前20个
                report_lines.append(f"  {item}")
            if total_success > 20:
                report_lines.append(f"  ... 还有 {total_success - 20} 个文件 / and {total_success - 20} more files")

        if results["failed"]:
            report_lines.append("失败文件 / Failed Files:")
            for item in results["failed"][:20]:  # 限制显示前20个
                report_lines.append(f"  {item}")
            if total_failed > 20:
                report_lines.append(f"  ... 还有 {total_failed - 20} 个文件 / and {total_failed - 20} more files")

        if results["skipped"]:
            report_lines.append("跳过文件 / Skipped Files:")
            for item in results["skipped"][:20]:  # 限制显示前20个
                report_lines.append(f"  {item}")
            if total_skipped > 20:
                report_lines.append(f"  ... 还有 {total_skipped - 20} 个文件 / and {total_skipped - 20} more files")

        report_lines.append("=" * 50)

        return "\n".join(report_lines)