"""
日期变更审计模块（Date / Path Change Audit）
==========================================

解决的问题
----------
媒体文件第一次被整理时，常常还躺在"看起来有日期"的目录里
（``2023/2023-05/2023-05-01`` 等）。后续用不同的识别模式重新整理时，
同一个文件会被投递到另一个年月/年月日目录。

其实**旧路径本身就带着日期信息**，所以一次搬运 = 一次可判定的结论：

* 旧路径能解析出日期 + 新日期 → 旧分类是**对的**（保持）还是**错的**（纠正）
* 旧路径解析不出日期（平铺目录 / 无年份）→ 只能记为**未知**
* 是否有外部"真值"（EXIF 等）可以判定到底是纠正还是改错

本模块只负责：解析旧路径、比对新旧日期、判定结论、汇总统计、渲染报告。
它**不移动任何文件**，可以安全地在整理前/整理后反复调用。
"""
from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

# --------------------------------------------------------------------------- #
# 结论常量
#
# ⚠️ 设计红线（不要回退）：
#   旧路径是"上一次识别"的**输出**，它不比这一次的识别更可信。
#   所以路径**绝不**用于裁决"哪一次对" —— 它只能描述"文件从哪挪到哪"。
#   判定对错只留给外部真值（EXIF 等），且真值缺位时就是"不知道"。
# --------------------------------------------------------------------------- #
#: 文件**所在目录**的变化（纯事实，不含对错）
VERDICT_STAYED = "stayed"      # 新旧目录相同：文件没挪窝
VERDICT_MOVED = "moved"        # 新旧目录不同：文件挪窝了
VERDICT_UNKNOWN = "unknown"    # 旧目录是错目录 / 无日期 / 无法比较

#: 旧目录布局是否合法（合法只认 年/月/日 与 年/月）
LAYOUT_VALID = "valid"
LAYOUT_INVALID = "invalid"      # 错目录：日期样但非 年/月/日 或 年/月（含只有年份）
LAYOUT_ABSENT = "absent"        # 没有日期目录（平铺）

#: 外部真值（EXIF 等）与新旧日期的关系 —— 这是唯一的"对错"信号
TRUTH_MATCHES_NEW = "matches_new"    # 真值 = 新日期
TRUTH_MATCHES_OLD = "matches_old"    # 真值 = 旧目录日期
TRUTH_UNRELATED = "unrelated"        # 两边都对不上
TRUTH_UNAVAILABLE = "unavailable"    # 没有真值

#: 路径中日期目录的"精度"（只用于描述层级，不代表可信度）
PRECISION_YEAR = 3
PRECISION_MONTH = 2
PRECISION_DAY = 1
PRECISION_NONE = 0

PRECISION_LABELS = {
    PRECISION_DAY: "day",
    PRECISION_MONTH: "month",
    PRECISION_YEAR: "year",
    PRECISION_NONE: "none",
}

# --------------------------------------------------------------------------- #
# 路径日期解析
# --------------------------------------------------------------------------- #
#: 年份的合理区间，避免把 "1080p" / "1920x1080" / "MP4-1" 之类的数字误判成年份
_MIN_YEAR = 1900
_MAX_YEAR = 2100

# 命名的日期目录：只认**纯数字**的分层写法（年/月/日 或 年/月）
_YMD_SEP_RE = re.compile(r"^\s*(\d{4})\s*[-_.年/]\s*(\d{1,2})\s*[-_.月/]\s*(\d{1,2})\s*日?\s*$")
_YM_SEP_RE = re.compile(r"^\s*(\d{4})\s*[-_.年/]\s*(\d{1,2})\s*月?\s*$")
_YEAR_RE = re.compile(r"^\s*(19\d{2}|20\d{2}|2100)\s*$")

#: "看起来像日期但不是合法分层"的段：用于识别**错目录**（如 20240501、2023-05、2023年5月）
_DATE_LIKE_RE = re.compile(
    r"^\s*(?:\d{8}|\d{4}\s*[-_.年/]\s*\d{1,2}(?:\s*[-_.月/]\s*\d{1,2})?\s*日?)\s*$"
)

#: 日期目录的常见容器名（这些段本身不是日期，但跳过它们继续往上找没有意义）
_RANGE_CONTAINERS = {"today", "yesterday", "recent", "recycle", "unknown", "未知"}


def _to_int(value: str) -> Optional[int]:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _valid_date(year: int, month: int, day: int) -> Optional[datetime]:
    if not (_MIN_YEAR <= year <= _MAX_YEAR):
        return None
    try:
        return datetime(year, month, day)
    except ValueError:
        return None


