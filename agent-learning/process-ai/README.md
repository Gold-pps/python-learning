# process-ai（工艺智能）

两个可交付：**第 1 周**的 G 代码静态检查器（`check_program`，已挂成 MCP 工具），
**第 2 周**的工序链任务（任务状态机 + 假 CAM 节点，`run_task`）。

先读这一句：**这里的"编排跑通"不等于"零件能加工出来"。** 没有 NX / CAM 许可证，
所以工业软件那一环用假节点替代（`fake_cam.py`），接口按契约写好，将来换真适配器不用改编排。

把一段数控车削程序贴进去，它逐段读懂程序（**模态状态在段与段之间延续**），
按 8 条规则报出问题；同一份能力还挂成了 MCP 工具，别的 Agent 可以直接调。

**边界（必读）**：它只查**语法与结构一致性**，不判断工艺是否合理——
进给、转速、刀路选得好不好，本工具一概不管。后者需要本领域的人，代码做不到。
这条边界不是免责声明，是设计前提：把"可核的部分做到极致 + 明确说不承诺正确性"。

## 怎么跑

```powershell
cd agent-learning\process-ai

# 单个文件（有 error 时退出码 1，读不了文件是 2）
uv run python -m process_ai samples\demo_three_errors.nc

# 给程序读
uv run python -m process_ai samples\demo_three_errors.nc --json

# 行程与安全 Z 默认是**示例值**，按机床改（X 是直径）
uv run python -m process_ai samples\bad_06_travel.nc --x-max 400 --safe-z 3
```

```python
from process_ai import check_program

report = check_program(open("程序.nc", encoding="utf-8").read())
report.ok            # 没有 error 即 True（warning 不阻断）
report.counts        # {"error": 3, "warning": 0}
for issue in report.issues:
    issue.line_no, issue.rule_id, issue.severity, issue.basis, issue.hint
```

MCP 侧（`notes-qa/mcp_server` 的**第 4 个工具**，只读、本地、不花钱）：

```text
check_nc_program(program) -> {ok, counts, issues[], stats, notes, hint}
```

**只收程序文本、不收文件路径**——调用方是别的 Agent，给它一个能读本地文件的参数
等于开一个路径穿越口。要看文件就先把内容读出来再传进来。

## 第 2 周：工序链任务（状态机 + 假 CAM 节点）

```text
待解析 --parse--> 待生成 --generate--> 待检查 --check--> 完成
   |                  |                   |
   +------------------+-------------------+--> 异常（可定位的错误：需求单缺字段、CAM 错误码）
                                         +--> 待人工（原因不明或要人看：超时、产物缺失、检查不通过）
```

**为什么"异常"和"待人工"要分开**：两者对下一步动作的要求不同。异常是"改输入再跑"，
待人工是"有人得看一眼"。合成一个状态，运维就只能靠读日志猜。

`待检查` 这一步用的就是第 1 周那份 `check_program`——**不写第二份实现**（两份必然漂移）。

### 怎么跑（`agent-learning/process-ai` 下）

```powershell
# 正常一遍：三段迁移，三步产物
uv run python -m process_ai task run samples\part_turn_01.json

# 注入一次超时 → 重试第 2 次成功（这是现场演示的第一件事）
uv run python -m process_ai task run samples\part_turn_01.json --cam-fail-times 1 --cam-timeout

# 每次都超时 → 重试 1 次后转人工，原因里写着"已尝试 2 次"
uv run python -m process_ai task run samples\part_turn_01.json --cam-fail-times 99 --cam-timeout

# 明确错误码 → 不重试，直接异常（重试确定性问题只会把它拖成偶发问题）
uv run python -m process_ai task run samples\part_turn_01.json --cam-fail-times 99 --cam-error CAM_TOOL_MISSING

# 报成功但产物为空 → 待人工（"文件没生成"是真实会发生的）
uv run python -m process_ai task run samples\part_turn_01.json --drop-artifact

# 规则核对发现违背 → 待人工（不是"记一笔继续走"）
uv run python -m process_ai task run samples\part_turn_01.json --rules ..\..\.tmp\demo_tight.jsonl

# 重放一条已有任务：产物原地覆盖，不新建目录（幂等）
uv run python -m process_ai task run samples\part_turn_01.json --task-id TURN-2026-0003

# 看一条任务：状态 / 产物 / 每次迁移（谁触发、耗时、原因）
uv run python -m process_ai task show TURN-2026-0003
```

