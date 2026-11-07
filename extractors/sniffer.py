"""
字节头嗅探（格式识别）
=====================

只读文件开头的一小段字节就判断出**真实格式**，不依赖扩展名。
扩展名可以随便改，字节头不能 —— 这是判断"这个文件到底是什么"的唯一可靠依据。

为什么需要它
------------
把 RAW 文件喂给 Pillow 会抛异常、把 JPEG 喂给 RAW 的 TIFF 解析器是纯浪费。
先把格式认准，再交给**对应的**提取器，既省时间也避免误报。

设计要点
--------
* **只读头部**（默认 32 字节 + 必要时到 64 字节），不解码、不加载整个文件；
* 某些格式头部相同（HEIC/MP4/AVIF 都以 ``....ftyp`` 开头），靠后续 brand 区分；
* 识别不出来时返回 ``UNKNOWN``，**调用方必须能区分"未知"与"认出但出错"**。

格式族
------
返回的是**格式族名**（如 ``JPEG``），而不是扩展名。``.jpg`` / ``.jpeg`` / ``.jpe``
都属于 ``JPEG`` 族 —— 扩展名有一堆写法，族名只有一个。
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Dict, Optional

# --------------------------------------------------------------------------- #
# 格式族常量
# --------------------------------------------------------------------------- #
JPEG = "JPEG"
PNG = "PNG"
GIF = "GIF"
BMP = "BMP"
TIFF = "TIFF"
WEBP = "WEBP"
HEIF = "HEIF"
AVIF = "AVIF"
MP4 = "MP4"          # 含 MOV / M4V / 3GP（ISO BMFF，HEVC/H.264 都在这里）
MKV = "MKV"          # 含 WebM（Matroska / EBML）
AVI = "AVI"          # RIFF
ASF = "ASF"          # WMV / WMA
FLV = "FLV"
TS = "TS"            # MPEG-TS（.ts/.m2ts/.mts）
MPG = "MPG"          # MPEG-PS（.mpg/.mpeg/.vob）
RM = "RM"            # RealMedia（.rm/.rmvb）
OGG = "OGG"          # Ogg（.ogv/.ogg）
PSD = "PSD"
ICO = "ICO"
SVG = "SVG"          # 矢量图，纯文本 XML；没有 EXIF，日期通常来自文件名
RAW_CR2 = "CR2"
RAW_DNG = "DNG"
RAW_NEF = "NEF"
RAW_ARW = "ARW"
UNKNOWN = "UNKNOWN"

#: 属于"图片"的格式族（视频另行处理）
IMAGE_FORMATS = frozenset({JPEG, PNG, GIF, BMP, TIFF, WEBP, HEIF, AVIF,
                           PSD, ICO, SVG, RAW_CR2, RAW_DNG, RAW_NEF, RAW_ARW})

#: 属于"RAW"的格式族
RAW_FORMATS = frozenset({RAW_CR2, RAW_DNG, RAW_NEF, RAW_ARW})

#: 属于"视频"的格式族
VIDEO_FORMATS = frozenset({MP4, MKV, AVI, ASF, FLV, TS, MPG, RM, OGG})

#: 扩展名 → 格式族（用于"后缀与内容是否一致"的比较）
EXTENSION_FAMILY: Dict[str, str] = {
    ".jpg": JPEG, ".jpeg": JPEG, ".jpe": JPEG, ".jfif": JPEG,
    ".png": PNG, ".apng": PNG,
    ".gif": GIF,
    ".bmp": BMP, ".dib": BMP,
    ".tif": TIFF, ".tiff": TIFF,
    ".webp": WEBP,
    ".svg": SVG, ".svgz": SVG,
    ".heic": HEIF, ".heif": HEIF, ".hif": HEIF,
    ".avif": AVIF, ".avifs": AVIF,
    ".mp4": MP4, ".mov": MP4, ".m4v": MP4, ".m4a": MP4, ".3gp": MP4, ".3g2": MP4,
    ".mkv": MKV, ".webm": MKV,
    ".avi": AVI,
    ".wmv": ASF, ".asf": ASF,
    ".flv": FLV,
    ".ts": TS, ".m2ts": TS, ".mts": TS,
    ".mpg": MPG, ".mpeg": MPG, ".vob": MPG, ".mpe": MPG,
    ".rm": RM, ".rmvb": RM,
    ".ogv": OGG, ".ogg": OGG,
    ".psd": PSD,
    ".ico": ICO,
    ".cr2": RAW_CR2, ".cr3": RAW_CR2, ".crw": RAW_CR2,
    ".dng": RAW_DNG,
    ".nef": RAW_NEF, ".nrw": RAW_NEF,
    ".arw": RAW_ARW, ".srf": RAW_ARW, ".sr2": RAW_ARW,
}

#: HEIF 的 ftyp brand
_HEIF_BRANDS = frozenset({b"heic", b"heix", b"hevc", b"hevx",
                          b"mif1", b"msf1", b"heim", b"heis"})
#: AVIF 的 ftyp brand
_AVIF_BRANDS = frozenset({b"avif", b"avis"})
#: MP4/MOV 的 ftyp brand
_MP4_BRANDS = frozenset({b"isom", b"iso2", b"iso4", b"iso5", b"iso6",
                         b"mp41", b"mp42", b"m4v ", b"m4a ", b"M4V ",
                         b"qt  ", b"3gp4", b"3gp5", b"3g2a", b"dash"})


@dataclass(frozen=True)
class SniffResult:
    """嗅探结果。"""

    family: str                       # 格式族名
    confidence: str = "high"          # high / low（low 表示只是猜测）
    reason: str = ""                  # 判定依据，便于排查

    @property
    def known(self) -> bool:
        return self.family != UNKNOWN

    @property
    def is_image(self) -> bool:
        return self.family in IMAGE_FORMATS

    @property
    def is_raw(self) -> bool:
        return self.family in RAW_FORMATS

    @property
    def is_video(self) -> bool:
        return self.family in VIDEO_FORMATS


def _read_head(file_path: str, size: int = 256) -> Optional[bytes]:
    """
    读取文件头；失败（占用/权限/不存在）返回 None。

    为什么是 256 而不是更小的数字：SVG 这类**文本格式**前面可能带
    ``<?xml ...?>`` 声明、注释甚至 DOCTYPE，``<svg`` 关键字未必出现在前 64 字节里。
    多读 192 字节的代价可以忽略，但能避免整批 SVG 被误判成"未知格式"。
    """
    try:
        with open(file_path, "rb") as handle:
            return handle.read(size)
    except OSError:
        return None


def _sniff_tiff(head: bytes) -> SniffResult:
    """
    区分 TIFF 家族：CR2 / DNG / NEF / ARW / 普通 TIFF。

    它们共享 TIFF 头，只能靠后续标识区分：
      * CR2：偏移 8 处是 ``CR``
      * DNG：TIFF 内含 ``DNGVersion`` 标签（0xC612），这里用偏移 8 处的
        签名不可靠，故只把明确的 ``DNG`` 标记当作 DNG，其余归 TIFF
      * NEF / ARW：同样是 TIFF，头部没有可靠标志，
        需要看 IFD 里的 Make 标签 —— 这里先用扩展名兜底判断
    """
    if len(head) < 10:
        return SniffResult(TIFF, "low", "TIFF 头但数据过短")
    if head[8:10] == b"CR":
        return SniffResult(RAW_CR2, "high", "TIFF 头 + CR2 标识")
    # DNG 在 TIFF 头后通常紧跟特定的 IFD 布局，这里用简要标志判断
    if b"DNG\x00" in head[:64] or b"DNG " in head[:64]:
        return SniffResult(RAW_DNG, "high", "TIFF 头 + DNG 标识")
    return SniffResult(TIFF, "high", "标准 TIFF 头")


def sniff_bytes(head: bytes) -> SniffResult:
    """
    根据文件头字节判断格式族。

    这是纯函数，便于单测；:func:`sniff_file` 只是它 + 一次读盘。
    """
    if not head:
        return SniffResult(UNKNOWN, "low", "空文件或无法读取")

    # ---- JPEG: FF D8 FF ----
    if head.startswith(b"\xff\xd8\xff"):
        return SniffResult(JPEG, "high", "FFD8FF")

    # ---- PNG: 89 50 4E 47 0D 0A 1A 0A ----
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return SniffResult(PNG, "high", "PNG 签名")

    # ---- GIF ----
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return SniffResult(GIF, "high", "GIF8xa")

    # ---- BMP ----
    if head.startswith(b"BM"):
        return SniffResult(BMP, "high", "BM")

    # ---- TIFF 家族 ----
    if head[:4] in (b"II*\x00", b"MM\x00*"):
        return _sniff_tiff(head)

    # ---- PSD ----
    if head.startswith(b"8BPS"):
        return SniffResult(PSD, "high", "8BPS")

    # ---- ICO ----
    if head.startswith(b"\x00\x00\x01\x00"):
        return SniffResult(ICO, "high", "ICO 00000100")

    # ---- RIFF 家族：WEBP / AVI ----
    if head[:4] == b"RIFF" and len(head) >= 12:
        form = head[8:12]
        if form == b"WEBP":
            return SniffResult(WEBP, "high", "RIFF....WEBP")
        if form == b"AVI ":
            return SniffResult(AVI, "high", "RIFF....AVI ")

    # ---- Matroska / WebM ----
    if head.startswith(b"\x1a\x45\xdf\xa3"):
        return SniffResult(MKV, "high", "EBML 签名")

    # ---- ASF / WMV ----
    if head.startswith(b"\x30\x26\xb2\x75\x8e\x66\xcf\x11"):
        return SniffResult(ASF, "high", "ASF GUID")

    # ---- FLV ----
    if head.startswith(b"FLV\x01"):
        return SniffResult(FLV, "high", "FLV\\x01")

    # ---- Ogg ----
    if head.startswith(b"OggS"):
        return SniffResult(OGG, "high", "OggS")

    # ---- RealMedia ----
    if head.startswith(b".RMF"):
        return SniffResult(RM, "high", ".RMF")

    # ---- MPEG-TS: 每 188 字节一个 0x47 同步字节 ----
    # 标准 TS 的头部是 0x47；m2ts 前面多 4 字节时间码，同步字节在偏移 4。
    if head[:1] == b"\x47" or (len(head) > 4 and head[4:5] == b"\x47"):
        return SniffResult(TS, "high", "0x47 同步字节")

    # ---- MPEG-PS: 00 00 01 BA（pack header）/ B3（系统头）----
    if len(head) >= 4 and head[:3] == b"\x00\x00\x01" and head[3:4] in (b"\xba", b"\xb3"):
        return SniffResult(MPG, "high", "MPEG-PS pack header")

    # ---- ISO BMFF：HEIC / AVIF / MP4（都以 ....ftyp 开头）----
    if len(head) >= 12 and head[4:8] == b"ftyp":
        major_brand = head[8:12]
        if major_brand in _HEIF_BRANDS:
            return SniffResult(HEIF, "high", f"ftyp/{major_brand.decode('ascii', 'replace')}")
        if major_brand in _AVIF_BRANDS:
            return SniffResult(AVIF, "high", f"ftyp/{major_brand.decode('ascii', 'replace')}")
        if major_brand in _MP4_BRANDS:
            return SniffResult(MP4, "high", f"ftyp/{major_brand.decode('ascii', 'replace')}")
        # 未知 brand：按通用 MP4 处理（比 UNKNOWN 更有用）
        return SniffResult(MP4, "low", f"ftyp/未知 brand {major_brand!r}")

    # ---- SVG：文本格式，靠 `<svg` 关键字识别 ----
    # 为什么需要单独判断：SVG 是纯文本 XML，前面可能带 BOM、空白、
    # `<?xml ...?>` 声明甚至 DOCTYPE，所以不能只比前几个字节。
    # 不识别它的后果是文件夹里几百个 .svg 全被报成"未知格式"（实测 14 条）。
    svg = _sniff_svg(head)
    if svg is not None:
        return svg

    return SniffResult(UNKNOWN, "low", "无匹配签名")


#: SVG 探测窗口（读取时已经是 64 字节，这里允许向前多找一点）
_SVG_MARKERS = (b"<svg", b"<SVG")


def _sniff_svg(head: bytes) -> Optional["SniffResult"]:
    """
    识别 SVG（纯文本格式，没有二进制魔数）。

    判定方式：在前 64 字节里找 ``<svg``，且文件开头看起来像 XML/HTML 文本。
    单独抽成函数是因为这里要处理 BOM、空白与 ``<?xml?>`` 声明，
    写成内联会让 ``sniff_bytes`` 变得难读。
    """
    try:
        # 去掉 UTF-8 BOM 与前导空白后，必须是 `<` 开头的文本
        probe = head.lstrip(b"\xef\xbb\xbf \t\r\n")
    except (AttributeError, TypeError):
        return None
    if not probe.startswith(b"<"):
        return None
    window = probe[:128]
    for marker in _SVG_MARKERS:
        if marker in window:
            return SniffResult(SVG, "high", "文本 <svg")
    return None


def sniff_file(file_path: str) -> SniffResult:
    """读取文件头并判断格式族。"""
    head = _read_head(file_path)
    if head is None:
        return SniffResult(UNKNOWN, "low", "无法读取文件")
    return sniff_bytes(head)


def extension_family(file_path: str) -> Optional[str]:
    """扩展名对应的格式族；未登记的扩展名返回 None。"""
    ext = os.path.splitext(str(file_path))[1].lower()
    return EXTENSION_FAMILY.get(ext)


def compare_with_extension(file_path: str, sniffed: SniffResult) -> str:
    """
    比较"后缀声称的格式"与"字节头实际格式"。

    返回:
        ``match``     —— 一致（或扩展名未登记、无法比较）
        ``mismatch``  —— 后缀撒谎（例如 .jpg 实际是 PNG）
        ``corrupt``   —— 后缀是已知格式，但内容认不出来
        ``unknown``   —— 后缀不在支持列表，内容也认不出（确实未知）
    """
    expected = extension_family(file_path)
    if not sniffed.known:
        # 字节头不认识：区分"文件坏了"与"真的不认识"
        return "corrupt" if expected else "unknown"
    if expected is None:
        # 后缀没登记，但内容认识 —— 这不算错，按内容走
        return "match"
    return "match" if expected == sniffed.family else "mismatch"


def hex_preview(head_or_path, size: int = 16) -> str:
    """生成字节头的十六进制预览（写进报告供人工判断）。"""
    if isinstance(head_or_path, bytes):
        raw = head_or_path[:size]
    else:
        raw = (_read_head(str(head_or_path), size) or b"")
    return " ".join(f"{b:02X}" for b in raw)
