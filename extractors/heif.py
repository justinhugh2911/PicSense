"""
HEIF / HEIC 日期提取器
=====================

依赖 ``pillow-heif``（纯 wheel，Windows 与 Linux 都能直接 ``pip install``）。
历史实现依赖 ``pyheif``：在 Windows 上需要自行编译 libheif，Linux 上依赖
发行版包，属于典型的"本机装不上、换台机器就崩"的跨平台阻塞点；
而且旧代码手工推算 stride 后**整幅解码**图片，既慢又容易算错。

现在统一走 ``pillow_heif.register_heif_opener()`` + ``PIL.Image.getexif()``，
只读元数据、不解码像素。缺少依赖时给出一次性明确提示，而不是静默失效。
"""

from __future__ import annotations

import logging
import os
from datetime import datetime
from typing import Optional

from .base import DateExtractor

logger = logging.getLogger(__name__)

#: EXIF 中与**拍摄时间**相关的标签（刻意排除 306 DateTime = 文件修改时间）
DATE_TAG_IDS = (36867, 36868)  # DateTimeOriginal / DateTimeDigitized

_HEIF_WARNING_ISSUED = False


def _ensure_opener() -> bool:
    """注册 HEIF 打开器（幂等）；不可用时只提示一次。"""
    global _HEIF_WARNING_ISSUED
    try:
        import pillow_heif

        pillow_heif.register_heif_opener()
        return True
    except ImportError:
        if not _HEIF_WARNING_ISSUED:
            _HEIF_WARNING_ISSUED = True
            logger.warning(
                "未安装 pillow-heif，HEIC/HEIF 文件的 EXIF 日期无法读取。"
                "安装方式: pip install pillow-heif"
            )
        return False
    except Exception as exc:  # noqa: BLE001
        if not _HEIF_WARNING_ISSUED:
            _HEIF_WARNING_ISSUED = True
            logger.warning("注册 HEIF 解码器失败: %s", exc)
        return False


def parse_exif_datetime(value) -> Optional[datetime]:
    """把 EXIF 的 ``"YYYY:MM:DD HH:MM:SS"`` 字符串解析成 datetime。"""
    if not isinstance(value, str):
        return None
    text = value.strip()
    for candidate in (text[:19], text[:19].replace("-", ":")):
        try:
            return datetime.strptime(candidate, "%Y:%m:%d %H:%M:%S")
        except ValueError:
            continue
    return None


def extract_heic_exif_date(file_path: str, validator=None) -> Optional[datetime]:
    """
    从 HEIC/HEIF 文件中读取 EXIF 拍摄时间。

    参数:
        file_path: 文件路径
        validator: 可选的 ``callable(datetime) -> bool``，用于额外校验

    返回:
        datetime 或 None
    """
    if not _ensure_opener():
        return None

    try:
        from PIL import Image

        with Image.open(file_path) as image:
            exif = image.getexif()
            if not exif:
                return None
            # DateTimeOriginal 在 Exif 子 IFD(0x8769) 里，IFD0 读不到 —— 与 exif.py 同理
            ifds = [exif]
            try:
                sub = exif.get_ifd(0x8769)
                if sub:
                    ifds.append(sub)
            except Exception:  # noqa: BLE001 - 没有子 IFD
                pass
            for ifd in ifds:
                for tag_id in DATE_TAG_IDS:
                    parsed = parse_exif_datetime(ifd.get(tag_id))
                    if parsed and (validator is None or validator(parsed)):
                        logger.debug("从 %s 的 HEIC EXIF 提取到日期: %s", file_path, parsed)
                        return parsed
    except PermissionError as exc:
        logger.warning("HEIC 文件被占用或无权限读取: %s (%s)", file_path, exc)
    except Exception as exc:  # noqa: BLE001
        logger.debug("解析 HEIC 元数据失败 %s: %s", file_path, exc)
    return None


class HEIFDateExtractor(DateExtractor):
    """HEIF/HEIC 日期提取器"""

    def extract(self, file_path: str) -> Optional[datetime]:
        if os.path.splitext(file_path)[1].lower() not in ('.heic', '.heif'):
            return None
        if not os.path.exists(file_path):
            return None
        return extract_heic_exif_date(file_path, validator=self._is_valid_date)
