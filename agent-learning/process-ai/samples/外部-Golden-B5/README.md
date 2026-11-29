# 外部样例：圆环 Golden-B5（王师兄提供）

> 这份**不是**本仓库自己造的样例，是师兄那边「STEP 特征识别 + 工艺卡」的真实输出。
> 用途：验证 `import-part` 能不能吃外部格式，以及规则库对真实零件的表现。
>
> **工艺本身未定稿**：他的 HTML 里写明仿真报了刀柄—毛坯碰撞、NC 未批准，
> 所以这里只当**格式样例 + 参数来源**，不当"正确答案"对标。

| 文件 | 是什么 |
| --- | --- |
| `features.json` | STEP 识别结果：6 个特征（外圆 Ø41×5 ×2、内孔 Ø39×5 ×2、两端面），单实体 `B0001` |
| `process-card.json` | 工艺卡：材料 2024，5 道工序（外圆粗/精、内孔粗/精、切断） |
| `Golden-B5.step` | 8.5 KB 的简化实体（1 个 `MANIFOLD_SOLID_BREP`、6 个面、4 个圆柱面） |

## 跑一遍

```powershell
cd agent-learning\process-ai

# ① 转成需求单（会打印派生特征与"推断"的字段）
uv run python -m process_ai import-part samples\外部-Golden-B5\features.json `
    --card samples\外部-Golden-B5\process-card.json --out ..\..\.tmp\spec-b5.json

# ② 进工序链
uv run python -m process_ai task run ..\..\.tmp\spec-b5.json

# ③ 看结果（规则提示 / 规则校验 / 迁移记录）
uv run python -m process_ai task show <上一步输出的任务号>
```

## 预期看到什么

```text
圆环 Golden-B5｜材料 2024｜毛坯 Ø41×5
特征：外圆、内孔、端面、切断、薄壁          ← 薄壁是算出来的（壁厚 1mm ≤ 3mm）
阶段：粗车、精车
注意：这个零件有 粗车、精车 多个阶段，默认取「粗车」；另一个阶段请用 --stage 再跑一次
注意：毛坯尺寸按特征外接推断：Ø41×5，**未含加工余量**
注意：「薄壁」是**按尺寸推出来的**，不是 STEP 直接给的
```

`task show` 里应当还有两句关键提示：

```text
注意：特征「薄壁」在库里没有任何规则用到（覆盖缺口，不是条件问题）
注意：材料「2024」有 1 条规则提到，但没有一条给具体切削参数（覆盖不完整）
```

这两句就是"这个零件在库里的真实位置"：形状认得出来，材料和薄壁都还没规则。

## 想换一个阶段看

```powershell
uv run python -m process_ai import-part samples\外部-Golden-B5\features.json `
    --card samples\外部-Golden-B5\process-card.json --stage 精车 --out ..\..\.tmp\spec-b5-f.json
```