退出码：`0` 完成、`1` 待人工、`2` 异常（与静态检查那边区分开：读不了文件才是 2，别混）。

**落盘位置默认是仓库根的 `.tasks/`**（按模块位置算，不看 cwd）：本机策略只允许 Python
在仓库根建目录，放在 `process-ai/` 下第一次跑就 `PermissionError`（2026-11-02 实测）。
要换地方用 `--root`；`.tasks/` 已在 `.gitignore` 里——跑出来的东西不算资产。

```text
.tasks/
├─ tasks/TURN-2026-0001/
│  ├─ task.json     任务实体：状态 + 产物路径 + 尝试次数 + 完整迁移历史
│  ├─ parsed.json   第 1 步产物（校验后的需求单）
│  ├─ rules.json    规则提示（命中的规则 + 出处 + 边界声明；`--no-rules` 时不生成）
│  ├─ program.nc    第 2 步产物（候选程序）
│  └─ check.json    第 3 步产物（静态检查报告，与界面/CLI 同一份结构）
└─ tasks.log        流水：一行一条迁移（JSONL），机器读
```

### 工序链怎么用上规则库（2026-11-09 接的）

`待解析 → 待生成` 之间多了一步**查规则**：按需求单的材料/特征/工序过滤规则库，
把命中的规则（含出处）写进 `rules.json`。

```powershell
# 默认就查（process-ai/rules/工艺规则-抽取.jsonl）
uv run python -m process_ai task run samples\part_turn_01.json
# 换一份规则库 / 完全不查
uv run python -m process_ai task run samples\part_turn_01.json --rules rules\工艺规则-抽取.jsonl
uv run python -m process_ai task run samples\part_turn_01.json --no-rules
```

迁移记录里会写清结果：`需求单校验通过，规则命中 22 条`，`task show` 会打印前两条 + 出处：

```text
规则提示：
  [CR-0030] 车端面、车圆锥面、车螺纹、成形车削及切断实心工件时，刀尖一般应与工件中心线等高。
        依据：车削工艺/JBT9168.2-1998.pdf:第 2 页
  [CR-0031] 粗车一般外圆或精车孔时，刀尖一般应比工件中心线稍高或等高。
        依据：车削工艺/JBT9168.2-1998.pdf:第 2 页
  （另有 20 条，见 rules.json）
  注：需求单未写工序，按「车削」匹配
  规则只作提示，裁决权在工艺员
```

**为什么只显示两条**：22 条刷屏等于没显示，人只会跳过这一段。剩下的给条数和文件名。

**三条刻意的边界**：

1. **不影响 CAM 生成什么**。规则只记录"按这个零件条件命中了哪些做法"，
   `CamRequest` 一个字段都没变——有测试钉着（同一需求单，查与不查，CAM 收到的请求必须一致）；
2. **规则库不可用不阻塞流程**。读不到/格式错都在 `rules.json` 的 `note` 里写清楚，
   任务照常跑到完成。规则是**提示**，不是前置条件；否则一次规则库更新失误就能让整条链停摆；
3. **需求单没写工序时，明确标注假设**。`operation_assumed: "车削"` 而不是悄悄默认——
   读者要能看出"这条命中建立在假设之上"。

**核出违背就停下（2026-11-28）**：生成后那道核对若发现违背，任务直接转"待人工"：

```text
规则核对发现 1 处违背（CR-9001）：进给率 [0.2] 超出 0.9~1.0，转人工
TURN-2026-0013  当前状态：待人工
```

在此之前违背只写进 `rule_audit.json`，状态机照样走到"完成"——**报警不拦等于没有把关**。
注意与第 2 条的边界不冲突：*规则库读不到*不拦（那是工具问题），*核对出违背*才拦（那是程序问题）。

`rules.json` 长这样（节选）：

```json
{"context": {"material": "45 钢", "features": ["外圆", "端面"], "operation": "车削"},
 "operation_assumed": "车削",
 "hits": [{"rule_id": "CR-0001", "statement": "ap 不得超过刀尖半径 RE 的 2/3…",
           "why": ["工序：车削"],
           "evidence": [{"source": "车削工艺/C-1020-18.pdf", "locator": "第 7 页", "quote": "…"}]}],
 "boundary": "规则只给提示，不判断本次加工是否该这么做；裁决权在工艺员。"}
```

### 规则校验：只核得动的，核不动的明说

