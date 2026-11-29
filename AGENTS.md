# AGENTS.md

本文件写给进入本仓库的 AI 助手（Codex / DSH 等）。开始工作前请先读这里。

> 最后更新：2026-11-02（**第五阶段 H1 + H2 完成、H3 两步完成（真实抽取待跑）**：并列包
> `agent-learning/process-ai/` ——G 代码静态检查（9 条规则）+ MCP 第 4 个工具 `check_nc_program`；
> 工序链任务状态机 + 假 CAM 节点；带出处的工艺规则库（结构 + 过滤）与抽取器
> （`notes-qa/rag/craft_extract.py`，实测报价 8 段约 0.021 元）。
> **H3 已完成（2026-11-09）**：规则库 **91 条真实规则**（十一轮抽取累计 ≈0.7 元）+
> **双来源问答**（`rag/dual_source.py`：规则命中与论文证据同框，0 元）。
> `pytest` **680 passed, 1 skipped**，技术债台账到 T60。
> 第三、四阶段已结项；第五阶段主题是"从资料问答走到工序链"，路线见
> `agent-learning/学习路线-交接给教学AI.md`）

## 仓库是什么

个人 Python 学习仓库，主攻 **Agent 开发**。

- 模型后端：**DeepSeek API**（所有请求发往 `https://api.deepseek.com`，不使用 OpenAI 服务）；
- 开发框架：**OpenAI Agents SDK**（仅作为本地开发框架）；
- 模型名统一用 `deepseek-flash`，**不要写 `gpt-*`**；
- 默认关闭 tracing（`set_tracing_disabled(disabled=True)`），不开 OpenAI 云端追踪；
- Python 要求 **≥3.12**（`main.py` 的 `asyncio.timeout` 需 3.11+，
  `eval_cases.py` 的 `Path.is_junction()` 需 3.12+），本机 `.venv` 实际是 **3.12.14**
  （2026-11-02 用 `uv run python --version` 实测；此前文档写的 3.13.14 与现场不符，已改）；
- 前端冒烟需要 **node**（可选）：没装时 `tests/test_web_frontend.py` 会自动 skip，不算失败。

## 当前进度

- 第一阶段 12 周已完成（2026-09-13 收尾）；
- 第二阶段（第 13~24 周）：**已完成**，四组目标 G1~G4 全部达成（2026-10-12 收口）；
- 第三阶段（第 25~34 周）：**已完成**（2026-10-21 收口，H1~H4），主题是"从自己用的工具
  到别人与别的 Agent 都能用的能力"：H1 结清地基 → H2 **MCP server** → H3 让结论可被独立核对
  → H4 交付与复盘；
- 第四阶段（第 35~40 周）：**已完成**（2026-10-26，H1~H5）：使用数字可复现、补资料一条命令、
  备份与三方自检、资料综述包、阶段复盘。**这一阶段没有新能力**，做的是"让已有能力不撒谎、
  能重建、可交付"；
- **第五阶段（工艺智能）已开工**：方向来自《AI+智能制造联合实验室建设实施方案》，
  路线见 `学习路线-交接给教学AI.md`（四个阶段，每周一个可交付）。新代码在**并列包**
  `agent-learning/process-ai/`，不塞进 `notes-qa`；跨包只允许一个方向
  `notes-qa/mcp_server` → `process_ai`；
  **H1 已完成（2026-11-02；现为 9 条规则 / 27 个样例）**：G 代码静态检查器（起步时 8 条规则、13 个样例）
  + MCP 第 4 个工具 `check_nc_program`；
  **H2 已完成（2026-11-02）**：任务实体 `TURN-YYYY-NNNN` + 状态机（4 主状态 + 异常/待人工）
  + 假 CAM 节点（超时 / 错误码 / 产物缺失）+ 幂等重放；
  **H3 第 1 步已完成（2026-11-02）**：`craft_rules.py` 带出处的工艺规则库
  （schema 校验 + 按材料/特征/机床/工序过滤 + CLI）；
  **H3 第 2 步已完成（2026-11-02，未花钱）**：`notes-qa/rag/craft_extract.py` 抽取器
  （检索 → 逐段抽 → **摘录逐字核对**、核不上就丢；默认 dry-run 报价，8 段约 0.021 元）；
  **下一步**：真跑抽取（使用者执行，约 0.02 元）→ 人工抽 5 条核 → 「规则命中 + 论文证据」
  双来源问答；
