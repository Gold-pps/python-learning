"""结构化工艺规则库：**校验**与**过滤**（第五阶段 H3 第 1 步，全程离线 0 元）。

这一组钉的是"0 幻觉"里**机器能管的那一半**：

- 没有出处、摘录太短、出处与 origin 不匹配的规则，**进不了库**；
- 过滤时要能说清"为什么这条适用"（`hits`），否则"规则命中"就只是个数字；
- 演示数据不许伪装成论文（`demo/` 前缀这条硬规矩）。

机器管不了的另一半——"这条规则在专业上对不对"——只能靠人工抽核，见 README 的验收段。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from process_ai import (
    CraftRule,
    Evidence,
    PartContext,
    RuleBase,
    RuleSchemaError,
    load_rules,
)
from process_ai.craft_rules import main, render_match

SAMPLES = Path(__file__).resolve().parents[1] / "samples"
DEMO = SAMPLES / "craft_rules_demo.jsonl"

VALID = {
    "rule_id": "CR-9001",
    "statement": "粗车后应留精车余量，避免精车切不动",
    "applies_to": {"materials": ["45钢"]},
    "evidence": [
        {
            "source": "demo/演示语料.txt",
            "locator": "第 1 页",
            "quote": "（演示数据）粗车后一般留 0.3~0.5 mm 余量供精车切除",
        }
    ],
    "origin": "demo",
}


def write_rules(tmp_path: Path, *rows: dict) -> Path:
    path = tmp_path / "rules.jsonl"
    path.write_text(
        "\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n",
        encoding="utf-8",
    )
    return path


# ---- 加载与校验 ----


def test_demo_rulebase_loads_and_every_rule_has_a_citation():
    rules = load_rules(DEMO)

    assert len(rules) == 6
    for rule in rules:
        assert rule.origin == "demo"
        assert rule.evidence, "没有出处的规则不该进库"
        assert rule.citations[0].startswith("demo/"), "演示数据的出处要一眼能认出来"
        assert ":" in rule.citations[0]


def test_unknown_field_is_rejected_with_line_number(tmp_path):
    """`material` 写成单数会让过滤**永远不命中**，而文件看起来完全正常——必须报错。"""
    broken = dict(VALID, material=["45钢"])
    path = write_rules(tmp_path, VALID, broken)

    with pytest.raises(RuleSchemaError) as caught:
        load_rules(path)

    message = str(caught.value)
    assert "第 2 行" in message
    assert "material" in message


def test_rule_without_evidence_is_rejected(tmp_path):
    broken = {key: value for key, value in VALID.items() if key != "evidence"}

    with pytest.raises(RuleSchemaError, match="evidence 至少要有一条"):
        load_rules(write_rules(tmp_path, broken))


def test_evidence_without_quote_is_rejected(tmp_path):
    broken = dict(VALID, evidence=[{"source": "demo/a.txt", "locator": "第 1 页"}])

    with pytest.raises(RuleSchemaError, match="quote"):
        load_rules(write_rules(tmp_path, broken))


def test_too_short_quote_is_rejected(tmp_path):
    """四个字的"摘录"核不了任何东西，等于给规则发了一张有出处的通行证。"""
    broken = dict(
        VALID,
        evidence=[{"source": "demo/a.txt", "locator": "第 1 页", "quote": "留余量"}],
    )

    with pytest.raises(RuleSchemaError, match="至少要"):
        load_rules(write_rules(tmp_path, broken))


def test_bad_rule_id_is_rejected(tmp_path):
    broken = dict(VALID, rule_id="R-1")

    with pytest.raises(RuleSchemaError, match="CR-NNNN"):
        load_rules(write_rules(tmp_path, broken))


def test_duplicate_rule_id_points_at_both_lines(tmp_path):
    path = write_rules(tmp_path, VALID, VALID)

    with pytest.raises(RuleSchemaError, match="与第 1 行重复"):
        load_rules(path)


def test_demo_origin_may_not_disguise_itself_as_a_paper(tmp_path):
    broken = dict(
        VALID,
        evidence=[
            {
                "source": "刀具磨损监测/某论文.pdf",
                "locator": "第 3 页",
                "quote": "这里是一段足够长的摘录内容",
            }
        ],
    )

    with pytest.raises(RuleSchemaError, match="demo/"):
        load_rules(write_rules(tmp_path, broken))


def test_extracted_origin_may_not_point_at_demo_data(tmp_path):
    broken = dict(VALID, origin="extracted")

    with pytest.raises(RuleSchemaError, match="只能配 origin=demo"):
        load_rules(write_rules(tmp_path, broken))


def test_unknown_applies_to_key_is_rejected(tmp_path):
    broken = dict(VALID, applies_to={"material": ["45钢"]})

    with pytest.raises(RuleSchemaError, match="material"):
        load_rules(write_rules(tmp_path, broken))


def test_broken_json_and_empty_files_are_rejected(tmp_path):
    bad = tmp_path / "bad.jsonl"
    bad.write_text("{这不是 json\n", encoding="utf-8")
    with pytest.raises(RuleSchemaError, match="不是合法 JSON"):
        load_rules(bad)

    empty = tmp_path / "empty.jsonl"
    empty.write_text("\n\n", encoding="utf-8")
    with pytest.raises(RuleSchemaError, match="空"):
        load_rules(empty)


# ---- 过滤 ----


def test_material_matching_tolerates_spacing_and_suffix():
    """`45钢` / `45 钢` 是同一个材料；严格相等会让规则"有却不命中"。"""
    base = RuleBase.load(DEMO)

    for material in ("45钢", "45 钢", "４５钢"):
        matched = {
            hit.rule.rule_id
            for hit in base.match(
                PartContext(material=material, features=("外圆",), operation="粗车")
            )
        }
        assert "CR-0001" in matched, material


def test_rule_limited_by_material_does_not_match_another_material():
    base = RuleBase.load(DEMO)

    matched = [
        hit.rule.rule_id
        for hit in base.match(PartContext(material="铝合金", operation="精车"))
    ]

    assert "CR-0001" not in matched, "45 钢的余量规则不该套到铝合金上"
    assert "CR-0006" in matched


def test_missing_context_does_not_silently_match_a_constrained_rule(tmp_path):
    """规则限定了材料，而零件没给材料 → **不命中**，不猜。"""
    base = RuleBase(load_rules(write_rules(tmp_path, VALID)))

    assert base.match(PartContext()) == []


def test_unconstrained_rule_matches_everything(tmp_path):
    wildcard = {
        "rule_id": "CR-9002",
        "statement": "任何车削工序前都应确认毛坯余量足够",
        "applies_to": {},
        "evidence": [
            {
                "source": "demo/演示语料.txt",
                "locator": "第 2 页",
                "quote": "（演示数据）毛坯余量不足时无法通过车削修正尺寸",
            }
        ],
        "origin": "demo",
    }
    base = RuleBase.load(write_rules(tmp_path, wildcard))

    hits = base.match(PartContext(material="钛合金"))

    assert len(hits) == 1
    assert hits[0].hits == (), "无条件的规则不该编造命中理由"


def test_more_specific_rule_sorts_first():
    """命中维度多的排前面：先看"材料+特征+工序都对上"的那条，再看泛的。"""
    base = RuleBase.load(DEMO)

    hits = base.match(
        PartContext(material="45钢", features=("外圆",), operation="粗车")
    )
    ids = [hit.rule.rule_id for hit in hits]

    assert ids[:2] == ["CR-0001", "CR-0002"], ids
    assert hits[0].specificity > hits[1].specificity


def test_hits_explain_which_dimension_matched():
    """`hits` 是给人看的理由——没有它，"规则命中"就只是个数字。"""
    base = RuleBase.load(DEMO)

    hit = base.match(
        PartContext(material="45钢", features=("外圆",), operation="粗车")
    )[0]

    assert any("材料" in item for item in hit.hits)
    assert any("特征" in item for item in hit.hits)
    assert any("工序" in item for item in hit.hits)
    text = render_match(hit)
    assert "依据：" in text and "demo/" in text


# ---- 命令行 ----


def test_cli_prints_matches_with_citations(capsys):
    code = main(
        [
            "--file",
            str(DEMO),
            "--material",
            "45钢",
            "--feature",
            "外圆",
            "--operation",
            "粗车",
        ]
    )

    out = capsys.readouterr().out
    assert code == 0
    assert "命中 2 条" in out, out
    assert "[CR-0001]" in out
    assert "依据：demo/" in out


def test_cli_json_is_machine_readable(capsys):
    code = main(
        ["--file", str(DEMO), "--material", "铝合金", "--operation", "精车", "--json"]
    )

    payload = json.loads(capsys.readouterr().out)
    assert code == 0
    assert payload["total"] == 6
    assert payload["matched"] == len(payload["rules"])
    assert all(
        {"rule_id", "hits", "evidence"} <= set(rule) for rule in payload["rules"]
    )


def test_cli_list_shows_every_rule(capsys):
    assert main(["--file", str(DEMO), "--list"]) == 0

    out = capsys.readouterr().out
    assert "共 6 条，命中 6 条" in out


def test_cli_rejects_a_broken_rule_file(tmp_path, capsys):
    broken = dict(VALID, rule_id="bad")
    path = write_rules(tmp_path, broken)

    assert main(["--file", str(path)]) == 2
    assert "第 1 行" in capsys.readouterr().err


def make_rule(
    rule_id, *, operations, features=(), materials=(), tools=(), parameters=None
):
    return CraftRule(
        rule_id=rule_id,
        statement="这是一条足够长的一句话结论",
        applies_to={
            "operations": tuple(operations),
            "features": tuple(features),
            "materials": tuple(materials),
            "tools": tuple(tools),
        },
        evidence=(
            Evidence(
                source="demo/演示语料.txt",
                locator="第 1 页",
                quote="（演示数据）这段摘录足够长，能通过长度下限",
            ),
        ),
        origin="demo",
        parameters=dict(parameters or {}),
    )


def test_material_scoped_rule_outranks_a_generic_one():
    """库里 48 条规则都是「工序：车削」，只按命中条数打分会让材料规则被埋掉。"""
    generic = make_rule("CR-0001", operations=["车削"])
    material = make_rule("CR-0071", operations=["车削"], materials=["不锈钢"])
    base = RuleBase((generic, material))

    matched = base.match(PartContext(material="不锈钢", operation="车削"))

    assert [hit.rule.rule_id for hit in matched] == ["CR-0071", "CR-0001"], (
        "限定材料的那条更贴题，必须排前面"
    )


def test_feature_containment_is_one_way():
    """特征包含是**单向**的：规则侧必须落在零件侧里面。

    2026-11-09 曾把双向包含当成设计（"漏召回比排序靠后更糟"）。实测（2026-11-29）
    这个取舍错了：圆环零件只有「端面」，却命中了 4 条「端面切槽」规则——
    零件根本没有槽，那不是漏召回，是**误召回**，而误召回会被当成"这条对我适用"。

    正确方向：零件有「端面切槽」时，「端面」规则该命中（切槽件也要做端面）；反过来不该。
    """
    generic = make_rule("CR-0001", operations=["车削"])
    face_groove = make_rule("CR-0010", operations=["车削"], features=["端面切槽"])
    base = RuleBase((face_groove, generic))

    plain = base.match(PartContext(features=("外圆", "端面"), operation="车削"))
    grooved = base.match(PartContext(features=("外圆", "端面切槽"), operation="车削"))

    assert [hit.rule.rule_id for hit in plain] == ["CR-0001"], (
        "只有端面时不该命中端面切槽规则"
    )
    assert "CR-0010" in [hit.rule.rule_id for hit in grooved], (
        "真的端面切槽零件当然要命中——这是方向相反的那一半"
    )


def test_tool_dimension_separates_two_opposite_rules():
    """`CR-0028` 与 `CR-0082` 的结论相反，差别只在刀片类型。

    加 `tools` 之前，这两条只能靠 `note` 里的自然语言提醒"前提是全齿形刀片"，
    机器无从区分——同一个零件问下去，两条都会命中。
    """
    full_form = make_rule(
        "CR-0028", operations=["车螺纹"], features=["螺纹"], tools=["全齿形刀片"]
    )
    v_type = make_rule(
        "CR-0082", operations=["车螺纹"], features=["螺纹"], tools=["V型刀片"]
    )
    base = RuleBase((full_form, v_type))

    with_full_form = base.match(
        PartContext(features=("螺纹",), operation="车螺纹", tool="全齿形刀片")
    )
    with_v_type = base.match(PartContext(features=("螺纹",), operation="车螺纹", tool="V型刀片"))
    without_tool = base.match(PartContext(features=("螺纹",), operation="车螺纹"))

    assert [hit.rule.rule_id for hit in with_full_form] == ["CR-0028"]
    assert [hit.rule.rule_id for hit in with_v_type] == ["CR-0082"]
    assert without_tool == [], "没说刀具就两条都不命中——不猜，这正是它俩能共存的前提"


def test_two_spellings_of_the_same_insert_are_merged():
    """「全齿形刀片」与「全牙型刀片」是同一类刀片（full form / full profile）。

    实测（2026-11-27）：不归一的话，查「全齿形」只出 0028、查「全牙型」只出 0081——
    同一个零件被拆成两套答案，而这两条恰好都是"螺纹前留多少余量"。
    """
    full_form = make_rule(
        "CR-0029", operations=["车削"], features=["螺纹"], tools=["全齿形刀片"]
    )
    full_profile = make_rule(
        "CR-0081", operations=["车削"], features=["螺纹"], tools=["全牙型刀片"]
    )
    base = RuleBase((full_form, full_profile))

    def ids(tool: str) -> list[str]:
        return [
            hit.rule.rule_id
            for hit in base.match(
                PartContext(features=("螺纹",), operation="车削", tool=tool)
            )
        ]

    assert ids("全齿形刀片") == ["CR-0029", "CR-0081"]
    assert ids("全牙型刀片") == ["CR-0029", "CR-0081"], "两种叫法必须给出同一组答案"
    assert ids("全齿形") == ["CR-0029", "CR-0081"], "简称也要归一"


def test_unknown_tool_name_does_not_match_a_named_one():
    """没进词表的型号不能被硬塞进某一类：宁可少召回，不要假命中。"""
    rule = make_rule("CR-0029", operations=["车削"], tools=["全齿形刀片"])

    matched = RuleBase((rule,)).match(PartContext(operation="车削", tool="CoroCut QD"))

    assert matched == []


def test_tool_scoped_rule_outranks_a_generic_one():
    generic = make_rule("CR-0001", operations=["车螺纹"])
    scoped = make_rule("CR-0099", operations=["车螺纹"], tools=["全齿形刀片"])

    matched = RuleBase((generic, scoped)).match(
        PartContext(operation="车螺纹", tool="全齿形刀片")
    )

    assert [hit.rule.rule_id for hit in matched] == ["CR-0099", "CR-0001"], (
        "限定了刀具的那条更贴题"
    )


def test_conflict_grouping_needs_same_scene_and_same_parameter():
    """只按"同场景"分组会把所有车削规则串成一组，等于没信息；要再加"同参数"。"""
    from process_ai.craft_rules import shares_parameters

    general_ap = make_rule("CR-9001", operations=["车削"], parameters={"ap": "≤2/3*RE"})
    groove_ap = make_rule(
        "CR-9002", operations=["车削"], features=["切槽"], parameters={"ap": ">RE"}
    )
    radius = make_rule("CR-9003", operations=["车削"], parameters={"RE": "尽可能大"})
    milling = make_rule("CR-9004", operations=["铣削"], parameters={"ap": "取低值"})

    assert shares_parameters(general_ap, groove_ap) is True, (
        "同参数 ap，场景相通（一方通配）"
    )
    assert shares_parameters(general_ap, radius) is False, "参数不同，不算潜在冲突"
    assert shares_parameters(general_ap, milling) is False, "工序不同"

    groups = RuleBase((general_ap, groove_ap, radius, milling)).conflict_groups()

    assert len(groups) == 1
    assert {rule.rule_id for rule in groups[0]} == {"CR-9001", "CR-9002"}


def test_check_cli_lists_conflict_groups(tmp_path, capsys):
    import json

    rows = []
    for rule in (
        make_rule("CR-9001", operations=["车削"], parameters={"ap": "≤2/3*RE"}),
        make_rule(
            "CR-9002", operations=["车削"], features=["切槽"], parameters={"ap": ">RE"}
        ),
    ):
        rows.append(json.dumps(rule.to_dict(), ensure_ascii=False))
    path = tmp_path / "rules.jsonl"
    path.write_text("\n".join(rows) + "\n", encoding="utf-8")

    assert main(["--file", str(path), "--check"]) == 0

    out = capsys.readouterr().out
    assert "同场景 + 同参数" in out
    assert "CR-9001" in out and "CR-9002" in out
    assert "不判断孰对孰错" in out


def test_rule_is_immutable_and_serialisable():
    rule = load_rules(DEMO)[0]

    assert isinstance(rule, CraftRule)
    with pytest.raises(AttributeError):  # frozen dataclass：改字段就是 AttributeError
        rule.statement = "改不了"  # type: ignore[misc]
    assert rule.to_dict()["rule_id"] == rule.rule_id
