"""结构化工艺规则库：**规则与证据分离**，可按零件条件过滤（第五阶段 H3）。

和 `rules.py` 是两件事，别混：

| | `rules.py` | `craft_rules.py`（本文件） |
| --- | --- | --- |
| 是什么 | **检查器**的 8 条判据（E001…W001） | 从资料里抽出的**工艺知识**（余量、热处理、装夹…） |
| 靠什么成立 | ISO 6983 / 控制器手册 | 论文原文（每条必须带 `文件:位置` + 摘录） |
| 谁写的 | 我按标准抄的 | 从语料抽取（`origin=extracted`）或演示数据（`origin=demo`） |
| 判对错 | 不判，只查一致性 | **也不判**——规则是提示，裁决权在工艺员 |

三条设计规矩，都是为了"0 幻觉"这条验收：

1. **没有出处的规则不合法**：`evidence` 至少一条，且 `source` / `locator` / `quote` 三个字段
   都不许空。抽取器里还会再加一道"摘录必须真的出现在那一段原文里"的核对——
   但那是抽取器的事，读的一方也要先能拒绝**结构性**的残次品；
2. **`quote` 不许太短**（< 8 字符直接报错）：四个字的"摘录"什么也核不了，
   留着它等于给规则发一张"看起来有出处"的通行证；
3. **演示数据不许伪装成真实出处**：`origin=demo` 的 `source` 必须以 `demo/` 开头，
   反之 `origin=extracted` 不许用 `demo/` 前缀。这条防的是"演练用的假数据被当真规则用"——
   夹具与真实数据混在一起，是这个仓库踩过的坑（T43）。

过滤为什么用**宽松匹配**：`45钢` / `45 钢` / `45钢（正火）` 都是同一个材料，
严格相等会让规则"明明有却不命中"。所以归一后做**包含**判断，宁可多命中——
规则是给人看的提示，多给一条的代价远小于漏掉一条。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

RULE_ID_PATTERN = re.compile(r"^CR-(\d{4})$")

APPLY_FIELDS: tuple[str, ...] = (
    "materials",
    "features",
    "tools",
    "stage",
    "machines",
    "operations",
)
"""`applies_to` 允许的键。**空列表 = 通配**（这条规则不限这个维度）。

`tools` 是 2026-11-27 加的：30 条样本里 **17 条（57%）依赖刀片类型/几何**，
而当时四维里没有它，于是两条语义相反的规则只能靠 `note` 里的自然语言提醒：

- `CR-0028` 螺纹前毛坯**不必**车准（全齿形刀片，牙型由刀片成形）
- `CR-0082` 螺纹前外径**必须**车准（V 型刀片，牙型靠走刀切出）