- 恢复上下文请先读 `agent-learning/学习进度.md`；
- 计划与验收标准：`第二阶段学习规划.md`（已完成）、`第三阶段学习规划.md` + `第三阶段结项.md`、
  `第四阶段学习规划.md` + `第四阶段复盘.md`、`学习路线-交接给教学AI.md`（第五阶段）；
  过程复盘另有 `第三阶段中期复盘.md`；
- 技术债台账见 `agent-learning/工程化改造记录.md`（**T1~T60**），末尾有"滚动待办"与方法论备注。

## 目录结构

```text
python-learning/
├── AGENTS.md                  本文件（写给 AI 助手）
├── README.md                  仓库门面（给人看）
├── pyproject.toml             项目元数据 + pytest 配置（依赖真相来源）
├── uv.lock                    依赖锁文件
├── ruff.toml                  ruff 配置（有意独立于 pyproject，理由见文件头）
├── requirements.txt           说明文件，指向 pyproject.toml
├── .github/workflows/ci.yml   push / PR 自动跑 ruff + pytest
├── .codex/skills/
│   └── notes-qa-eval/SKILL.md 自定义 Skill：跑 notes-qa 评估
├── agent-learning/            Agent 学习主目录（★ 同时是 notes-qa 的笔记根目录）
│   ├── 00~07_*.py             第 1~7 周练习脚本（9 个；03 有"多轮记忆 / 无历史"两份）
│   ├── _common.py             周脚本共用的 DeepSeek 接入样板
│   ├── 学习Agent规划.md        第一阶段 12 周计划
│   ├── 第二阶段学习规划.md     第 13~24 周计划与 G1~G4 验收标准
│   ├── 第三阶段学习规划.md     第 25~34 周计划（H1~H4）
│   ├── 第三阶段结项.md         第三阶段结项：四个目标 + 证据出处 + 边界
│   ├── 第三阶段中期复盘.md     第 26~34 周合并复盘（按目标组织、每段挂出处）
│   ├── 第四阶段学习规划.md     第 35~40 周计划（H1~H5）
│   ├── 第四阶段复盘.md         第四阶段复盘：数字 / 流程 / 备份 / 综述包 / 外部对照
│   ├── 学习进度.md             当前进度（**恢复上下文先读它**）
│   ├── 笔记索引.md             每周主题 / 笔记 / 产出对照
│   ├── 学习评审报告.md          2026-09-15 评审 + 处理状态
│   ├── 汇报材料-技术版.md       技术版汇报材料（现状 / 数据 / 局限 / 追问口径）
│   ├── 学习路线-交接给教学AI.md 整条学习路线的交接说明
│   ├── 工程化改造记录.md        技术债台账（T1~T60）
│   ├── 第1~42周笔记.md         每周笔记（25 篇；第 15、19 周并入台账 T15/T16/T26~T30）
│   ├── 第12/24周演示稿.md      两次组会汇报底稿
│   ├── .env                   API Key（**不要提交**）
│   ├── notes-qa/              第 8 周起项目：个人资料问答助手
│       ├── 项目设计.md
│       ├── config.py          DeepSeek + SDK 配置
│       ├── tools.py           list_notes / search_notes / read_note
│       ├── agent.py           notes_qa Agent 定义
│       ├── main.py            交互式命令行入口
│       ├── eval_cases.py      本地评估（12 单元 + 10 模型）
│       ├── exp_history_tokens.py  T3 会话历史 token 曲线实验
│       ├── smoke_test.py      环境自检
│       ├── constants.py       无依赖共享常量（断开 rag 与 agents 的依赖链）
│       ├── rag/              第 16 周起：RAG（解析 / 切分 / 向量化 / 索引）
│       │   ├── chunk.py       Chunk 数据结构
│       │   ├── parsers.py     .md / .txt / .pdf / .docx 解析
│       │   ├── chunker.py     中文友好切分
│       │   ├── embedder.py    双后端（bge / fastembed）
│       │   ├── index.py       构建 + 增量跳过 + CLI
│       │   ├── retriever.py   混合检索（BM25 稀疏 + 向量稠密 + RRF + 每篇上限/子主题过滤）
│       │   ├── rerank.py      LLM 重排（严格 JSON + 失败降级 + 记账）
│       │   ├── review_qa.py   综述问答（四段式 + JSON Output + 引用校验，第 21 周）
│       │   ├── coverage.py    "我能答什么"的唯一来源（元问题不检索、不花钱）
│       │   ├── refresh.py     一键补资料：预检 → 全量重建 → 冒烟 → 报待改文档
│       │   ├── backup.py      三方对账 + 语料打包（`--check` / `--backup`）
│       │   └── manifest.py    语料清单（文件名 / 大小 / sha256）
│       ├── eval/              第 18 周起：抽查集 / 离线对比 / 建库报告 / 核对清单 / 综述包 / 外部对照
│       ├── web/               第 23 周起：Web 界面（FastAPI + SSE + 单页前端）
│       │   ├── server.py      应用 + 启动入口 + 自检（/api/ask 走 SSE 阶段级进度流）
│       │   ├── service.py     编排：复用 answer_review()，补每步耗时 / 成本 / 引用↔候选
│       │   ├── pricing.py     成本估算（价格快照 + 峰谷判定 + 缓存命中单价）
│       │   ├── audit.py       H3：核对清单生成器（把一次问答转成"结论 + 原文 + 支持吗"的清单）
│       │   ├── usage.py       使用统计（`--summary`：次数 / 引用三档 / 花费）
│       │   ├── export.py      结果导出 MD / JSON（复用界面那份渲染）
│       │   ├── static/index.html  单页前端（原生 HTML/JS，无框架、无构建、无 CDN）
│       │   └── 使用说明.md     使用说明 + 能力边界声明 + 数据外发说明
│       ├── mcp_server/        MCP server（第三阶段 H2 + 第五阶段 H1 加第 4 个工具）
│       │   ├── server.py      四个工具（第三个是 check_nc_program，跨包调 process_ai）
│       │   │                  + 成本闸门（review_question 默认关）+ stdio 入口 + --check
│       │   └── README.md      怎么跑、怎么接进 Codex / DSH、六条踩过的约束
│       ├── data/             语料与索引（不进 Git）
│       └── tests/             pytest 用例（与 process-ai 合计 477 passed）+ conftest.py + 前端冒烟
│   └── process-ai/            第五阶段 H1+H2：工艺智能（**与 notes-qa 并列，不互相 import**）
│       ├── README.md          规则表（依据分标准/手册/推断）+ 编排说明 + 能力边界 + 不做清单
│       ├── process_ai/
│       │   ├── rules.py       规则目录（文案是数据）：8 条 + G/M 白名单 + 模态组表
│       │   ├── nc_check.py    剥注释 / token 化 / 模态状态机 / 规则求值 / Report / CLI
│       │   ├── task.py        任务实体 + 状态表 + 迁移守卫 + 落盘（task.json / tasks.log）
│       │   ├── statemachine.py 编排：解析 → 生成（超时才重试）→ 检查（复用 nc_check）
│       │   ├── craft_rules.py 工艺规则库：schema 校验 + 按材料/特征/机床/工序过滤（**不判对错**）
│       │   ├── fake_cam.py    假 NX CAM 节点（超时 / 错误码 / 产物缺失，按调用次数注入）
│       │   ├── task_cli.py    `python -m process_ai task run|show`
│       │   └── __main__.py    入口：默认静态检查，`task` / `rules` 走子命令
│       ├── samples/           13 个 .nc 样例 + 1 张零件需求单 + 1 份**演示用**规则库
│       └── tests/             92 条离线测试（规则 / 模态 / CLI / 任务 / 编排 / CAM 契约 / 规则库 / 包边界）
└── .venv/                     Python 虚拟环境（不提交）
```

