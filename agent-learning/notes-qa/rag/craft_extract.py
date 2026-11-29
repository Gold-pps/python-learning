"""从语料抽取**结构化工艺规则**（第五阶段 H3 第 2 步）。**会花 token。**

这条命令做四件事，顺序不能换：

```text
检索候选片段 → 逐段让模型按固定 schema 抽 → 逐条核对摘录是否真在原文里 → 写 JSONL
                        ↑ 有上限、有预估               ↑ 核不上就丢，并计数
```

三个刻意的设计：

1. **摘录必须逐字出现在原文里**：模型最擅长的就是"写得像原文但其实是自己编的"。
   所以每条规则的 `quote` 都要拿它所属那一段原文做**去空白子串比对**，
   比不过就丢弃并计入 `rejected`——与 `review_qa.unsupported_facts` 同一个思路，
   只不过那次查的是数字，这次查的是整句；
2. **空结果是合法答案**：提示词明确允许返回 `{"rules": []}`，并且**不要求"每段至少一条"**。
   要求凑数，等于逼模型编；
3. **默认不花钱**：不加 `--yes` 只做 dry-run（检索 + 预估成本，一个字都不发给模型）。
   这是这个仓库的惯例——会花钱的动作要显式确认，且先说清花多少。

依赖方向：本模块属于 `notes-qa`，可以 import `rag` 与 `process_ai`（校验规则用后者的
schema）；反过来 `process_ai` 不许 import 本模块。规则文件落在 `process-ai/rules/`——
**产物就该待在交付物的位置**，而不是临时目录。

写之前会**先做一次探针写入**（`check_writable`）：只有真写得进去才调模型。
理由很直接——那 8 段是 0.02 元，先花钱再发现目录不可写是纯浪费。探针也不用
`os.access`：实测它对完整性级别视而不见，永远返回 True。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from .retriever import DEFAULT_TOP_K, SearchHit

DEFAULT_QUERY = "车削 粗车 精车 余量 进给 刀具 材料 硬度 装夹"
"""默认检索式：覆盖"工艺编制"最常用的几个维度，不是某个具体问题。"""

DEFAULT_LIMIT = 6
"""默认抽几段。每段一次模型调用。"""

COVERAGE_TOP_K = 40
"""`--coverage` 时至少拉这么大的池子：覆盖情况是**分布**问题，看 8 条会得出错误结论。"""

MAX_LIMIT = 12
"""单次上限（成本闸门）。按每段约 1.5k 输入 token 估，12 段仍在 0.1 元以内。"""

SNIPPET_CHARS = 900
"""一段原文送给模型时截断到多少字符：够抽 1~2 条规则，又不至于把整页 PDF 塞进去。"""

EST_OUTPUT_TOKENS = 320
"""每段的输出预估（含模型的思考前缀）。只用于 dry-run 的报价，不参与控制。"""

MAX_COMPLETION_TOKENS = 8192
"""单次调用的输出上限。**被截断 = 这次调用 100% 白花钱**，所以给足余量。

两次实测都因为预算不够而白花（与台账 T26/T30 同一个坑：预算要按"思考 + 答案"估）：

| 轮次 | 预算 | 截断 | 浪费 |
| --- | --- | --- | --- |
| 2026-11-02（首轮） | 2048 | 8 段里 2 段 | ~25% |
| 2026-11-04（英文手册） | 4096 | **6 段里 2 段** | **33%** |

后者更说明问题：Sandvik 手册一页能出 3~5 条规则（6 段出了 10 条），模型还要先推理——
4096 仍然不够。加到 8192：多花的只是"真需要时"的输出 token，省下的是"整次调用作废"。
"""

MIN_QUOTE_CHARS = 15
"""抽出来的摘录最短长度。比 `craft_rules.MIN_QUOTE_CHARS`（8）更严：
抽取场景下有上下文可利用，太短的摘录几乎必然是概括而不是原文。"""

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_OUT = (
    REPO_ROOT / "agent-learning" / "process-ai" / "rules" / "工艺规则-抽取.jsonl"
)
"""默认输出位置：**交付物的位置**（`process-ai/rules/`，Git 跟踪）。

不默认写 `.tmp/`：规则的归宿就是那里，多一步搬运只会让人忘了搬。
目录写不进去时**在调模型之前**报错并给出可写替代路径（见 `check_writable`），
而不是悄悄换个地方落盘——静默改落点会把环境差异藏起来。
"""

SCOPE_RULES: dict[str, str] = {
    "turning": (
        "**只抽数控车削（turning）相关的规则**；铣削、磨削、电加工的内容一律跳过——"
        "这个库的落地场景是车削，混进来的规则没法用；"
    ),
    "all": (
        "车削 / 铣削 / 磨削 / 滚齿 都可以抽，但**必须在 applies_to.operations 里如实写清是哪一种**"
        '（如 ["铣削"]）；不确定就留空列表 []，**不要默认写成车削**；'
    ),
}
"""抽取范围。默认 `turning`（与落地场景一致）；`all` 用来回答"库里到底有什么"。

为什么要留这个开关：第二轮实测（2026-11-02）在车削范围内抽了 8 段，模型**全部回答
"没有可抽的规则"**——检索引擎给回来的 8 段里 5 段是铣削、1 段磨削、1 段滚齿、1 段轨迹规划。
那次 0 条不是模型的问题，是**语料里没有车削工艺规则**。与其放宽判据硬凑，不如显式选择范围。
"""

PROMPT_TEMPLATE = """你是工艺知识抽取器。任务：从下面这段**论文原文**里抽取可用于数控加工工艺编制的规则。

