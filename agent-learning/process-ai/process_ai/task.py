"""任务实体、状态与迁移守卫（第五阶段 H2）。

方案的十个状态先砍到 **4 个主状态 + 2 个非正常终态**：

```text
待解析 --parse--> 待生成 --generate--> 待检查 --check--> 完成
   |                  |                   |
   +------------------+-------------------+--> 异常（可定位的错误，如需求单缺字段、CAM 错误码）
                                         +--> 待人工（原因不明或需要人看：超时、产物缺失、检查不通过）
```

为什么把"异常"和"待人工"分开：两者对**下一步动作**的要求不同。异常是"改输入再跑"，
待人工是"有人得看一眼"。合成一个状态，运维就只能靠读日志猜。

三条设计规矩（都是踩过的地方换来的）：

1. **迁移只能走 `ALLOWED_TRANSITIONS`**，非法迁移直接抛 —— 状态机若允许"想跳就跳"，
   它就退化成五个字符串常量；
2. **`replay` 是唯一允许"从任意状态回到待解析"的触发者**，而且必须留下记录。
   重放是人工动作，不是流程的一部分；产物原地覆盖（幂等，见 `statemachine.py`）——
   这条是验收 ③ 的实现方式；
3. **每个迁移都写两处**：`task.json` 里的 `history`（人看）与 `tasks.log`（机器读，
   JSONL 一行一条）。只写一处的话，"查这次为什么待人工"要翻整棵目录。
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path


class TaskState(StrEnum):
    PENDING_PARSE = "待解析"
    PENDING_GENERATE = "待生成"
    PENDING_CHECK = "待检查"
    DONE = "完成"
    FAILED = "异常"
    NEEDS_REVIEW = "待人工"


ALLOWED_TRANSITIONS: dict[TaskState, frozenset[TaskState]] = {
    TaskState.PENDING_PARSE: frozenset(
        {TaskState.PENDING_GENERATE, TaskState.FAILED, TaskState.NEEDS_REVIEW}
    ),
    TaskState.PENDING_GENERATE: frozenset(
        {TaskState.PENDING_CHECK, TaskState.FAILED, TaskState.NEEDS_REVIEW}
    ),
    TaskState.PENDING_CHECK: frozenset(
        {TaskState.DONE, TaskState.FAILED, TaskState.NEEDS_REVIEW}
    ),
    TaskState.DONE: frozenset(),
    TaskState.FAILED: frozenset(),
    TaskState.NEEDS_REVIEW: frozenset(),
}

REPLAY = "replay"
"""重放触发者的名字。状态机里**只有它**能回退到 `PENDING_PARSE`。"""

TASK_ID_PATTERN = re.compile(r"^TURN-(\d{4})-(\d{4})$")


class IllegalTransition(RuntimeError):
    """迁移不被允许。宁可炸掉，也不要留下一个"看起来很顺"的错状态。"""


@dataclass(frozen=True)
class Transition:
    """一次迁移。字段就是"谁 / 什么时候 / 从哪到哪 / 为什么 / 多久 / 产出什么"。"""

    at: str
    frm: str
    to: str
    by: str
    reason: str = ""
    elapsed_ms: int = 0
    artifacts: tuple[str, ...] = ()

    def to_dict(self) -> dict:
        return {
            "at": self.at,
            "from": self.frm,
            "to": self.to,
            "by": self.by,
            "reason": self.reason,
            "elapsed_ms": self.elapsed_ms,
            "artifacts": list(self.artifacts),
        }


@dataclass
class Task:
    """一条工序链的任务实体。编号形如 `TURN-2026-0001`。"""

    task_id: str
    state: TaskState = TaskState.PENDING_PARSE
    artifacts: dict[str, str] = field(default_factory=dict)
    """`名字 → 相对 store 根的路径`。**存相对路径**：仓库会换机器、换盘符。"""

    attempts: dict[str, int] = field(default_factory=dict)
    history: list[Transition] = field(default_factory=list)

    def transition(
        self,
        to: TaskState,
        *,
        by: str,
        reason: str = "",
        elapsed_ms: int = 0,
        artifacts: tuple[str, ...] = (),
    ) -> Transition:
        """推进状态并留痕。非法迁移抛 `IllegalTransition`。"""
        if by == REPLAY:
            if to is not TaskState.PENDING_PARSE:
                raise IllegalTransition(f"replay 只能回到待解析，不能到 {to}")
        elif to not in ALLOWED_TRANSITIONS[self.state]:
            raise IllegalTransition(f"{self.state} 不允许迁移到 {to}（触发者 {by}）")

        record = Transition(
            at=datetime.now(UTC).isoformat(timespec="seconds"),
            frm=str(self.state),
            to=str(to),
            by=by,
            reason=reason,
            elapsed_ms=elapsed_ms,
            artifacts=artifacts,
        )
        self.history.append(record)
        self.state = to
        return record

    def to_dict(self) -> dict:
        return {
            "task_id": self.task_id,
            "state": str(self.state),
            "artifacts": dict(self.artifacts),
            "attempts": dict(self.attempts),
            "history": [record.to_dict() for record in self.history],
        }

    @classmethod
    def from_dict(cls, data: dict) -> Task:
        return cls(
            task_id=data["task_id"],
            state=TaskState(data.get("state", TaskState.PENDING_PARSE)),
            artifacts=dict(data.get("artifacts") or {}),
            attempts=dict(data.get("attempts") or {}),
            history=[
                Transition(
                    at=record.get("at", ""),
                    frm=record.get("from", ""),
                    to=record.get("to", ""),
                    by=record.get("by", ""),
                    reason=record.get("reason", ""),
                    elapsed_ms=int(record.get("elapsed_ms") or 0),
                    artifacts=tuple(record.get("artifacts") or ()),
                )
                for record in data.get("history") or []
            ],
        )


def _write_json_atomic(path: Path, payload: dict) -> None:
    """先写 `.tmp` 再 `os.replace`：中途崩掉也不会留下半个 JSON。

    为什么不直接 `write_text`：任务文件就是这条链的"账本"，读到半截 JSON 的后果
    是"任务看起来没失败，但状态读不出来"——比直接失败更难查。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    os.replace(tmp, path)


