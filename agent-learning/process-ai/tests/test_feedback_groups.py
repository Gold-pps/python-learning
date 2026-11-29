"""闭环统计要能按"规则长相"分组，而不只是数总数。

为什么：数据攒起来之后要回答的是「**哪类**规则容易被采纳」——
限定了材料的、还是全场景泛泛而谈的；人工照表录的、还是模型抽的。
只给"采纳率 50%"回答不了这个问题。
"""

from __future__ import annotations

import json

import pytest
from process_ai.task import TaskStore
from process_ai.task_cli import _rule_attributes, _scope_groups, main


def write_rules(path, *, with_material: bool) -> object:
    rule = {
        "rule_id": "CR-9001",
        "statement": "灰铸铁粗车时取 vc 250~350 m/min，进给 0.2~0.6 mm/rev",
        "applies_to": {
            "materials": ["灰铸铁"] if with_material else [],
            "features": [],
            "tools": [],
            "stage": ["粗车"],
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
        "parameters": {"进给率": "0.2~0.6"},
        "note": "",
    }
    generic = json.loads(json.dumps(rule))
    generic["rule_id"] = "CR-9002"
    generic["applies_to"]["materials"] = []
    generic["applies_to"]["stage"] = []
    generic["origin"] = "extracted"
    path.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in (rule, generic)) + "\n",
        encoding="utf-8",
    )
    return path


@pytest.fixture
def store(tmp_path) -> TaskStore:
    s = TaskStore(tmp_path / "run")
    s.create()
    return s


def test_attributes_read_from_the_rulebase(tmp_path, store):
    rules = write_rules(tmp_path / "rules.jsonl", with_material=True)

    attrs = _rule_attributes(rules)

    assert attrs["CR-9001"] == {"材料": True, "刀具": False, "阶段": True, "来源": "人工录入"}
    assert attrs["CR-9002"] == {"材料": False, "刀具": False, "阶段": False, "来源": "抽取"}


def test_grouping_by_scope(tmp_path, store):
    rules = write_rules(tmp_path / "rules.jsonl", with_material=True)
    task_id = store.create().task_id
    store.add_feedback(task_id, "CR-9001", "adopt")
    store.add_feedback(task_id, "CR-9002", "reject")

    groups = _scope_groups(store.feedback_stats(), _rule_attributes(rules))

    assert groups["限定材料"]["adopt"] == 1
    assert groups["限定阶段"]["adopt"] == 1
    assert groups["全场景"]["reject"] == 1
    assert groups["来源：人工录入"]["adopt"] == 1
    assert groups["来源：抽取"]["reject"] == 1


def test_unreadable_rulebase_does_not_break_the_summary(tmp_path):
    """规则库坏了也要能看反馈本身——那是两件事。"""
    assert _rule_attributes(tmp_path / "没有这个文件.jsonl") == {}


def test_stats_export_writes_csv(tmp_path, store, capsys):
    rules = write_rules(tmp_path / "rules.jsonl", with_material=True)
    task_id = store.create().task_id
    store.add_feedback(task_id, "CR-9001", "adopt")
    csv_path = tmp_path / "out.csv"

    code = main(
        [
            "feedback",
            "--stats",
            "--export",
            str(csv_path),
            "--rules",
            str(rules),
            "--root",
            str(store.root),
        ]
    )

    assert code == 0
    text = csv_path.read_text(encoding="utf-8-sig")
    header, first = text.strip().splitlines()[0], text.strip().splitlines()[1]
    assert "限材料" in header and "来源" in header
    assert first.startswith("CR-9001,1,0,0")


def test_stats_prints_the_grouping(tmp_path, store, capsys):
    rules = write_rules(tmp_path / "rules.jsonl", with_material=True)
    task_id = store.create().task_id
    store.add_feedback(task_id, "CR-9001", "adopt")

    main(["feedback", "--stats", "--rules", str(rules), "--root", str(store.root)])

    out = capsys.readouterr().out
    assert "按规则属性" in out
    assert "限定材料：1 条，采纳率 100%" in out