生成之后还有一道 `rule_audit.json`——但**它查不出"工艺对不对"**，而且不假装能查。

现有 63 条规则里，**没有一条能由一段 NC 程序判定**：

| 需要什么 | 例子 | 条数（本次零件） |
| --- | --- | --- |
| 零件/刀具几何 | `ap ≤ 2/3·RE`、悬伸 ≤ 5D | 4 |
| 机床或刀具设置 | 中心高度 ±0.1 mm、冷却压力 70 bar | 1 |
| 定性描述 | "选尽可能大的刀尖半径"、去毛刺 45° 切入 | 17 |

所以 `task show` 会这么写：

```text
规则校验：
  核对 0 条 / 违背 0 条 / 不可机检 22 条
  不可机检的原因：定性描述，只能人工判断 17 条，需要机床或刀具设置 1 条，需要零件/刀具几何 4 条
```

**只报"违背 0 条"是不合格的**——那会让人以为全查过了。这也是为什么审计结果里
`unchecked` 是必需字段，不是可选字段。

真能核的那一类是**进给量**：规则 `parameters` 里出现 `fn` / `进给率` / `f` 且能解析出范围，
程序又是 G99（mm/r）时，才拿 `F` 字实际值去比。目前库里没有这种规则，
但机制在、测试在（`tests/test_rule_check.py` 里合成了一条"进给上限 0.4"的规则，
程序里 `F0.60`，必须报违背）。G98（mm/min）**不比较**——单位不同，硬比会得出错误结论。

### 特征词表：识别得出来的，和只能人工填的

规则库 `applies_to.features` 里有 **36 个词**，但它们不是一类东西：

| 档 | 数量 | 谁提供 | 例子 |
| --- | --- | --- | --- |
| `geometry` | 13 个规范词 | 三维识别 / CAD 解析 | 端面、外圆、内孔、台阶、切槽、螺纹、倒角 |
| `condition` | 8 个 | **人工填**（识别给不了） | 长悬伸、低刚性工件、细长轴、断屑不良 |
| `part_type` | 4 个 | 由特征组合判断或人工填 | 轴类、台阶轴、法兰、齿轮齿坯 |

`rules/特征词表.json` 存这份表（含同义词：`孔`→`内孔`、`多头蜗杆`→`螺纹`），
`process_ai/feature_schema.py` 负责归一与校验：

```powershell
uv run python -m process_ai.feature_schema              # 打印三档词表
uv run python -m process_ai.feature_schema --word 孔     # 孔 → geometry / 内孔
uv run python -m process_ai.feature_schema --example    # 一份 features.json 示例
uv run python -m process_ai.feature_schema --check samples\features_example.json
```

**为什么要拆**：特征识别能给出"这里有个槽"，给不出"这个件悬伸长"。混在一个字段里，
下游拿到的输入必然对不上，而且错法有两种，必须分开报：

- **档位放错**（把「长悬伸」写进 `geometry`）——等于假装识别工具能给；
- **词不认识**（词表外的新词）——静默忽略等于悄悄少查几条规则。

有一条测试盯着：规则库每加一个特征词，`test_feature_schema.py` 会立刻红。

### 错标影响：一个特征认错，下游掉几条规则

`eval/错标影响/` 里做了一次注入实验：拿 `eval/特征真值/03_带槽轴.json` 的真值，
故意改错特征，看规则命中怎么变。

```powershell
uv run python eval\错标影响\run.py      # 结果写 eval\错标影响\结果.md
```

| 变体 | 命中条数 | 变化 |
| --- | ---: | --- |
| 基准（真值：外圆、切槽、端面、倒角） | 36 | — |
| 漏报：删掉「切槽」 | 24 | **−12** |
| 漏报：删掉「外圆」 | 35 | −1 |
| 多报：外圆误认成内孔 | 38 | +2 |
| 多报：多一个「端面切槽」 | 36 | 0（见下） |
| 尺寸错：槽宽 5 → 8 | 36 | **0** |

三条结论（`tests/test_mislabel_impact.py` 钉着）：

1. **漏报的代价可数**：掉 12 条，切槽/切断/冷却一整片消失；
2. **多报引入不相干提示**：多出 2 条内孔规则；
3. **尺寸错最危险**：命中条数一条不变，但提示已不适用——从输出上看不出来。

