"""
多进程文件操作器
================

用于批量移动 / 复制 / 链接文件，以及把"无法识别日期的失败文件"集中搬运。

与旧的实现相比修复了这些问题（勿回退）：

* **链接语义统一**：旧实现先 ``os.link`` 建硬链接、失败才退回符号链接，
  与单进程路径（``file_ops``，只建符号链接）行为不一致 —— 用户在不同路径下
  会得到"共享 inode 的硬链接"或"移动源文件就断掉的软链接"两种截然不同的结果。
  现在只保留一份实现（``file_ops.link_file_safely``，符号链接）。
* **路径反斜杠强转**：旧的 ``source_path.replace('\\\\', '/')`` 在 Linux 上会把
  合法文件名 ``a\\b.jpg`` 变成两级路径，导致文件被静默跳过。
* **同名目录陷阱**：目标恰好是同名目录时 ``shutil.move`` 会把文件塞进目录里
  却返回成功，文件实际落错位置。
* **跨盘移动丢数据**：统一走 ``file_ops.move_file_safely``（复制到 .part →
  校验 → 原子替换 → 才删源），不再预先删除既有目标。
* **进程池异常后整体重跑**：旧实现回退单进程时用的是**全量**列表，
  已完成的批次会被重复执行（copy 产生重复文件）。现在只重试剩余批次。
* **返回明细**：``move_failed_files`` 会返回每条文件的结果，
  上层据此只删除真正搬走的记录。
"""

from __future__ import annotations

import logging
import multiprocessing as mp
import os
import time
from typing import Callable, Dict, List, Tuple

from infra import platform_utils
from core.file_operations import perform_file_operation
from infra.operations import normalize_operation

logger = logging.getLogger(__name__)

#: 单个文件的操作结果：(文件名, 状态, 说明)
FileDetail = Tuple[str, str, str]


def _prepare_target(source: str, target: str) -> Tuple[str, str]:
    """
    检查并准备目标路径。

    返回:
        (状态, 说明)：状态为空字符串表示可以继续；``skipped``/``failed`` 表示应记录并跳过
    """
    if not os.path.exists(source):
        return "skipped", "源文件不存在"
    if os.path.isdir(target):
        # shutil.move 会把文件塞进这个目录里，且返回成功 —— 必须提前挡住
        return "failed", "目标路径是目录"
    try:
        parent = os.path.dirname(target)
        if parent:
            os.makedirs(parent, exist_ok=True)
    except OSError as exc:
        return "failed", f"无法创建目标目录: {exc}"
    return "", ""


def _apply_one(op: Dict, operation_type: str) -> FileDetail:
    """执行单个文件操作，返回 (文件名, 状态, 说明)。"""
    source = op["source"]
    target = op["target"]
    filename = op.get("filename") or os.path.basename(source)

    # ✅ 用显式状态码，不再靠"消息里有没有'不存在'字样"猜分类
    status, reason = _prepare_target(source, target)
    if status:
        return filename, status, reason

    try:
        perform_file_operation(source, target, operation_type)
        return filename, "success", ""
    except Exception as exc:  # noqa: BLE001 - 单文件失败不影响整批
        logger.error("文件操作失败: %s -> %s: %s", source, target, exc)
        return filename, "failed", str(exc)


def _worker_move_copy_link_batch(args: Tuple[List[Dict], str, int]) -> Dict:
    """
    工作进程：批量执行文件操作。

    返回:
        {'batch_index': int, 'success': int, 'failed': int, 'skipped': int,
         'details': [(文件名, 状态, 说明), ...]}

    ``batch_index`` 必须回传：父进程用 ``imap_unordered`` 收集结果，
    完成顺序与提交顺序不同，旧实现用"已收到几条结果"当作批次号，
    进程池中途出错时会把已经做完的批次当没做，重试时重复搬运文件。
    """
    file_ops_batch, operation_type, batch_index = args
    result = {"batch_index": batch_index, "success": 0, "failed": 0, "skipped": 0, "details": []}

    for op in file_ops_batch:
        filename, status, message = _apply_one(op, operation_type)
        result[status] += 1
        result["details"].append((filename, status, message))

    return result