DEFAULT_ROOT = Path(__file__).resolve().parents[1] / ".tasks"
"""任务落盘默认位置：**包旁边**的 `process-ai/.tasks/`（已 gitignore）。

按模块位置算、不看 cwd：MCP 客户端 / 子进程拉起时 cwd 不由我们决定（台账 T48）。
工具的运行数据就该待在工具旁边，和 `notes-qa/data/` 一个道理。
写不进去时抛 `PermissionError`，由 `task_cli` 翻译成一句可操作的说明——
**不自动换地方落盘**（静默换落点会把环境差异藏起来）。
"""


@dataclass(frozen=True)
class Feedback:
    """人对某条规则的一次判断：采纳 / 否决 / 拿不准。

    为什么要记：规则库现在只有"产出"和"核留"两个数字，两者都是**我一个人的判断**。
    真正能回答"这条规则在实际用的时候管不管用"的，是有人看了提示之后的选择记录。
    这是研究计划里"闭环"那一步的唯一数据来源，也是唯一不靠抽取就能积累的数据。
    """

    task_id: str
    rule_id: str
    verdict: str
    why: str = ""
    at: str = ""

    def to_dict(self) -> dict:
        return {
            "task_id": self.task_id,
            "rule_id": self.rule_id,
            "verdict": self.verdict,
            "why": self.why,
            "at": self.at,
        }


VERDICTS = {"adopt": "采纳", "reject": "否决", "unsure": "拿不准"}
"""三档之外不给选：`部分采纳` 这种说法事后没法统计，也说不清到底改了什么。"""