另外测出一件事：基准里有 **5 条规则** 的特征维度并非精确命中（`切槽` ⊂ `端面切槽`、
`端面` ⊂ `孔与基准端面`），所以“多认一个端面切槽”命中数为 0 变化——不是没影响，
而是**影响早就发生了**。这类命中保留（漏召回更糟），但排序不按它加权。

### 控制器档案：换机床不改代码（2026-11-27）

《实施方案》第一阶段验收写的是「**一种控制器规则明确**」。此前支持的 G/M 代码表与行程
都写死在 `nc_check.py` 里，换一台机床就得改源码——那是"一个脚本"，不是"一套工具"。

现在这些值放进了**控制器档案**（JSON）：

```json
{"name": "车削控制器示例（不支持宏程序）",
 "note": "示例档案……数值与代码表均未按任何实机核对，不得用于验收",
 "g_codes": ["G0", "G1", "G2", "..."],
 "m_codes": ["M0", "M3", "M30", "..."],
 "limits": {"x_min": 0, "x_max": 200, "z_min": -300, "z_max": 150, "safe_z": 5}}
```

```powershell
# 用档案检查（代码表与行程都来自档案）
uv run python -m process_ai samples\good_02_g71_cycle.nc --controller controllers\示例-不支持宏程序.json

# 不给档案 = 出厂示例档案，行为与加这层之前完全一致
uv run python -m process_ai samples\good_02_g71_cycle.nc
```

**同一段程序，换档案换结论**（实测）：

```text
默认档案（安全 Z=2）：17 段，0 error，0 warning
示例档案（安全 Z=5）：17 段，0 error，1 warning
  行 8 [W001_UNSAFE_Z] 第一个带 Z 的程序段停在 Z2，低于安全高度 5
```

三条刻意的边界：

1. **档案名与 note 写进报告**（`stats.controller`）——不写依据哪份档案，
   事后无法判断这次检查按的是什么；
2. **出厂档案必须自曝**："通用（出厂示例）"，note 写明未按实机核对；
   仓库里那份示例档案同样标了"不得用于验收"；
3. **命令行 `--x-min` 等仍可临时覆盖行程**，但**代码表永远来自档案**——
   代码表是"这台机床认什么"，不该被一次命令改掉。

**工序链也用同一个档案**（2026-11-27 接的）：

```powershell
uv run python -m process_ai task run samples\part_turn_01.json `
    --controller controllers\示例-不支持宏程序.json
```

落盘结果里三处都能看到档案名：

```text
待检查 → 完成  [check]  静态检查通过（档案：车削控制器示例（不支持宏程序））
check.json 的 stats.controller = {"name": "车削控制器示例（不支持宏程序）", ...}
task show 抬头：检查档案：车削控制器示例（不支持宏程序）（认 36 个 G / 9 个 M）
```

为什么非要写进产物：同一段程序换档案会得出不同结论（G21/G20、行程、安全 Z）。
只留一句"检查通过"，两周后没人说得清这次到底是"程序对"还是"档案宽"。

`task show` 那一行是 2026-11-28 补的：档案名原本只埋在迁移记录的最后一行的括号里，
要翻到底才看得见。读不到 `check.json` 时**不显示这一行**——不能退回"默认档案"，
那等于给这次判定编一个依据。

### 对接外部特征识别：`import-part`（2026-11-28）

师兄那边已经有「STEP → 车削特征」的输出，我们这边需要的是「特征 + 工序 → 需求单」。
两者格式不同，中间这一层就是 `import-part`：

```powershell
uv run python -m process_ai import-part features.json `
    --card process-card.json --out spec.json
```

```text
圆环 Golden-B5｜材料 2024｜毛坯 Ø41×5
特征：外圆、内孔、端面、切断
阶段：粗车、精车
注意：这个零件有 粗车、精车 多个阶段，默认取「粗车」；另一个阶段请用 --stage 再跑一次
注意：毛坯尺寸按特征外接推断：Ø41×5，**未含加工余量**；正式用请换成图纸上的毛坯规格
```

四条刻意的做法（每条都有测试钉着）：

1. **`切断` 从工序挪到特征**——工艺卡里它是工序，规则库里它是特征
   （`CR-0014` 那几条按特征=切断过滤）。不挪，切断类规则一条都命中不了；
2. **认不出的特征类型要报出来**：`laser_engraved_text` 这种没进映射表的，会列在
   "未识别的特征类型"里——**不等于库里没有规则**，而是转换层还不支持；