加这一维之后，这两条能被机械区分，也能进排序权重。
"""

ORIGINS: frozenset[str] = frozenset({"extracted", "demo", "manual"})

MIN_QUOTE_CHARS = 8
"""摘录的最短长度。四个字的"摘录"核不了任何东西，等于没有出处。"""

TOP_LEVEL_FIELDS: frozenset[str] = frozenset(
    {"rule_id", "statement", "applies_to", "evidence", "origin", "parameters", "note"}
)

_FULLWIDTH = str.maketrans(
    "０１２３４５６７８９ＡＢＣＤＥＦＧＨＩＪＫＬＭＮＯＰＱＲＳＴＵＶＷＸＹＺ",
    "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ",
)


class RuleSchemaError(ValueError):
    """规则文件不合格。**带行号**——只说"格式错"等于让人从第一行开始数。"""


@dataclass(frozen=True)
class Evidence:
    """一条出处：哪篇、哪一页、原文怎么说的。"""

    source: str
    locator: str
    quote: str

    def to_dict(self) -> dict:
        return {"source": self.source, "locator": self.locator, "quote": self.quote}


@dataclass(frozen=True)
class CraftRule:
    """一条工艺规则。`statement` 是可读的结论，`applies_to` 是它的适用条件。"""

    rule_id: str
    statement: str
    applies_to: dict[str, tuple[str, ...]]
    evidence: tuple[Evidence, ...]
    origin: str = "extracted"
    parameters: dict = field(default_factory=dict)
    note: str = ""

    def to_dict(self) -> dict:
        return {
            "rule_id": self.rule_id,
            "statement": self.statement,
            "applies_to": {key: list(value) for key, value in self.applies_to.items()},
            "evidence": [item.to_dict() for item in self.evidence],
            "origin": self.origin,
            "parameters": dict(self.parameters),
            "note": self.note,
        }

    @property
    def citations(self) -> tuple[str, ...]:
        """`文件:位置` 形式，与 notes-qa 的引用口径一致（能直接拿去回查）。"""
        return tuple(f"{item.source}:{item.locator}" for item in self.evidence)


# ---- 校验 ----


def _norm(text: str) -> str:
    """归一：去空白、全角转半角、大小写不敏感。只用于**比对**，返回给读者的仍是原文。"""
    return "".join((text or "").split()).translate(_FULLWIDTH).casefold()


def _as_str_list(value, field_name: str, where: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise RuleSchemaError(f"{where}：{field_name} 必须是字符串列表")
    return tuple(item for item in value if item.strip())


def _parse_evidence(items, where: str) -> tuple[Evidence, ...]:
    if not isinstance(items, list) or not items:
        raise RuleSchemaError(
            f"{where}：evidence 至少要有一条（没有出处的规则不许进库）"
        )
    parsed: list[Evidence] = []
    for index, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            raise RuleSchemaError(f"{where}：evidence 第 {index} 条必须是对象")
        source = str(item.get("source") or "").strip()
        locator = str(item.get("locator") or "").strip()
        quote = str(item.get("quote") or "").strip()
        missing = [
            name
            for name, value in (
                ("source", source),
                ("locator", locator),
                ("quote", quote),
            )
            if not value
        ]
        if missing:
            raise RuleSchemaError(
                f"{where}：evidence 第 {index} 条缺 {'、'.join(missing)}"
            )
        if len(quote) < MIN_QUOTE_CHARS:
            raise RuleSchemaError(
                f"{where}：evidence 第 {index} 条摘录只有 {len(quote)} 个字符"
                f"（至少要 {MIN_QUOTE_CHARS} 个才核得动）"
            )
        parsed.append(Evidence(source=source, locator=locator, quote=quote))
    return tuple(parsed)


def parse_rule(data: dict, where: str) -> CraftRule:
    """把一行 JSON 校验成 `CraftRule`。`where` 用于报错定位（`第 3 行`）。"""
    if not isinstance(data, dict):
        raise RuleSchemaError(f"{where}：每行必须是一个 JSON 对象")

    unknown = sorted(set(data) - TOP_LEVEL_FIELDS)
    if unknown:
        # 未知字段必须报错而不是忽略：`material` 写成单数会让过滤**永远不命中**，
        # 而文件看起来完全正常——这类静默失效比报错难查得多
        raise RuleSchemaError(
            f"{where}：未知字段 {'、'.join(unknown)}"
            f"（只允许 {'、'.join(sorted(TOP_LEVEL_FIELDS))}）"
        )

    rule_id = str(data.get("rule_id") or "").strip()
    if not RULE_ID_PATTERN.match(rule_id):
        raise RuleSchemaError(f"{where}：rule_id 必须是 CR-NNNN，实际是 {rule_id!r}")

    statement = str(data.get("statement") or "").strip()
    if len(statement) < MIN_QUOTE_CHARS:
        raise RuleSchemaError(f"{where}：statement 太短，写清楚是哪条工艺结论")

    applies_to_raw = data.get("applies_to") or {}
    if not isinstance(applies_to_raw, dict):
        raise RuleSchemaError(f"{where}：applies_to 必须是对象")
    unknown_apply = sorted(set(applies_to_raw) - set(APPLY_FIELDS))
    if unknown_apply:
        raise RuleSchemaError(
            f"{where}：applies_to 里有未知键 {'、'.join(unknown_apply)}"
            f"（只允许 {'、'.join(APPLY_FIELDS)}）"
        )
    applies_to = {
        key: _as_str_list(applies_to_raw.get(key), key, where) for key in APPLY_FIELDS
    }

    origin = str(data.get("origin") or "extracted").strip()
    if origin not in ORIGINS:
        raise RuleSchemaError(
            f"{where}：origin 必须是 {'/'.join(sorted(ORIGINS))}，实际是 {origin!r}"
        )

    evidence = _parse_evidence(data.get("evidence"), where)
    for item in evidence:
        is_demo = item.source.startswith("demo/")
        if origin == "demo" and not is_demo:
            raise RuleSchemaError(
                f"{where}：origin=demo 的出处必须以 demo/ 开头（不许伪装成论文）"
            )
        if origin != "demo" and is_demo:
            raise RuleSchemaError(
                f"{where}：demo/ 开头的出处只能配 origin=demo（演示数据不许混进真实规则）"
            )

    parameters = data.get("parameters") or {}
    if not isinstance(parameters, dict):
        raise RuleSchemaError(f"{where}：parameters 必须是对象")

    return CraftRule(
        rule_id=rule_id,
        statement=statement,
        applies_to=applies_to,
        evidence=evidence,
        origin=origin,
        parameters=dict(parameters),
        note=str(data.get("note") or "").strip(),
    )


def load_rules(path: str | Path) -> tuple[CraftRule, ...]:
    """读 JSONL 规则文件。空行跳过，其余每行独立校验（报错带行号）。"""
    source = Path(path)
    try:
        raw = source.read_text(encoding="utf-8")
    except OSError as exc:
        raise RuleSchemaError(f"读不了规则文件 {source}：{exc}") from exc

    rules: list[CraftRule] = []
    seen: dict[str, int] = {}
    for line_no, line in enumerate(raw.splitlines(), start=1):
        if not line.strip():
            continue
        where = f"第 {line_no} 行"
        try:
            data = json.loads(line)
        except json.JSONDecodeError as exc:
            raise RuleSchemaError(f"{where}：不是合法 JSON（{exc}）") from exc
        rule = parse_rule(data, where)
        if rule.rule_id in seen:
            raise RuleSchemaError(
                f"{where}：rule_id {rule.rule_id} 与第 {seen[rule.rule_id]} 行重复"
            )
        seen[rule.rule_id] = line_no
        rules.append(rule)
    if not rules:
        raise RuleSchemaError(f"规则文件是空的：{source}")
    return tuple(rules)


# ---- 过滤 ----


@dataclass(frozen=True)
class PartContext:
    """要匹配的零件条件。**空值表示"这一维不限"**，会命中所有不限制它的规则。"""

    material: str = ""
    features: tuple[str, ...] = ()
    tool: str = ""
    """刀片类型 / 刀具几何（如「全齿形刀片」「V 型刀片」）。留空 = 不限刀具。"""
    stage: str = ""
    """加工阶段（粗车 / 半精车 / 精车）。留空 = 不限阶段。

    2026-11-28 加：铸铁的粗车与精车参数此前只能"两条同时给出"，
    因为 `operations` 只写「车削」，分不出阶段。`--check` 报的 3 组冲突都是这个原因。
    """
    machine: str = ""
    operation: str = ""

    def describe(self) -> str:
        parts = [
            f"material={self.material or '不限'}",
            f"features={'/'.join(self.features) or '不限'}",
            f"machine={self.machine or '不限'}",
            f"operation={self.operation or '不限'}",
        ]
        return "，".join(parts)


@dataclass(frozen=True)
class Match:
    """命中结果。`hits` 是**给人看的理由**——"为什么这条规则适用于这个零件"。"""

    rule: CraftRule
    hits: tuple[str, ...]
    exact: tuple[str, ...] = ()
    """**精确对上**的维度（不含"包含式"命中）。

    为什么单独记：`_feature_hit` 允许双向包含（这样「轴类」能对上「轴类工件」），
    副作用是「端面」也会命中「端面切槽」——实测（2026-11-09）`show_task` 里
    一个只有「外圆/端面」的零件，前两条提示是端面**切槽**的规则。
    包含式命中该**保留**（否则漏召回），但不该和精确命中一样重。
    """

    @property
    def specificity(self) -> int:
        """命中的**加权具体度**：材料 3 / 特征 2 / 工序 1，越大越靠前。

        为什么不数条数（原来就是 `len(hits)`）：车削库里 48 条规则全是「工序：车削」，
        于是"只限工序"的通用规则和"限定材料"的专门规则分数一样，同分再按编号排——
        实测（2026-11-09）问「车不锈钢怎么定进给」，材料限定的 `CR-0071`
        被 `CR-0001/0002/0004` 压在后面，读者看不到它。

        维度越"窄"越该靠前：一条只对不锈钢成立的规则，比一条对所有车削都成立的规则
        更贴题。这是排序问题，不是过滤问题——**没有丢数据**。
        """
        weights = {"材料": 3, "刀具": 3, "特征": 2, "阶段": 2, "工序": 1}
        total = 0
        for hit in self.exact:
            for prefix, weight in weights.items():
                if hit.startswith(prefix):
                    total += weight
                    break
            else:  # pragma: no cover —— 未知维度按最宽处理，保守
                total += 1
        return total


_LABELS = {
    "materials": "材料",
    "machines": "机床",
    "operations": "工序",
    "features": "特征",
    "tools": "刀具",
    "stage": "阶段",
}


TOOL_ALIASES: dict[str, str] = {
    "全牙型刀片": "全齿形刀片",
    "全牙型": "全齿形刀片",
    "全齿形": "全齿形刀片",
    "fullform": "全齿形刀片",
    "fullprofile": "全齿形刀片",
    "v型": "v型刀片",
    "c型": "c型刀片",
    "多刃": "多刃刀片",
    "wiper": "wiper刀片",
}
"""刀具维度的**受控词表**：同一类刀片的两种叫法必须归一，否则互相漏召回。

