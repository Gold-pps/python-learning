"""命令行与"任意输入都不炸"。

退出码是给脚本和 CI 用的**契约**，不是装饰：0 = 可放行，1 = 有 error，2 = 读不了文件。
把 2 和 1 分开，是因为"程序有问题"和"路径写错了"要分开处理——前者要改程序，后者才要改命令。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from process_ai import MAX_PROGRAM_CHARS, check_program
from process_ai.nc_check import main

SAMPLES = Path(__file__).resolve().parents[1] / "samples"


def test_good_program_exits_zero(capsys):
    assert main([str(SAMPLES / "good_01_outer_turn.nc")]) == 0
    out = capsys.readouterr().out
    assert "0 个 error" in out, out


def test_bad_program_exits_one(capsys):
    assert main([str(SAMPLES / "bad_06_travel.nc")]) == 1
    out = capsys.readouterr().out
    assert "E004_TRAVEL_LIMIT" in out
    assert "依据[手册]" in out, "依据档位要跟着问题一起打印出来"


def test_json_output_is_parsable_and_has_the_shared_shape(capsys):
    """`--json` 的字段就是 MCP 工具返回的那一份（同一个 `Report.to_dict`）。"""
    assert main([str(SAMPLES / "demo_three_errors.nc"), "--json"]) == 1

    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["counts"]["error"] == 3
    assert set(payload["issues"][0]) == {
        "line_no",
        "rule_id",
        "severity",
        "message",
        "basis",
        "basis_kind",
        "hint",
        "block",
    }
    assert payload["source"].endswith("demo_three_errors.nc")


def test_missing_file_exits_two(tmp_path, capsys):
    """读不了文件是 2，不是 1——两者的处理方式完全不同。"""
    missing = tmp_path / "no_such_program.nc"

    assert main([str(missing)]) == 2
    assert "读不了文件" in capsys.readouterr().err


def test_limits_can_be_overridden_from_the_cli(capsys):
    """行程默认值是**示例**，必须能在命令行上按机床改。"""
    assert main([str(SAMPLES / "bad_06_travel.nc")]) == 1
    capsys.readouterr()  # 先读掉第一跑的输出，否则第二跑的断言会看到第一次的内容

    assert main([str(SAMPLES / "bad_06_travel.nc"), "--x-max", "400"]) == 0
    assert "E004_TRAVEL_LIMIT" not in capsys.readouterr().out


@pytest.mark.parametrize(
    "text",
    ["", "   ", "(只有注释)", "%", "@@@", "X", "G0 X50 Z2 (未闭合的括号"],
)
def test_arbitrary_text_returns_a_report_instead_of_raising(text):
    """任意文本都必须返回 `Report`——外部输入（MCP 调用方）不该收到异常。"""
    report = check_program(text)

    assert report.ok is False, "没有 M30 的程序不该判通过"
    assert "E006_NO_END" in {issue.rule_id for issue in report.issues}


def test_too_long_program_is_truncated_and_says_so():
    """超长时只查前面一部分，并**如实写进 notes**——不能假装查完（T41 的教训）。"""
    text = "G0 X50 Z2\n" + "G1 Z-1 F0.1\n" * 40_000

    report = check_program(text)

    assert report.stats["truncated"] is True
    assert any("超过" in note for note in report.notes), report.notes
    assert len(text) > MAX_PROGRAM_CHARS


def test_unparsable_characters_become_notes_not_errors():
    """不认识的字符记成提示，不升级成 error——否则一段带怪注释的程序会全红。"""
    report = check_program("G21\nG0 X50 Z2 @@\nM30\n")

    assert report.ok is True
    assert any("无法识别" in note for note in report.notes), report.notes
