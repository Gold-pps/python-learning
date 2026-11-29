"""工艺规则抽取器（第五阶段 H3 第 2 步）——**全部离线，一次模型都不调**。

这一组的重点是"丢得对不对"，不是"抽得好不好"：

- 模型给了一段**改写过的**摘录 → 必须丢（这是幻觉最常出现的形状）；
- 摘录带省略号 → 必须丢（那是概括，不是复制）；
- 少给了一列 `applies_to`、或多给了一个字符串 → 收敛成列表，不许按字符拆开；
- 抽出来的东西**必须能被 `process_ai.craft_rules` 读进去**（跨包契约，T43 的形状）。

真跑（花钱）由使用者执行，本文件不联网。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from process_ai import load_rules
from rag.chunk import Chunk
from rag.craft_extract import (
    DEFAULT_OUT,
    MAX_LIMIT,
    SNIPPET_CHARS,
    build_prompt,
    check_writable,
    chunk_looks_like_table,
    coverage,
    dedupe_hits,
    existing_statements,
    extract,
    extracted_citations,
    looks_like_bibliography,
    main,
    next_rule_number,
    parse_extraction,
    quote_is_verbatim,
    render_coverage,
    table_suspect,
    unsupported_numbers,
)
from rag.retriever import SearchHit

TEXT = (
    "粗车工序完成后应保留 0.3~0.5 mm 的余量，供后续精车工序切除。"
    "余量过小无法修正前道工序的形位误差，余量过大则增加精车切削时间。"
)


def make_hit(
    text: str = TEXT, source: str = "车削工艺/某论文.pdf", locator: str = "第 12 页"
):
    chunk = Chunk.create(
        source_path=source,
        doc_type="pdf",
        locator=locator,
        start=12,
        end=12,
        text=text,
    )
    return SearchHit(chunk=chunk, score=1.0)


def rule_payload(**overrides) -> dict:
    payload = {
        "statement": "粗车后保留 0.3~0.5 mm 余量供精车切除",
        "applies_to": {"materials": [], "features": ["外圆"], "operations": ["粗车"]},
        "quote": "粗车工序完成后应保留 0.3~0.5 mm 的余量",
        "parameters": {"余量_mm": [0.3, 0.5]},
    }
    payload.update(overrides)
    return {"rules": [payload]}


STORED_RULE = {
    "rule_id": "CR-0001",
    "statement": "粗车后保留 0.3~0.5 mm 余量供精车切除",
    "applies_to": {"materials": [], "features": ["外圆"], "operations": ["粗车"]},
    "evidence": [
        {
            "source": "车削工艺/某论文.pdf",
            "locator": "第 12 页",
            "quote": "粗车工序完成后应保留 0.3~0.5 mm 的余量",
        }
    ],
    "origin": "extracted",
    "parameters": {"余量_mm": [0.3, 0.5]},
    "note": "",
}
"""落盘格式的一条规则（`evidence` 是抽取器补的，不在模型回复里）。"""


def reply(payload: dict) -> str:
    return json.dumps(payload, ensure_ascii=False)


def fake_call(payload: dict, usage: dict | None = None):
    usage = usage or {
        "prompt_tokens": 1000,
        "completion_tokens": 200,
        "cached_tokens": 0,
    }

    def call(_prompt: str) -> tuple[str, dict]:
        return reply(payload), usage

    return call


def explode(_prompt: str):
    raise AssertionError("这一步不该调模型（dry-run 必须是真 dry-run）")


class FakeRetriever:
    """只实现 `search`，够 CLI 用（真检索器要加载向量模型）。"""

    def __init__(self, hits):
        self._hits = hits

    def search(self, query: str, top_k: int = 8, **kwargs):
        return list(self._hits)[:top_k]


# ---- 提示词与解析 ----


def test_prompt_carries_source_locator_and_truncated_text():
    # 结尾放一个**唯一标记**：重复文本用"子串是否存在"判断不出截断（周期串处处匹配）
    long_text = TEXT * 20 + "【结尾标记-不该出现】"
    prompt = build_prompt(make_hit(long_text))

    assert "车削工艺/某论文.pdf" in prompt
    assert "第 12 页" in prompt
    assert TEXT in prompt
    # 断言"正文被截断"，而不是"总长度小于某个数"——后者会随提示词增删而反复失效
    assert "【结尾标记-不该出现】" not in prompt, "超长片段必须截断（那是真金白银）"


def test_prompt_draws_the_line_between_a_rule_and_a_research_summary():
    """首轮抽出来的两条都是"某文献用了什么方法"——那是研究现状，不是工艺规则。

    提示词里必须给出反例，否则模型会把"描述别人做了什么"当成"该怎么加工"。
    """
    prompt = build_prompt(make_hit())

    assert "研究现状描述" in prompt
    assert "随机森林" in prompt, "反例要具体到能被认出来"
    assert "粗车后应留 0.3~0.5 mm 余量" in prompt, "正例也要给"


def test_scope_switch_changes_the_instruction_but_not_the_rest():
    """默认只抽车削；`all` 放开工序，但要求**如实标注**——两件事不能悄悄换。"""
    turning = build_prompt(make_hit())
    everything = build_prompt(make_hit(), scope="all")

    assert "只抽数控车削" in turning
    assert "只抽数控车削" not in everything
    assert "如实写清" in everything and "铣削" in everything
    assert "粗车后应留 0.3~0.5 mm 余量" in everything, "正例两种范围都要在"


def test_scope_reaches_the_model_call():
    seen: list[str] = []

    def spy(prompt: str):
        seen.append(prompt)
        return reply({"rules": []}), {}

    extract([make_hit()], call=spy, scope="all")

    assert seen and "如实写清" in seen[0]


def test_prompt_keeps_the_fixed_instructions_first():
    """指令在前、内容在后：DeepSeek 的前缀缓存按前缀命中，顺序反了就省不到钱。"""
    prompt = build_prompt(make_hit())

    assert prompt.index("你是工艺知识抽取器") < prompt.index("粗车工序")


@pytest.mark.parametrize(
    "raw",
    [
        reply(rule_payload()),
        "```json\n" + reply(rule_payload()) + "\n```",
        "  \n" + reply(rule_payload()) + "\n  ",
    ],
)
def test_parse_accepts_fenced_and_padded_json(raw):
    items = parse_extraction(raw)

    assert items is not None and len(items) == 1
    assert items[0]["quote"].startswith("粗车工序")


@pytest.mark.parametrize(
    "raw",
    [
        "不是 json",
        '{"rules": "不是列表"}',
        '{"rules": [{"statement": "太短"}]}',
        '{"rules": [{"statement": "一句话结论够长了", "applies_to": "45钢"}]}',
        '{"ranking": []}',
    ],
)
def test_parse_rejects_anything_off_schema(raw):
    """不做"猜 JSON"式修补：修补会把"模型没听懂"伪装成"抽取成功"。"""
    assert parse_extraction(raw) is None


# ---- 摘录核对 ----


def test_verbatim_quote_passes_including_whitespace_differences():
    assert quote_is_verbatim("粗车工序完成后应保留 0.3~0.5 mm 的余量", TEXT)
    assert quote_is_verbatim("粗车工序完成后应保留0.3~0.5mm的余量", TEXT), (
        "PDF 抽出来的空格不可靠"
    )


@pytest.mark.parametrize(
    "quote",
    [
        "粗车后应留 0.3~0.5 mm 余量",  # 改写过的（这就是幻觉的形状）
        "粗车工序完成后应保留 0.3~0.5 mm 的余量…",  # 省略号 = 概括
        "粗车工序完成后应保留 0.3~0.5 mm 的余量...",
        "",
    ],
)
def test_non_verbatim_quotes_are_rejected(quote):
    assert quote_is_verbatim(quote, TEXT) is False


# ---- 抽取流程 ----


def test_good_extraction_is_kept_with_citation_and_id():
    result = extract([make_hit()], call=fake_call(rule_payload()))

    assert result.calls == 1
    assert len(result.rules) == 1
    rule = result.rules[0]
    assert rule["rule_id"] == "CR-0001"
    assert rule["origin"] == "extracted"
    assert rule["evidence"][0] == {
        "source": "车削工艺/某论文.pdf",
        "locator": "第 12 页",
        "quote": "粗车工序完成后应保留 0.3~0.5 mm 的余量",
    }


def test_fabricated_quote_is_dropped_and_counted():
    payload = rule_payload(quote="粗车后一律留 1 mm 余量，这是行业通行做法")
    result = extract([make_hit()], call=fake_call(payload))

    assert result.rules == []
    assert len(result.rejected) == 1
    assert "找不到" in result.rejected[0].reason


def test_experiment_switch_lets_unverified_quotes_through():
    """`--no-quote-check` 是**实验开关**：关掉后编造的摘录不再被丢。

    它存在的理由：对照实验要单独测量"逐字约束"的价值。默认关闭时行为不变
    （上一条测试仍在钉这一点），只有显式传 `enforce_quote=False` 才放宽。
    """
    payload = rule_payload(quote="粗车后一律留 1 mm 余量，这是行业通行做法")

    result = extract([make_hit()], call=fake_call(payload), enforce_quote=False)

    assert len(result.rules) == 1, "关掉校验后应当留下（供人工核，不是自动入库）"
    assert result.rejected == []


def test_snippet_chars_reaches_the_prompt():
    """送多少原文是被测变量，必须真的传进提示词——传不进去，对照实验就是假的。"""
    long_hit = make_hit(text=TEXT * 12)
    seen: list[str] = []

    def spy(prompt):
        seen.append(prompt)
        return reply({"rules": []})

    extract([long_hit], call=spy, snippet_chars=120)

    assert len(seen[0]) < len(build_prompt(long_hit)), "截短必须生效"
    assert TEXT[:20] in seen[0], "截短不能把原文开头截掉"


def test_one_failing_chunk_does_not_kill_the_batch():
    calls = {"n": 0}

    def flaky(_prompt):
        calls["n"] += 1
        if calls["n"] == 1:
            raise TimeoutError("模拟超时")
        return reply(rule_payload()), {"prompt_tokens": 800, "completion_tokens": 100}

    result = extract([make_hit(), make_hit(locator="第 13 页")], call=flaky)

    assert len(result.rules) == 1
    assert result.calls == 1
    assert "调用失败" in result.rejected[0].reason


def test_empty_rules_is_a_legal_answer_not_a_failure():
    result = extract([make_hit()], call=fake_call({"rules": []}))

    assert result.rules == []
    assert result.empty_chunks == 1
    assert result.rejected == [], "「没有可抽的规则」不该被记成丢弃"


def test_duplicate_statement_across_chunks_is_deduped():
    call = fake_call(rule_payload())
    result = extract([make_hit(), make_hit(locator="第 13 页")], call=call)

    assert len(result.rules) == 1
    assert "重复" in result.rejected[0].reason


def test_scalar_applies_to_value_is_wrapped_not_split_into_characters():
    """模型常把 `["45钢"]` 写成 `"45钢"`；按字符遍历会得到「材料：4、5、钢」。"""
    payload = rule_payload(applies_to={"materials": "45钢", "operations": "粗车"})
    result = extract([make_hit()], call=fake_call(payload))

    assert result.rules[0]["applies_to"]["materials"] == ["45钢"]
    assert result.rules[0]["applies_to"]["operations"] == ["粗车"]


def test_same_citation_is_only_paid_for_once():
    """首轮实测：同一页出现两次，付了两次钱、两次被截断（8 次调用白花 2 次）。"""
    hits = [
        make_hit(locator="第 8 页"),
        make_hit(text="另一段不同内容，长度也够用。", locator="第 8 页"),
        make_hit(locator="第 9 页"),
    ]

    unique = dedupe_hits(hits)

    assert len(unique) == 2
    assert unique[0].chunk.text == TEXT, "保留先出现的那条"


TABLE_CHUNK = (
    "每齿进给/  (mm/z)  轴向切深 /mm  径向切深 /mm   T1 1 273 40 0.2 0.7 0.6  "
    "T2 1 273 40 0.15 0.6 0.5   T3 1 273 40 0.1 0.5 0.4"
)


GRADE_TABLE = (
    "25 ISO P M K N S H "
    + " ".join(["GC1125 GC1135 GC4315 GC4325 GC4235"] * 6)
    + " 说明：以下牌号按工件材料与工序选取，粗加工优先选韧性好的牌号，"
    "精加工优先选耐磨性好的牌号，具体数值参见样本第 5 页的表格。"
)


def test_grade_table_is_caught_by_the_letter_ratio_rule():
    """刀片牌号表空格率不高（3.8%），旧判据漏了——实测它混进了 dual_source 的证据侧。"""
    assert GRADE_TABLE.count(" ") / len(GRADE_TABLE) < 0.18, "空格率确实拦不住它"
    assert chunk_looks_like_table(GRADE_TABLE) is True


def test_pure_english_prose_is_not_mistaken_for_a_table():
    """纯英文手册汉字≈0，字母必然多于汉字——不加"汉字 ≥ 40"就会把整份英文资料误杀。"""
    english = (
        "Heat resistant super alloys are typically machined with carbide grades "
        "that combine high hot hardness with good edge toughness, and coolant "
        "pressure should be increased to control chip formation."
    )

    assert chunk_looks_like_table(english) is False


def test_chinese_prose_with_some_latin_words_is_kept():
    mixed = (
        "不锈钢加工时宜降低切削速度，并使用高压冷却（HP）抑制积屑瘤；"
        "刀片选 GC1125 这类韧性牌号，进给量不宜过大，避免振动与表面质量下降。"
    )

    assert chunk_looks_like_table(mixed) is False


def test_chunk_prefilter_separates_table_dumps_from_prose():
    assert chunk_looks_like_table(TABLE_CHUNK) is True
    assert chunk_looks_like_table(TEXT) is False, "正常中文段落里几乎没有空格"
    assert chunk_looks_like_table("太短了") is False, "短片段豁免，避免误杀"


def test_table_candidates_are_never_sent_to_the_model(capsys):
    """表格段在**花钱之前**剔掉：送进去只能换来"逐字通过、人读不了"的摘录。"""
    prompts: list[str] = []

    def spy(prompt: str):
        prompts.append(prompt)
        return reply({"rules": []}), {}

    code = main(
        ["--yes", "--out", "-", "--limit", "4"],
        retriever=FakeRetriever(
            [make_hit(TABLE_CHUNK, locator="第 3 页"), make_hit(locator="第 12 页")]
        ),
        call=spy,
    )

    out = capsys.readouterr().out
    assert code == 1, "一条都没抽到"
    assert len(prompts) == 1, "表格那段不该被送去花钱"
    assert "表格型跳过 1 条" in out


def test_no_skip_tables_sends_everything(capsys):
    prompts: list[str] = []

    def spy(prompt: str):
        prompts.append(prompt)
        return reply({"rules": []}), {}

    main(
        ["--yes", "--out", "-", "--limit", "4", "--no-skip-tables"],
        retriever=FakeRetriever(
            [make_hit(TABLE_CHUNK, locator="第 3 页"), make_hit(locator="第 12 页")]
        ),
        call=spy,
    )

    assert len(prompts) == 2


BIB_CHUNK = (
    "装工艺研究提供了有价值的参考。\n参考文献:\n"
    "［１］ 何永红, 齐乐华. 双转台五轴数控机床后置处理算法研究[ Ｊ] .制造技术与机床\n"
    "［２］ Ｊｕｒｅｔｚｋｏ Ｍ, Ｒｉｃｈｔｅｒ Ｅ. Ｇｅｏｍｅｔｒｉｃａｌ ｓｕｒｖｅｙ ｏｆ ｃｕｔｔｉｎｇ ｔｏｏｌｓ\n"
    "［３］ 李铁钢. 基于 Ｅｄｇｅｃａｍ 的五轴机床后处理开发\n"
)


def test_extracted_citations_reads_evidence_pairs(tmp_path):
    path = tmp_path / "rules.jsonl"
    path.write_text(
        json.dumps(STORED_RULE, ensure_ascii=False) + "\n" + "不是 JSON 的坏行\n",
        encoding="utf-8",
    )

    assert extracted_citations(path) == {("车削工艺/某论文.pdf", "第 12 页")}
    assert extracted_citations(tmp_path / "不存在.jsonl") == set()


def test_already_extracted_page_is_not_paid_for_twice(tmp_path, capsys):
    """同一页会被反复检索到；第二轮之后就该跳过，除非显式加 `--include-extracted`。"""
    out = tmp_path / "rules.jsonl"
    out.write_text(json.dumps(STORED_RULE, ensure_ascii=False) + "\n", encoding="utf-8")
    prompts: list[str] = []

    def spy(prompt: str):
        prompts.append(prompt)
        return reply({"rules": []}), {}

    main(
        ["--yes", "--out", str(out), "--limit", "4"],
        retriever=FakeRetriever([make_hit(locator="第 12 页")]),
        call=spy,
    )

    printed = capsys.readouterr().out
    assert prompts == [], "已经抽过的那一页不该再送进模型"
    assert "已抽过跳过 1 条" in printed


def test_include_extracted_flag_lets_it_pay_again(tmp_path):
    out = tmp_path / "rules.jsonl"
    out.write_text(json.dumps(STORED_RULE, ensure_ascii=False) + "\n", encoding="utf-8")
    prompts: list[str] = []

    def spy(prompt: str):
        prompts.append(prompt)
        return reply({"rules": []}), {}

    main(
        ["--yes", "--out", str(out), "--limit", "4", "--include-extracted"],
        retriever=FakeRetriever([make_hit(locator="第 12 页")]),
        call=spy,
    )

    assert len(prompts) == 1


def test_bibliography_prefilter_requires_the_heading_not_just_numbers():
    """只认「参考文献标题 + ≥3 条编号」：正文里的 `[1]` 引用不能被误杀。"""
    assert looks_like_bibliography(BIB_CHUNK) is True
    assert (
        looks_like_bibliography(
            "文献[1]提出…[2]认为…[3]指出…[4]补充…这些都属于正文引用。"
        )
        is False
    )
    assert looks_like_bibliography(TEXT) is False


def test_bibliography_page_is_skipped_before_paying(capsys):
    """书目页会被当成"某文提出…"骗过模型，花一次调用换来一条假规则。"""
    prompts: list[str] = []

    def spy(prompt: str):
        prompts.append(prompt)
        return reply({"rules": []}), {}

    main(
        ["--yes", "--out", "-", "--limit", "4"],
        retriever=FakeRetriever(
            [make_hit(BIB_CHUNK, locator="第 6 页"), make_hit(locator="第 12 页")]
        ),
        call=spy,
    )

    out = capsys.readouterr().out
    assert len(prompts) == 1, "书目页不该被送去花钱"
    assert "书目页跳过 1 条" in out


def test_coverage_separates_rule_like_from_mandate_like():
    """`像规则` 是上界（含数字即可），`带指令` 才接近"能用"——两列必须分开。"""
    hits = [
        make_hit("粗车后应留 0.3~0.5 mm 余量，进给量取 0.2 mm/r。", source="甲/a.pdf"),
        make_hit("模型 R²=0.899，RMSE=0.1302，粗糙度预测精度更高。", source="甲/b.pdf"),
        make_hit(TABLE_CHUNK, source="乙/c.pdf", locator="第 3 页"),
    ]

    rows = {row.topic: row for row in coverage(hits)}

    assert rows["甲"].candidates == 2
    assert rows["甲"].rule_like == 2, "两句都含工艺词+数字"
    assert rows["甲"].mandate_like == 1, "只有第一句带「应」"
    assert rows["乙"].table_skipped == 1
    assert rows["乙"].usable == 0
    assert "带指令" in render_coverage(list(rows.values()))


def test_coverage_says_when_the_corpus_has_nothing():
    hits = [make_hit("本文提出一种新的特征提取方法。", source="甲/a.pdf")]
    text = render_coverage(coverage(hits))

    assert "该补资料" in text, "没什么可抽的时候必须直说，别让人继续换查询词"


def test_coverage_mode_never_calls_the_model(capsys):
    code = main(
        ["--coverage"],
        retriever=FakeRetriever([make_hit()]),
        call=explode,
    )

    out = capsys.readouterr().out
    assert code == 0
    assert "子主题" in out
    assert "不花钱" in out


def test_statement_numbers_must_come_from_the_quote():
    """`statement` 里的数值必须能在摘录里找到——**逐字核对挡不住这一类**。"""
    assert unsupported_numbers("切槽 ap 取 0.5–1.0 mm", "深度为0.5–1.0 mm") == []
    # 摘录只有 mm，statement 补了英寸换算 → 抓出来
    assert unsupported_numbers(
        "切槽 ap 取 0.5–1.0 mm（0.02–0.04 英寸）", "深度为0.5–1.0 mm"
    ) == ["0.02", "0.04"]
    # 0.50 与 0.5 是同一个数，不该误报
    assert unsupported_numbers("取 0.50 mm", "深度为0.5") == []


def test_rule_with_invented_numbers_is_dropped():
    quote = "推荐的轴向和径向切削深度为0.5–1.0 mm"
    payload = rule_payload(
        statement="切槽 ap 取 0.5–1.0 mm（0.02–0.04 英寸）",
        quote=quote,
    )

    result = extract([make_hit(quote + "（其余为正文）")], call=fake_call(payload))

    assert result.rules == []
    assert "不在摘录中" in result.rejected[0].reason


def test_multiple_queries_are_merged_then_deduped(capsys):
    """中英文各一条是必需操作：中文查询永远把英文手册排在候选之外（实测三次）。"""
    calls: list[str] = []
    english = make_hit(locator="第 12 页", source="车削工艺/英文手册.pdf")
    chinese = make_hit(locator="第 1 页", source="车削工艺/中文指南.pdf")

    class SpyRetriever:
        def search(self, query, top_k=8, **kwargs):
            calls.append(query)
            return {"中文查询": [chinese], "english query": [english, chinese]}[query]

    main(
        [
            "--yes",
            "--out",
            "-",
            "--limit",
            "4",
            "--query",
            "中文查询",
            "--query",
            "english query",
        ],
        retriever=SpyRetriever(),
        call=explode,
    )

    out = capsys.readouterr().out
    assert calls == ["中文查询", "english query"], "每个检索式都要真查一遍"
    assert "中文查询 ｜ english query" in out
    assert "重复去掉 1 条" in out, "跨检索式命中的同一页只付一次钱"


def test_table_like_quote_is_flagged_but_not_dropped():
    """表格碎片**只标不拦**：用表面特征判"好不好读"会误杀好规则（T38/T42 的教训）。"""
    junk = "Pu S等 [39] 车削 v、 f、 ap 能耗、加工 时间 多目标教学优化 算法"
    hit = make_hit(junk + "后面还有正文，凑够长度以通过逐字核对。")
    # statement 里不能有数值：摘录是表格碎片，任何数值都会被动过的那道闸门拦下
    payload = rule_payload(
        statement="车削参数优化采用多目标教学优化算法求解", quote=junk
    )

    result = extract([hit], call=fake_call(payload))

    assert table_suspect(junk) is True
    assert len(result.rules) == 1, "不许因为「读着不像话」就丢数据"
    assert result.suspect_quotes == 1
    assert "表格" in result.rules[0]["note"]


def test_clean_quote_carries_no_suspicion_note():
    result = extract([make_hit()], call=fake_call(rule_payload()))

    assert table_suspect(rule_payload()["rules"][0]["quote"]) is False
    assert result.rules[0]["note"] == ""


def test_extracted_rule_passes_the_rulebase_schema(tmp_path):
    """跨包契约：抽出来的东西必须能被 `process_ai.craft_rules` 读进去（T43 的形状）。"""
    result = extract([make_hit()], call=fake_call(rule_payload()))
    out = tmp_path / "rules.jsonl"
    out.write_text(
        "\n".join(json.dumps(rule, ensure_ascii=False) for rule in result.rules),
        encoding="utf-8",
    )

    rules = load_rules(out)

    assert len(rules) == 1
    assert rules[0].origin == "extracted"
    assert rules[0].citations == ("车削工艺/某论文.pdf:第 12 页",)


def test_rule_numbering_continues_from_the_existing_file(tmp_path):
    out = tmp_path / "rules.jsonl"
    out.write_text(
        json.dumps(
            {"rule_id": "CR-0007", "statement": "已有规则一句话结论"},
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )

    assert next_rule_number(out) == 8
    assert next_rule_number(tmp_path / "missing.jsonl") == 1
    assert "已有规则一句话结论" in existing_statements(out)


def test_second_run_skips_statements_already_in_the_file(tmp_path):
    out = tmp_path / "rules.jsonl"
    first = extract([make_hit()], call=fake_call(rule_payload()))
    out.write_text(
        "\n".join(json.dumps(rule, ensure_ascii=False) for rule in first.rules),
        encoding="utf-8",
    )

    second = extract(
        [make_hit()],
        call=fake_call(rule_payload()),
        start_number=next_rule_number(out),
        seen=existing_statements(out),
    )

    assert second.rules == []
    assert "重复" in second.rejected[0].reason


# ---- 命令行 ----


def test_dry_run_never_calls_the_model_and_writes_nothing(tmp_path, capsys):
    out = tmp_path / "rules.jsonl"

    code = main(
        ["--dry-run", "--out", str(out), "--limit", "1"],
        retriever=FakeRetriever([make_hit()]),
        call=explode,
    )

    text = capsys.readouterr().out
    assert code == 0
    assert "[dry-run]" in text
    assert "预估" in text and "元" in text
    assert not out.exists(), "dry-run 不许写文件"


def test_without_yes_it_behaves_like_dry_run(tmp_path, capsys):
    out = tmp_path / "rules.jsonl"

    code = main(
        ["--out", str(out), "--limit", "1"],
        retriever=FakeRetriever([make_hit()]),
        call=explode,
    )

    assert code == 0
    assert "加 --yes" in capsys.readouterr().out
    assert not out.exists()


def test_yes_writes_rules_that_the_rulebase_accepts(tmp_path, capsys):
    out = tmp_path / "rules.jsonl"

    code = main(
        ["--yes", "--out", str(out), "--limit", "1"],
        retriever=FakeRetriever([make_hit()]),
        call=fake_call(rule_payload()),
    )

    assert code == 0
    assert "写入 1 条" in capsys.readouterr().out
    assert len(load_rules(out)) == 1


def test_yes_with_nothing_kept_exits_nonzero(tmp_path, capsys):
    out = tmp_path / "rules.jsonl"
    payload = rule_payload(quote="完全编造的一句话，原文里根本没有这一句")

    code = main(
        ["--yes", "--out", str(out), "--limit", "1"],
        retriever=FakeRetriever([make_hit()]),
        call=fake_call(payload),
    )

    assert code == 1
    assert "丢弃" in capsys.readouterr().out
    assert not out.exists()


def test_limit_above_the_cost_gate_is_refused(capsys):
    code = main(
        [f"--limit={MAX_LIMIT + 1}"],
        retriever=FakeRetriever([make_hit()]),
        call=explode,
    )

    assert code == 2
    assert "上限" in capsys.readouterr().err


def test_no_hits_is_reported_not_crashed(capsys):
    assert main([], retriever=FakeRetriever([]), call=explode) == 1
    assert "没有命中" in capsys.readouterr().err


def test_default_output_lives_with_the_rulebase_not_in_a_temp_dir():
    """产物该待在交付物的位置（`process-ai/rules/`）——放 `.tmp` 只是权宜之计。"""
    assert DEFAULT_OUT.is_absolute()
    assert DEFAULT_OUT.parent.name == "rules"
    assert DEFAULT_OUT.parent.parent.name == "process-ai"
    assert DEFAULT_OUT.suffix == ".jsonl"


def test_check_writable_reports_a_real_problem_and_stays_silent_otherwise(tmp_path):
    """预检是**真写一个探针**：`os.access` 对完整性级别视而不见，不能用来判断。"""
    assert check_writable(tmp_path / "ok" / "rules.jsonl") == ""

    blocker = tmp_path / "afile"
    blocker.write_text("x", encoding="utf-8")  # 让父路径是文件，构造必失败
    message = check_writable(blocker / "rules.jsonl")

    assert "不可写" in message
    assert "--out" in message
    assert "S-1-16" in message


def test_writes_never_start_when_the_target_is_unwritable(tmp_path, capsys):
    """顺序不能反：写不进去就别花钱。这条用"父路径是文件"来制造必然失败。"""
    blocker = tmp_path / "afile"
    blocker.write_text("x", encoding="utf-8")

    code = main(
        ["--yes", "--out", str(blocker / "rules.jsonl"), "--limit", "1"],
        retriever=FakeRetriever([make_hit()]),
        call=explode,
    )

    assert code == 2
    assert "不可写" in capsys.readouterr().err


def test_snippet_chars_is_respected_in_the_prompt():
    long_text = "很长的原文。" * 400
    prompt = build_prompt(make_hit(long_text))

    assert len(long_text) > SNIPPET_CHARS
    # 只断言"截断发生了"，不断言总长度：提示词一改长度，总长度断言就会假红
    assert long_text[:SNIPPET_CHARS] in prompt
    assert long_text[SNIPPET_CHARS:] not in prompt


def test_out_dash_prints_jsonl_instead_of_writing(tmp_path, capsys):
    code = main(
        ["--yes", "--out", "-", "--limit", "1"],
        retriever=FakeRetriever([make_hit()]),
        call=fake_call(rule_payload()),
    )

    text = capsys.readouterr().out
    assert code == 0
    payload = json.loads(
        next(line for line in text.splitlines() if line.startswith("{"))
    )
    assert payload["rule_id"] == "CR-0001"
    assert not list(Path(tmp_path).glob("*.jsonl"))