规则：
0. "规则"指**可执行的条件→动作**：读者看完能决定下一步怎么做。
   正例：「粗车后应留 0.3~0.5 mm 余量供精车切除」。
   反例（**不要抽**）：「某文献采用随机森林拟合表面粗糙度模型」「以能耗为优化目标、
   用多目标算法求解」——这些是**研究现状描述**，不是工艺规则。
   允许的中间形态：**带具体数值或阈值的工艺结论**（如「进给量增大时 Ra 近似线性上升」），
   但要把原文的数值与条件写进 statement，不要只写方法名；
1. {scope_rule}
2. 只抽原文**明确写出**的内容；不要补常识、不要推断、不要合并两段的意思；
3. 每条必须给 quote：**从原文逐字复制**的一段（不少于 15 个字），不许改写、不许用省略号、
   不许把"的""了"等虚词补上或删掉。quote 必须是**同一段里连续的一句话**：
   不要跨行拼、不要从表格或公式里摘（出现大量单字空格就说明是表格，这段跳过）；
4. applies_to 只填原文能支持的维度：materials（材料）/ features（零件特征）/
   machines（机床）/ operations（工序）。**拿不准就给空列表 []**，不要猜。
   原文限定了场景就**必须**写进 features（如 外圆 / 切槽 / 端面 / 螺纹 / 细长轴 / 拐角）——
   同一参数在不同场景下的推荐值可能相反（外圆 ap≤2/3·RE vs 切槽 ap>RE），
   不写场景的规则库里会互相打架；
5. statement 写成人能直接执行的一句话，原文有具体数值时保留数值与单位。
   **statement 里出现的每一个数值都必须能在 quote 里找到**——不要写摘录之外的换算
   （如把 mm 换算成英寸）、不要写原文别处的数据；写不下就把那些细节丢掉；
6. 这段里没有可抽的规则就返回 {{"rules": []}}——**空结果是合法答案，不要凑数**；
7. 只输出一个 json 对象，不要解释、不要输出思考过程：
   {{"rules": [{{"statement": "...", "applies_to": {{"materials": [], "features": [], "machines": [], "operations": []}}, "quote": "...", "parameters": {{}}}}]}}

原文（来源：{source}｜位置：{locator}）：
{text}
"""


@dataclass(frozen=True)
class Rejected:
    """一条被丢弃的抽取结果。**必须带原因**，否则"抽了 30 条只留下 5 条"没法解释。"""

    source: str
    locator: str
    reason: str

    def to_dict(self) -> dict:
        return {"source": self.source, "locator": self.locator, "reason": self.reason}


@dataclass(frozen=True)
class ExtractResult:
    rules: list[dict] = field(default_factory=list)
    calls: int = 0
    rejected: list[Rejected] = field(default_factory=list)
    usage: list[dict] = field(default_factory=list)
    cost: dict = field(default_factory=dict)
    empty_chunks: int = 0
    """模型明确说"这段没有可抽的规则"的段数——它和"抽了但全被丢掉"是两件事。"""

    suspect_quotes: int = 0
    """摘录疑似表格碎片的条数（**已保留，只在 `note` 里标注**，供人工核时优先看）。"""


def _visible_text(hit: SearchHit, snippet_chars: int = SNIPPET_CHARS) -> str:
    """模型**实际看到**的那段文本（截断之后）。

    核对摘录时必须用它，而不是完整 `chunk.text`：超出截断长度的部分模型没见过，
    从那里"引用"出来的句子必然是在编。
    """
    text = hit.chunk.text.strip()
    return text[:snippet_chars]


def build_prompt(
    hit: SearchHit, *, snippet_chars: int = SNIPPET_CHARS, scope: str = "turning"
) -> str:
    """拼抽取提示词。**固定指令在前、变动内容在后**，让 DeepSeek 的前缀缓存能命中。"""
    return PROMPT_TEMPLATE.format(
        scope_rule=SCOPE_RULES.get(scope, SCOPE_RULES["turning"]),
        source=hit.chunk.source_path,
        locator=hit.chunk.locator,
        text=_visible_text(hit, snippet_chars),
    )


def _strip_fence(raw: str) -> str:
    """去掉 ``` 代码围栏。它是模型最常见的包装习惯，容忍它不损失任何判断力。"""
    if not raw.startswith("```"):
        return raw
    lines = raw.splitlines()
    if lines and lines[0].startswith("```"):
        lines = lines[1:]
    if lines and lines[-1].strip().startswith("```"):
        lines = lines[:-1]
    return "\n".join(lines).strip()


def parse_extraction(text: str) -> list[dict] | None:
    """把模型回复解析成 `rules` 列表；结构不对一律返回 None（交给"丢弃并计数"）。

    刻意**不做"猜 JSON"式修补**：修补会把"模型没听懂"伪装成"抽取成功"。
    """
    if not isinstance(text, str):
        return None
    try:
        data = json.loads(_strip_fence(text.strip()))
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    items = data.get("rules")
    if not isinstance(items, list):
        return None
    parsed: list[dict] = []
    for item in items:
        if not isinstance(item, dict):
            return None
        statement = item.get("statement")
        quote = item.get("quote")
        applies = item.get("applies_to")
        if not isinstance(statement, str) or not isinstance(quote, str):
            return None
        if applies is None:
            applies = {}
        if not isinstance(applies, dict):
            return None
        parsed.append(
            {
                "statement": statement.strip(),
                "quote": quote.strip(),
                "applies_to": applies,
                "parameters": item.get("parameters")
                if isinstance(item.get("parameters"), dict)
                else {},
            }
        )
    return parsed


