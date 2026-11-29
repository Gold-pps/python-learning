"""材料名的受控词表：牌号要能对上规则里的类别名。

不加这层时，规则写「灰铸铁」、需求单写 `HT250`，包含式匹配对不上——
规则明明有，却一条都查不到。这比“规则不覆盖”更难发现，因为界面上只是“没命中”。
"""

from __future__ import annotations

import pytest
from process_ai.craft_rules import (
    CraftRule,
    Evidence,
    PartContext,
    RuleBase,
    canonical_material,
)


def make_rule(material: str, rule_id: str = "CR-9001") -> CraftRule:
    return CraftRule(
        rule_id=rule_id,
        statement="这是一条足够长的一句话结论",
        applies_to={
            "materials": (material,),
            "features": (),
            "tools": (),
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
    )


@pytest.mark.parametrize(
    ("grade", "category"),
    [
        ("HT250", "灰铸铁"),
        ("QT500", "球墨铸铁"),
        ("TC4", "钛合金"),
        ("Ti-6Al-4V", "钛合金"),
        ("316L", "奥氏体不锈钢"),
        ("2205", "2205双相不锈钢"),
        # 铝合金牌号：师兄给的工艺卡里材料就写「2024」
        ("2024", "铝合金"),
        ("6061", "铝合金"),
        ("7075", "铝合金"),
    ],
)
def test_grade_names_map_to_the_category_used_by_rules(grade, category):
    assert canonical_material(grade) == canonical_material(category)


def test_a_part_written_with_a_grade_matches_the_category_rule():
    """`HT250` 的零件要能命中「灰铸铁」那条规则，且算精确命中（排序靠前）。"""
    base = RuleBase((make_rule("灰铸铁"), make_rule("球墨铸铁", "CR-9002"),))

    hits = base.match(PartContext(material="HT250", operation="车削"))

    assert [hit.rule.rule_id for hit in hits] == ["CR-9001"]
    assert hits[0].specificity >= 3, "牌号归一后应算材料精确命中"


def test_two_duplex_grades_are_not_merged():
    """2205 与 2507 都是双相钢，但参数不同，不能互相命中——宁可查不到，不要给错数。"""
    base = RuleBase((make_rule("2205双相不锈钢"),))

    assert base.match(PartContext(material="2507", operation="车削")) == []


def test_unknown_material_still_works_by_containment():
    """没进词表的写法不能因此失效：包含式匹配还在（「不锈钢」仍是「奥氏体不锈钢」的子串）。"""
    base = RuleBase((make_rule("奥氏体不锈钢"),))

    hits = base.match(PartContext(material="不锈钢", operation="车削"))

    assert [hit.rule.rule_id for hit in hits] == ["CR-9001"]