> 仓库根原有的 4 个 `.pptx`、PPT 工具与产物、`python-base/` 基础练习，
> 已于 2026-09-22 移出仓库到 `~/python-learning-extras-20260922/`，并做了历史重写
> （`.git` 从 113 MB 降到 588 KB）。仓库内仍可能出现旧路径引用，以本节为准。

## 常用命令

```bash
# 环境（首次或换机后）
uv sync                # 按 uv.lock 安装到 .venv（含 dev 组 pytest / ruff）
uv sync --no-dev       # 只要运行依赖

# 测试与检查（仓库根）
uv run pytest -q       # 680 passed, 1 skipped（skip 是 Windows 非管理员平台限制）
uv run ruff check .    # All checks passed

# G 代码静态检查（第五阶段 H1；在 agent-learning/process-ai 下；离线、0 元）
uv run python -m process_ai samples\demo_three_errors.nc        # 有 error 时退出码 1
uv run python -m process_ai samples\bad_06_travel.nc --json     # 给程序读
# 行程/安全 Z 的默认值是**示例**（依据档位 inference/manual），按机床改：
#   --x-max / --x-min / --z-max / --z-min / --safe-z（X 按**直径**）
# 它同时是 MCP 第 4 个工具 check_nc_program（只收程序文本、不收路径）；见 process-ai/README.md

# 工序链任务（第五阶段 H2；同样在 process-ai 下；离线、0 元）
uv run python -m process_ai task run samples\part_turn_01.json    # 正常一遍：3 迁移 3 产物
uv run python -m process_ai task run samples\part_turn_01.json --cam-fail-times 1 --cam-timeout
uv run python -m process_ai task run samples\part_turn_01.json --cam-fail-times 99 --cam-timeout
# 退出码与检查器不同：0 完成 / 1 待人工 / 2 异常（检查器那边 1=有 error、2=读不了文件）
uv run python -m process_ai task show TURN-2026-0003              # 状态 / 产物 / 每次迁移
# 落盘默认在**包旁边** process-ai/.tasks/（按模块位置算，不看 cwd）；写不进去时会打印一句
# "该目录不可写 + 建议的可写路径"，不是 traceback。`.tasks/` 已在 .gitignore。
# 工艺规则库过滤（第五阶段 H3 第 1 步；离线、0 元；库里目前是 6 条 origin=demo 的演示数据）
uv run python -m process_ai rules --file samples\craft_rules_demo.jsonl --material "45钢" --feature 外圆 --operation 粗车
# 输出"命中原因 + 文件:位置 + 原文摘录"；`--json` 给程序读，`--list` 列全部
uv run pytest agent-learning/process-ai/tests -q -p no:cacheprovider   # 92 条，不依赖 data/

# 双来源问答（第五阶段 H3 验收 ②；在 agent-learning/notes-qa 下；不调模型、0 元）
uv run python -m rag.dual_source --query "切槽时中心高度怎么控制" `
    --feature 切槽 --operation 车削 --top-k 3
