"""双来源问答（阶段 3 验收 ②）的离线测试。

两侧都注入假件：**不加载向量模型、不依赖 `data/index`、不花钱**
（`data/` 在 `.gitignore` 里，CI 上没有）。
"""

from __future__ import annotations

import json
from pathlib import Path

from process_ai.craft_rules import RuleBase, load_rules
from rag.chunk import Chunk
from rag.dual_source import BOUNDARY, ask, build_context, main, render
from rag.retriever import SearchHit

RULE = {
    "rule_id": "CR-0001",
    "statement": "粗车后应留 0.3~0.5 mm 精车余量",
    "applies_to": {"materials": ["45钢"], "features": ["外圆"], "operations": ["粗车"]},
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

GENERIC = {
    "rule_id": "CR-0002",
    "statement": "车削时应避免使用长和/或薄的刀具",
    "applies_to": {"materials": [], "features": [], "operations": ["车削"]},
    "evidence": [
        {
            "source": "车削工艺/测试手册.pdf",
            "locator": "第 26 页",
            "quote": "避免在车削工序中使用长和/或薄的刀具。",
        }
    ],
    "origin": "extracted",
    "parameters": {},
    "note": "",
}


def write_rules(tmp_path: Path, *rows: dict) -> Path:
    """写一份规则文件，返回**路径**（CLI 需要路径，`ask` 需要 RuleBase）。"""
    path = tmp_path / "rules.jsonl"
    path.write_text(
        "\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n",
        encoding="utf-8",
    )
    return path


def rules_at(tmp_path: Path, *rows: dict) -> RuleBase:
    return RuleBase(load_rules(write_rules(tmp_path, *rows)))


class FakeRetriever:
    """只实现 `search`。"""

    def __init__(self, hits: list[SearchHit]):
        self._hits = hits

    def search(self, query: str, top_k: int = 8, **kwargs):
        return list(self._hits)[:top_k]


def make_hit(
    text: str = "论文原文片段，用于验证证据侧带出处。",
    locator: str = "第 3 页",
    source: str = "切削参数优化/某论文.pdf",
) -> SearchHit:
    chunk = Chunk.create(
        source_path=source,
        doc_type="pdf",
        locator=locator,
        start=0,
        end=1,
        text=text,
    )
    return SearchHit(chunk=chunk, score=0.0321)


def test_rules_side_filters_by_part_context(tmp_path):
    answer = ask(
        "45 钢外圆粗车留多少余量",
        rules=rules_at(tmp_path, RULE, GENERIC),
        retriever=FakeRetriever([make_hit()]),
        context=build_context(material="45钢", features=("外圆",), operation="粗车"),
    )

    ids = [hit.rule.rule_id for hit in answer.rules]
    assert ids == ["CR-0001"], (
        "只有材料+特征+工序全对上的那条才算命中；"
        "CR-0002 限定的工序是「车削」而不是「粗车」，不该被宽松匹配到"
    )


def test_rule_for_another_material_does_not_show_up(tmp_path):
    answer = ask(
        "铝合金外圆粗车",
        rules=rules_at(tmp_path, RULE),
        retriever=FakeRetriever([]),
        context=build_context(material="铝合金", features=("外圆",), operation="粗车"),
    )

    assert answer.rules == []
    assert "没覆盖到" in answer.rules_note, "规则没命中要说清是「库没覆盖」"


def test_rules_are_capped_and_the_rest_is_accounted_for(tmp_path):
    """通配规则也会命中，一口气十几条等于没答案；截断后必须交代去向。"""
    rows = [dict(GENERIC, rule_id=f"CR-90{index:02d}") for index in range(1, 7)]
    answer = ask(
        "车削刀具怎么选",
        rules=rules_at(tmp_path, *rows),
        retriever=FakeRetriever([]),
        context=build_context(operation="车削"),
        max_rules=2,
    )

    assert len(answer.rules) == 2, "最多列 max_rules 条"
    assert "另有" in answer.rules_note and "4 条" in answer.rules_note

    text = render(answer)
    assert "另有" in text, "截断说明要渲染出来，不能只留在字段里"


def test_evidence_side_keeps_citation(tmp_path):
    answer = ask(
        "刀具悬伸怎么控制",
        rules=rules_at(tmp_path, GENERIC),
        retriever=FakeRetriever([make_hit()]),
        context=build_context(operation="车削"),
    )

    assert answer.evidence
    text = json.dumps(answer.to_dict()["evidence"], ensure_ascii=False)
    assert "某论文.pdf" in text, "证据侧必须带文件"
    assert "第 3 页" in text, "证据侧必须带位置"


TABLE_CHUNK = (
    "每齿进给/  (mm/z)  轴向切深 /mm  径向切深 /mm   T1 1 273 40 0.2 0.7 0.6  "
    "T2 1 273 40 0.15 0.6 0.5   T3 1 273 40 0.1 0.5 0.4"
)

BIB_CHUNK = (
    "装工艺研究提供了有价值的参考。\n参考文献:\n"
    "［１］ 何永红, 齐乐华. 双转台五轴数控机床后置处理算法研究[ Ｊ] .制造技术与机床\n"
    "［２］ Ｊｕｒｅｔｚｋｏ Ｍ, Ｒｉｃｈｔｅｒ Ｅ. Ｇｅｏｍｅｔｒｉｃａｌ ｓｕｒｖｅｙ ｏｆ ｃｕｔｔｉｎｇ ｔｏｏｌｓ\n"
    "［３］ 李铁钢. 基于 Ｅｄｇｅｃａｍ 的五轴机床后处理开发\n"
)


def test_evidence_side_drops_table_and_bibliography_fragments(tmp_path):
    """实测（2026-11-09）：问"车不锈钢怎么定进给"，8 条证据里 3 条是牌号表/参数表。"""
    hits = [
        make_hit(TABLE_CHUNK, locator="第 27 页"),
        make_hit(BIB_CHUNK, locator="第 6 页"),
        make_hit("不锈钢加工时宜降低切削速度并加大冷却压力，以避免积屑瘤。", locator="第 11 页"),
    ]

    answer = ask(
        "车不锈钢外圆怎么定进给",
        rules=rules_at(tmp_path, GENERIC),
        retriever=FakeRetriever(hits),
        context=build_context(material="不锈钢", operation="车削"),
        top_k=3,
    )

    assert len(answer.evidence) == 1
    assert answer.evidence[0].chunk.locator == "第 11 页"
    assert "2 条" in answer.evidence_note
    assert "滤掉 2 条" in render(answer), "少给内容必须写在输出里"


def test_clean_evidence_carries_no_filter_note(tmp_path):
    answer = ask(
        "车削余量",
        rules=rules_at(tmp_path, GENERIC),
        retriever=FakeRetriever([make_hit()]),
        context=build_context(operation="车削"),
    )

    assert answer.evidence_note == ""


SHIM_RULE = dict(
    RULE,
    rule_id="CR-0076",
    statement="选用车螺纹刀垫时，角度应在 -2°至 4° 范围内",
    applies_to={"materials": [], "features": ["螺纹"], "operations": ["车削"]},
)

CODING_RULE = dict(
    RULE,
    rule_id="CR-0020",
    statement="车削螺纹时建议采用线段编程，以控制进给角度",
    applies_to={"materials": [], "features": ["螺纹"], "operations": ["车削"]},
)


def test_tie_is_broken_by_overlap_with_the_question(tmp_path):
    """同分时按编号排会让"命中了却看不见"——实测问"怎么选刀垫"时刀垫规则被挤出前 3。"""
    answer = ask(
        "车螺纹怎么选刀垫",
        rules=rules_at(tmp_path, CODING_RULE, SHIM_RULE),
        retriever=FakeRetriever([]),
        context=build_context(features=("螺纹",), operation="车削"),
    )

    assert [hit.rule.rule_id for hit in answer.rules] == ["CR-0076", "CR-0020"]


def test_overlap_never_beats_specificity(tmp_path):
    """提问里出现什么词，都不该让"只限工序"的通用规则压过"限定材料"的专门规则。"""
    generic = dict(
        GENERIC,
        rule_id="CR-0001",
        statement="刀垫刀垫刀垫，通用做法",
        applies_to={"materials": [], "features": [], "operations": ["车削"]},
    )
    material = dict(
        GENERIC,
        rule_id="CR-0071",
        statement="易粘刀材料适用高压冷却",
        applies_to={"materials": ["不锈钢"], "features": [], "operations": ["车削"]},
    )

    answer = ask(
        "刀垫怎么选",
        rules=rules_at(tmp_path, generic, material),
        retriever=FakeRetriever([]),
        context=build_context(material="不锈钢", operation="车削"),
    )

    assert answer.rules[0].rule.rule_id == "CR-0071", "具体度是第一位，词重合只在同分时起作用"


def test_render_puts_two_sources_apart_and_states_the_boundary(tmp_path):
    text = render(
        ask(
            "45 钢外圆粗车余量",
            rules=rules_at(tmp_path, RULE),
            retriever=FakeRetriever([make_hit()]),
            context=build_context(
                material="45钢", features=("外圆",), operation="粗车"
            ),
        )
    )

    assert "— 规则命中（1 条）—" in text
    assert "— 论文/手册证据（1 条）—" in text
    assert "车削工艺/测试手册.pdf:第 7 页" in text, "规则侧必须带出处"
    assert "切削参数优化/某论文.pdf:第 3 页" in text, "证据侧必须带出处"
    assert BOUNDARY in text
    assert "裁决权在工艺员" in text


def test_cli_prints_both_sources_without_touching_the_model(tmp_path, capsys):
    path = write_rules(tmp_path, RULE)

    code = main(
        [
            "--query",
            "45 钢外圆粗车余量",
            "--material",
            "45钢",
            "--feature",
            "外圆",
            "--operation",
            "粗车",
            "--rules",
            str(path),
        ],
        retriever=FakeRetriever([make_hit()]),
    )

    out = capsys.readouterr().out
    assert code == 0
    assert "规则命中" in out and "论文/手册证据" in out


def test_missing_rules_file_says_so(tmp_path, capsys):
    code = main(
        ["--query", "x", "--rules", str(tmp_path / "没有.jsonl")],
        retriever=FakeRetriever([]),
    )

    assert code == 2
    assert "规则库读不了" in capsys.readouterr().err


def test_json_output_is_machine_readable(tmp_path, capsys):
    path = write_rules(tmp_path, RULE)

    main(
        [
            "--query",
            "45 钢外圆粗车余量",
            "--material",
            "45钢",
            "--feature",
            "外圆",
            "--operation",
            "粗车",
            "--rules",
            str(path),
            "--json",
        ],
        retriever=FakeRetriever([make_hit()]),
    )

    payload = json.loads(capsys.readouterr().out)
    assert payload["rules"][0]["rule"]["rule_id"] == "CR-0001"
    assert payload["rules"][0]["rule"]["evidence"][0]["locator"] == "第 7 页"
    assert payload["boundary"] == BOUNDARY
    assert payload["context"]["material"] == "45钢"
