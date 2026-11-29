"""模态语义单测——本阶段真正要学的东西。

三个断言各自钉一个概念：
1. **模态延续**：`X40` 不带 G 代码，沿用上一段的运动方式；
2. **同组覆盖 / 跨组叠加**：`G21 G40 G99` 合法，`G0 G1` 是矛盾；
3. **增量累加**：`G91` 之后坐标相对上一段终点，位置是状态而不只是本段的数字。
"""

from __future__ import annotations

import pytest
from process_ai import TravelLimits, check_program

HEAD = "G21 G40 G99\nT0101\nG54\nG97 S800 M03\n"


def ids(text: str) -> set[str]:
    return {issue.rule_id for issue in check_program(text).issues}


def test_modal_motion_persists_across_blocks():
    """上一段是 G0，下一段只写坐标就还是 G0——不会变成"未定义模态"。"""
    text = HEAD + "G0 X50 Z2\nX40\nG0 X100 Z100\nM30\n"

    assert "E003_MODAL_MISSING" not in ids(text)
    assert check_program(text).stats["position"] == {"x": 100.0, "z": 100.0}


def test_same_group_in_one_block_is_a_conflict():
    """`G0 G1` 同属运动组：后写的覆盖先写的，结果取决于实现，必须报。"""
    report = check_program(HEAD + "G0 G1 X50 Z2\nM30\n")

    conflicts = [
        issue for issue in report.issues if issue.rule_id == "E003_MODAL_MISSING"
    ]
    assert conflicts, "同组冲突要报出来"
    assert any("同组" in issue.message for issue in conflicts)


def test_different_groups_may_share_a_block():
    """跨组叠加是正常写法：单位 + 刀补 + 进给方式分属三组。"""
    assert ids(HEAD + "G0 X50 Z2\nG1 Z-5 F0.2\nG0 X100 Z100\nM30\n") == set()


def test_duplicate_word_in_one_block_is_reported():
    """同一程序段里同一个字出现两次（X10 X20）—— ISO 6983-1 不允许。"""
    report = check_program(HEAD + "G0 X50 Z2\nG1 X40 X30 F0.2\nG0 X100 Z100\nM30\n")

    messages = [issue.message for issue in report.issues]
    assert any("重复字" in message for message in messages), messages


def test_incremental_mode_accumulates_from_the_previous_point():
    """`G91` 之后每次坐标都相对上一段终点：2 → -8 → -13。"""
    report = check_program(HEAD + "G0 X50 Z2\nG91\nG1 Z-10 F0.1\nG1 Z-5\nM30\n")

    assert report.stats["position"]["z"] == -13.0
    assert "E004_TRAVEL_LIMIT" not in {issue.rule_id for issue in report.issues}


def test_x_is_diameter_for_travel_limits():
    """X 按**直径**解释：250 是上限，260 才超程（差一个数量级的经典错误）。"""
    at_limit = check_program(
        HEAD + "G0 X250 Z2\nG0 X100 Z100\nM30\n", limits=TravelLimits()
    )
    over = check_program(
        HEAD + "G0 X260 Z2\nG0 X100 Z100\nM30\n", limits=TravelLimits()
    )

    assert "E004_TRAVEL_LIMIT" not in {issue.rule_id for issue in at_limit.issues}
    assert "E004_TRAVEL_LIMIT" in {issue.rule_id for issue in over.issues}


def test_missing_modal_is_reported_only_once():
    """连续几段都没模态时只报一次——否则一条错会把报告刷成噪声。"""
    report = check_program(HEAD + "X52\nZ2\nX50\nG0 X100 Z100\nM30\n")

    reported = [
        issue for issue in report.issues if issue.rule_id == "E003_MODAL_MISSING"
    ]
    assert len(reported) == 1, [issue.to_dict() for issue in reported]


def test_feed_is_modal_and_missing_feed_is_reported():
    """F 是模态量：给了之后后续 G1 不用再给；一次都没给则每段都缺进给。"""
    with_feed = check_program(HEAD + "G0 X50 Z2\nG1 Z-5 F0.2\nG1 Z-10\nG1 Z-15\nM30\n")
    without_feed = check_program(HEAD + "G0 X50 Z2\nG1 Z-5\nG0 X100 Z100\nM30\n")

    assert "E007_FEED_INVALID" not in ids(
        HEAD + "G0 X50 Z2\nG1 Z-5 F0.2\nG1 Z-10\nM30\n"
    )
    assert with_feed.stats["position"]["z"] == -15.0
    assert "E007_FEED_INVALID" in {issue.rule_id for issue in without_feed.issues}


@pytest.mark.parametrize(
    ("program", "expected_warning"),
    [
        ("G0 X52 Z2\nG1 Z-10 F0.2\nG0 X100 Z100\nM30\n", False),
        ("G0 X52 Z-1\nG1 Z-10 F0.2\nG0 X100 Z100\nM30\n", True),
    ],
)
def test_safe_z_is_a_warning_not_an_error(program, expected_warning):
    """安全 Z 是工程惯例（推断档），所以只提示、不阻断。"""
    report = check_program(HEAD + program)

    warnings = [issue for issue in report.issues if issue.rule_id == "W001_UNSAFE_Z"]
    assert bool(warnings) is expected_warning
    assert report.ok is True, "warning 不该把程序判成不通过"
    if warnings:
        assert warnings[0].severity == "warning"
        assert warnings[0].basis_kind == "inference"


def test_comments_are_stripped_before_parsing():
    """括号注释与分号注释都要先剥掉，否则 X 会被当成两次（重复字）。"""
    report = check_program(
        "G21\n"
        "G0 X50 Z2 (快速定位; 这一句里的分号不是注释) ; 真的注释\n"
        "G1 Z-10 F0.2\n"
        "G0 X100 Z100\n"
        "M30\n"
    )

    assert report.issues == ()
