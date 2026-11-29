"""`python -m process_ai` 的入口（在 `agent-learning/process-ai` 下跑）。

```text
python -m process_ai <程序文件>                       # G 代码静态检查（第 1 周）
python -m process_ai check <程序文件>                 # 同上，显式写法
python -m process_ai task run <需求单.json>           # 工序链任务（第 2 周）
python -m process_ai task show <任务编号>
python -m process_ai rules --file <规则.jsonl> --material 45钢 --feature 外圆   # 工艺规则过滤（第 3 周）
```
"""

from __future__ import annotations

import sys

from . import craft_rules, nc_check, part_import_cli, task_cli


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] == "task":
        return task_cli.main(args[1:])
    if args and args[0] == "rules":
        return craft_rules.main(args[1:])
    if args and args[0] in {"import-part", "import"}:
        return part_import_cli.main(args[1:])
    if args and args[0] in {"check", "nc"}:
        args = args[1:]
    return nc_check.main(args)


raise SystemExit(main())
