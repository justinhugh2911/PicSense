# PicSense — 媒体文件整理器 / Media File Organizer

[![GitHub release](https://img.shields.io/github/v/release/justinhugh2911/PicSense?label=Release)](https://github.com/justinhugh2911/PicSense/releases/latest)

基于 **PySide6** 的桌面工具：扫描图片/视频，从 EXIF、视频元数据或文件名中识别拍摄日期，
按 `年/月/日` 归档，并把无法识别日期的文件集中处理。

A PySide6 desktop tool that scans photos/videos, extracts the capture date from EXIF,
video metadata or the filename, then organizes files into `Year/Month/Day` folders.

**当前版本 / Current version: v1.001**（版本号唯一来源是仓库根的 `version.json`）

**目标平台 / Target platforms: Windows 10+ 与 Linux（X11 / Wayland）**

---

## 下载 / Download

| 渠道 | 链接 | 说明 |
|---|---|---|
| 最新安装包（Windows） | [PicSense_Setup_1.001.exe](https://github.com/justinhugh2911/PicSense/releases/download/v1.001/PicSense_Setup_1.001.exe) | GitHub Release 直链；发新版时替换版本号 |
| 最新发布页（推荐） | [releases/latest](https://github.com/justinhugh2911/PicSense/releases/latest) | 稳定链接，永远跳到最新版，README 无需随版本改 |
| 全部历史版本 | [Releases 列表](https://github.com/justinhugh2911/PicSense/releases) | 各版本更新说明与安装包 |
| 程序内自动更新 | 无需链接 | 客户端读 `version.json`（默认 `http://justinhugh.cn:9999/`），见[在线更新](#在线更新--online-update) |

> 直链格式固定为 `.../releases/download/<tag>/<安装包文件名>`。只要发版时 tag 用 `v<版本号>`、
> 安装包命名为 `PicSense_Setup_<版本号>.exe`，上表第一行只需替换版本号。

---

## 目录 / Table of contents

- [下载](#下载--download)
- [功能](#功能--features)
- [快速开始](#快速开始--quick-start)
- [分析缓存](#分析缓存--analysis-cache)
- [重复文件查找](#重复文件查找--duplicate-detection)
- [在线更新](#在线更新--online-update)
- [跨平台说明](#跨平台说明--cross-platform-notes)
- [打包](#打包--packaging)
- [多语言](#多语言--internationalization)
- [项目结构](#项目结构--project-structure)
- [数据文件](#数据文件--data-files)
- [自检与测试](#自检与测试--verification)
- [常见问题](#常见问题--troubleshooting)
- [开发约定](#开发约定--development-conventions)

---

## 功能 / Features

| 能力 | 说明 |
|---|---|
| 日期识别 | 多类提取器：EXIF（Pillow）、HEIF（pillow-heif）、RAW（内置 IFD）、MP4/MOV（内置 ISO BMFF）、其余视频容器（内置 EBML/RIFF/ASF）、hachoir 兜底、文件名规则、文件系统时间 |
| 日期判定 | **单文件时间点聚类**：把所有候选时间按天聚簇，取**最早的一簇**（复制/另存/转发只会产生更晚的时间戳，最早的更接近拍摄时刻）。1.000 起**已移除权重机制** |
| 文件名规则 | 「魔术工具」可视化生成正则，支持捕获组映射、时间戳（10/13/16 位）；`patterns.json` 是唯一权威来源 |
| 归档结构 | 可配置分类级别：`年` / `年/月` / `年/月/日` |
| 文件操作 | 复制 / 移动 / 符号链接；同名文件可跳过、覆盖或自动重命名 |
| 失败文件 | 无法识别日期的文件进入 `unparsed_files.json`，可预览、手动改日期/改名后重试 |
| 元数据编辑 | 写 EXIF 拍摄时间（无损，不重新编码）、PNG 文本块、MP4 `©day`、文件时间戳 |
| 文件属性 | 预览/列表中右键或 `Ctrl+I`：直接改名、改修改时间、改创建时间（仅 Windows） |
| 分析缓存 | SQLite 缓存"文件→日期"，未变化的文件第二次分析直接命中，规则一改自动失效 |
| 重复文件 | `Ctrl+D` 三级流水线（大小分组 → 模糊哈希 → 全量哈希）查找内容重复，只报告不自动删除 |
| 清理空文件夹 | `Ctrl+E`：删除目标路径下被搬空的目录（`A/B/C` 全空时一起删到 `A`），目标路径本身保留 |
| 统计报告 | 每个提取器的提取率/采纳率、年份分布、最有用/最没用的正则规则、日期候选冲突清单 |
| 多语言 | 中文 / English 实时切换 |
| 多进程 | 分析阶段可用多进程加速（可配置进程数与批大小） |

### 快捷键

| 快捷键 | 功能 |
|---|---|
| `Ctrl+R` | 查看分析报告 |
| `Ctrl+P` | 查看正则规则健康度 |
| `Ctrl+L` | 大图预览 |
| `Ctrl+I` | 文件属性（改名 / 修改时间） |
| `Ctrl+D` | 查找重复文件 |
| `Ctrl+E` | 清理空文件夹 |
| `Ctrl+Shift+S` | 写入元数据 + 文件时间（EXIF / PNG / MP4） |
| `Ctrl+Q` | 退出 |

「视图」菜单里还有两个**可直接勾选**的开关（勾选状态立刻写回 `config.json`）：

| 菜单项 | 配置键 | 作用 |
|---|---|---|
| 使用分析缓存 | `use_analysis_cache` | 文件大小与修改时间未变时复用上次的识别结果 |
| 生成分析日志 | `enable_extraction_log` | 分析后在 `logs/` 下生成 `extraction_时间.txt`，逐文件记录采用日期 / 提取器 / 规则 / 候选冲突 |

---

## 快速开始 / Quick start

### 1. 安装依赖

```bash
python -m pip install -r requirements.txt
```

Windows 与 Linux 都有官方 wheel，**不需要**编译 libheif，也**不需要**安装 exiftool / ffmpeg。

> Python 3.10+（开发与验证环境为 CPython 3.10 / 3.12）
>
> 需要打包 / 跑静态检查时再装开发依赖：`python -m pip install -r requirements-dev.txt`
> （含 `pyinstaller`、`pyflakes`）。

### 2. 运行

```bash
python enhanced_gui_pyside6_standalone.py
```

首次运行会在程序目录生成 `config.json` 与 `patterns.json`（若缺失）。

### 3. 典型流程

1. 选择**源目录**（待整理）与**输出目录**（归档结果）
2. 点「分析」→ 生成 `date_files.json`（成功）与 `unparsed_files.json`（失败）
3. 左侧列表选中「失败文件」，调整日期 / 改名 / 写元数据（`Ctrl+I` 可直接改文件名与时间）
4. 选择操作类型（复制 / 移动 / 链接）与同名策略，点「执行」
5. `Ctrl+R` 查看分析报告（含提取率、年份分布、规则使用情况、日期冲突）
6. `Ctrl+D` 查找内容重复的文件（只报告，不动文件）；`Ctrl+E` 清理被搬空的目录

---

## 分析缓存 / Analysis cache

同一批文件被反复分析（改规则重跑、失败文件处理后重跑）时，不必每次都重新读 EXIF。

* 缓存键：`(绝对路径, 文件大小, 修改时间纳秒)`；任一变化即重新分析
* 另外绑定**配置指纹**：提取器组合 / `max_years_past` / `future_date_buffer_days` /
  文件名规则的摘要。用户改规则后旧缓存自动失效，不会出现"规则改了但结果没变"
* 存储：与去重指纹**共用一个** `data.db`（SQLite，WAL 模式），放在程序目录；表名 `file_dates`
* 开关：`config.json` 的 `use_analysis_cache`（默认 `true`），「视图」菜单可直接勾选
* 数据库损坏/只读时**自动降级为不缓存**，分析照常进行，并在报告里说明原因
* 无用的行会在每次分析后清理（只清理当前源目录下已不存在的文件），并有行数上限

报告里会显示"缓存命中 N / 重新分析 M（节省 x%）"。

---

## 重复文件查找 / Duplicate detection

`视图 → 查找重复文件`（`Ctrl+D`）会对源目录做三级流水线比对：

1. **按文件大小分组** —— 大小唯一的文件零 IO 直接排除
2. **模糊哈希** —— 同大小文件只读头部 4KB + 尾部 4KB（并把文件大小编入哈希），快速排除
3. **全量哈希** —— 只对模糊哈希相同的候选算完整 SHA-256 确认

重复判定只认 `相同大小 + 相同全量哈希`；模糊哈希**仅用于筛选**，不会用来定性。
指纹库与日期缓存共用 `data.db`（SQLite，表 `fingerprints`）记录 `(size, mtime_ns, fuzzy, full)`，
未变化的文件不重算。

**安全约束**：UI 只做查找与报告，不提供一键删除；底层 `BusinessService.resolve_duplicates()`
支持 `dry_run`，删除/移动前会重新核对文件大小，绝不碰保留项与本程序自己的数据文件。

---

## 在线更新 / Online update

> 📘 **完整的发版 + 宝塔面板部署 + Git/GitHub 上手流程**，见
> [`docs/发布与更新指南.md`](docs/发布与更新指南.md)。
> 本节只讲程序侧的行为与清单格式。

### 版本号来源

程序版本号**唯一来源是仓库根的 `version.json`**（不再写死在代码里）。`infra/updater.py`
按下面顺序读取，打包时 `.spec` 会把 `version.json` 作为数据文件打进产物：

1. 打包后：`sys._MEIPASS/version.json`
2. 程序目录：exe / json 旁边（用户可手改，用于热修复）
3. 源码运行：仓库根的 `version.json`
4. 全部缺失：回落为 `0.0.0` 并在日志里报错（绝不因为一个 JSON 缺失就打不开程序）

因此**发版只需改 `version.json` 一行，代码不用动**。

### 本程序自带的功能：检查 + 一键下载 + 正常安装向导

两个入口的行为完全一致，只是展示方式不同：

| 入口 | 行为 |
|---|---|
| **帮助 → 检查更新** | 后台拉取版本清单并弹窗告知；有新版本时可选「一键更新 / 打开发布页」 |
| **帮助 → 关于** | 弹窗显示程序信息，**同时自动检查版本**；发现新版本默认用浏览器打开发布页，也可直接点「一键更新」 |

「一键更新」的完整链路（只对**打包后的 Windows 版**生效，见 `updater.can_self_update()`）：

```
下载安装包到 %TEMP%/PicSense_update → 核对 size_bytes / SHA-256
→ 本程序关闭（先 hide 立即消失，再异步收尾，8 秒兜底强退）
→ 守护进程延时约 1 秒后启动安装包（正常安装向导，非静默）
→ 用户自己点“下一步”完成覆盖安装
```

**三个设计决定**：

1. **不静默安装**：静默安装会在用户没看到任何界面的情况下换掉整个程序，
   容易让人反感。本程序只替用户把包下好，安装向导交给用户自己确认
   （`INSTALLER_ARGS` 只含 `/CLOSEAPPLICATIONS /NORESTART`，**没有** `/SILENT`）。
2. **先退自己再启动安装程序**：Windows 上程序无法覆盖正在运行的自己，
   先启安装程序又会抢同一个 exe。交给一个延时守护进程（`cmd` 里用 `ping` 当睡眠 +
   `start ""`）去启动，两边都干净。
3. **校验不通过就删除**：SHA-256 / 大小不符时下载文件会被**直接删掉**，
   不会留下来源不明的 exe。

启用方式：**无需配置**。发布地址固定在 `infra/updater.py` 的 `DEFAULT_UPDATE_BASE`
（当前为 `http://justinhugh.cn:9999/`），客户端默认就能检查更新。需要覆盖时可以写 `config.json`：

```json
{
  "update_url": "https://镜像地址/version.json",
  "auto_install_update": false
}
```

* `update_url`：留空 = 用内置发布地址；填目录（如 `http://host:9999/`）会自动补 `/version.json`；
  填 `"none"` / `"off"` = 完全关闭检查；
* `auto_install_update = false`（默认）：发现新版本时用浏览器打开发布页；
* `auto_install_update = true`：发现新版本时自动下载安装包（**仍会弹安装向导**）。

### 版本清单格式（多架构 artifacts）

一份清单同时服务多个平台：`artifacts` 按“平台标识”分别给出下载地址与校验值，
客户端启动时用 `platform_utils.platform_key()`（如 `windows-x64` / `linux-x64` /
`macos-arm64`）挑出**自己这个平台**的包来下载：

```json
{
  "version": "1.001",
  "notes": "修复了……",
  "published_at": "2026-01-01",
  "artifacts": {
    "windows-x64": {
      "url": "https://example.com/PicSense_Setup_1.001.exe",
      "sha256": "a1b2c3…",
      "size_bytes": 45678901
    },
    "linux-x64": {
      "url": "https://example.com/PicSense-1.001.AppImage",
      "sha256": "d4e5f6…",
      "size_bytes": 48234496
    }
  }
}
```

* `version` 必填；`artifacts` 里只需放**已经构建出来**的平台；
* 某平台在 `artifacts` 里没有条目时，客户端提示“当前平台暂无安装包”，
  **绝不**误下别的平台的包（例如 Linux 用户拿到 Windows 的 `.exe`）；
* `sha256` 与 `size_bytes` 强烈建议填：一键更新会把它们当作安装包的"指纹"，不一致就拒绝安装并删除；
* **向后兼容**：若清单没有 `artifacts`（旧格式），回落到顶层的 `url` / `sha256` /
  `size_bytes` / `platform` 扁平字段，老服务器上的清单依旧可用。

**不要手写这份清单**，用脚本生成（自动算 SHA-256 与大小、多平台合并、UTF-8 无 BOM + LF）：

```bash
# 发布 Inno Setup 生成的安装包（会顺带比对文件名里的版本号是否一致）
python tools/make_release.py --artifact release/PicSense_Setup_1.001.exe \
    --base-url https://你的域名/bpicture/ --notes "1.001：修复…"
```

> 脚本会拦下"改了版本号却忘了重新生成安装包"这类事故（比对文件名里的版本号）。
> 先发 Windows、再发 Linux 两次 `make_release` 会**累加**成一份含两个平台的清单。
> 默认输出到 `release/version.json`（`release/` 已在 `.gitignore` 中）。

版本号按"数字段"比较：`1.0.10` > `1.0.9`（不是字符串比较），`1.0` 与 `1.0.0` 视为相同。
清单读不到 / 格式错 / 网络不通时**只提示，不影响主功能**。

### 需要签名级安全时的现成方案

上面这套靠 **HTTPS + SHA-256** 保证安装包没被换过（清单本身由 HTTPS 保护）。
如果将来要做到"连清单也不能被篡改"（签名元数据 + 回滚保护），直接引入
[`tufup`](https://pypi.org/project/tufup/)（MIT，基于 `python-tuf`，官方支持 PyInstaller），
不要自己写替换逻辑。

---

## 跨平台说明 / Cross-platform notes

平台差异集中在 `infra/` 的少数几个模块里，业务代码不再出现 `os.startfile` /
`platform.system()` 之类的分支。

| 模块 | 职责 |
|---|---|
| `infra/platform_utils.py` | 平台判定（`IS_WINDOWS` 等）、程序目录、用系统程序打开文件/URL、子进程去控制台窗口、文件名清洗、符号链接能力探测、Windows 长路径、`platform_key()` |
| `infra/safe_io.py` | 原子写 JSON（临时文件 + `os.replace`）、损坏文件隔离恢复 |
| `infra/log_setup.py` | 日志落盘（滚动 2MB×3）+ 全局异常钩子（含子线程） |
| `infra/operations.py` | 操作类型/同名策略的规范化（界面文案 ↔ 稳定标识符，索引映射） |
| `algorithm/date_selection.py` | 单进程与多进程**共用**的日期判定（时间点聚类，非平台相关，列在此处仅因两条路径都依赖它） |

### Windows

- 符号链接需要**管理员权限**或开启**开发者模式**（设置 → 隐私和安全性 → 开发者选项）。
  权限不足时程序会在执行前直接提示，并建议改用"复制"或"移动"。
- 程序日志：`<程序目录>/logs/app.log`；程序目录不可写时自动退到 `%LOCALAPPDATA%/PicSense/logs`。

### Linux

- 文件管理器打开文件依赖 `xdg-open`（`xdg-utils` 包），缺失时会给出明确提示。
- 视频预览依赖 Qt Multimedia 后端（GStreamer）：
  - Debian/Ubuntu: `sudo apt install libgstreamer1.0-0 gstreamer1.0-plugins-good`
  - Fedora: `sudo dnf install gstreamer1-plugins-good`
  - 缺失时预览会优雅降级为"用系统播放器打开"。
- 日志：`~/.cache/PicSense/logs/app.log`（遵循 `$XDG_CACHE_HOME`）。
- 文件系统大小写敏感：`A.JPG` 与 `a.jpg` 是两个文件；程序内部比较路径时已做归一化，
  但归档目录仍可能出现同名不同大小写的文件。

---

## 打包 / Packaging

打包**不使用任何 wrapper 脚本**，直接用 PyInstaller 调用仓库根的 `PicSense.spec`，
产物形态由环境变量 `PICSENSE_BUILD_MODE` 切换：

| 形态 | 产物 | 启动 | 适用 |
|---|---|---|---|
| `onedir`（默认） | `dist/PicSense/PicSense(.exe)` + `_internal/` | 快（约 1~2 秒） | 正式分发、需要用户改配置 |
| `onefile` | `dist/PicSense(.exe)` 单文件 | 慢（每次解包 ~170MB Qt 库，5~10 秒） | 只发一个文件、临时试用 |

```powershell
# Windows（PowerShell）
python -m PyInstaller PicSense.spec --noconfirm --clean                       # onedir（默认）
$env:PICSENSE_BUILD_MODE="onefile";  python -m PyInstaller PicSense.spec --noconfirm --clean
$env:PICSENSE_BUILD_CONSOLE="1";     python -m PyInstaller PicSense.spec --noconfirm --clean   # 带控制台，排查启动失败
$env:PICSENSE_SHIP_CONFIG="1";       python -m PyInstaller PicSense.spec --noconfirm --clean   # 连 config/patterns 一起打包
```

```bash
# Linux / macOS
PICSENSE_BUILD_MODE=onedir  pyinstaller PicSense.spec --noconfirm --clean
PICSENSE_BUILD_MODE=onefile pyinstaller PicSense.spec --noconfirm --clean
PICSENSE_BUILD_CONSOLE=1    pyinstaller PicSense.spec --noconfirm --clean
```

环境变量：

| 变量 | 作用 |
|---|---|
| `PICSENSE_BUILD_MODE` | `onedir`（默认）/ `onefile`；其它值直接报错中止 |
| `PICSENSE_BUILD_CONSOLE` | `1` = 保留控制台窗口（排查启动失败用） |
| `PICSENSE_SHIP_CONFIG` | `1` = 把当前 `config.json` / `patterns.json` 也打进包里（默认不打，避免把开发机的个人路径发给别人） |

**打包前请先自检**（见[自检与测试](#自检与测试--verification)）：

```bash
python tools/verify.py
```

**图标**：`assets/icon.ico`（多尺寸 16~256，源图 `assets/icon.png`）；运行时窗口图标也加载它。

`.spec` 会自动做这几件事（避免踩坑）：

1. 把 `version.json` 打进包内根目录（`infra/updater.py` 优先从 `sys._MEIPASS/version.json` 读）；
2. 只收集中英文 Qt 翻译（`qtbase_zh_*` / `qtbase_en*`），不全量打包几十种语言；
3. 按文件名剔除用不到的重型二进制（`libx265` / `opengl32sw` / `Qt6Quick` / `Qt6Qml` /
   `Qt6Pdf` 等，实测省 ~55MB），并做**依赖闭包保护**（被保留 DLL 依赖的项自动放回，
   例如绝不剔除 `Qt6Network`，否则 QtMultimedia 启动即崩）；
4. `onedir` 打包完成后**删除中间产物** `build/PicSense/PicSense.exe`（见下）。

> ⚠️ **不要运行 `build/PicSense/PicSense.exe`**
> 那是 PyInstaller 的中间文件，它旁边没有 `_internal/`，双击必然报
> `Failed to load Python DLL ... python3xx.dll`。真正要运行的是
> `dist/PicSense/PicSense.exe`。这个坑很常见，所以 `.spec` 会在 `COLLECT` 之后
> 把中间 exe 删掉。

**首次运行**会在可执行文件同级目录自动生成 `config.json`、`patterns.json`，
运行一次分析后再生成 `data.db`。想连配置一起分发就设 `PICSENSE_SHIP_CONFIG=1`。

### Windows 安装包（Inno Setup）

`installer/PicSense.iss` 是 Inno Setup 6 脚本，把 `onedir` 产物打成安装向导：

- 用 Inno Setup 编译器打开后按 `Ctrl+F9`，或命令行 `ISCC.exe installer/PicSense.iss`；
- 产物 `PicSense_Setup_1.001.exe`（`OutputBaseFilename` 与清单里的文件名必须一致）；
- `[Files]` 用 `Excludes` 排除 `config.json` / `patterns.json` / `data.db` / `logs`，
  **升级时不覆盖用户已调好的配置**；
- 换机器只需改脚本顶部的 `#define MyProjectDir` 与 `OutputDir`；
- `AppId` 固定不变，装过的旧版才能被覆盖升级而不是并装。

### 发布到 GitHub（可选）

仓库外层有一个 `publish_picsense.ps1`（在项目目录之外，不入库），用于以**全新历史**
推送到 `github.com/justinhugh2911/PicSense`：

```powershell
powershell -ExecutionPolicy Bypass -File "D:/pythonProject/publish_picsense.ps1"
```

脚本会先校验当前目录确实是项目根（绝不在别处尤其 System32 动 git），再 `init → add →
commit → push`；普通推送被拒时会提示手动强制推送。

---

## 多语言 / Internationalization

采用**"业务文案外部 JSON + Qt 自带 .qm"**两层，这也是多数 Qt 程序的通行做法：

### 1. 业务文案：`i18n/<语言代码>.json`

```json
{
  "_meta": {"name": "中文", "locale": "zh_CN"},
  "strings": {"app_title": "PicSense", "browse": "浏览..."}
}
```

* 程序启动时读取 `i18n/` 下所有 JSON，**覆盖/扩展**内置默认文案；
* 缺失的键自动回落到中文，不会出现空白；
* JSON 丢失或损坏时退回 `resources/languages.py` 里的出厂默认值，程序照常运行；
* 改文案**不需要动代码**，改完重启即可。

### 2. Qt 标准对话框：QTranslator + .qm

`languages.install_qt_translations()` 会加载 Qt 自带的 `qtbase_<locale>.qm`
（打包时已随 `PySide6/translations` 一起分发），让 `QFileDialog`、`QMessageBox` 的
**标准按钮/标题**跟着切换语言 —— 这部分是 Qt 的机制，与自己写的业务文案分开管理，
不要试图用 JSON 翻译它。

### 3. 新增一种语言（无需改代码）

1. 复制 `i18n/en.json` 为 `i18n/ja.json`；
2. 改 `_meta`：`name` = 菜单里显示的「日本語」，`locale` = Qt 区域代码 `ja_JP`；
3. 翻译 `strings`（键名不要改）；
4. 重启程序 → 「语言」菜单里自动出现「日本語」。

`tools/export_i18n.py` 用于把代码里的出厂默认值同步到 JSON（新增文案后跑一次）：

```bash
python tools/export_i18n.py          # 补齐缺失键，不覆盖已有翻译
python tools/export_i18n.py --check  # CI：只检查是否有遗漏
```

> 为什么不用 Qt 的 .ts/.qm 管理业务文案：.ts 需要 `pyside6-lupdate` 扫描代码、
> `lrelease` 编译，改一句文案就要走一次构建；而本项目文案量大、迭代频繁，
> 用可直接编辑的 JSON 更实用。Qt 自己的标准对话框仍走 .qm（见上）。

---

## 项目结构 / Project structure

```
enhanced_gui_pyside6_standalone.py   # 入口（仅把根目录加入 sys.path 并转发到 ui.main_window，保留旧名兼容）
PicSense.ui                          # 界面源文件（Designer 编辑，改界面只改这里）
PicSense.spec                        # PyInstaller 打包描述（onedir / onefile，含体积精简与依赖保护）
version.json                         # 版本号 / 更新说明 / 多架构 artifacts（唯一版本来源，打包进产物）
config.json  patterns.json           # 运行时配置（首次启动自动生成）
requirements.txt  requirements-dev.txt   # 运行时依赖 / 开发+打包依赖

ui/                                  # 界面层
  main_window.py                     # 主窗口 EnhancedMediaOrganizerGUI（约 3000 行）
  config_editor.py                   # 配置编辑器
  magic_tools.py                     # 正则规则可视化编辑器（约 2300 行）
  preview.py                         # 图片/视频预览（约 1600 行）
  file_dialogs.py                    # 文件属性对话框
  ui_generated.py                    # pyside6-uic 生成（勿手改，用 tools/regen_ui.py 重新生成）
  controller.py                      # GUIController：UI ↔ 业务，后台工作线程

core/                                # 业务层
  organizer.py                       # MediaOrganizer：扫描、提取、记录、报告
  service.py                         # BusinessService：分析 / 执行 / 报表 / 去重解析
  file_operations.py                 # 文件操作（安全原语 + 批量执行）
  dedup.py                           # 重复文件查找（三级流水线 + SQLite 指纹库，约 1500 行）
  parallel_analyze.py                # 多进程日期提取
  parallel_operations.py             # 多进程文件搬运

algorithm/                           # 算法层
  date_selection.py                  # 单文件时间点聚类（取代权重打分）
  layout_audit.py                    # 日期布局变更审计
  pattern_analyzer.py                # 智能正则生成

infra/                               # 基础设施
  config.py                          # ConfigManager：配置/规则加载、归一化、历史值迁移
  platform_utils.py                  # 跨平台差异（路径/符号链接/打开文件/URL/platform_key）
  safe_io.py                         # 原子写 JSON、损坏隔离
  log_setup.py                       # 日志落盘 + 全局异常钩子
  operations.py                      # 操作类型/同名策略常量与索引映射
  analysis_cache.py                  # 分析结果缓存（SQLite，表 file_dates）
  updater.py                         # 在线更新：检查 + 下载安装包（校验 SHA-256）+ 交回非静默安装向导
  dir_cleanup.py                     # 清理空文件夹

extractors/                          # 日期提取器
  base.py        # 抽象基类 + 日期范围校验
  sniffer.py     # 字节头嗅探（判断真实格式）
  dispatcher.py  # 任务分配（按格式路由到对应提取器）
  exif.py        # JPEG/PNG/TIFF/WEBP/AVIF（Pillow，含 Exif 子 IFD）
  heif.py        # HEIC/HEIF（pillow-heif）
  raw.py         # CR2/NEF/ARW/DNG（内置 TIFF/IFD 解析）
  mp4.py         # MP4/MOV（内置 ISO BMFF box 解析；HEVC/H.265 同样适用）
  video.py       # MKV/WebM/AVI/WMV 等其余容器
  video_containers.py  # 各容器的时间解析实现
  exiftool.py    # 兜底（hachoir，仅非 MP4 容器）
  filename.py    # 文件名规则匹配
  filesystem.py  # 文件系统时间（默认禁用）
  factory.py     # 提取器工厂

resources/languages.py               # 出厂中英文文案 + Qt .qm 安装
i18n/zh.json  i18n/en.json           # 界面翻译（外部 JSON，覆盖/扩展出厂文案）
assets/icon.ico  assets/icon.png     # 程序与窗口图标
installer/PicSense.iss               # Inno Setup 安装包脚本（Windows）
docs/发布与更新指南.md                # 发版 + 宝塔部署 + Git/GitHub 完整流程
tools/verify.py                      # 自检脚本（5 项检查）
tools/regen_ui.py                    # 重新生成 ui/ui_generated.py（uic + 精简导入）
tools/export_i18n.py                 # 同步 i18n JSON
tools/make_release.py                # 生成发布用 version.json（算 SHA-256/大小、多平台合并）
tests/                               # 回归测试（unittest，20 个文件、约 377 个测试方法）
```

### 界面文件怎么维护

界面有**两份文件**，分工明确：

| 文件 | 角色 | 谁来改 |
|---|---|---|
| `PicSense.ui` | **源头**（Designer 工程） | 改界面**只改这里** |
| `ui/ui_generated.py` | `pyside6-uic` 生成，程序真正 `import` 的 | **永远不要手改** |

改完 `.ui` 后执行一条命令即可（内部调用 uic，再自动删掉用不到的导入）：

```bash
python tools/regen_ui.py            # 重新生成
python tools/regen_ui.py --check    # 只检查是否同步（提交前 / CI）
```

> **为什么需要这一步**：直接跑 `pyside6-uic` 会一次性导入一整套 Qt 类型
> （本项目实测 **26 个用不到的**），IDE 里刷出一片警告；手工删又会在下次生成时被覆盖。
> `regen_ui.py` 用 AST 算出真正被引用的名字，只保留这些，两步合一。
>
> **改了 `.ui` 忘记重新生成**是这条链路上最隐蔽的错误：程序照常运行，
> 只是界面停留在旧版本。所以 `tools/verify.py` 把它做成了固定检查项
> （第 4 项「UI 同步」），一旦不同步直接 FAIL 并打印修复命令。

数据流：

```
主窗口(EnhancedMediaOrganizerGUI) → GUIController → BusinessService → MediaOrganizer / 文件操作
                                        │                   │
                                        └──── progress/信号 ─┘
```

### 日期判定流程

```
文件 → 字节头嗅探(sniffer) → 任务分配(dispatcher) → 各提取器给出候选
                                                          ↓
                                          单文件时间点聚类(date_selection)
                                                          ↓
                                              取**最早的那一簇**
```

**为什么取最早**：复制、另存、转发、下载只会产生一个**更晚**的时间戳，
所以同一文件的所有候选时间里，最早的那个最接近拍摄时刻。
差值 ≤ 1 天视为同一事件（同一簇）；超过 1 天则判定为不同事件，取更早者。
1904/1970 这类"未设置"占位值会被判为不合理而剔除。

### 提取器覆盖范围

| 格式 | 提取器 | 依赖 |
|---|---|---|
| JPEG / PNG / TIFF / WEBP / AVIF | `exif.py` | Pillow |
| HEIC / HEIF | `heif.py` | pillow-heif |
| CR2 / NEF / ARW / DNG | `raw.py` | 无（内置解析） |
| ISO BMFF（.mp4 .mov .m4v .3gp .3g2） | `mp4.py` | 无（内置解析） |
| Matroska（.mkv .webm） | `video.py` | 无（内置 EBML 解析） |
| AVI（.avi） | `video.py` | 无（内置 RIFF 解析） |
| ASF（.wmv .asf） | `video.py` | 无（内置解析） |
| TS / PS / RM / FLV / OGG | `video.py` | 容器层无拍摄时间，交由文件名 |
| 其余（兜底） | `exiftool.py` | hachoir（仅非 MP4 容器） |
| 全部 | `filename.py` | 无 |

---

## 数据文件 / Data files

| 文件 | 作用 | 说明 |
|---|---|---|
| `config.json` | 系统配置 | 路径、操作类型、分类级别、提取器启用状态等。**只保存 ASCII 标识符**（`link/copy/move`、`skip/overwrite/rename`） |
| `patterns.json` | 文件名正则规则 | **唯一权威来源**；由魔术工具/配置编辑器维护。`config.json` 里不再存副本 |
| `date_files.json` | 成功识别结果 | `{"files": {"2024-5-1": {"a.jpg": {"path": ..., "extractor": ...}}}}` |
| `unparsed_files.json` | 失败清单 | 键为文件名，值为 `{path, extractor, reason}` |
| `processing_stats.json` | 统计信息 | 处理数量与耗时 |
| `data.db` | 分析缓存 + 去重指纹（**同一个库**） | SQLite；表 `file_dates` 存日期缓存、`fingerprints` 存去重指纹。可安全删除（会重建，只是下次变慢）。历史上分散的 `analysis_cache.db` / `dedup_fingerprints.db` 启动时会自动清理合并 |

> 前三个记录文件都是**原子写入**：崩溃/断电后要么是旧内容、要么是完整新内容。
> 读取到损坏文件时会先改名为 `*.corrupt-时间戳` 保留证据，再以空记录启动，并在界面上提示。

### 关键配置项（默认值取自 `infra/config.py` 的 `_create_default_config`）

| 键 | 默认 | 说明 |
|---|---|---|
| `file_operation` | `link` | 操作类型：`link` / `copy` / `move` |
| `exist_action` | `skip` | 同名处理：`skip` / `overwrite` / `rename` |
| `classification_level` | `day` | 分类级别：`year` / `month` / `day` |
| `use_analysis_cache` | `true` | 复用未变化文件的分析结果。**「视图」菜单可直接勾选** |
| `enable_extraction_log` | `false` | 在 `logs/` 下生成逐文件分析日志。**「视图」菜单可直接勾选** |
| `use_format_dispatcher` | `true` | 按字节头识别真实格式并只派发给能处理它的提取器；关闭则退回"所有提取器都试一遍" |
| `generate_report` | `true` | 分析完成后是否生成报告文件。关闭不影响整理本身 |
| `scan_all_files` | `false` | 只处理已知媒体格式；开启后任意文件都会进入分析 |
| `use_multiprocess` | `true` | 分析阶段使用多进程 |
| `multiprocess_num` | `0` | 多进程数量（0 = 自动检测 CPU 核心数） |
| `multiprocess_batch_size` | `150` | 多进程每批处理文件数 |
| `max_years_past` | `30` | 早于「当前年份 − N」的日期一律判为非法 |
| `max_year_limit` | `2050` | 最大年份限制 |
| `future_date_buffer_days` | `0` | 允许的未来日期缓冲（**按天**计，不是按年近似） |
| `correct_mtime_on_operation` | `true` | 执行操作时自动矫正文件修改时间 |
| `update_url` | `""` | 版本清单地址；空 = 用内置发布地址，`none` = 关闭检查 |
| `auto_install_update` | `false` | 发现新版本时是否自动下载安装包（仍会弹安装向导） |

> 权重机制（`weight`）已在 1.000 版移除：日期由单文件时间点聚类判定，
> 不再有"来源 A 恒胜来源 B"的固定偏好。旧配置里 `date_extractors[].weight`
> 字段启动时自动清除（见 `config.py` 的 `_migrate_drop_weights`）。

---

## 自检与测试 / Verification

```bash
python tools/verify.py          # 完整检查（编译 + pyflakes + 回归用例 + UI 同步 + 无头 GUI 冒烟）
python tools/verify.py --quick  # 跳过单元测试（只做编译 + 静态检查 + UI 同步 + 冒烟）
python -m unittest discover -s tests -t . -v
```

`tools/verify.py` 的 5 项检查：

| # | 检查项 | 内容 |
|---|---|---|
| 1 | 语法编译 | 所有 `.py` 能否 compile |
| 2 | 静态检查 | pyflakes（未定义名 / 重复键等致命项；未装则跳过） |
| 3 | 单元/回归测试 | `tests/` 全部用例（`--quick` 时跳过） |
| 4 | UI 同步 | `PicSense.ui` 与 `ui_generated.py` 是否一致（防"改了 .ui 没重新生成"） |
| 5 | GUI 冒烟 | 无头构造主窗口，验证菜单、下拉框、配置读写、多语言刷新 |

无头环境下运行界面相关代码：

```bash
# Linux / CI
QT_QPA_PLATFORM=offscreen python tools/verify.py
# Windows PowerShell
$env:QT_QPA_PLATFORM="offscreen"; python tools\verify.py
```

---

## 常见问题 / Troubleshooting

**Q: 点「执行」后每个文件都失败，提示 "未知的操作类型"？**
旧版本的"保存配置"会把界面文案（如"复制"）写进 `config.json`，导致执行阶段被判为未知操作。
现在启动时会自动把这类脏值纠正为 `copy/move/link`，界面也只写 ASCII 标识符。若你的配置仍然异常，
删掉 `config.json` 后重启即可重新生成。

**Q: 链接操作报"客户端没有所需的特权"/"Operation not permitted"？**
Windows 需要管理员权限或开启开发者模式；Linux 需要文件系统支持符号链接（FAT/exFAT 不支持，
SMB/NAS 视服务端配置）。程序会在执行前探测并提示，建议改用复制/移动。

**Q: 照片全被归到"文件修改时间"，日期明显不对？**
依次检查：① 魔术工具里的文件名规则是否能匹配你的命名（可用「测试」面板）；
② 照片是否根本没有 EXIF（微信/QQ 传输常会剥离）；③ HEIC 需要 `pillow-heif`：
`python -m pip install pillow-heif`。日志里会记录元数据读取失败的原因。

**Q: 视频预览黑屏？**
Linux 缺少 GStreamer 插件（见上文安装命令）；Windows 极少数精简版系统缺少 WMF 组件。
此时可双击列表项用系统播放器打开。

**Q: 第二次分析为什么"秒完成"？结果是新的吗？**
分析缓存命中了未变化的文件（文件大小和修改时间都没变）。改过规则后缓存自动失效，
会完整重跑；报告里会写明"缓存命中 N / 重新分析 M"。想强制全量重算：删除 `data.db`
或把 `config.json` 的 `use_analysis_cache` 设为 `false`（也可在「视图」菜单取消勾选）。

**Q: 报告的"日期候选冲突"是什么？**
不同提取器对同一个文件给出了相差超过 1 天的日期（通常是照片被改过名、或 EXIF 被编辑过）。
程序按**单文件时间点聚类**（取最早的一簇，见 `algorithm/date_selection.py`）得出结论，
并把分歧列出来让你人工复核——这是判断识别结果可不可信最直接的信号。
（1.000 版起已不再使用权重，权重机制整体移除。）

**Q: 重复文件能不能一键删除？**
目前刻意不提供。`视图 → 查找重复文件` 只出报告；如需批量处理，用
`BusinessService.resolve_duplicates(..., dry_run=True)` 先预览，确认后把 `dry_run` 改成
`False`，默认动作是"移动到目标目录"而不是直接删除。

**Q: 为什么 Linux 上改不了"创建时间"？**
POSIX 的 `ctime` 是 inode 变更时间，由内核维护，任何用户态 API 都无法设置；
界面上该字段会置灰并说明。修改时间/访问时间在两端都可用。

**Q: 程序启动闪退 / 没有任何提示？**
查看日志：Windows `<程序目录>/logs/app.log`，Linux `~/.cache/PicSense/logs/app.log`。
界面里「视图 → 显示日志 → 打开日志文件」也能直接打开。

**Q: 打包后双击 `build/PicSense/PicSense.exe` 报 "Failed to load Python DLL"？**
那是 PyInstaller 的中间产物，旁边没有 `_internal/`。要运行的是 `dist/PicSense/PicSense.exe`；
`.spec` 已在打包完成后自动删除该中间 exe。

---

## 开发约定 / Development conventions

- **平台相关代码只允许出现在 `infra/platform_utils`（及 infra 层）**。禁止在业务模块里直接
  `os.startfile` / `platform.system()` / `subprocess`。
- **配置与记录只允许存稳定标识符**，界面文案必须经过 `operations.normalize_*` 转换。
- **文件名规则只允许存在 `patterns.json`**，`config.json` 不得再存副本（历史上两份互相打架）。
- **写 JSON 一律用 `safe_io.atomic_write_json`**；读用 `safe_io.read_json_file`。
- **不要预先删除既有目标文件**：移动/复制都走 `.part` → 校验 → `os.replace`。
- **日期判定原则**：单文件时间点聚类，取**最早的一簇**（复制/另存只会产生更晚的时间戳）。
  不要再引入"来源 A 恒胜来源 B"的固定权重——实测同一对提取器在不同文件上谁对谁错完全相反。
- 新增界面文案时，`resources/languages.py` 的 `zh` / `en` 必须同时补齐
  （`tests/test_regressions.py::TestLanguages` 会校验键的一致性）。
- 修改 `patterns.json` 中的正则请转义 `.`，否则 `(\d{4}).(\d{2})` 里的点会匹配任意字符。
- **规则必须"可达"**：匹配是"按顺序、命中第一个就返回"。排在通用规则
  `^(.*?)(\d{13})(.*)$` 之后、又要求 `(\d{13})` 的规则**永远不可能执行**
  （范围被超集覆盖、取到同一个数字）。要按平台区分统计，就把具体规则**挪到通用规则之前**。
  `tests/test_pattern_pruning.py` 会自动检查默认规则里没有这种"影子规则"。
- 提交前跑 `python tools/verify.py`。

### 测试布局（`tests/`，20 个文件、约 377 个测试方法）

| 文件 | 覆盖内容 |
|---|---|
| `test_regressions.py` | 历史缺陷回归（操作类型、数据丢失、记录损坏、文件名解析、i18n、端到端） |
| `test_cache_and_report.py` | 分析缓存命中/失效/降级、报告统计口径、规则单一来源 |
| `test_extractor_pipeline.py` | 提取器筛选可靠性（元数据优先、如实失败、冲突记录、日期范围、扫描范围） |
| `test_dedup.py` | 去重三级流水线的正确性与安全性（含"头尾相同中间不同"这类必须靠全量哈希区分的用例） |
| `test_sniffer_dispatch.py` | 字节头嗅探与格式派发 |
| `test_mp4_formats.py` / `test_raw_formats.py` / `test_video_containers.py` | MP4 / RAW / 其余视频容器的时间解析 |
| `test_layout_audit.py` | 日期布局变更审计 |
| `test_pattern_pruning.py` | 默认规则里没有"影子规则" |
| `test_empty_dir_cleanup.py` | 清理空文件夹（连锁删除、绝不删根/文件、保留 logs 与回收站类目录） |
| `test_report_stats.py` | 报告统计口径 |
| `test_analysis_options.py` | 分析选项（缓存/日志等开关） |
| `test_same_file.py` | 同名/同文件边界 |
| `test_updater.py` / `test_release_flow.py` | 更新检查、清单解析（artifacts/扁平）、下载地址解析、发版流程 |
| `test_build_spec.py` | `PicSense.spec` 关键约定（打包 version.json 等） |
| `test_ui_sync.py` | `.ui` 与 `ui_generated.py` 同步 |
| `test_extractor_i18n.py` / `test_log_cleanup.py` | 提取器文案 i18n / 日志清理 |

### 已修复的历史缺陷（勿回退）

| 类别 | 症状 | 现在的做法 |
|---|---|---|
| 操作类型 | 界面文案被当标识符 → 所有文件操作失败 | `operations` 模块 + 索引映射 + 旧值自动迁移 |
| 数据丢失 | 跨盘移动"先删目标再移动"，失败即丢文件 | 只对 EXDEV 回退；`.part` → 校验 → 原子替换 → 再删源 |
| 数据丢失 | 链接覆盖"先 unlink 再 symlink" | 先建临时链接再 `os.replace` |
| 记录损坏 | `open(w)` 截断写入，崩溃即半个 JSON | `safe_io.atomic_write_json` |
| 记录丢失 | 读损坏即静默清空历史 | 隔离为 `*.corrupt-*` 并提示 |
| 文件"消失" | 同名文件以 basename 作键互相覆盖 | 按完整路径求差集，冲突项进失败清单 |
| 文件名识别 | `YYYYMMDD` 全被判死（相机命名命中率 0） | 先匹配 8/14 位紧凑日期，再做邻位检查 |
| 时分秒 | `2025-03-15-12-30-45` 丢成 `00:00:00` | 越具体的模式越先匹配 |
| PNG 元数据 | 临时文件 `.temp` 导致 `unknown file extension` 永远失败 | 显式 `format="PNG"` + 原子替换 |
| 菜单 | 三个顶级菜单为空、报告/退出不可达 | 代码补齐 action 并支持快捷键 |
| 打包 | 无 spec / 无依赖清单 / 缺 piexif 声明 | `PicSense.spec` + `requirements*.txt` + Inno Setup 脚本 |
| 规则来源 | `config.json` 内嵌规则快照，魔术工具改了不生效 | `patterns.json` 唯一权威来源，启动时自动迁移并清理内嵌副本 |
| 日期判定 | 曾用固定权重（"文件名 > EXIF"），改过名的照片被文件名覆盖真实拍摄时间 | 1.000 起移除权重，改为**单文件时间点聚类取最早簇**；启动时清除旧 `weight` 字段 |
| 重复分析 | 每轮都重读全部 EXIF | SQLite 分析缓存（文件属性 + 配置指纹双重校验） |