def parse_date_segment(name: str) -> Optional[datetime]:
    """
    把单个路径段解析成日期（日精度）。

    只接受**纯数字**的 ``年-月-日`` 写法：``2024-05-01`` / ``2024_5_1`` /
    ``2024.05.01``（也接受 ``2024/05/01``，路径被拆开后一般不会出现）。

    **不接受**紧凑无分隔的 ``20240501``：那不是"数字形式的年月日"分层目录，
    而是另一个东西，按错目录处理。
    """
    if not name:
        return None
    text = str(name).strip()
    if not text:
        return None

    match = _YMD_SEP_RE.match(text)
    if match:
        year, month, day = (_to_int(g) for g in match.groups())
        if year is not None and month is not None and day is not None:
            return _valid_date(year, month, day)
    return None


def parse_month_segment(name: str) -> Optional[Tuple[int, int]]:
    """把单段解析成 (年, 月)，只认"年月"精度。"""
    if not name:
        return None
    text = str(name).strip()
    match = _YM_SEP_RE.match(text)
    if match:
        year, month = (_to_int(g) for g in match.groups())
        if year is not None and month is not None and _MIN_YEAR <= year <= _MAX_YEAR and 1 <= month <= 12:
            return year, month
    return None


def parse_year_segment(name: str) -> Optional[int]:
    """把单段解析成"年"。"""
    if not name:
        return None
    match = _YEAR_RE.match(str(name).strip())
    if match:
        return _to_int(match.group(1))
    return None


@dataclass(frozen=True)
class PathDate:
    """从路径中读出的**所在目录**日期（只描述位置，不判定对错）。"""

    date: Optional[datetime]
    precision: int
    source: str = ""  # 参与解析的路径段，便于用户核对
    invalid: bool = False  # 路径出现**日期样但不合法**的目录（错目录）

    @property
    def found(self) -> bool:
        return self.date is not None and self.precision > 0

    @property
    def precision_label(self) -> str:
        return PRECISION_LABELS.get(self.precision, "none")

    @property
    def layout_state(self) -> str:
        """合法 / 错目录 / 没有日期目录 —— 三者语义完全不同。"""
        if self.invalid:
            return LAYOUT_INVALID
        return LAYOUT_VALID if self.found else LAYOUT_ABSENT

    def iso(self) -> str:
        return self.date.strftime("%Y-%m-%d") if self.date else ""


#: 布局只认这两种：``年/月/日`` 与 ``年/月``。
#: 出现"看起来像日期、却不是纯数字单层"的目录段（如 ``2023-05`` 夹在年段下面，
#: 或 ``20240501`` 紧凑写法，或只有年份的 ``2023``），一律视为**错目录**。
def _looks_date_like(name: str) -> bool:
    """
    判断某段是否"看起来像日期"，用于识别**错目录**。

    覆盖：``2023-05``、``2023-05-01``、``20240501``、``2023年5月``，
    以及**只有年份**的 ``2023``。

    只有年份也算错目录是有意为之：老照片的年份极易被估错，
    这类目录不能当成"合法的旧分类"。
    """
    if not name:
        return False
    text = str(name).strip()
    if parse_year_segment(text) is not None:
        return True  # 只有年份 → 错目录
    return bool(_DATE_LIKE_RE.match(text))


def parse_path_date(path: str) -> PathDate:
    """
    从路径的目录结构里读出**文件所在目录**的日期。

    **合法布局只有两种**（都必须是独立的纯数字目录层）：

    * ``根/年/月/日/文件``
    * ``根/年/月/文件``

    例：
        ``.../2023/5/1/a.jpg``     → 2023-05-01（day）
        ``.../2023/05/a.jpg``      → 2023-05（month）
        ``.../incoming/a.jpg``     → 无日期目录
        ``.../2023/2023-05/a.jpg`` → 错目录（年月被合并成一段）
        ``.../2023/a.jpg``         → 错目录（只有年份，年份极易估错）

    ⚠️ 返回的日期只描述"文件现在躺在哪个日期目录里"，
    它**不是**"这个文件的正确日期"，**绝不能**用来判定新旧识别谁对谁错。
    """
    if not path:
        return PathDate(None, PRECISION_NONE)

    try:
        parts = [p for p in Path(str(path)).parent.parts
                 if p and p not in (os.sep, "/", "\\")]
    except (TypeError, ValueError):
        return PathDate(None, PRECISION_NONE)

    if not parts:
        return PathDate(None, PRECISION_NONE)

    # ---- 1. 年/月/日 ----
    if len(parts) >= 3:
        year = parse_year_segment(parts[-3])
        month = _loose_month(parts[-2])
        day = _loose_day(parts[-1])
        if year is not None and month is not None and day is not None:
            date = _valid_date(year, month, day)
            if date is not None:
                return PathDate(date, PRECISION_DAY, "/".join(parts[-3:]))
            # 分层合法但日期不存在（如 2 月 30 日）→ 错目录
            return PathDate(None, PRECISION_NONE, invalid=True)

    # ---- 2. 年/月 ----
    if len(parts) >= 2:
        year = parse_year_segment(parts[-2])
        month = _loose_month(parts[-1])
        if year is not None and month is not None:
            return PathDate(datetime(year, month, 1), PRECISION_MONTH,
                            "/".join(parts[-2:]))

    # ---- 3. 没解析出合法布局：区分"错目录"与"没有日期目录" ----
    for part in reversed(parts):
        if _looks_date_like(part):
            return PathDate(None, PRECISION_NONE, invalid=True)

    return PathDate(None, PRECISION_NONE)


