"""把「特征识别结果 + 工艺卡」转成需求单（与师兄那套输出的对接层）。

**输入什么**（两份都是师兄系统导出的）：

- `features.json`：STEP 识别出的几何特征（`external_cylindrical_surface`、
  `internal_cylindrical_bore_segment`、`*_axis_end_face` …），带直径、轴向范围；
- `process-card.json`：工艺卡（工序名、切削参数）。

**输出什么**：一份能直接喂给 `task run` 的需求单，外加一份"转换报告"
（哪些特征没认出来、哪些字段是推断的、这台零件有哪些工序阶段）。

三条刻意的做法：

1. **认不出的特征类型要报出来，不能丢**。静默丢弃会让"库里没有对应的规则"
   和"这个特征被忽略了"混成一件事；
2. **推断出来的字段要标注**。毛坯直径按最大外圆取、长度按轴向范围取，
   都没含加工余量——缺这个标注，读的人会以为它是图纸上的真值；
3. **工序名决定阶段，特征名决定检索**。`切断` 在工艺卡里是**工序**，
   而在规则库里是**特征**（`CR-0014` 等按特征=切断过滤），所以要挪过去。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

FEATURE_TYPES: dict[str, str] = {
    "external_cylindrical_surface": "外圆",
    "internal_cylindrical_bore_segment": "内孔",
    "external_thread_surface": "螺纹",
    "internal_thread_surface": "螺纹",
    "groove": "切槽",
    "external_groove": "切槽",
    "negative_axis_end_face": "端面",
    "positive_axis_end_face": "端面",
    "stepped_through_bore": "内孔",
    "plane": "端面",
}
"""师兄那套的 `type` → 我们特征词表里的词。**没列进来的就是没认出来**。"""

OPERATION_STAGES: dict[str, str] = {
    "粗车": "粗车",
    "半精车": "半精车",
    "精车": "精车",
}
"""工序名里带这些词，就归到对应阶段。"""

OPERATION_FEATURES: dict[str, str] = {
    "切断": "切断",
    "切槽": "切槽",
    "车螺纹": "螺纹",
}
"""在工艺卡里是**工序**、但在规则库里是**特征**的那些。"""

FEATURE_ORDER: tuple[str, ...] = (
    "外圆",
    "内孔",
    "端面",
    "切槽",
    "切断",
    "螺纹",
    "薄壁",
    "深孔",
)

WALL_THIN_MM = 3.0
"""壁厚不超过这个值就加「薄壁」。3 mm 是常见工艺分界（再薄就要考虑装夹变形）。"""

DEEP_HOLE_RATIO = 4.0
"""孔深 / 孔径 超过这个比值就加「深孔」（排屑与刚性都开始成问题）。"""
"""输出时按这个顺序排，而不是按字符编码——需求单是给人看的，`内孔` 排在 `外圆` 前面很怪。"""


@dataclass
class ImportedPart:
    """一次导入的结果：需求单 + 转换过程中必须说出来的事。"""

    spec: dict
    feature_counts: dict[str, int] = field(default_factory=dict)
    stages: tuple[str, ...] = ()
    unknowns: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()

    def summary(self) -> str:
        lines = [
            (
                f"{self.spec['part_no']}｜材料 {self.spec['material']}"
                f"｜毛坯 Ø{self.spec['blank_diameter_mm']:g}×{self.spec['blank_length_mm']:g}"
            ),
            "特征：" + "、".join(self.spec.get("features") or []) or "特征：无",
            "阶段：" + ("、".join(self.stages) if self.stages else "未识别"),
        ]
        if self.unknowns:
            lines.append("未识别的特征类型：" + "、".join(self.unknowns))
        lines.extend(f"注意：{item}" for item in self.warnings)
        return "\n".join(lines)


def _radial_bounds(feature: dict) -> tuple[float, float] | None:
    span = feature.get("radial_range")
    if isinstance(span, (list, tuple)) and len(span) == 2:
        return float(span[0]), float(span[1])
    return None


def _reading(path: Path) -> dict:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ValueError(f"读不了 {path.name}：{exc}") from exc
    except json.JSONDecodeError as exc:
        raise ValueError(f"{path.name} 不是合法 JSON：{exc}") from exc
    if not isinstance(payload, dict):
        raise TypeError(f"{path.name} 顶层必须是对象")
    return payload


def import_part(
    features_path: str | Path,
    *,
    card_path: str | Path | None = None,
    stage: str = "",
    tool: str = "",
) -> ImportedPart:
    """读两份文件，产出需求单。**任何推断都写进 `warnings`。**"""
    features_payload = _reading(Path(features_path))
    turning = features_payload.get("turning") or {}
    features = turning.get("features") or []
    if not features:
        raise ValueError("features.json 里没有 turning.features——这份结果不是车削特征")

    card: dict = {}
    if card_path is not None:
        card = _reading(Path(card_path)).get("card") or {}
        if not card:
            raise ValueError("process-card.json 里没有 card 段")

    warnings: list[str] = []
    counts: dict[str, int] = {}
    unknowns: list[str] = []
    for feature in features:
        kind = feature.get("type")
        name = FEATURE_TYPES.get(kind)
        if name is None:
            if kind not in unknowns:
                unknowns.append(str(kind))
            continue
        counts[name] = counts.get(name, 0) + 1

    if unknowns:
        warnings.append(
            "有特征类型没认出来（见上），它们**没有**参与规则检索——"
            "这不等于库里没有对应规则，而是转换层还不支持"
        )

    # 工艺卡里的工序：既提供阶段，也可能提供"其实是特征"的词
    stages: list[str] = []
    for operation in card.get("operations") or []:
        name = str(operation.get("name") or "")
        for keyword, mapped in OPERATION_STAGES.items():
            if keyword in name and mapped not in stages:
                stages.append(mapped)
        for keyword, mapped in OPERATION_FEATURES.items():
            if keyword in name and mapped not in counts:
                counts[mapped] = counts.get(mapped, 0) + 1

    if not card:
        warnings.append("没给工艺卡：阶段与切断/切槽这类工序性特征无从得知，规则会少命中一截")

    chosen_stage = stage
    if not chosen_stage:
        if len(stages) == 1:
            chosen_stage = stages[0]
        elif len(stages) > 1:
            chosen_stage = stages[0]
            warnings.append(
                f"这个零件有 {'、'.join(stages)} 多个阶段，默认取「{chosen_stage}」；"
                "另一个阶段请用 --stage 再跑一次"
            )
        else:
            warnings.append("识别不出加工阶段：规则库里限定了阶段的条目不会命中（会记进 pending）")

    # 尺寸：按特征外接推断，**不含加工余量**
    outer = [
        value
        for feature in features
        if FEATURE_TYPES.get(feature.get("type")) == "外圆"
        for value in [_radial_bounds(feature)]
        if value
    ]
    axial = [
        float(bound)
        for feature in features
        for bound in (feature.get("axial_range") or [])
        if isinstance(bound, (int, float))
    ]
    blank_diameter = max(bound[1] for bound in outer) * 2 if outer else 0.0
    blank_length = (max(axial) - min(axial)) if len(axial) >= 2 else 0.0
    if not blank_diameter or not blank_length:
        raise ValueError("从特征里推不出毛坯尺寸（缺 radial_range / axial_range）")
    warnings.append(
        f"毛坯尺寸按特征外接推断：Ø{blank_diameter:g}×{blank_length:g}，**未含加工余量**；"
        "正式用请换成图纸上的毛坯规格"
    )

    # ---- 派生特征：STEP 不会直接给「薄壁」，只能由尺寸算 ----
    inner = [
        value
        for feature in features
        if FEATURE_TYPES.get(feature.get("type")) == "内孔"
        for value in [_radial_bounds(feature)]
        if value
    ]
    outer_diameter = blank_diameter
    inner_diameter = max(bound[1] for bound in inner) * 2 if inner else 0.0
    wall = (outer_diameter - inner_diameter) / 2 if inner_diameter else 0.0
    bore_spans = [
        (float(min(span)), float(max(span)))
        for feature in features
        if FEATURE_TYPES.get(feature.get("type")) == "内孔"
        for span in [feature.get("axial_range") or []]
        if len(span) == 2
    ]
    bore_depth = (
        max(high for _low, high in bore_spans) - min(low for low, _high in bore_spans)
        if bore_spans
        else 0.0
    )
    bore_ratio = bore_depth / inner_diameter if inner_diameter else 0.0

    derived: list[str] = []
    if wall and wall <= WALL_THIN_MM:
        derived.append("薄壁")
        counts["薄壁"] = counts.get("薄壁", 0) + 1
    if bore_ratio > DEEP_HOLE_RATIO:
        derived.append("深孔")
        counts["深孔"] = counts.get("深孔", 0) + 1
    if derived:
        warnings.append(
            f"「{'、'.join(derived)}」是**按尺寸推出来的**，不是 STEP 直接给的"
            f"（壁厚 {wall:g} mm ≤ {WALL_THIN_MM:g}、深径比 {bore_ratio:.2f}）；"
            "阈值在 `part_import.py` 顶部，觉得不合适就改那里"
        )

    material = str((card.get("header") or {}).get("material") or "").strip()
    if not material:
        warnings.append("工艺卡没写材料：材料维度无法过滤，规则只能按特征与工序给")
        material = "未知"

    part_no = str((card.get("header") or {}).get("name") or "").strip() or Path(
        features_path
    ).stem

    spec = {
        "part_no": part_no,
        "material": material,
        "blank_diameter_mm": blank_diameter,
        "blank_length_mm": blank_length,
        "features": sorted(
            counts,
            key=lambda name: (
                FEATURE_ORDER.index(name) if name in FEATURE_ORDER else len(FEATURE_ORDER),
                name,
            ),
        ),
        "operation": "车削",
        "stage": chosen_stage,
        "tool": tool,
        "source": {
            "features": Path(features_path).name,
            "card": Path(card_path).name if card_path else "",
        },
        "feature_counts": dict(sorted(counts.items())),
        "derived_features": derived,
        # 尺寸也带上：规则库目前不看尺寸，但这些数是派生特征的依据，事后要能复核
        "dimensions": {
            "outer_diameter_mm": round(outer_diameter, 3),
            "inner_diameter_mm": round(inner_diameter, 3),
            "length_mm": round(blank_length, 3),
            "wall_thickness_mm": round(wall, 3),
            "bore_depth_mm": round(bore_depth, 3),
            "bore_aspect_ratio": round(bore_ratio, 3),
        },
    }
    return ImportedPart(
        spec=spec,
        feature_counts=dict(sorted(counts.items())),
        stages=tuple(stages),
        unknowns=tuple(unknowns),
        warnings=tuple(warnings),
    )
