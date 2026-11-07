#!/usr/bin/env python
"""
生成发布用的 version.json（自动算 SHA-256 与大小）
=================================================

为什么要有这个脚本
------------------
"检查更新"依赖一份放在服务器上的版本清单（见 ``infra/updater.py`` 的模块文档）。
手写这份 JSON 很容易出错：版本号忘了改、下载地址拼错、SHA-256 算错一个字节 ——
而这类错误的表现是**用户点了更新却下载到坏包**，事后极难排查。

本脚本把"算指纹 + 写清单"自动化：

    1. 从 ``infra/updater.py`` 读当前 ``APP_VERSION``（版本号只有一个来源）
    2. 对安装包算 SHA-256 与字节数
    3. 生成 ``version.json``（多架构 ``artifacts`` + 供旧客户端用的扁平兼容字段）
    4. 打印下一步该把它和安装包放到服务器的哪个位置

用法::

    # 【推荐】发布 Inno Setup 生成的安装包（setup.exe）
    python tools/make_release.py --artifact release/PicSense_Setup_1.001.exe \\
        --base-url https://dl.example.com/bpicture/ \\
        --notes "1.001：修复 MP4 元数据、新增清理空文件夹"

    # 没有安装包时，也可以直接压缩 onedir 产物
    python tools/make_release.py --zip-dir dist/PicSense --base-url https://.../

    # 只算指纹、不写文件（调试用）
    python tools/make_release.py --artifact xxx.exe --print-only

为什么要发布**安装包**而不是 zip
--------------------------------
安装包（Inno Setup 的 setup.exe）自带版本信息、会正确卸载旧文件，
用户双击即可完成"关闭旧程序 → 更新 → 重新启动"。
直接发 zip 会留下旧版本的残留文件（PyInstaller 每次依赖文件都在变），
所以 unless 你确定，优先用安装包。

输出默认写到 ``release/version.json``（``release/`` 已在 .gitignore 中，
避免把安装包和清单误提交进仓库）。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import zipfile
from datetime import date
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

from infra.updater import APP_VERSION  # noqa: E402
from infra import platform_utils  # noqa: E402

DEFAULT_OUTPUT_DIR = PROJECT_DIR / "release"


def sha256_of(path: Path, chunk_size: int = 1024 * 1024) -> str:
    """分块计算 SHA-256（大文件不占内存）。"""
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            chunk = handle.read(chunk_size)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


#: 安装包里"允许"的几种形态 —— 用于在生成清单时给出准确提示
_KIND_HINTS = {
    ".exe": "Windows 安装包（Inno Setup 等）",
    ".msi": "Windows 安装包（MSI）",
    ".zip": "压缩包（需要用户手动解压覆盖）",
    ".7z": "压缩包（需要用户手动解压覆盖）",
    ".tar.gz": "压缩包",
}


def describe_kind(path: Path) -> str:
    """判断发布物的形态，并提示用户该怎么装。"""
    name = path.name.lower()
    if name.endswith(".tar.gz"):
        return _KIND_HINTS[".tar.gz"]
    suffix = Path(name).suffix
    return _KIND_HINTS.get(suffix, "未识别的文件类型")


def guess_platform() -> str:
    """当前系统的发布标识（与客户端挑包用的 key 完全一致）。

    必须复用 :func:`infra.platform_utils.platform_key`：发版时写进 ``artifacts``
    的 key，要和客户端检查更新时探测出的 key 一模一样，否则“清单里明明有包，
    客户端却说没有”。以前这里 ``darwin`` 返回 "macos"、别处返回 "macos-arm64"，
    就是各写各的埋下的对不上隐患。
    """
    return platform_utils.platform_key()


def prepare_artifact(args: argparse.Namespace) -> Path:
    """
    得到要发布的**单个文件**。

    * ``--artifact``：直接用一个已存在的文件（Inno Setup 的 setup.exe 走这条）
    * ``--zip-dir``：把一个目录（通常是 onedir 产物）压成 zip
    """
    if args.artifact:
        path = Path(args.artifact).expanduser().resolve()
        if not path.is_file():
            raise SystemExit(f"找不到安装包: {path}")
        return path

    source = Path(args.zip_dir).expanduser().resolve()
    if not source.is_dir():
        raise SystemExit(f"找不到目录: {source}")

    target = Path(args.output_dir or DEFAULT_OUTPUT_DIR)
    target.mkdir(parents=True, exist_ok=True)
    zip_path = target / f"{source.name}_{APP_VERSION}.zip"
    print(f"正在压缩目录: {source} -> {zip_path}")
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for root, _dirs, files in os.walk(source):
            for name in files:
                full = Path(root) / name
                archive.write(full, full.relative_to(source))
    return zip_path


def parse_version(value: str) -> tuple:
    """``"1.001"`` → ``(1, 1)``；解析失败返回空元组。"""
    from infra.updater import parse_version as _parse

    return _parse(value)


def check_artifact_matches_version(artifact: Path, version: str) -> list:
    """
    检查安装包文件名里的版本号与 ``version`` 是否一致。

    这是发版最容易犯的错：程序里改成了 1.002，但用的还是上次 1.001 的
    setup.exe（忘记重新生成安装包）。用户会收到"提示有新版本，装上还是旧版本"，
    这种问题极难排查，所以这里直接拦下来。

    返回:
        警告信息列表（空表示一致，或文件名里没写版本号）
    """
    numbers = re.findall(r"\d+\.\d+(?:\.\d+)*", artifact.name)
    if not numbers:
        return []           # 文件名里没有版本号，无从比较，不报错

    expected = parse_version(version)
    if not expected:
        return [f"版本号 {version!r} 无法解析，跳过文件名比对"]

    warnings = []
    for found in numbers:
        if parse_version(found) != expected:
            warnings.append(
                f"安装包文件名里的版本号 {found} 与 APP_VERSION={version} 不一致。\n"
                f"  很可能你忘了用新版本重新生成安装包（Inno Setup 的 OutputBaseFilename）。")
            break
    return warnings


def build_manifest(artifact: Path, base_url: str, notes: str,
                   platform_name: str, version: str) -> dict:
    """
    组装 version.json 的内容（多架构 ``artifacts`` + 扁平兼容字段）。

    一次只构建一个平台的产物，所以 ``artifacts`` 这里只有一项；发第二个平台时
    用 :func:`merge_manifest` 把它并进已有清单，最终得到多平台的一份。

    顶层仍镜像一份 ``url`` / ``sha256`` / ``size_bytes`` / ``platform``：那是给
    **只认扁平格式的旧客户端**（升级过渡期还在用）兜底的，新客户端优先读
    ``artifacts``。
    """
    base = (base_url or "").strip()
    if base and not base.endswith("/"):
        base += "/"

    # 下载地址 = 基地址 + 文件名（文件名里的空格在这里就地替换，避免 URL 非法）
    url = (base + _url_safe_name(artifact.name)) if base else ""
    key = platform_name or guess_platform()
    entry = {
        "url": url,
        "sha256": sha256_of(artifact),
        "size_bytes": artifact.stat().st_size,
    }
    return {
        "version": version,
        "notes": (notes or "").strip(),
        "published_at": date.today().isoformat(),
        "artifacts": {key: entry},
        # ↓ 扁平兼容字段（旧客户端用），指向本次构建的平台
        "url": url,
        "sha256": entry["sha256"],
        "size_bytes": entry["size_bytes"],
        "platform": key,
    }


def _primary_platform(artifacts: dict) -> str:
    """从 ``artifacts`` 里选一个当“扁平兼容字段”的代表：优先 Windows。

    过渡期还在用旧扁平格式的客户端基本都是 Windows（本项目先发 Windows），
    所以顶层 url/sha256 指向 windows-x64 最稳妥；没有 Windows 就取字典序第一个。
    """
    if not artifacts:
        return ""
    for preferred in ("windows-x64", "windows-arm64", "windows-x86"):
        if preferred in artifacts:
            return preferred
    return sorted(str(k) for k in artifacts)[0]


def merge_manifest(existing: dict, new: dict) -> dict:
    """
    把 ``new`` 合并进 ``existing``，让同一版本的多个平台**累加**成一份清单。

    * 版本号不同 → 直接用 ``new``（发新版本，旧平台的条目作废，避免张冠李戴）；
    * 版本号相同 → 合并 ``artifacts``（各平台各占一个键），再按 :func:`_primary_platform`
      刷新顶层扁平兼容字段。

    这样“先发 Windows、再发 Linux”两次 ``make_release`` 就能得到一份含两个平台的清单，
    而不用手工拼 JSON。
    """
    if not isinstance(existing, dict) or not isinstance(existing.get("artifacts"), dict):
        return new
    if str(existing.get("version") or "") != str(new.get("version") or ""):
        return new

    merged = dict(new)
    artifacts = dict(existing.get("artifacts") or {})
    artifacts.update(new.get("artifacts") or {})
    merged["artifacts"] = artifacts

    primary = _primary_platform(artifacts)
    entry = artifacts.get(primary)
    if isinstance(entry, dict):
        merged["url"] = entry.get("url", "")
        merged["sha256"] = entry.get("sha256", "")
        merged["size_bytes"] = entry.get("size_bytes", 0)
        merged["platform"] = primary
    return merged


def _url_safe_name(name: str) -> str:
    """文件名转成 URL 里能安全使用的形式（只替换空格与括号）。"""
    return name.replace(" ", "%20").replace("(", "%28").replace(")", "%29")


def _human_size(size_bytes: int) -> str:
    value = float(size_bytes)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.2f} {unit}"
        value /= 1024
    return f"{value:.2f} GB"


def write_manifest(path: Path, text: str) -> None:
    """
    写清单文件：**UTF-8 无 BOM，且用 LF 换行**。

    这里刻意不用 ``write_text`` 的默认行为：记事本“另存为 UTF-8”、PowerShell
    ``Out-File`` / ``>`` 在 Windows 上默认会加 BOM 或 CRLF。带 BOM 的 JSON
    会让客户端报 ``Unexpected UTF-8 BOM``（内容本身没错，只是前三个字节）。
    统一用 ``newline="\\n"`` + ``encoding="utf-8"`` 写出就是干净的。
    """
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def _safe_console() -> None:
    """
    把 stdout 的编码错误策略改成 backslashreplace。

    Windows 控制台默认 GBK（cp936），下面的 ``⚠`` 符号不在 cp936 里，
    直接 print 会让**整个发版脚本在打完指纹之后崩掉** —— 反而让用户以为
    “生成失败”。降级成 ``\\u26a0`` 转义总比崩了好。
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            if stream is not None:
                stream.reconfigure(errors="backslashreplace")  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001 - 老 Python / 被重定向的 stream
            pass


