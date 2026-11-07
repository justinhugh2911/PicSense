"""
文件名规则的可达性（不要写"永远执行不到"的规则）
================================================

规则的匹配是"**按顺序、命中第一个就返回**"（``FileNameDateExtractor.
_match_configured_patterns``）。因此：

    排在 ``^(.*?)(\\d{13})(.*)$`` 之后的、要求 ``(\\d{13})`` 的规则，
    永远不可能被执行 —— 通用规则的匹配范围是它们的超集，而且取到的是
    同一个 13 位数字，结果完全相同。

这类"影子规则"的真实代价不在功能（结果一样），而在：
* 报告里的"规则命中统计"永远显示 0，让人以为规则坏了；
* 用户以为自己在按平台区分统计，其实一条都没生效；
* 每加一条就多一份要维护、却永远不会被验证的正则。

用户实测 19 条默认规则里有 15 条从未命中，其中 9 条属于上面这种"证明不可能执行"的。
本文件钉两件事：

1. 默认规则里**不允许存在影子规则**（用通用的可达性检查，不写死名单）；
2. 删掉那些规则后，对应文件名的识别结果**必须完全不变**。
"""
import re
import sys
import unittest
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

from extractors.filename import FileNameDateExtractor

#: 通用的 13 位时间戳规则（"通吃型"规则的原型）
GENERIC_13 = r"^(.*?)(\d{13})(.*)$"


def _default_patterns():
    """取代码内置的默认规则（不读用户磁盘上的 patterns.json）。"""
    import tempfile

    from infra.config import ConfigManager

    with tempfile.TemporaryDirectory(prefix="bp_pat_") as tmp:
        manager = ConfigManager(base_dir=tmp)
        return manager.get_patterns()


def _is_shadowed(patterns, index):
    """
    判断第 ``index`` 条规则是否永远不可能被执行。

    判据：**之前**出现过通用的 13 位时间戳规则，而本条也要求 ``(\\d{13})``。
    这是保守判据 —— 只标记"能证明必然被覆盖"的，不猜。
    """
    pattern = patterns[index].get("pattern", "")
    if r"(\d{13})" not in pattern:
        return False
    for earlier in patterns[:index]:
        if earlier.get("pattern", "").strip() == GENERIC_13:
            return True
    return False


class TestNoShadowedDefaultRules(unittest.TestCase):
    """默认规则里不能有"永远执行不到"的影子规则。"""

    def test_no_rule_is_shadowed(self):
        patterns = _default_patterns()
        self.assertTrue(patterns, "默认规则不应为空")
        shadowed = [p.get("name") for i, p in enumerate(patterns)
                    if _is_shadowed(patterns, i)]
        self.assertEqual(
            shadowed, [],
            f"这些规则排在通用 13 位规则之后，永远不会被执行，应当删除：{shadowed}",
        )

    def test_no_duplicate_names(self):
        names = [p.get("name") for p in _default_patterns()]
        self.assertEqual(len(names), len(set(names)), f"规则名重复: {names}")

    def test_all_patterns_compile(self):
        """坏正则会在每个文件上抛异常，默认值里绝不能有。"""
        for rule in _default_patterns():
            with self.subTest(rule=rule.get("name")):
                try:
                    re.compile(rule.get("pattern", ""), re.IGNORECASE)
                except re.error as exc:
                    self.fail(f"规则 {rule.get('name')!r} 的正则非法: {exc}")

    def test_known_shadow_names_removed(self):
        """这次实际删掉的那批名字，不得再出现在默认规则里。"""
        removed = {"微信导出", "微信相机", "小红书相机", "分享文件", "OPPO信息",
                   "175开头时间戳", "AI生成", "预览文件", "DY"}
        names = {p.get("name") for p in _default_patterns()}
        self.assertEqual(names & removed, set(),
                         "影子规则应已删除，不要加回来")


class TestBehaviourUnchangedAfterRemoval(unittest.TestCase):
    """
    删掉影子规则后，这些文件名的识别结果必须与"通用规则"给出的完全一致。

    这是删除动作的**安全性证明**：如果哪天有人把通用规则删了却留下具体规则，
    或者改了通用规则，这些用例会立刻失败。
    """

    def _extractor(self):
        return FileNameDateExtractor({
            "max_years_past": 30,
            "future_date_buffer_days": 0,
            "patterns": _default_patterns(),
        })

    def test_platform_timestamp_names_still_parse(self):
        """微信/小红书/分享/抖音等命名（原本靠已删规则）现在由通用规则处理。"""
        extractor = self._extractor()
        cases = {
            "mmexport1669615850268.jpg": "2022-11-28 14:10:50",
            "mmexport1604080337735.mp4": "2020-10-31 01:52:17",
            "wx_camera_1602467477922.mp4": "2020-10-12 09:51:17",
            "share_d933811fb4b1639035964dc6d7707a4e.png": "2021-12-09 15:46:04",
            "OplusInfoCollection1669615850268.jpg": "2022-11-28 14:10:50",
            "AI_1669615850268.png": "2022-11-28 14:10:50",
            "preview1669615850268.png": "2022-11-28 14:10:50",
            "1750000000000.jpg": "2025-06-15 23:06:40",
            "1742297729682.svg": "2025-03-18 19:35:29",
        }
        for name, expected in cases.items():
            with self.subTest(name=name):
                result = extractor.extract(name)
                self.assertIsNotNone(result, f"{name} 应当能识别出日期")
                self.assertEqual(result.strftime("%Y-%m-%d %H:%M:%S"), expected)

    def test_date_format_names_still_parse(self):
        """非时间戳类规则（年月日/截图/录屏/OPPO 15 位）仍在正常工作。"""
        extractor = self._extractor()
        cases = {
            "2025-03-15-12-30-45.mp4": "2025-03-15 12:30:45",
            "2025_03_15_12_30_45.mp4": "2025-03-15 12:30:45",
            "Screenshot_2025-03-15-12-30-45.png": "2025-03-15 12:30:45",
            "Record_2025-03-15-12-30-45.mp4": "2025-03-15 12:30:45",
            # OOOO 这条**不能**被当成影子规则删掉：它的 7 个数字组连起来是 15 位，
            # 通用 13 位规则只会取前 13 位、解释成非法年份后放弃。
            "OplusInfoCollection_240508101010123.jpg": "2024-05-08 10:10:10",
        }
        for name, expected in cases.items():
            with self.subTest(name=name):
                result = extractor.extract(name)
                self.assertIsNotNone(result, f"{name} 应当能识别出日期")
                self.assertEqual(result.strftime("%Y-%m-%d %H:%M:%S"), expected)

    def test_generic_rule_comes_first(self):
        """通用 13 位规则必须排在最前，否则具体规则才有意义（这里是护栏）。"""
        patterns = _default_patterns()
        first = patterns[0].get("pattern", "").strip()
        self.assertEqual(first, GENERIC_13,
                         "第一条必须是通用 13 位规则，且其余规则不得再要求 (\\d{13})")


if __name__ == "__main__":
    unittest.main(verbosity=2)
