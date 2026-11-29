"""加工阶段维度：同一材料的粗车与精车参数必须能分开。

起因（2026-11-28）：铸铁的粗车 250~350 与精车 350~500 是两条规则，`operations` 都写「车削」，
于是同一次查询两条都给，`--check` 也把它们报成"冲突"。加 `stage` 之后才分得开。
"""

from __future__ import annotations

from process_ai.craft_rules import (
    CraftRule,
    Evidence,
    PartContext,
    RuleBase,
    missing_dimensions,
    pending_summary,
)


def make_rule(rule_id: str, *, stage=(), speed="250~350") -> CraftRule:
    return CraftRule(
        rule_id=rule_id,
        statement="这是一条足够长的一句话结论",
        applies_to={
            "materials": ("灰铸铁",),
            "features": (),
            "tools": (),
            "stage": tuple(stage),
            "machines": (),
            "operations": ("车削",),
        },
        evidence=(
            Evidence(
                source="车削工艺/演示手册.pdf",
                locator="第 1 页",
                quote="（演示数据）这段摘录足够长，能通过长度下限",
            ),
        ),
        origin="manual",
        parameters={"切削速度": speed},
    )


def base() -> RuleBase:
    return RuleBase((make_rule("CR-0095", stage=["粗车"]), make_rule("CR-0096", stage=["精车"], speed="350~500")))


def ids(context: PartContext) -> list[str]:
    return [hit.rule.rule_id for hit in base().match(context)]


def test_stage_separates_rough_and_finish():
    assert ids(PartContext(material="灰铸铁", operation="车削", stage="粗车")) == ["CR-0095"]
    assert ids(PartContext(material="灰铸铁", operation="车削", stage="精车")) == ["CR-0096"]


def test_without_stage_neither_matches_and_both_are_pending():
    """没给阶段：两条都不命中（不猜），但要能说清"为什么没有"。"""
    context = PartContext(material="灰铸铁", operation="车削")

    assert ids(context) == []
    pending = pending_summary(base().rules, context, matched_ids=set())
    assert pending["counts"] == {"阶段": 2}
    assert missing_dimensions(base().rules[0], context) == ("阶段",)


def test_stage_wide_rule_still_matches_any_stage():
    """留空 = 不限阶段：不加阶段的老规则不能因为新维度而失效。"""
    generic = RuleBase((make_rule("CR-0001"),))

    assert [hit.rule.rule_id for hit in generic.match(
        PartContext(material="灰铸铁", operation="车削", stage="精车")
    )] == ["CR-0001"]


def test_rough_and_finish_are_not_reported_as_a_conflict():
    """加了阶段之后，`--check` 不该再把这组报成"同场景同参数"。"""
    assert base().conflict_groups() == []


def test_stage_carries_weight():
    """限定了阶段的规则比只限工序的更贴题（与特征同权重 2）。"""
    scoped = make_rule("CR-0096", stage=["精车"], speed="350~500")
    context = PartContext(material="灰铸铁", operation="车削", stage="精车")

    matched = RuleBase((make_rule("CR-0001"), scoped)).match(context)

    assert next(hit.rule.rule_id for hit in matched) == "CR-0096"