# 左栏「规则命中」（结构化、带手册页码）+ 右栏「论文/手册证据」（带文件页码）+ 一句边界声明
# `--max-rules` 控制规则侧列几条（通配规则也会命中，全列等于没答案）；`--json` 给程序读

# 工艺规则抽取（第五阶段 H3 第 2 步；在 agent-learning/notes-qa 下；**会花 token**）
uv run python -m rag.craft_extract --dry-run --limit 8 --top-k 14 `
    --query "车削 粗车 精车 余量 切削用量 进给量 刀具材料 表面粗糙度"
# 不加 --yes 一律当 dry-run（只检索 + 报价）：实测 8 段约 $0.0030 ≈ 0.021 元（低谷）
# 真跑：加 --yes；结果默认写进 process-ai/rules/（Git 跟踪的交付物位置）。
#       写之前会**探针试写**：写不进去就在调模型之前报错，不会白花那 0.02 元。
# 先看语料有没有货（0 元、不调模型）：按子主题统计「像规则 / 带指令」的片段数。
#   全为 0 就别换查询词了，该补资料（教材/手册/工艺卡）——这是三轮实测的结论
uv run python -m rag.craft_extract --coverage --query "车削 粗车 精车 余量 切削用量"
# 抽取器在 notes-qa 侧，因为它要读索引、要调模型——跨包只能这个方向（notes-qa → process_ai）

# 前端 DOM 冒烟（第 23 周起；不联网、不花钱；没装 node 时 pytest 里会自动 skip）
# 它把 index.html 的内联脚本放进迷你 DOM 里跑：进度条渲染、引用点开看原文、SSE 分帧到渲染
node agent-learning/notes-qa/tests/frontend_smoke.mjs

# Web 界面（第 23 周起；在 agent-learning/notes-qa 下；界面本身不花钱，提问才花 token）
uv run python -m web.server --check                  # 自检：索引三件套 / fastembed / .env
uv run python -m web.server                          # 本机 http://127.0.0.1:8000
uv run python -m web.server --host 0.0.0.0 --token "notes-qa-2026"   # 局域网；非回环必须给口令
# 口令**只能可见 ASCII**：HTTP 头按 ISO-8859-1 传，中文口令会让浏览器直接拒绝发请求（台账 T40）

# MCP server（第三阶段 H2；在 agent-learning/notes-qa 下；stdio，不占端口、不出网络）
uv run python -m mcp_server --check      # 自检：索引三件套 / 成本闸门 / 工具清单 / NC 检查器后端（不加载模型）
uv run python -m mcp_server              # stdio 启动（由 MCP 客户端当子进程拉起）
# 会花钱的 review_question 默认关：$env:NOTES_QA_MCP_ALLOW_SPEND = "1" 才开（单进程上限 5 次）
# 注意 mcp 2.x 已把 FastMCP 改名成 MCPServer（from mcp.server.mcpserver import MCPServer），
# 网上多数教程还是 1.x 写法，照抄会 ModuleNotFoundError；接线方法见 mcp_server/README.md
# 已接好两个客户端：Codex（~/.codex/config.toml）与 DSH（~/.dsh/profiles/<profile>/cordis.patch.yml）
# DSH 那条必须包在 `- insert:` 里——顶层直列只按 id 覆盖已有条目，新 id 会被静默忽略（2026-11-02 实测）

# 核对清单（第三阶段 H3；在 agent-learning/notes-qa 下）
uv run python -m web.audit --view tests/fixtures/sample_view.json   # 离线、免费：从视图 JSON 生成
# 现场跑一次问答再生成（**会花钱** 2~7 分；顺手把视图 JSON 留档，之后重生成不必再花钱）
uv run python -m web.audit --ask "刀具磨损监测有哪些主流方法？" --out eval/核对清单-刀具.md
# 它只问"原文有没有这么说"——不判断专业对错，所以非本领域的人也能核（见 web/audit.py 的说明）

# 第四阶段（第 35~40 周）：让数字可复现、补资料一条命令、备份可演练（在 agent-learning/notes-qa 下）
uv run python -m web.usage --summary    # 使用统计：次数 / 日期范围 / 引用三档 / 花费（不花钱）
uv run python -m rag.refresh            # 补资料一条命令：预检 → 全量重建 → 冒烟 → 报待改文档
uv run python -m rag.backup --check     # 三方对账：语料 / 索引 / README
uv run python -m rag.backup --backup    # 把 data/corpus 打成 zip（索引是派生物，重建即可，不备份）
# 外部对照（机器不打分，只把综述章节与系统产出并排；判断由人做）见 eval/review_contrast.py

# RAG 环境（独立 .venv-rag，需 torch；在 agent-learning/notes-qa 下）
# Windows：
& "..\..\.venv-rag\Scripts\python.exe" -m rag.index build
# Linux / macOS：
../../.venv-rag/bin/python -m rag.index build

# 第 20 周：建库前先预检（只解析不编码，主 .venv 即可）
uv run python -m rag.index scan
# 一键全量重建 + 对齐校验 + 建库报告
& "..\..\.venv-rag\Scripts\python.exe" -m rag.index build --backend fastembed --all --verify --report eval\建库报告.md
# 索引健康检查（抽查向量对齐，防 T29 那类静默错位）
& "..\..\.venv-rag\Scripts\python.exe" -m rag.index verify --sample 8

# 混合检索 / 第 19 周四组离线对比（不花钱，同样用 .venv-rag）
& "..\..\.venv-rag\Scripts\python.exe" -m rag.retriever --query "小批量为什么不用 GPU" --baseline
& "..\..\.venv-rag\Scripts\python.exe" -m eval.rag_eval --index data/index-notes --out eval/第19周对比表.md
# 回答级评测：引用准确率 / 无答案拒答率（**会花 token**，用户自己跑）
& "..\..\.venv-rag\Scripts\python.exe" -m eval.rag_answer_eval --index data/index-notes --out eval/第19周回答级评测.md
# LLM 重排（**会花 token**，由用户自己在低谷时段跑）
& "..\..\.venv-rag\Scripts\python.exe" -m rag.rerank --query "..."

# 综述型问答（第 21 周；主 .venv 即可，需 `uv sync --extra rag`，不装 torch）
uv run python -m eval.review_coverage --out eval/第21周检索冒烟.md   # 检索侧覆盖（离线、不花钱）
uv run python -m rag.review_qa --query "刀具磨损监测有哪些主流方法？" --out eval/第21周综述问答.md --log data/usage_log.jsonl  # **会花 token**（日志进 data/，不进 Git）

# 项目：交互式问答
cd agent-learning/notes-qa
uv run python main.py                # /new 清空历史，/exit 退出

# 评估
uv run python eval_cases.py          # 完整（12 单元 + 10 模型，需联网、消耗 token）
uv run python eval_cases.py --unit-only   # 只跑单元测试（无需网络）
```

