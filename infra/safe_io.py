"""
安全的文件读写工具
==================

项目里所有"配置类 / 记录类"JSON 都是程序的真实数据（分析结果、失败清单、统计），
一旦写入过程中断电/崩溃，原文件就会被截断成非法 JSON，下次启动直接丢数据。

本模块提供两个保证：
1. **原子写入**：先写同目录临时文件 → fsync → ``os.replace`` 覆盖，
   读者要么看到旧文件，要么看到完整的新文件，绝不会看到半个文件。
2. **损坏可恢复**：读取失败时把坏文件改名为 ``*.corrupt-时间戳`` 保留证据，
   再返回默认值，避免"一次崩溃永久损坏"。

Windows 与 Linux 上的 ``os.replace`` 都是原子操作（同分区内），
因此临时文件必须与目标文件在同一个目录。
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Optional, Tuple

logger = logging.getLogger(__name__)

DEFAULT_JSON_INDENT = 4


def ensure_dir(path: str | os.PathLike) -> Path:
    """创建目录（已存在则忽略），返回 Path。"""
    directory = Path(path)
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def _fsync_dir(directory: Path) -> None:
    """把目录项的变更刷到磁盘（POSIX 有效；Windows 上忽略）。"""
    if os.name == "nt":
        return
    try:
        fd = os.open(str(directory), os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:  # 部分文件系统不支持
        pass
    finally:
        os.close(fd)


def atomic_write_text(path: str | os.PathLike, text: str, encoding: str = "utf-8") -> Path:
    """
    原子写入文本文件。

    实现：同目录临时文件 → 写入 → flush + fsync → ``os.replace``。
    失败时删除临时文件并把原始异常抛给调用方。
    """
    target = Path(path)
    ensure_dir(target.parent)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding=encoding, newline="") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target)
        _fsync_dir(target.parent)
        return target
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def atomic_write_json(
    path: str | os.PathLike,
    data: Any,
    indent: int = DEFAULT_JSON_INDENT,
    ensure_ascii: bool = False,
) -> Path:
    """原子写入 JSON（UTF-8，默认不转义中文）。"""
    payload = json.dumps(data, ensure_ascii=ensure_ascii, indent=indent)
    return atomic_write_text(path, payload, encoding="utf-8")


def quarantine_file(path: str | os.PathLike) -> Optional[Path]:
    """
    把损坏/无法解析的文件改名保留（``name.corrupt-20260101_120000``）。

    返回新路径；文件不存在或改名失败返回 None。
    """
    source = Path(path)
    if not source.exists():
        return None
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    index = 0
    while True:
        suffix = f".corrupt-{stamp}" if index == 0 else f".corrupt-{stamp}-{index}"
        candidate = source.with_name(source.name + suffix)
        if not candidate.exists():
            break
        index += 1
    try:
        shutil.move(str(source), str(candidate))
        logger.warning("已隔离损坏文件: %s → %s", source, candidate)
        return candidate
    except OSError as exc:
        logger.error("隔离损坏文件失败 %s: %s", source, exc)
        return None


def read_json_file(
    path: str | os.PathLike,
    default: Any = None,
    quarantine_on_error: bool = True,
    retries: int = 3,
) -> Tuple[Any, bool]:
    """
    读取 JSON 文件。

    返回:
        (数据, 是否从文件成功读取)
        - 文件不存在 → (default, False)
        - 解析失败 → 隔离坏文件后返回 (default, False)

    ``retries`` 用于规避 Windows 上"文件正被另一个进程写入"的瞬时锁，
    每次重试间隔 0.15s。
    """
    target = Path(path)
    if not target.exists():
        return default, False

    last_error: Optional[BaseException] = None
    for attempt in range(max(1, retries)):
        try:
            with open(target, "r", encoding="utf-8") as handle:
                content = handle.read()
            if not content.strip():
                logger.warning("JSON 文件为空: %s", target)
                return default, False
            return json.loads(content), True
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            last_error = exc
            break  # 内容问题，重试没有意义
        except OSError as exc:  # 文件被占用等
            last_error = exc
            if attempt < retries - 1:
                time.sleep(0.15)
                continue
        except Exception as exc:  # noqa: BLE001 - 兜底，绝不让配置读取崩溃
            last_error = exc
            break

    logger.error("读取 JSON 失败 %s: %s", target, last_error)
    if quarantine_on_error:
        quarantine_file(target)
    return default, False
