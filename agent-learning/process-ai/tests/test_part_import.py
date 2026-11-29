"""特征识别结果 + 工艺卡 → 需求单。

样本照抄师兄给的 Golden-B5（外圆 Ø41×5、内孔 Ø39×5、两端面、5 道工序），
但这里只保留必要字段，避免测试依赖他那边的完整结构。
"""

from __future__ import annotations

import json

import pytest
from process_ai.part_import import import_part
from process_ai.statemachine import run_task, show_task
from process_ai.task import TaskState, TaskStore


def write_features(tmp_path, *, extra_type: str | None = None) -> object:
    features = [
        {
            "feature_id": "MF_001",
            "type": "external_cylindrical_surface",
            "diameter": 41.0,
            "length": 5.0,
            "axial_range": [0.0, 5.0],
            "radial_range": [20.5, 20.5],
        },
        {
            "feature_id": "MF_002",
            "type": "internal_cylindrical_bore_segment",
            "diameter": 39.0,
            "length": 5.0,
            "axial_range": [0.0, 5.0],
            "radial_range": [0.0, 19.5],
        },
        {
            "feature_id": "MF_005",
            "type": "negative_axis_end_face",
            "axial_range": [0.0, 0.0],
            "radial_range": [19.5, 20.5],
        },
    ]
    if extra_type:
        features.append(
            {
                "feature_id": "MF_099",
                "type": extra_type,
                "axial_range": [1.0, 2.0],
                "radial_range": [1.0, 2.0],
            }
        )
    payload = {"part_id": "golden-b5", "turning": {"status": "recognized", "features": features}}
    path = tmp_path / "features.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def write_card(tmp_path, *, operations=None, material="2024") -> object:
    card = {
        "header": {"name": "圆环 Golden-B5", "material": material},
        "operations": [
            {"sequence": 1, "name": name} for name in (operations or ["外圆粗车", "外圆精车", "切断"])
        ],
    }
    path = tmp_path / "process-card.json"
    path.write_text(json.dumps({"card": card}, ensure_ascii=False), encoding="utf-8")
    return path


def test_features_and_card_become_a_spec(tmp_path):
    part = import_part(write_features(tmp_path), card_path=write_card(tmp_path))

    # 按语义顺序输出（外圆 → 内孔 → 端面 → 切断 → 派生特征），不是按字符编码
    assert part.spec["features"] == ["外圆", "内孔", "端面", "切断", "薄壁"]
    assert part.spec["material"] == "2024"
    assert part.spec["blank_diameter_mm"] == 41.0, "毛坯直径按最大外圆取"
    assert part.spec["blank_length_mm"] == 5.0, "长度按轴向范围取"


def test_cutting_off_is_moved_from_operation_to_feature(tmp_path):
    """`切断` 在工艺卡里是工序，在规则库里是特征——不挪过去就查不到那几条切断规则。"""
    part = import_part(write_features(tmp_path), card_path=write_card(tmp_path))

    assert "切断" in part.spec["features"]
    assert part.spec["operation"] == "车削"


def test_multiple_stages_default_to_the_first_and_say_so(tmp_path):
    part = import_part(write_features(tmp_path), card_path=write_card(tmp_path))

    assert part.stages == ("粗车", "精车")
    assert part.spec["stage"] == "粗车"
    assert any("--stage" in item for item in part.warnings)


def test_explicit_stage_wins(tmp_path):
    part = import_part(
        write_features(tmp_path), card_path=write_card(tmp_path), stage="精车"
    )

    assert part.spec["stage"] == "精车"
    assert not any("--stage" in item for item in part.warnings)


def test_unknown_feature_type_is_reported_not_dropped(tmp_path):
    """认不出来必须说出来：静默丢弃会让"库里没有"和"转换层不支持"混成一件事。"""
    part = import_part(
        write_features(tmp_path, extra_type="laser_engraved_text"),
        card_path=write_card(tmp_path),
    )

    assert "laser_engraved_text" in part.unknowns
    assert "laser_engraved_text" in part.unknowns
    assert any("没认出来" in item for item in part.warnings)
    assert "laser_engraved_text" not in part.spec["features"]


