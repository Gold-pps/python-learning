"""人工反馈（闭环）：规则命中之后，人到底采不采纳。

为什么要它：规则库此前只有"产出"和"核留"两个数，都是**一个人**的判断。
真正能回答"这条规则在用的时候管不管用"的，是看过提示之后的选择记录。
"""

from __future__ import annotations

import pytest
from process_ai.task import TaskStore


@pytest.fixture
def store(tmp_path) -> TaskStore:
    store = TaskStore(tmp_path / "run")
    store.create()  # 反馈要挂在任务上，先建一个
    return store


def test_feedback_is_recorded_and_counted(store):
    task_id = store.create().task_id

    store.add_feedback(task_id, "CR-0095", "adopt", why="切速区间和手册一致")
    store.add_feedback(task_id, "CR-0099", "unsure", why="不知道现场换刀间隔")
    stats = store.feedback_stats()

    assert stats["total"] == 2
    assert stats["by_verdict"] == {"adopt": 1, "reject": 0, "unsure": 1}
    assert stats["adopt_rate"] == 0.5
    assert stats["by_rule"]["CR-0095"]["adopt"] == 1


def test_changing_mind_counts_once(store):
    """同一任务对同一规则改主意，只算最后一次——否则采纳率随点几次而漂移。"""
    task_id = store.create().task_id

    store.add_feedback(task_id, "CR-0095", "reject", why="先否")
    store.add_feedback(task_id, "CR-0095", "adopt", why="看原文后改判")

    stats = store.feedback_stats()
    assert stats["total"] == 1
    assert stats["by_verdict"] == {"adopt": 1, "reject": 0, "unsure": 0}


def test_two_tasks_are_counted_separately(store):
    first = store.create().task_id
    second = store.create().task_id

    store.add_feedback(first, "CR-0095", "adopt")
    store.add_feedback(second, "CR-0095", "reject")

    stats = store.feedback_stats()
    assert stats["total"] == 2
    assert stats["by_rule"]["CR-0095"] == {"adopt": 1, "reject": 1, "unsure": 0}


def test_feedback_survives_a_new_store_instance(store):
    task_id = store.create().task_id
    store.add_feedback(task_id, "CR-0095", "adopt")

    reopened = TaskStore(store.root)

    assert [entry.rule_id for entry in reopened.load_feedback()] == ["CR-0095"]


def test_unknown_verdict_and_missing_task_are_rejected(store):
    task_id = store.create().task_id

    with pytest.raises(ValueError, match="verdict"):
        store.add_feedback(task_id, "CR-0095", "部分采纳")
    with pytest.raises(FileNotFoundError):
        store.add_feedback("TURN-1999-0001", "CR-0095", "adopt")


def test_empty_store_reports_no_rate(tmp_path):
    """没有数据时说"没有"，不要给 0%——0% 会被读成"全被否决了"。"""
    stats = TaskStore(tmp_path / "empty").feedback_stats()

    assert stats["total"] == 0
    assert stats["adopt_rate"] is None
