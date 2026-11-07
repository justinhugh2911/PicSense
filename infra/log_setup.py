"""
日志与全局异常兜底
==================

原来的项目在每个模块里调用 ``logging.basicConfig(level=logging.INFO)``：

* 谁最后导入谁说了算，日志级别互相覆盖；
* 只输出到 stderr，打包成 GUI 程序后用户完全看不到任何错误信息；
* 未捕获异常只会打印到控制台然后进程消失，用户拿不到任何线索。

本模块统一解决这三件事：

1. ``setup_logging()`` —— 只在入口调用一次，同时输出到**文件**与 stderr，
   文件按大小滚动，日志目录不可写时自动退回到用户缓存目录。
2. ``install_excepthook()`` —— 捕获主线程 / 子线程的未处理异常，
   写入日志并弹窗提示（若 Qt 可用），避免程序"静默消失"。
3. ``get_log_file()`` —— 让"关于/诊断"界面能告诉用户日志在哪里。
"""

from __future__ import annotations

import logging
import logging.handlers
import os
import sys
import threading
import time
import traceback
from pathlib import Path
from typing import Optional

from infra.platform_utils import app_dir, platform_name, writable_dir

LOG_FILE_NAME = "app.log"
_MAX_BYTES = 2 * 1024 * 1024  # 2 MB
_BACKUP_COUNT = 3
_LOG_FORMAT = "%(asctime)s [%(levelname)-8s] %(name)s: %(message)s"
_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"

_configured = False
_log_file_path: Optional[Path] = None


def get_log_file() -> Optional[Path]:
    """返回当前日志文件路径（未初始化时返回 None）。"""
    return _log_file_path


def purge_old_logs(
    directory: Optional[Path] = None,
    max_days: int = 30,
    max_total_bytes: int = 20 * 1024 * 1024,
) -> dict:
    """
    清理过期的历史日志。

    两条规则同时生效，任一命中即删除（都是"防无限增长"的保险）：

    1. **按时间**：修改时间早于 ``max_days`` 天的 ``*.log*`` 文件；
    2. **按体积**：整个 logs 目录超过 ``max_total_bytes`` 时，
       从**最旧**的开始删，直到降到阈值以下。

    只处理本程序自己产生的日志（``app.log`` 及其滚动副本 ``app.log.1`` 等），
    不会误删用户放在同一目录里的其它文件。

    参数:
        directory: 日志目录；默认取当前日志文件所在目录
        max_days: 保留天数（<=0 表示不按时间清理）
        max_total_bytes: 目录内日志总大小上限（<=0 表示不按体积清理）

    返回:
        ``{"deleted": [...], "freed_bytes": N, "kept": N}``
    """
    if directory is None:
        if _log_file_path is not None:
            directory = _log_file_path.parent
        else:
            directory = app_dir() / "logs"
    directory = Path(directory)

    result = {"deleted": [], "freed_bytes": 0, "kept": 0}
    if not directory.is_dir():
        return result

    # 只认 app.log / app.log.1 / app.log.2 ... （以及带 .gz 的滚动副本）
    candidates = [
        p for p in directory.iterdir()
        if p.is_file() and p.name.startswith(LOG_FILE_NAME)
    ]
    if not candidates:
        return result

    # 当前正在写入的文件绝不能被删（Windows 上也删不掉）
    active = _log_file_path
    now = time.time()

    def _is_active(path: Path) -> bool:
        if active is None:
            return False
        try:
            return os.path.samefile(path, active)
        except OSError:
            return path.name == LOG_FILE_NAME

    deleted = []

    # ---- 规则 1：按时间 ----
    if max_days > 0:
        cutoff = now - max_days * 86400
        for path in candidates:
            if _is_active(path):
                continue
            try:
                if path.stat().st_mtime < cutoff:
                    size = path.stat().st_size
                    path.unlink()
                    result["deleted"].append(path.name)
                    result["freed_bytes"] += size
                    deleted.append(path)
            except OSError:
                continue

    # ---- 规则 2：按总体积 ----
    if max_total_bytes > 0:
        remaining = [p for p in candidates if p not in deleted and p.exists()]
        total = 0
        stat_list = []
        for path in remaining:
            try:
                st = path.stat()
            except OSError:
                continue
            total += st.st_size
            stat_list.append((st.st_mtime, path, st.st_size))

        if total > max_total_bytes:
            # 从最旧的开始删，跳过正在写入的那个
            stat_list.sort(key=lambda item: item[0])
            for _mtime, path, size in stat_list:
                if total <= max_total_bytes:
                    break
                if _is_active(path):
                    continue
                try:
                    path.unlink()
                    total -= size
                    result["deleted"].append(path.name)
                    result["freed_bytes"] += size
                except OSError:
                    continue

    result["kept"] = len([p for p in candidates if p.exists()])
    return result


