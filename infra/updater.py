"""
在线更新（检查 + 一键静默安装）
================================

本模块负责三件事：

1. **检查**：拉取远端版本清单，与 :data:`APP_VERSION` 比较；
2. **下载**：把安装包下载到临时目录，并**强制校验 SHA-256**（清单里有就必须对得上）；
3. **安装**：用静默参数启动 **Inno Setup** 安装包，由安装程序负责
   “关闭旧程序 → 覆盖安装 → 重新启动”。

为什么安装这一步一定要交给 Inno Setup
-------------------------------------
1. **Windows 上程序不能覆盖正在运行的自己**。自己写“替换文件”就必须再起一个
   辅助进程、等旧进程退出后再动文件，还要处理“替换到一半被杀”的回滚 ——
   这类代码一旦出错，用户得到的是**打不开的软件**。Inno Setup 已经处理好了。
2. **必须有校验**。没有 SHA-256 校验的自动更新等于给任何能篡改下载内容的人
   开了一条直接往用户机器上装代码的通道（这也是 TUF 存在的理由），
   所以 :func:`download_installer` 在指纹不符时**直接删掉下载文件**并报错。
3. 安装包本身带 UAC 清单，提权由系统弹窗完成，程序不需要以管理员身份运行。

静默安装参数（见 :data:`SILENT_INSTALL_ARGS`)::

    /SILENT /CLOSEAPPLICATIONS /FORCECLOSEAPPLICATIONS /RESTARTAPPLICATIONS

版本清单格式（放在任意可访问的 URL 上，例如宝塔目录或 GitHub Releases）
------------------------------------------------------------------------
一份清单同时服务多个平台：``artifacts`` 按“平台标识”分别给出下载地址与校验值，
客户端启动时用 :func:`infra.platform_utils.platform_key`（如 ``windows-x64`` /
``linux-x64`` / ``macos-arm64``）挑出**自己这个平台**的包来下载::

    {
      "version": "1.0.2",
      "notes": "修复了……",
      "published_at": "2026-01-01",
      "artifacts": {
        "windows-x64": {
          "url": "https://example.com/PicSense_Setup_1.0.2.exe",
          "sha256": "…64 位…",
          "size_bytes": 50154496
        },
        "linux-x64": {
          "url": "https://example.com/PicSense-1.0.2.AppImage",
          "sha256": "…64 位…",
          "size_bytes": 48234496
        }
      }
    }

``version`` 必填；``artifacts`` 里只需放**已经构建出来**的平台。若某平台在
``artifacts`` 里没有条目，客户端会提示“当前平台暂无安装包”，而**不会**误下
别的平台的包（例如 Linux 用户拿到 Windows 的 .exe）。

**向后兼容**：若清单没有 ``artifacts``（旧格式），回落到顶层的 ``url`` /
``sha256`` / ``size_bytes`` / ``platform`` 扁平字段，老服务器上的清单依旧可用。
版本号按 PEP440 的常见子集比较（``1.0.1`` / ``1.0`` / ``1.0.1-beta``）。
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional, Tuple

logger = logging.getLogger(__name__)

#: 当前程序版本号：**唯一来源是仓库根的 ``version.json``**（不再写死在代码里）。
#:
#: 读取顺序：
#:   1. 打包后：``sys._MEIPASS/version.json``（.spec 把它作为数据文件打进去）
#:   2. 程序目录：exe/json 旁边（用户可手改，用于热修复）
#:   3. 源码运行：仓库根的 ``version.json``
#:   4. 全部缺失：回落到 ``"0.0.0"`` 并在日志里报错 —— 绝不因为一个 JSON 文件
#:      缺失就让程序打不开。
#:
#: 因此发版只需改 ``version.json`` 一行，代码不用动。
APP_VERSION_FILE = "version.json"

#: 读取失败（文件缺失/格式错）时的兜底版本号。
FALLBACK_VERSION = "0.0.0"

#: 程序内部名称：exe、安装目录、缓存目录、安装包文件名全部用它。
APP_NAME = "PicSense"

#: 发布地址（**固定不变**）。
#:
#: 客户端只需要知道“去哪个目录拿清单”，文件名永远是 ``version.json``：
#: 换服务器 / 换端口 / 换域名只改这一行，用户的 config.json 不需要动。
DEFAULT_UPDATE_BASE = "http://justinhugh.cn:9999/"

#: 默认的版本清单地址（= 发布目录 + ``version.json``）。
DEFAULT_UPDATE_URL = DEFAULT_UPDATE_BASE + "version.json"


def _candidate_version_files() -> list:
    """可能存放 ``version.json`` 的位置（按优先级）。"""
    candidates = []
    bundle = getattr(sys, "_MEIPASS", "")
    if bundle:
        candidates.append(Path(bundle) / APP_VERSION_FILE)

    exe = getattr(sys, "executable", "")
    if exe:
        candidates.append(Path(exe).resolve().parent / APP_VERSION_FILE)

    # 源码运行：infra/ 的上一级就是项目根
    candidates.append(Path(__file__).resolve().parent.parent / APP_VERSION_FILE)

    seen, unique = set(), []
    for path in candidates:
        key = str(path).lower()
        if key not in seen:
            seen.add(key)
            unique.append(path)
    return unique


def _read_version_file() -> dict:
    """
    读出 ``version.json`` 的内容（不存在就返回空 dict）。

    用 ``utf-8-sig``：这个文件很可能被记事本保存过，带 BOM 也能读。
    任何异常都只记日志 —— 版本号读不出不能让整个程序打不开。
    """
    for path in _candidate_version_files():
        try:
            if not path.is_file():
                continue
            with open(path, "r", encoding="utf-8-sig") as handle:
                data = json.load(handle)
            if isinstance(data, dict):
                logger.info("版本信息来源: %s（version=%s）", path, data.get("version"))
                return data
        except Exception as exc:  # noqa: BLE001
            logger.warning("读取版本文件失败 %s: %s", path, exc)
    logger.error("未找到可用的 %s，版本号回落为 %s", APP_VERSION_FILE, FALLBACK_VERSION)
    return {}


VERSION_INFO: dict = _read_version_file()

#: 当前程序版本（从 ``version.json`` 读）。发布新版本改 json 即可。
APP_VERSION: str = str(VERSION_INFO.get("version") or "").strip() or FALLBACK_VERSION

#: 更新说明 / 发布日期（也来自 ``version.json``，用于“关于”对话框）。
APP_RELEASE_NOTES: str = str(VERSION_INFO.get("notes") or "").strip()
APP_PUBLISHED_AT: str = str(VERSION_INFO.get("published_at") or "").strip()

#: 检查更新的默认超时（秒）。宁可慢一点失败，也不要让用户以为程序卡死。
DEFAULT_TIMEOUT = 6.0

_VERSION_RE = re.compile(r"^\s*[vV]?(\d+(?:\.\d+)*)([-.]?(?:a|b|rc|alpha|beta)\d*)?\s*$",
                         re.IGNORECASE)


def parse_version(text: str) -> Tuple[int, ...]:
    """
    把版本号解析成可比较的元组（``"1.0.10"`` → ``(1, 0, 10)``）。
    解析失败返回 ``()``，调用方据此判定"无法比较"而不是抛异常。
    """
    if not isinstance(text, str):
        return ()
    match = _VERSION_RE.match(text)
    if not match:
        return ()
    numbers = match.group(1)
    try:
        return tuple(int(part) for part in numbers.split("."))
    except ValueError:
        return ()


def is_newer(remote: str, local: str = APP_VERSION) -> bool:
    """
    远端版本是否比本地新。

    长度不同时按位补零比较（``1.0`` 与 ``1.0.0`` 视为相同）。
    任一侧无法解析时**返回 False** —— 宁可漏报，也不要给用户弹一个假的更新提示。
    """
    remote_parts = parse_version(remote)
    local_parts = parse_version(local)
    if not remote_parts or not local_parts:
        logger.debug("版本号无法解析: remote=%r local=%r", remote, local)
        return False
    width = max(len(remote_parts), len(local_parts))
    remote_padded = remote_parts + (0,) * (width - len(remote_parts))
    local_padded = local_parts + (0,) * (width - len(local_parts))
    return remote_padded > local_padded


@dataclass
class UpdateInfo:
    """一次检查的结果。"""

    available: bool
    remote_version: str = ""
    download_url: str = ""
    notes: str = ""
    published_at: str = ""
    current_version: str = APP_VERSION
    #: 发布方给出的安装包校验信息（可选）。本程序不自动下载，
    #: 但把它显示出来，用户可以手工核对下载到的文件有没有被动过。
    sha256: str = ""
    size_bytes: int = 0
    platform: str = ""
    #: 有新版本、但 ``artifacts`` 里没有匹配当前平台的安装包时给出的提示。
    #: 不影响 ``available``（版本确实更新了），只是告诉用户“你的平台还没包”。
    platform_hint: str = ""
    #: 检查失败时的可读原因（``available=False`` 且 ``error`` 非空）
    error: str = ""

    def to_text(self) -> str:
        """生成给对话框用的纯文本。"""
        lines = [f"当前版本 / Current: {self.current_version}"]
        if self.error:
            lines += ["", f"检查失败 / Check failed: {self.error}"]
            return "\n".join(lines)
        if self.available:
            lines += [
                f"最新版本 / Latest : {self.remote_version}",
            ]
            if self.published_at:
                lines.append(f"发布时间 / Date  : {self.published_at}")
            if self.platform:
                lines.append(f"平台 / Platform  : {self.platform}")
            if self.size_bytes:
                lines.append(f"大小 / Size      : {_human_size(self.size_bytes)}")
            if self.notes:
                lines += ["", "更新说明 / Notes:", self.notes]
            if self.platform_hint:
                lines += ["", f"平台提示 / Platform note: {self.platform_hint}"]
            if self.download_url:
                lines += ["", f"下载地址 / Download: {self.download_url}"]
            if self.sha256:
                lines += ["", f"SHA-256（下载后可核对）:\n{self.sha256}"]
            return "\n".join(lines)
        lines += ["", "已是最新版本 / You are up to date."]
        return "\n".join(lines)


def _human_size(size_bytes: int) -> str:
    """把字节数渲染成人类可读的大小。"""
    try:
        value = float(size_bytes)
    except (TypeError, ValueError):
        return str(size_bytes)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} GB"


def _load_manifest(source: str, timeout: float) -> dict:
    """
    读取版本清单。

    ``source`` 支持 http(s):// 与本地路径（``file://`` 或普通路径），
    后者用于离线自测与内网分发。
    """
    text = ""
    if source.startswith(("http://", "https://")):
        request = urllib.request.Request(
            source,
            headers={"User-Agent": f"{APP_NAME}/{APP_VERSION}",
                     "Accept": "application/json"},
        )
        with urllib.request.urlopen(request, timeout=timeout) as response:
            # utf-8-sig：服务器上的清单常被记事本 / PowerShell 存成带 BOM 的 UTF-8，
            # 纯 utf-8 解码会在第一列报 "Unexpected UTF-8 BOM" —— 那是发版时
            # 最容易踩的坑，客户端要能自己容纳。
            text = response.read().decode("utf-8-sig", errors="replace")
            # 空响应必须明确报出来：宝塔 / Nginx 在某些情况下会返回 200 + 空 body，
            # 直接丢给 json.loads 只会得到 "Expecting value: line 1 column 1"
            # —— 用户完全无法判断到底是服务器还是客户端的问题。
            if not text.strip():
                raise ValueError(
                    f"服务器返回空内容（HTTP {getattr(response, 'status', '?')}，"
                    f"{len(text)} 字节）。请确认 {source} 指向的是 version.json 文件本身"
                )
    else:
        path = _local_path_from_url(source)
        path = os.path.expanduser(str(path))
        if not os.path.exists(path):
            raise FileNotFoundError(f"版本清单不存在: {path}")
        with open(path, "r", encoding="utf-8-sig") as handle:
            text = handle.read()

    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("版本清单必须是 JSON 对象 / manifest must be a JSON object")
    return data


def _coerce_size(value) -> int:
    """把清单里的大小字段安全转成非负 int（脏数据一律当 0）。"""
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _pick_download(data: dict) -> Tuple[str, str, int, str, str]:
    """
    从清单里挑出**当前平台**该下载的东西。

    返回 ``(url, sha256, size_bytes, platform_label, hint)``：

    * 有 ``artifacts`` 且命中当前平台（:func:`platform_utils.platform_key`）
      → 用该条目的 url/sha256/size；``platform_label`` 为命中的键。
    * 有 ``artifacts`` 但没有当前平台的条目 → url 留空并给出 ``hint``
      （“你的平台还没包”），**绝不**回落到别的平台的包。
    * 没有 ``artifacts``（旧扁平清单）→ 用顶层 url/sha256/size/platform，
      保证升级期间老服务器上的清单照样能用。
    """
    from infra import platform_utils

    detected = platform_utils.platform_key()
    artifacts = data.get("artifacts")

    if isinstance(artifacts, dict) and artifacts:
        entry = artifacts.get(detected)
        if not isinstance(entry, dict):
            # 容忍只写到操作系统层的键（"windows" / "linux" / "macos"）
            entry = artifacts.get(detected.split("-")[0])
        if isinstance(entry, dict):
            url = str(entry.get("url") or "").strip()
            sha = str(entry.get("sha256") or "").strip().lower()
            size = _coerce_size(entry.get("size_bytes", entry.get("size")))
            label = str(entry.get("platform") or detected).strip()
            return url, sha, size, label, ""
        # 有多架构清单、却没有当前平台的包：说清楚，而不是让用户干等
        provided = ", ".join(sorted(str(k) for k in artifacts)) or "（空）"
        return "", "", 0, detected, (
            f"当前平台（{detected}）暂无对应安装包；清单已提供的平台：{provided}"
        )

    # 旧扁平清单：直接用顶层字段
    url = str(data.get("url") or "").strip()
    sha = str(data.get("sha256") or "").strip().lower()
    size = _coerce_size(data.get("size_bytes", data.get("size")))
    label = str(data.get("platform") or "").strip()
    return url, sha, size, label, ""


def check_for_update(source: str, timeout: float = DEFAULT_TIMEOUT,
                     current_version: str = APP_VERSION) -> UpdateInfo:
    """
    检查是否有新版本。**任何异常都会被收敛成 ``UpdateInfo.error``**。

    参数:
        source: 版本清单地址（http(s):// 或本地路径）
        timeout: 网络超时（秒）
        current_version: 当前版本，默认 :data:`APP_VERSION`

    返回:
        :class:`UpdateInfo`
    """
    source = (source or "").strip()
    if not source:
        return UpdateInfo(
            available=False, current_version=current_version,
            error="尚未配置更新地址（config.json 的 update_url）/ update_url not configured",
        )

    try:
        data = _load_manifest(source, timeout)
    except urllib.error.HTTPError as exc:
        logger.warning("检查更新失败（HTTP %s）: %s", exc.code, source)
        return UpdateInfo(available=False, current_version=current_version,
                          error=f"服务器返回 HTTP {exc.code}")
    except urllib.error.URLError as exc:
        logger.warning("检查更新失败（网络）: %s", exc)
        return UpdateInfo(available=False, current_version=current_version,
                          error=f"网络不可用：{exc.reason}")
    except FileNotFoundError as exc:
        logger.warning("检查更新失败: %s", exc)
        return UpdateInfo(available=False, current_version=current_version,
                          error=str(exc))
    except json.JSONDecodeError as exc:
        logger.warning("版本清单不是合法 JSON: %s", exc)
        return UpdateInfo(available=False, current_version=current_version,
                          error=f"版本清单格式错误：{exc}")
    except Exception as exc:  # noqa: BLE001 - 检查更新失败绝不能影响主功能
        logger.exception("检查更新时发生意外错误")
        return UpdateInfo(available=False, current_version=current_version,
                          error=str(exc))

    remote_version = str(data.get("version") or "").strip()
    if not remote_version:
        return UpdateInfo(available=False, current_version=current_version,
                          error="版本清单缺少 version 字段")

    # 按当前平台从 artifacts 里挑包；没有 artifacts 就回落到旧扁平字段
    url, sha256, size_bytes, platform_label, platform_hint = _pick_download(data)

    info = UpdateInfo(
        available=is_newer(remote_version, current_version),
        remote_version=remote_version,
        download_url=url,
        notes=str(data.get("notes") or "").strip(),
        published_at=str(data.get("published_at") or "").strip(),
        current_version=current_version,
        sha256=sha256,
        size_bytes=size_bytes,
        platform=platform_label,
        platform_hint=platform_hint,
    )
    logger.info("检查更新完成: 当前=%s 最新=%s 有更新=%s",
                current_version, remote_version, info.available)
    return info


def resolve_update_url(configured: str = "") -> str:
    """
    得到真正要拉取的版本清单地址。

    优先级：
      1. ``config.json`` 的 ``update_url``（允许指向镜像 / 内网）
      2. 内置的 :data:`DEFAULT_UPDATE_URL`（发布地址固定下来，用户不用配置）

    另外容忍两个常见的填错：
      * 只填了目录（``http://host:9999/``）→ 自动补 ``version.json``；
        否则服务器会返回 200 + 空内容，客户端只能报
        ``Expecting value: line 1 column 1``；
      * 目录忘了写结尾的 ``/`` → 补上。

    返回空串表示永不检查（只在用户显式写 ``none`` / ``off`` 时发生）。
    """
    text = str(configured or "").strip()
    if text.lower() in ("none", "off", "disable", "disabled"):
        return ""
    if not text:
        return DEFAULT_UPDATE_URL

    if text.startswith(("http://", "https://")):
        path = text.split("?")[0].split("#")[0]
        # 只看 URL 的路径部分（含主机名就比不出目录，但主机名里不可能出现 "/"）
        if "/" not in path.split("://", 1)[-1]:
            return text.rstrip("/") + "/version.json"     # http://host:9999 → 补清单名
        tail = path.rsplit("/", 1)[-1]
        if not tail or "." not in tail:
            return text.rstrip("/") + "/version.json"     # 目录（含结尾 / 或 /bp）
    return text


def check_in_background(source: str, callback, current_version: str = APP_VERSION,
                        timeout: float = DEFAULT_TIMEOUT) -> None:
    """
    在后台线程里检查，结果通过 ``callback(UpdateInfo)`` 回调（不阻塞 GUI）。

    ``callback`` 在**后台线程**里被调用；GUI 调用方必须自己把结果调度回主线程
    （见 ``main_window._check_for_update`` 里的信号桥）。
    """
    import threading

    def _worker():
        info = check_for_update(source, timeout=timeout,
                                current_version=current_version)
        try:
            callback(info)
        except Exception:  # noqa: BLE001
            logger.exception("更新检查回调失败")

    thread = threading.Thread(target=_worker, daemon=True, name="update-check")
    thread.start()


def open_download_page(url: str) -> Tuple[bool, str]:
    """
    用系统默认浏览器打开下载地址。

    ⚠️ 这里必须用 ``platform_utils.open_url`` 而**不是** ``open_path``：
    后者会先把参数当本地文件做 ``exists()`` 检查，传 URL 进去永远返回
    "文件不存在" —— 曾经的"打开下载页"就是这样一生效不了的。
    """
    from infra import platform_utils

    if not url:
        return False, "下载地址为空"
    return platform_utils.open_url(url)


# --------------------------------------------------------------------------- #
# 一键更新：下载安装包 → 校验 → 交回给用户（正常安装向导）
# --------------------------------------------------------------------------- #
#: 安装程序附带的参数（**交互模式**，不能静默）。
#:
#: * ``/CLOSEAPPLICATIONS``  安装时检测到旧版在运行，提示用户关闭它
#: * ``/NORESTART``           不需要重启系统时不自动重启
#:
#: 这里**故意不用** ``/SILENT`` / ``/VERYSILENT`` / ``/FORCECLOSEAPPLICATIONS``：
#: 静默安装会在用户毫不知情的情况下覆盖整个程序，也会硬杀正在干的进程，
#: 对用户来说就是“软件自己动了我的电脑”。安装向导交给用户最安全。
INSTALLER_ARGS: Tuple[str, ...] = (
    "/CLOSEAPPLICATIONS",
    "/NORESTART",
)

#: 历史名称（旧代码/测试引用的 "静默参数" 已不再使用，保留常量以免外部 import 报错）。
SILENT_INSTALL_ARGS: Tuple[str, ...] = (
    "/SILENT",
    "/CLOSEAPPLICATIONS",
    "/FORCECLOSEAPPLICATIONS",
    "/RESTARTAPPLICATIONS",
    "/NORESTART",
    "/SP-",
)

#: 下载分块大小（1 MiB）：大文件不占内存，又能让进度条动得够细。
_DOWNLOAD_CHUNK = 1024 * 1024

#: 能交给安装程序处理的安装包后缀。
_INSTALLER_SUFFIXES = (".exe", ".msi")


def can_self_update() -> bool:
    """
    当前环境能不能做“一键更新”（下载安装包并自动安装）。

    只有 **Windows + 打包后的 exe** 才允许：
    源码运行时“安装”会把用户的项目目录搅乱，且也没意义。
    """
    from infra import platform_utils

    return platform_utils.IS_WINDOWS and platform_utils.is_frozen()


def looks_like_installer(url: str) -> bool:
    """下载地址是否指向一个安装包（而不是 zip / 网页）。"""
    path = (url or "").split("?")[0].split("#")[0].strip().lower()
    return path.endswith(_INSTALLER_SUFFIXES)


def default_installer_path(info: "UpdateInfo") -> str:
    """安装包在临时目录里的落地路径（文件名带版本号，便于排查）。"""
    version = re.sub(r"[^0-9A-Za-z._-]", "_",
                     str(getattr(info, "remote_version", "") or "latest"))
    folder = Path(tempfile.gettempdir()) / f"{APP_NAME}_update"
    return str(folder / f"{APP_NAME}_Setup_{version}.exe")


def _local_path_from_url(url: str) -> Path:
    """``file://`` / 普通路径 → Path。

    不能用 ``urlparse().path``：Windows 上 ``file://C:\\dir\\a.exe`` 会把
    ``C:\\dir\\a.exe`` 当成 netloc，path 变成空串——于是“安装包不存在: .”。
    直接去掉 ``file:`` 前缀再交给 ``url2pathname``（它会处理 ``/D:/x`` 这种盘符前导斜杠）。

    注：不支持 ``file://server/share`` 这种 UNC 主机形式，需要时用 ``file:////server/share``。
    """
    text = str(url or "")
    if text.lower().startswith("file:"):
        from urllib.parse import unquote
        from urllib.request import url2pathname

        rest = text[len("file:"):]
        if rest.startswith("//"):
            rest = rest[2:]
        return Path(url2pathname(unquote(rest)))
    return Path(text)


def _remove_quietly(path: Path) -> None:
    """删除下载了一半/校验失败的文件（失败只记日志，不覆盖真正的错误原因）。"""
    try:
        path.unlink(missing_ok=True)
    except OSError as exc:  # pragma: no cover - 文件被占用等罕见情况
        logger.warning("清理下载文件失败 %s: %s", path, exc)


def download_installer(info: "UpdateInfo", target_path: str = "",
                       timeout: float = 60.0,
                       progress: Optional[Callable[[int, int], None]] = None
                       ) -> Tuple[bool, str]:
    """
    下载 :class:`UpdateInfo` 指向的安装包，并校验大小与 SHA-256。

    参数:
        info: 检查更新的结果（提供 ``download_url`` / ``sha256`` / ``size_bytes``）
        target_path: 落盘路径，默认 :func:`default_installer_path`
        timeout: 网络超时（秒）
        progress: ``progress(已下载字节, 总字节)``；总字节未知时为 0。
                  **在后台线程里被调用**，GUI 调用方必须自己调度回主线程。

    返回:
        ``(True, 安装包路径)`` 或 ``(False, 可读错误原因)``。

    校验失败时会把下载到的文件**删掉** —— 宁可让用户重下，
    也不要让一个来源不明的 exe 留在磁盘上等着被双击。
    """
    url = (getattr(info, "download_url", "") or "").strip()
    if not url:
        return False, "下载地址为空 / empty download url"

    target = Path(target_path) if target_path else Path(default_installer_path(info))
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return False, f"无法创建下载目录：{exc}"

    expected_sha = (getattr(info, "sha256", "") or "").strip().lower()
    try:
        expected_size = max(0, int(getattr(info, "size_bytes", 0) or 0))
    except (TypeError, ValueError):
        expected_size = 0

    digest = hashlib.sha256()
    downloaded = 0
    logger.info("开始下载安装包: %s -> %s", url, target)

    def _pump(reader, handle) -> None:
        """把 reader 里的数据写进 handle，同时累计指纹与进度。"""
        nonlocal downloaded
        while True:
            chunk = reader.read(_DOWNLOAD_CHUNK)
            if not chunk:
                break
            handle.write(chunk)
            digest.update(chunk)
            downloaded += len(chunk)
            if progress is not None:
                try:
                    progress(downloaded, total)
                except Exception:  # noqa: BLE001 - 回调是 UI 的事，静默忽略
                    logger.debug("下载进度回调失败", exc_info=True)

    total = expected_size
    try:
        if url.startswith(("http://", "https://")):
            request = urllib.request.Request(
                url,
                headers={"User-Agent": f"{APP_NAME}/{APP_VERSION}",
                         "Accept": "application/octet-stream"},
            )
            with urllib.request.urlopen(request, timeout=timeout) as response:
                try:
                    total = int(response.headers.get("Content-Length") or 0) or expected_size
                except (TypeError, ValueError):
                    total = expected_size
                with open(target, "wb") as handle:
                    _pump(response, handle)
        else:  # 本地路径 / file:// ：用于离线自测与内网分发
            source = _local_path_from_url(url)
            if not source.is_file():
                raise FileNotFoundError(f"安装包不存在: {source}")
            total = expected_size or source.stat().st_size
            with open(source, "rb") as reader, open(target, "wb") as handle:
                _pump(reader, handle)
    except Exception as exc:  # noqa: BLE001 - 下载失败必须收回成可读文案
        _remove_quietly(target)
        logger.warning("下载安装包失败: %s", exc)
        return False, f"下载失败：{exc}"

    if expected_size and downloaded != expected_size:
        _remove_quietly(target)
        return False, (f"安装包大小不符（期望 {expected_size} 字节，实际 {downloaded} 字节），"
                       "已删除下载文件")

    actual_sha = digest.hexdigest()
    if expected_sha and actual_sha != expected_sha:
        _remove_quietly(target)
        logger.error("安装包校验失败: 期望 %s 实际 %s", expected_sha, actual_sha)
        return False, ("安装包校验失败（SHA-256 不一致），已删除下载文件。\n"
                       f"期望: {expected_sha}\n实际: {actual_sha}")

    logger.info("安装包下载完成: %s（%d 字节）", target, downloaded)
    return True, str(target)


def launch_installer(installer_path: str) -> Tuple[bool, str]:
    """
    启动 Inno Setup 安装包，**展示正常安装向导**（不静默）。

    为什么不静默：静默安装会在用户没反应过来时直接覆盖程序、
    桌面上突然换掉一个东西，对普通用户是“被偷偷装了什么”的观感。
    这里把安装界面交给用户，自己只负责“把包下好、替用户双击”。

    只带两个参数，都是“别在程序还开着的时候卡住”所必需的：

    * ``/CLOSEAPPLICATIONS``   安装向导检测到旧版正在运行时会提示关闭，
      用户确认后由安装程序去关（比我们自己硬杀干净）
    * ``/NORESTART``           不需要重启系统时不要重启

    **返回后调用方应立即退出程序**：安装程序要能覆盖就要先拿到 exe 的写权限。

    返回:
        ``(True, "")`` 或 ``(False, 可读错误原因)``
    """
    path = Path(str(installer_path or "")).expanduser()
    if not path.is_file():
        return False, f"安装包不存在: {path}"

    args = [str(path), *INSTALLER_ARGS]
    try:
        subprocess.Popen(args, cwd=str(path.parent), close_fds=True)
    except Exception as exc:  # noqa: BLE001
        logger.exception("启动安装程序失败")
        return False, f"无法启动安装程序：{exc}"

    logger.info("已启动安装程序（交互模式）: %s", " ".join(args))
    return True, ""


# --------------------------------------------------------------------------- #
# 退出后再拉起安装向导（守护进程）
# --------------------------------------------------------------------------- #
#: 延时器：用 Windows 内置的 ``ping`` 当“睡眠”，避免写临时 .bat。
#: ``-n 2`` ≈ 等 1 秒（发 2 个包、间隔 1 秒）：守护是在退出收尾**一开始**就启动的，
#: 这 1 秒足够正常收尾（保存配置 / 释放多媒体 / quit，通常 <0.6 秒）走完并释放 exe 占用。
#: 以前用 ``-n 3``（≈2 秒）黑屏偏长，用户会以为“没启动成功”，故下调到 2。
_DEFERRED_INSTALL_DELAY_PING = 2

#: ``CREATE_NO_WINDOW``：守护 cmd 不闪黑框。
_CREATE_NO_WINDOW = 0x08000000


def build_deferred_install_cmdline(installer_path: str,
                                   delay_ping: int = _DEFERRED_INSTALL_DELAY_PING) -> str:
    """
    构造“等本进程退出后再拉起安装向导”的**完整命令行字符串**。

    ⚠️ 返回值必须**原样作为一个字符串**交给 :func:`subprocess.Popen`，
    绝不能拆成 ``["cmd", "/c", ...]`` 列表。列表形式会触发 subprocess 的
    ``list2cmdline``，把命令里的每个 ``"`` 转义成 ``\\"``；而 cmd.exe **不认**
    ``\\"``（它把 ``\\`` 当普通字符、``"`` 当引号开关），于是 ``start ""`` 会被
    解析成 ``start \\``，最终弹出“Windows 找不到 '\\' 文件”。

    字符串形式则由 cmd 的“脱去首尾引号”规则处理：内层的空标题 ``""`` 与
    被引号包住的 ``"安装包路径"`` 都能原样保留，``start`` 才能正确启动。

    ``start`` 的第一个 ``""`` 是**窗口标题**（不能省），否则带空格的路径会被
    ``start`` 当成标题，真正的程序名反而丢失。安装参数复用 :data:`INSTALLER_ARGS`。
    """
    path = str(installer_path or "").strip().strip('"')
    inner = (
        'ping -n %d 127.0.0.1 >nul & start "" "%s" %s'
        % (int(delay_ping), path, " ".join(INSTALLER_ARGS))
    )
    return 'cmd /c "%s"' % inner


def schedule_install_after_exit(installer_path: str) -> bool:
    """
    安排一个隐藏的守护进程：等本进程退出后，再展示安装向导（不静默）。

    为什么要守护：Windows 上程序无法在退出前把自己的 exe 交出去给安装程序，
    而先启安装程序又会和自己抢文件（覆盖 ``PicSense.exe`` 时它还被占用）。
    交给一个与 GUI 无关、隐藏的 ``cmd`` 去等 2 秒再拉起安装向导，两边都干净。

    这段逻辑放在 infra 层（而不是 UI 层）：项目约定业务模块不得直接调用
    ``subprocess``，所有平台相关调用集中在 infra / platform_utils。

    返回:
        ``True`` 表示已成功安排；``False`` 表示非 Windows 平台或路径为空。
    """
    from infra import platform_utils

    if not platform_utils.IS_WINDOWS:
        return False
    if not str(installer_path or "").strip():
        logger.warning("安装包路径为空，取消退出后启动")
        return False

    cmdline = build_deferred_install_cmdline(installer_path)
    try:
        # 关键：把整条命令作为**一个字符串**传入（见 build_deferred_install_cmdline）。
        subprocess.Popen(cmdline, creationflags=_CREATE_NO_WINDOW, close_fds=True)
    except Exception:  # noqa: BLE001 - 启动守护失败则退回到手动方式
        logger.exception("安排安装程序失败")
        return False

    logger.info("已安排退出后启动安装程序: %s", installer_path)
    return True