def _loose_month(name: str) -> Optional[int]:
    """月层：接受 ``5`` / ``05`` 纯数字，也接受 ``2023-05`` 这样的年月段（由上层判断）。"""
    try:
        value = int(str(name).strip())
    except (TypeError, ValueError):
        return None
    return value if 1 <= value <= 12 else None


def _loose_day(name: str) -> Optional[int]:
    """日层：接受 ``1`` / ``01`` 纯数字，也接受完整的年-月-日段。"""
    try:
        value = int(str(name).strip())
    except (TypeError, ValueError):
        parsed = parse_date_segment(name)
        return parsed.day if parsed is not None else None
    return value if 1 <= value <= 31 else None


# --------------------------------------------------------------------------- #
# 依据"目标目录布局"反推期望路径
# --------------------------------------------------------------------------- #
#: classification_level -> ("2024", "5", "1") 的样式
LEVELS = ("year", "month", "day")


def layout_parts(level: str, date_str: str) -> Optional[List[str]]:
    """
    按分类级别把日期字符串拆成目录层级。

    参数:
        level: ``year`` / ``month`` / ``day``
        date_str: ``YYYY-M-D`` / ``YYYY-MM-DD``（也接受带时间的写法）

    返回:
        目录层级列表；日期非法时返回 ``None``
    """
    date_obj = parse_date_str(date_str)
    if date_obj is None:
        return None
    level = level if level in LEVELS else "day"
    parts = [str(date_obj.year)]
    if level in ("month", "day"):
        parts.append(str(date_obj.month))
    if level == "day":
        parts.append(str(date_obj.day))
    return parts


def parse_date_str(date_str: str) -> Optional[datetime]:
    """解析 ``YYYY-M-D`` / ``YYYY-MM-DD``（容忍尾部空白与时间部分）。"""
    if date_str is None:
        return None
    text = str(date_str).strip()
    if not text:
        return None
    head = text.split(" ")[0]
    pieces = head.split("-")
    if len(pieces) < 3:
        return None
    try:
        return datetime(int(pieces[0]), int(pieces[1]), int(pieces[2]))
    except (ValueError, IndexError):
        return None


def detect_layout(paths: Iterable[str]) -> Optional[str]:
    """
    从一批**现有**路径反推它们使用的是哪种目录层级。

    只统计"路径中连续出现 年 / 月 / 日 目录"的样本（即程序自己生成的布局），
    因此能可靠区分 year / month / day 三种布局。如果一个都识别不出来，
    返回 ``None``（调用方应改用当前配置的分类级别）。
    """
    counts = {"year": 0, "month": 0, "day": 0}
    for path in paths:
        parts = _layout_parts_of(path)
        if parts:
            counts[parts] += 1
    best = max(counts, key=lambda key: counts[key])
    if counts[best] == 0:
        return None
    # 结构性优先级：同一个路径可能同时"像"month 和 day，取最具体的
    for level in ("day", "month", "year"):
        if counts[level] == counts[best]:
            return level
    return best


def _layout_parts_of(path: str) -> Optional[str]:
    """
    判断一个路径的末尾目录是哪种布局，返回 ``day`` / ``month`` / ``year``。

    只认两种合法布局（独立纯数字层）：``2023/5/1``、``2023/05``、``2023``。
    像 ``2023/2023-05`` 这种合并写法**不算**任何合法布局。
    """
    if not path:
        return None
    try:
        parts = Path(str(path)).parent.parts
    except (TypeError, ValueError):
        return None

    def is_year(part: str) -> bool:
        return parse_year_segment(part) is not None

    def is_month(part: str) -> bool:
        # 月层必须是**纯数字**；2023-05 这种年月合并段不算月层
        return _small_int(part, 1, 12) is not None

    def is_day(part: str) -> bool:
        # 日层可以是纯数字，也可以是完整的 年-月-日 单段
        return _small_int(part, 1, 31) is not None or parse_date_segment(part) is not None

    if len(parts) >= 3 and is_year(parts[-3]) and is_month(parts[-2]) and is_day(parts[-1]):
        return "day"
    if len(parts) >= 2 and is_year(parts[-2]) and is_month(parts[-1]):
        return "month"
    if parts and is_year(parts[-1]):
        return "year"
    return None



