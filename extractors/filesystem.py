"""
文件系统日期提取器
从文件的修改时间、创建时间等系统属性中提取日期
"""
import os
from datetime import datetime
from typing import Optional
import logging
from .base import DateExtractor

logger = logging.getLogger(__name__)


class FileSystemDateExtractor(DateExtractor):
    """文件系统日期提取器"""

    def extract(self, file_path: str) -> Optional[datetime]:
        """从文件系统属性中提取日期"""
        try:
            # 获取文件的修改时间
            mod_time = os.path.getmtime(file_path)
            
            # 使用修改时间作为主要时间，这是文件系统中最可靠的文件时间信息
            selected_time = mod_time
            
            # 转换为datetime对象
            date_obj = datetime.fromtimestamp(selected_time)
            
            if self._is_valid_date(date_obj):
                logger.debug(f"从文件系统获取日期: {date_obj} (文件: {file_path})")
                return date_obj
            else:
                logger.debug(f"文件系统日期超出有效范围: {date_obj}")
                return None
                
        except (OSError, ValueError) as e:
            logger.warning(f"获取文件系统日期时出错: {e} (文件: {file_path})")
            return None