"""双来源问答：一次提问，同时给「规则命中」和「论文证据」两条来源。

**为什么必须两条**（第五阶段 H3 验收 ②）：只有论文证据时，答案是一堆"某文献提出…"；
只有规则命中时，答案没有可回查的依据。两条并排，读者才知道哪些是"这么干通常对"（规则，
带手册/论文出处），哪些是"这篇论文这么做的"（证据，带文件页码）。

**边界（写死在输出里，不是免责声明）**：规则只给提示，**不判断本次加工是否该这么做**；
裁决权在工艺员。这条与静态检查器的立场一致（它也只查语法，不判工艺）。

跨包方向：本模块属于 `notes-qa`，可以 import `process_ai`（读规则库、只读无状态）——
与 `mcp_server` 同一条边、同一个性质；反过来 `process_ai` 不许 import 本包任何东西
（`process-ai/tests/test_package_boundary.py` 在干净子进程里钉着）。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

# `process-ai` 与 `notes-qa` 是并列目录。MCP 客户端 / `python -m` 拉起时 cwd 不由我们决定，
# 所以路径要自举（与 `mcp_server/server.py` 同一处理，台账 T46）。
_QA_DIR = Path(__file__).resolve().parents[1]
_PROCESS_AI = _QA_DIR.parent / "process-ai"
if str(_PROCESS_AI) not in sys.path:
    sys.path.insert(0, str(_PROCESS_AI))

from process_ai.craft_rules import (
    Match,
    PartContext,
    RuleBase,
    RuleSchemaError,
    load_rules,
    render_match,
)
from rag.craft_extract import chunk_looks_like_table, looks_like_bibliography
from rag.retriever import DEFAULT_TOP_K, SearchHit

EVIDENCE_OVERFETCH = 3
"""证据侧多取几倍再过滤：表格/书目片段在 PDF 里占比不小，取 top_k 就会有一半被滤掉。"""

DEFAULT_RULES = _PROCESS_AI / "rules" / "工艺规则-抽取.jsonl"

DEFAULT_MAX_RULES = 6
"""规则侧最多列几条。实测（2026-11-04）：给 `--feature 切槽` 时通配规则也命中，一口气 15 条——
问答里塞 15 条等于没答案。按"命中维度多的先看"截断，剩下的用一句话交代去向。"""

BOUNDARY = (
    "规则只给提示，不判断本次加工是否该这么做；裁决权在工艺员。"
    "证据是「这篇论文/手册这么写过」，不是「你的零件应该这样」。"
)


@dataclass(frozen=True)
class DualAnswer:
    """两条来源 + 一句边界说明。字段是数据，渲染交给 `render`。"""

    question: str
    context: PartContext
    rules: list[Match] = field(default_factory=list)
    evidence: list[SearchHit] = field(default_factory=list)
    rules_note: str = ""
    """规则侧为空时说明原因——"规则库覆盖不到"与"没有工艺要求"是两件事。"""

    evidence_note: str = ""
    """证据侧说明：滤掉了几条表格/书目碎片。**不写就等于偷偷少给**。"""

    def to_dict(self) -> dict:
        return {
            "question": self.question,
            "context": {
                "material": self.context.material,
                "features": list(self.context.features),
                "machine": self.context.machine,
                "operation": self.context.operation,
            },
            "rules": [
                {"rule": hit.rule.to_dict(), "hits": list(hit.hits)}
                for hit in self.rules
            ],
            "rules_note": self.rules_note,
            "evidence": [hit.to_dict() for hit in self.evidence],
            "evidence_note": self.evidence_note,
            "boundary": BOUNDARY,
        }


def build_context(
    *,
    material: str = "",
    features: tuple[str, ...] = (),
    tool: str = "",
    stage: str = "",
    machine: str = "",
    operation: str = "",
) -> PartContext:
    return PartContext(
        material=material,
        features=features,
        tool=tool,
        stage=stage,
        machine=machine,
        operation=operation,
    )


def question_terms(question: str) -> set[str]:
    """把提问拆成可比较的词：英文单词/数字 + 中文 2~3 字滑窗。

    为什么不用分词库：这里只需要"同分时谁更贴题"的粗信号，2~3 字滑窗足够，
    而且不引入依赖、对不同领域都成立。
    """
    terms = {token.lower() for token in re.findall(r"[A-Za-z]{2,}|\d+(?:\.\d+)?", question)}
    for run in re.findall(r"[\u4e00-\u9fff]+", question):
        for size in (2, 3):
            terms.update(run[index : index + size] for index in range(len(run) - size + 1))
    return terms


def rank_for_question(matches: list[Match], question: str) -> list[Match]:
    """先按具体度、再按**与提问的词重合度**、最后按编号。

    前两级是原有的（材料 3 / 特征 2 / 工序 1）。加第三级是因为实测
    （2026-11-09）：问"车螺纹怎么选刀垫"，同分的四条按编号排，
    `CR-0076/0077`（刀垫）被 `CR-0020/0022`（线段编程、侧向进给）挤到 `--max-rules` 之外——
    命中了却看不见，等于没命中。

    **这只是排序，不是过滤**：低分的规则仍然在结果里，只是排在后面。
    """
    terms = question_terms(question)

    def overlap(hit: Match) -> int:
        return sum(1 for term in terms if term in hit.rule.statement)

    return sorted(
        matches, key=lambda hit: (-hit.specificity, -overlap(hit), hit.rule.rule_id)
    )


def ask(
    question: str,
    *,
    rules: RuleBase,
    retriever,
    context: PartContext | None = None,
    top_k: int = DEFAULT_TOP_K,
    max_rules: int = DEFAULT_MAX_RULES,
) -> DualAnswer:
    """两侧各取一份，**不调模型**（0 元）。

    `retriever` 是注入的：测试里给假检索器，正式跑给 `Retriever`。
    这样本模块的测试既不加载向量模型、也不依赖 `data/index`（CI 上没有）。
    """
    context = context or PartContext()
    everything = rank_for_question(rules.match(context), question)
    matched = everything[:max_rules]

    # 证据侧也要过一遍表格/书目预筛。**实测（2026-11-09）**：问"车不锈钢怎么定进给"，
    # 8 条证据里 3 条是刀片牌号表（`GC1125/4225…`）和滚齿参数表（`25~30 1.5~3.0`）——
    # 它们逐字可核对，但读者拿不到任何可用的东西，等于把"有出处"用成了门面。
    # 抽取路径早有这道筛（`craft_extract.prefilter_candidates`），问答路径之前没有。
    raw_evidence = retriever.search(question, top_k * EVIDENCE_OVERFETCH)
    hits: list[SearchHit] = []
    dropped = 0
    for hit in raw_evidence:
        text = hit.chunk.text or ""
        if chunk_looks_like_table(text) or looks_like_bibliography(text):
            dropped += 1
            continue
        hits.append(hit)
        if len(hits) >= top_k:
            break

    notes: list[str] = []
    if not everything:
        notes.append(
            "规则库里没有命中——这是「这个库没覆盖到」，不等于「这个零件没有工艺要求」。"
        )
    elif len(everything) > len(matched):
        # 不写反引号：这句话会原样出现在 web 界面上，反引号只会显示成多余的符号
        notes.append(
            f"另有 {len(everything) - len(matched)} 条较泛的规则未列出"
            f"（--max-rules 可调，当前 {max_rules}）。"
        )
    evidence_note = f"已滤掉 {dropped} 条表格/书目碎片。" if dropped else ""
    note = " ".join(notes)
    return DualAnswer(
        question=question,
        context=context,
        rules=matched,
        evidence=hits,
        rules_note=note,
        evidence_note=evidence_note,
    )


def render(answer: DualAnswer) -> str:
    """两条来源并排。**规则在前**：它是结构化的、带场景的；证据是补充。"""
    lines = [f"问：{answer.question}", ""]

    lines.append(f"— 规则命中（{len(answer.rules)} 条）—")
    if answer.rules:
        for hit in answer.rules:
            lines.append(render_match(hit))
        if answer.rules_note:
            # 截断了几条也要说：否则读者以为"规则库里就这 6 条"
            lines.append(f"  （{answer.rules_note}）")
    else:
        lines.append(answer.rules_note or "（没有命中）")

    lines.append("")
    lines.append(f"— 论文/手册证据（{len(answer.evidence)} 条）—")
    if answer.evidence:
        for rank, hit in enumerate(answer.evidence, 1):
            head = " ".join((hit.chunk.text or "").split())[:80]
            lines.append(
                f"  {rank}. [{hit.chunk.source_path}:{hit.chunk.locator}]（{hit.score:.4f}）"
                f"\n     {head}…"
            )
    else:
        lines.append("  （检索没有命中）")
    if answer.evidence_note:
        lines.append(f"  （{answer.evidence_note}）")

    lines.append("")
    lines.append(f"边界：{BOUNDARY}")
    return "\n".join(lines)


def main(argv: list[str] | None = None, *, retriever=None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):  # pragma: no cover
        pass

    parser = argparse.ArgumentParser(
        prog="python -m rag.dual_source",
        description="双来源问答：规则命中 + 论文证据（**不调模型、不花钱**）",
    )
    parser.add_argument("--query", required=True, help="提问（也用作检索式）")
    parser.add_argument("--material", default="", help="零件材料，如 45钢")
    parser.add_argument(
        "--feature", action="append", default=[], help="零件特征，可重复"
    )
    parser.add_argument(
        "--tool",
        default="",
        help=(
            "刀片类型/刀具几何，如「全齿形刀片」「V型刀片」。"
            "**这一维能分开两条语义相反的螺纹规则**（CR-0028 不必车准 / CR-0082 必须车准）"
        ),
    )
    parser.add_argument(
        "--stage",
        default="",
        help=(
            "加工阶段：粗车 / 半精车 / 精车。同一材料的粗精参数是两条规则，"
            "不给阶段时两条都不命中（会提示\"因条件没给未参与判断\"）"
        ),
    )
    parser.add_argument("--machine", default="", help="机床")
    parser.add_argument("--operation", default="", help="工序，如 粗车 / 切槽")
    parser.add_argument("--rules", default=str(DEFAULT_RULES), help="规则库 JSONL")
    parser.add_argument("--top-k", type=int, default=DEFAULT_TOP_K, help="证据侧取几条")
    parser.add_argument(
        "--max-rules",
        type=int,
        default=DEFAULT_MAX_RULES,
        help=f"规则侧最多列几条（默认 {DEFAULT_MAX_RULES}；通配规则也会命中，全列等于没答案）",
    )
    parser.add_argument("--json", action="store_true", help="输出 JSON（给程序读）")
    args = parser.parse_args(argv)

    try:
        rules = RuleBase(load_rules(Path(args.rules)))
    except RuleSchemaError as exc:
        # 读不了 / 格式错都在这一条里：`load_rules` 把 OSError 也包成 RuleSchemaError
        print(f"规则库读不了：{exc}", file=sys.stderr)
        return 2

    if retriever is None:
        from rag.embedder import Embedder
        from rag.retriever import Retriever

        retriever = Retriever.from_index("data/index", Embedder(backend="fastembed"))

    answer = ask(
        args.query,
        rules=rules,
        retriever=retriever,
        context=build_context(
            material=args.material,
            features=tuple(args.feature),
            tool=args.tool,
            stage=args.stage,
            machine=args.machine,
            operation=args.operation,
        ),
        top_k=args.top_k,
        max_rules=args.max_rules,
    )
    if args.json:
        print(json.dumps(answer.to_dict(), ensure_ascii=False, indent=2))
    else:
        print(render(answer))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