_NUMBER = re.compile(r"\d+(?:\.\d+)?")


def _numbers(text: str) -> set[str]:
    """文本里的数值集合（归一后比较：全角→半角、`0.50` 与 `0.5` 视为同值）。"""
    normalized = unicodedata.normalize("NFKC", text or "")
    keys: set[str] = set()
    for token in _NUMBER.findall(normalized):
        try:
            keys.add(f"{float(token):g}")
        except ValueError:  # pragma: no cover —— 正则已保证是数字
            keys.add(token)
    return keys


def unsupported_numbers(statement: str, quote: str) -> list[str]:
    """`statement` 里出现、但 `quote` 里没有的数值。

    **逐字核对挡不住这一类**：`quote` 确实逐字出现在原文里，但 `statement` 顺手补了摘录
    之外的细节——把 mm 换算成英寸、把相邻段落的数据并进来。实测（2026-11-02）：

    - 一条切槽规则的 statement 写了 `0.5–1.0 mm（0.02–0.04 英寸）`，而摘录里只有 mm；
    - 一条铣削规则写了 `半径 3 mm→4 mm 时 Ra 减小`，摘录只到"应避免使用半径为 3 mm 的立铣刀"。

    这类规则**看起来比原文更有用**，恰恰是最危险的：使用者无法从引用里核对它。
    所以按硬事实处理——**数值不在摘录里就丢弃**，不做"自动删掉多余数字"那种静默修补。
    """
    return sorted(_numbers(statement) - _numbers(quote))


def _squash(text: str) -> str:
    """去掉所有空白后比对：PDF 抽出来的原文经常多空格/换行，逐字比对要先对齐这一点。"""
    return "".join((text or "").split())


def quote_is_verbatim(quote: str, text: str) -> bool:
    """摘录是否**逐字**出现在原文里。

    两种"看起来像"的情况都要判否：
    - 结尾带省略号（说明它是概括，不是复制）；
    - 去空白后仍然不是原文的子串（说明改写过了）。
    """
    stripped = (quote or "").strip()
    if not stripped or stripped.endswith(("…", "...")):
        return False
    return _squash(stripped) in _squash(text)


TABLE_SPACE_RATIO = 0.22
TABLE_CHUNK_SPACE_RATIO = 0.18
_CJK_CHAR = re.compile(r"[\u4e00-\u9fff]")
_LATIN_CHAR = re.compile(r"[A-Za-z]")
"""候选片段（不是摘录）判表格的阈值。长文本里空格被稀释，所以比摘录的 0.22 略低。"""
"""摘录里空格占比超过它就**标**为"疑似表格碎片"。

**只标不拦**，原因值得写下来：我本来想用"像不像一句话"直接拒收，试了两条判据
（连续单字+空格、缺中文标点）都会把**好规则**误杀——例如
「粗车后留 0.3~0.5 mm 余量」既没有标点、空格也不少。这正是台账 T38/T42 的教训：
**用表面特征判"质量"很容易挑错特征，两次都被反例打脸**。
所以自动闸门只拦"能确定"的（改写 / 省略号 / 不在原文），"好不好读"留给人——
把可疑的标出来，让 5 条人工核先看这几条。
"""


def dedupe_hits(hits: list[SearchHit]) -> list[SearchHit]:
    """按 `文件:位置` 去重，保留先出现的那条。

    首轮实测（2026-11-02）：候选里同一页出现了两次，于是**同一段付了两次钱**，
    而且两次都被 max_tokens 截断——8 次调用白花 2 次。检索层不做这件事，
    因为它按"片段"排；抽取按"位置"付费，去重必须在这一层。
    """
    seen: set[tuple[str, str]] = set()
    unique: list[SearchHit] = []
    for hit in hits:
        key = (hit.chunk.source_path, hit.chunk.locator)
        if key in seen:
            continue
        seen.add(key)
        unique.append(hit)
    return unique


def table_suspect(quote: str) -> bool:
    """摘录是不是"大量空格"那种（PDF 表格/公式被抽碎后的典型形状）。"""
    text = (quote or "").strip()
    if not text:
        return False
    return text.count(" ") / len(text) >= TABLE_SPACE_RATIO


def chunk_looks_like_table(text: str) -> bool:
    """候选片段本身是不是表格/数值堆——**在花钱之前**把它剔掉。

    和 `table_suspect`（判摘录）是两件事：那段碎片一旦送进模型，模型只能"逐字复制"
    一堆 `T1 1 273 40 0.2 0.7 0.6`，核对能过、人读不了。首轮就是这么浪费的。

    两条判据（第二条是 2026-11-09 补的，因为第一条漏了刀片牌号表）：

    1. **空格率 ≥ 18%**（数字表、公式页）；
    2. **中英混排且字母数 ≥ 汉字数**（`GC1125/4225 M GC1135/2135 K…` 这种牌号堆）。
       量出来的分界很干净：牌号表 字母/汉字 = **1.58~2.1**，正常混排正文 0.02~0.47。
       **必须加"汉字 ≥ 40"的保护**：纯英文手册（汉字≈0）字母必然多于汉字，
       不加这个条件会把整份英文资料误判成表格。
    """
    stripped = (text or "").strip()
    if len(stripped) < 40:  # 太短的不判，避免误杀
        return False
    if stripped.count(" ") / len(stripped) >= TABLE_CHUNK_SPACE_RATIO:
        return True
    cjk = len(_CJK_CHAR.findall(stripped))
    letters = len(_LATIN_CHAR.findall(stripped))
    return cjk >= 40 and letters >= cjk


