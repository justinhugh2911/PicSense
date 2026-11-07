"""
文件操作类型定义与归一化
========================

历史问题（已修复，勿回退）：
    界面下拉框显示的是**本地化文案**（"链接/复制/移动"、"跳过/覆盖/重命名"），
    而业务逻辑需要的是**稳定标识符**（``link/copy/move``、``skip/overwrite/rename``）。
    旧代码用 ``currentText().split(' ')[0]`` 直接拿文案当标识符用，结果是：

    * 中文界面下 ``current_op in ('copy','move','link')`` 永远为假；
    * "保存配置"把 "复制" 写进 config.json，下次执行文件操作时
      ``MediaFileOperator`` 收到 ``"复制"``，判定为未知操作类型，**每个文件都失败**。

因此所有操作类型必须先经过本模块归一化，配置文件中只允许保存 ASCII 标识符。
下拉框的索引顺序也在这里声明，GUI 与业务层共用同一份定义。
"""

from __future__ import annotations

from typing import Dict, Tuple

# 与 PicSense.ui 中 comboBox_mode 的索引顺序严格一致
OPERATIONS: Tuple[str, ...] = ("link", "copy", "move")

# 与 PicSense.ui 中 comboBox_same_name_mode 的索引顺序严格一致
EXIST_ACTIONS: Tuple[str, ...] = ("skip", "overwrite", "rename")

DEFAULT_OPERATION = "copy"
DEFAULT_EXIST_ACTION = "skip"

# 历史值/本地化文案 → 规范标识符。
# 迁移旧版 config.json（里面可能存的是 "复制"、"Copy"、"Overwrite"）时使用。
_OPERATION_ALIASES: Dict[str, str] = {
    "link": "link", "链接": "link", "symlink": "link", "shortcut": "link",
    "copy": "copy", "复制": "copy", "拷贝": "copy",
    "move": "move", "移动": "move", "剪切": "move", "cut": "move",
}

_EXIST_ACTION_ALIASES: Dict[str, str] = {
    "skip": "skip", "跳过": "skip", "ignore": "skip",
    "overwrite": "overwrite", "覆盖": "overwrite", "替换": "overwrite", "replace": "overwrite",
    "rename": "rename", "重命名": "rename", "rename_action": "rename",
}


def _normalize(value: object, aliases: Dict[str, str], default: str) -> str:
    """大小写/空白/标点不敏感地查表；未知值返回默认值。"""
    if value is None:
        return default
    text = str(value).strip()
    if not text:
        return default

    def lookup(candidate: str) -> str:
        key = candidate.strip().lower()
        for suffix in ("?", "？", "。", ".", "!", "！", ":", "："):
            key = key.rstrip(suffix)
        return aliases.get(key.strip(), "")

    # 精确匹配（忽略大小写与标点）
    exact = lookup(text)
    if exact:
        return exact

    # 兼容 "Copy (复制)" / "copy - 复制" / "Overwrite? / 是否覆盖?" 这类复合文案：
    # 逐个分隔符切出前缀再查表
    for separator in (" ", "(", "/", "-", "_", "·", "\t"):
        if separator in text:
            head = lookup(text.split(separator, 1)[0])
            if head:
                return head
    return default


def normalize_operation(value: object, default: str = DEFAULT_OPERATION) -> str:
    """把任意来源的操作类型归一化为 ``link`` / ``copy`` / ``move``。"""
    return _normalize(value, _OPERATION_ALIASES, default)


def normalize_exist_action(value: object, default: str = DEFAULT_EXIST_ACTION) -> str:
    """把任意来源的同名文件处理方式归一化为 ``skip`` / ``overwrite`` / ``rename``。"""
    return _normalize(value, _EXIST_ACTION_ALIASES, default)


def operation_from_index(index: int, default: str = DEFAULT_OPERATION) -> str:
    """下拉框索引 → 规范标识符（索引越界时返回默认值）。"""
    if 0 <= index < len(OPERATIONS):
        return OPERATIONS[index]
    return default


def exist_action_from_index(index: int, default: str = DEFAULT_EXIST_ACTION) -> str:
    if 0 <= index < len(EXIST_ACTIONS):
        return EXIST_ACTIONS[index]
    return default


def operation_index(value: object) -> int:
    """规范标识符 → 下拉框索引（无法识别时返回 0）。"""
    operation = normalize_operation(value)
    return OPERATIONS.index(operation)


def exist_action_index(value: object) -> int:
    action = normalize_exist_action(value)
    return EXIST_ACTIONS.index(action)

