"""
文件名日期提取器
================

从文件名中提取日期，支持两种途径：

1. **快速年份扫描**（``_try_year_scanning``）：在文件名里寻找看起来像年份的
   4 位数字，再围绕它尝试常见日期写法。覆盖相机/手机截图这类主流命名。
2. **配置化正则**（patterns.json）：用户通过「魔术工具」自定义的规则，
   支持 ``group_mapping`` / ``ignored_groups`` / ``timestamp`` 等字段。

已修复的历史缺陷（勿回退）：
* 旧 ``_try_year_scanning`` 要求"年份后一位不能是数字"，导致 ``IMG_20250315_123456``
  这类 **YYYYMMDD** 命名（相机/Android 最常见的格式）命中率为 0；
* 带时分秒的写法永远轮不到（时间部分被丢弃成 00:00:00）；
* 未捕获 ``re.error`` —— patterns.json 里一条坏正则会让每个文件都抛异常；
* 模式命中统计在校验通过前就 +1，导致报告数据偏高；
* 10 位时间戳模式会命中"更长数字串的前 10 位"（如 13 位毫秒值），
  产生 2009 年之类的荒谬日期。
"""
import logging
import os
import re
from datetime import datetime
from typing import Dict, List, Optional

from .base import DateExtractor

logger = logging.getLogger(__name__)

# 时间戳解释结果的最小可信年份（避免把普通数字串解释成 1970/2009 年）
TIMESTAMP_MIN_YEAR = 2000

#: 内置快速扫描的"规则名"（在规则统计里用于区分"配置规则"与"内置兜底逻辑"）
BUILTIN_PATTERN_NAME = "（内置快速扫描 / built-in scan）"

# 尾部形如 ".45" / ".123" 的纯数字后缀通常是点分隔日期的组成部分，不能当扩展名去掉
_NUMERIC_SUFFIX_RE = re.compile(r"^\d+$")