_BIB_HEADING = re.compile(r"参考文献|References")
_BIB_ENTRY = re.compile(r"\[\s*\d{1,3}\s*\]")
BIB_MIN_ENTRIES = 3


def looks_like_bibliography(text: str) -> bool:
    """候选片段是不是参考文献列表（**只用于本工具的候选预筛**）。

    为什么不直接改 `rag.chunk.looks_like_reference_list`：那是**共享判据**，
    改它会连带影响 web 问答与 MCP 检索的召回。实测过——给它加 NFKC 归一后，
    全库新标 **115 / 3906** 条，其中至少一条是**论文标题页**（含"引用格式"块），
    误杀标题页的代价远大于这里省下的一次调用（约 0.003 元）。

    本地判据刻意收紧：**出现"参考文献/References" 且 ≥3 条 `[编号]`**。
    在真实那段 PDF 上验过：3 条书目片段全中，同页正文片段不动。
    """
    normalized = unicodedata.normalize("NFKC", text or "")
    if not _BIB_HEADING.search(normalized):
        return False
    return len(_BIB_ENTRY.findall(normalized)) >= BIB_MIN_ENTRIES


PROCESS_WORDS = re.compile(
    r"余量|进给|转速|切削速度|主轴|背吃刀|切深|mm/r|r/min|粗糙度|刀具半径|Ra"
)
"""判断"这句话像不像工艺规则"的关键词。与提示词里的定义对齐：参数、工序、条件。"""

MANDATE_WORDS = re.compile(r"应|宜|须|需|推荐|取值|控制在|不超过|不宜|避免")
"""再加一层：**带指令口气**的才是"能照着做"的。

只含工艺词 + 数字还不够——`R²=0.899、RMSE=0.1302` 也满足，那是实验指标不是规则。
实测（2026-11-02）：池子里 13 条"像规则"，真正带指令口气的只有个位数。
"""


@dataclass(frozen=True)
class TopicCoverage:
    """一个子主题的候选质量快照（**用来决定要不要在这批语料上继续烧钱**）。"""

    topic: str
    candidates: int
    table_skipped: int
    bib_skipped: int
    rule_like: int
    """既是工艺词、又带数字的片段数——**上界**，没有数字的句子通常只是定性描述。"""

    mandate_like: int
    """在上一条基础上还带指令口气（应/宜/推荐/不超过）——这一列才接近"可用规则"。"""

    @property
    def usable(self) -> int:
        return self.candidates - self.table_skipped - self.bib_skipped


def topic_of(source_path: str) -> str:
    """子主题 = `source_path` 的第一段目录名（语料就是这么组织的）。"""
    return source_path.split("/")[0] if "/" in source_path else "(未分类)"


def coverage(hits: list[SearchHit]) -> list[TopicCoverage]:
    """按子主题统计候选质量，**不调模型**。

    这是"要不要继续花钱"的依据：如果整个池子里 `rule_like` 都是 0，
    那么再换查询词也是白搭——说明语料里没有可执行的工艺规则，该补资料而不是调提示词。
    """
    buckets: dict[str, dict[str, int]] = {}
    for hit in hits:
        text = hit.chunk.text or ""
        bucket = buckets.setdefault(
            topic_of(hit.chunk.source_path),
            {
                "candidates": 0,
                "table_skipped": 0,
                "bib_skipped": 0,
                "rule_like": 0,
                "mandate_like": 0,
            },
        )
        bucket["candidates"] += 1
        if chunk_looks_like_table(text):
            bucket["table_skipped"] += 1
        elif looks_like_bibliography(text):
            bucket["bib_skipped"] += 1
        elif PROCESS_WORDS.search(text) and any(ch.isdigit() for ch in text):
            bucket["rule_like"] += 1
            if MANDATE_WORDS.search(text):
                bucket["mandate_like"] += 1

    report = [TopicCoverage(topic=name, **values) for name, values in buckets.items()]
    return sorted(
        report, key=lambda item: (-item.mandate_like, -item.rule_like, item.topic)
    )


def render_coverage(rows: list[TopicCoverage]) -> str:
    """把覆盖情况渲染成表 + 一句结论。"""
    if not rows:
        return "没有任何候选（检索没命中）"
    lines = [
        f"{'子主题':<16}{'候选':>4}{'表格':>5}{'书目':>5}{'像规则':>7}{'带指令':>7}",
        "-" * 48,
    ]
    for row in rows:
        lines.append(
            f"{row.topic[:14]:<16}{row.candidates:>6}{row.table_skipped:>6}"
            f"{row.bib_skipped:>6}{row.rule_like:>8}{row.mandate_like:>8}"
        )
    mandate = sum(row.mandate_like for row in rows)
    like = sum(row.rule_like for row in rows)
    lines.append("")
    if mandate == 0:
        lines.append(
            f"结论：「像规则」{like} 条是**上界**（判定只要求含工艺词+数字，"
            f"`R²=0.899` 也算），真正带指令口气的 0 条 —— 换查询词不会有帮助，"
            "该补资料（教材/手册/工艺卡）。"
        )
    else:
        best = [row.topic for row in rows if row.mandate_like > 0][:3]
        lines.append(
            f"结论：{mandate} 条带指令口气（上界 {like} 条），集中在 {'、'.join(best)}；"
            "下一轮只在这些子主题里抽。"
        )
    return "\n".join(lines)