def main(argv: list[str] | None = None) -> int:
    _safe_console()
    parser = argparse.ArgumentParser(
        description="生成发布用 version.json（含 SHA-256 与大小）")
    parser.add_argument("--artifact", help="要发布的安装包（zip/7z/exe）")
    parser.add_argument("--zip-dir", help="把该目录压成 zip 再发布")
    parser.add_argument("--base-url",
                        help="安装包所在目录的对外地址，例如 https://dl.example.com/bpicture/")
    parser.add_argument("--notes", default="", help="更新说明（会显示在更新对话框里）")
    parser.add_argument("--platform", default="", help="平台标识，默认按当前系统推断")
    parser.add_argument("--version", default=APP_VERSION,
                        help=f"版本号，默认取 infra/updater.py 里的 {APP_VERSION}")
    parser.add_argument("--output-dir", default="", help="输出目录，默认 release/")
    parser.add_argument("--filename", default="version.json", help="输出文件名")
    parser.add_argument("--print-only", action="store_true", help="只打印清单，不写文件")
    args = parser.parse_args(argv)

    if not args.artifact and not args.zip_dir:
        parser.error("必须提供 --artifact 或 --zip-dir 之一")

    artifact = prepare_artifact(args)

    # 先拦"版本号忘改 / 安装包忘了重新生成"这类错误
    warnings = check_artifact_matches_version(artifact, args.version)
    if warnings:
        print()
        print("⚠️  警告 / WARNING")
        for line in warnings:
            print("   " + line)

    manifest = build_manifest(artifact, args.base_url, args.notes,
                              args.platform, args.version)

    output_dir = Path(args.output_dir).expanduser() if args.output_dir else DEFAULT_OUTPUT_DIR
    output_path = output_dir / args.filename

    # 同一版本分多次发不同平台时，把新平台并进已有清单（累加成多架构）
    if output_path.is_file():
        try:
            existing = json.loads(output_path.read_text(encoding="utf-8-sig"))
            merged = merge_manifest(existing, manifest)
            if merged is not manifest:
                print(f"\n检测到同版本的已有清单，合并平台条目："
                      f"{', '.join(sorted(merged.get('artifacts', {})))}")
            manifest = merged
        except Exception as exc:  # noqa: BLE001 - 已有清单坏了就覆盖，别挡发版
            print(f"\n（读取已有清单失败，本次将覆盖：{exc}）")

    print()
    print("=" * 66)
    print(f"版本号   : {manifest['version']}")
    print(f"平台     : {manifest['platform']}")
    print(f"安装包   : {artifact.name}")
    print(f"类型     : {describe_kind(artifact)}")
    print(f"大小     : {_human_size(manifest['size_bytes'])} ({manifest['size_bytes']} 字节)")
    print(f"SHA-256  : {manifest['sha256']}")
    print(f"下载地址 : {manifest['url'] or '（未填 --base-url，请手动补 url）'}")
    print(f"已收录平台: {', '.join(sorted(manifest.get('artifacts', {}))) or '（无）'}")
    print("=" * 66)

    text = json.dumps(manifest, ensure_ascii=False, indent=2)

    if args.print_only:
        print()
        print(text)
        return 0

    output_dir.mkdir(parents=True, exist_ok=True)
    write_manifest(output_path, text + "\n")

    print()
    print(f"已写出清单: {output_path}（UTF-8 无 BOM）")

    # 清单地址 = base-url + 清单文件名（不是安装包地址，别搞混）
    base = (args.base_url or "").strip()
    if base and not base.endswith("/"):
        base += "/"
    manifest_url = (base + _url_safe_name(args.filename)) if base else ""
    package_url = (base + _url_safe_name(artifact.name)) if base else ""

    print()
    print("=" * 66)
    print("接下来的三步 / Next steps")
    print("=" * 66)
    print("1) 把这两个文件上传到宝塔的同一个目录：")
    print(f"     {artifact.name}          ← 安装包")
    print(f"     {args.filename}          ← 版本清单")
    print("   目标目录示例：/www/wwwroot/你的域名/bpicture/")
    print()
    print("2) 用浏览器逐个打开验证：")
    print(f"     清单  : {manifest_url or 'https://你的域名/bpicture/' + args.filename}")
    print(f"     安装包: {package_url or 'https://你的域名/bpicture/' + artifact.name}")
    print("     ⚠️ 清单必须直接显示 JSON 文本（不是 404、不是下载弹窗）")
    print()
    print("3) 客户端「帮助 → 检查更新」，应看到新版本号")
    print(f"    并在对话框里核对 SHA-256 前 16 位：{manifest['sha256'][:16]}…")
    if not base:
        print()
        print("  提示：加 --base-url https://你的域名/bpicture/ 可自动生成下载地址")
    return 0


if __name__ == "__main__":
    sys.exit(main())
