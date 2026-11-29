"""`feedback --pending`：告诉他"这条任务里还有哪几条没判"。

为什么要它：命中 22 条，网页上一屏放不下，命令行也不会主动提示——
人会以为"没什么可点的"。有了这个清单，数据才可能真的攒起来。
"""

from __future__ import annotations

import json

import pytest
from process_ai.statemachine import run_task
from process_ai.task import TaskStore
from process_ai.task_cli import main


@pytest.fixture
def spec_file(tmp_path):
    path = tmp_path / "spec.json"
    path.write_text(
        json.dumps(
            {
                "part_no": "TURN-FB-01",
                "material": "45 钢",
                "blank_diameter_mm": 52,
                "blank_length_mm": 120,
                "features": ["外圆", "端面"],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return path


@pytest.fixture
def task_id(tmp_path, spec_file):
    store = TaskStore(tmp_path / "run")
    return run_task(store, spec_file).task_id


def run_pending(store_root, task_id, capsys):
    code = main(["feedback", task_id, "--pending", "--root", str(store_root)])
    return code, capsys.readouterr().out


def test_lists_every_hit_when_nothing_is_judged(tmp_path, task_id, capsys):
    root = tmp_path / "run"
    payload = json.loads(
        (root / "tasks" / task_id / "rules.json").read_text(encoding="utf-8")
    )
    total = len(payload["hits"])

    code, out = run_pending(root, task_id, capsys)

    assert code == 0
    assert f"命中 {total} 条，还有 {total} 条没判" in out


def test_judged_rules_disappear_from_the_list(tmp_path, task_id, capsys):
    root = tmp_path / "run"
    store = TaskStore(root)
    payload = json.loads(
        (root / "tasks" / task_id / "rules.json").read_text(encoding="utf-8")
    )
    first = payload["hits"][0]["rule_id"]
    store.add_feedback(task_id, first, "adopt")

    code, out = run_pending(root, task_id, capsys)

    assert code == 0
    assert "还有 1 条没判" not in out, "只判 1 条时其余仍应列出"
    assert first not in out.split("没判")[1], "判过的规则不该再出现在清单里"


def test_says_so_when_everything_is_judged(tmp_path, task_id, capsys):
    root = tmp_path / "run"
    store = TaskStore(root)
    payload = json.loads(
        (root / "tasks" / task_id / "rules.json").read_text(encoding="utf-8")
    )
    for hit in payload["hits"]:
        store.add_feedback(task_id, hit["rule_id"], "unsure")

    code, out = run_pending(root, task_id, capsys)

    assert code == 0
    assert "都已判过" in out


def test_unknown_task_is_reported(tmp_path, capsys):
    code = main(["feedback", "TURN-1999-0001", "--pending", "--root", str(tmp_path / "run")])
    out = capsys.readouterr().err

    assert code != 0
    assert "没有这个任务" in out
