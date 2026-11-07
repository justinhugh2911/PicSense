"""
日期选择：单文件时间点聚类（取代权重打分）
==========================================

设计依据（数字取证原理）
------------------------
1. **时间只单向变晚**：复制、另存、转发、下载只会产生一个**更晚**的时间戳。
   因此同一个文件的所有候选时间中，**最早的那个最接近原始事件**（拍摄时刻）。
2. **容器创建与内容写入是同一个动作**：正常计算机运行时不会"建好容器过几天
   才写拍摄元数据"，两者误差不会超过 24 小时。所以：
      差值 ≤ 1 天 → 同一事件（同一簇），取任一天即可
      差值 > 1 天 → 不同事件，取**更早**的那一簇
3. 归档只关心**年月日**，小时级/时区级差异可以直接忽略 —— 因此所有比较
   都按"天"进行，不做时区换算。

为什么不再用权重
----------------
权重是"来源 A 恒胜来源 B"，与候选值无关。但实测同一对提取器在不同文件上
谁对谁错完全相反（微信视频里文件名对、容器时间错；另一种文件恰好反过来），
任何一组固定权重都无法同时成立。聚类只看**候选之间的关系**，不看来源，
因此没有这个问题。

对外契约（保持与旧实现一致，调用方无需改动）
------------------------------------------
``select_best_date(results) -> Optional[(datetime, extractor_name)]``
``results`` 为 ``[(datetime, extractor_name, weight), ...]``；
``weight`` 字段仅为兼容保留，**不再参与判定**。
"""

from __future__ import annotations

from datetime import date, datetime
from typing import List, Optional, Sequence, Tuple

#: 视为"同一事件"的最大天数差。
#: 依据：容器创建与元数据写入发生在同一次操作里，误差远小于 1 天；
#: 而时区偏移最多也就 ±1 天，所以这个阈值同时容下两种情况。
CLUSTER_TOLERANCE_DAYS = 1

#: 合理日期下界（排除 1970 / 1904 这类"未设置"占位值）
MIN_REASONABLE_YEAR = 1900


def _as_day(value) -> Optional[date]:
    """把候选时间归一化成"天"；非法输入返回 None。"""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return None


def is_reasonable(value, future_buffer_days: int = 0) -> bool:
    """
    候选时间是否落在合理区间。

    只兜底明显是"占位值"的时间（QuickTime 1904 零值、Unix 1970 零值）。
    未来日期是否合法由调用方的 ``future_date_buffer_days`` 决定 ——
    提取器的 ``_is_valid_date`` 已经按这个配置过滤过，这里不能再收紧，
    否则会把用户刻意放行的未来日期（如相机时钟略快）再次砍掉。
    """
    day = _as_day(value)
    if day is None:
        return False
    if day.year < MIN_REASONABLE_YEAR:
        return False
    if day.year == 1904 and (day.month, day.day) == (1, 1):
        return False  # QuickTime 零值（时间基准点被清零）
    if day.year == 1970 and (day.month, day.day) == (1, 1):
        return False  # Unix 纪元零值（0 秒时间戳）
    return True


def cluster_dates(
    results: Sequence[Tuple[object, str, float]],
    tolerance_days: int = CLUSTER_TOLERANCE_DAYS,
) -> List[List[Tuple[object, str, float]]]:
    """
    把候选时间按"天"聚成簇，簇内相邻候选相差不超过 ``tolerance_days``。

    返回:
        按时间从早到晚排列的簇列表
    """
    cleaned = [item for item in results if is_reasonable(item[0])]
    cleaned.sort(key=lambda item: item[0])

    clusters: List[List[Tuple[object, str, float]]] = []
    for item in cleaned:
        if not clusters:
            clusters.append([item])
            continue
        prev = clusters[-1][-1][0]
        try:
            gap = abs((item[0] - prev).days)
        except (TypeError, AttributeError):
            clusters.append([item])
            continue
        if gap <= tolerance_days:
            clusters[-1].append(item)
        else:
            clusters.append([item])
    return clusters


def select_best_date(
    results: Sequence[Tuple[object, str, float]],
    tolerance_seconds: int = None,
) -> Optional[Tuple[object, str]]:
    """
    从多个候选日期中选出最接近拍摄时刻的那个。

    规则（见模块头部的取证原理）：
      1. 先剔除不合理值（1904 占位、未来）
      2. 按天聚类
      3. **取最早的那一簇**，簇内取最早的一条

    "最晚的绝不采用"是这条规则的**自动结果**：只要存在更早的合理候选，
    最晚的那个永远排在后面的簇里，不会被选中。

    参数:
        tolerance_seconds: 已废弃，仅为兼容旧调用方保留

    返回:
        ``(datetime, extractor_name)``；无有效候选时返回 ``None``
    """
    valid = [item for item in results if is_reasonable(item[0])]
    if not valid:
        return None
    if len(valid) == 1:
        return valid[0][0], valid[0][1]

    earliest_cluster = cluster_dates(valid)[0]
    date_obj, extractor_name, _weight = earliest_cluster[0]
    return date_obj, extractor_name


def describe_decision(results: Sequence[Tuple[object, str, float]]) -> str:
    """生成人类可读的判定说明（用于日志 / 审计报告）。"""
    valid = [item for item in results if is_reasonable(item[0])]
    if not valid:
        return "无合理候选 / no reasonable candidate"
    if len(valid) == 1:
        return f"唯一候选 / single candidate: {valid[0][0].isoformat(sep=' ')} <- {valid[0][1]}"

    clusters = cluster_dates(valid)
    chosen = clusters[0][0]
    parts = [f"选定 {chosen[0].isoformat(sep=' ')} <- {chosen[1]}（最早簇）"]
    if len(clusters) > 1:
        latest = clusters[-1][0]
        parts.append(
            f"已排除更晚事件 {latest[0].isoformat(sep=' ')} <- {latest[1]}"
        )
    return "；".join(parts)


# --------------------------------------------------------------------------- #
# 向后兼容
# --------------------------------------------------------------------------- #
def score_results(results, tolerance_seconds: int = None):
    """
    兼容旧接口。聚类判定不做打分，这里返回按时间升序的候选。

    保留它是因为旧代码/测试可能调用；新代码请直接用 :func:`select_best_date`。
    """
    return [(d, name, 0.0, 1) for d, name, _w in sorted(results, key=lambda i: i[0])]


def weights_from_extractors(extractors) -> dict:
    """
    已废弃：权重不再参与判定。

    保留空实现仅为兼容旧的报告代码（那里会把返回值打到日志里）。
    """
    return {}