def extracted_citations(path: Path) -> set[tuple[str, str]]:
    """已抽过的 `(文件, 位置)` 集合——读现有规则文件的 `evidence`。

    为什么要它：语料里好用的那几页会被**反复检索到**。实测（2026-11-04）同一段
    `C-1020-18.pdf:第 7 页` 在三轮 dry-run 里都排第一，第二轮真跑已经付过一次钱；
    不跳过就等于"每轮都为同一页重付一次"。
    """
    seen: set[tuple[str, str]] = set()
    if not path.exists():
        return seen
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError:  # pragma: no cover —— 坏行不该让整轮抽取失败
            continue
        for item in record.get("evidence") or ():
            source = str(item.get("source") or "")
            locator = str(item.get("locator") or "")
            if source and locator:
                seen.add((source, locator))
    return seen


def prefilter_candidates(hits: list[SearchHit]) -> tuple[list[SearchHit], int, int]:
    """去掉表格型与书目型候选。返回 `(留下的, 剔掉表格数, 剔掉书目数)`。"""
    kept: list[SearchHit] = []
    tables = bibliographies = 0
    for hit in hits:
        if chunk_looks_like_table(hit.chunk.text):
            tables += 1
            continue
        if looks_like_bibliography(hit.chunk.text):
            bibliographies += 1
            continue
        kept.append(hit)
    return kept, tables, bibliographies


def _as_values(raw) -> list[str]:
    """把模型给的 `applies_to` 值收敛成字符串列表。

    模型经常把 `["45钢"]` 写成 `"45钢"`——直接 `for ... in` 一个字符串会**按字符拆开**，
    于是"材料：4、5、钢"这种错会静默混进规则库。
    """
    if isinstance(raw, str):
        return [raw.strip()] if raw.strip() else []
    if isinstance(raw, list):
        return [str(item).strip() for item in raw if str(item).strip()]
    return []


def next_rule_number(path: Path) -> int:
    """已有规则文件里的最大编号 +1；文件不存在就从头开始。"""
    if not path.exists():
        return 1
    best = 0
    for line in path.read_text(encoding="utf-8").splitlines():
        matched = re.search(r'"rule_id"\s*:\s*"CR-(\d{4})"', line)
        if matched:
            best = max(best, int(matched.group(1)))
    return best + 1


def existing_statements(path: Path) -> set[str]:
    """已有规则的一句话结论（归一后），用于跨次运行的去重。"""
    if not path.exists():
        return set()
    seen: set[str] = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            data = json.loads(line)
        except (ValueError, TypeError):
            continue
        statement = data.get("statement")
        if isinstance(statement, str):
            seen.add(_squash(statement))
    return seen


def _accumulate(usage_total: dict, usage: dict) -> None:
    for key in ("prompt_tokens", "completion_tokens", "cached_tokens"):
        value = usage.get(key)
        if isinstance(value, int):
            usage_total[key] = usage_total.get(key, 0) + value


def extract(
    hits: list[SearchHit],
    *,
    call=None,
    limit: int = DEFAULT_LIMIT,
    start_number: int = 1,
    seen: set[str] | None = None,
    scope: str = "turning",
    snippet_chars: int = SNIPPET_CHARS,
    enforce_quote: bool = True,
) -> ExtractResult:
    """逐段抽取。`call` 可注入（测试用假函数；生产用 `default_llm_call`）。

    `snippet_chars` / `enforce_quote` 是**实验开关**（2026-11-26 加）：对照实验要能单独改
    "送多少原文"和"是否强制逐字引用"，否则三组之间会互相污染。默认值即生产口径。
    """
    caller = default_llm_call if call is None else call
    seen_statements = set(seen or ())
    rules: list[dict] = []
    rejected: list[Rejected] = []
    usages: list[dict] = []
    usage_total: dict = {}
    empty_chunks = 0
    suspect_quotes = 0
    calls = 0
    number = start_number

    for hit in hits[:limit]:
        prompt = build_prompt(hit, scope=scope, snippet_chars=snippet_chars)
        try:
            text, usage = caller(prompt)
        except Exception as exc:  # noqa: BLE001 —— 单段失败不该拖垮整批抽取
            rejected.append(
                Rejected(
                    hit.chunk.source_path,
                    hit.chunk.locator,
                    f"模型调用失败：{type(exc).__name__}: {exc}",
                )
            )
            continue
        calls += 1
        usages.append(usage)
        _accumulate(usage_total, usage)

        items = parse_extraction(text)
        if items is None:
            finish = usage.get("finish_reason")
            why = (
                "回复被 max_tokens 截断"
                if finish == "length"
                else "回复不是合法 JSON 结构"
            )
            rejected.append(Rejected(hit.chunk.source_path, hit.chunk.locator, why))
            continue
        if not items:
            empty_chunks += 1
            continue

        for item in items:
            quote = item["quote"]
            statement = item["statement"]
            if len(statement) < 8:
                rejected.append(
                    Rejected(hit.chunk.source_path, hit.chunk.locator, "statement 太短")
                )
                continue
            if len(quote) < MIN_QUOTE_CHARS:
                rejected.append(
                    Rejected(
                        hit.chunk.source_path,
                        hit.chunk.locator,
                        f"摘录只有 {len(quote)} 个字符（至少要 {MIN_QUOTE_CHARS} 个）",
                    )
                )
                continue
            if enforce_quote and not quote_is_verbatim(quote, _visible_text(hit)):
                rejected.append(
                    Rejected(
                        hit.chunk.source_path,
                        hit.chunk.locator,
                        "摘录在原文里找不到（改写/省略/编造）",
                    )
                )
                continue
            if enforce_quote:
                unsupported = unsupported_numbers(statement, quote)
                if unsupported:
                    rejected.append(
                        Rejected(
                            hit.chunk.source_path,
                            hit.chunk.locator,
                            f"statement 里的数值 {'、'.join(unsupported)} 不在摘录中"
                            "（不能拿引用去核对，等于没出处）",
                        )
                    )
                    continue
            key = _squash(statement)
            if key in seen_statements:
                rejected.append(
                    Rejected(hit.chunk.source_path, hit.chunk.locator, "与已有规则重复")
                )
                continue
            seen_statements.add(key)
            note = ""
            if table_suspect(quote):
                note = "摘录含较多空格，疑似 PDF 表格/公式碎片，请人工确认后再入库"
                suspect_quotes += 1
            rules.append(
                {
                    "rule_id": f"CR-{number:04d}",
                    "statement": statement,
                    "applies_to": {
                        key_name: _as_values(values)
                        for key_name, values in item["applies_to"].items()
                        if key_name
                        in {"materials", "features", "machines", "operations"}
                    },
                    "evidence": [
                        {
                            "source": hit.chunk.source_path,
                            "locator": hit.chunk.locator,
                            "quote": quote,
                        }
                    ],
                    "origin": "extracted",
                    "parameters": item["parameters"],
                    "note": note,
                }
            )
            number += 1

    return ExtractResult(
        rules=rules,
        calls=calls,
        rejected=rejected,
        usage=usages,
        cost=estimate_usage_cost(usage_total),
        empty_chunks=empty_chunks,
        suspect_quotes=suspect_quotes,
    )