def setup_logging(
    log_dir: Optional[str | Path] = None,
    level: int = logging.INFO,
    console: bool = True,
    max_days: int = 30,
    max_total_bytes: int = 20 * 1024 * 1024,
) -> Path:
    """
    初始化根日志器（幂等：重复调用直接返回已有日志路径）。

    参数:
        log_dir: 日志目录；默认"程序目录/logs"，不可写时退回用户缓存目录
        level:   日志级别
        console: 是否同时输出到 stderr（打包为无控制台程序时会被忽略）
        max_days: 历史日志保留天数（<=0 关闭按时间清理）
        max_total_bytes: 日志目录总大小上限（<=0 关闭按体积清理）

    返回:
        日志文件路径
    """
    global _configured, _log_file_path
    if _configured and _log_file_path is not None:
        return _log_file_path

    preferred = Path(log_dir) if log_dir else app_dir() / "logs"
    directory = writable_dir(preferred)
    directory.mkdir(parents=True, exist_ok=True)
    log_path = directory / LOG_FILE_NAME

    # 启动时先清理一次历史日志（放在打开新文件之前，避免删到正在写的那个）
    _log_file_path = log_path
    try:
        cleanup = purge_old_logs(directory, max_days=max_days,
                                 max_total_bytes=max_total_bytes)
        if cleanup["deleted"]:
            print(f"[INFO] 已清理 {len(cleanup['deleted'])} 个历史日志，"
                  f"释放 {cleanup['freed_bytes'] / 1024 / 1024:.1f} MB",
                  file=sys.stderr)
    except Exception:  # noqa: BLE001 - 清理失败绝不能影响启动
        pass

    root = logging.getLogger()
    root.setLevel(level)
    # 清掉 basicConfig 或上一次调用留下的 handler，避免重复输出
    for handler in list(root.handlers):
        root.removeHandler(handler)

    formatter = logging.Formatter(_LOG_FORMAT, datefmt=_DATE_FORMAT)

    try:
        file_handler = logging.handlers.RotatingFileHandler(
            str(log_path),
            maxBytes=_MAX_BYTES,
            backupCount=_BACKUP_COUNT,
            encoding="utf-8",
            delay=False,
        )
        file_handler.setFormatter(formatter)
        file_handler.setLevel(level)
        root.addHandler(file_handler)
    except OSError as exc:  # 磁盘满 / 权限不足：仍然让程序继续跑
        log_path = Path("<无法写入日志文件>")
        print(f"[WARN] 无法创建日志文件: {exc}", file=sys.stderr)

    if console and sys.stderr is not None:
        # Windows 控制台默认是 cp936(GBK)：日志里只要出现一个 GBK 不支持的字符
        # （✅、emoji、日文等），StreamHandler 就会抛 UnicodeEncodeError 并打印
        # "--- Logging error ---" 噪声。这里把 stderr 的错误策略改成反斜杠转义，
        # 编码不出来的字符不会让日志系统崩掉。
        try:
            sys.stderr.reconfigure(errors="backslashreplace")  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001 - 老 Python / 被替换过的 stderr
            pass
        stream_handler = logging.StreamHandler(stream=sys.stderr)
        stream_handler.setFormatter(formatter)
        stream_handler.setLevel(level)
        root.addHandler(stream_handler)

    # 第三方库的噪声日志压到 WARNING
    for noisy in ("PIL", "PIL.Image", "hachoir", "mutagen", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    _configured = True
    _log_file_path = log_path if log_path.is_absolute() else None
    logging.getLogger(__name__).info(
        "日志初始化完成 | 平台=%s | 日志文件=%s", platform_name(), _log_file_path or log_path
    )
    return log_path


def install_excepthook(show_dialog: bool = True, parent=None) -> None:
    """
    安装全局异常钩子。

    * 主线程未捕获异常：写日志 + （可选）弹窗
    * 子线程未捕获异常：写日志（threading.excepthook）

    弹窗只做最低限度的事情，任何 Qt 异常都被吞掉，避免"异常处理器自己抛异常"的死循环。
    """
    logger = logging.getLogger("uncaught")

    def _report(exc_type, exc_value, exc_tb, source: str) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            return
        text = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        logger.error("未捕获异常（%s）:\n%s", source, text)

        if not show_dialog:
            return
        try:
            from PySide6.QtWidgets import QApplication, QMessageBox

            if QApplication.instance() is None:
                return
            log_hint = f"\n\n详细日志：{_log_file_path}" if _log_file_path else ""
            message = QMessageBox(parent)
            message.setIcon(QMessageBox.Icon.Critical)
            message.setWindowTitle("程序错误")
            message.setText(f"发生未处理的错误：\n{exc_type.__name__}: {exc_value}")
            message.setInformativeText(f"程序可能无法继续正常工作。{log_hint}")
            message.setDetailedText(text)
            message.setStandardButtons(QMessageBox.StandardButton.Ok)
            message.exec()
        except Exception:  # noqa: BLE001 - 弹窗失败绝不能影响日志记录
            logger.debug("异常弹窗显示失败", exc_info=True)

    def _main_hook(exc_type, exc_value, exc_tb):
        _report(exc_type, exc_value, exc_tb, "main")

    def _thread_hook(args):
        if args.exc_type is SystemExit:
            return
        _report(args.exc_type, args.exc_value, args.exc_traceback, f"thread:{args.thread.name if args.thread else '?'}")

    sys.excepthook = _main_hook
    threading.excepthook = _thread_hook
