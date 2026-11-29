"""核出违背就要拦住任务，而不是只写进日志。

起因（2026-11-28）：`rule_audit.json` 里记了"违背 1 处"，迁移记录里也写了，
但状态机照样走到"完成"。报警不拦，这套核对就只是一份日志，不是把关。

顺带修掉一个还没触发的 KeyError：并集判定后违背条目是 `rule_ids`（列表），
`task show` 仍在用 `rule_id`——库里从没核出过违背，所以一直没炸。
"""

from __future__ import annotations

import json

import pytest
from process_ai.statemachine import run_task, show_task
from process_ai.task import TaskState, TaskStore


@pytest.fixture
def spec_file(tmp_path):
    path = tmp_path / "spec.json"
    path.write_text(
        json.dumps(
            {
                "part_no": "TURN-VIOLATE-01",
                "material": "45 钢",
                "blank_diameter_mm": 52,
                "blank_length_mm": 120,
                "features": ["外圆"],
                "operation": "车削",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return path


def rules_with(tight_feed: bool, tmp_path):
    """一条与假 CAM 程序对不上的进给区间（假 CAM 走 F0.2）。"""
    rule = {
        "rule_id": "CR-9001",
        "statement": "外圆车削的进给量应取 0.9~1.0 mm/rev，以保证断屑",
        "applies_to": {
            "materials": [],
            "features": [],
            "tools": [],
            "stage": [],
            "machines": [],
            "operations": ["车削"],
        },
        "evidence": [
            {
                "source": "车削工艺/演示手册.pdf",
                "locator": "第 1 页",
                "quote": "（演示数据）这段摘录足够长，能通过长度下限",
            }
        ],
        "origin": "manual",
        "parameters": {"进给率": "0.9~1.0 mm/rev" if tight_feed else "0.1~0.6 mm/rev"},
        "note": "",
    }
    path = tmp_path / ("tight.jsonl" if tight_feed else "loose.jsonl")
    path.write_text(json.dumps(rule, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def test_violation_sends_the_task_to_review(tmp_path, spec_file):
    store = TaskStore(tmp_path / "run")

    result = run_task(store, spec_file, rules_path=rules_with(True, tmp_path))

    assert result.task.state is TaskState.NEEDS_REVIEW
    assert result.ok is False
    assert "CR-9001" in result.summary
    assert "进给" in result.summary, "原因里要写是哪一项不对，不能只说'违背'"


def test_violation_is_written_into_history(tmp_path, spec_file):
    store = TaskStore(tmp_path / "run")

    result = run_task(store, spec_file, rules_path=rules_with(True, tmp_path))
    last = result.task.history[-1]

    assert last.to == TaskState.NEEDS_REVIEW.value
    assert "规则核对发现 1 处违背" in last.reason


def test_no_violation_still_completes(tmp_path, spec_file):
    """对照：区间放宽到包含 F0.2 时，任务照常走完——不能因为加了这道闸就全拦住。"""
    store = TaskStore(tmp_path / "run")

    result = run_task(store, spec_file, rules_path=rules_with(False, tmp_path))

    assert result.task.state is TaskState.DONE
    assert result.ok is True


def test_show_task_renders_violations_without_keyerror(tmp_path, spec_file):
    store = TaskStore(tmp_path / "run")

    result = run_task(store, spec_file, rules_path=rules_with(True, tmp_path))
    text = show_task(store, result.task_id)

    assert "✗ [CR-9001]" in text
    assert "进给" in text
