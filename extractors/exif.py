"""
EXIF 日期提取器（Pillow）
========================

本模块同时提供**共用的 EXIF 读取函数** :func:`read_date_from_exif`：

`EXIFDateExtractor`（图片）与 `ExifToolDateExtractor`（兜底图片分支）过去各自
复制了一份"打开图片 → 取 exif → 按标签解析日期"的代码。两份实现迟早会分叉
（例如一边修了毫秒截断、另一边没修），因此统一收敛到这里。

设计要点：
* 只读 EXIF 头，不解码像素（Pillow 的 ``getexif()`` 足够）
* 图片被占用（Windows 常见）单独打 WARNING，其它异常降级为 DEBUG
* 日期字符串容错：``"YYYY:MM:DD HH:MM:SS"`` / 带毫秒 / 带时区后缀
"""
import logging
import os
from datetime import datetime
from typing import Optional

from PIL import Image

from .base import DateExtractor

logger = logging.getLogger(__name__)

#: 与**拍摄时间**相关的 EXIF 标签（按优先级排列）
#:
#: ⚠️ 这里刻意**不包含** 306 (DateTime)。
#:    306 的语义是"文件最后修改时间"，任何一次重写都会刷新它，
#:    它记录的是文件管理动作而不是拍摄瞬间 —— 与我们已经删掉的
#:    ``os.path.getmtime`` 兜底是同一类错误：数字看起来合理，
#:    却会把整批文件推向同一个日期，而任何范围校验都挡不住。
#:    读不到真正的拍摄时间时，正确的行为是**如实返回 None**。
DATE_TAG_IDS = (
    36867,  # DateTimeOriginal   —— 拍摄瞬间（最准确）
    36868,  # DateTimeDigitized  —— 数字化时间
    40091,  # SubSecDateTimeOriginal（毫秒精度，字符串形式相同）
    40092,  # SubSecDateTimeDigitized
)

#: Exif 子 IFD 的指针标签。上面的日期标签都位于这个子 IFD 里，
#: 只看 IFD0 是读不到的（详见 :func:`_iter_exif_dicts`）。
EXIF_SUB_IFD_TAG = 0x8769

#: 本提取器负责的图片格式（HEIC/HEIF 由 HEIFDateExtractor 处理，
#: RAW 由 RAWDateExtractor 处理）
SUPPORTED_EXTENSIONS = frozenset({
    ".jpg", ".jpeg", ".png", ".tiff", ".tif", ".bmp", ".webp", ".avif",
})


def get_extension(file_path: str) -> str:
    """取小写扩展名（无扩展名返回空串）。"""
    return os.path.splitext(os.path.basename(str(file_path)))[1].lower()


def parse_exif_datetime(value) -> Optional[datetime]:
    """
    解析 EXIF 的日期字符串。

    兼容：
    * ``"2025:03:15 12:30:45"``
    * ``"2025:03:15 12:30:45.123"``（截断毫秒）
    * ``"2025-03-15 12:30:45"``（个别厂商用短横线）
    """
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    candidates = {text[:19], text[:19].replace("-", ":")}
    for candidate in candidates:
        try:
            return datetime.strptime(candidate, "%Y:%m:%d %H:%M:%S")
        except ValueError:
            continue
    return None


def _iter_exif_dicts(exif_data):
    """
    依次产出 IFD0 与 Exif 子 IFD。

    这是本模块最关键的一个细节，旧实现漏掉了：

    ``img.getexif()`` **只返回 IFD0**（主 IFD）。而 ``DateTimeOriginal`` 按 EXIF
    规范位于 **Exif 子 IFD**（指针标签 0x8769）里。只查 IFD0 会读不到拍摄时间 ——
    实测佳能 RAW+JPEG 的 ``IMG_xxxx.JPG``：IFD0 里只有 ``306 DateTime``（文件修改
    时间），真正的 ``36867`` 在子 IFD 里，旧实现因此完全读不出来。

    过去之所以"看起来能用"，是因为标签表里还留着 ``306``：
    相机写入时它与拍摄时间恰好相同，把 bug 掩盖了。删除 306 之后才暴露。
    """
    yield exif_data
    try:
        sub_ifd = exif_data.get_ifd(EXIF_SUB_IFD_TAG)
    except Exception:  # noqa: BLE001 - 没有子 IFD 或格式不支持
        sub_ifd = None
    if sub_ifd:
        yield sub_ifd


def read_date_from_exif(file_path: str, validator=None) -> Optional[datetime]:
    """
    从图片文件的 EXIF 中读取拍摄时间。

    参数:
        file_path: 图片路径
        validator: 可选 ``callable(datetime) -> bool``，用于额外的日期范围校验

    返回:
        datetime 或 None
    """
    try:
        with Image.open(file_path) as img:
            exif_data = img.getexif()
            if not exif_data:
                return None
            for ifd in _iter_exif_dicts(exif_data):
                for tag_id in DATE_TAG_IDS:
                    parsed = parse_exif_datetime(ifd.get(tag_id))
                    if parsed and (validator is None or validator(parsed)):
                        return parsed
    except PermissionError as exc:
        # 文件被其它程序独占（Windows 常见）：必须在日志里能看见原因
        logger.warning("EXIF 读取失败（文件被占用或无权限）: %s (%s)", file_path, exc)
    except (OSError, AttributeError, KeyError) as exc:
        logger.debug("EXIF 读取失败 %s: %s", file_path, exc)
    except Exception as exc:  # noqa: BLE001
        logger.debug("EXIF 读取异常 %s: %s", file_path, exc)
    return None


class EXIFDateExtractor(DateExtractor):
    """图片 EXIF 日期提取器"""

    def extract(self, file_path: str) -> Optional[datetime]:
        """从图片 EXIF 中提取日期；格式不支持或无 EXIF 时返回 None。"""
        if get_extension(file_path) not in SUPPORTED_EXTENSIONS:
            return None
        return read_date_from_exif(file_path, validator=self._is_valid_date)
