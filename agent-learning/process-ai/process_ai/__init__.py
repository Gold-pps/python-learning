"""工艺智能（process-ai）：G 代码静态检查 + 工序链任务编排 + 结构化工艺规则库。

- 第 1 周：`check_program`（8 条规则的静态检查）
- 第 2 周：`Task` / `TaskStore` / `run_task` / `FakeCamNode`（任务状态机 + 假 CAM 节点）
- 第 3 周：`CraftRule` / `RuleBase` / `PartContext`（带出处的工艺规则，按零件条件过滤）

对外只暴露这几样，且**导入本包没有任何副作用**（不读盘、不建索引、不联网）：

```python
from process_ai import PartContext, RuleBase

base = RuleBase.load("samples/craft_rules_demo.jsonl")
for hit in base.match(PartContext(material="45钢", features=("外圆",), operation="粗车")):
    print(hit.rule.statement, hit.hits, hit.rule.citations)
```

边界：检查器只查**语法与结构一致性**，不判"这个工艺对不对"；编排只证明"链跑得稳、
可追溯"，不证明"程序能加工出合格零件"；规则库给的是**带出处的提示**，
裁决权在工艺员——三者都不承诺专业正确性，这是刻意的。
"""

from __future__ import annotations

from .craft_rules import (
    CraftRule,
    Evidence,
    Match,
    PartContext,
    RuleBase,
    RuleSchemaError,
    load_rules,
    match_rule,
)
from .fake_cam import CamRequest, CamResult, FakeCamNode
from .nc_check import MAX_PROGRAM_CHARS, Issue, Report, TravelLimits, check_program
from .rules import RULES, Rule
from .statemachine import RunResult, run_task, show_task
from .task import (
    ALLOWED_TRANSITIONS,
    IllegalTransition,
    Task,
    TaskState,
    TaskStore,
    Transition,
)

__all__ = [
    "ALLOWED_TRANSITIONS",
    "MAX_PROGRAM_CHARS",
    "RULES",
    "CamRequest",
    "CamResult",
    "CraftRule",
    "Evidence",
    "FakeCamNode",
    "IllegalTransition",
    "Issue",
    "Match",
    "PartContext",
    "Report",
    "Rule",
    "RuleBase",
    "RuleSchemaError",
    "RunResult",
    "Task",
    "TaskState",
    "TaskStore",
    "Transition",
    "TravelLimits",
    "check_program",
    "load_rules",
    "match_rule",
    "run_task",
    "show_task",
]
