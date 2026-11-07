"""
跨平台兼容层 (Windows / Linux / macOS)
=====================================

本项目同时面向 Windows 与 Linux，所有与操作系统相关的差异都集中在本模块，
其它模块不得直接调用 ``os.startfile`` / ``platform.system()`` / ``subprocess``
等平台相关 API。

覆盖的差异点：
1. 程序目录与资源文件定位（源码运行 / PyInstaller 打包 / AppImage）
2. 用系统默认程序打开文件、在文件管理器中定位文件
3. 启动外部进程时隐藏控制台窗口（Windows）与分离会话（POSIX）
4. 文件名清洗（Windows 与 Linux 的非法字符取并集，避免跨平台复制失败）
5. 符号链接能力探测（Windows 需要开发者模式或管理员权限）
6. 用户可写日志目录（Windows: %LOCALAPPDATA%，Linux: $XDG_CACHE_HOME）

所有函数都不要在导入期做 I/O，保证单元测试可安全导入。
"""

from __future__ import annotations

import logging
import os
import platform
import re
import subprocess
import sys
from pathlib import Path
from typing import Dict, Optional, Tuple

logger = logging.getLogger(__name__)

# --------------------------------------------------------------------------- #
# 平台判定
# --------------------------------------------------------------------------- #
IS_WINDOWS = sys.platform.startswith("win")
IS_MACOS = sys.platform == "darwin"
IS_LINUX = sys.platform.startswith("linux")


def platform_name() -> str:
    """返回人类可读的平台名称，用于日志与错误提示。"""
    if IS_WINDOWS:
        return "Windows"
    if IS_MACOS:
        return "macOS"
    if IS_LINUX:
        return "Linux"
    return sys.platform


def _normalize_arch(machine: str) -> str:
    """把 ``platform.machine()`` 的各种写法归一成发布用的架构标识。

    同一套硬件在不同系统上叫法不一样（``x86_64`` / ``AMD64`` 是一回事，
    ``aarch64`` / ``arm64`` 是一回事），清单的 key 必须统一，否则
    “发版时写的 key”和“客户端探测出的 key”对不上，就会明明有包却说没有。
    """
    text = (machine or "").lower()
    if text in ("x86_64", "amd64", "x64"):
        return "x64"
    if text in ("aarch64", "arm64"):
        return "arm64"
    if text in ("x86", "i386", "i486", "i586", "i686"):
        return "x86"
    if text in ("armv7l", "armv7", "armv6l", "arm"):
        return "arm"
    return text or "unknown"


def platform_key() -> str:
    """
    当前系统的**发布标识**，形如 ``windows-x64`` / ``linux-x64`` / ``macos-arm64``。

    多架构 ``version.json`` 的 ``artifacts`` 用它当键：
      * ``tools/make_release.py`` 发版时按这个键写下载信息；
      * ``infra/updater.py`` 客户端检查更新时也按这个键挑**自己平台**的安装包。

    两边必须用同一套词表，所以统一由本函数产出，谁也别自己拼字符串。
    """
    if IS_WINDOWS:
        os_name = "windows"
    elif IS_MACOS:
        os_name = "macos"
    elif IS_LINUX:
        os_name = "linux"
    else:
        os_name = (sys.platform or "unknown").split("-")[0]
    return f"{os_name}-{_normalize_arch(platform.machine())}"


def is_frozen() -> bool:
    """是否运行在打包环境中（PyInstaller / Nuitka 等）。"""
    return bool(getattr(sys, "frozen", False))


# --------------------------------------------------------------------------- #
# 路径定位
# --------------------------------------------------------------------------- #
def app_dir() -> Path:
    """
    程序所在目录（配置文件、规则文件、日志、数据库的落地位置）。

    - 打包运行：可执行文件所在目录
    - 源码运行：**项目根目录**（即 ``infra/`` 的上一级）

    ⚠️ 历史缺陷（勿回退）：
        本模块被移进 ``infra/`` 子包后，这里曾写成 ``Path(__file__).parent``，
        于是"程序目录"变成了 ``<项目>/infra``。后果是源码运行时：

        * ``config.json`` / ``patterns.json`` 落在 ``infra/``，
          用户在项目根目录改的配置**永远不生效**；
        * 日志写到 ``infra/logs/``，``data.db`` 写到 ``infra/``；
        * ``resource_path("assets/icon.ico")`` 去找 ``infra/assets``，
          窗口图标静默丢失。

        正确做法是取本文件的**父目录的父目录**。打包后走 ``sys.executable``，
        不受影响，所以这个 bug 只在从源码启动时暴露。
    """
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def resource_path(relative: str) -> Path:
    """
    只读资源文件路径（图标、i18n、.ui 等）。

    PyInstaller 单文件模式把资源解包到 ``sys._MEIPASS``；
    目录模式/源码运行则与 ``app_dir()`` 相同。
    """
    base = getattr(sys, "_MEIPASS", None)
    if base:
        return Path(base) / relative
    return app_dir() / relative