class TaskStore:
    """任务的落盘：`<root>/tasks/TURN-.../` 放产物，`<root>/tasks.log` 放流水。"""

    def __init__(self, root: str | Path) -> None:
        # 落盘位置一律**先归一成绝对路径**：产物路径会写进 task.json，
        # 相对路径在"换个 cwd 再读"时就指到别处去了（T48 那个坑的同一个形状）
        self.root = Path(root).expanduser().resolve()
        self.tasks_dir = self.root / "tasks"
        self.log_path = self.root / "tasks.log"

    def dir_for(self, task_id: str) -> Path:
        return self.tasks_dir / task_id

    def file_for(self, task_id: str) -> Path:
        return self.dir_for(task_id) / "task.json"

    def exists(self, task_id: str) -> bool:
        return self.file_for(task_id).exists()

    def next_id(self, year: int) -> str:
        """扫目录取同年度最大序号 +1。**不做全局计数器文件**——两份真相必然漂移。"""
        self.tasks_dir.mkdir(parents=True, exist_ok=True)
        best = 0
        for child in self.tasks_dir.iterdir():
            matched = TASK_ID_PATTERN.match(child.name)
            if matched and int(matched.group(1)) == year:
                best = max(best, int(matched.group(2)))
        return f"TURN-{year}-{best + 1:04d}"

    def create(self, *, year: int | None = None) -> Task:
        task = Task(task_id=self.next_id(year or datetime.now(UTC).year))
        self.save(task)
        return task

    def load(self, task_id: str) -> Task:
        path = self.file_for(task_id)
        if not path.exists():
            raise FileNotFoundError(f"没有这个任务：{task_id}（{path}）")
        return Task.from_dict(json.loads(path.read_text(encoding="utf-8")))

    def save(self, task: Task) -> None:
        _write_json_atomic(self.file_for(task.task_id), task.to_dict())

    # ---- 人工反馈（闭环） ----

    def feedback_path(self) -> Path:
        """所有反馈写进**一个** jsonl：按任务分目录会让"统计全部"变成翻目录。"""
        return self.root / "feedback.jsonl"

    def add_feedback(
        self, task_id: str, rule_id: str, verdict: str, why: str = ""
    ) -> Feedback:
        if verdict not in VERDICTS:
            raise ValueError(
                f"verdict 只能是 {'/'.join(VERDICTS)}，实际是 {verdict!r}"
            )
        if not self.exists(task_id):
            raise FileNotFoundError(f"没有这个任务：{task_id}")
        rule_id = rule_id.strip().upper()
        if not rule_id:
            raise ValueError("rule_id 不能为空")
        entry = Feedback(
            task_id=task_id,
            rule_id=rule_id,
            verdict=verdict,
            why=why.strip(),
            at=datetime.now(UTC).isoformat(timespec="seconds"),
        )
        self.feedback_path().parent.mkdir(parents=True, exist_ok=True)
        with self.feedback_path().open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry.to_dict(), ensure_ascii=False) + "\n")
        return entry

    def load_feedback(self) -> list[Feedback]:
        path = self.feedback_path()
        if not path.exists():
            return []
        out: list[Feedback] = []
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                out.append(Feedback(**json.loads(line)))
        return out

    def feedback_stats(self) -> dict:
        """按规则聚合：同一条规则被采纳几次、否决几次。

        **同一任务对同一规则的重复提交只算最后一次**：改主意是正常事，
        两次都算会让"采纳率"随操作次数漂移。
        """
        latest: dict[tuple[str, str], Feedback] = {}
        for entry in self.load_feedback():
            latest[(entry.task_id, entry.rule_id)] = entry
        by_verdict = {name: 0 for name in VERDICTS}
        by_rule: dict[str, dict[str, int]] = {}
        for entry in latest.values():
            by_verdict[entry.verdict] += 1
            bucket = by_rule.setdefault(entry.rule_id, {name: 0 for name in VERDICTS})
            bucket[entry.verdict] += 1
        total = sum(by_verdict.values())
        return {
            "total": total,
            "by_verdict": by_verdict,
            "by_rule": dict(sorted(by_rule.items())),
            "adopt_rate": round(by_verdict["adopt"] / total, 3) if total else None,
        }

    def append_log(self, task: Task, record: Transition) -> None:
        """流水一行一条，JSONL。**只追加**：改历史就等于伪造历史。"""
        self.root.mkdir(parents=True, exist_ok=True)
        line = json.dumps(
            {"task_id": task.task_id, **record.to_dict()},
            ensure_ascii=False,
        )
        with self.log_path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(line + "\n")

    def list_tasks(self) -> list[str]:
        if not self.tasks_dir.exists():
            return []
        return sorted(
            child.name
            for child in self.tasks_dir.iterdir()
            if child.is_dir() and TASK_ID_PATTERN.match(child.name)
        )