class MultiprocessFileOperator:
    """
    多进程文件操作器。

    文件数量少或进程数为 1 时自动走单进程，避免 Windows 上 spawn 的固定开销。
    """

    #: I/O 密集型任务的实际并行上限（开满核只会互相抢磁盘，还容易触发共享盘限流）
    MAX_USEFUL_PROCESSES = 4

    def __init__(self, num_processes: int = None, batch_size: int = 100,
                 progress_callback: Callable[[int, int, str], None] = None):
        cpu = mp.cpu_count() or 1
        if num_processes is None or int(num_processes) <= 0:
            self.num_processes = min(self.MAX_USEFUL_PROCESSES, cpu)
        else:
            self.num_processes = max(1, min(int(num_processes), cpu))
        self.batch_size = max(1, int(batch_size or 100))
        self.progress_callback = progress_callback
        logger.info("多进程文件操作器: %d 个进程, 批次 %d", self.num_processes, self.batch_size)

    # ------------------------------------------------------------------ #
    # 公共入口
    # ------------------------------------------------------------------ #


    def move_failed_files(self, failed_files_dict: Dict[str, dict],
                          target_folder: str, description: str = "移动失败文件") -> Dict:
        """
        移动失败文件到指定文件夹。

        参数:
            failed_files_dict: {filename: {'path': str, ...}, ...}
            target_folder: 目标文件夹

        返回:
            {'success': int, 'failed': int, 'skipped': int, 'details': [...]}
        """
        if not failed_files_dict:
            logger.info("没有失败文件需要移动")
            return {"success": 0, "failed": 0, "skipped": 0, "details": []}

        try:
            os.makedirs(target_folder, exist_ok=True)
        except OSError as exc:
            logger.error("无法创建目标文件夹 %s: %s", target_folder, exc)
            return {"success": 0, "failed": len(failed_files_dict), "skipped": 0, "details": []}

        used_names = set()
        file_list: List[Tuple[str, str]] = []
        for filename, info in failed_files_dict.items():
            source_path = info.get("path", "") if isinstance(info, dict) else str(info)
            if not source_path:
                continue
            # 用 normpath 而不是把反斜杠换成斜杠：Linux 上反斜杠是合法文件名字符
            source_path = os.path.normpath(source_path)
            if not os.path.exists(source_path):
                logger.warning("文件不存在，跳过: %s", source_path)
                continue

            safe_name = platform_utils.sanitize_filename(filename)
            target_path = os.path.join(target_folder, safe_name)
            if target_path in used_names or os.path.exists(target_path):
                target_path = str(platform_utils.unique_path(target_path))
            used_names.add(target_path)
            file_list.append((source_path, target_path))

        if not file_list:
            logger.info("没有有效的文件需要移动")
            return {"success": 0, "failed": 0, "skipped": 0, "details": []}

        return self._execute_operation(file_list, "move", description)

    # ------------------------------------------------------------------ #
    # 执行
    # ------------------------------------------------------------------ #
    def _execute_operation(self, file_list: List[Tuple[str, str]],
                           operation_type: str, description: str) -> Dict:
        operation_type = normalize_operation(operation_type, "move")
        empty = {"success": 0, "failed": 0, "skipped": 0, "details": []}
        if not file_list:
            logger.info("没有文件需要%s", description)
            return empty

        total_files = len(file_list)
        start_time = time.time()
        logger.info("开始%s: %d 个文件", description, total_files)

        file_ops = [
            {"source": source, "target": target, "filename": os.path.basename(source)}
            for source, target in file_list
        ]

        # 文件少 / 单进程：直接串行，避免进程池开销
        if self.num_processes == 1 or total_files <= self.batch_size:
            logger.info("使用单进程模式处理 %d 个文件", total_files)
            return self._execute_single_process(file_ops, operation_type, description, start_time)

        batches = [file_ops[i:i + self.batch_size] for i in range(0, total_files, self.batch_size)]
        tasks = [(batch, operation_type, idx) for idx, batch in enumerate(batches)]

        results: List[Dict] = []
        completed = set()                  # 已完成的**批次下标**（由 worker 回传）
        remaining: List[int] = []          # 尚未完成的批次下标

        pool = mp.Pool(processes=self.num_processes)
        try:
            for batch_result in pool.imap_unordered(_worker_move_copy_link_batch, tasks):
                results.append(batch_result)
                completed.add(batch_result.get("batch_index", -1))
                self._report_progress(results, description, total_files)
        except Exception as exc:  # noqa: BLE001
            logger.error("进程池执行失败: %s", exc)
            remaining = [idx for idx in range(len(tasks)) if idx not in completed]
        finally:
            pool.terminate()
            pool.join()

        # 只重试**尚未完成**的批次，绝不重跑已完成的那些
        # （旧实现用全量列表回退单进程：copy 会产生重复文件，move 会变成"源不存在"）
        if remaining:
            logger.warning("有 %d/%d 个批次未完成，改用单进程重试", len(remaining), len(tasks))
            retry_ops = [op for idx in remaining for op in tasks[idx][0]]
            retry_result = self._execute_single_process(
                retry_ops, operation_type, f"{description}(重试)", time.time()
            )
            results.append({"success": retry_result["success"],
                            "failed": retry_result["failed"],
                            "skipped": retry_result["skipped"],
                            "details": retry_result.get("details", [])})

        final = {
            "success": sum(r.get("success", 0) for r in results),
            "failed": sum(r.get("failed", 0) for r in results),
            "skipped": sum(r.get("skipped", 0) for r in results),
            "details": [d for r in results for d in r.get("details", [])],
        }
        logger.info("%s完成: 成功 %d / 失败 %d / 跳过 %d, 耗时 %.2fs",
                    description, final["success"], final["failed"], final["skipped"],
                    time.time() - start_time)
        return final

    def _execute_single_process(self, file_ops: List[Dict], operation_type: str,
                                description: str, start_time: float) -> Dict:
        """单进程串行执行（小批量时更快，也作为进程池失败的兜底）。"""
        result = {"success": 0, "failed": 0, "skipped": 0, "details": []}
        total_files = len(file_ops)

        for index, op in enumerate(file_ops):
            filename, status, message = _apply_one(op, operation_type)
            result[status] += 1
            result["details"].append((filename, status, message))

            if self.progress_callback:
                try:
                    processed = result["success"] + result["failed"] + result["skipped"]
                    self.progress_callback(processed, total_files, f"{description}: {processed}/{total_files}")
                except Exception as exc:  # noqa: BLE001
                    logger.warning("进度回调出错（已忽略）: %s", exc)

            if (index + 1) % 100 == 0 or (index + 1) == total_files:
                logger.debug("已处理 %d/%d 个文件", index + 1, total_files)

        logger.info("%s完成（单进程）: 成功 %d / 失败 %d / 跳过 %d, 耗时 %.2fs",
                    description, result["success"], result["failed"], result["skipped"],
                    time.time() - start_time)
        return result

    def _report_progress(self, results: List[Dict], description: str, total_files: int) -> None:
        """上报进度；回调异常不能影响结果。"""
        if not self.progress_callback:
            return
        try:
            processed = sum(r.get("success", 0) + r.get("failed", 0) + r.get("skipped", 0)
                            for r in results)
            self.progress_callback(processed, total_files, f"{description}: {processed}/{total_files}")
        except Exception as exc:  # noqa: BLE001
            logger.warning("进度回调出错（已忽略）: %s", exc)
