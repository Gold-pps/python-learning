"""进给比对的口径：**并集判定**，不是逐条判。

背景（2026-11-28 实测）：同一材料的粗车与精车是两条规则（0.15~0.6 / 0.05~0.2），
而 NC 程序里看不出这一刀是粗车还是精车。逐条比对会把正常粗车进给 F0.3
判成"违背精车规则"，是**误报**——比不判更糟，因为工艺员会因此不信这套检查。

改成：把所有可核规则的区间取并集，只有"谁都不接受"的值才算违背。
"""

from __future__ import annotations

import pytest
from process_ai.craft_rules import CraftRule, Evidence, PartContext, RuleBase
from process_ai.rule_check import audit, feed_range


def make_rule(rule_id: str, feed: str) -> CraftRule:
    return CraftRule(
        rule_id=rule_id,
        statement="这是一条足够长的一句话结论",
        applies_to={
            "materials": ("灰铸铁",),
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
        parameters={"进给率": feed, "切深": "2~4 mm"},
    )


def program(feed: str) -> str:
    return f"G21 G99\nG0 X120 Z2\nG1 Z-30 F{feed}\nM30\n"


def run(feed: str):
    base = RuleBase((make_rule("CR-9001", "0.15~0.6"), make_rule("CR-9002", "0.05~0.2")))
    ctx = PartContext(material="灰铸铁", operation="车削")
    return audit(program(feed), base.match(ctx), base=base, context=ctx).to_dict()


def test_feed_range_reads_the_interval():
    assert feed_range({"进给率": "0.15~0.6 mm/rev"}) == (0.15, 0.6)


def test_parenthetical_text_does_not_widen_the_range():
    """括号里是给人读的说明，不参与解析（2026-11-29 实测的坑）。

    `0.2~0.5 mm/rev（45钢粗车整表区间）` 曾被解析成 **0.2~45**——`45钢` 的 45 成了上限，
    于是 F0.8 落在"区间内"，校验等于没做。同类还有 `（Ti-6Al-4V 起步表包络）` 里的 6 和 4。
    """
    assert feed_range({"进给率": "0.2~0.5 mm/rev（45钢粗车整表区间）"}) == (0.2, 0.5)
    assert feed_range({"进给率": "0.08~0.6 mm/rev（Ti-6Al-4V 起步表包络）"}) == (0.08, 0.6)


def test_violation_is_still_caught_when_the_value_has_parentheses():
    rule = make_rule("CR-9001", "0.2~0.5 mm/rev（45钢粗车整表区间）")
    base = RuleBase((rule,))
    ctx = PartContext(material="灰铸铁", operation="车削")

    payload = audit(program("0.8"), base.match(ctx), base=base, context=ctx).to_dict()

    assert payload["counts"]["violations"] == 1, "区间取对了，越界才抓得住"
    assert payload["violations"][0]["limit"] == {"low": 0.2, "high": 0.5}


@pytest.mark.parametrize("feed", ["0.1", "0.3"])
def test_feeds_inside_either_rule_are_not_violations(feed):
    """0.1 落在精车区间、0.3 落在粗车区间——都不该报。逐条判会把 0.3 误报。"""
    payload = run(feed)

    assert payload["counts"]["checked"] == 2
    assert payload["counts"]["violations"] == 0


@pytest.mark.parametrize("feed", ["0.9", "0.02"])
def test_feed_outside_every_rule_is_a_violation(feed):
    payload = run(feed)

    assert payload["counts"]["violations"] == 1
    violation = payload["violations"][0]
    assert violation["found"] == [float(feed)]
    assert set(violation["rule_ids"]) == {"CR-9001", "CR-9002"}


def test_checked_detail_says_what_was_actually_compared():
    """“核过”只代表进给这一项，切深/切速没核——不写清会被当成整条核过了。"""
    payload = run("0.3")

    detail = payload["checked_detail"][0]
    assert detail["compared"] == ["进给率"]
    assert "切深" in detail["not_compared"]


def test_g98_program_is_not_compared_at_all():
    """G98 是 mm/min，与 mm/rev 不是一回事，硬比会错——登记为不可核。"""
    base = RuleBase((make_rule("CR-9001", "0.15~0.6"),))
    ctx = PartContext(material="灰铸铁", operation="车削")

    payload = audit("G21 G98\nG0 X120 Z2\nG1 Z-30 F30\nM30\n", base.match(ctx)).to_dict()

    assert payload["counts"]["checked"] == 0
    assert "G99" in payload["unchecked"][0]["needs"]
