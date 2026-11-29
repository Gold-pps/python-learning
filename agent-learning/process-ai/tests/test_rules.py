"""8 条规则 × 样例：**一坏样例只错一处**。

为什么坚持"恰好等于"而不是"包含"：多条规则互相掩盖时，`in` 一定绿，
而真正的规则早就坏了（第 14 周"变异测试 4 处里 1 处两条入口都漏"就是这个形状）。
所以断言写成集合相等，多报一条也算失败——**误报和漏报都要付代价**。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from process_ai import RULES, check_program

SAMPLES = Path(__file__).resolve().parents[1] / "samples"

# 样例文件名 → 它唯一应当命中的规则
BAD_SAMPLES: dict[str, str] = {
    "bad_01_unknown_code.nc": "E001_UNKNOWN_CODE",
    "bad_02_arc_ij_and_r.nc": "E002_ARC_PARAM",
    "bad_03_arc_missing_param.nc": "E002_ARC_PARAM",
    "bad_04_arc_zero_radius.nc": "E002_ARC_PARAM",
    "bad_05_modal_missing.nc": "E003_MODAL_MISSING",
    "bad_06_travel.nc": "E004_TRAVEL_LIMIT",
    "bad_07_tool_comp.nc": "E005_TOOL_COMP",
    "bad_08_no_end.nc": "E006_NO_END",
    "bad_09_feed_zero.nc": "E007_FEED_INVALID",
    "bad_10_unsafe_z.nc": "W001_UNSAFE_Z",
    "bad_20_unit_missing.nc": "E008_UNIT_UNDECLARED",
    "bad_21_unit_conflict.nc": "E008_UNIT_UNDECLARED",
}

GOOD_SAMPLES = ("good_01_outer_turn.nc", "good_02_g71_cycle.nc")


def load(name: str) -> str:
    return (SAMPLES / name).read_text(encoding="utf-8")


@pytest.mark.parametrize(("name", "expected"), sorted(BAD_SAMPLES.items()))
def test_bad_sample_hits_exactly_its_own_rule(name, expected):
    report = check_program(load(name))

    found = {issue.rule_id for issue in report.issues}
    assert found == {expected}, f"{name} 期望只命中 {expected}，实际 {sorted(found)}"


@pytest.mark.parametrize("name", GOOD_SAMPLES)
def test_good_sample_has_zero_false_positives(name):
    """正确程序必须一条问题都没有——包括 warning。

    "0 误报"是阶段 1 的验收判据之一；有 warning 就说明阈值或白名单需要调，
    而不是"反正不阻断"就放着。
    """
    report = check_program(load(name))

    assert report.issues == (), [issue.to_dict() for issue in report.issues]
    assert report.ok is True
    assert report.counts == {"error": 0, "warning": 0}


def test_demo_sample_reports_three_kinds_of_errors():
    """现场演示用的那一段：一次报出 3 类错误，且各一条。"""
    report = check_program(load("demo_three_errors.nc"))

    assert {issue.rule_id for issue in report.issues} == {
        "E001_UNKNOWN_CODE",
        "E002_ARC_PARAM",
        "E006_NO_END",
    }
    assert report.counts == {"error": 3, "warning": 0}
    assert report.ok is False


def test_every_rule_is_exercised_by_a_sample():
    """8 条规则都要有反例样例——"写了规则但没人验证过"等于没有。"""
    covered = set(BAD_SAMPLES.values())

    assert covered == set(RULES), f"没有反例样例的规则：{sorted(set(RULES) - covered)}"


def test_each_issue_carries_line_rule_basis_and_severity():
    """每条问题都要能回答四个问题：**哪一行 / 哪条规则 / 依据是什么 / 要不要拦**。"""
    report = check_program(load("bad_06_travel.nc"))
    issue = report.issues[0]

    assert issue.line_no == 9, "超程发生在第 9 行（G0 X300 Z100，第 1 行是 %）"
    assert issue.rule_id == "E004_TRAVEL_LIMIT"
    assert issue.severity == "error"
    assert issue.basis and issue.hint
    assert issue.basis_kind in {"standard", "manual", "inference"}
    assert "X300" in issue.message
