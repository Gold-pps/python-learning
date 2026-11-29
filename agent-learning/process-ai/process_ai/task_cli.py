"""`python -m process_ai task ...`：跑一条任务、看一个任务（第五阶段 H2）。

演示"注入一次失败"只要加一个参数，不用改代码：

```powershell
# 第 1 次调用超时，重试第 2 次成功
uv run python -m process_ai task run samples\\part_turn_01.json --cam-fail-times 1 --cam-timeout

# 每次都超时 → 重试 1 次后转人工（验收 ②）
uv run python -m process_ai task run samples\\part_turn_01.json --cam-fail-times 99 --cam-timeout

# 报成功但产物为空 → 转人工
uv run python -m process_ai task run samples\\part_turn_01.json --drop-artifact
```
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .fake_cam import FakeCamNode
from .nc_check import ControllerProfile, _forgiving_stdout
from .statemachine import DEFAULT_RULES_PATH, run_task, show_task
from .task import DEFAULT_ROOT, VERDICTS, TaskState, TaskStore

EXIT_DONE = 0
EXIT_NEEDS_REVIEW = 1
EXIT_FAILED = 2

_FALLBACK_ROOT = DEFAULT_ROOT.parents[2] / ".tmp" / ".tasks"
"""落盘失败时建议的替代位置（仓库根下，Git 已忽略）。**只写进提示，不自动切换。**"""


def _write_problem(root: str, exc: OSError) -> str:
    """把 `PermissionError` 翻译成一句能照做的话。

    这台机器上踩过的形态：进程以**低完整性**运行，写不了更高完整性标签的目录，
    报错是 `PermissionError: [WinError 5]`，和"普通权限不足"长得一模一样，
    而且 `os.access` 会骗你说能写（2026-11-02 实测）。
    """
    return (
        f"写不进任务目录：{root}（{type(exc).__name__}: {exc}）\n"
        "常见原因：当前 Python 以**低完整性级别**运行，写不了更高完整性标签的目录。\n"
        '确认：uv run python -c "import subprocess;'
        "print(subprocess.run(['whoami','/groups'],capture_output=True)"
        ".stdout.decode('gbk','replace').split('S-1-16')[1][:8])\"（4096=Low，8192=Medium）\n"
        f"处理：用管理员终端跑，或加 --root 指到可写位置，例如 {_FALLBACK_ROOT}"
    )


def _rule_attributes(rules_path: Path) -> dict[str, dict]:
    """规则编号 → 它的"长相"（限没限材料/刀具/阶段、是抽出来的还是人工录的）。

    为什么要按这个分组：等数据攒起来，要回答的不是"哪条被采纳"，
    而是"**哪类规则**容易被采纳"——限定了材料的，还是全场景泛泛而谈的。
    """
    from .craft_rules import RuleSchemaError, load_rules

    try:
        rules = load_rules(rules_path)
    except (RuleSchemaError, OSError):  # 规则库读不了不该拖累"看反馈"本身
        return {}
    out: dict[str, dict] = {}
    for rule in rules:
        applies = rule.applies_to
        out[rule.rule_id] = {
            "材料": bool(applies.get("materials")),
            "刀具": bool(applies.get("tools")),
            "阶段": bool(applies.get("stage")),
            "来源": "人工录入" if rule.origin == "manual" else "抽取",
        }
    return out


def _scope_groups(stats: dict, attributes: dict[str, dict]) -> dict[str, dict[str, int]]:
    """把逐规则的结果按"长相"汇总。一条规则可能同时限材料与刀具，分别计数。"""
    groups: dict[str, dict[str, int]] = {}
    for rule_id, bucket in stats["by_rule"].items():
        attrs = attributes.get(rule_id) or {}
        tags = [f"限定{name}" for name in ("材料", "刀具", "阶段") if attrs.get(name)]
        tags.append("全场景" if not attrs.get("材料") and not attrs.get("刀具") and not attrs.get("阶段") else "")
        tags = [tag for tag in tags if tag]
        tags.append(f"来源：{attrs.get('来源', '抽取')}")
        for tag in tags:
            slot = groups.setdefault(tag, {name: 0 for name in VERDICTS})
            for verdict, num in bucket.items():
                slot[verdict] += num
    return dict(sorted(groups.items()))


def _feedback_command(store: TaskStore, args) -> int:
    """记一条人工判断，或打印汇总。"""
    _forgiving_stdout()
    if args.stats:
        stats = store.feedback_stats()
        if not stats["total"]:
            print("还没有任何人工反馈。先跑一条任务，再用 feedback 记一条。")
            return EXIT_DONE
        print(f"人工反馈 {stats['total']} 条｜采纳率 {stats['adopt_rate']:.0%}")
        for verdict, label in VERDICTS.items():
            print(f"  {label}：{stats['by_verdict'][verdict]} 条")

        groups = _scope_groups(stats, _rule_attributes(Path(args.rules)))
        if groups:
            print("按规则属性（一条规则可能同时计入多行）：")
            for tag, bucket in groups.items():
                total = sum(bucket.values())
                rate = f"{bucket['adopt'] / total:.0%}" if total else "—"
                print(f"  {tag}：{total} 条，采纳率 {rate}")

        print("按规则：")
        for rule_id, bucket in stats["by_rule"].items():
            bits = "，".join(
                f"{VERDICTS[name]} {num}" for name, num in bucket.items() if num
            )
            print(f"  {rule_id}：{bits}")

        if args.export:
            import csv

            target = Path(args.export)
            with target.open("w", encoding="utf-8-sig", newline="") as handle:
                writer = csv.writer(handle)
                writer.writerow(["规则", "采纳", "否决", "拿不准", "限材料", "限刀具", "限阶段", "来源"])
                for rule_id, bucket in stats["by_rule"].items():
                    attrs = _rule_attributes(Path(args.rules)).get(rule_id, {})
                    writer.writerow(
                        [
                            rule_id,
                            bucket["adopt"],
                            bucket["reject"],
                            bucket["unsure"],
                            "是" if attrs.get("材料") else "否",
                            "是" if attrs.get("刀具") else "否",
                            "是" if attrs.get("阶段") else "否",
                            attrs.get("来源", ""),
                        ]
                    )
            print(f"已导出：{target}")
        return EXIT_DONE

    if args.pending:
        if not args.task_id:
            print("要列出未判的规则，需要给任务号", file=sys.stderr)
            return EXIT_FAILED
        try:
            task = store.load(args.task_id)
        except FileNotFoundError as exc:
            print(str(exc), file=sys.stderr)
            return EXIT_FAILED
        rel = task.artifacts.get("rules")
        if not rel:
            print(f"{args.task_id} 没有规则产物（可能是 --no-rules 跑的）", file=sys.stderr)
            return EXIT_FAILED
        payload = json.loads((store.root / rel).read_text(encoding="utf-8"))
        judged = {entry.rule_id for entry in store.load_feedback() if entry.task_id == args.task_id}
        hits = [hit for hit in payload.get("hits") or [] if hit["rule_id"] not in judged]
        if not hits:
            print(f"{args.task_id} 的 {len(judged)} 条命中规则都已判过。")
            return EXIT_DONE
        print(f"{args.task_id}：命中 {len(judged) + len(hits)} 条，还有 {len(hits)} 条没判")
        for hit in hits:
            print(f"  {hit['rule_id']}  {hit['statement'][:48]}")
        print("判一条：task feedback <任务号> --rule CR-xxxx --verdict adopt|reject|unsure")
        return EXIT_DONE

    if not (args.task_id and args.rule and args.verdict):
        print(
            "要写入需要三个参数：任务号 --rule --verdict；只查汇总用 --stats",
            file=sys.stderr,
        )
        return EXIT_FAILED
    try:
        entry = store.add_feedback(
            args.task_id, args.rule, args.verdict, why=args.why
        )
    except (FileNotFoundError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return EXIT_FAILED
    print(
        f"已记录：{entry.task_id} {entry.rule_id} {VERDICTS[entry.verdict]}"
        + (f"（{entry.why}）" if entry.why else "")
    )
    return EXIT_DONE


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m process_ai task",
        description="工序链任务：解析 → 候选程序生成 → 静态检查（无 NX 许可证，用假节点）",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="跑一条任务（不写 --task-id 就是新建）")
    run.add_argument("spec", help="零件需求单 JSON")
    run.add_argument(
        "--root",
        default=str(DEFAULT_ROOT),
        help=f"任务落盘目录（默认 {DEFAULT_ROOT}，按模块位置算、不看 cwd）",
    )
    run.add_argument(
        "--task-id", default=None, help="重放已有任务：产物原地覆盖，不新建目录"
    )
    run.add_argument(
        "--max-retries", type=int, default=1, help="超时重试上限（默认 1）"
    )
    run.add_argument(
        "--rules",
        default=None,
        help=(
            "规则库 JSONL（默认 process-ai/rules/工艺规则-抽取.jsonl）。"
            "命中的规则写进 rules.json，**只作提示、不影响 CAM 生成什么**"
        ),
    )
    run.add_argument(
        "--no-rules",
        action="store_true",
        help="不查规则库（复现 H2 行为 / 规则库临时不可用时用）",
    )
    run.add_argument(
        "--controller",
        default=None,
        help=(
            "控制器档案 JSON（代码表 + 行程），决定静态检查按什么判。"
            "不给就用出厂示例档案——那份的代码表与行程没按实机核对过"
        ),
    )
    run.add_argument(
        "--cam-fail-times",
        type=int,
        default=0,
        help="前 N 次 CAM 调用失败（演示注入用）",
    )
    run.add_argument(
        "--cam-timeout", action="store_true", help="失败用「超时」表达（可重试）"
    )
    run.add_argument(
        "--cam-error", default="CAM_BUSY", help="失败用这个错误码表达（不重试）"
    )
    run.add_argument(
        "--drop-artifact", action="store_true", help="模拟 CAM 报成功但产物为空"
    )
    run.add_argument("--json", action="store_true", help="输出 JSON（给程序读）")

    show = sub.add_parser("show", help="看一个任务的状态 / 产物 / 迁移记录")
    show.add_argument("task_id")
    show.add_argument(
        "--root", default=str(DEFAULT_ROOT), help="任务落盘目录（默认仓库根的 .tasks）"
    )

    feedback = sub.add_parser(
        "feedback", help="记录/查看人工对规则的采纳情况（闭环数据）"
    )
    feedback.add_argument("task_id", nargs="?", help="任务号；只查汇总时可省")
    feedback.add_argument("--rule", default=None, help="规则编号，如 CR-0095")
    feedback.add_argument(
        "--verdict",
        default=None,
        choices=sorted(VERDICTS),
        help="adopt=采纳 / reject=否决 / unsure=拿不准",
    )
    feedback.add_argument("--why", default="", help="一句话理由（人不看统计会看它）")
    feedback.add_argument("--stats", action="store_true", help="只看汇总，不写入")
    feedback.add_argument(
        "--rules",
        default=str(DEFAULT_RULES_PATH),
        help="规则库路径（统计时按规则属性分组要用；读不到不影响总数）",
    )
    feedback.add_argument("--export", default=None, help="把逐规则汇总导出成 CSV")
    feedback.add_argument(
        "--pending",
        action="store_true",
        help="列出这条任务里**还没判过**的命中规则（不知道点什么时用它）",
    )
    feedback.add_argument("--root", default=str(DEFAULT_ROOT))

    args = parser.parse_args(argv)
    store = TaskStore(args.root)

    if args.command == "feedback":
        return _feedback_command(store, args)

    if args.command == "show":
        _forgiving_stdout()
        try:
            print(show_task(store, args.task_id))
        except FileNotFoundError as exc:
            print(str(exc), file=sys.stderr)
            return EXIT_FAILED
        return EXIT_DONE

    cam = None
    if args.cam_fail_times or args.drop_artifact:
        cam = FakeCamNode(
            fail_times=args.cam_fail_times,
            timeout=args.cam_timeout,
            error_code=args.cam_error,
            drop_artifact=args.drop_artifact,
        )

    controller = None
    if args.controller:
        try:
            controller = ControllerProfile.load(args.controller)
        except ValueError as exc:  # 档案写错要给"能照着改"的话，不是 traceback
            print(str(exc), file=sys.stderr)
            return EXIT_FAILED

    try:
        rules_kwargs = {"use_rules": not args.no_rules}
        if args.rules:
            rules_kwargs["rules_path"] = args.rules
        result = run_task(
            store,
            args.spec,
            task_id=args.task_id,
            cam=cam,
            max_retries=args.max_retries,
            controller=controller,
            **rules_kwargs,
        )
    except OSError as exc:
        # 落盘失败要给"能照做"的话，不是一条 traceback
        print(_write_problem(args.root, exc), file=sys.stderr)
        return EXIT_FAILED

    if args.json:
        payload = result.task.to_dict() | {"ok": result.ok, "summary": result.summary}
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        _forgiving_stdout()
        print(result.summary)
        print()
        print(show_task(store, result.task_id))

    if result.ok:
        return EXIT_DONE
    return EXIT_FAILED if result.state is TaskState.FAILED else EXIT_NEEDS_REVIEW


if __name__ == "__main__":  # pragma: no cover —— 入口
    raise SystemExit(main())