实测（2026-11-27）：`CR-0028` 写作「全齿形刀片」、`CR-0081` 写作「全牙型刀片」，
两者是同一类刀片（full form / full profile）。查「全齿形」只出 0028，查「全牙型」只出 0081——
**同一个零件被拆成了两套答案**。这类问题只在加了维度之后才暴露，靠人眼很难发现。

归一函数放在匹配时做（不写回文件）：原始用词是证据的一部分，要保留可回查。
"""


def canonical_tool(text: str) -> str:
    """刀具名归一：走受控词表，查不到就返回原值（保留未知型号）。"""
    key = _norm(text)
    return TOOL_ALIASES.get(key, key)


MATERIAL_ALIASES: dict[str, str] = {
    # 铸铁：国内用牌号（HT/QT），手册用 EN 标准或类别名
    "ht200": "灰铸铁",
    "ht250": "灰铸铁",
    "ht300": "灰铸铁",
    "灰口铸铁": "灰铸铁",
    "en-gjl-250c": "灰铸铁",
    "qt400": "球墨铸铁",
    "qt500": "球墨铸铁",
    "qt600": "球墨铸铁",
    "球铁": "球墨铸铁",
    "en-gjs-500-14c": "球墨铸铁",
    # 钛合金：牌号与状态代号
    "tc4": "钛合金",
    "ti-6al-4v": "钛合金",
    "ti6al4v": "钛合金",
    "ta2": "钛合金",
    "ta3": "钛合金",
    # 铝合金牌号：师兄给的零件材料就写的是「2024」
    "2024": "铝合金",
    "6061": "铝合金",
    "7075": "铝合金",
    "2a12": "铝合金",
    "7a04": "铝合金",
    "ly12": "铝合金",
    # 奥氏体不锈钢的常见牌号
    "304": "奥氏体不锈钢",
    "316": "奥氏体不锈钢",
    "316l": "奥氏体不锈钢",
    "1cr18ni9ti": "奥氏体不锈钢",
    # 双相钢：只归一“2205”这一类，**不并入“双相不锈钢”**
    # （2507 是另一档，参数不同；并进去会让 2507 的零件命中 2205 的参数）
    "2205": "2205双相不锈钢",
    "saf2205": "2205双相不锈钢",
    "uns s32205": "2205双相不锈钢",
}
"""材料名的**受控词表**：牌号、标准代号、类别名指向同一个规范词。