def test_blank_size_is_flagged_as_an_inference(tmp_path):
    """毛坯尺寸是按特征外接推的，没含余量——不标出来会被当成图纸真值。"""
    part = import_part(write_features(tmp_path), card_path=write_card(tmp_path))

    assert any("未含加工余量" in item for item in part.warnings)


def test_without_a_card_it_still_imports_but_warns(tmp_path):
    part = import_part(write_features(tmp_path))

    assert part.spec["material"] == "未知"
    assert part.spec["stage"] == ""
    assert any("没给工艺卡" in item for item in part.warnings)


def test_thin_wall_is_derived_from_the_diameters(tmp_path):
    """Ø41 外圆 + Ø39 内孔 → 壁厚 1 mm → 加「薄壁」。

    STEP 不会直接给「薄壁」这个词：它只能由尺寸算。真实零件（圆环 Golden-B5）
    就是这个情况，壁厚 1 mm 的变形与夹紧才是它真正的难点。
    """
    part = import_part(write_features(tmp_path), card_path=write_card(tmp_path))

    assert "薄壁" in part.spec["features"]
    assert part.spec["derived_features"] == ["薄壁"]
    assert part.spec["dimensions"]["wall_thickness_mm"] == 1.0
    assert any("按尺寸推出来" in item for item in part.warnings)


def test_thick_wall_is_not_flagged(tmp_path):
    features = write_features(tmp_path)
    payload = json.loads(features.read_text(encoding="utf-8"))
    payload["turning"]["features"][1]["radial_range"] = [0.0, 10.5]  # 内孔 Ø21
    features.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    part = import_part(features, card_path=write_card(tmp_path))

    assert "薄壁" not in part.spec["features"], "壁厚 10 mm 不算薄壁"
    assert part.spec["derived_features"] == []


def test_deep_hole_is_derived_from_the_depth_ratio(tmp_path):
    features = write_features(tmp_path)
    payload = json.loads(features.read_text(encoding="utf-8"))
    for feature in payload["turning"]["features"]:
        if feature["type"] == "internal_cylindrical_bore_segment":
            feature["axial_range"] = [0.0, 200.0]  # 孔深 200 / Ø39 ≈ 5.1
    features.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    part = import_part(features, card_path=write_card(tmp_path))

    assert "深孔" in part.spec["features"]
    assert part.spec["dimensions"]["bore_aspect_ratio"] > 4


def test_uncovered_feature_is_reported_by_the_chain(tmp_path):
    """给了「薄壁」而库里没有薄壁规则时，要说明这是覆盖缺口，不是条件不对。"""
    path = tmp_path / "spec.json"
    part = import_part(write_features(tmp_path), card_path=write_card(tmp_path))
    assert "薄壁" in part.spec["features"]
    path.write_text(json.dumps(part.spec, ensure_ascii=False), encoding="utf-8")

    store = TaskStore(tmp_path / "run")
    result = run_task(store, path)
    rules = json.loads(
        (store.dir_for(result.task_id) / "rules.json").read_text(encoding="utf-8")
    )

    assert "薄壁" in rules["uncovered_features"]
    assert "覆盖缺口" in show_task(store, result.task_id)


def test_features_without_turning_section_are_rejected(tmp_path):
    path = tmp_path / "features.json"
    path.write_text(json.dumps({"part_id": "x"}), encoding="utf-8")

    with pytest.raises(ValueError, match="turning"):
        import_part(path)


def test_the_imported_spec_runs_through_the_chain(tmp_path):
    """端到端：转换出来的需求单能直接喂给 `task run`，且规则按材料命中。"""
    path = tmp_path / "spec.json"
    part = import_part(write_features(tmp_path), card_path=write_card(tmp_path))
    path.write_text(json.dumps(part.spec, ensure_ascii=False), encoding="utf-8")

    store = TaskStore(tmp_path / "run")
    result = run_task(store, path)

    assert result.task.state is TaskState.DONE
    rules = json.loads(
        (store.dir_for(result.task_id) / "rules.json").read_text(encoding="utf-8")
    )
    assert rules["hits"], "转换出来的需求单至少要能命中一些规则"
    # 阶段必须落进 rules.json 的 context：不然事后看不出这次是按哪一档查的
    assert rules["context"]["stage"] == "粗车"
    assert rules["context"]["features"] == ["外圆", "内孔", "端面", "切断", "薄壁"]
