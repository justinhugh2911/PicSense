"""
ExifTool日期提取器（纯 Python 实现，不依赖外部 exiftool 可执行文件）
====================================================================

覆盖 HEIC/HEIF（pillow-heif）、MP4/MOV（hachoir / mutagen / ©day）、
以及兜底的 PIL EXIF 读取。

注意：类名保留 ``ExifToolDateExtractor`` 是为了兼容既有的 config.json
（``date_extractors`` 里按名字匹配），实际并不调用 exiftool 可执行文件，
因此在 Windows 与 Linux 上行为一致，也不需要额外配置 PATH。
"""
from datetime import datetime
from typing import Optional
import logging
import os
from .base import DateExtractor

logger = logging.getLogger(__name__)


class ExifToolDateExtractor(DateExtractor):
    """使用纯 Python 库提取 HEIC/MP4 等格式的日期"""

    SUPPORTED_EXTENSIONS = (
        '.heic', '.heif', '.mp4', '.mov', '.avi', '.mkv', '.wmv',
        '.jpg', '.jpeg', '.tiff', '.png',
    )

    def extract(self, file_path: str) -> Optional[datetime]:
        """提取图片/视频的创建日期。"""
        try:
            ext = self._get_file_extension(file_path)
            if ext not in self.SUPPORTED_EXTENSIONS:
                return None

            if not os.path.exists(file_path):
                return None

            if ext in ('.heic', '.heif'):
                from .heif import extract_heic_exif_date

                return extract_heic_exif_date(file_path, validator=self._is_valid_date)
            if ext in ('.mp4', '.mov', '.avi', '.mkv', '.wmv'):
                return self._extract_video_date(file_path)
            return self._extract_standard_image_date(file_path)

        except PermissionError as exc:
            logger.warning("文件被占用或无权限读取: %s (%s)", file_path, exc)
        except Exception as e:  # noqa: BLE001
            logger.debug("使用 ExifTool 提取器处理 %s 时出错: %s", file_path, e)
        return None

    def _extract_video_date(self, file_path: str) -> Optional[datetime]:
        """
        非 MP4 容器（mkv/avi/wmv）的兜底。

        MP4/MOV 已由 :mod:`extractors.mp4` 直接解析 box 结构处理，
        比 hachoir/mutagen 可靠得多：实测 hachoir 对微信视频读出 ``1904-01-01``
        零值、mutagen 的 ``©day`` 全部缺失。因此这里**主动让出 MP4**。

        ⚠️ 绝不回退到 ``os.path.getmtime`` —— 那是"文件被复制到这台机器"的时刻。
        """
        if self._get_file_extension(file_path) in ('.mp4', '.mov', '.m4v', '.3gp', '.3g2'):
            return None  # 交给 MP4DateExtractor

        try:
            from hachoir.parser import createParser
            from hachoir.metadata import extractMetadata

            parser = createParser(file_path)
            if parser:
                metadata = extractMetadata(parser)
                if metadata and metadata.has("creation_date"):
                    creation_date = metadata.get("creation_date")
                    if creation_date:
                        dt = datetime.fromisoformat(str(creation_date))
                        # 1904-01-01 是 QuickTime 零值，不能当日期
                        if dt.year >= 1900 and self._is_valid_date(dt):
                            logger.debug(f"从 {file_path} (hachoir) 提取的日期: {dt}")
                            return dt
        except ImportError:
            logger.debug("hachoir未安装，跳过此方法")
        except Exception as e:
            logger.debug(f"hachoir 解析失败: {e}")
        return None

    def _extract_standard_image_date(self, file_path: str) -> Optional[datetime]:
        """
        图片兜底：复用 :func:`extractors.exif.read_date_from_exif`。

        过去这里复制了一份几乎相同的 EXIF 解析，且标签列表不一致
        （少了 40091/40092 两个亚秒标签），两份实现很容易分叉。
        """
        from .exif import read_date_from_exif

        return read_date_from_exif(file_path, validator=self._is_valid_date)


    def _get_file_extension(self, file_path: str) -> str:
        """获取文件扩展名（大小写不敏感；无扩展名时返回空串）。"""
        return os.path.splitext(os.path.basename(str(file_path)))[1].lower()