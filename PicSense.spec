# -*- mode: python ; coding: utf-8 -*-
"""
PyInstaller 打包描述（Windows / Linux 通用，支持两种产物形态）
=============================================================

用法（推荐用 build/ 下的脚本，它们会先跑自检再打包）::

    # 目录模式（默认）：dist/PicSense/PicSense(.exe) + _internal/
    set PICSENSE_BUILD_MODE=onedir  && pyinstaller PicSense.spec --noconfirm --clean
    PICSENSE_BUILD_MODE=onedir pyinstaller PicSense.spec --noconfirm --clean

    # 单文件模式：只有一个可执行文件
    set PICSENSE_BUILD_MODE=onefile && pyinstaller PicSense.spec --noconfirm --clean

    # 需要看到控制台输出（排查启动失败时用）
    set PICSENSE_BUILD_CONSOLE=1 && ...

环境变量
--------
PICSENSE_BUILD_MODE      ``onedir``（默认）| ``onefile``
PICSENSE_BUILD_CONSOLE   ``1`` = 保留控制台窗口（仅用于排查问题）

为什么要用目录模式作默认
------------------------
单文件模式每次启动都要把 ~170MB 的 Qt 库解包到临时目录：启动慢（首次 5~10 秒），
且 ``sys._MEIPASS`` 里的配置/日志退出后丢失。目录模式启动快、配置可编辑、便于增量更新。
单文件模式的价值是"只发一个文件"，适合临时分发。

关于 build/ 目录里的 exe（重要）
--------------------------------
``build/PicSense/PicSense.exe`` 是 PyInstaller 的**中间产物**，它旁边没有
``_internal/`` 目录，直接双击必然报
``Failed to load Python DLL ... python312.dll``。
这不是打包失败，而是跑错了文件。COLLECT 之后本脚本会**自动删掉这个中间 exe**，
避免再被误运行。
"""

import os
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

PROJECT_DIR = Path(SPECPATH).resolve()

# ---- 构建参数（由环境变量控制，便于脚本传参）----
BUILD_MODE = os.environ.get("PICSENSE_BUILD_MODE", "onedir").strip().lower()
if BUILD_MODE not in ("onedir", "onefile"):
    raise SystemExit(f"PICSENSE_BUILD_MODE 只能是 onedir 或 onefile，收到: {BUILD_MODE!r}")
WITH_CONSOLE = os.environ.get("PICSENSE_BUILD_CONSOLE", "").strip() in ("1", "true", "yes")

APP_NAME = "PicSense"
ICON_FILE = PROJECT_DIR / "assets" / "icon.ico"
ICON = str(ICON_FILE) if ICON_FILE.exists() else None

# ---- 随包分发的外部数据文件 ----
# 只放运行时真正需要、且**用户可能想改**的文件：
#   * version.json  版本号与更新说明（**唯一版本来源**，必须打进去）
#   * i18n/*.json   界面翻译（新增语言只需加一个 json，不改代码）
#   * config.json / patterns.json 由程序首次运行时自动生成，
#     不要把开发机上的个人路径打进分发包（旧版本会连带 source_dir 一起发出去）
datas = []

_version_file = PROJECT_DIR / "version.json"
if _version_file.is_file():
    # 放在包内的根目录：infra/updater.py 会优先从 sys._MEIPASS/version.json 读
    datas.append((str(_version_file), "."))
else:
    # 缺了它程序仍然能启动（版本号回落为 0.0.0），但更新检查会失效，所以提前叫醒
    print("[spec] 警告：缺少 version.json，打包后的程序将无法确定版本号！")

i18n_dir = PROJECT_DIR / "i18n"
if i18n_dir.is_dir():
    datas.append((str(i18n_dir), "i18n"))

if os.environ.get("PICSENSE_SHIP_CONFIG", "").strip() in ("1", "true", "yes"):
    for name in ("config.json", "patterns.json"):
        candidate = PROJECT_DIR / name
        if candidate.exists():
            datas.append((str(candidate), "."))

# ---- 第三方库的隐藏导入 ----
# 注意：collect_submodules / collect_data_files 会启动一个"隔离子进程"（走命名管道）。
# 在某些受限环境（CI 容器、安全沙箱）里创建管道会被拒绝，进而让**整个打包中断**。
# 因此这里逐个 try/except：拿不到就退回静态列表，绝不因为一个可选库而让打包失败。
hiddenimports = []


