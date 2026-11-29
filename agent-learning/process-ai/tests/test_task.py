"""任务实体与状态机（第五阶段 H2）。

这一组钉的是"状态机真的是状态机"：迁移表之外的跳转必须报错，
重放只能回到起点，以及"谁 / 什么时候 / 为什么"这三样必须落盘。
"""

from __future__ import annotations

import json

import pytest
from process_ai import IllegalTransition, Task, TaskState, TaskStore
from process_ai.task import REPLAY, TASK_ID_PATTERN


def test_new_task_gets_a_turn_year_sequence_id(tmp_path):
    store = TaskStore(tmp_path)

    ids = [store.create(year=2026).task_id for _ in range(3)]

    assert ids == ["TURN-2026-0001", "TURN-2026-0002", "TURN-2026-0003"]
    assert all(TASK_ID_PATTERN.match(value) for value in ids)


def test_numbering_continues_after_the_store_is_reopened(tmp_path):
    """编号来自扫目录，不是内存计数器——换一个进程也不会撞号。"""
    TaskStore(tmp_path).create(year=2026)

    reopened = TaskStore(tmp_path).create(year=2026)

    assert reopened.task_id == "TURN-2026-0002"


def test_transitions_outside_the_table_are_rejected():
    task = Task(task_id="TURN-2026-0001")

    with pytest.raises(IllegalTransition):
        task.transition(TaskState.DONE, by="跳过全部步骤")

    assert task.state is TaskState.PENDING_PARSE, "失败的迁移不该改状态"


def test_terminal_states_do_not_move():
    for state in (TaskState.DONE, TaskState.FAILED, TaskState.NEEDS_REVIEW):
        task = Task(task_id="TURN-2026-0001", state=state)
        with pytest.raises(IllegalTransition):
            task.transition(TaskState.PENDING_GENERATE, by="手工")


def test_replay_can_only_go_back_to_pending_parse():
    task = Task(task_id="TURN-2026-0001", state=TaskState.NEEDS_REVIEW)

    with pytest.raises(IllegalTransition):
        task.transition(TaskState.DONE, by=REPLAY)

    record = task.transition(TaskState.PENDING_PARSE, by=REPLAY, reason="重放")
    assert task.state is TaskState.PENDING_PARSE
    assert record.reason == "重放"


def test_transition_records_who_why_and_how_long():
    task = Task(task_id="TURN-2026-0001")

    record = task.transition(
        TaskState.PENDING_GENERATE, by="parse", elapsed_ms=12, artifacts=("parsed",)
    )

    assert record.frm == "待解析"
    assert record.to == "待生成"
    assert record.by == "parse"
    assert record.elapsed_ms == 12
    assert record.artifacts == ("parsed",)
    assert record.at, "要带时间戳，否则不知道是什么时候的事"


def test_store_round_trip_keeps_state_artifacts_and_history(tmp_path):
    store = TaskStore(tmp_path)
    task = store.create(year=2026)
    task.artifacts["parsed"] = "tasks/TURN-2026-0001/parsed.json"
    task.attempts["generate"] = 2
    task.transition(TaskState.PENDING_GENERATE, by="parse", reason="ok")
    store.save(task)

    loaded = store.load(task.task_id)

    assert loaded.state is TaskState.PENDING_GENERATE
    assert loaded.artifacts["parsed"].endswith("parsed.json")
    assert loaded.attempts["generate"] == 2
    assert len(loaded.history) == 1


def test_log_writes_one_json_line_per_transition(tmp_path):
    store = TaskStore(tmp_path)
    task = store.create(year=2026)

    for target in (TaskState.PENDING_GENERATE, TaskState.PENDING_CHECK):
        record = task.transition(target, by="test", reason="跑一下")
        store.append_log(task, record)

    lines = store.log_path.read_text(encoding="utf-8").splitlines()

    assert len(lines) == 2
    first = json.loads(lines[0])
    assert first["task_id"] == "TURN-2026-0001"
    assert first["from"] == "待解析" and first["to"] == "待生成"
    assert first["reason"] == "跑一下"


def test_loading_a_missing_task_says_which_one(tmp_path):
    with pytest.raises(FileNotFoundError, match="TURN-2026-0404"):
        TaskStore(tmp_path).load("TURN-2026-0404")


def test_default_root_is_absolute_and_cwd_independent(monkeypatch, tmp_path):
    """默认落盘位置**按模块算，不看 cwd**（T48 的教训），且就在包旁边。

    运行数据属于工具自己：`process-ai/.tasks/`，与 `notes-qa/data/` 同一个道理。
    （曾一度改成仓库根，那是因为本机 Python 被降成低完整性写不进子目录——
    那是环境问题，不该由默认值背。）

    **不要断言它存在**——那正是 T51 的错法：位置对不对靠比路径，不靠戳磁盘。
    """
    from process_ai.task import DEFAULT_ROOT

    before = DEFAULT_ROOT
    monkeypatch.chdir(tmp_path)

    assert DEFAULT_ROOT == before
    assert DEFAULT_ROOT.is_absolute()
    assert DEFAULT_ROOT.name == ".tasks"
    assert DEFAULT_ROOT.parent.name == "process-ai"


def test_write_failure_is_translated_into_something_actionable(
    tmp_path, monkeypatch, capsys
):
    """落盘失败要给"能照做"的话（含 --root 示例），不是一条 traceback。"""
    from process_ai import task_cli

    def boom(*_args, **_kwargs):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(task_cli, "run_task", boom)
    spec = tmp_path / "part.json"
    spec.write_text("{}", encoding="utf-8")

    code = task_cli.main(["run", str(spec), "--root", str(tmp_path / "tasks")])

    message = capsys.readouterr().err
    assert code == 2
    assert "写不进任务目录" in message
    assert "--root" in message
    assert "S-1-16" in message, "要给一条能自己确认完整性级别的命令"
