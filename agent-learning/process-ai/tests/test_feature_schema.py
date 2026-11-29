"""特征词表：规则库用到的每个词都得能归到某一档。

这条测试是词表的“总闸”：规则库一加新特征词，这里立刻红——否则下游拿到一个
认不出的词，只会静默少查几条规则。
"""

from __future__ import annotations

import json
from pathlib import Path

from process_ai.feature_schema import (
    describe,
    example,
    load_vocab,
    lookup,
    normalize,
    scan,
    validate_spec,
)

RULES = Path(__file__).resolve().parents[1] / "rules" / "工艺规则-抽取.jsonl"


def rule_feature_words() -> set[str]:
    words: set[str] = set()
    for line in RULES.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        rule = json.loads(line)
        words.update(rule["applies_to"].get("features") or [])
    return words


def test_every_feature_word_in_the_rulebase_is_covered():
    missing = sorted(word for word in rule_feature_words() if lookup(word) is None)

    assert not missing, f"这些词还没归到任何一档：{missing}（共 {len(rule_feature_words())} 词）"


def test_geometry_and_condition_are_kept_apart():
    """几何特征能由识别给出，工况只能人工填——分不开就白拆了。"""
    assert lookup("切槽")[0] == "geometry"
    assert lookup("长悬伸")[0] == "condition"
    assert lookup("台阶轴")[0] == "part_type"


def test_synonyms_collapse_to_one_canonical_word():
    """「孔」和「内孔」必须归一 —— 两套写法会让规则匹配漏掉一半。"""
    assert normalize("孔") == "内孔"
    assert normalize("多头蜗杆") == "螺纹"
    assert normalize("两顶尖间加工") == "两顶尖装夹"


def test_unknown_word_is_not_silently_kept_out_of_sight():
    spec = dict(example(), geometry=[{"type": "神秘特征"}])

    problems = validate_spec(spec)

    assert any("不在词表里" in item for item in problems), problems
    assert normalize("神秘特征") == "神秘特征", "认不出就原样返回，由调用方报错"


def test_condition_written_into_geometry_is_rejected():
    """把「长悬伸」当几何特征填，等于假装识别工具能给——必须报错。"""
    spec = dict(example(), geometry=[{"type": "外圆"}, {"type": "长悬伸"}])

    problems = validate_spec(spec)

    assert any("属于 condition" in item for item in problems), problems


def test_example_spec_passes():
    assert validate_spec(example()) == []


def test_describe_lists_three_buckets():
    text = describe()

    for bucket in ("geometry", "condition", "part_type"):
        assert bucket in text
    assert load_vocab()["geometry"], "几何档不能是空的"


def test_eval_truth_set_all_passes():
    """整套真值必须一起过——单份能过不代表整套能过（新词常只出现在某一份里）。"""
    folder = Path(__file__).resolve().parents[1] / "eval" / "特征真值"

    rows = scan(folder)

    assert len(rows) == 5, f"真值集应有 5 个零件，实际 {len(rows)}"
    bad = [(row["file"], row["problems"]) for row in rows if row["problems"]]
    assert not bad, bad


def test_scan_catches_a_broken_file_instead_of_skipping_it(tmp_path):
    good = dict(example())
    (tmp_path / "good.json").write_text(json.dumps(good, ensure_ascii=False), encoding="utf-8")
    broken = dict(good, geometry=[{"type": "长悬伸"}])
    (tmp_path / "broken.json").write_text(
        json.dumps(broken, ensure_ascii=False), encoding="utf-8"
    )

    rows = {row["file"]: row for row in scan(tmp_path)}

    assert rows["good.json"]["problems"] == []
    assert rows["broken.json"]["problems"], "坏文件不能被静默跳过"
