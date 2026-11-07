"""
日期提取器基类
"""
from abc import ABC, abstractmethod
from datetime import datetime, timedelta
from typing import Optional, Dict, Any
import logging

logger = logging.getLogger(__name__)


class DateExtractor(ABC):
    """日期提取器抽象基类"""

    def __init__(self, config: Dict[str, Any] = None):
        """
        初始化日期提取器
        
        参数:
            config: 提取器配置
        """
        self.config = config or {}
        self.name = self.config.get('name', self.__class__.__name__)
        self.enabled = self.config.get('enabled', True)

    @abstractmethod
    def extract(self, file_path: str) -> Optional[datetime]:
        """从文件中提取日期"""
        pass

    def _is_valid_date(self, dt: datetime) -> bool:
        """
        检查日期是否有效。

        规则：``[当前年份 - max_years_past, 现在 + future_date_buffer_days]``。

        注意：``future_date_buffer_days`` 按**天**计算。旧实现用
        ``future_date_buffer_days // 365`` 折算成"年"，设 300 天会被当成 0 天，
        设 365 天则把整个明年放行，语义完全不对。
        """
        if not dt:
            return False

        try:
            max_years_past = int(self.config.get('max_years_past', 30))
        except (TypeError, ValueError):
            max_years_past = 30
        try:
            buffer_days = int(self.config.get('future_date_buffer_days', 0) or 0)
        except (TypeError, ValueError):
            buffer_days = 0

        now = datetime.now()
        min_date = datetime(now.year - max_years_past, 1, 1)
        max_date = now + timedelta(days=buffer_days)
        is_valid = min_date <= dt <= max_date

        logger.debug("[DateValidator] 检查日期 %s, 允许范围: [%s, %s], result=%s",
                     dt.date(), min_date.date(), max_date.date(),
                     'PASS' if is_valid else 'FAIL')
        return is_valid
