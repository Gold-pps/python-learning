"""规则校验：把"程序有没有违背规则"这件事，**按能不能真核**分档。

为什么要分档，而不是写一个"全自动规则校验器"：

规则库里绝大多数规则**没法从一段 NC 程序判定**。例如
「选尽可能大的刀尖半径 RE」需要知道换了哪片刀，「中心高度 ±0.1 mm」是机床设置，
「台阶轴先车大直径后车小直径」需要工序顺序与零件几何。硬写一个"检查器"只会产出
一堆"看起来查过了"的绿灯——那比不查更危险（本项目的老毛病：可核的部分做到极致，
不可核的部分**明说是不可核**）。

所以这里只做两件事：

1. **真能核的**：规则的 `parameters` 里出现**进给量**（`fn` / `进给率` / `f`）且能解析出数值范围，
   而程序用 G99（mm/r）——这时可以拿 `F` 字实际值去比。目前库里**没有**这样的规则，
   但机制在，将来补上就能立刻生效（有测试用一个合成规则证明它真会报）；
2. **不能核的**：按"缺什么"分类登记（零件几何 / 机床刀具设置 / 定性描述），
   输出到 `rule_audit.json`，让人知道"这几条得自己看"，而不是以为系统查过了。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .craft_rules import CraftRule, Match, pending_summary

FEED_KEYS = {"fn", "进给率", "f"}
"""能直接从 G 代码 `F` 字读到的那一类参数键（归一化后比较，见 `_param_key`）。"""

SPEED_KEYS = {"vc", "切削速度"}
"""能直接从 `G96 S…` 读到的那一类参数键。

`G96` 是恒线速（m/min），`G97` 是恒转速（r/min）——**只有 G96 的 S 能拿去比 vc**。
"""

_NUMBER = re.compile(r"-?\d+(?:\.\d+)?")
_FEED_WORD = re.compile(r"[Ff]\s*(-?\d+(?:\.\d+)?)")
_UNIT_PER_REV = re.compile(r"\bG99\b", re.IGNORECASE)
_UNIT_INCH = re.compile(r"\bG20\b", re.IGNORECASE)
_SPINDLE_WORD = re.compile(r"[Ss]\s*(-?\d+(?:\.\d+)?)")
_G96 = re.compile(r"\bG96\b", re.IGNORECASE)
_G97 = re.compile(r"\bG97\b", re.IGNORECASE)

GEOMETRY_KEYS = {"ap", "re", "刀尖半径", "切削深度", "轴向切削深度", "径向切削深度", "悬伸"}
"""需要零件几何/刀具几何才能判的参数。"""

SETUP_KEYS = {"中心高度", "冷却液压力", "刀柄", "槽形", "刀片", "前角", "编程方式"}
"""需要机床设置或刀具选型才能判的参数。"""


def _param_key(name: str) -> str:
    head = re.split(r"[_（(]", str(name))[0]
    return "".join(head.split()).casefold()


_PAREN = re.compile(r"[（(][^)）]*[)）]")


def _numbers(value) -> list[float]:
    """从参数值里取数值。**括号里的说明文字不参与解析**。

    实测（2026-11-29）：`进给率 = "0.2~0.5 mm/rev（45钢粗车整表区间）"` 被解析成
    `0.2~45`——`45钢` 的 45 成了上限，于是 F0.8 落在"区间内"，校验形同虚设。
    同类问题还有 `0.08~0.6 mm/rev（Ti-6Al-4V 起步表包络）` 里的 6 和 4。

    括号里是给人读的说明，不是值的一部分；要稳定的区间，就只写"数字~数字 单位"。
    """
    if isinstance(value, (int, float)):
        return [float(value)]
    if isinstance(value, (list, tuple)):
        out: list[float] = []
        for item in value:
            out.extend(_numbers(item))
        return out
    cleaned = _PAREN.sub(" ", str(value))
    return [float(token) for token in _NUMBER.findall(cleaned)]


def feed_range(parameters: dict) -> tuple[float | None, float | None] | None:
    """从规则的 `parameters` 里取出进给量上下限。取不到就返回 `None`（=不可核）。"""
    for key, value in parameters.items():
        if _param_key(key) not in FEED_KEYS:
            continue
        numbers = _numbers(value)
        if not numbers:
            continue
        if len(numbers) >= 2:
            return min(numbers), max(numbers)
        text = str(value)
        if "≤" in text or "不大于" in text or "不超过" in text:
            return None, numbers[0]
        if "≥" in text or "不小于" in text:
            return numbers[0], None
        return numbers[0], numbers[0]
    return None


_CLEAN_NUMBER = re.compile(r"(?<![A-Za-z0-9.])(\d+(?:\.\d+)?)(?![A-Za-z0-9])")
"""只取"真正的数值"：`Si3N4`、`Al2O3`、`K10-K20` 里的数字不算。