3. **推断出来的字段必须标注**：毛坯直径按最大外圆取、长度按轴向范围取，都没含余量；
4. **多阶段只取一个，并说出来**：规则库按阶段过滤，一次只能查一档；
   默认取工序顺序里的第一个，另一个用 `--stage` 再跑。

输出就是标准需求单，可以直接 `task run`：`rules.json` 的 `context` 里会带上
`stage` / `tool` / `features`，事后能看出这次是按哪一档查的。

**派生特征**：有些特征 STEP 给不出来，只能由尺寸算——

| 派生特征 | 判据 | 阈值 |
| --- | --- | --- |
| 薄壁 | (外圆 − 内孔)/2 ≤ 3 mm | `part_import.WALL_THIN_MM` |
| 深孔 | 孔深 / 孔径 > 4 | `part_import.DEEP_HOLE_RATIO` |

真实零件（圆环 Ø41/Ø39，壁厚 1 mm）自动带上「薄壁」，需求单里同时留 `dimensions`
（外径/内径/壁厚/深径比），事后能复核这个判断是怎么来的。

**覆盖缺口要说出来**：给了「薄壁」而库里没有任何规则用到它时，输出的是

```text
注意：特征「薄壁」在库里没有任何规则用到（覆盖缺口，不是条件问题）
```

这句话把三件事分开了：*库里没有这类规则*（覆盖缺口）、*规则有但条件没给*（pending）、
*给了条件但程序判不了*（unchecked）。只有第一种能指导"下一步该补什么资料"。

### 人工反馈：规则被采纳了吗（2026-11-28）

规则库此前只有两个数字——"产出多少条""我核留多少条"，**后者也是我一个人的判断**。
"这条规则在实际用的时候管不管用"只能靠人用过之后的记录，所以加了一条闭环：

```powershell
# 看完提示后记一条（三档，不给"部分采纳"）
uv run python -m process_ai task feedback TURN-2026-0010 `
    --rule CR-0095 --verdict adopt --why "切速区间和手册一致"

# 不知道点什么？先看这条任务还有哪些规则没判
uv run python -m process_ai task feedback TURN-2026-0012 --pending

# 汇总：采纳率 + 按规则属性分组 + 按规则
uv run python -m process_ai task feedback --stats

# 顺便导出成 CSV（给汇报用）
uv run python -m process_ai task feedback --stats --export feedback.csv
```

```text
人工反馈 2 条｜采纳率 50%
  采纳：1 条
  否决：0 条
  拿不准：1 条
按规则属性（一条规则可能同时计入多行）：
  来源：人工录入：2 条，采纳率 50%
  限定材料：2 条，采纳率 50%
  限定阶段：1 条，采纳率 100%
按规则：
  CR-0095：采纳 1
  CR-0099：拿不准 1
```

**为什么要按属性分组**：数据攒起来之后要回答的不是"哪条被采纳"，而是
"**哪类**规则容易被采纳"——限定了材料的，还是全场景泛泛而谈的；
人工照表录的，还是模型抽出来的。只给一个总采纳率回答不了。

三条刻意的口径：

1. **只有三档**（采纳/否决/拿不准）——"部分采纳"事后没法统计，也说不清改了什么；
2. **同一任务对同一规则只算最后一次**——改主意是正常的，两次都算会让采纳率随点几次漂移；
3. **没有数据时说"没有"，不给 0%**——0% 会被读成全被否决。

> 规则库读不到时，`--stats` 退化成"只数总数"（`_rule_attributes` 返回空），
> **不会因为规则库坏了就看不了反馈**——那是两件事。

这份数据是 `研究计划` 里"闭环"那一步的唯一来源，也是唯一**不靠抽取**就能积累的数据。

**网页也能记**（2026-11-28）：规则卡片上每条规则下面有「采纳 / 否决 / 拿不准」三个按钮，
写的是**同一个文件**（`task_id` 记成 `web-<会话号>`）。
`GET /api/feedback/stats` 能分开看网页记的和命令行记的各多少条。

### 假 CAM 节点的契约

`FakeCamNode` 按调用次数注入失败（`fail_times=1`＝第一次失败、第二次成功）。
以后写真适配器，按这四条实现，`tests/test_fake_cam.py` 原样拿来验：

1. `generate(request) -> CamResult`，**不许抛异常**——三种失败都用返回值表达；
2. `elapsed_ms` 由节点自己填（真节点是外部进程，编排层测不到它内部耗时）；
3. **超时可重试，错误码不重试**：`timed_out=True` vs `error_code="CAM_XXX"`；
4. "报成功但没有产物"（`ok=True, program=""`）是合法返回，编排层负责识别。

## 第 3 周：结构化工艺规则库

方案要的是"规则库 / 模板库 / 案例库"三件套，而现在手里只有**非结构化论文**——
这是能力结构上的空白。这一步把它补上一个角：**带出处的结构化工艺规则**。

> ⚠️ **现状**：结构、校验、过滤、命令行都已完成并有测试；但库里**目前只有 6 条演示数据**
> （`origin=demo`，出处写的是 `demo/…`），**真实规则 0 条**。
> **抽取器已就绪**（在 `notes-qa/rag/craft_extract.py`，因为它要读索引与调模型，
> 按"跨包只允许 notes-qa → process_ai"的规矩放在 notes-qa 侧）。
> 实测报价（8 段）约 **0.021 元**；真跑由使用者按报价决定。

### 规则从哪来：抽取器（会花钱）

```powershell
cd agent-learning\notes-qa