def user_cache_dir(app_name: str = "PicSense") -> Path:
    """
    用户级可写缓存/日志目录（程序目录可能只读，例如安装在 /opt 或 Program Files）。

    - Windows: %LOCALAPPDATA%\\PicSense
    - macOS:   ~/Library/Logs/PicSense
    - Linux:   $XDG_CACHE_HOME/PicSense 或 ~/.cache/PicSense
    """
    if IS_WINDOWS:
        root = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
        return Path(root) / app_name
    if IS_MACOS:
        return Path(os.path.expanduser("~/Library/Logs")) / app_name
    root = os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache")
    return Path(root) / app_name


#: 全程序共用的 SQLite 数据库文件名
DATA_DB_NAME = "data.db"

#: 历史上分散存放的数据库（会被一次性清理，内容都是可重建的缓存）
LEGACY_DB_NAMES = ("analysis_cache.db", "dedup_fingerprints.db")


def default_db_path(base_dir: str | os.PathLike = None) -> Path:
    """
    返回全程序共用的数据库路径 ``<程序目录>/data.db``。

    为什么合成一个库：分析缓存与去重指纹都是"文件的本地索引"，本质同类；
    分成两个库会在用户目录里留下 4~6 个文件（含 -wal/-shm 伴生文件），
    备份和迁移都很别扭。合并后只有 ``data.db`` 一份，表名区分用途。
    """
    root = Path(base_dir) if base_dir else app_dir()
    return root / DATA_DB_NAME


def cleanup_legacy_databases(base_dir: str | os.PathLike = None) -> list:
    """
    删除历史遗留的独立数据库文件（含 ``-wal``/``-shm``/``-journal`` 伴随文件）。

    这些都是可重建的缓存：删掉只会让下次分析/去重慢一点，不会丢用户数据。

    返回:
        被删除的文件路径列表
    """
    root = Path(base_dir) if base_dir else app_dir()
    removed = []
    for name in LEGACY_DB_NAMES:
        for suffix in ("", "-wal", "-shm", "-journal"):
            candidate = root / (name + suffix)
            if not candidate.exists():
                continue
            try:
                candidate.unlink()
                removed.append(str(candidate))
            except OSError as exc:
                logger.warning("清理旧数据库失败 %s: %s", candidate, exc)
    if removed:
        logger.info("已清理 %d 个历史数据库文件，统一使用 %s", len(removed), DATA_DB_NAME)
    return removed


def writable_dir(preferred: Optional[Path], app_name: str = "PicSense") -> Path:
    """
    返回一个确实可写的目录：优先 ``preferred``，否则退回用户缓存目录。

    用于日志等"失败也不能让程序崩溃"的场景。
    """
    candidates = []
    if preferred is not None:
        candidates.append(Path(preferred))
    candidates.append(user_cache_dir(app_name))
    for candidate in candidates:
        try:
            candidate.mkdir(parents=True, exist_ok=True)
            probe = candidate / ".write_probe"
            probe.write_text("", encoding="utf-8")
            probe.unlink()
            return candidate
        except Exception:  # noqa: BLE001 - 探测失败继续尝试下一个候选目录
            continue
    # 兜底：当前工作目录（理论上仍然可写）
    return Path.cwd()


# --------------------------------------------------------------------------- #
# 用系统默认程序打开 / 在文件管理器中显示
# --------------------------------------------------------------------------- #
def _detached_popen_kwargs() -> Dict[str, object]:
    """启动外部程序时使用的参数，保证不继承控制台、不泄漏句柄。"""
    kwargs: Dict[str, object] = {
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "stdin": subprocess.DEVNULL,
        "close_fds": True,
    }
    if IS_WINDOWS:
        # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP：避免弹出黑色控制台窗口
        kwargs["creationflags"] = 0x00000008 | 0x00000200
    else:
        kwargs["start_new_session"] = True
    return kwargs


