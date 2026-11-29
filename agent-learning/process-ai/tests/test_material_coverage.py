"""材料覆盖度：**"提到这个材料"和"给了这个材料的参数"不是一回事**。

起因（2026-11-28）：师兄给的零件是 2024 铝，库里只有一条 `CR-0071`
（易粘刀材料用高压冷却）提到"铝"，但**不给任何切削参数**。
如果只说"已覆盖"，读者会以为那些速度是查出来的；若说"完全没覆盖"，又与事实不符。
"""

from __future__ import annotations

import json

from process_ai.craft_rules import (
    CraftRule,
    Evidence,
    PartContext,
    material_coverage,
)


def make_rule(rule_id: str, *, materials=(), parameters=None) -> CraftRule:
    return CraftRule(
        rule_id=rule_id,
        statement="这是一条足够长的一句话结论",
        applies_to={
            "materials": tuple(materials),
            "features": (),
            "tools": (),
            "machines": (),
            "operations": ("车削",),
        },
        evidence=(
            Evidence(
                source="车削工艺/演示手册.pdf",
                locator="第 1 页",
                quote="（演示数据）这段摘录足够长，能通过长度下限",
            ),
        ),
        origin="manual",
        parameters=parameters or {},
    )


def test_material_mentioned_but_without_numbers():
    """只有"用高压冷却"这种定性条目时，算"提到"但不算"给了参数"。"""
    rules = (
        make_rule("CR-0071", materials=["铝"], parameters={"冷却": "高压"}),
        make_rule("CR-0001"),  # 不限定材料
    )

    coverage = material_coverage(rules, PartContext(material="2024"))

    assert coverage == {"material": "2024", "mentioned": 1, "with_numbers": 0}


def test_material_with_real_parameters_is_counted():
    rules = (
        make_rule("CR-0095", materials=["灰铸铁"], parameters={"切削速度": "250~350"}),
        make_rule("CR-0099", materials=["灰铸铁"], parameters={"刀具寿命修正": "×0.85"}),
    )

    coverage = material_coverage(rules, PartContext(material="HT250"))

    assert coverage["mentioned"] == 2, "别名归一后 HT250 应算灰铸铁"
    assert coverage["with_numbers"] == 1, "只有带数值区间的算"


def test_unknown_material_reports_zero():
    coverage = material_coverage((make_rule("CR-0001"),), PartContext(material="45钢"))

    assert coverage == {"material": "45钢", "mentioned": 0, "with_numbers": 0}


def test_empty_material_reports_nothing():
    coverage = material_coverage((make_rule("CR-0095", materials=["灰铸铁"]),), PartContext())

    assert coverage == {"material": "", "mentioned": 0, "with_numbers": 0}


def test_chain_surfaces_it_in_rules_json_and_show(tmp_path):
    """端到端：这份信息要落进 `rules.json`，并在 `task show` 里说出来。"""
    from process_ai.statemachine import run_task, show_task
    from process_ai.task import TaskStore

    spec = tmp_path / "spec.json"
    spec.write_text(
        json.dumps(
            {
                "part_no": "TURN-AL-01",
                "material": "2024",
                "blank_diameter_mm": 52,
                "blank_length_mm": 120,
                "features": ["外圆", "端面"],
                "operation": "车削",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    rules = tmp_path / "rules.jsonl"
    rules.write_text(
        json.dumps(
            make_rule("CR-0071", materials=["铝"], parameters={"冷却": "高压"}).to_dict(),
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )

    store = TaskStore(tmp_path / "run")
    result = run_task(store, spec, rules_path=rules)
    payload = json.loads(
        (store.dir_for(result.task_id) / "rules.json").read_text(encoding="utf-8")
    )

    assert payload["material_coverage"]["with_numbers"] == 0
    assert "没有一条给具体切削参数" in show_task(store, result.task_id)
