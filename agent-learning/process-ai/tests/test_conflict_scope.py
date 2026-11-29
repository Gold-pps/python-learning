"""冲突分组的口径：**先把"不可能打架"的组合排除掉**，剩下的才值得人看。

起因（2026-11-28）：库里 6 组的清单里出现「2205 车削参数 / 灰铸铁粗车参数 /
钛合金起步参数」被归成同一组——它们的材料根本不同，不会对同一个零件给出相反建议。
假冲突一多，真正要裁决的那几组就被淹了，`--check` 也就没人看了。
"""

from __future__ import annotations

import pytest
from process_ai.craft_rules import CraftRule, Evidence, RuleBase, shares_parameters


def make_rule(rule_id: str, *, materials=(), tools=(), features=(), parameters=None):
    return CraftRule(
        rule_id=rule_id,
        statement="这是一条足够长的一句话结论",
        applies_to={
            "materials": tuple(materials),
            "features": tuple(features),
            "tools": tuple(tools),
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
        parameters=parameters or {"切削速度": "100~200 m/min"},
    )


def groups_of(*rules: CraftRule) -> list[list[str]]:
    return [[r.rule_id for r in group] for group in RuleBase(rules).conflict_groups()]


def test_different_materials_are_not_a_conflict():
    """2205 与灰铸铁的切削速度各自成立，放一起不叫冲突。"""
    groups = groups_of(
        make_rule("CR-0094", materials=["2205双相不锈钢"]),
        make_rule("CR-0095", materials=["灰铸铁"]),
    )

    assert groups == []


def test_material_alias_still_counts_as_the_same_scene():
    """「HT250」与「灰铸铁」是同一材料，归一后该判为同场景（不能因为写法不同就漏掉）。

    参数值要给得不同，否则按"值相同不算冲突"的口径会被过滤掉，测的就不是场景判断了。
    """
    groups = groups_of(
        make_rule("CR-0095", materials=["灰铸铁"], parameters={"切削速度": "250~350"}),
        make_rule("CR-0096", materials=["HT250"], parameters={"切削速度": "350~500"}),
    )

    assert groups == [["CR-0095", "CR-0096"]]


def test_different_tools_are_not_a_conflict():
    """`CR-0028`/`CR-0082` 结论相反但刀片不同——加了刀具维之后就不该再报冲突。"""
    groups = groups_of(
        make_rule("CR-0028", tools=["全齿形刀片"]),
        make_rule("CR-0082", tools=["V型刀片"]),
    )

    assert groups == []


def test_same_boundary_value_is_not_a_conflict():
    """`悬伸 <1.5H` 与 `>1.5H` 共用同一个分界点，本来就不矛盾。"""
    left = make_rule("CR-0016", parameters={"悬伸比": "1.5"})
    right = make_rule("CR-0017", parameters={"悬伸比": "1.5"})

    assert not shares_parameters(left, right)


def test_different_values_on_the_same_key_still_conflict():
    """真需要人看一眼的：同一个参数给出不同取值。"""
    left = make_rule("CR-0002", parameters={"刀尖半径": "尽可能大"})
    right = make_rule("CR-0004", parameters={"刀尖半径": "较小"})

    assert shares_parameters(left, right)


def test_modifier_rules_with_separate_keys_do_not_conflict():
    """寿命修正与几何修正是**叠加关系**，共用键会被误判成"二选一"。"""
    life = make_rule("CR-0099", parameters={"刀具寿命修正": {"30min": 0.85}})
    geometry = make_rule("CR-0100", parameters={"几何与冷却修正": {"刀尖角<80°": 0.9}})

    assert not shares_parameters(life, geometry)


@pytest.mark.parametrize(
    ("left_kwargs", "right_kwargs"),
    [
        ({"materials": ["不锈钢"]}, {"materials": []}),  # 特指 vs 通配
        ({"features": ["切槽"]}, {}),  # 特征特指 vs 通配
    ],
)
def test_specific_vs_wildcard_is_still_flagged(left_kwargs, right_kwargs):
    """不能收得太紧：通配规则与特指规则确实会同时命中同一个零件，仍要提示。"""
    left = make_rule("CR-0001", parameters={"切深": "≤2/3*RE"}, **left_kwargs)
    right = make_rule("CR-0005", parameters={"切深": ">刀尖半径"}, **right_kwargs)

    assert shares_parameters(left, right)
