#!/usr/bin/env python
"""
导出 / 同步界面翻译
==================

把 ``languages.py`` 里的出厂默认文案导出成 ``i18n/<语言>.json``，
方便非程序员直接改文案，或基于 ``en.json`` 新增一种语言。

用法::

    python tools/export_i18n.py           # 写出/更新 i18n/*.json
    python tools/export_i18n.py --check   # 只检查差异，不写文件（CI 用）

新增语言的步骤：
1. 复制 ``i18n/en.json`` 为 ``i18n/ja.json``；
2. 改 ``"_meta"`` 里的 ``name``（菜单显示名）与 ``locale``（Qt 区域代码，如 ``ja_JP``）；
3. 翻译 ``"strings"`` 里的值（键不要改；缺失的键会自动回落到中文）；
4. 重启程序，「语言」菜单里会自动出现新条目。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

I18N_DIR = PROJECT_DIR / "i18n"

#: 语言代码 → (菜单显示名, Qt 区域代码)
DEFAULT_META = {
    "zh": ("中文", "zh_CN"),
    "en": ("English", "en_US"),
}


def main(argv: list[str]) -> int:
    check_only = "--check" in argv

    # 重新导入一次，拿到"不含外部覆盖"的出厂默认值
    for name in list(sys.modules):
        if name == "languages":
            del sys.modules[name]
    import languages  # noqa: E402

    I18N_DIR.mkdir(exist_ok=True)
    changed = 0
    for code, mapping in languages.LANGUAGE_MAP.items():
        path = I18N_DIR / f"{code}.json"
        display, locale = DEFAULT_META.get(code, (code, code))
        payload = {"_meta": {"name": display, "locale": locale},
                   "strings": dict(sorted(mapping.items()))}

        if path.exists():
            try:
                existing = json.loads(path.read_text(encoding="utf-8"))
                existing_strings = existing.get("strings") or {}
            except Exception:
                existing_strings = {}
            # 外部文件优先：只补齐缺失的键，不覆盖已翻译/已调整的值
            merged = dict(existing_strings)
            added = 0
            for key, value in mapping.items():
                if key not in merged:
                    merged[key] = value
                    added += 1
            if added:
                payload["strings"] = dict(sorted(merged.items()))
                changed += added
                print(f"  {code}: 新增 {added} 个缺失键")
            else:
                continue

        if check_only:
            print(f"  [需要更新] {path.name}")
            continue

        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                        encoding="utf-8", newline="\n")
        print(f"  已写出 {path.relative_to(PROJECT_DIR)}（{len(payload['strings'])} 条）")

    if check_only:
        return 1 if changed else 0
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