class FileNameDateExtractor(DateExtractor):
    """文件名日期提取器"""

    def __init__(self, config=None):
        super().__init__(config)
        self.patterns: List[dict] = list(self.config.get('patterns', []))
        self.patterns.extend(self.config.get('custom_patterns', []))

        current_year = datetime.now().year
        max_years_past = self.config.get('max_years_past', 30)
        self.min_year = current_year - max_years_past

        # 预编译：坏正则只报一次错，不会在"每个文件"上重复抛异常
        self._compiled: List[tuple] = []
        for index, pattern_config in enumerate(self.patterns):
            pattern = pattern_config.get('pattern', '')
            name = pattern_config.get('name', f'Pattern_{index}')
            if not pattern:
                continue
            try:
                compiled = re.compile(pattern, re.IGNORECASE)
            except re.error as exc:
                logger.error("文件名模式 %r 的正则非法，已跳过: %s", name, exc)
                continue
            self._compiled.append((name, compiled, pattern_config))

        # 模式匹配统计 {pattern_name: 成功命中次数}
        self.match_stats: Dict[str, int] = {}
        #: 最近一次成功提取所依据的规则名（供分析报告做"规则采纳率"统计）
        #: 内置快速扫描命中时记为 :data:`BUILTIN_PATTERN_NAME`
        self.last_matched_pattern: str = ""

    # ------------------------------------------------------------------ #
    # 主入口
    # ------------------------------------------------------------------ #
    def extract(self, file_path: str) -> Optional[datetime]:
        """从文件名中提取日期；无法识别时返回 None。"""
        self.last_matched_pattern = ""
        try:
            filename = self._get_filename_without_extension(file_path)

            if not self._compiled:
                logger.debug("FileNameDateExtractor: 没有可用的文件名模式")

            # 第 1 步：快速年份扫描（性能最好，覆盖主流命名）
            result = self._try_year_scanning(filename)
            if result:
                self.last_matched_pattern = BUILTIN_PATTERN_NAME
                return result

            # 第 2 步：配置化正则
            return self._match_configured_patterns(filename)

        except Exception as e:  # noqa: BLE001 - 提取失败绝不应该影响整批处理
            logger.warning("FileNameDateExtractor 处理异常 %s: %s", file_path, e)
            return None

    # ------------------------------------------------------------------ #
    # 配置化正则
    # ------------------------------------------------------------------ #
    def _match_configured_patterns(self, filename: str) -> Optional[datetime]:
        for pattern_name, compiled, pattern_config in self._compiled:
            match = compiled.search(filename)
            if not match:
                continue

            dt = self._datetime_from_match(match, filename, pattern_config)
            if dt is None:
                continue

            if not self._is_valid_date(dt):
                continue

            # ✅ 只有真正产出有效日期才计入统计（旧实现在校验前就 +1，报告虚高）
            self.match_stats[pattern_name] = self.match_stats.get(pattern_name, 0) + 1
            self.last_matched_pattern = pattern_name
            return dt
        return None

    def _datetime_from_match(self, match, filename: str, pattern_config: dict) -> Optional[datetime]:
        """把一次正则匹配转换成 datetime（含时间戳与两位年份处理）。"""
        groups = match.groups()
        group_mapping = pattern_config.get('group_mapping', {}) or {}
        ignored_groups = pattern_config.get('ignored_groups', []) or []

        # 过滤被忽略的捕获组，并把映射下标平移
        filtered_groups = []
        for index, group in enumerate(groups):
            if (index + 1) not in ignored_groups:
                filtered_groups.append(group)

        adjusted_mapping = {}
        for key, original_index in group_mapping.items():
            new_index = original_index
            for ignored in ignored_groups:
                if ignored < original_index:
                    new_index -= 1
            if 0 < new_index <= len(filtered_groups):
                adjusted_mapping[key] = new_index

        # ---- 时间戳 ----
        if 'timestamp' in adjusted_mapping:
            dt = self._datetime_from_timestamp(
                match, filename, groups, filtered_groups, ignored_groups,
                adjusted_mapping['timestamp'],
            )
            if dt is not None:
                return dt
            # 时间戳解析失败则继续尝试按年月日解析
        # ---- 年月日 ----
        year = self._group_value(filtered_groups, adjusted_mapping, 'year')
        if not year:
            return None

        if len(year) == 2:
            current_year = datetime.now().year
            century = current_year // 100
            full_year = int(f"{century}{year}")
            if full_year > current_year:
                full_year = int(f"{century - 1}{year}")
            year = str(full_year)

        month = self._group_value(filtered_groups, adjusted_mapping, 'month')
        day = self._group_value(filtered_groups, adjusted_mapping, 'day')
        if not (month and day):
            return None

        hour = self._group_value(filtered_groups, adjusted_mapping, 'hour', '00')
        minute = self._group_value(filtered_groups, adjusted_mapping, 'minute', '00')
        second = self._group_value(filtered_groups, adjusted_mapping, 'second', '00')

        return self._build_datetime(year, month, day, hour, minute, second)

    @staticmethod
    def _adjusted_to_raw_index(adjusted_index: int, total_groups: int,
                               ignored_groups: List[int]) -> int:
        """把"过滤后的组序号"换算回"原始 match.groups() 的序号"（1 基）。"""
        seen = 0
        for raw_index in range(1, total_groups + 1):
            if raw_index in ignored_groups:
                continue
            seen += 1
            if seen == adjusted_index:
                return raw_index
        return 0

    def _datetime_from_timestamp(self, match, filename: str, groups, filtered_groups,
                                 ignored_groups: List[int],
                                 adjusted_index: int) -> Optional[datetime]:
        """
        把时间戳捕获组转换成 datetime。

        关键：捕获到的数字必须是"独立数字串"。否则像
        ``mmexport1678888888888``（13 位毫秒）会被 10 位模式截成前 10 位，
        得到 2023 年 3 月的错误日期。
        """
        try:
            if not (0 < adjusted_index <= len(filtered_groups)):
                return None
            raw = filtered_groups[adjusted_index - 1]
            if not raw or not raw.isdigit():
                return None

            # 换算回原始组号，再检查该数字串在文件名中的边界
            raw_index = self._adjusted_to_raw_index(adjusted_index, len(groups), ignored_groups)
            if raw_index:
                start, end = match.span(raw_index)
                if start > 0 and filename[start - 1].isdigit():
                    return None
                if end < len(filename) and filename[end].isdigit():
                    return None

            length = len(raw)
            if length == 13:
                timestamp = int(raw) / 1000
            elif length >= 16:
                timestamp = int(raw) / 1_000_000
            elif length >= 12:  # 毫秒但少了 1-2 位
                timestamp = int(raw) / 1000
            else:  # 10 位及以下视作秒
                timestamp = int(raw)

            dt = datetime.fromtimestamp(timestamp).replace(microsecond=0)
            if dt.year < TIMESTAMP_MIN_YEAR:
                return None
            return dt
        except (ValueError, OSError, OverflowError):
            return None

    # ------------------------------------------------------------------ #
    # 快速年份扫描
    # ------------------------------------------------------------------ #
    def _try_year_scanning(self, filename: str) -> Optional[datetime]:
        """
        在文件名里寻找年份并尝试解析出完整日期。

        年份必须是"数字序列的开头"（前一位不能是数字），但**允许后面紧跟数字**：
        ``20250315`` 这种紧凑写法正是最常见的相机/手机命名。
        """
        current_year = datetime.now().year
        max_year = min(current_year + 1, self._get_max_year())

        for year in range(self.min_year, max_year + 1):
            year_str = str(year)
            start_pos = 0
            while True:
                pos = filename.find(year_str, start_pos)
                if pos == -1:
                    break
                start_pos = pos + 1

                # 前一位是数字 → 这是更长数字串的一部分，不是年份
                if pos > 0 and filename[pos - 1].isdigit():
                    continue

                result = self._extract_date_around_position(filename, pos, year)
                if result:
                    return result

        return None

    def _extract_date_around_position(self, filename: str, year_pos: int, year: int) -> Optional[datetime]:
        """
        以 ``year_pos`` 处的年份为起点，尝试常见日期写法。

        顺序很重要：**越具体越先试**，否则 ``2025-03-15-12-30-45`` 会先被
        "只有日期"的分支吃掉，时分秒被丢成 00:00:00。
        """
        # 1) 紧凑 14 位：YYYYMMDDhhmmss
        seg14 = filename[year_pos:year_pos + 14]
        if len(seg14) == 14 and seg14.isdigit():
            dt = self._build_datetime(seg14[0:4], seg14[4:6], seg14[6:8],
                                      seg14[8:10], seg14[10:12], seg14[12:14])
            if dt and dt.year == year:
                return dt

        # 2) 分隔符 + 时分秒：YYYY-MM-DD-HH-mm-ss（分隔符可为 . _ - 空格）
        match = re.match(r'(\d{4})[._\- ](\d{1,2})[._\- ](\d{1,2})[._\- ](\d{1,2})[._\- ](\d{1,2})[._\- ](\d{1,2})',
                         filename[year_pos:])
        if match:
            y, mo, d, h, mi, s = match.groups()
            dt = self._build_datetime(y, mo, d, h, mi, s)
            if dt and dt.year == year:
                return dt

        # 3) 紧凑 8 位：YYYYMMDD
        seg8 = filename[year_pos:year_pos + 8]
        if len(seg8) == 8 and seg8.isdigit():
            dt = self._build_datetime(seg8[0:4], seg8[4:6], seg8[6:8])
            if dt and dt.year == year:
                return dt

        # 4) 分隔符 + 日期：YYYY-MM-DD
        match = re.match(r'(\d{4})[._\- ](\d{1,2})[._\- ](\d{1,2})', filename[year_pos:])
        if match:
            y, mo, d = match.groups()
            dt = self._build_datetime(y, mo, d)
            if dt and dt.year == year:
                return dt

        # 5) 日在前：DD-MM-YYYY / MM-DD-YYYY（年份在末尾）
        context_start = max(0, year_pos - 6)
        prefix = filename[context_start:year_pos]
        match = re.search(r'(\d{1,2})[._\- ](\d{1,2})[._\- ]$', prefix)
        if match:
            a, b = match.groups()
            # 两种顺序都试，返回第一个合法的
            for mo, d in ((a, b), (b, a)):
                dt = self._build_datetime(str(year), mo, d)
                if dt and dt.year == year:
                    return dt

        return None

    # ------------------------------------------------------------------ #
    # 工具函数
    # ------------------------------------------------------------------ #
    def _build_datetime(self, year, month, day, hour='0', minute='0', second='0') -> Optional[datetime]:
        """校验收敛的构造入口：字段非法就返回 None，绝不抛异常。"""
        try:
            y, mo, d = int(year), int(month), int(day)
            h, mi, s = int(hour or 0), int(minute or 0), int(second or 0)
        except (TypeError, ValueError):
            return None

        if not (1 <= mo <= 12 and 1 <= d <= 31):
            return None
        if not (0 <= h <= 23 and 0 <= mi <= 59 and 0 <= s <= 59):
            return None

        try:
            return datetime(y, mo, d, h, mi, s)
        except ValueError:
            return None

    def _get_max_year(self) -> int:
        """最大年份限制（来自配置，默认 2100）。"""
        return int(self.config.get('max_year_limit', 2100))

    def _get_filename_without_extension(self, file_path: str) -> str:
        """
        取得不带扩展名的文件名。

        只去掉"看起来是扩展名"的后缀：``.jpg``、``.png`` 去掉；
        ``2023.05.06.12.30.45`` 里的 ``.45`` 是纯数字，属于日期的一部分，予以保留。
        """
        basename = os.path.basename(str(file_path))
        stem, ext = os.path.splitext(basename)
        if not ext:
            return basename
        if _NUMERIC_SUFFIX_RE.match(ext[1:]):
            return basename
        return stem

    def _group_value(self, groups: list, mapping: dict, key: str, default: str = '') -> str:
        """从（已过滤的）捕获组列表中取值。"""
        index = mapping.get(key, 0)
        if 0 < index <= len(groups):
            return groups[index - 1] or default
        return default