def _safe_collect_submodules(package):
    try:
        return collect_submodules(package)
    except Exception as exc:  # noqa: BLE001
        print(f"[spec] collect_submodules({package}) 失败，已跳过: {exc}")
        return []


def _safe_collect_data_files(package):
    try:
        return collect_data_files(package)
    except Exception as exc:  # noqa: BLE001
        print(f"[spec] collect_data_files({package}) 失败，已跳过: {exc}")
        return []


hiddenimports += _safe_collect_submodules("pillow_heif")
hiddenimports += _safe_collect_submodules("hachoir.parser")
# 注意：**不要** collect_submodules("hachoir.metadata")。
# 那会把 hachoir 自带的 Qt/Gtk 图形界面、CSV 导出、profiler 一并打进来，
# 而本程序只用 ``metadata.extractMetadata(...).get("creation_date")`` 这一个 API。
# 多余的部分还会在构建日志里制造 "PyQt4 / gi 缺失" 的噪音警告。
hiddenimports += ["hachoir.metadata"]

# 静态兜底：即使 collect_submodules 失败（受限环境里它会因命名管道被拒而失败），
# 这些动态导入的模块也必须打进去，否则运行时会 ModuleNotFoundError。
hiddenimports += [
    "pillow_heif",
    "hachoir",
    "hachoir.parser",
    "hachoir.parser.guess",        # createParser() 内部按格式动态导入，靠它分派
    "hachoir.parser.video",        # mp4/mkv/avi/wmv 都在这里
    "hachoir.parser.audio",
    "hachoir.parser.image",
    "hachoir.parser.container",
    "hachoir.parser.common",
    "hachoir.metadata",
    "piexif",
    "mutagen",
    "mutagen.mp4",
    "mutagen.easymp4",
]

datas += _safe_collect_data_files("pillow_heif")

# ---- Qt 自带的翻译文件（让 QFileDialog / QMessageBox 等标准按钮也会本地化）----
# 只保留中英文：上层目录里有几十种语言的 .qm，全量打包纯属浪费空间。
try:
    from PySide6.QtCore import QLibraryInfo

    qt_translations = QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)
    if qt_translations and os.path.isdir(qt_translations):
        _kept_qm = 0
        for _name in os.listdir(qt_translations):
            if not _name.endswith(".qm"):
                continue
            # 只收 zh / en 相关（如 qtbase_zh_CN.qm、qtbase_en.qm）
            if "_zh" not in _name and "_en" not in _name:
                continue
            datas.append((os.path.join(qt_translations, _name),
                          "PySide6/translations"))
            _kept_qm += 1
        print(f"[spec] Qt 翻译文件只保留中英文: {_kept_qm} 个")
except Exception:
    pass

# ---- 排除用不到的重型模块，显著减小体积 ----
excludes = [
    "tkinter", "test", "unittest", "pydoc_data", "setuptools", "pip",
    "PySide6.QtQml", "PySide6.QtQuick", "PySide6.QtQuickWidgets", "PySide6.Qt3DCore",
    "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets", "PySide6.QtWebEngineQuick",
    "PySide6.QtBluetooth", "PySide6.QtNfc", "PySide6.QtCharts",
    "PySide6.QtDataVisualization", "PySide6.QtSerialPort", "PySide6.QtTest",
    "matplotlib", "numpy", "scipy", "pandas", "IPython", "notebook",
    # 未使用的重型/无关依赖：它们被 hachoir 或 setuptools 的间接导入
    # 拖进来，占了可观体积，且构建日志里出现 pycparser.lextab 缺失警告
    # （来源是 Crypto -> cffi -> pycparser 这条我们根本不用的链）。
    "pygame", "Crypto", "cryptography", "cffi", "pycparser",
    "hachoir.metadata.qt", "hachoir.metadata.gtk", "hachoir.metadata.csv",
    "hachoir.metadata.__main__", "hachoir.core.profiler",
]

block_cipher = None

