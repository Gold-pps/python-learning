"""切削速度的可核性：只认 `G96`（恒线速），且只判"是否离谱"。

为什么现在才做：切速区间按粗/精分档，没有 `stage` 维度时会拿精车区间去卡粗车程序，
必然误报。2026-11-28 加了 `stage` 之后，这一维才能核。
"""

from __future__ import annotations

import pytest
from process_ai.craft_rules import CraftRule, Evidence, PartContext, RuleBase
from process_ai.rule_check import audit, css_speeds, speed_range


def make_rule(rule_id: str, speed: str, feed: str | None = None, stage=()) -> CraftRule:
    parameters = {"切削速度": speed}
    if feed:
        parameters["进给率"] = feed
    return CraftRule(
        rule_id=rule_id,
        statement="这是一条足够长的一句话结论",
        applies_to={
            "materials": (),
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
        parameters=parameters,
    )


def run(program: str, *rules: CraftRule) -> dict:
    base = RuleBase(rules)
    context = PartContext(operation="车削")
    return audit(program, base.match(context), base=base, context=context).to_dict()


def program(speed: float | None, *, mode: str = "G96", unit: str = "G21") -> str:
    head = f"{unit} G99\n"
    spin = f"{mode} S{speed:g}\n" if speed is not None else ""
    return head + spin + "G1 Z-30 F0.3\nM30\n"


def test_speed_range_ignores_grade_numbers():
    """`Si3N4` 的 3/4 与 `Al2O3` 的 2/3 不是切削速度。

    实测教训：不排除这些数字时，区间会从 250~750 变成 **2~800**，
    什么值都"在区间内"——校验形同虚设。
    """
    parameters = {"切削速度": "硬质合金 250~350；Si3N4 600~800；Al2O3 550~750 m/min"}

    assert speed_range(parameters) == (250.0, 800.0)


def test_css_speeds_only_reads_constant_surface_speed():
    values, reason = css_speeds(program(300))
    assert values == [300.0] and reason == ""

    values, reason = css_speeds(program(800, mode="G97"))
    assert values == [] and "G96" in reason, "G97 的 S 是转速，不能当切削速度"


def test_g20_program_is_not_comparable():
    """英寸程序里 G96 的 S 是 ft/min，与 m/min 直接比会得出错结论。"""
    values, reason = css_speeds(program(300, unit="G20"))

    assert values == []
    assert "G20" in reason


def test_both_feed_and_speed_are_compared_when_available():
    payload = run(program(300), make_rule("CR-9001", "250~350", feed="0.2~0.6"))

    assert payload["checked_detail"][0]["compared"] == ["进给率", "切削速度"]


def test_speed_outside_every_rule_is_a_violation():
    payload = run(program(1500), make_rule("CR-9001", "250~350"))

    violation = payload["violations"][0]
    assert violation["param"] == "切削速度"
    assert violation["found"] == [1500.0]


def test_speed_inside_any_matched_rule_is_accepted():
    """并集口径：陶瓷刀片能接受 700~1000，那 900 就不该报——我们不知道现场用的是什么刀片。"""
    payload = run(
        program(900),
        make_rule("CR-9001", "250~800"),  # 硬质合金
        make_rule("CR-9002", "700~1000"),  # 陶瓷
    )

    assert payload["violations"] == []


def test_metric_program_but_g98_feed_is_not_compared():
    """G98（mm/min）下 F 不是每转进给，但仍可比切速（如果写了 G96）。"""
    text = "G21 G98\nG96 S300\nG1 Z-30 F30\nM30\n"

    payload = run(text, make_rule("CR-9001", "250~350", feed="0.2~0.6"))

    detail = payload["checked_detail"][0]
    assert detail["compared"] == ["切削速度"]
    assert "进给率" in detail["not_compared"]


def test_inch_program_compares_neither_feed_nor_speed():
    payload = run(program(300, unit="G20"), make_rule("CR-9001", "250~350", feed="0.2~0.6"))

    assert payload["counts"]["checked"] == 0
    assert payload["counts"]["violations"] == 0
    assert "G20" in payload["unchecked"][0]["needs"]


@pytest.mark.parametrize("speed", [250, 350])
def test_boundaries_are_inclusive(speed):
    """区间端点算通过——工艺给的本来就是"250~350"。"""
    payload = run(program(speed), make_rule("CR-9001", "250~350"))

    assert payload["violations"] == []
