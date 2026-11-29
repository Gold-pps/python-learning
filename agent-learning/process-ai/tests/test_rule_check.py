"""规则校验的分档行为：**核得动的核，核不动的明说不可核**。

这组测试的重点不是"能不能查出问题"，而是**不许装作查过**：
现有的 63 条规则里没有一条能被程序核对（都要几何或设置数据），
所以默认结果必须是"不可机检 N 条"，而不是"违背 0 条，一切正常"。
"""

from __future__ import annotations

from process_ai.craft_rules import (
    CraftRule,
    Evidence,
    PartContext,
    RuleBase,
    match_rule,
)
from process_ai.rule_check import audit, feed_range, render

PROGRAM_PER_REV = """%
O0001
G21 G99
G0 X52 Z2
G1 Z-30 F0.25
G1 X20 F0.60
M30
"""

PROGRAM_PER_MIN = PROGRAM_PER_REV.replace("G99", "G98")


def make_rule(rule_id: str, parameters: dict, *, features=(), tools=()) -> CraftRule:
    return CraftRule(
        rule_id=rule_id,
        statement="这是一条足够长的一句话结论",
        applies_to={
            "operations": ("车削",),
            "features": tuple(features),
            "tools": tuple(tools),
        },
        evidence=(
            Evidence(
                source="车削工艺/演示手册.pdf",
                locator="第 1 页",
                quote="（演示数据）这段摘录足够长，能通过长度下限",
            ),
        ),
        origin="demo",
        parameters=parameters,
    )


def matches_for(*rules: CraftRule, features: tuple[str, ...] = ()):
    context = PartContext(operation="车削", features=features)
    return [hit for rule in rules if (hit := match_rule(rule, context)) is not None]


def test_feed_range_understands_the_three_shapes():
    """规则里的进给限制有 list / 区间字符串 / ≤ 三种写法，都要能读成上下限。"""
    assert feed_range({"fn": [0.2, 0.4]}) == (0.2, 0.4)
    assert feed_range({"进给率": "0.2–0.4 mm/r"}) == (0.2, 0.4)
    assert feed_range({"f_mm": "≤0.3"}) == (None, 0.3)
    assert feed_range({"ap": [0.3, 0.5]}) is None, "不是进给类的键就不算可核"


def test_checkable_rule_is_really_checked():
    """合成一条"进给上限 0.4"的规则：程序里有 F0.60，必须报违背。"""
    rule = make_rule("CR-9001", {"fn": [0.2, 0.4]})

    result = audit(PROGRAM_PER_REV, matches_for(rule))

    assert result.checked == ["CR-9001"], "进给类规则是真核过的"
    assert result.violations and result.violations[0]["found"] == [0.6]
    assert "违背 1 条" in render(result)


def test_program_in_mm_per_min_is_not_compared():
    """G98 下 F 是 mm/min，与 mm/r 硬比会得出错误结论——宁可不核。"""
    rule = make_rule("CR-9001", {"fn": [0.2, 0.4]})

    result = audit(PROGRAM_PER_MIN, matches_for(rule))

    assert result.checked == []
    assert "G99" in result.unchecked[0]["needs"]


def test_geometry_rule_is_registered_as_unchecked_with_reason():
    rule = make_rule("CR-9002", {"ap": "≤2/3*RE"})

    result = audit(PROGRAM_PER_REV, matches_for(rule))

    assert result.checked == []
    assert result.violations == []
    assert result.unchecked[0]["needs"] == "需要零件/刀具几何"
    assert "无法由程序核对" in render(result)


def test_setup_rule_is_registered_with_its_own_reason():
    rule = make_rule("CR-9003", {"中心高度": "±0.1 mm"})

    result = audit(PROGRAM_PER_REV, matches_for(rule))

    assert result.unchecked[0]["needs"] == "需要机床或刀具设置"


def test_qualitative_rule_says_it_can_only_be_judged_by_people():
    rule = make_rule("CR-9004", {}, features=("切槽",))

    result = audit(PROGRAM_PER_REV, matches_for(rule, features=("切槽",)))

    assert result.unchecked[0]["needs"] == "定性描述，只能人工判断"


def test_pending_counts_rules_whose_condition_was_never_given():
    """`unchecked` 是"给了条件但判不了"，`pending` 是"连条件都没给"。

    两者混在一处，读者会以为"再补点数据就能核"——而 pending 那类只要在需求单里
    补一行刀具就能参与判断，成本完全不同。
    """
    rule = make_rule(
        "CR-0029", {"extra_stock_mm": [0.06, 0.14]}, features=("螺纹",), tools=("全齿形刀片",)
    )
    base = RuleBase((rule,))
    context = PartContext(features=("螺纹",), operation="车削")  # 故意不给刀具

    result = audit(PROGRAM_PER_REV, base.match(context), base=base, context=context)
    payload = result.to_dict()

    assert payload["unchecked"] == [], "它压根没命中，不该混进不可机检"
    assert payload["pending"]["counts"] == {"刀具": 1}
    assert payload["counts"]["pending"] == 1


def test_pending_is_empty_when_the_condition_was_given_but_not_matching():
    """给了刀具但对不上，那是"不适用"，不能记成"缺条件"。"""
    rule = make_rule("CR-0029", {"fn": [0.2, 0.3]}, features=("螺纹",), tools=("全齿形刀片",))
    base = RuleBase((rule,))
    context = PartContext(features=("螺纹",), operation="车削", tool="V型刀片")

    result = audit(PROGRAM_PER_REV, base.match(context), base=base, context=context)

    assert result.to_dict()["pending"]["counts"] == {}
