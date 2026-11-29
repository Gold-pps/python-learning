"""人工反馈的落盘与汇总（网页那一侧）。

与 `process-ai` 的 `task feedback` **共用同一个文件**（`process-ai/.tasks/feedback.jsonl`），
只是 `task_id` 写成 `web-<会话号>`：

- 一个页面会话算一个"任务"——同一会话里对同一条规则改主意，只算最后一次，
  和命令行那边的口径一致；
- 换一个会话（刷新页面）算另一条记录，这样"同一条规则被采纳几次"才数得出来。

不 import `process_ai`：web 与 process-ai 是两套包，只为写一行 JSON 建立依赖不值得。
代价是两边的去重口径要各自实现一遍——所以两处都钉了测试。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

VERDICTS = {"adopt": "采纳", "reject": "否决", "unsure": "拿不准"}
"""只给三档："部分采纳"事后没法统计，也说不清改了什么。"""

DEFAULT_PATH = Path(__file__).resolve().parents[2] / "process-ai" / ".tasks" / "feedback.jsonl"


def append(
    path: Path | str,
    *,
    session: str,
    rule_id: str,
    verdict: str,
    why: str = "",
) -> dict:
    """追加一条反馈。**不做去重写回**：jsonl 只追加，去重在读的时候做。"""
    if verdict not in VERDICTS:
        raise ValueError(f"verdict 只能是 {'/'.join(VERDICTS)}，实际是 {verdict!r}")
    session = (session or "").strip()
    if not session:
        raise ValueError("session 不能为空（前端每次打开页面生成一个）")
    rule_id = (rule_id or "").strip().upper()
    if not rule_id:
        raise ValueError("rule_id 不能为空")

    entry = {
        "task_id": f"web-{session}",
        "rule_id": rule_id,
        "verdict": verdict,
        "why": (why or "").strip(),
        "at": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return entry


def load(path: Path | str) -> list[dict]:
    target = Path(path)
    if not target.exists():
        return []
    out: list[dict] = []
    for line in target.read_text(encoding="utf-8").splitlines():
        if line.strip():
            out.append(json.loads(line))
    return out


def stats(path: Path | str) -> dict:
    """按 (会话, 规则) 取最后一条再统计——与命令行那边同一个口径。"""
    latest: dict[tuple[str, str], dict] = {}
    for entry in load(path):
        latest[(entry.get("task_id", ""), entry.get("rule_id", ""))] = entry

    by_verdict = {name: 0 for name in VERDICTS}
    by_rule: dict[str, dict[str, int]] = {}
    by_source = {"web": 0, "task": 0}
    for entry in latest.values():
        verdict = entry.get("verdict")
        if verdict not in by_verdict:
            continue
        by_verdict[verdict] += 1
        bucket = by_rule.setdefault(entry["rule_id"], {name: 0 for name in VERDICTS})
        bucket[verdict] += 1
        source = "web" if str(entry.get("task_id", "")).startswith("web-") else "task"
        by_source[source] += 1

    total = sum(by_verdict.values())
    return {
        "total": total,
        "by_verdict": by_verdict,
        "by_rule": dict(sorted(by_rule.items())),
        "by_source": by_source,
        "adopt_rate": round(by_verdict["adopt"] / total, 3) if total else None,
    }