def estimate_usage_cost(usage_total: dict) -> dict:
    """把累计 token 换成金额（复用 `web.pricing`，与界面上的口径同一份）。"""
    from web.pricing import estimate_cost, is_peak

    return estimate_cost(
        usage_total.get("prompt_tokens"),
        usage_total.get("cached_tokens"),
        usage_total.get("completion_tokens"),
        peak=is_peak(),
    )


def estimate_before_run(
    hits: list[SearchHit], limit: int, scope: str = "turning"
) -> dict:
    """dry-run 的报价：按"1 字符≈1 token"给输入上限，输出按每段固定值估。"""
    prompts = [build_prompt(hit, scope=scope) for hit in hits[:limit]]
    prompt_tokens = sum(len(prompt) for prompt in prompts)
    completion_tokens = EST_OUTPUT_TOKENS * len(prompts)
    from web.pricing import estimate_cost, is_peak

    return {
        "chunks": len(prompts),
        "prompt_tokens_upper": prompt_tokens,
        "completion_tokens_guess": completion_tokens,
        "peak": is_peak(),
        "cost": estimate_cost(prompt_tokens, 0, completion_tokens, peak=is_peak()),
    }


def check_writable(path: Path) -> str:
    """预检输出位置能不能写。返回空串表示可以，否则返回一句给人看的说明。

    **真写一个探针文件**，不看 `os.access`：后者只检查 ACL，对完整性级别视而不见——
    在这台"Python 被降成低完整性"的机器上，它对不可写目录照样返回 `True`（2026-11-02 实测）。
    这个预检放在**调模型之前**：写不进去就别花那 0.02 元。
    """
    probe = path.parent / f".write-probe-{os.getpid()}"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        probe.write_text("", encoding="utf-8")
        probe.unlink()
        return ""
    except OSError as exc:
        return (
            f"输出目录不可写：{path.parent}（{type(exc).__name__}: {exc}）\n"
            "常见原因：当前 Python 以**低完整性级别**运行，写不了更高完整性标签的目录。\n"
            '确认方法：uv run python -c "import subprocess;'
            "print(subprocess.run(['whoami','/groups'],capture_output=True)"
            ".stdout.decode('gbk','replace').split('S-1-16')[1][:8])\""
            "（4096=Low，8192=Medium）\n"
            f"处理：用管理员终端跑，或加 --out 指到可写位置，例如 "
            f"{REPO_ROOT / '.tmp' / path.name}"
        )


def default_llm_call(prompt: str) -> tuple[str, dict]:
    """默认调用：严格 JSON 模式。复用 `rag/rerank.chat`（客户端与 usage 摊平只写一份）。"""
    from .rerank import chat

    return chat(prompt, json_mode=True, max_tokens=MAX_COMPLETION_TOKENS)


# ---- 命令行 ----


def _build_retriever(index: str, backend: str):
    from .embedder import Embedder
    from .retriever import Retriever

    return Retriever.from_index(index, Embedder(backend=backend))


