"""人工录入的规则（`origin=manual`）必须“证据撑得住结论”。

为什么单独测：抽取链上来的规则有三道闸门（引文逐字、数值在引文里、表格页跳过），
人工录入**绕过了这三道**。最容易犯的错是“结论比证据大”：
statement 汇总了整张表，而 quote 只引了其中一行——数字都在原文，但不在引文里，
事后任何人按 quote 回查都会发现对不上。

实测教训（2026-11-28）：13 条人工录入里有 6 条犯了这个错，其中 4 条是
“引用只贴了一行、结论写的是四行”，2 条是切片切在半行、后半截数字丢了。
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

RULES = Path(__file__).resolve().parents[1] / "rules" / "工艺规则-抽取.jsonl"

# 数值：两侧紧邻字母的数字（Si3N4、Al2O3、K20、14C）不算
NUMBER = re.compile(r"(?<![A-Za-z0-9.])(\d+(?:\.\d+)?)(?![A-Za-z0-9])")


def manual_rules() -> list[dict]:
    rows = [json.loads(x) for x in RULES.read_text(encoding="utf-8").splitlines() if x.strip()]
    return [rule for rule in rows if rule.get("origin") == "manual"]


def test_there_are_manual_rules_to_check():
    """这条防止测试变成空转：没有人工录入的规则时，下面几条都会“通过”。"""
    assert manual_rules(), "规则库里没有 origin=manual 的规则，检查失去意义"


@pytest.mark.parametrize("rule", manual_rules(), ids=lambda r: r["rule_id"])
def test_statement_numbers_appear_in_its_own_evidence(rule):
    quote_numbers = {
        float(number)
        for item in rule["evidence"]
        for number in NUMBER.findall(item["quote"])
    }
    statement_numbers = [float(n) for n in NUMBER.findall(rule["statement"])]
    missing = [n for n in dict.fromkeys(statement_numbers) if n not in quote_numbers]

    assert not missing, (
        f"{rule['rule_id']} 的结论里有数字 {missing} 不在它自己的摘录中——"
        "要么补全 quote，要么把结论收窄"
    )


@pytest.mark.parametrize("rule", manual_rules(), ids=lambda r: r["rule_id"])
def test_manual_rules_say_where_the_numbers_came_from(rule):
    """人工录入必须在 note 里写清“怎么录的”，否则事后无法判断可信度。"""
    assert rule.get("note"), f"{rule['rule_id']} 缺少 note，读的人不知道这份数据怎么来的"
    assert rule["evidence"], f"{rule['rule_id']} 没有出处"
    for item in rule["evidence"]:
        assert item["source"] and item["locator"] and item["quote"]