## 不要做的事

- 不要把 API Key 写进代码或提交到 Git（Key 只放在 `agent-learning/.env`）；
- 不要使用 OpenAI 服务、不要写 `gpt-*` 模型名、不要开启 tracing；
- 不要放宽 `notes-qa` 工具的笔记根目录边界（`agent-learning/` 之外的路径一律拒绝）；
- 不要把 `notes-qa/` 当作笔记内容读取（已在 `EXCLUDE_DIRS` 中排除）；
- 不要在用户未明确要求时执行 `git commit` / `git push` / `git push --force`；
- 不要用 `git checkout --` / `git restore` 清临时改动——它是文件级的，会连带冲掉该文件
  所有未提交改动，而且不报错（台账 T9 的现场）。清临时改动用 `apply_patch`；
- 不要删除 `.codex/`（存的是项目级 Skill）；
- **模型评估由用户在自己时段跑**（会花 token）。AI 侧只跑 `--unit-only` 与离线测试；
- **无答案题的关键词不能写进 `agent-learning/*.md`**——那等于把答案卡交给被检索的 Agent
  （台账 T8"发现一"）。题库与答案卡只写在 `notes-qa/` 内（该目录已在 `EXCLUDE_DIRS` 中）。

- **Web 层的改动必须同时跑前端冒烟**：`node agent-learning/notes-qa/tests/frontend_smoke.mjs`。
  这层没有构建步骤，冒烟是唯一能挡住"后端全绿、界面没画出来"的网
  （第 23 周同一块功能连坏两次，T37/T39）。改 `index.html` 里用到的字段时，
  **夹具要与真实数据字段一致**——T43 就是夹具里手写了 `doc_type`、真数据没有它，测试全绿而界面错；