# 1) 报价：只检索 + 估算，不调模型（0 元）
uv run python -m rag.craft_extract --dry-run --limit 8 --top-k 14 `
    --query "车削 粗车 精车 余量 切削用量 进给量 刀具材料 表面粗糙度"

# 2) 确认后真跑（约 0.02 元/次）；不加 --yes 一律当 dry-run
uv run python -m rag.craft_extract --yes --limit 8 --top-k 14 --query "…"
```

抽取侧的三条硬规矩（与规则库那三条呼应）：

1. **摘录必须逐字出现在模型看到的那段原文里**（去空白比对）；改写、补虚词、带 `…` 一律丢弃并计数；
2. **空结果是合法答案**：允许 `{"rules": []}`，绝不要求"每段至少一条"——要求凑数就是逼模型编；
3. **先探针试写，再花钱**：输出目录写不进去时，**在调模型之前**就报错并给出可写替代路径
   （`check_writable`）。8 段是 0.02 元，白花就白花了；而且判断"能不能写"不能靠 `os.access`——
   它对完整性级别视而不见（见 `AGENTS.md` 的"本机进程完整性"）。

> 默认输出就是 `process-ai/rules/工艺规则-抽取.jsonl`（Git 跟踪）。规则不是临时产物，
> 不该默认放进 `.tmp/` 再靠人记得搬。

### 一条规则长什么样（JSONL，一行一条）

```json
{"rule_id": "CR-0001", "statement": "粗车后应留 0.3~0.5 mm 精车余量",
 "applies_to": {"materials": ["45钢"], "features": ["外圆"], "operations": ["粗车"]},
 "evidence": [{"source": "车削工艺/某论文.pdf", "locator": "第 12 页",
               "quote": "粗车后一般留 0.3~0.5 mm 余量供精车切除"}],
 "origin": "extracted", "parameters": {"精车余量_mm": [0.3, 0.5]}}
```

### 三条硬规矩（都是为了"0 幻觉"）

1. **没有出处的规则进不了库**：`evidence` 至少一条，`source` / `locator` / `quote` 都不许空；
2. **摘录不许短于 8 个字符**：四个字的"摘录"什么都核不了，留着它等于给规则发一张
   "看起来有出处"的通行证；
3. **演示数据不许伪装成论文**：`origin=demo` 的出处必须以 `demo/` 开头，
   `origin=extracted` 不许用 `demo/` 前缀。**这条防的是假数据被当真规则用**——
   夹具和真实数据混在一起，是这个仓库踩过的坑（T43）。

还有一条是"防拼写错"的：**未知字段直接报错**。`material` 写成单数会让过滤永远不命中，
而文件看起来完全正常——静默失效比报错难查得多。

### 过滤语义（宁可多给一条，不肯漏掉一条）

| 情况 | 行为 | 原因 |
| ---- | ---- | ---- |
| 某维度为空列表 | **通配**（不限） | 这条规则对所有零件都成立 |
| `45钢` / `45 钢` / `４５钢` | 归一后相等 → 命中 | 同一材料的几种写法，严格相等会"有规则却不命中" |
| 规则限定了材料，零件没给材料 | **不命中** | 不猜。猜错的代价比漏一条大 |
| 命中维度多的规则 | 排前面 | 先看"材料+特征+工序都对上"的那条，再看泛的 |

### 怎么跑（离线、0 元）