def open_url(url: str) -> Tuple[bool, str]:
    """
    用系统默认浏览器打开网址（``http(s)://``）。

    为什么必须单独一个函数：:func:`open_path` 会把参数当成**本地文件**先做
    ``exists()`` 判断，传 URL 进去永远返回"文件不存在" ——
    于是"打开下载页"会变成一个看起来有、点下去永远失败的按钮。

    返回:
        (是否成功, 错误信息)
    """
    text = str(url or "").strip()
    if not text:
        return False, "地址为空"
    if not re.match(r"^(?:https?|mailto):", text, re.IGNORECASE):
        # 非网址（本地路径 / 未知协议）交回 open_path 处理
        return open_path(text)

    try:  # 优先走 Qt：能正确处理默认浏览器与 URL 关联
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices

        if QDesktopServices.openUrl(QUrl(text)):
            return True, ""
    except Exception as exc:  # noqa: BLE001 - Qt 不可用时静默降级
        logger.debug("QDesktopServices 打开网址失败，回退到系统命令: %s", exc)

    try:
        if IS_WINDOWS:
            os.startfile(text)  # type: ignore[attr-defined]  # 仅 Windows 存在
        else:
            command = ["open", text] if IS_MACOS else ["xdg-open", text]
            subprocess.Popen(command, **_detached_popen_kwargs())
        return True, ""
    except Exception as exc:  # noqa: BLE001
        return False, f"无法打开网址: {exc}"


def open_path(path: str | os.PathLike) -> Tuple[bool, str]:
    """
    用系统默认程序打开文件（跨平台，非阻塞）。

    优先使用 Qt 的 ``QDesktopServices``（能正确处理桌面环境与 URL 关联），
    在没有 Qt 或调用失败时退回到各平台的原生命令。

    返回:
        (是否成功, 错误信息)
    """
    target = Path(path)
    if not target.exists():
        return False, f"文件不存在: {target}"

    url = target.resolve().as_uri()
    try:  # 优先走 Qt，GUI 程序里最可靠
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices

        if QDesktopServices.openUrl(QUrl(url)):
            return True, ""
    except Exception as exc:  # noqa: BLE001 - Qt 不可用时静默降级
        logger.debug("QDesktopServices 打开失败，回退到系统命令: %s", exc)

    try:
        if IS_WINDOWS:
            os.startfile(str(target))  # type: ignore[attr-defined]  # 仅 Windows 存在
            return True, ""
        command = ["open", str(target)] if IS_MACOS else ["xdg-open", str(target)]
        subprocess.Popen(command, **_detached_popen_kwargs())
        return True, ""
    except FileNotFoundError:
        return False, "系统中未找到 xdg-open，无法打开文件（请安装 xdg-utils）"
    except Exception as exc:  # noqa: BLE001
        return False, f"无法打开文件: {exc}"


def reveal_in_file_manager(path: str | os.PathLike) -> Tuple[bool, str]:
    """在系统文件管理器中定位到该文件。"""
    target = Path(path)
    if not target.exists():
        return False, f"文件不存在: {target}"
    try:
        if IS_WINDOWS:
            subprocess.Popen(["explorer", "/select,", str(target)], **_detached_popen_kwargs())
        elif IS_MACOS:
            subprocess.Popen(["open", "-R", str(target)], **_detached_popen_kwargs())
        else:
            # Linux 没有统一的"选中文件"接口，退化为打开所在目录
            command = ["xdg-open", str(target.parent)]
            subprocess.Popen(command, **_detached_popen_kwargs())
        return True, ""
    except Exception as exc:  # noqa: BLE001
        return False, f"无法打开文件管理器: {exc}"


# --------------------------------------------------------------------------- #
# 文件名清洗（跨平台安全）
# --------------------------------------------------------------------------- #
# Windows 非法字符 + 控制字符；POSIX 只禁止 "/" 与 NUL，这里取并集，
# 保证在 Windows 上生成的文件名拷贝到 Linux（或反之）不会出问题。
_ILLEGAL_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')