为什么需要：规则里写「灰铸铁」，需求单里写 `HT250`，`_text_hit` 的包含式匹配对不上
（"HT250" 与 "灰铸铁" 没有子串关系），结果是**规则明明有、却查不到**——
这和 `TOOL_ALIASES` 是同一类问题，只是发生在材料维。

**边界**：只归一"同一材料的两种叫法"，不做上下位归并。
所以 `2205` 与 `2507` 都是双相钢，但只把 `2205` 归到 `2205双相不锈钢`，
不把两者都归成 `双相不锈钢`——否则 2507 的零件会拿到 2205 的切削速度。
"""


def canonical_material(text: str) -> str:
    """材料名归一：走受控词表，查不到就返回原值。"""
    key = _norm(text)
    return MATERIAL_ALIASES.get(key, key)


def _material_exact(values: tuple[str, ...], actual: str) -> bool:
    """归一后完全相等才算精确命中（`HT250` 对 `灰铸铁` 算精确：已是同一个规范词）。"""
    if not values or not actual:
        return False
    needle = canonical_material(actual)
    return any(needle == canonical_material(value) for value in values)


def _material_hit(values: tuple[str, ...], actual: str) -> bool:
    """材料维度：先归一再比对，保留原有的包含式匹配（「不锈钢」仍能对上「奥氏体不锈钢」）。"""
    if not values:
        return True
    needle = canonical_material(actual)
    if not needle:
        return False
    return any(
        needle == canonical_material(value)
        or needle in canonical_material(value)
        or canonical_material(value) in needle
        for value in values
    )


def _tool_hit(values: tuple[str, ...], actual: str) -> bool:
    """刀具维度**只做归一等值比较**：不做包含式匹配——「全齿形」包含于「全齿形刀片」是巧合，
    换成「V 型」与「V 型刀片」也一样，但「刀片」包含于所有刀片名，包含式会全部命中。"""
    if not values:
        return True
    needle = canonical_tool(actual)
    if not needle:
        return False
    return any(needle == canonical_tool(value) for value in values)


def _text_hit(values: tuple[str, ...], actual: str) -> bool:
    if not values:
        return True
    needle = _norm(actual)
    if not needle:
        return False  # 规则限定了这一维，但零件没给 → 不命中（不猜）
    return any(
        needle == _norm(value) or needle in _norm(value) or _norm(value) in needle
        for value in values
    )


def _feature_hit(values: tuple[str, ...], actual: tuple[str, ...]) -> bool:
    """规则限定的特征，是否被零件的特征**覆盖**——注意方向是单向的。

    **规则侧必须落在零件侧里面**：规则说「端面」，零件有「端面切槽」→ 命中（切槽件也要做端面）；
    规则说「端面切槽」，零件只有「端面」→ **不命中**。

    此前是双向包含，于是圆环零件（只有"端面"）命中了 4 条端面切槽规则
    （2026-11-29 实测：36 条命中里 4 条全错）。方向反了比漏召回更糟——
    漏召回使用者看不出来，误命中会被当成"这条对我适用"。
    """
    if not values:
        return True
    if not actual:
        return False
    return any(
        _norm(value) == _norm(item) or _norm(value) in _norm(item)
        for value in values
        for item in actual
    )


def _overlaps(values_a: tuple[str, ...], values_b: tuple[str, ...], norm) -> bool:
    """两个维度是否相交：**有一方通配**就算相交，否则看包含关系。"""
    left = {norm(item) for item in values_a}
    right = {norm(item) for item in values_b}
    if not left or not right:
        return True
    return any(a == b or a in b or b in a for a in left for b in right)


def same_scope(left: CraftRule, right: CraftRule) -> bool:
    """两条规则是否落在同一场景：**工序、特征、材料、刀具**四维都不冲突。

    通配一侧算同一场景，是刻意的：一条"任何车削都适用"的规则与一条"切槽专用"的规则
    必然会同时命中一个切槽零件——那正是需要人看一眼的组合。

    **材料必须参与判断**（2026-11-28 修）。此前只看工序与特征，于是
    「2205 车削参数」「灰铸铁粗车参数」「钛合金起步参数」被归成同一组"冲突"——
    它们的材料根本不同，不可能对同一个零件给出互相矛盾的建议。这种假冲突一多，
    真正需要裁决的那几组就被淹了。刀具同理（`CR-0028` 与 `CR-0082` 结论相反，
    差别在刀片类型，归一到刀具维之后不该再算冲突）。
    """
    if not _overlaps(
        left.applies_to.get("operations") or (),
        right.applies_to.get("operations") or (),
        _norm,
    ):
        return False
    if not _overlaps(
        left.applies_to.get("features") or (),
        right.applies_to.get("features") or (),
        _norm,
    ):
        return False
    return (
        _overlaps(
            left.applies_to.get("materials") or (),
            right.applies_to.get("materials") or (),
            canonical_material,
        )
        and _overlaps(
            left.applies_to.get("tools") or (),
            right.applies_to.get("tools") or (),
            canonical_tool,
        )
        # 阶段是硬前提：粗车与精车各自的参数不会互相打架（2026-11-28 加）
        and _overlaps(
            left.applies_to.get("stage") or (),
            right.applies_to.get("stage") or (),
            _norm,
        )
    )


def _param_value_repr(value) -> str:
    """把参数值压成可比较的字符串（dict/list 也稳定，不受键序影响）。"""
    if isinstance(value, dict):
        return json.dumps(
            {str(k): _param_value_repr(v) for k, v in sorted(value.items())},
            ensure_ascii=False,
            sort_keys=True,
        )
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(_param_value_repr(item) for item in value) + "]"
    return str(value).strip()


def _param_key(name: str) -> str:
    """参数名的归一：去单位后缀、去空白、小写。`轴向切削深度_mm` → `轴向切削深度`。"""
    head = re.split(r"[_（(]", str(name))[0]
    return "".join(head.split()).casefold()


def shares_parameters(left: CraftRule, right: CraftRule) -> bool:
    """两条规则是否**同场景、约束同一个参数、且给出的值不同**——这才是"可能打架"。

    值相同的不算（2026-11-28 修）：`悬伸 <1.5H` 与 `悬伸 >1.5H` 共用 `overhang_ratio_H=1.5`，
    但那是同一个分界点，两条说的是"低于怎么办、高于怎么办"，本来就不矛盾。
    """
    if not same_scope(left, right):
        return False
    left_values: dict[str, str] = {}
    for key, value in left.parameters.items():
        left_values.setdefault(_param_key(key), _param_value_repr(value))
    for key, value in right.parameters.items():
        normalized = _param_key(key)
        if normalized in left_values and left_values[normalized] != _param_value_repr(value):
            return True
    return False


def _text_exact(values: tuple[str, ...], actual: str) -> bool:
    """归一后**完全相等**（不含包含式匹配）。"""
    if not values or not actual:
        return False
    needle = _norm(actual)
    return any(needle == _norm(value) for value in values)


def _feature_exact(values: tuple[str, ...], actual: tuple[str, ...]) -> bool:
    if not values or not actual:
        return False
    return any(_norm(item) == _norm(value) for item in actual for value in values)


def missing_dimensions(rule: CraftRule, context: PartContext) -> tuple[str, ...]:
    """规则限定了、但零件条件里**没给**的维度（"不命中"不等于"不适用"）。

    为什么需要它：`CR-0028`（全齿形刀片：螺纹前不必车准）限定了 `tools`，
    需求单没写刀具时它**根本不会命中**——既不在 `hits` 里，也不在 `unchecked` 里，
    读者完全不知道"库里还有这么一条，只是你没给条件"。

    返回值用中文维度名（和 `_LABELS` 一致），空元组表示"该给的都给了"。
    如果某一维**给了但对不上**，直接返回空：那是"不适用"，不是"缺条件"。
    """
    missing: list[str] = []
    for key, actual, hit in (
        ("materials", context.material, _material_hit),
        ("tools", context.tool, _tool_hit),
        ("stage", context.stage, _text_hit),
        ("machines", context.machine, _text_hit),
        ("operations", context.operation, _text_hit),
    ):
        values = rule.applies_to.get(key, ())
        if not values:
            continue
        if not str(actual).strip():
            missing.append(_LABELS[key])
        elif not hit(values, actual):
            return ()
    features = rule.applies_to.get("features", ())
    if features:
        if not context.features:
            missing.append(_LABELS["features"])
        elif not _feature_hit(features, context.features):
            return ()
    return tuple(missing)


def uncovered_features(rules, context: PartContext) -> tuple[str, ...]:
    """零件条件里给了、但**库里没有任何规则用到**的特征词。

    为什么单列：给了「薄壁」却一条规则都不命中时，读者分不清是
    "这个零件没有薄壁要求"还是"库里根本没有薄壁类规则"。
    后者是**覆盖缺口**，是能写进汇报、也能指导下一步补什么的结论。
    """
    used = {
        _norm(name)
        for rule in rules
        for name in (rule.applies_to.get("features") or ())
    }
    return tuple(name for name in context.features if _norm(name) not in used)


NUMERIC_PARAM_KEYS = {
    "vc",
    "fn",
    "ap",
    "进给率",
    "进给量",
    "切削速度",
    "切深",
    "切削深度",
    "刀尖半径",
}
"""算得上"给了具体参数"的参数键。像 `coolant` 那种只给做法的不算。"""


def material_coverage(rules, context: PartContext) -> dict:
    """零件材料的覆盖情况：**提到它的规则几条**、其中**给了数值的几条**。

    为什么不是简单的"有没有"：零件是 2024 铝时，库里确实有一条（`CR-0071` 易粘刀材料
    用高压冷却）提到"铝"，但它**不给任何切削参数**。若只说"已覆盖"，读者会以为
    那些切削速度是查出来的；若说"完全没覆盖"，又与事实不符。
    """
    needle = canonical_material(context.material)
    if not needle:
        return {"material": "", "mentioned": 0, "with_numbers": 0}
    mentioned = 0
    with_numbers = 0
    for rule in rules:
        materials = rule.applies_to.get("materials") or ()
        hit = any(
            needle == canonical_material(value)
            or needle in canonical_material(value)
            or canonical_material(value) in needle
            for value in materials
        )
        if not hit:
            continue
        mentioned += 1
        if {_param_key(key) for key in (rule.parameters or {})} & NUMERIC_PARAM_KEYS:
            with_numbers += 1
    return {
        "material": context.material,
        "mentioned": mentioned,
        "with_numbers": with_numbers,
    }


def pending_summary(
    rules, context: PartContext, *, matched_ids=(), limit: int = 3
) -> dict:
    """汇总"因条件没给而未参与判断"的规则：按维度计数 + 最多 `limit` 条样例。

    规则命中段与规则校验段共用这一份，别各算一遍——两处口径不一致时，
    读者会看到"命中里说缺刀具 1 条、校验里说 0 条"这种自相矛盾。
    """
    counts: dict[str, int] = {}
    sample: list[dict] = []
    for rule in rules:
        if rule.rule_id in matched_ids:
            continue
        missing = missing_dimensions(rule, context)
        if not missing:
            continue
        for dim in missing:
            counts[dim] = counts.get(dim, 0) + 1
        if len(sample) < limit:
            sample.append({"rule_id": rule.rule_id, "missing": list(missing)})
    return {"counts": counts, "sample": sample}


def match_rule(rule: CraftRule, context: PartContext) -> Match | None:
    """一条规则对一个零件：全维度都对上才算命中。

    `hits` 是"命中了哪些维度"（给人看），`exact` 只装完全相等的那部分（给排序用）。
    """
    hits: list[str] = []
    exact: list[str] = []

    # 刀具维度用归一等值（`_tool_hit`），其余用包含式（`_text_hit`）：
    # 「全齿形」与「全牙型」必须归一到同一个词，否则同一类刀片会被拆成两套答案。
    for key, actual, hit_fn, exact_fn in (
        ("materials", context.material, _material_hit, _material_exact),
        ("tools", context.tool, _tool_hit, _tool_hit),
        ("stage", context.stage, _text_hit, _text_exact),
        ("machines", context.machine, _text_hit, _text_exact),
        ("operations", context.operation, _text_hit, _text_exact),
    ):
        values = rule.applies_to.get(key, ())
        if not hit_fn(values, actual):
            return None
        if values:
            label = f"{_LABELS[key]}：{actual}"
            hits.append(label)
            if exact_fn(values, actual):
                exact.append(label)

    if not _feature_hit(rule.applies_to.get("features", ()), context.features):
        return None
    if rule.applies_to.get("features"):
        label = f"特征：{'、'.join(context.features)}"
        hits.append(label)
        if _feature_exact(rule.applies_to.get("features", ()), context.features):
            exact.append(label)

    return Match(rule=rule, hits=tuple(hits), exact=tuple(exact))


class RuleBase:
    """规则集合。加载时校验，查询时排序——**不做语义检索**（那是 notes-qa 的活）。"""

    def __init__(self, rules: tuple[CraftRule, ...]) -> None:
        if not rules:
            raise RuleSchemaError("规则库不能为空")
        ids = [rule.rule_id for rule in rules]
        if len(set(ids)) != len(ids):
            raise RuleSchemaError("规则库里有重复的 rule_id")
        self.rules = rules

    @classmethod
    def load(cls, path: str | Path) -> RuleBase:
        return cls(load_rules(path))

    def match(self, context: PartContext) -> list[Match]:
        """命中的规则，**越具体越靠前**（命中维度多的先看），同分按编号。"""
        matched = [
            hit for rule in self.rules if (hit := match_rule(rule, context)) is not None
        ]
        return sorted(matched, key=lambda hit: (-hit.specificity, hit.rule.rule_id))

    def by_origin(self, origin: str) -> list[CraftRule]:
        return [rule for rule in self.rules if rule.origin == origin]

    def conflict_groups(self) -> list[list[CraftRule]]:
        """把**同一场景 + 同一参数**的规则聚成组（组内 ≥2 条就要人看一眼）。

        为什么需要它：同一参数在不同场景下的推荐值可能相反，而库里只写了
        `operations: 车削` 时两条会同时命中。实测（2026-11-02，语料补齐后抽的第一批）：

        - `ap ≤ 2/3·RE`（一般车削，避免振动）
        - 切槽 `ap > 刀尖半径`（避免偏斜）
        - `RE 尽可能大`（切削刃坚固）vs `振动趋势取小 RE`（避免振动）

        三对都对，但**同时给使用者就是互相打架**。本方法**只分组、不判对错**；
        而且要求**参数键也重叠**，否则"车削"这一层会把所有规则都串成一组，等于没信息。
        """
        remaining = list(self.rules)
        groups: list[list[CraftRule]] = []
        while remaining:
            seed = remaining.pop(0)
            group = [seed]
            for other in list(remaining):
                if any(shares_parameters(member, other) for member in group):
                    group.append(other)
                    remaining.remove(other)
            groups.append(group)
        return [group for group in groups if len(group) > 1]


# ---- 渲染与命令行 ----


def render_match(match: Match, *, quote_chars: int = 80) -> str:
    """一条命中渲染成"结论 + 命中原因 + 出处"，这是组会上要展示的那三行。"""
    rule = match.rule
    lines = [f"[{rule.rule_id}] {rule.statement}"]
    if match.hits:
        lines.append(f"  命中：{'；'.join(match.hits)}")
    else:
        lines.append("  命中：无条件（对所有零件都适用）")
    for item in rule.evidence:
        # 摘录里的换行是 PDF 排版留下的（英文手册常把词断开：`recommend-\ned`），
        # 原样打印会让"依据"占三行。只压空白、不改字——核对时仍以 JSONL 里的原文为准。
        flat = " ".join(item.quote.split())
        quote = flat if len(flat) <= quote_chars else flat[:quote_chars] + "…"
        lines.append(f"  依据：{item.source}:{item.locator}")
        lines.append(f"        「{quote}」")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    """`python -m process_ai rules --file ... [--material 45钢 --feature 外圆 ...]`。"""
    parser = argparse.ArgumentParser(
        prog="python -m process_ai rules",
        description="按零件条件过滤结构化工艺规则（离线、0 元；不判对错，只给命中与出处）",
    )
    parser.add_argument("--file", required=True, help="规则文件（JSONL）")
    parser.add_argument("--material", default="", help="材料，如 45钢")
    parser.add_argument(
        "--feature", action="append", default=[], help="零件特征，可重复给多个"
    )
    parser.add_argument(
        "--tool", default="", help="刀片类型/刀具几何，如「全齿形刀片」「V型刀片」"
    )
    parser.add_argument(
        "--stage",
        default="",
        help="加工阶段，如 粗车/半精车/精车。**不给就查不到限定了阶段的规则**（会记进 pending）",
    )
    parser.add_argument("--machine", default="", help="机床，如 数控车床")
    parser.add_argument("--operation", default="", help="工序，如 粗车")
    parser.add_argument("--json", action="store_true", help="输出 JSON（给程序读）")
    parser.add_argument("--list", action="store_true", help="不做过滤，列出全部规则")
    parser.add_argument(
        "--check",
        action="store_true",
        help=(
            "只做一致性检查：列出**落在同一场景**的规则组（同一工序、特征相交或通配）。"
            "不判断孰对孰错——同一参数在不同场景下推荐值可能相反，工具只负责把它们摆到一起"
        ),
    )
    args = parser.parse_args(argv)

    try:
        base = RuleBase.load(args.file)
    except RuleSchemaError as exc:
        print(f"规则文件不合格：{exc}", file=sys.stderr)
        return 2

    if args.check:
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):  # pragma: no cover
            pass
        groups = base.conflict_groups()
        print(f"规则库 {args.file}：{len(base.rules)} 条")
        if not groups:
            print("没有「同场景 + 同参数」的规则组（不需要人看冲突）")
            return 0
        print(f"其中 {len(groups)} 组「同场景 + 同参数」，需要人看一眼：")
        for index, group in enumerate(groups, 1):
            print(f"\n[组 {index}]")
            for rule in group:
                scope = (
                    "，".join(
                        f"{_LABELS.get(key, key)}={'/'.join(values)}"
                        for key, values in rule.applies_to.items()
                        if values
                    )
                    or "全场景"
                )
                print(f"  {rule.rule_id}  {rule.statement[:56]}")
                print(f"           场景：{scope}")
                if rule.parameters:
                    # 把参数值也打出来：同一参数键下的"分支"（>1.5H / <1.5H）和
                    # "取舍"（尽可能大 / 较小）肉眼一看就能分开，不用回原文
                    detail = "，".join(
                        f"{key}={value}" for key, value in rule.parameters.items()
                    )
                    print(f"           参数：{detail}")
            # 直接指出哪条条件更具体：这层判断不需要人做，算出来就行
            ranked = sorted(
                group, key=lambda rule: -sum(1 for v in rule.applies_to.values() if v)
            )
            top = ranked[0]
            top_dims = sum(1 for v in top.applies_to.values() if v)
            if len(ranked) > 1 and top_dims > sum(
                1 for v in ranked[1].applies_to.values() if v
            ):
                print(
                    f"  → 条件更具体的是 {top.rule_id}（限定 {top_dims} 个维度），"
                    "检索时会排在前面；若两者结论不同，按它执行"
                )
            else:
                print("  → 两条条件一样宽，需要人按实际工况取舍")
        print(
            "\n注意：只指出「同一场景有多条」，不判断孰对孰错——"
            "两条都对但前提不同（如「一般车削」与「切槽」）时，要靠 features 把它们分开"
        )
        return 0

    context = PartContext(
        material=args.material,
        features=tuple(args.feature),
        tool=args.tool,
        stage=args.stage,
        machine=args.machine,
        operation=args.operation,
    )
    if args.list:
        matches = [Match(rule=rule, hits=()) for rule in base.rules]
    else:
        matches = base.match(context)

    if args.json:
        payload = {
            "file": args.file,
            "context": {
                "material": context.material,
                "features": list(context.features),
                "tool": context.tool,
                "stage": context.stage,
                "machine": context.machine,
                "operation": context.operation,
            },
            "total": len(base.rules),
            "matched": len(matches),
            "pending": pending_summary(
                base.rules, context, matched_ids={hit.rule.rule_id for hit in matches}
            ),
            "rules": [hit.rule.to_dict() | {"hits": list(hit.hits)} for hit in matches],
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):  # pragma: no cover —— 非标准流
        pass
    print(f"规则库 {args.file}：共 {len(base.rules)} 条，命中 {len(matches)} 条")

    # "查不到"有两种原因：库里没有，或者你没给条件。后者不写出来就会被当成前者。
    pending = pending_summary(
        base.rules, context, matched_ids={hit.rule.rule_id for hit in matches}
    )
    if pending["counts"]:
        detail = "、".join(f"{dim} {num} 条" for dim, num in sorted(pending["counts"].items()))
        print(f"另有 {detail}规则因条件没给而未参与判断（补上条件后才会命中）")
    gaps = uncovered_features(base.rules, context)
    if gaps:
        # 给了条件却没有任何规则用它——这是"库的覆盖缺口"，与"条件没给"是两件事
        print(f"注意：特征「{'、'.join(gaps)}」在库里没有任何规则用到（覆盖缺口，不是条件问题）")
    coverage = material_coverage(base.rules, context)
    if coverage["material"] and not coverage["mentioned"]:
        print(f"注意：材料「{coverage['material']}」在库里没有任何规则提到（覆盖缺口）")
    elif coverage["material"] and not coverage["with_numbers"]:
        print(
            f"注意：材料「{coverage['material']}」有 {coverage['mentioned']} 条规则提到，"
            "但**没有一条给具体切削参数**（覆盖不完整）"
        )
    print(f"零件条件：{context.describe()}")
    if not matches:
        print("（没有命中的规则；这是「规则库覆盖不到」，不是「没有工艺要求」）")
        return 0
    for hit in matches:
        print()
        print(render_match(hit))
    return 0


if __name__ == "__main__":  # pragma: no cover —— 入口
    raise SystemExit(main())
