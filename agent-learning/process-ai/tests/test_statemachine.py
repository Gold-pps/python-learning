"""编排：三步跑通、超时重试、降级留痕、幂等重放（第五阶段 H2 验收 ①~③）。

这一组是本阶段真正要证明的东西——**"注入一次失败"比演示成功更有说服力**。
所以每个失败分支都断言三件事：状态对不对、原因里能不能读出关键信息、产物有没有乱。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from process_ai import FakeCamNode, TaskState, TaskStore, run_task, show_task

SPEC = {
    "part_no": "TURN-DEMO-01",
    "material": "45 钢",
    "blank_diameter_mm": 52,
    "blank_length_mm": 120,
}


@pytest.fixture
def spec_file(tmp_path):
    path = tmp_path / "part.json"
    path.write_text(json.dumps(SPEC, ensure_ascii=False), encoding="utf-8")
    return path


def artifacts_of(store: TaskStore, task_id: str) -> set[str]:
    return {path.name for path in store.dir_for(task_id).iterdir()}


# ---- ① 正常路径：每步都有日志与产物 ----


def write_rules(path: Path) -> Path:
    """一份最小规则库：只对 45 钢 + 车削成立。"""
    rule = {
        "rule_id": "CR-9001",
        "statement": "粗车后应留 0.3~0.5 mm 精车余量",
        "applies_to": {"materials": ["45钢"], "features": [], "operations": ["车削"]},
        "evidence": [
            {
                "source": "车削工艺/测试手册.pdf",
                "locator": "第 7 页",
                "quote": "粗车后一般留 0.3~0.5 mm 余量供精车切除",
            }
        ],
        "origin": "extracted",
        "parameters": {"余量_mm": [0.3, 0.5]},
        "note": "",
    }
    path.write_text(json.dumps(rule, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def test_rules_are_consulted_and_recorded_with_citation(tmp_path, spec_file):
    """`待生成` 之前查规则，命中结果**带出处**落进 `rules.json`（H3 → H2 的接入点）。"""
    store = TaskStore(tmp_path / "run")
    rules = write_rules(tmp_path / "rules.jsonl")

    result = run_task(store, spec_file, rules_path=rules)

    payload = json.loads(
        (store.dir_for(result.task_id) / "rules.json").read_text(encoding="utf-8")
    )
    assert payload["hits"], "45 钢 + 车削应该命中那条余量规则"
    first = payload["hits"][0]
    assert first["rule_id"] == "CR-9001"
    assert first["evidence"][0]["locator"] == "第 7 页", "规则必须带出处，否则等于没依据"
    assert payload["context"]["material"] == "45 钢"
    assert payload["operation_assumed"] == "车削", "需求单没写工序时要**明说**做了假设"
    assert "裁决权在工艺员" in payload["boundary"]
    assert "规则命中 1 条" in result.task.history[0].reason


def write_tool_rule(path: Path) -> Path:
    """一条限定了刀具的规则：需求单不给刀具时它不该命中，但也不该消失。"""
    rule = {
        "rule_id": "CR-9100",
        "statement": "使用 Wiper 修光刃刀片时，较高进给率下仍能保持表面质量",
        "applies_to": {"materials": [], "features": [], "tools": ["Wiper刀片"],
                       "machines": [], "operations": ["车削"]},
        "evidence": [
            {"source": "车削工艺/测试手册.pdf", "locator": "第 3 页",
             "quote": "使用 Wiper 修光刃刀片时……"}
        ],
        "origin": "extracted",
        "parameters": {},
        "note": "",
    }
    path.write_text(json.dumps(rule, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def test_rules_whose_condition_is_not_given_are_reported_as_pending(tmp_path, spec_file):
    """需求单没写刀具时，限定刀具的规则不命中——**必须说出来**，否则是沉默漏判。

    这类规则既不在 `hits` 里，也不在 `rule_audit.unchecked` 里：
    不写一行"另有 N 条因缺刀具未参与判断"，读的人会以为库里没有这条。
    """
    store = TaskStore(tmp_path / "run")
    rules = write_tool_rule(tmp_path / "rules.jsonl")

    result = run_task(store, spec_file, rules_path=rules)
    payload = json.loads(
        (store.dir_for(result.task_id) / "rules.json").read_text(encoding="utf-8")
    )

    assert payload["hits"] == [], "没给刀具就不该命中"
    assert payload["pending"]["counts"] == {"刀具": 1}
    assert payload["pending"]["sample"][0]["rule_id"] == "CR-9100"
    assert "未参与判断" in show_task(store, result.task_id)


def test_rule_audit_also_reports_pending(tmp_path, spec_file):
    """规则校验段也要说"有规则没参与判断"——只有命中段说，等于只做了一半。

    `unchecked` 是"给了条件但判不了"，`pending` 是"连条件都没给"，
    两段都要能区分，否则读者不知道下一步该去补数据还是补需求单。
    """
    store = TaskStore(tmp_path / "run")
    rules = write_tool_rule(tmp_path / "rules.jsonl")

    result = run_task(store, spec_file, rules_path=rules)
    audit = json.loads(
        (store.dir_for(result.task_id) / "rule_audit.json").read_text(encoding="utf-8")
    )

    assert audit["pending"]["counts"] == {"刀具": 1}
    assert audit["counts"]["pending"] == 1
    assert audit["unchecked"] == []

    text = show_task(store, result.task_id)
    assert text.count("未参与判断") == 2, "命中段与校验段各说一次"


def test_giving_the_tool_turns_a_pending_rule_into_a_hit(tmp_path, spec_file):
    """补上刀具条件后，同一条规则应当从 pending 变成 hit——这证明提示是可操作的。"""
    spec = json.loads(Path(spec_file).read_text(encoding="utf-8"))
    spec["tool"] = "Wiper刀片"
    spec_with_tool = tmp_path / "spec_tool.json"
    spec_with_tool.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")

    store = TaskStore(tmp_path / "run")
    rules = write_tool_rule(tmp_path / "rules.jsonl")
    result = run_task(store, spec_with_tool, rules_path=rules)
    payload = json.loads(
        (store.dir_for(result.task_id) / "rules.json").read_text(encoding="utf-8")
    )

    assert [hit["rule_id"] for hit in payload["hits"]] == ["CR-9100"]
    assert payload["pending"]["counts"] == {}


def test_show_task_prints_the_rule_preview_with_citation(tmp_path, spec_file):
    """`rules.json` 写了就要有人读——否则等于没接。"""
    store = TaskStore(tmp_path / "run")
    rules = write_rules(tmp_path / "rules.jsonl")
    result = run_task(store, spec_file, rules_path=rules)

    text = show_task(store, result.task_id)

    assert "规则提示：" in text
    assert "[CR-9001] 粗车后应留 0.3~0.5 mm 精车余量" in text
    assert "第 7 页" in text, "预览必须带出处"
    assert "按「车削」匹配" in text, "假设要写在人看得见的地方"
    assert "裁决权在工艺员" in text


def test_rule_audit_says_how_many_rules_could_not_be_checked(tmp_path, spec_file):
    """只报"违背 0 条"会让人以为全查过了——**必须把不可机检的条数说出来**。"""
    store = TaskStore(tmp_path / "run")
    rules = write_rules(tmp_path / "rules.jsonl")
    result = run_task(store, spec_file, rules_path=rules)

    payload = json.loads(
        (store.dir_for(result.task_id) / "rule_audit.json").read_text(encoding="utf-8")
    )
    assert payload["counts"]["checked"] == 0, "余量规则需要几何数据，核不了"
    assert payload["counts"]["unchecked"] == 1
    assert payload["unchecked"][0]["needs"] == "定性描述，只能人工判断"

    text = show_task(store, result.task_id)
    assert "规则校验：" in text
    assert "不可机检 1 条" in text
    assert "不可机检的原因" in text


def test_show_task_says_when_rules_were_skipped(tmp_path, spec_file):
    """`--no-rules` 时不能"什么都不显示"——那会被读成"没有规则"。"""
    store = TaskStore(tmp_path / "run")
    result = run_task(store, spec_file, use_rules=False)

    text = show_task(store, result.task_id)

    assert "未查规则库" in text


def test_rule_preview_is_capped_and_says_how_many_are_left(tmp_path, spec_file):
    """22 条刷屏等于没显示：只显示前几条，剩下的给出条数与文件名。"""
    store = TaskStore(tmp_path / "run")
    rules = write_rules(tmp_path / "rules.jsonl")
    result = run_task(store, spec_file, rules_path=rules)
    # 手工把规则条数撑大，验证截断行为（不改真实规则库）
    path = store.dir_for(result.task_id) / "rules.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["hits"] = payload["hits"] * 3
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    text = show_task(store, result.task_id)

    assert "另有 1 条" in text
    assert "见 rules.json" in text


def test_missing_rules_library_does_not_block_the_chain(tmp_path, spec_file):
    """规则库不可用是**提示缺失**，不是故障——整条链照跑，原因写在 note 里。"""
    store = TaskStore(tmp_path / "run")

    result = run_task(store, spec_file, rules_path=tmp_path / "没有这个文件.jsonl")

    assert result.ok is True, "规则库读不了不该让任务失败"
    payload = json.loads(
        (store.dir_for(result.task_id) / "rules.json").read_text(encoding="utf-8")
    )
    assert payload["hits"] == []
    assert "规则库不可用" in payload["note"]


def test_no_rules_leaves_no_artifact(tmp_path, spec_file):
    """`--no-rules` 用来复现 H2 行为：连 rules.json 都不该出现。"""
    store = TaskStore(tmp_path / "run")

    result = run_task(store, spec_file, use_rules=False)

    assert "rules.json" not in artifacts_of(store, result.task_id)
    assert "rules" not in result.task.artifacts


def test_rules_do_not_change_what_the_cam_is_asked_for(tmp_path, spec_file):
    """规则只记录提示，**不影响 CAM 收到什么**——这条边界是设计前提。"""
    rules = write_rules(tmp_path / "rules.jsonl")
    seen: list[str] = []

    class SpyCam(FakeCamNode):
        def generate(self, request):
            seen.append(request.spec["part_no"])
            return super().generate(request)

    run_task(TaskStore(tmp_path / "a"), spec_file, cam=SpyCam(), rules_path=rules)
    run_task(TaskStore(tmp_path / "b"), spec_file, cam=SpyCam(), use_rules=False)

    assert seen == ["TURN-DEMO-01", "TURN-DEMO-01"], "两次请求必须一致"


def test_happy_path_reaches_done_with_artifacts_and_logs(tmp_path, spec_file):
    store = TaskStore(tmp_path / "run")

    result = run_task(store, spec_file)

    assert result.ok is True
    assert result.state is TaskState.DONE
    assert [record.to for record in result.task.history] == ["待生成", "待检查", "完成"]
    assert artifacts_of(store, result.task_id) == {
        "task.json",
        "parsed.json",
        "rules.json",
        "program.nc",
        "rule_audit.json",
        "check.json",
    }, "每一步都要有产物落盘，不能只写在日志里"

    log_lines = store.log_path.read_text(encoding="utf-8").splitlines()
    assert len(log_lines) == 3, "迁移三条、流水三条（两处都要写）"
    for line in log_lines:
        payload = json.loads(line)
        assert payload["task_id"] == result.task_id
        assert payload["by"] in {"parse", "generate", "check"}


def test_check_step_reuses_the_nc_checker(tmp_path, spec_file):
    """第 3 步用的就是第 1 周那份检查器，不另写一份（两份实现必然漂移）。"""
    store = TaskStore(tmp_path / "run")

    result = run_task(store, spec_file)

    report = json.loads(
        (tmp_path / "run" / result.task.artifacts["check"]).read_text(encoding="utf-8")
    )
    assert report["ok"] is True
    assert report["stats"]["blocks"] > 0


# ---- ② 超时：重试一次后成功 / 重试到底后转人工 ----


def test_timeout_is_retried_once_and_then_succeeds(tmp_path, spec_file):
    store = TaskStore(tmp_path / "run")
    cam = FakeCamNode(fail_times=1, timeout=True)

    result = run_task(store, spec_file, cam=cam)

    assert result.ok is True, result.summary
    assert cam.calls == 2
    assert result.task.attempts["generate"] == 2
    generate = [record for record in result.task.history if record.by == "generate"]
    assert len(generate) == 1, "重试成功只记一次迁移（重试次数记在 attempts 里）"
    assert "第 2 次调用成功" in generate[0].reason


def test_timeout_exhausted_goes_to_manual_review_with_reason(tmp_path, spec_file):
    store = TaskStore(tmp_path / "run")
    cam = FakeCamNode(fail_times=99, timeout=True)

    result = run_task(store, spec_file, cam=cam, max_retries=1)

    assert result.state is TaskState.NEEDS_REVIEW
    assert result.ok is False
    assert cam.calls == 2, "重试上限 1 次 = 总共 2 次调用"
    assert "超时" in result.summary
    assert "2 次" in result.summary, "原因里要能读出试了几次"
    assert "重试上限 1" in result.summary
    assert result.task.artifacts.get("program") is None, "失败时不该声称有产物"
    assert "program.nc" not in artifacts_of(store, result.task_id)


def test_error_code_is_not_retried_and_goes_to_failed(tmp_path, spec_file):
    store = TaskStore(tmp_path / "run")
    cam = FakeCamNode(fail_times=99, error_code="CAM_TOOL_MISSING")

    result = run_task(store, spec_file, cam=cam, max_retries=3)

    assert result.state is TaskState.FAILED
    assert cam.calls == 1, "错误码是确定性问题，重试没意义"
    assert "CAM_TOOL_MISSING" in result.summary


def test_missing_artifact_is_detected_instead_of_being_called_success(
    tmp_path, spec_file
):
    store = TaskStore(tmp_path / "run")

    result = run_task(store, spec_file, cam=FakeCamNode(drop_artifact=True))

    assert result.state is TaskState.NEEDS_REVIEW
    assert "产物为空" in result.summary
    assert result.task.artifacts.get("program") is None


# ---- 检查不通过 → 待人工 ----


def test_check_failure_goes_to_manual_review_with_rule_ids(tmp_path, spec_file):
    store = TaskStore(tmp_path / "run")
    bad_program = "G0 X52 Z2\nG1 Z-10 F0.2\nG0 X300 Z100\nM30\n"

    result = run_task(store, spec_file, cam=FakeCamNode(program=bad_program))

    assert result.state is TaskState.NEEDS_REVIEW
    assert "E004_TRAVEL_LIMIT" in result.summary, "原因里要直接给出规则号，别只说失败"
    assert (tmp_path / "run" / result.task.artifacts["check"]).exists()


# ---- 需求单问题：停在第一步 ----


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ("{不是 json", "不是合法 JSON"),
        ('{"part_no": "X", "material": "45 钢"}', "缺字段"),
        (
            '{"part_no":"X","material":"45","blank_diameter_mm":0,"blank_length_mm":120}',
            "必须是正数",
        ),
    ],
)
def test_bad_spec_stops_at_the_parse_step(tmp_path, payload, expected):
    store = TaskStore(tmp_path / "run")
    spec = tmp_path / "bad.json"
    spec.write_text(payload, encoding="utf-8")

    result = run_task(store, spec)

    assert result.state is TaskState.FAILED
    assert expected in result.summary
    assert "parsed.json" not in artifacts_of(store, result.task_id)


# ---- ③ 幂等：同一任务重放不产生重复产物 ----


def test_replay_overwrites_artifacts_instead_of_duplicating_them(tmp_path, spec_file):
    store = TaskStore(tmp_path / "run")
    first = run_task(store, spec_file)
    before = artifacts_of(store, first.task_id)
    tasks_before = store.list_tasks()

    second = run_task(store, spec_file, task_id=first.task_id)

    assert second.task_id == first.task_id
    assert artifacts_of(store, first.task_id) == before, "重放不许新增文件"
    assert store.list_tasks() == tasks_before, "重放不许新建任务目录"
    assert second.state is TaskState.DONE
    assert second.task.history[3].by == "replay", "重放必须有记录，否则不知道被跑过几次"


def test_show_task_renders_state_artifacts_and_history(tmp_path, spec_file):
    store = TaskStore(tmp_path / "run")
    result = run_task(store, spec_file, cam=FakeCamNode(fail_times=99, timeout=True))

    text = show_task(store, result.task_id)

    assert "待人工" in text
    assert "迁移记录" in text
    assert "超时" in text
    assert Path(result.task.artifacts["parsed"]).as_posix() in text
