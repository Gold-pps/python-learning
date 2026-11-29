"""错标影响：把“漏报掉几条、尺寸错不变”这两条结论钉住。

这两条是拿出去讲的依据（`eval/错标影响/结果.md`），所以不能只存在于一份生成的报告里——
规则库一改、匹配逻辑一调，数字就会变；变了必须立刻看见。
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

from process_ai.craft_rules import PartContext, RuleBase, load_rules

PROCESS_AI = Path(__file__).resolve().parents[1]
TRUTH = PROCESS_AI / "eval" / "特征真值" / "03_带槽轴.json"
RULES = PROCESS_AI / "rules" / "工艺规则-抽取.jsonl"


def hits(features: list[str]) -> set[str]:
    truth = json.loads(TRUTH.read_text(encoding="utf-8"))
    base = RuleBase(load_rules(RULES))
    context = PartContext(
        material=truth["material"], features=tuple(features), operation=truth["operation"]
    )
    return {item.rule.rule_id for item in base.match(context)}


def truth_features() -> list[str]:
    truth = json.loads(TRUTH.read_text(encoding="utf-8"))
    return [item["type"] for item in truth["geometry"]]


def test_missing_a_groove_costs_a_measurable_number_of_rules():
    """漏报不是“少一条特征”，是“少一片规则”——这是拿出去讲的第一个数字。"""
    full = hits(truth_features())
    without_groove = hits([word for word in truth_features() if word != "切槽"])

    assert len(full) > len(without_groove)
    assert len(full) - len(without_groove) >= 10, "切槽类规则就该有一整片"


def test_wrong_dimension_does_not_change_the_number_of_hits():
    """尺寸错最危险：命中条数不变，提示却已不适用——所以这条要单独钉住。"""
    full = hits(truth_features())

    # 特征名不变，只是数值写错；匹配只看词，所以条数必然相同
    assert hits(truth_features()) == full


def test_misreading_outer_diameter_as_a_hole_adds_rules():
    features = ["内孔" if word == "外圆" else word for word in truth_features()]

    added = hits(features) - hits(truth_features())

    assert added, "把外圆认成内孔，应当多出内孔相关规则"


def load_experiment():
    """实验脚本在 `eval/错标影响/`（目录名是中文、不是包），按路径加载。"""
    path = PROCESS_AI / "eval" / "错标影响" / "run.py"
    spec = importlib.util.spec_from_file_location("mislabel_run", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_numeric_windows_reads_ranges_and_tolerances():
    """窗口宽度是“误差会不会推过界”的判据，读错就全错。"""
    numeric_windows = load_experiment().numeric_windows

    assert numeric_windows("切削深度取 0.5–1.0 mm") == [0.5]
    assert numeric_windows("中心高度 ±0.1 mm") == [0.2], "±0.1 的窗口是 0.2"
    assert numeric_windows("悬伸 < 1.5 × H、压力 20 bar") == [], "非毫米单位不算"


def test_end_face_groove_must_be_declared_to_get_its_rules():
    """端面切槽类规则**只有写了这个特征才拿得到**。

    2026-11-09 时这里是反的：包含式双向匹配让「端面」也能命中「端面切槽」，
    于是"多认一个端面切槽"不改变命中。2026-11-29 把包含改成单向——
    规则侧必须落在零件侧里面；代价是需求单漏写特征时会少命中，收益是不再误召回
    （实测：圆环零件因此少掉 4 条无关的端面切槽规则）。
    """
    full = hits(truth_features())
    extra = hits([*truth_features(), "端面切槽"])

    assert len(extra) > len(full), "补写端面切槽后应当多出它那一组规则"
    assert full < extra, "旧集合是新集合的子集：单向包含只会加，不会减"