- **界面上的话不许说"做了但实际没做"的事**：横幅/计数这类展示字段必须来自计算结果，
  不能由"开关开着"推断（T41：界面说"带上了上一问"，日志里根本没拼）；
- **给使用者的示例必须能直接用**：口令、URL、命令都会被原样照抄，
  中文占位符害过一次（T40：HTTP 头按 ISO-8859-1 传，中文口令让请求发不出去）；
- **测试不许假设本地语料 / 索引存在**：`data/` 在 `.gitignore` 里，**CI 上没有**——
  本地绿、CI 红就是这么来的（T51：一条"默认索引位置与 cwd 无关"的测试顺手加了句
  `assert path.exists()`）。要证明"位置对不对"就对比路径，别去戳磁盘；
  **这条被违反了两次**（T54：断言 `main(["--check"]) == 0`，而 `--check` 在索引不就绪时
  **正确地**返回 1）。所以别再靠记性——**凡是要跑 `--check` 的测试，一律先在 `tmp_path` 里
  自建索引**（三个空文件就够，`--check` 只看在不在）并把 `NOTES_QA_INDEX` 指过去；
- **文档里的数字要么给命令、要么带口径**：写过三次的东西不该第四次靠人记得改
  （T56：`657/2501`、`523/3073`、`574 条` 全是"语料或使用变了、文档没变"，而且没有任何测试
  会发现）。现在有两条守卫测试兜着：README 不许写裸累加值；"N 篇 / M 片段"必须等于
  `data/index/meta.json`。**别在文档里手抄会变的数**；