# ---- 从最终产物里剔除用不到的二进制（实测省 ~57MB）----
# 注意：excludes 只管 Python 模块图，**管不了 Qt 的 DLL**。
# Qt 的库是由 hook 按目录整批收集的，所以必须在收尾阶段按文件名过滤。
# 依据是实测的 _internal 体积构成（PySide6 占 164.9MB）。
_UNNEEDED_BINARY_PATTERNS = (
    "libx265",            # HEVC 编码器 —— 本程序只读时间戳，从不编码视频（19.9MB）
    "opengl32sw",         # 软件 OpenGL 兜底，正常机器用系统 OpenGL（19.7MB）
    "Qt6Quick", "Qt6Qml", "Qt6QuickControls", "Qt6QuickWidgets",
    "Qt6QmlModels", "Qt6QmlWorkerScript",  # 程序不使用 QML（~11MB）
    "Qt6Pdf", "Qt6PdfWidgets",             # 不处理 PDF（~4.4MB）
    # ⚠️ 绝不能剔除 Qt6Network：QtMultimediaWidgets 依赖它，
    #    删掉后会在启动时报 "DLL load failed while importing QtMultimediaWidgets"。
    #    （体积只有 ~2MB，不值得为它冒断链的风险）
    "qmltooling", "qml",
)


def _is_unneeded_binary(entry):
    """entry 是 (dest, src, kind) 或纯路径字符串。"""
    src = entry[1] if isinstance(entry, (tuple, list)) and len(entry) > 1 else entry
    name = os.path.basename(str(src)).lower()
    return any(pat.lower() in name for pat in _UNNEEDED_BINARY_PATTERNS)


def _qt_dll_dependencies(dll_path):
    """
    粗读 PE 文件里的 "Qt6Xxx.dll" 字符串，得到它依赖哪些 Qt 模块。

    解析真正的导入表要用 pefile（不一定装了），而 Qt 的 DLL 名会以明文
    形式出现在导入表里，直接扫字符串足够判断依赖关系 —— 这正是为了拦住
    "删掉某个 DLL 导致别的 DLL 加载失败"这类事故。
    """
    import re as _re
    try:
        data = open(dll_path, "rb").read()
    except OSError:
        return set()
    return {m.decode("ascii", "ignore").lower()
            for m in _re.findall(rb"Qt6[A-Za-z]+\.dll", data)}


def _filter_binaries_safely(entries):
    """
    剔除无用二进制，但**自动保留被保留项依赖的 DLL**。

    背景：曾把 Qt6Network 加入剔除列表，结果 Qt6Multimedia.dll 因找不到它
    而在启动时报 "DLL load failed while importing QtMultimediaWidgets"。
    精简体积不能以破坏启动为代价，所以这里做一次依赖闭包检查。
    """
    import os as _os

    # 第一轮：按名单剔除
    kept, removed = [], []
    for entry in entries:
        (removed if _is_unneeded_binary(entry) else kept).append(entry)

    # 第二轮：收集"保留项"依赖的 Qt DLL 名
    needed = set()
    for entry in kept:
        src = entry[1] if isinstance(entry, (tuple, list)) and len(entry) > 1 else entry
        if str(src).lower().endswith(".dll"):
            needed |= _qt_dll_dependencies(src)

    # 第三轮：把被依赖但已剔除的项放回来
    rescued = []
    still_removed = []
    for entry in removed:
        src = entry[1] if isinstance(entry, (tuple, list)) and len(entry) > 1 else entry
        name = _os.path.basename(str(src)).lower()
        if name in needed:
            rescued.append(entry)
        else:
            still_removed.append(entry)

    if rescued:
        print("[spec] 依赖保护，已保留: "
              + ", ".join(_os.path.basename(
                  (e[1] if isinstance(e, (tuple, list)) and len(e) > 1 else e))
                  for e in rescued))
    return kept + rescued, still_removed