def main(
    argv: list[str] | None = None,
    *,
    retriever=None,
    call=None,
) -> int:
    """CLI。`retriever` / `call` 可注入，测试里不联网、不花钱。"""
    # 输出正文**全是中文**：显式指定 utf-8，比沿用机器默认的 cp936 稳。
    # 仓库里其它 CLI 用 `make_stdout_forgiving()`（只改 errors），那是因为它们主要在
    # GBK 控制台里跑；这个命令的输出要被粘进文档与组会材料，编码错了整段就废了。
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):  # pragma: no cover —— 被重定向到不支持的对象
        pass

    parser = argparse.ArgumentParser(
        prog="python -m rag.craft_extract",
        description="从语料抽取结构化工艺规则（**会花 token**；不加 --yes 只做 dry-run）",
    )
    parser.add_argument(
        "--query",
        action="append",
        default=None,
        help=(
            "检索式，**可重复给多个**（各查一遍再合并去重）。"
            "中英文各给一条是这个语料的必需操作：实测三次，中文查询永远把英文手册"
            "（C-2920-40 / 耐热合金指南）排在候选之外——资料在库里，只是没被检索到"
        ),
    )
    parser.add_argument("--index", default="data/index", help="索引目录")
    parser.add_argument("--backend", default="fastembed", choices=["bge", "fastembed"])
    parser.add_argument("--top-k", type=int, default=DEFAULT_TOP_K, help="检索候选条数")
    parser.add_argument(
        "--max-per-source",
        type=int,
        default=2,
        help=(
            "同一篇最多贡献几条候选（默认 2）。抽规则要的是**来源多样性**——"
            "同一篇的 6 段往往讲同一件事，抽出来会是一堆重复规则"
        ),
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=DEFAULT_LIMIT,
        help=f"抽几段（上限 {MAX_LIMIT}，每段一次模型调用）",
    )
    parser.add_argument(
        "--out", default=str(DEFAULT_OUT), help="输出 JSONL（- 表示打印到终端）"
    )
    parser.add_argument(
        "--skip-tables",
        action=argparse.BooleanOptionalAction,
        default=True,
        help=(
            "送模型前剔掉表格型与书目页候选（默认开）。前者只能换来「逐字通过、人读不了」的"
            "摘录，后者会被当成工艺描述骗过模型；要看全量候选加 --no-skip-tables"
        ),
    )
    parser.add_argument(
        "--scope",
        choices=sorted(SCOPE_RULES),
        default="turning",
        help=(
            "抽取范围：turning（默认，只抽车削）或 all（车削/铣削/磨削/滚齿都抽，"
            "但要求如实标注 operations）。第二轮实测：turning 下 8 段全部「没有可抽的规则」，"
            "因为候选里大多是铣削/磨削——先跑 all 看看库里到底有什么"
        ),
    )
    parser.add_argument(
        "--coverage",
        action="store_true",
        help=(
            "只看语料覆盖：按子主题统计候选里「像规则」的片段数（不调模型、不花钱）。"
            "用来决定「该补资料」还是「该换查询词」"
        ),
    )
    parser.add_argument(
        "--include-extracted",
        action="store_true",
        help=(
            "连**已经抽过**的位置也再抽一遍（默认跳过）。同一页会被反复检索到，"
            "第二轮之后再抽它只是重复付费；要看全量候选加这个开关"
        ),
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="只检索 + 报价，不调模型"
    )
    parser.add_argument(
        "--yes", action="store_true", help="确认花钱（不加就当 dry-run）"
    )
    parser.add_argument(
        "--snippet-chars",
        type=int,
        default=SNIPPET_CHARS,
        help=(
            f"每段送模型多少字符（默认 {SNIPPET_CHARS}）。**实验开关**："
            "对照实验里单改这一个数，别同时改别的"
        ),
    )
    parser.add_argument(
        "--no-quote-check",
        action="store_true",
        help=(
            "关掉「摘录逐字 + 数值必须在摘录里」两条硬校验。**只用于对照实验**："
            "关掉后产出里会混进改写过/编造的摘录，入库前必须逐条人工核"
        ),
    )
    args = parser.parse_args(argv)
    queries: list[str] = args.query or [DEFAULT_QUERY]

    if args.limit < 1:
        print("--limit 必须 ≥ 1", file=sys.stderr)
        return 2
    if args.limit > MAX_LIMIT:
        print(
            f"--limit {args.limit} 超过单次上限 {MAX_LIMIT}（成本闸门）。"
            "要抽更多请分多次跑，每次都会续编号",
            file=sys.stderr,
        )
        return 2

    if args.no_quote_check or args.snippet_chars != SNIPPET_CHARS:
        # 口径必须留在输出里（dry-run 也印）：否则两次跑的差别只能靠记忆，实验就不可复现
        print(
            f"[实验口径] 每段 {args.snippet_chars} 字符；逐字校验 "
            f"{'关闭' if args.no_quote_check else '开启'}"
        )

    retriever = retriever or _build_retriever(args.index, args.backend)
    # `--coverage` 要看整体分布，池子得大一些（但仍不花钱）
    top_k = max(args.top_k, COVERAGE_TOP_K) if args.coverage else args.top_k
    # 多个检索式各查一遍再合并：**中英文各一条**是这个语料的必需操作。
    # 实测三次（2026-11-04 / 11-09）：中文查询永远匹配不到英文手册（C-2920-40、耐热合金指南），
    # 那些资料在索引里、却排不进候选——不是没抽，是**没被检索到**。
    per_query = [
        retriever.search(
            one_query,
            top_k,
            candidates=top_k,
            max_per_source=args.max_per_source,
        )
        for one_query in queries
    ]
    # **交叉合并**，不是「第一条查完接第二条」：接在后面等于第二条的头部永远排不进 --limit。
    # 实测（2026-11-09）：中文查询给回 13 条挤满前位，英文查询第 3 名的《耐热合金指南》
    # 就被挤出抽取范围——资料在库里、也命中了，只是排不上。
    raw_hits: list[SearchHit] = []
    for index in range(max((len(group) for group in per_query), default=0)):
        for group in per_query:
            if index < len(group):
                raw_hits.append(group[index])
    # 同一位置只抽一次：首轮实测里同一页出现两次，白付了一次钱
    hits = dedupe_hits(raw_hits)
    query_label = " ｜ ".join(queries)

    if args.coverage:
        print(f"检索式：{query_label}")
        print(render_coverage(coverage(hits)))
        print()
        print("（--coverage 只读：不调模型、不花钱）")
        return 0
    skipped_tables = skipped_bibs = skipped_extracted = 0
    if args.skip_tables:
        # 表格段与书目页在花钱之前剔掉：前者只能换来"逐字通过、人读不了"的摘录，
        # 后者会被当成"工艺描述"（"某文提出…"）骗过模型
        hits, skipped_tables, skipped_bibs = prefilter_candidates(hits)
    if args.out != "-" and not args.include_extracted:
        done = extracted_citations(Path(args.out))
        if done:
            before = len(hits)
            hits = [
                hit
                for hit in hits
                if (hit.chunk.source_path, hit.chunk.locator) not in done
            ]
            skipped_extracted = before - len(hits)
    if not hits:
        if skipped_tables or skipped_bibs or skipped_extracted:
            # 全被预筛掉了：必须说清是哪一类，否则使用者只会看到"什么都没抽"，以为查询写错了
            reasons = []
            if skipped_tables:
                reasons.append(f"表格型 {skipped_tables} 条")
            if skipped_bibs:
                reasons.append(f"书目页 {skipped_bibs} 条")
            if skipped_extracted:
                reasons.append(f"已抽过跳过 {skipped_extracted} 条")
            print(
                f"候选全部被预筛掉（{'，'.join(reasons)}）。换查询，或加 --no-skip-tables / --include-extracted"
            )
            return 0
        print("检索没有命中任何片段，什么也没抽", file=sys.stderr)
        return 1

    quote = estimate_before_run(hits, args.limit, args.scope)
    out_path = Path(args.out)
    will_spend = args.yes and not args.dry_run

    duplicates = (
        len(raw_hits) - len(hits) - skipped_tables - skipped_bibs - skipped_extracted
    )
    print(f"检索式：{query_label}")
    parts = []
    if duplicates:
        parts.append(f"同一位置重复去掉 {duplicates} 条")
    if skipped_tables:
        parts.append(f"表格型跳过 {skipped_tables} 条")
    if skipped_bibs:
        parts.append(f"书目页跳过 {skipped_bibs} 条")
    if skipped_extracted:
        parts.append(f"已抽过跳过 {skipped_extracted} 条")
    note = f"（原有 {len(raw_hits)} 条，{'，'.join(parts)}）" if parts else ""
    print(f"候选 {len(hits)} 条，本次抽 {quote['chunks']} 段{note}")
    print(
        f"预估：输入上限约 {quote['prompt_tokens_upper']} token，"
        f"输出约 {quote['completion_tokens_guess']} token，"
        f"花费约 ${quote['cost']['usd']:.4f}（约 {quote['cost']['cny']:.3f} 元，"
        f"{'高峰' if quote['peak'] else '低谷'}价）"
    )
    print("口径：输入按 1 字符≈1 token 的上限估，实际通常更低；金额是估算，不是账单")
    print()

    if not will_spend:
        print("[dry-run] 不调模型、不写文件。确认要花这笔钱后加 --yes 重跑。")
        for index, hit in enumerate(hits[: args.limit], start=1):
            head = hit.chunk.text.strip().replace("\n", " ")[:70]
            print(f"  [{index}] {hit.chunk.source_path}:{hit.chunk.locator}  {head}…")
        return 0

    # 先确认写得进去，再花钱。顺序不能反：8 段是 0.02 元，白花就白花了。
    if args.out != "-":
        problem = check_writable(out_path)
        if problem:
            print(problem, file=sys.stderr)
            return 2

    start_number = 1 if args.out == "-" else next_rule_number(out_path)
    seen = set() if args.out == "-" else existing_statements(out_path)
    result = extract(
        hits,
        call=call,
        limit=args.limit,
        start_number=start_number,
        seen=seen,
        scope=args.scope,
        snippet_chars=args.snippet_chars,
        enforce_quote=not args.no_quote_check,
    )

    for rule in result.rules:
        line = json.dumps(rule, ensure_ascii=False)
        if args.out == "-":
            print(line)
        else:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            with out_path.open("a", encoding="utf-8", newline="\n") as handle:
                handle.write(line + "\n")

    kept = len(result.rules)
    print(f"调用 {result.calls} 次，写入 {kept} 条，丢弃 {len(result.rejected)} 条")
    if result.empty_chunks:
        print(
            f"其中 {result.empty_chunks} 段模型明确回答「没有可抽的规则」（这是合法结果）"
        )
    if result.suspect_quotes:
        print(
            f"其中 {result.suspect_quotes} 条摘录疑似表格/公式碎片（已在 note 标注，"
            "人工核时先看这几条）"
        )
    for item in result.rejected[:8]:
        print(f"  丢弃：{item.source}:{item.locator} —— {item.reason}")
    if len(result.rejected) > 8:
        print(f"  ……另有 {len(result.rejected) - 8} 条，略")
    if kept:
        counts: dict[str, int] = {}
        for rule in result.rules:
            for operation in rule["applies_to"].get("operations") or ["（未标注工序）"]:
                counts[operation] = counts.get(operation, 0) + 1
        if counts:
            top = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
            print("按工序：" + "，".join(f"{name} {num} 条" for name, num in top))
        print(f"花费约 ${result.cost['usd']:.4f}（约 {result.cost['cny']:.3f} 元）")
        if args.out != "-":
            print(f"输出：{out_path}")
            print(
                "下一步：抽 5 条人工核（把 quote 交给 read_chunk 看原文），核不动的直接删"
            )
    return 0 if kept else 1


if __name__ == "__main__":  # pragma: no cover —— 入口
    raise SystemExit(main())
