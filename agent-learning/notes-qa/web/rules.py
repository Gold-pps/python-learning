"""规则查询（离线、0 元）：把 `rag.dual_source` 包成 web 能用的一层。

三件事：

1. **规则库按 mtime 缓存**：71 行的 JSONL 每次读也不慢，但缓存顺手记住了"文件改没改"，
   改完规则不用重启进程；
2. **检索器不可用时降级**：索引没建好只影响证据侧，规则侧照常返回——
   规则库在 `process-ai/rules/`，与 `data/index` 是两套东西，不该一起失效；
3. **boundary / evidence_note 原样带出去**：界面上要显示"规则只作提示"和"滤掉了几条碎片"，
   服务端截掉它们，前端就没法说清楚。
"""

from __future__ import annotations

from pathlib import Path

from rag.dual_source import DEFAULT_RULES, RuleBase, ask, build_context, load_rules

DEFAULT_TOP_K = 3
DEFAULT_MAX_RULES = 6

_cache: dict[str, tuple[float, RuleBase]] = {}


def rulebase(path: Path | str = DEFAULT_RULES) -> RuleBase:
    """读规则库（按 mtime 缓存）。文件不存在或格式不对时由 `load_rules` 抛 `RuleSchemaError`。"""
    target = Path(path)
    try:
        stamp = target.stat().st_mtime
    except OSError:
        # 文件不在：让 `load_rules` 抛 RuleSchemaError（它会把 OSError 包成一句人话），
        # 别在这里先抛 FileNotFoundError——接口层认的是 RuleSchemaError，会变成 500。
        stamp = -1.0
    cached = _cache.get(str(target))
    if cached is not None and cached[0] == stamp:
        return cached[1]
    base = RuleBase(load_rules(target))
    _cache[str(target)] = (stamp, base)
    return base


class NoEvidence:
    """检索器不可用时的替身：证据侧空着，规则侧照常。"""

    def search(self, *args, **kwargs):
        return []


def answer(
    question: str,
    *,
    material: str = "",
    features: tuple[str, ...] | list[str] = (),
    tool: str = "",
    stage: str = "",
    operation: str = "",
    retriever=None,
    top_k: int = DEFAULT_TOP_K,
    max_rules: int = DEFAULT_MAX_RULES,
    rules_path: Path | str = DEFAULT_RULES,
) -> dict:
    """一次规则查询的结果（可直接 JSON 化）。

    工序留空按「车削」——库里 63/71 条都限车削，不给默认值的话一条都命中不了，
    调用方会以为规则库是空的。默认值放在这里（而不是接口层），CLI 与接口才一致。
    """
    operation = (operation or "").strip() or "车削"
    payload = ask(
        question,
        rules=rulebase(rules_path),
        retriever=retriever if retriever is not None else NoEvidence(),
        context=build_context(
            material=material,
            features=tuple(features),
            tool=tool,
            stage=stage,
            operation=operation,
        ),
        top_k=top_k,
        max_rules=max_rules,
    ).to_dict()
    payload["rules_path"] = str(rules_path)
    # 这条路径完全不碰模型：写死 0，免得前端把"成本"那一栏当成缺失
    payload["cost_cny"] = 0.0
    return payload
