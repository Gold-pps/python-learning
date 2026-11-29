"""E008：单位没声明 / 单位自相矛盾。

为什么要这条规则：行程判据（X 0~250、Z -400~200）是按**毫米**给的。
程序没写 G20/G21 时，同一段 `G1 Z-30` 是 30 毫米还是 30 英寸说不清——
后面所有关于"超程/不超程"的结论都失去依据。
"""

from __future__ import annotations

from process_ai.nc_check import check_program

NO_UNIT = """%
O0001
G40 G99
T0101
G97 S800 M03
G0 X52 Z2
G1 Z-30 F0.2
G0 X100 Z100
M30
%
"""

METRIC = NO_UNIT.replace("G40 G99", "G21 G40 G99")

CONFLICT = """%
O0002
G21 G40 G99
T0101
G97 S800 M03
G0 X52 Z2
G1 Z-30 F0.2
G20
G1 Z-0.5 F0.01
G0 X100 Z100
M30
%
"""

INCH_DEEP = """%
O0003
G20 G40 G99
T0101
G97 S800 M03
G0 X2.05 Z0.08
G1 Z-12.4 F0.008
G0 X4 Z4
M30
%
"""


def test_missing_unit_is_an_error():
    """没声明单位就判不下来——这条是 error，不是提示。"""
    report = check_program(NO_UNIT)

    found = {issue.rule_id for issue in report.issues}
    assert found == {"E008_UNIT_UNDECLARED"}
    assert report.ok is False
    assert "G20/G21" in report.issues[0].message


def test_declaring_metric_keeps_the_program_clean():
    report = check_program(METRIC)

    assert report.issues == ()
    assert report.ok is True


def test_both_units_in_one_program_is_reported_as_conflict():
    report = check_program(CONFLICT)

    found = {issue.rule_id for issue in report.issues}
    assert found == {"E008_UNIT_UNDECLARED"}
    assert "既写了 G20 又写了 G21" in report.issues[0].message


def test_inch_program_skips_travel_check_instead_of_lying():
    """G20 程序的坐标是英寸，拿毫米基准去比会得出"超出 250 英寸"这种假结论。

    所以跳过 E004，并在 notes 里写明——**不判**和**判错**是两件事，前者可接受，后者不行。
    """
    report = check_program(INCH_DEEP)

    assert "E004_TRAVEL_LIMIT" not in {issue.rule_id for issue in report.issues}
    assert any("跳过 E004" in note for note in report.notes), report.notes
    assert "E008_UNIT_UNDECLARED" not in {issue.rule_id for issue in report.issues}