```powershell
# 按零件条件过滤，打印"命中原因 + 出处 + 原文摘录"
uv run python -m process_ai rules --file samples\craft_rules_demo.jsonl `
    --material "45钢" --feature 外圆 --operation 粗车

# 给程序读 / 列全部
uv run python -m process_ai rules --file samples\craft_rules_demo.jsonl --json
uv run python -m process_ai rules --file samples\craft_rules_demo.jsonl --list
```

输出长这样（这就是组会上要展示的"规则命中"那一半）：

```text
规则库 samples\craft_rules_demo.jsonl：共 6 条，命中 2 条
[CR-0001] 粗车后应留 0.3~0.5 mm 精车余量，留给精车工序切除
  命中：材料：45钢；工序：粗车；特征：外圆
  依据：demo/演示语料-车削余量.txt:第 1 页
        「（演示数据）粗车后一般留 0.3~0.5 mm 余量供精车切除…」
```

### 与检查器的 8 条规则不是一回事

| | `rules.py` | `craft_rules.py` |
| --- | --- | --- |
| 内容 | 检查器的 8 条判据（E001…W001） | 从资料抽出的工艺知识 |
| 依据来源 | ISO 6983 / 控制器手册 | 论文原文（带 `文件:位置` + 摘录） |
| 作用 | 报错（能不能跑） | 提示（这么做通常对，但裁决权在工艺员） |
| 会做什么判断 | 不判工艺对错 | **也不判**，只把出处摆出来 |

## 8 条规则

依据档位只有三档，**不混写**：`标准`（ISO 6983 对程序段字格式的规定）、
`手册`（控制器/机床参数）、`推断`（工程惯例，我的判断，默认值必须按机床改）。

| 规则 | 严重级 | 查什么 | 依据档位 |
| ---- | ------ | ------ | -------- |
| `E001_UNKNOWN_CODE` | error | G / M 代码不在支持表里（如 `G77`） | 手册 |
| `E002_ARC_PARAM` | error | 圆弧参数不一致：I/K 与 R 并存、两者都缺、R=0、圆心偏移全为 0、起终点重合、G18 下给了 J | 标准 |
| `E003_MODAL_MISSING` | error | 带坐标的段落之前没有 G0/G1/G2/G3；同段同组 G 代码冲突（`G0 G1`）；同段重复字（`X10 X20`） | 标准 |
| `E004_TRAVEL_LIMIT` | error | 坐标超出行程（默认 X 0~250 **直径**、Z -400~200） | 手册 |
| `E005_TOOL_COMP` | error | G41/G42 前没选刀（T）；或程序结束前没用 G40 取消 | 手册 |
| `E006_NO_END` | error | 缺 M30 / M02 | 标准 |
| `E007_FEED_INVALID` | error | G1/G2/G3 时 F 从未定义或 F ≤ 0 | 标准 |
| `W001_UNSAFE_Z` | warning | 第一个带 Z 的段落低于安全高度；或结束时没退回安全点 | **推断** |

每条问题输出四要素：**行号 + 规则 + 依据 + 严重级**，外加一句怎么改（`hint`）。
规则文案集中在 `process_ai/rules.py` 的 `RULES` 里——**是数据，不是散落在 `if` 里的字符串**。

## 三个概念（这个检查器真正在做的判断）

1. **模态**＝"上一段说了算，直到被改写"。所以检查器维护一个状态：运动方式、绝对/增量、
   坐标系、单位、刀补、进给、转速、主轴，以及**当前刀尖位置**（增量编程要拿它累加）。
   `G0 X52 Z2` 之后写一行 `X40`，模态没坏——它还是 G0；而在 `G0` **之前**写 `X52`，
   运动模态就没有定义。
2. **同组覆盖、跨组叠加**。`G0 G1` 同属"运动"组，一段里出现两个是矛盾；
   `G21 G40 G99` 分属三组，叠加是正常写法（正确样例第一段就这么写的）。
   这条区分是"不该报的别报"的关键——只看"一行有几个 G"会把所有正常程序判红。
3. **X 是直径，I 是半径**。车床按直径编程，`X40` 指直径 40 mm；圆弧圆心偏置 `I`
   是相对起点的**半径**偏移。两者口径不同，所以本工具**只做一致性检查、不做几何求解**——
   混着算会把"看起来对"的数字当成对。

## 样例集

`agent-learning/process-ai/samples/`，13 个文件、全部可进 Git（几十 KB）：

| 文件 | 期望结果 |
| ---- | -------- |
| `good_01_outer_turn.nc` | 0 error / 0 warning |
| `good_02_g71_cycle.nc` | 0 error / 0 warning（G71 固定循环 + G96 恒线速 + G50 限速，验白名单） |
| `bad_01`~`bad_10` | 各命中**一条**规则（未知码 / I+R / 缺圆弧参数 / R=0 / 模态未定义 / 超程 / 刀补未取消 / 无结束 / F0 / 不安全 Z） |
| `demo_three_errors.nc` | 3 条 error：未知码 + 圆弧缺参 + 无结束（现场演示用） |

**一坏样例只错一处**是刻意的：多条规则互相掩盖时，"包含"型断言一定绿，
而规则早就坏了。测试用的是**集合相等**，多报一条也算失败。

## 测试

```powershell
cd c:\Users\czy\Desktop\github-repositories\python-learning
Remove-Item Env:\PYTHONPATH -ErrorAction SilentlyContinue
uv run pytest agent-learning/process-ai/tests -q -p no:cacheprovider
```

91 条，全部离线、不花钱、**不依赖 `data/index`**（`data/` 在 `.gitignore` 里，CI 上没有）。

| 文件 | 钉住什么 |
| ---- | -------- |
| `test_rules.py` / `test_modal.py` / `test_cli.py` | 第 1 周：8 条规则、模态语义、0 误报、退出码 |
| `test_task.py` | 任务实体：编号、迁移表、重放只能回起点、两处留痕 |
| `test_statemachine.py` | 编排：三步跑通、超时重试/降级、错误码不重试、产物缺失、幂等重放 |
| `test_fake_cam.py` | **契约测试**：换真 CAM 适配器时原样拿来验那四条契约 |
| `test_craft_rules.py` | 第 3 周：规则校验（无出处 / 短摘录 / 演示数据伪装 / 未知字段都要报错）+ 过滤语义 + CLI |
| `test_package_boundary.py` | **干净子进程**里断言 `process_ai` 不导入 `rag` / `web` / `config` / `mcp_server` |

> 最后一条为什么用子进程：pytest 会话里 `rag` / `web` 早被 notes-qa 的测试导入过了，
> 在同一个进程里查 `sys.modules` 永远绿——那是一条"看着在测，其实测不到"的测试。

## 不做（写下来是为了不被"顺便"带进去）

| 不做 | 原因 |
| ---- | ---- |
| 判断工艺参数是否合理（进给、转速、切深） | 需要领域专家；任何"自动判定"都是把风险藏起来 |
| 校验固定循环（G71/G72/G76）的块结构 | 一期只"识别不深查"；深查要按控制器手册逐条对，工作量大、收益低 |
| 真机/仿真验证 | 没有 NX / CAM 许可证，一期只做静态检查 |
| 后处理、刀轨计算 | 方案里写明由甲方或专业服务商提供；无许可证就无法验证 |
| 接真 NX CAM | 无许可证。**只把接口写成契约**（`fake_cam.py` 四条），将来换适配器不动编排 |
| 自动判定"这条工艺对不对" | 与静态检查同一条边界：可核的部分做到极致，不承诺专业正确性 |

## 目录

```text
process-ai/
├─ process_ai/
│  ├─ rules.py         规则目录（8 条文案 + 白名单 + 模态组表）——数据
│  ├─ nc_check.py      剥注释 / token 化 / 模态状态机 / 求值 / Report / CLI——逻辑
│  ├─ task.py          任务实体 + 状态表 + 迁移守卫 + 落盘（task.json / tasks.log）
│  ├─ statemachine.py  编排：解析 → 生成（可重试）→ 检查（复用 nc_check）
│  ├─ craft_rules.py   工艺规则库：schema 校验 + 按零件条件过滤 + CLI（**不做语义检索**）
│  ├─ fake_cam.py      假 NX CAM 节点（超时 / 错误码 / 产物缺失，按调用次数注入）
│  ├─ task_cli.py      `python -m process_ai task run|show`
│  └─ __main__.py      入口：默认静态检查，`task` / `rules` 走子命令
├─ samples/            13 个 G 代码样例 + 1 张零件需求单 + 1 份**演示用**规则库
└─ tests/              91 条离线测试（规则 / 模态 / CLI / 任务 / 编排 / CAM 契约 / 规则库 / 包边界）
```