# Windows 保留设备名（不区分大小写，且带扩展名同样非法，例如 CON.txt）
_WINDOWS_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}

# 文件名最大长度：Windows 单段上限 255，Linux 也是 255 字节；
# 中文在 UTF-8 下占 3 字节，按 200 字符截断再检查字节数，留出后缀空间。
_MAX_FILENAME_CHARS = 200


def sanitize_filename(name: str, fallback: str = "untitled", max_chars: int = _MAX_FILENAME_CHARS) -> str:
    """
    清洗文件名，使其在 Windows 与 Linux 上都合法。

    - 替换 Windows/POSIX 非法字符为下划线
    - 去掉首尾空白与结尾的点（Windows 会自动截断结尾的点，导致"文件消失"）
    - 规避 Windows 保留设备名
    - 限制长度（按 UTF-8 字节数二次校验）
    - 拒绝 "." / ".." 这类路径穿越值

    只处理"文件名"，调用方必须保证不含目录分隔符（分隔符会被替换掉）。
    """
    if name is None:
        return fallback
    cleaned = _ILLEGAL_RE.sub("_", str(name)).strip()
    cleaned = cleaned.rstrip(". ")  # Windows 不允许文件名以点或空格结尾

    if cleaned in ("", ".", ".."):
        return fallback

    # Windows 保留名：CON / NUL / COM1 ... 即使带扩展名也非法
    stem = cleaned.split(".", 1)[0].strip().upper()
    if stem in _WINDOWS_RESERVED:
        cleaned = f"_{cleaned}"

    if len(cleaned) > max_chars:
        stem, dot, suffix = cleaned.rpartition(".")
        if dot and len(suffix) <= 10:
            keep = max(1, max_chars - len(suffix) - 1)
            cleaned = f"{stem[:keep]}.{suffix}"
        else:
            cleaned = cleaned[:max_chars]

    # 按字节数再压一次，兼容 ext4 等 255 字节上限的文件系统
    encoded = cleaned.encode("utf-8")
    if len(encoded) > 255:
        cleaned = encoded[:255].decode("utf-8", errors="ignore") or fallback

    return cleaned or fallback


def unique_path(target: str | os.PathLike, max_attempts: int = 10_000) -> Path:
    """
    当目标已存在时，生成 ``name (1).ext`` / ``name (2).ext`` 形式的可用路径。

    采用括号风格（Windows 资源管理器 / macOS Finder / 大多数同步盘都是这样），
    比 ``name_1.ext`` 更像用户自己会起的名字，也更不容易和用户的命名习惯冲突。

    注意 ``path.stem`` 对 ``a.tar.gz`` 只取 ``a.tar``，
    所以 ``a.tar.gz`` 会得到 ``a.tar (1).gz`` —— 与系统行为一致。
    """
    path = Path(target)
    if not path.exists():
        return path
    stem, suffix = path.stem, path.suffix
    for index in range(1, max_attempts):
        candidate = path.with_name(f"{stem} ({index}){suffix}")
        if not candidate.exists():
            return candidate
    raise FileExistsError(f"无法为 {path} 找到可用的新文件名")


# --------------------------------------------------------------------------- #
# 能力探测
# --------------------------------------------------------------------------- #
_symlink_cache: Optional[Tuple[bool, str]] = None


def check_symlink_support(recheck: bool = False) -> Tuple[bool, str]:
    """
    探测当前环境能否创建符号链接。

    Windows 默认只允许管理员或开启"开发者模式"的用户创建符号链接；
    Linux 一般都可以，但在某些受限容器里会失败。

    返回:
        (是否支持, 说明信息)
    """
    global _symlink_cache
    if _symlink_cache is not None and not recheck:
        return _symlink_cache

    import tempfile

    try:
        with tempfile.TemporaryDirectory(prefix="bp_symlink_check_") as tmp:
            source = Path(tmp) / "source.txt"
            source.write_text("probe", encoding="utf-8")
            link = Path(tmp) / "link.txt"
            os.symlink(source, link)
            _symlink_cache = (True, "支持符号链接")
    except (OSError, NotImplementedError, AttributeError) as exc:
        if IS_WINDOWS:
            hint = "Windows 上创建符号链接需要管理员权限，或开启 设置 → 隐私和安全性 → 开发者选项 → 开发者模式"
        else:
            hint = "当前系统/容器不允许创建符号链接"
        _symlink_cache = (False, f"{hint}（{exc}）")
    return _symlink_cache