def _small_int(text: str, low: int, high: int) -> Optional[int]:
    try:
        value = int(str(text).strip())
    except (TypeError, ValueError):
        return None
    return value if low <= value <= high else None


# --------------------------------------------------------------------------- #
# 单条变更记录
# --------------------------------------------------------------------------- #
def _norm_path(path: str) -> str:
    try:
        return os.path.normcase(os.path.abspath(str(path)))
    except (TypeError, ValueError):
        return str(path)


def _relpath_within(path: str, base: str) -> Optional[str]:
    """返回 path 相对 base 的部分；不在 base 之内时返回 None。"""
    if not path or not base:
        return None
    try:
        return os.path.relpath(str(path), str(base))
    except (TypeError, ValueError, OSError):
        return None


@dataclass
class ChangeRecord:
    """
    一个文件在两次布局之间的变动。

    字段命名刻意区分"事实"与"推断"：
    * ``old_dir_date`` —— 文件**原来躺在**哪个日期目录（事实，不是"正确日期"）
    * ``new_date``     —— 本次识别出的日期（推断）
    * ``verdict``      —— 目录有没有变（事实）
    * ``truth``        —— 真值与新旧日期谁匹配（唯一涉及对错的信号，可为"不可用"）
    """

    path: str
    old_path: Optional[str] = None
    new_path: Optional[str] = None
    old_dir_date: Optional[str] = None   # 原所在日期目录（只描述位置）
    new_date: Optional[str] = None       # 本次识别结果
    extractor: str = ""
    operation: str = ""
    status: str = ""            # success / skipped / failed / planned
    note: str = ""
    old_precision: str = "none"
    old_layout_source: str = ""
    layout_state: str = LAYOUT_ABSENT  # valid / invalid / absent

    # 结论（build_record 之后填充）
    verdict: str = VERDICT_UNKNOWN
    truth: str = TRUTH_UNAVAILABLE
    shifted_days: Optional[int] = None
    level_change: str = ""
    recorded_at: str = ""

    @property
    def invalid_layout(self) -> bool:
        return self.layout_state == LAYOUT_INVALID

    def to_dict(self) -> Dict[str, Any]:
        return {
            "path": self.path,
            "old_path": self.old_path,
            "new_path": self.new_path,
            "old_dir_date": self.old_dir_date,
            "new_date": self.new_date,
            "old_precision": self.old_precision,
            "old_layout_source": self.old_layout_source,
            "layout_state": self.layout_state,
            "extractor": self.extractor or "Unknown",
            "operation": self.operation,
            "status": self.status,
            "note": self.note,
            "verdict": self.verdict,
            "truth": self.truth,
            "shifted_days": self.shifted_days,
            "level_change": self.level_change,
            "recorded_at": self.recorded_at,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ChangeRecord":
        return cls(
            path=data.get("path", ""),
            old_path=data.get("old_path"),
            new_path=data.get("new_path"),
            old_dir_date=data.get("old_dir_date"),
            new_date=data.get("new_date"),
            extractor=data.get("extractor", ""),
            operation=data.get("operation", ""),
            status=data.get("status", ""),
            note=data.get("note", ""),
            old_precision=data.get("old_precision", "none"),
            old_layout_source=data.get("old_layout_source", ""),
            layout_state=data.get("layout_state", LAYOUT_ABSENT),
            verdict=data.get("verdict", VERDICT_UNKNOWN),
            truth=data.get("truth", TRUTH_UNAVAILABLE),
            shifted_days=data.get("shifted_days"),
            level_change=data.get("level_change", ""),
            recorded_at=data.get("recorded_at", ""),
        )


def _precision_of(date_str: Optional[str], level: str) -> int:
    return {"day": PRECISION_DAY, "month": PRECISION_MONTH, "year": PRECISION_YEAR}.get(level, PRECISION_NONE)


def build_record(
    path: str,
    new_date: Optional[str],
    target_dir: Optional[str] = None,
    old_layout_level: Optional[str] = None,
    extractor: str = "",
    operation: str = "",
    status: str = "",
    note: str = "",
    new_level: str = "day",
    truth_date: Optional[str] = None,
) -> ChangeRecord:
    """
    构造一条变更记录。

    这里只回答两个**事实**问题：
      1. 文件原来在哪个日期目录？（错目录则不回答）
      2. 文件的目录有没有变？

    它**不回答**"旧分类对不对 / 新分类对不对"——因为旧目录日期和本次识别日期
    都是同一个程序的推断结果，拿一个推断去裁决另一个推断没有意义。
    唯一涉及对错的是 ``truth``，且必须先有外部真值。

    参数:
        path: 文件**当前**所在路径（即整理前的位置）
        new_date: 本次识别出的日期（``YYYY-M-D``）
        target_dir: 本次要投递到的目录；给了就能算出精确的新路径
        old_layout_level: 旧布局层级；不传则从旧路径反推（用于记录层级变化）
        truth_date: 外部真值日期（例如 EXIF），**唯一**的对错来源
    """
    record = ChangeRecord(
        path=str(path),
        old_path=str(path),
        new_date=str(new_date) if new_date else None,
        extractor=extractor,
        operation=operation,
        status=status,
        note=note,
        recorded_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    )

    # ---- 1. 原所在目录（事实；错目录只记状态，不提供日期）----
    found = parse_path_date(path)
    record.old_precision = found.precision_label
    record.old_layout_source = found.source
    record.layout_state = found.layout_state
    record.old_dir_date = found.iso() if found.layout_state == LAYOUT_VALID else None

    # ---- 2. 新位置 ----
    if target_dir:
        base = os.path.dirname(str(target_dir))
        rel = _relpath_within(str(path), base)
        if rel is not None and not rel.startswith(".."):
            record.old_path = os.path.join(base, rel)
        record.new_path = os.path.join(str(target_dir), os.path.basename(str(path)))

    # ---- 3. 层级变化（事实描述）----
    effective_old_level = old_layout_level or _layout_parts_of(path) or ""
    record.level_change = _level_change(effective_old_level, new_level)

    new_dt = parse_date_str(new_date) if new_date else None

    # ---- 4. 目录有没有变（唯一的主结论，纯事实）----
    if record.layout_state == LAYOUT_INVALID:
        record.verdict = VERDICT_UNKNOWN
        record.note = record.note or "原目录非法（只认 年/月/日 或 年/月）/ invalid old layout"
    elif record.layout_state == LAYOUT_ABSENT:
        record.verdict = VERDICT_UNKNOWN
        record.note = record.note or "原目录没有日期 / no date in old path"
    elif new_dt is None:
        record.verdict = VERDICT_UNKNOWN
        record.note = record.note or "本次没有识别出日期 / no new date"
    elif found.date is not None:
        record.shifted_days = (new_dt - found.date).days
        record.verdict = _directory_changed(found, new_dt, new_level)
    else:
        record.verdict = VERDICT_UNKNOWN

    # ---- 5. 真值：唯一涉及对错的信号 ----
    _apply_truth(record, found.date if record.layout_state == LAYOUT_VALID else None,
                 new_dt, truth_date, found, new_level)
    return record


def _directory_changed(found: "PathDate", new_dt: datetime, new_level: str) -> str:
    """
    判断"文件所在目录是否会变"。

    纯结构比较：原目录按它**自己**的精度描述一个目录，新日期按 ``new_level``
    描述一个目录；两者是不是同一个目录？

    必须先用 old 精度还原"原目录是哪一级"，再和新层级对齐比较 ——
    只比较日期数值会在 ``day -> month`` 时得出"没变"的错误结论（文件其实会挪窝）。
    """
    if found.date is None:
        return VERDICT_UNKNOWN

    same_dir = (_layout_parts_of_by(found.date, found.precision)
                == _layout_parts_of_by(new_dt, _LEVEL_TO_PRECISION.get(new_level, PRECISION_DAY)))
    return VERDICT_STAYED if same_dir else VERDICT_MOVED


#: 分类层级 → 路径精度
_LEVEL_TO_PRECISION = {
    "year": PRECISION_YEAR,
    "month": PRECISION_MONTH,
    "day": PRECISION_DAY,
}


def _layout_parts_of_by(date_obj: datetime, precision: int) -> Optional[Tuple[int, ...]]:
    """把日期按指定精度还原成目录层级元组，用于"是不是同一个目录"的结构比较。"""
    if precision == PRECISION_DAY:
        return (date_obj.year, date_obj.month, date_obj.day)
    if precision == PRECISION_MONTH:
        return (date_obj.year, date_obj.month)
    if precision == PRECISION_YEAR:
        return (date_obj.year,)
    return None


def _level_change(old_level: str, new_level: str) -> str:
    """描述层级变化，例如 ``day->month``；无变化返回空串。"""
    if not old_level or not new_level or old_level == new_level:
        return ""
    return f"{old_level}->{new_level}"


def _apply_truth(record: ChangeRecord, old_dt: Optional[datetime],
                 new_dt: Optional[datetime], truth_date: Optional[str],
                 found: Optional["PathDate"] = None,
                 new_level: str = "day") -> None:
    """
    把外部真值（EXIF 等）与新旧日期各比一次，**只报告匹配关系，不下对错判决**。

    结果只有三种，且"两边都对不上"与"没有真值"必须区分开 ——
    前者说明两次识别都可疑，后者只是没有裁判。
    """
    truth_dt = parse_date_str(truth_date) if truth_date else None
    if truth_dt is None:
        record.truth = TRUTH_UNAVAILABLE
        return

    def matches(value: Optional[datetime]) -> bool:
        if value is None:
            return False
        if found is not None and found.precision == PRECISION_MONTH:
            # 旧目录只有年月，按年月粒度比较才有意义
            return (value.year, value.month) == (truth_dt.year, truth_dt.month)
        return value.date() == truth_dt.date()

    new_ok = matches(new_dt)
    old_ok = matches(old_dt)

    if new_ok and not old_ok:
        record.truth = TRUTH_MATCHES_NEW
    elif old_ok and not new_ok:
        record.truth = TRUTH_MATCHES_OLD
    else:
        # 两边都匹配（本来就没变）也归入 unrelated 之外的"无争议"情形
        record.truth = TRUTH_UNRELATED if not (new_ok and old_ok) else TRUTH_MATCHES_NEW


# --------------------------------------------------------------------------- #
# 报告：结构化统计 + 可读文本
# --------------------------------------------------------------------------- #
def _bucket_count(records: Sequence[ChangeRecord], attr: str) -> Dict[str, int]:
    counts: Dict[str, int] = {}
    for record in records:
        key = getattr(record, attr, "") or "none"
        counts[key] = counts.get(key, 0) + 1
    return dict(sorted(counts.items()))


def _monthly_histogram(records: Sequence[ChangeRecord], use_old: bool) -> Dict[str, int]:
    """
    按月给日期分布做直方图。

    参数:
        use_old: True 时用 old_dir_date（"原来这个月有多少文件"），
                 False 时用 new_date（"整理后这个月有多少文件"）
    """
    histogram: Dict[str, int] = {}
    for record in records:
        raw = record.old_dir_date if use_old else record.new_date
        if not raw:
            continue
        dt = parse_date_str(raw)
        if dt is None:
            continue
        key = f"{dt.year}-{dt.month:02d}"
        histogram[key] = histogram.get(key, 0) + 1
    return dict(sorted(histogram.items()))


def build_report(records: Sequence[ChangeRecord], generated_at: Optional[datetime] = None) -> Dict[str, Any]:
    """把记录列表汇总成结构化报告（只含事实统计 + 真值匹配）。"""
    generated_at = generated_at or datetime.now()
    total = len(records)

    # 按月净流入/流出：正数表示这个月净增加的文件数
    old_hist = _monthly_histogram(records, True)
    new_hist = _monthly_histogram(records, False)
    net_flow: Dict[str, int] = {}
    for key in sorted(set(old_hist) | set(new_hist)):
        delta = new_hist.get(key, 0) - old_hist.get(key, 0)
        if delta:
            net_flow[key] = delta

    return {
        "schema": 2,
        "generated_at": generated_at.strftime("%Y-%m-%d %H:%M:%S"),
        "summary": {
            "total": total,
            "with_old_dir_date": sum(1 for r in records if r.old_dir_date),
            "with_new_date": sum(1 for r in records if r.new_date),
            # 目录有没有变（纯事实）
            "verdicts": {
                "stayed": sum(1 for r in records if r.verdict == VERDICT_STAYED),
                "moved": sum(1 for r in records if r.verdict == VERDICT_MOVED),
                "unknown": sum(1 for r in records if r.verdict == VERDICT_UNKNOWN),
            },
            # 原目录布局是否合法
            "layout_states": {
                "valid": sum(1 for r in records if r.layout_state == LAYOUT_VALID),
                "invalid": sum(1 for r in records if r.layout_state == LAYOUT_INVALID),
                "absent": sum(1 for r in records if r.layout_state == LAYOUT_ABSENT),
            },
            # 真值与新旧日期的匹配情况（唯一的对错线索）
            "truth": {
                "matches_new": sum(1 for r in records if r.truth == TRUTH_MATCHES_NEW),
                "matches_old": sum(1 for r in records if r.truth == TRUTH_MATCHES_OLD),
                "unrelated": sum(1 for r in records if r.truth == TRUTH_UNRELATED),
                "unavailable": sum(1 for r in records if r.truth == TRUTH_UNAVAILABLE),
            },
            "old_precision": _bucket_count(records, "old_precision"),
            "level_changes": _bucket_count(records, "level_change"),
            "operations": _bucket_count(records, "operation"),
            "extractors": _bucket_count(records, "extractor"),
        },
        "old_month_histogram": old_hist,
        "new_month_histogram": new_hist,
        "net_flow_by_month": net_flow,
        "records": [r.to_dict() for r in records],
    }


_VERDICT_TEXT = {
    VERDICT_STAYED: "目录未变 / directory unchanged",
    VERDICT_MOVED: "目录改变 / directory changed",
    VERDICT_UNKNOWN: "无法比较 / not comparable",
}

_LAYOUT_TEXT = {
    LAYOUT_VALID: "原目录合法 / valid old layout",
    LAYOUT_INVALID: "原目录非法（错目录） / invalid old layout",
    LAYOUT_ABSENT: "原目录无日期 / no date in old path",
}

_TRUTH_TEXT = {
    TRUTH_MATCHES_NEW: "真值=新日期 / truth matches NEW",
    TRUTH_MATCHES_OLD: "真值=原目录日期 / truth matches OLD",
    TRUTH_UNRELATED: "真值与两者都不符 / truth matches neither",
    TRUTH_UNAVAILABLE: "无真值 / no ground truth",
}


def render_report_text(report: Dict[str, Any], limit: int = 30, language: str = "zh") -> str:
    """
    把 :func:`build_report` 的结果渲染成可读文本。

    报告刻意**不下"谁对谁错"的结论**：只说目录有没有变、原目录合不合法、
    以及真值（若有）支持哪一边。判断留给用户。
    """
    summary = report.get("summary", {})
    verdicts = summary.get("verdicts", {})
    truth = summary.get("truth", {})
    layouts = summary.get("layout_states", {})
    lines: List[str] = []

    lines.append("=" * 60)
    if language == "en":
        lines.append("Layout Change Report (facts only)")
    else:
        lines.append("布局变更报告（仅记录事实）/ Layout Change Report")
    lines.append("=" * 60)
    lines.append(f"生成时间 / Generated: {report.get('generated_at', '')}")
    lines.append("-" * 60)
    lines.append(f"记录总数 / Records: {summary.get('total', 0)}")
    lines.append(f"  原目录有日期 / Old dir dated: {summary.get('with_old_dir_date', 0)}")
    lines.append(f"  新日期可用   / New date present: {summary.get('with_new_date', 0)}")
    lines.append("-" * 60)

    for key in (VERDICT_STAYED, VERDICT_MOVED, VERDICT_UNKNOWN):
        lines.append(f"  {_VERDICT_TEXT[key]}: {verdicts.get(key, 0)}")
    lines.append("-" * 60)
    for key in (LAYOUT_VALID, LAYOUT_INVALID, LAYOUT_ABSENT):
        lines.append(f"  {_LAYOUT_TEXT[key]}: {layouts.get(key, 0)}")
    lines.append("-" * 60)
    for key in (TRUTH_MATCHES_NEW, TRUTH_MATCHES_OLD, TRUTH_UNRELATED, TRUTH_UNAVAILABLE):
        lines.append(f"  {_TRUTH_TEXT[key]}: {truth.get(key, 0)}")

    level_changes = summary.get("level_changes") or {}
    if level_changes:
        lines.append("-" * 60)
        lines.append("布局层级变化 / Layout level changes:")
        for key, count in level_changes.items():
            lines.append(f"  {key}: {count}")

    net_flow = report.get("net_flow_by_month") or {}
    if net_flow:
        lines.append("-" * 60)
        lines.append("每月净变化 / Net flow by month (+, 净流入 / - 净流出):")
        for key, delta in list(net_flow.items())[:20]:
            lines.append(f"  {key}: {delta:+d}")

    records = report.get("records") or []
    moved = [r for r in records if r.get("verdict") == VERDICT_MOVED]
    if moved:
        lines.append("-" * 60)
        lines.append(f"目录发生变化的文件（前 {min(limit, len(moved))} 条）"
                     f" / Files that changed directory (first {min(limit, len(moved))}):")
        for item in moved[:limit]:
            lines.append(f"  {os.path.basename(item.get('path', '')) or item.get('path')}")
            old_dir = item.get("old_dir_date") or "?"
            lines.append(f"    原目录 / old dir: {old_dir}  ({item.get('old_precision')})")
            lines.append(f"    新日期 / new date: {item.get('new_date')}  "
                         f"[{_TRUTH_TEXT.get(item.get('truth', ''), item.get('truth'))}]")
            lines.append(f"    {item.get('old_path')}  ->  {item.get('new_path')}")
        if len(moved) > limit:
            lines.append(f"  ... 还有 {len(moved) - limit} 条 / and {len(moved) - limit} more")

    invalid = [r for r in records if r.get("layout_state") == LAYOUT_INVALID]
    if invalid:
        lines.append("-" * 60)
        lines.append(f"原目录非法（错目录）的文件 / Files in invalid old layout: {len(invalid)}")
        for item in invalid[:min(limit, 10)]:
            lines.append(f"  {item.get('path')}")

    lines.append("=" * 60)
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# 与 MediaOrganizer 的记录文件对接
# --------------------------------------------------------------------------- #
def records_from_detail_config(
    detail_config: Dict[str, Any],
    new_level: str = "day",
    base_dir_override: Optional[str] = None,
    truth_resolver=None,
) -> List[ChangeRecord]:
    """
    用 ``date_files.json`` 里的 ``path``（文件分析时所在的路径）重建审计记录。

    每次重新分析都会重写 ``date_files.json``，所以它天然是"上一次布局"的快照：
    ``path`` 记录的是**分析时**的旧位置，而按当前分类级别算出来的目录就是新位置。
    """
    records: List[ChangeRecord] = []
    files_section = detail_config.get("files") if isinstance(detail_config, dict) else None
    if not isinstance(files_section, dict):
        return records

    for date_section, files in files_section.items():
        if not isinstance(files, dict):
            continue
        new_date = str(date_section)
        for filename, entry in files.items():
            if not isinstance(entry, dict):
                continue
            path = entry.get("path") or ""
            if not path:
                continue
            truth = None
            if callable(truth_resolver):
                try:
                    truth = truth_resolver(path)
                except Exception as exc:  # noqa: BLE001 - 真值探测失败不影响主流程
                    logger.debug("探测真值日期失败 %s: %s", path, exc)
            target_dir = _target_dir_for(path, new_level, base_dir_override)
            records.append(build_record(
                path=path,
                new_date=new_date,
                target_dir=target_dir,
                extractor=entry.get("extractor", ""),
                operation=entry.get("operation", ""),
                status=entry.get("status", "") or "planned",
                new_level=new_level,
                truth_date=truth,
            ))
    return records


def _target_dir_for(path: str, level: str, base_dir_override: Optional[str]) -> Optional[str]:
    """根据路径里的日期目录与目标层级，反推这个文件将被投递到的目录。"""
    found = parse_path_date(path)
    if not found.found:
        return None
    date_str = found.iso()
    layout = layout_parts(level, date_str)
    if not layout:
        return None
    if base_dir_override:
        base = base_dir_override
    else:
        # 用旧目录里日期部分的父目录当基准：.../2023/2023-05/2023-05-01/a.jpg
        base = _strip_date_dirs(path, found)
        if base is None:
            return None
    return os.path.join(base, *layout)


def _strip_date_dirs(path: str, found: PathDate) -> Optional[str]:
    """去掉路径末尾连续的日期目录，返回布局的基准目录。"""
    try:
        directories = list(Path(str(path)).parent.parts)
    except (TypeError, ValueError):
        return None

    trimmed = 0
    for part in reversed(directories):
        if part.lower() in _RANGE_CONTAINERS:
            trimmed += 1
            continue
        if parse_date_segment(part) is not None or parse_month_segment(part) is not None \
                or parse_year_segment(part) is not None:
            trimmed += 1
            continue
        break

    if trimmed == 0:
        return os.path.dirname(str(path))
    kept = directories[:len(directories) - trimmed]
    if not kept:
        return os.sep
    return os.path.join(*kept) if len(kept) > 1 else kept[0]


def classify_by_truth(records: Sequence[ChangeRecord], truth_map: Dict[str, str]) -> None:
    """
    用 ``{规范化路径: 真值日期}`` 批量补充真值匹配关系（就地修改记录）。

    便于调用方一次性取好 EXIF，再统一回填，避免在记录构造阶段做 I/O。
    注意：这里只更新"真值支持哪一边"，不会改动 ``verdict``（目录有没有变）。
    """
    for record in records:
        truth = truth_map.get(_norm_path(record.path))
        if truth:
            _apply_truth(
                record,
                parse_date_str(record.old_dir_date) if record.old_dir_date else None,
                parse_date_str(record.new_date) if record.new_date else None,
                truth,
                found=parse_path_date(record.path),
            )


def moved_beyond(records: Sequence[ChangeRecord], days: int) -> List[ChangeRecord]:
    """筛出"挪窝且日期偏移超过 days 天"的记录（只是可疑清单，不判定对错）。"""
    return [r for r in records
            if r.verdict == VERDICT_MOVED and r.shifted_days is not None
            and abs(r.shifted_days) > days]


#: 旧名字，保留兼容
shifted_beyond = moved_beyond