# 分层包结构：这些包里的模块多在函数内部延迟导入（为缩短启动时间），
# PyInstaller 的静态分析可能看不到，显式列出以免打包后运行时报 ModuleNotFoundError。
#
# ⚠️ 这里**必须**有静态兜底：collect_submodules 在受限环境（命名管道被拒）里会失败，
# 一旦它返回空列表而这里又没有硬编码，打出来的 exe 连启动都会失败。
# 下面两个列表要和新加模块保持同步 —— 漏登记的表现是"打包成功但运行时崩"。
_OUR_MODULES = {
    "infra": ["infra.config", "infra.platform_utils", "infra.safe_io",
              "infra.log_setup", "infra.operations", "infra.analysis_cache",
              "infra.updater", "infra.dir_cleanup"],
    "algorithm": ["algorithm.date_selection", "algorithm.layout_audit",
                  "algorithm.pattern_analyzer"],
    "core": ["core.organizer", "core.service", "core.file_operations", "core.dedup",
             "core.parallel_analyze", "core.parallel_operations"],
    "ui": ["ui.main_window", "ui.config_editor", "ui.magic_tools", "ui.preview",
           "ui.file_dialogs", "ui.ui_generated", "ui.controller"],
    "resources": ["resources.languages"],
    "extractors": ["extractors.base", "extractors.sniffer", "extractors.dispatcher",
                   "extractors.exif", "extractors.heif", "extractors.raw",
                   "extractors.mp4", "extractors.video", "extractors.video_containers",
                   "extractors.exiftool", "extractors.filename", "extractors.filesystem",
                   "extractors.factory"],
}

for _pkg, _fallback in _OUR_MODULES.items():
    # 两种来源都收：collect 可能因环境受限而失败，也可能因延迟导入而漏项；
    # 硬编码列表则可能忘记同步。取并集最安全（重复项 PyInstaller 会自动去重）。
    hiddenimports.extend(_safe_collect_submodules(_pkg))
    hiddenimports.extend(_fallback)

a = Analysis(
    [str(PROJECT_DIR / "enhanced_gui_pyside6_standalone.py")],
    pathex=[str(PROJECT_DIR)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
)

# ---- 按文件名剔除用不到的 Qt DLL / 插件 ----
# 必须在 Analysis 之后、EXE/COLLECT 之前执行。
# 实测收益：libx265(19.9) + opengl32sw(19.7) + Qt6Quick/Qml(11.4) + Qt6Pdf(4.4) ≈ 55MB。
_removed_bytes = 0
_original_count = len(a.binaries)
# 用带依赖保护的版本：被保留 DLL 依赖的项会自动放回来
_kept_binaries, _removed_binaries = _filter_binaries_safely(a.binaries)
for _entry in _removed_binaries:
    try:
        _removed_bytes += os.path.getsize(_entry[1])
    except OSError:
        pass
a.binaries = _kept_binaries

_kept_datas = []
for _entry in a.datas:
    if _is_unneeded_binary(_entry):
        continue
    _kept_datas.append(_entry)
a.datas = _kept_datas

print(f"[spec] 二进制: {_original_count} -> {len(a.binaries)} 项"
      f"（剔除约 {_removed_bytes / 1024 / 1024:.1f} MB）")

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

if BUILD_MODE == "onefile":
    # 单文件：所有 binaries/datas 都塞进 exe，运行时解包到临时目录
    exe = EXE(
        pyz,
        a.scripts,
        a.binaries,
        a.datas,
        [],
        name=APP_NAME,
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=False,
        runtime_tmpdir=None,
        console=WITH_CONSOLE,
        disable_windowed_traceback=False,
        argv_emulation=False,
        target_arch=None,
        codesign_identity=None,
        entitlements_file=None,
        icon=ICON,
    )
else:
    # 目录模式：exe 与 _internal/ 分离
    exe = EXE(
        pyz,
        a.scripts,
        [],
        exclude_binaries=True,
        name=APP_NAME,
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=False,
        console=WITH_CONSOLE,
        disable_windowed_traceback=False,
        argv_emulation=False,
        target_arch=None,
        codesign_identity=None,
        entitlements_file=None,
        icon=ICON,
    )
    coll = COLLECT(
        exe,
        a.binaries,
        a.zipfiles,
        a.datas,
        strip=False,
        upx=False,
        upx_exclude=[],
        name=APP_NAME,
    )

    # 删掉 build/ 里的中间 exe：它旁边没有 _internal/，直接运行只会报
    # "Failed to load Python DLL"，是新手最容易踩的坑。
    try:
        intermediate = Path(DISTPATH).parent / "build" / APP_NAME / f"{APP_NAME}.exe"
        if intermediate.exists():
            intermediate.unlink()
            print(f"[spec] 已删除中间产物（避免误运行）: {intermediate}")
    except Exception as exc:  # noqa: BLE001
        print(f"[spec] 清理中间产物失败（可忽略）: {exc}")