- **改 MCP 客户端配置时，新增条目必须包在 `- insert:` 里**：顶层直列只按 id 覆盖已有条目，
  新 id 会被**静默忽略**——不报错、不生效，表现只是"工具一直不出现"（2026-11-02 接 DSH 时踩到，
  模型因此绕去自己写脚本调函数，看着像成功）。接线见 `notes-qa/mcp_server/README.md`；
- **本机 pytest 突然成片 error、单条却能过**：先怀疑 IDE 扩展注入的 `sitecustomize`
  （典型报错 `safe-delete ... EPERM` 或 `No usable temporary directory`）。用
  `$env:PYTHONPATH=''; uv run python -E -m pytest` 对照跑一次就能分辨，别急着改代码；
- **Windows 上开发**：命令用 PowerShell，超过三行的脚本写成临时 `.py` 文件再跑
  （`python -c "长字符串"` 的引号会被 PowerShell 吃掉）；
- **跑 pytest 需要管理员权限**（或开 Windows 开发者模式）：普通用户建不了文件符号链接，
  会有 1 条 skip。这是平台限制，不是代码 bug。
- **`process_ai` 不许 import `notes-qa` 的任何东西**。允许的反向只有两条边，性质相同
  （读规则库、只读无状态）：
  ① `notes-qa/mcp_server` → `process_ai`（挂 `check_nc_program`）；
  ② `notes-qa/rag/dual_source` → `process_ai`（双来源问答要同时用两侧）。
  加第三条边之前先问：能不能把逻辑放进 `process_ai` 并注入回调？只有"必须同时读索引"的
  场景才配开新边。这条有测试兜着（`process-ai/tests/test_package_boundary.py`，
  在干净子进程里查 `sys.modules`）；改完要跑它——反向依赖一旦成立，
  检查器就装不到"只有 Python"的机器上了；
- **新加的检查规则必须带 `basis` + `basis_kind`**（standard / manual / inference 三档，
  `process_ai/rules.py`）。把"我的推断"写成"标准"，使用者会以为检查器说了算——
  这是这类工具最容易犯、也最难被发现的错；
- **`process-ai` 的样例一文件只错一处**：测试断言的是"命中集合恰好等于预期"，
  加样例时别顺手多塞一个错——多条规则互相掩盖时，测试会绿而规则是坏的。
- **状态机只走 `ALLOWED_TRANSITIONS`**：想加一条边，先想清楚它是"流程触发"还是"人工触发"。
  人工动作用 `by="replay"` 那条专用边，别给普通迁移开回退口——开了就再也说不清
  "这条任务是正常走完的，还是被跳过几步的"；
- **只有超时可以重试，错误码不许重试**：错误码是确定性问题，重试只会把它拖成偶发问题
  （`statemachine.py::run_task`）。加新节点时照这个口径分失败类型；
