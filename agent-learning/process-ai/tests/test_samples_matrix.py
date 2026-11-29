"""样例集与规则的对应关系：**每个错误规则至少两个样例，正常程序一个都不许误报**。

为什么把这条关系写成测试：样例集是检查器唯一的外部证据。它一旦和规则脱节
（比如加了 E008 却没人补样例、或改规则后某个 bad 样例开始"通过"），
表面上测试还是全绿，实际已经没人验证过那条规则。

判据来自一次真实发现（2026-11-10）：新加的「车端面过中心」正常程序写 `X-1`，
被判成 E004 越界——`TravelLimits.x_min` 默认 0。这是样例先发现的，不是规则。
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path

import pytest
from process_ai.nc_check import check_program

SAMPLES = Path(__file__).resolve().parents[1] / "samples"
ERROR_RULES = (
    "E001_UNKNOWN_CODE",
    "E002_ARC_PARAM",
    "E003_MODAL_MISSING",
    "E004_TRAVEL_LIMIT",
    "E005_TOOL_COMP",
    "E006_NO_END",
    "E007_FEED_INVALID",
)


def _reports() -> dict[str, tuple[bool, set[str]]]:
    out: dict[str, tuple[bool, set[str]]] = {}
    for path in sorted(SAMPLES.glob("*.nc")):
        report = check_program(path.read_text(encoding="utf-8"))
        out[path.name] = (report.ok, {issue.rule_id for issue in report.issues})
    return out


def test_every_error_rule_has_at_least_two_samples():
    counts = Counter(
        rule_id for _ok, rules in _reports().values() for rule_id in rules
    )
    missing = [rule for rule in ERROR_RULES if counts[rule] < 2]

    assert not missing, f"这些规则只有不到两个样例：{missing}（现有 {dict(counts)}）"


def test_good_samples_all_pass():
    reports = _reports()
    failed = {
        name: sorted(rules)
        for name, (ok, rules) in reports.items()
        if name.startswith("good_") and not ok
    }

    assert not failed, f"正常程序被误报：{failed}"


def test_bad_samples_all_fail():
    reports = _reports()
    passed = [name for name, (ok, _r) in reports.items() if name.startswith("bad_") and ok]

    # 例外只有 W001（warning，报告仍判通过）对应的两条样例，必须逐条列出：
    # 一律放宽成"允许通过"会让"某个 bad 样例突然通过了"从眼皮底下溜走。
    assert passed == ["bad_10_unsafe_z.nc", "bad_19_unsafe_z_end.nc"], (
        f"应当只有 W001 的两条例外，实际：{passed}"
    )


@pytest.mark.parametrize("name", ["good_01_outer_turn.nc", "demo_three_errors.nc"])
def test_reports_keep_line_numbers(name):
    """报错要能定位到行：只给规则号、不给行号的检查器在车间里没法用。"""
    report = check_program((SAMPLES / name).read_text(encoding="utf-8"))

    for issue in report.issues:
        assert issue.line_no >= 1
        assert issue.message
