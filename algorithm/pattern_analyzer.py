import os
import json
import sys
import re
from collections import defaultdict, Counter


def get_structural_fingerprint(filename):
    """将文件名转换为结构指纹（忽略扩展名）"""
    name, _ = os.path.splitext(filename)
    if not name: return "EMPTY"

    fingerprint = []
    for char in name:
        if char.isdigit():
            fingerprint.append('D')
        elif char.isalpha():
            fingerprint.append('L')
        else:
            fingerprint.append('S')
    return ''.join(fingerprint)


def generate_smart_regex_variants(filenames):
    """
    最终稳健版：
    1. 严格忽略后缀
    2. 【核心】一旦遇到数字或差异，立即根据"是否全为数字"分流
    3. 变动文本块：提取完整内容，为每个独特内容生成独立建议
    """
    if not filenames: return []

    names = [os.path.splitext(f)[0] for f in filenames]
    min_len = min(len(n) for n in names)
    max_len = max(len(n) for n in names)

    if min_len == 0: return ["^.*$"]

    structure_parts = []
    i = 0

    while i < max_len:
        if i >= min_len:
            structure_parts.append(('TAIL', None))
            break

        chars_at_pos = [n[i] for n in names]

        # ✅ 核心判断：如果从当前位置开始，所有样本剩下的部分全是数字
        remaining_parts = [n[i:] for n in names]
        if all(p.isdigit() for p in remaining_parts):
            # 这是一个纯数字尾部，合并处理
            lengths = set(len(p) for p in remaining_parts)
            if len(lengths) == 1:
                structure_parts.append(('DIGIT', fr'\d{{{list(lengths)[0]}}}'))
            else:
                structure_parts.append(('DIGIT', r'\d+'))
            break  # 处理完数字尾部就结束了

        unique_chars = set(chars_at_pos)

        # 1. 固定骨架：非数字且完全一致
        if len(unique_chars) == 1 and not chars_at_pos[0].isdigit():
            structure_parts.append(('FIXED', chars_at_pos[0]))
            i += 1
        else:
            # 2. 变动块扫描（非数字部分）
            start_i = i
            while i < min_len:
                current_chars = [n[i] for n in names]

                # 再次检查：如果从这里开始后面全是数字，立即停！
                rem = [n[i:] for n in names]
                if all(p.isdigit() for p in rem):
                    break

                is_unique_char = len(set(current_chars)) == 1
                # 只有遇到【非数字】且【完全一致】的字符才停止
                if is_unique_char and not current_chars[0].isdigit():
                    break
                i += 1

            segment_samples = [n[start_i:i] for n in names]

            # 分析这个块
            if all(s.isdigit() for s in segment_samples):
                lengths = set(len(s) for s in segment_samples)
                if len(lengths) == 1:
                    structure_parts.append(('DIGIT', fr'\d{{{list(lengths)[0]}}}'))
                else:
                    structure_parts.append(('DIGIT', r'\d+'))
            else:
                # 记录变动文本的具体内容
                structure_parts.append(('VARIABLE_TEXT', segment_samples))

    variants = []

    # 寻找第一个变动文本块进行全量枚举
    for idx, (p_type, p_val_list) in enumerate(structure_parts):
        if p_type == 'VARIABLE_TEXT':
            counter = Counter(p_val_list)

            # 为每一个出现过的独特文本生成一条建议
            for opt, count in counter.most_common():
                temp_parts = structure_parts[:]
                temp_parts[idx] = ('FIXED', opt)

                reg_str = "^"
                for pt, pv in temp_parts:
                    if pt == 'FIXED':
                        reg_str += re.escape(pv)
                    elif pt == 'DIGIT':
                        reg_str += f"({pv})"
                    elif pt == 'VARIABLE_TEXT':
                        reg_str += "(.+?)"
                    elif pt == 'TAIL':
                        reg_str += ".*"
                reg_str += r"\..*$"
                variants.append(reg_str)

            break  # 只拆分第一个最主要的变动点

    # 如果没有变动文本块，生成一条总正则
    if not variants:
        reg_str = "^"
        for pt, pv in structure_parts:
            if pt == 'FIXED':
                reg_str += re.escape(pv)
            elif pt == 'DIGIT':
                reg_str += f"({pv})"
            elif pt == 'VARIABLE_TEXT':
                reg_str += "(.+?)"
            elif pt == 'TAIL':
                reg_str += ".*"
        reg_str += r"\..*$"
        variants.append(reg_str)

    return variants


def analyze_folder(source_dir):
    if not os.path.isdir(source_dir):
        print(f"❌ 错误: 目录不存在或路径无效 -> '{source_dir}'")
        return

    print(f"🔍 正在深度扫描: {source_dir} ...")

    structure_map = defaultdict(list)
    seen_paths = set()
    total_files = 0

    try:
        for root, _, files in os.walk(source_dir):
            for file in files:
                if not file.lower().endswith(
                        ('.jpg', '.jpeg', '.png', '.mp4', '.mov', '.heic', '.avi', '.mkv', '.webp')):
                    continue

                full_path = os.path.abspath(os.path.join(root, file))
                if full_path in seen_paths: continue
                seen_paths.add(full_path)

                fp = get_structural_fingerprint(file)
                structure_map[fp].append(file)
                total_files += 1
    except Exception as e:
        print(f"⚠️ 扫描过程中出错: {e}")

    if total_files == 0:
        print("⚠️ 该目录下没有找到常见的媒体文件。")
        return

    valid_patterns = {fp: names for fp, names in structure_map.items() if len(names) >= 3}

    if not valid_patterns:
        print("⚠️ 未发现出现 3 次以上的规律性命名模式。")
        return

    print(f"✅ 扫描完成！在 {total_files} 个文件中，筛选出 {len(valid_patterns)} 种高频模式（≥3次）。\n")
    print("=" * 90)

    sorted_structures = sorted(valid_patterns.items(), key=lambda x: len(x[1]), reverse=True)

    for fp, filenames in sorted_structures:
        count = len(filenames)
        suggested_regexes = generate_smart_regex_variants(filenames)

        display_fp = fp if len(fp) < 40 else fp[:37] + "..."

        print(f"\n📂 模式 [{count} 个文件]: {display_fp}")
        for idx, reg in enumerate(suggested_regexes, 1):
            print(f"   💡 建议 {idx}: {reg}")
        print("-" * 50)
        for i, sample in enumerate(filenames[:10], 1):
            print(f"  {i:2d}. {sample}")

    print("\n" + "=" * 90)


if __name__ == "__main__":
    source_dir = ""
    config_path = os.path.join(sys.path[0], "config.json")

    if os.path.exists(config_path):
        try:
            with open(config_path, 'r', encoding='utf-8') as f:
                config = json.load(f)
                general_config = config.get("General", config)
                source_dir = general_config.get("source_dir", "")
                if source_dir: print(f"📂 已自动从配置读取路径: {source_dir}")
        except Exception as e:
            print(f"⚠️ 读取配置文件失败: {e}")

    if not source_dir:
        source_dir = input("请输入要分析的文件夹路径: ").strip('"').strip("'")

    analyze_folder(source_dir)
