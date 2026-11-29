"""工序链的 `待检查` 那一步要写明"按哪个控制器档案判的"。

为什么单独测：同一段程序，换档案会得到不同结论（行程、单位、安全 Z）。
`check.json` 里没有档案名，事后就争不出"到底是程序不对，还是档案不对"。
"""

from __future__ import annotations

import json

import pytest
from process_ai.nc_check import ControllerProfile
from process_ai.statemachine import RunResult, run_task, show_task
from process_ai.task import TaskStore


@pytest.fixture
def spec_file(tmp_path):
    path = tmp_path / "spec.json"
    path.write_text(
        json.dumps(
            {
                "part_no": "TURN-CTRL-01",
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


def check_payload(store: TaskStore, result: RunResult) -> dict:
    return json.loads(
        (store.dir_for(result.task_id) / "check.json").read_text(encoding="utf-8")
    )


def test_show_task_puts_the_profile_on_the_first_screen(tmp_path, spec_file):
    """档案名要出现在 `task show` 的头部，不能只埋在迁移记录里。

    埋在历史里的后果：想知道"这段程序按什么判的"，得翻到最后一行再看半天。
    """
    store = TaskStore(tmp_path / "run")

    result = run_task(store, spec_file, controller=ControllerProfile.default())
    text = show_task(store, result.task_id)

    assert "检查档案：" in text
    assert ControllerProfile.default().name in text
    assert "认 " in text and " 个 G " in text, "顺带把代码表规模写出来"


def test_show_task_does_not_invent_a_profile_without_check_json(tmp_path, spec_file):
    """读不到 check.json 就不显示档案行——**不退回"默认档案"**，那等于编一个依据。"""
    store = TaskStore(tmp_path / "run")

    result = run_task(store, spec_file, controller=ControllerProfile.default())
    (store.dir_for(result.task_id) / "check.json").unlink()

    text = show_task(store, result.task_id)

    assert "检查档案：" not in text


def test_check_json_records_the_default_profile(tmp_path, spec_file):
    store = TaskStore(tmp_path / "run")

    result = run_task(store, spec_file)
    payload = check_payload(store, result)

    controller = payload["stats"]["controller"]
    assert controller["name"], "档案名必须落进 check.json"
    assert "未" in controller["note"] or "示例" in controller["note"], (
        "出厂档案要自带'未按实机核对'的说明"
    )


def test_done_reason_names_the_profile(tmp_path, spec_file):
    """迁移记录里也要有档案名——只看任务历史就能知道按什么判的。"""
    store = TaskStore(tmp_path / "run")

    result = run_task(store, spec_file, controller=ControllerProfile.default())

    last = result.task.history[-1]
    assert last.to == "完成"
    assert "档案" in (last.reason or "")


def test_switching_profile_switches_the_verdict(tmp_path, spec_file):
    """短行程档案：CAM 生成的程序 Z 到 -30，超出 -5 的下限 → 转人工而不是完成。"""
    strict = ControllerProfile.from_dict(
        {
            "name": "短行程测试档案",
            "g_codes": ["G0", "G1", "G2", "G3", "G21", "G40", "G54", "G97", "G99"],
            "m_codes": ["M3", "M5", "M30"],
            "limits": {"z_min": -5, "z_max": 50, "x_max": 100, "safe_z": 2},
        }
    )
    store = TaskStore(tmp_path / "run")

    result = run_task(store, spec_file, controller=strict)
    payload = check_payload(store, result)

    assert payload["stats"]["controller"]["name"] == "短行程测试档案"
    assert payload["ok"] is False
    assert "E004_TRAVEL_LIMIT" in {item["rule_id"] for item in payload["issues"]}
    assert result.task.state == "待人工"