实测教训（2026-11-28）：直接用 `_numbers` 取 CR-0095 的切削速度，
`Si3N4` 的 3/4 与 `Al2O3` 的 2/3 被当成取值，区间从 250~750 变成 **2~800**，
等于什么值都"在区间内"——校验形同虚设。
"""


def speed_range(parameters: dict) -> tuple[float | None, float | None] | None:
    """从规则的 `parameters` 里取出切削速度区间。取不到返回 `None`（=不可核）。

    **取的是整条规则的包络**：一条规则里常按刀具材料写了多个区间
    （硬质合金 250~350、Si3N4 600~800），这里取最小到最大。
    只判"是否离谱"，不判"这一档对不对"——后者需要知道用的是什么刀片。
    """
    for key, value in parameters.items():
        if _param_key(key) not in SPEED_KEYS:
            continue
        numbers = [float(token) for token in _CLEAN_NUMBER.findall(str(value))]
        if len(numbers) >= 2:
            return min(numbers), max(numbers)
    return None


def css_speeds(program: str) -> tuple[list[float], str]:
    """从程序里取**恒线速**下的 S 值，及一句"为什么没取到"。

    只认 `G96` 段落的 S：`G97` 下的 S 是转速（r/min），与 vc（m/min）不是一回事。
    返回 `(values, reason)`，`reason` 为空表示取到了。
    """
    text = program or ""
    if _UNIT_INCH.search(text):
        return [], "程序声明 G20（英寸），G96 的 S 单位是 ft/min，与 m/min 不可直接比"
    values: list[float] = []
    mode = "rpm"  # 未声明时按恒转速（G97 是默认行为）
    for line in text.splitlines():
        if _G96.search(line):
            mode = "css"
        elif _G97.search(line):
            mode = "rpm"
        if mode != "css":
            continue
        for raw in _SPINDLE_WORD.findall(line):
            values.append(float(raw))
    if not values:
        return [], "程序不是恒线速（G96），无法比对切削速度"
    return values, ""


def _needs(rule: CraftRule) -> str:
    """这条路"缺什么"才判不了——分类是为了让读者知道该去补哪类数据。"""
    keys = {_param_key(key) for key in rule.parameters}
    if keys & GEOMETRY_KEYS:
        return "需要零件/刀具几何"
    if keys & SETUP_KEYS:
        return "需要机床或刀具设置"
    return "定性描述，只能人工判断"


@dataclass(frozen=True)
class RuleAudit:
    """一份任务的规则可核性台账。"""

    checked: list[str] = field(default_factory=list)
    """真拿程序核过的规则编号（目前会是空的）。"""

    violations: list[dict] = field(default_factory=list)
    checked_detail: list[dict] = field(default_factory=list)
    """核过的规则里，**到底核了哪一项**。

    一条规则常同时写了切速、切深、进给；程序里只有 `F` 字能对上进给，
    所以"核过"实际是"核了进给这一项"。不写清这一点，读者会以为整条都被核过了。
    """
    unchecked: list[dict] = field(default_factory=list)
    pending: dict = field(default_factory=dict)
    """因需求单没给条件而未参与判断的规则（按维度计数 + 样例）。

    `unchecked` 说的是"给了条件、但程序里判不了"；`pending` 说的是"连条件都没给"。
    两者混在一起会让人以为"补数据就能核"，实际前者要几何、后者只要填一下需求单。
    """
    boundary: str = "只有进给量能被程序核对；其余规则需要几何/设置数据，见 unchecked"

    def to_dict(self) -> dict:
        return {
            "checked": list(self.checked),
            "checked_detail": list(self.checked_detail),
            "violations": list(self.violations),
            "unchecked": list(self.unchecked),
            "pending": dict(self.pending),
            "counts": {
                "checked": len(self.checked),
                "violations": len(self.violations),
                "unchecked": len(self.unchecked),
                "pending": sum((self.pending or {}).get("counts", {}).values()),
            },
            "boundary": self.boundary,
        }


def _compare(
    values: list[float],
    pairs: list[tuple],
    *,
    param: str,
    enabled: bool,
    hint: str,
) -> list[dict]:
    """把一批实测值与该组规则的区间做**并集**比较，返回违背条目（可能为空）。"""
    if not enabled or not pairs or not values:
        return []
    lows = [low for _rule, low, _high in pairs if low is not None]
    highs = [high for _rule, _low, high in pairs if high is not None]
    span_low = min(lows) if lows else None
    span_high = max(highs) if highs else None
    bad = [
        value
        for value in values
        if (span_low is not None and value < span_low)
        or (span_high is not None and value > span_high)
    ]
    if not bad:
        return []
    union_low = max(lows) if lows else None
    union_high = min(highs) if highs else None
    return [
        {
            "param": param,
            "rule_ids": [rule.rule_id for rule, _l, _h in pairs],
            "limit": {"low": span_low, "high": span_high},
            "found": sorted(set(bad)),
            "note": (
                f"{hint}；逐条区间见 checked_detail，"
                f"所有规则都接受的范围是 {union_low}~{union_high}"
            ),
        }
    ]


def audit(
    program: str,
    matches: list[Match],
    *,
    base=None,
    context=None,
) -> RuleAudit:
    """拿程序核对**可核的**规则，其余登记为不可核。

    `base` / `context` 给了才统计 `pending`（"条件没给、压根没参与判断"的规则）。
    不给就留空——旧调用方只传 (program, matches) 仍然能用。
    """
    per_rev = bool(_UNIT_PER_REV.search(program or ""))
    inch = bool(_UNIT_INCH.search(program or ""))
    feeds = [float(value) for value in _FEED_WORD.findall(program or "")]
    speeds, speed_skip = css_speeds(program or "")

    checked: list[str] = []
    checked_detail: list[dict] = []
    violations: list[dict] = []
    unchecked: list[dict] = []
    feed_pairs: list[tuple] = []  # (rule, low, high)
    speed_pairs: list[tuple] = []

    for hit in matches:
        rule = hit.rule
        limits = feed_range(rule.parameters)
        s_limits = speed_range(rule.parameters)

        compared: list[str] = []
        blockers: list[str] = []
        if limits is not None:
            if not per_rev:
                # G98（mm/min）下 F 与 mm/r 不是一回事，硬比会得出错误结论
                blockers.append("程序不是每转进给（G99），无法比对 F")
            elif inch:
                # G20 下 F 是英寸/转，对着 mm/rev 的区间比会得出"0.01 太小"这种假结论
                blockers.append("程序声明 G20（英寸），F 为英寸/转，与 mm/rev 不可直接比")
            else:
                feed_pairs.append((rule, *limits))
                compared.append("进给率")
        if s_limits is not None:
            if speeds:
                speed_pairs.append((rule, *s_limits))
                compared.append("切削速度")
            else:
                blockers.append(speed_skip)

        if not compared:
            needs = blockers[0] if blockers else _needs(rule)
            unchecked.append(
                {"rule_id": rule.rule_id, "statement": rule.statement, "needs": needs}
            )
            continue

        compared_keys = {"进给率"} if "进给率" in compared else set()
        if "切削速度" in compared:
            compared_keys.add("切削速度")
        checked.append(rule.rule_id)
        checked_detail.append(
            {
                "rule_id": rule.rule_id,
                "compared": compared,
                "not_compared": [
                    str(key)
                    for key in rule.parameters
                    if _param_key(key) not in (FEED_KEYS | SPEED_KEYS)
                    or (
                        _param_key(key) in FEED_KEYS
                        and "进给率" not in compared_keys
                    )
                    or (
                        _param_key(key) in SPEED_KEYS
                        and "切削速度" not in compared_keys
                    )
                ],
            }
        )

    # ---- 比对：**取并集**，只有所有可核规则都装不下才算违背 ----
    #
    # 为什么不是逐条比：同一材料的粗车/精车是两条规则（0.15~0.6 与 0.05~0.2），
    # 而程序里看不出这一刀是粗还是精。逐条比会把正常粗车进给 F0.3 判成"违背精车规则"，
    # 实测（2026-11-28）确实误报了。取并集后只有"谁都不接受"的值才算问题。
    violations.extend(
        _compare(
            feeds,
            feed_pairs,
            param="进给率",
            enabled=per_rev,
            hint="进给值不在任何一条可核规则的区间内",
        )
    )
    violations.extend(
        _compare(
            speeds,
            speed_pairs,
            param="切削速度",
            enabled=bool(speeds),
            hint="切削速度不在任何一条可核规则的区间内（程序用 G96 恒线速）",
        )
    )

    pending: dict = {}
    if base is not None and context is not None:
        pending = pending_summary(
            base.rules, context, matched_ids={hit.rule.rule_id for hit in matches}
        )
    return RuleAudit(
        checked=checked,
        checked_detail=checked_detail,
        violations=violations,
        unchecked=unchecked,
        pending=pending,
    )


def render(result: RuleAudit) -> str:
    """一句话交代"核了几条、违了几条、剩下几条靠人"。"""
    counts = result.to_dict()["counts"]
    if counts["checked"] == 0:
        head = f"规则校验：{counts['unchecked']} 条全部**无法由程序核对**（需要几何/设置数据）"
    else:
        head = (
            f"规则校验：核对 {counts['checked']} 条，违背 {counts['violations']} 条，"
            f"另 {counts['unchecked']} 条无法机检"
        )
    return head