# --------------------------------------------------------------------------- #
# 文件时间（修改时间 / 访问时间 / 创建时间）
# --------------------------------------------------------------------------- #
def supports_creation_time() -> bool:
    """
    当前平台是否支持**修改**创建时间。

    * Windows：支持（``SetFileTime``）
    * POSIX（Linux/macOS）：不支持 —— ``st_ctime`` 是 inode 变更时间，
      由内核在元数据变化时自动更新，任何用户态 API 都改不了它。
    """
    return IS_WINDOWS


def get_file_times(path: str | os.PathLike) -> Dict[str, float]:
    """
    读取文件时间（Unix 时间戳，秒，含小数）。

    返回的键：
        ``mtime`` 修改时间、``atime`` 访问时间、
        ``ctime`` Windows=创建时间 / POSIX=inode 变更时间（只读）
    """
    stat = os.stat(path)
    return {
        "mtime": stat.st_mtime,
        "atime": stat.st_atime,
        "ctime": stat.st_ctime,
        "size": stat.st_size,
    }


def _windows_set_creation_time(path: str, timestamp: float) -> None:
    """
    用 Win32 ``SetFileTime`` 修改文件创建时间。

    必须在支持 ``ctypes.windll`` 的环境里调用（仅 Windows）。
    """
    import ctypes
    from ctypes import wintypes

    FILE_WRITE_ATTRIBUTES = 0x0100
    OPEN_EXISTING = 3
    FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
    FILE_SHARE_READ_WRITE = 0x00000001 | 0x00000002

    # FILETIME：从 1601-01-01 起的 100 纳秒数
    intervals = int((timestamp + 11644473600) * 10_000_000)

    class FILETIME(ctypes.Structure):
        _fields_ = [("dwLowDateTime", wintypes.DWORD),
                    ("dwHighDateTime", wintypes.DWORD)]

    filetime = FILETIME(intervals & 0xFFFFFFFF, intervals >> 32)

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]

    handle = kernel32.CreateFileW(
        str(path), FILE_WRITE_ATTRIBUTES, FILE_SHARE_READ_WRITE, None,
        OPEN_EXISTING, FILE_FLAG_BACKUP_SEMANTICS, None,
    )
    if handle == wintypes.HANDLE(-1).value:
        raise OSError(ctypes.get_last_error(), f"无法打开文件以修改创建时间: {path}")
    try:
        if not kernel32.SetFileTime(handle, ctypes.byref(filetime), None, None):
            raise OSError(ctypes.get_last_error(), f"SetFileTime 失败: {path}")
    finally:
        kernel32.CloseHandle(handle)


def set_file_times(path: str | os.PathLike,
                   mtime: Optional[float] = None,
                   atime: Optional[float] = None,
                   creation: Optional[float] = None) -> Tuple[bool, str]:
    """
    设置文件时间（跨平台）。

    参数:
        path: 文件路径
        mtime: 修改时间（Unix 时间戳，秒）。None 表示不改
        atime: 访问时间。None 表示保持原值
        creation: 创建时间。仅 Windows 支持；POSIX 上会忽略并返回提示

    返回:
        (是否成功, 提示信息)
    """
    target = Path(path)
    if not target.exists():
        return False, f"文件不存在: {target}"

    try:
        current = get_file_times(target)
    except OSError as exc:
        return False, f"读取文件时间失败: {exc}"

    new_atime = current["atime"] if atime is None else float(atime)
    new_mtime = current["mtime"] if mtime is None else float(mtime)

    if mtime is not None or atime is not None:
        try:
            os.utime(target, ns=(int(new_atime * 1e9), int(new_mtime * 1e9)))
        except OSError as exc:
            return False, f"设置修改时间失败: {exc}"

    if creation is not None:
        if IS_WINDOWS:
            try:
                _windows_set_creation_time(str(target), float(creation))
            except OSError as exc:
                return False, f"设置创建时间失败: {exc}"
            except Exception as exc:  # noqa: BLE001 - ctypes 环境异常
                return False, f"设置创建时间失败: {exc}"
        else:
            return True, ("文件时间已更新；当前系统（POSIX）不支持修改创建时间，"
                          "该项已忽略（ctime 由内核维护）")

    return True, "文件时间已更新"
