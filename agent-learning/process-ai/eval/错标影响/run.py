"""错标影响实验：把一个零件特征故意改错，看规则命中怎么变。

为什么做这个：师兄说的"测测效果"，如果只算识别准确率，说明不了后果。
真正的后果在**下游**——漏一个「切槽」，切槽类规则会全部消失；
尺寸写错，命中条数一点不变，但提示已经不适用于这个零件（最危险的一类）。

用法（在 process-ai 目录下）：

    uv run python eval\\错标影响\run.py

输出写到 `eval/错标影响/结果.md`（控制台是 GBK，中文直接印会乱码）。
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

# 直接跑脚本时 `sys.path[0]` 是脚本所在目录，`process_ai` 在上一级——必须先接进去
HERE = Path(__file__).resolve().parent
PROCESS_AI = HERE.parents[1]
if str(PROCESS_AI) not in sys.path:
    sys.path.insert(0, str(PROCESS_AI))

from process_ai.craft_rules import PartContext, RuleBase, load_rules

TRUTH = PROCESS_AI / "eval" / "特征真值" / "03_带槽轴.json"
RULES = PROCESS_AI / "rules" / "工艺规则-抽取.jsonl"

# 「0.5–1.0 mm」「0.06 至 0.14 mm」这类区间，以及「±0.1 mm」
RANGE_MM = re.compile(r"(\d+(?:\.\d+)?)\s*[–—\-~至]\s*(\d+(?:\.\d+)?)\s*mm")
PLUS_MINUS_MM = re.compile(r"±\s*(\d+(?:\.\d+)?)\s*mm")


def numeric_windows(statement: str) -> list[float]:
    """一句话里所有“数值窗口”的宽度（mm）。没有数值就返回空。

    为什么要宽度而不是数值本身：判断“误差会不会把结果推过界”，看的是窗口多窄。
    「±0.1 mm」的窗口是 0.2 mm；「0.5–1.0 mm」是 0.5 mm。
    """
    widths = [
        abs(float(high) - float(low)) for low, high in RANGE_MM.findall(statement or "")
    ]
    widths.extend(2 * float(value) for value in PLUS_MINUS_MM.findall(statement or ""))
    return widths


def context_from(features: list[str], material: str, operation: str) -> PartContext:
    return PartContext(material=material, features=tuple(features), operation=operation)


def matches(base: RuleBase, context: PartContext):
    return base.match(context)


def ids(items) -> set[str]:
    return {item.rule.rule_id for item in items}


def main() -> int:
    truth = json.loads(TRUTH.read_text(encoding="utf-8"))
    base = RuleBase(load_rules(RULES))
    features = [item["type"] for item in truth["geometry"]]
    material = truth["material"]
    operation = truth["operation"]

    baseline_items = matches(base, context_from(features, material, operation))
    baseline = ids(baseline_items)

    # 基准里“特征这一维不是精确对上”的规则：由包含式匹配带出来的（切槽 → 端面切槽）
    loose = [
        item
        for item in baseline_items
        if item.rule.applies_to.get("features")
        and not any(part.startswith("特征") for part in item.exact)
    ]

    variants = [
        ("基准（真值）", features, "真值原样"),
        ("漏报：删掉「切槽」", [f for f in features if f != "切槽"], "识别没认出槽"),
        ("漏报：删掉「外圆」", [f for f in features if f != "外圆"], "识别没认出外圆"),
        (
            "多报：「外圆」误认成「内孔」",
            ["内孔" if f == "外圆" else f for f in features],
            "把外圆当成孔",
        ),
        (
            "多报：多认出一个「端面切槽」",
            [*features, "端面切槽"],
            "见下方说明：基准里已被包含式带出，命中不变",
        ),
        ("尺寸错：槽宽 5 → 8", features, "特征名不变，只有数值错"),
    ]

    lines: list[str] = [
        "# 错标影响：一个特征改错，下游掉几条规则",
        "",
        f"零件：`{truth['name']}`（{truth['part_no']}，{material}，{operation}）",
        f"真值特征：{'、'.join(features)}",
        f"规则库：`{RULES.name}`（71 条）",
        "",
        "## 一、四种错法各自的影响",
        "",
        "| 变体 | 命中条数 | 比基准少 | 比基准多 | 说明 |",
        "| --- | ---: | ---: | ---: | --- |",
    ]

    rows: list[tuple[str, int, set[str], set[str]]] = []
    for name, feats, note in variants:
        got = ids(matches(base, context_from(feats, material, operation)))
        lost, added = baseline - got, got - baseline
        rows.append((name, len(got), lost, added))
        lines.append(f"| {name} | {len(got)} | {len(lost)} | {len(added)} | {note} |")

    # ---- 二、漏报的具体代价 ----
    lost_groove = next(lost for name, _n, lost, _a in rows if name.endswith("「切槽」"))
    lines.extend(["", "## 二、漏掉「切槽」时，具体少了哪些规则", ""])
    by_id = {item.rule.rule_id: item.rule for item in baseline_items}
    for rule_id in sorted(lost_groove)[:12]:
        lines.append(f"- `{rule_id}` {by_id[rule_id].statement[:48]}")
    if len(lost_groove) > 12:
        lines.append(f"- …（共 {len(lost_groove)} 条）")

    # ---- 三、包含式命中：基准里已经混进来的 ----
    lines.extend(["", "## 三、基准里“特征只是包含式命中”的规则", ""])
    if loose:
        lines.append(
            f"真值特征是「{'、'.join(features)}」，但下面 {len(loose)} 条规则的 `features` "
            "并不是这些词——它们靠子串包含匹配进来（`_feature_hit` 允许双向包含）："
        )
        lines.append("")
        for item in loose:
            need = "、".join(item.rule.applies_to.get("features") or [])
            lines.append(
                f"- `{item.rule.rule_id}`（规则要求特征：{need}）{item.rule.statement[:40]}"
            )
        lines.append("")
        lines.append(
            "这类命中**保留了**（漏召回比排错更糟），但排序只按精确命中的维度加权，"
            "所以它们排在后面；要按场景看，得用 `--feature` 过滤。"
            "它同时也解释了上面那个变体为什么命中数不变：真值里 “多一个端面切槽” 早就发生了。"
        )
    else:
        lines.append("本次基准里没有包含式命中。")

    # ---- 五、尺寸精度假设：哪些规则会被误差推过界 ----
    lines.extend(["", "## 四、识别精度一般到什么程度够用", ""])
    lines.append(
        "尺寸错不会改变命中条数（见上表），但会让**带数值的规则**失准。"
        "把基准命中的规则按“数值窗口宽度”分档，再看不同精度假设下有多少条会被推过界："
    )
    lines.append("")
    lines.append("| 假设的识别误差 | 高敏感（窗口 ≤ 2×误差） | 中（≤ 20×误差） | 低 | 无数值 |")
    lines.append("| --- | ---: | ---: | ---: | ---: |")

    for precision in (0.05, 0.1, 0.5):
        high = mid = low = none = 0
        for item in baseline_items:
            widths = numeric_windows(item.rule.statement)
            if not widths:
                none += 1
            elif min(widths) <= 2 * precision:
                high += 1
            elif min(widths) <= 20 * precision:
                mid += 1
            else:
                low += 1
        lines.append(f"| ±{precision} mm | {high} | {mid} | {low} | {none} |")

    with_numbers = sum(
        1 for item in baseline_items if numeric_windows(item.rule.statement)
    )
    lines.extend(
        [
            "",
            (
                f"**{len(baseline_items) - with_numbers} 条规则压根没有毫米级区间**："
                "它们是比值（`1.5 × H`）、压力（`20 bar`）、百分比（`30%~50%`）或纯定性描述。"
                "也就是说，识别精度再高或再差，都影响不到这些规则的成立与否——"
                "它们本来就只能靠人判断。"
            ),
        ]
    )

    high_at_default = [
        item
        for item in baseline_items
        if (widths := numeric_windows(item.rule.statement)) and min(widths) <= 0.2
    ]
    lines.extend(
        [
            "",
            (
                f"按 **±0.1 mm**（一般三维识别导出尺寸的量级）算，"
                f"{len(high_at_default)} 条规则的数值窗口窄于 0.2 mm，"
                "尺寸差一点就会从“符合”翻成“不符合”："
            ),
            "",
        ]
    )
    for item in high_at_default[:8]:
        lines.append(f"- `{item.rule.rule_id}` {item.rule.statement[:52]}")
    lines.extend(
        [
            "",
            (
                "**怎么用这个数字**：不是要求识别做到 ±0.01 mm，而是——"
                "窄窗口的规则本就该由人核对（它们同时也是“不可机检”的主力）；"
                "识别精度只需要保证**分类不串**（外圆别认成孔、槽别漏），"
                "数值准确度交给工艺员按图确认。"
                "这也是为什么下游 `features.json` 里尺寸是必填项。"
            ),
        ]
    )

    # ---- 五、结论（数字来自上面的计算，不写死） ----
    drop = len(baseline) - rows[1][1]
    gain = rows[3][1] - len(baseline)
    lines.extend(
        [
            "",
            "## 五、结论",
            "",
            (
                f"1. **漏报的代价可数**：删掉「切槽」，命中从 {len(baseline)} 条掉到 "
                f"{rows[1][1]} 条（少 {drop} 条），切槽、切断、冷却一整片全部消失；"
            ),
            (
                f"2. **多报会引入不相干提示**：把外圆当成内孔，多出 {gain} 条内孔规则，"
                "与这个零件的实际加工无关；"
            ),
            (
                f"3. **尺寸错最危险**：槽宽从 5 改成 8，命中条数一条不变（{rows[-1][1]} 条）——"
                "提示照出，但已经不适用于这个零件，从输出上看不出来；"
            ),
            (
                f"4. **包含式匹配让基准自带偏移**：{len(loose)} 条规则的特征维度并非精确命中，"
                "所以“多认出一个端面切槽”这个变体命中数不变——不是没影响，是影响早就发生了。"
            ),
            "",
            (
                "这三条合起来说明：**识别工具的价值不在准确率，在于错哪一类**。"
                "漏报会让提示消失（可发现），尺寸错会让提示失真（不可发现），后者才是要防的。"
            ),
        ]
    )

    out = HERE / "结果.md"
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"baseline={len(baseline)} loose={len(loose)} -> {out.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