- **不要提交 `.tasks/`**：那是跑出来的产物（`task.json` / 程序 / 检查报告 / 流水），
  和 `data/` 同一个道理；已在 `.gitignore`。
- **工艺规则必须有出处，且演示数据不许伪装成论文**：`craft_rules.py` 里 `origin=demo`
  的 `source` 必须以 `demo/` 开头，`origin=extracted` 不许用这个前缀。加规则时别绕过这条——
  它防的是"演练用的假数据被当真规则用"（同 T43 的形状）；
- **规则库只给提示，不判对错**：`craft_rules.py` 的过滤结果要原样带出处给使用者，
  不许在措辞上暗示"系统认为这样加工是对的"。裁决权在工艺员，这条边界与检查器一致。

## 本机进程完整性（2026-11-02 实测，别再归因错）

这台机器上 **`uv run python` 跑在低完整性级别**，写不了 `agent-learning/` 与 `.github/`：

| 跑的是谁 | 完整性 |
| --- | --- |
| PowerShell / IDE | Medium（`S-1-16-8192`） |
| uv 管理的 base python（`AppData\Roaming\uv\python\...`） | **Medium** |
| `.venv\Scripts\python.exe`（uv 的 trampoline 启动器，45 KB） | **Low（`S-1-16-4096`）** |

低完整性进程写不了更高标签的目录（No-Write-Up），所以只有 **Low 标签**的目录能写：
仓库根、`.tmp/`、`.pytest-tmp/`（都是被 Python 自己创建后继承来的）。
**这不是"公司策略"、不是 ACL、不是 junction、不是 Python 垫片**——逐条实测排除过；
`fltmc filters` 也全是微软自带驱动。

三条容易踩的坑：

1. **`os.access(dir, os.W_OK)` 会说谎**：它只看 DACL，对完整性级别视而不见，永远 `True`。
   要判断能不能写，只能**真写一个探针文件**（`rag/craft_extract.py::check_writable` 就是这么做的）；
2. **`Get-Acl` 看不出来**：完整性标签在 SACL 里，要用 `icacls <目录>`（会打印
   `Mandatory Label\Low|Medium Mandatory Level`）；
3. **同一个目录里 `powershell` 能写、`python` 不能**，这不是"用户的权限不同"，是进程的 IL 不同。

自检一行（`4096` = Low，`8192` = Medium）：

```powershell
uv run python -c "import subprocess;print(subprocess.run(['whoami','/groups'],capture_output=True).stdout.decode('gbk','replace').split('S-1-16')[1][:8])"
```

两种处理，**都不许改代码的默认路径去迁就它**：

- 需要写盘时用**管理员终端**（High 不受 No-Write-Up 限制）；
- 或把目标目录的标签降低（**可逆**，但有安全代价：该目录里任何低完整性进程都能改）：
  `icacls agent-learning\process-ai\rules /setintegritylevel (OI)(CI)L`
  → 恢复：`icacls agent-learning\process-ai\rules /setintegritylevel (OI)(CI)M`

## 关于沙箱网络（2026-09-22 修正）

`AGENTS.md` 此前写"不要在 Codex 沙箱里跑模型评估——沙箱没有网络"。
第 13 周实测：沙箱内 `https://api.deepseek.com` 可达（`codex doctor` 的到达性探针 +
8 次真实调用全部成功）。**真正的约束不是"没网络"，而是"会花 token，所以要带超时、
要限量、要记账"**。离线任务仍优先用 `uv run pytest -q` / `--unit-only`。

**DSH（DeepSeek Harness）的沙箱是另一套**（2026-11-02 实测）：它的 shell 是低完整性，
`agent-learning/notes-qa` 下**写文件、删文件都会被拒**——在那里生成的临时脚本，得回到普通
PowerShell 里删；`uv run` 也可能因为 `%LOCALAPPDATA%\uv\cache` 不可写而失败，直接调
`.venv\Scripts\python.exe` 就行。这两条与 MCP server 本身无关（server 是客户端用我们指定的
venv 解释器直接拉起的子进程，不走它的沙箱 shell），但排查时最容易背锅。