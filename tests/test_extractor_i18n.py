"""
提取器名称的中英文显示（界面层）
================================

配置里存的 ``date_extractors[].name`` 是**类名**（``EXIFDateExtractor``），
它是写进 config.json 的稳定标识符，**不能翻译** —— 一旦本地化，
``extractors.factory.EXTRACTOR_CLASSES`` 就查不到类，程序会变成
"没有可用的提取器 → 所有文件都识别不出日期"（历史上有过同类事故）。

所以正确做法是：**配置存类名，界面显示翻译**。
本文件钉住这条边界，并保证每个已注册的提取器都有中英文案。
"""
import sys
import tempfile
import unittest
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

from extractors.factory import EXTRACTOR_CLASSES
from resources.languages import (LANGUAGE_MAP, extractor_description,
                                 extractor_display_name)


class TestEveryExtractorHasTranslation(unittest.TestCase):
    """注册表里的每个提取器都必须有中英文显示名与说明。"""

    def test_display_name_translated_in_both_languages(self):
        for class_name in EXTRACTOR_CLASSES:
            with self.subTest(extractor=class_name):
                zh = extractor_display_name(class_name, "zh")
                en = extractor_display_name(class_name, "en")
                self.assertNotEqual(zh, class_name, f"{class_name} 缺少中文显示名")
                self.assertNotEqual(en, class_name, f"{class_name} 缺少英文显示名")
                self.assertNotEqual(zh, en, f"{class_name} 的中英文显示名相同，可能漏翻")

    def test_description_present_in_both_languages(self):
        for class_name in EXTRACTOR_CLASSES:
            with self.subTest(extractor=class_name):
                self.assertTrue(extractor_description(class_name, "zh"),
                                f"{class_name} 缺少中文说明")
                self.assertTrue(extractor_description(class_name, "en"),
                                f"{class_name} 缺少英文说明")

    def test_keys_exist_in_both_language_tables(self):
        """zh / en 两边的键必须一一对应（缺一个就会回落成空白）。"""
        for prefix in ("extractor_name_", "extractor_desc_"):
            for class_name in EXTRACTOR_CLASSES:
                key = prefix + class_name
                with self.subTest(key=key):
                    self.assertIn(key, LANGUAGE_MAP["zh"])
                    self.assertIn(key, LANGUAGE_MAP["en"])


class TestFallback(unittest.TestCase):
    """没有翻译时必须安全回落，界面不能出现空白项。"""

    def test_unknown_extractor_falls_back_to_class_name(self):
        self.assertEqual(
            extractor_display_name("SomeFutureExtractor", "zh"),
            "SomeFutureExtractor")

    def test_unknown_language_falls_back_to_chinese(self):
        """未知语言代码 → 回落中文，而不是显示原始 key。"""
        zh = extractor_display_name("EXIFDateExtractor", "zh")
        self.assertEqual(extractor_display_name("EXIFDateExtractor", "xx"), zh)

    def test_empty_input_is_safe(self):
        self.assertEqual(extractor_display_name("", "zh"), "")
        self.assertEqual(extractor_description("", "zh"), "")
        self.assertEqual(extractor_display_name(None, "zh"), "")

    def test_unknown_description_is_empty_not_key(self):
        self.assertEqual(extractor_description("SomeFutureExtractor", "zh"), "")


class TestConfigIsNotTranslated(unittest.TestCase):
    """最关键的边界：配置里绝不能写入翻译后的名字。"""

    def test_saved_config_keeps_class_names(self):
        from PySide6.QtWidgets import QApplication

        QApplication.instance() or QApplication([])
        from infra.config import ConfigManager
        from ui.config_editor import ConfigEditorDialog

        with tempfile.TemporaryDirectory(prefix="bp_exti18n_") as tmp:
            manager = ConfigManager(base_dir=tmp)
            dialog = ConfigEditorDialog(None, manager, base_dir=tmp)
            dialog.language = "en"
            dialog._config_loaded = False
            dialog._load_config()
            dialog._save_extractors()

            saved = manager.get_extractors_config()
            names = {extractor.get("name") for extractor in saved}
            for class_name in EXTRACTOR_CLASSES:
                self.assertIn(class_name, names,
                              f"保存后配置里应保留类名 {class_name}")
            # 不能出现任何英文显示名（说明被翻译污染了）
            english_names = {extractor_display_name(n, "en") for n in EXTRACTOR_CLASSES}
            self.assertFalse(names & english_names,
                             "配置里出现了翻译后的名字，会导致加载提取器失败")
            dialog.close()

    def test_factory_still_resolves_class_names(self):
        """用类名必须还能从工厂查到实现（这正是不翻译配置的原因）。"""
        from extractors.factory import ExtractorFactory

        config = [{"name": name, "enabled": True, "config": {}}
                  for name in EXTRACTOR_CLASSES]
        with tempfile.TemporaryDirectory(prefix="bp_exti18n2_") as tmp:
            created = ExtractorFactory.create_extractors(config, base_dir=tmp)
        created_names = {extractor.name for extractor in created}
        # 允许个别提取器因缺依赖被跳过，但至少要造出几个，且名字都是类名
        self.assertTrue(created_names, "一个提取器都没创建出来")
        self.assertTrue(created_names <= set(EXTRACTOR_CLASSES))


if __name__ == "__main__":
    unittest.main(verbosity=2)
