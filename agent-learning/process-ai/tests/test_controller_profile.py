"""控制器档案：同一段程序，换档案该有不同的判定。

对应《实验室实施方案》第一阶段验收「一种控制器规则明确」——
在此之前，支持的 G/M 代码与行程都写死在代码里，换机床要改源码。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from process_ai.nc_check import ControllerProfile, TravelLimits, check_program

PROGRAM_WITH_MACRO = """%
O0001
G21 G40 G99
T0101
G97 S800 M03
G0 X50 Z2
G65 P9001
G1 Z-20 F0.2
G0 X100 Z100
M30
%
"""

PROGRAM_DEEP = """%
O0002
G21 G40 G99
T0101
G97 S800 M03
G0 X50 Z2
G1 Z-250 F0.2
G0 X100 Z100
M30
%
"""


def write_profile(tmp_path: Path, **overrides) -> Path:
    data = {
        "name": "测试控制器",
        "note": "测试用",
        "g_codes": ["G0", "G1", "G21", "G40", "G97", "G99"],
        "m_codes": ["M3", "M30"],
        "limits": {"x_min": 0, "x_max": 100, "z_min": -100, "z_max": 50, "safe_z": 2},
    }
    data.update(overrides)
    path = tmp_path / "profile.json"
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return path


def test_default_profile_的代码表更宽松():
    """出厂档案认得 G65；限定档案不认——同一段程序结论相反，差别只来自档案。"""
    strict = ControllerProfile.from_dict(
        {"name": "无宏", "g_codes": ["G0", "G1", "G21", "G40", "G97", "G99"],
         "m_codes": ["M3", "M30"]}
    )

    loose_report = check_program(PROGRAM_WITH_MACRO)
    strict_report = check_program(PROGRAM_WITH_MACRO, profile=strict)

    assert "E001_UNKNOWN_CODE" not in {i.rule_id for i in loose_report.issues}
    assert "E001_UNKNOWN_CODE" in {i.rule_id for i in strict_report.issues}


def test_profile_limits_change_the_travel_verdict():
    """同上：Z-250 在默认行程（-400）内，在严格档案（-100）外。"""
    strict = ControllerProfile.from_dict(
        {
            "name": "短行程",
            "g_codes": ["G0", "G1", "G21", "G40", "G97", "G99"],
            "m_codes": ["M3", "M30"],
            "limits": {"z_min": -100},
        }
    )

    assert check_program(PROGRAM_DEEP).ok is True
    assert "E004_TRAVEL_LIMIT" in {
        i.rule_id for i in check_program(PROGRAM_DEEP, profile=strict).issues
    }


def test_report_records_which_profile_was_used():
    """报告要写清依据哪份档案——否则事后无法判断这次检查的依据是什么。"""
    report = check_program(PROGRAM_WITH_MACRO, profile=ControllerProfile.default())

    controller = report.stats["controller"]
    assert controller["name"] == "通用（出厂示例）"
    assert controller["note"], "出厂档案必须自带'未核对'的说明"


def test_load_reads_json_and_keeps_the_note(tmp_path):
    path = write_profile(tmp_path, note="按某某手册第 12 页")

    profile = ControllerProfile.load(path)

    assert profile.name == "测试控制器"
    assert profile.note == "按某某手册第 12 页"
    assert profile.limits.x_max == 100


def test_load_rejects_broken_files_with_the_path_in_the_message(tmp_path):
    broken = tmp_path / "broken.json"
    broken.write_text("{不是 json", encoding="utf-8")
    sub = tmp_path / "x"
    sub.mkdir()
    nameless = write_profile(sub, name="")

    with pytest.raises(ValueError, match="broken.json"):
        ControllerProfile.load(broken)
    with pytest.raises(ValueError, match="name"):
        ControllerProfile.load(nameless)


def test_limits_argument_still_works_for_old_callers():
    """老调用方只传 limits 的写法不能被破坏。"""
    report = check_program(PROGRAM_DEEP, limits=TravelLimits(z_min=-100))

    assert "E004_TRAVEL_LIMIT" in {i.rule_id for i in report.issues}
    assert report.stats["controller"]["name"], "即使只传 limits，也要写明档案名"
