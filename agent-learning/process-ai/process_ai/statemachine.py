"""一条工序链的编排：解析 → 生成 → 检查，带重试与降级（第五阶段 H2）。

**方案的核心不是"算得准"，是"一条链跑得稳、可追溯"。** 所以这里的重点不是那三步做什么，
而是：失败怎么分类、重试几次、什么时候交给人、每一步留下了什么。

三处刻意的设计：

1. **重试只给"超时"**：超时说明我们不知道里面发生了什么，重试是合理的；
   而"错误码"（缺刀具、参数越界）重试一百次也还是那个错，直接异常更快定位。
   把两者都重试，等于把确定性问题拖成偶发问题；
2. **降级到"待人工"时必须带原因与尝试次数**：`reason` 里要能读出
   "超时 / 试了几次 / 上限几次"。只说"失败"的日志，半夜没人看得懂；
3. **产物路径写进任务实体**，不是只留在日志里。日志是给人读的，路径要能被下一次操作**直接用**。
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path

from .craft_rules import (
    PartContext,
    RuleBase,
    RuleSchemaError,
    load_rules,
    material_coverage,
    pending_summary,
    uncovered_features,
)
from .fake_cam import CamRequest, FakeCamNode
from .nc_check import ControllerProfile, Report, check_program
from .rule_check import audit as rule_audit
from .task import REPLAY, Task, TaskState, TaskStore

DEFAULT_RULES_PATH = Path(__file__).resolve().parents[1] / "rules" / "工艺规则-抽取.jsonl"
"""工序链用的规则库（Git 跟踪的交付物）。**按模块位置算，不看 cwd**（台账 T48）。"""

RULES_BOUNDARY = (
    "规则只给提示，不判断本次加工是否该这么做；裁决权在工艺员。"
    "这里只记录「按零件条件命中了哪些规则」，不影响 CAM 生成什么。"
)
"""写进 `rules.json` 的边界声明。**这句不是免责，是产物的一个字段**——
避免两周后有人把「命中了 3 条规则」理解成「系统认可这个工艺」。"""


def _context_for(spec: dict) -> tuple[PartContext, str]:
    """从需求单拼零件条件。返回 `(context, 被假设的工序)`。"""
    operation = str(spec.get("operation") or "")
    assumed = "" if operation else "车削"
    context = PartContext(
        material=str(spec.get("material") or ""),
        features=tuple(spec.get("features") or ()),
        tool=str(spec.get("tool") or ""),
        stage=str(spec.get("stage") or ""),
        machine=str(spec.get("machine") or ""),
        operation=operation or assumed,
    )
    return context, assumed


def check_rules(
    program: str, spec: dict, rules_path: str | Path = DEFAULT_RULES_PATH
) -> dict:
    """生成后按规则核对（**只核得动的那些**），产出 `rule_audit.json` 的内容。

    读不到规则库就返回 `{"error": ...}`——核对不了不是错误，但必须留痕。
    """
    try:
        base = RuleBase(load_rules(Path(rules_path)))
    except (RuleSchemaError, OSError) as exc:
        return {"error": f"规则库不可用（{type(exc).__name__}: {exc}），本次未核对"}
    context, _ = _context_for(spec)
    matched = base.match(context)
    return rule_audit(
        program, matched, base=base, context=context
    ).to_dict()


def consult_rules(spec: dict, rules_path: str | Path = DEFAULT_RULES_PATH) -> dict:
    """按需求单的零件条件查规则库，产出可直接落盘的 `rules.json` 内容。

    为什么不直接 fail：**规则库是提示，不是前置条件**。库读不了、没命中，
    这条链也该继续跑完——否则一次规则库更新失误就能让整条产线停摆。
    失败信息写进 `note`，读的人能看见"这次没有规则支撑"，而不是以为什么都没发生。
    """
    context, assumed = _context_for(spec)
    payload: dict = {
        "rules_path": str(rules_path),
        "context": {
            "material": context.material,
            "features": list(context.features),
            "tool": context.tool,
            "stage": context.stage,
            "machine": context.machine,
            "operation": context.operation,
        },
        "operation_assumed": assumed,
        "hits": [],
        "note": "",
        "boundary": RULES_BOUNDARY,
    }
    try:
        base = RuleBase(load_rules(Path(rules_path)))
    except (RuleSchemaError, OSError) as exc:
        payload["note"] = f"规则库不可用（{type(exc).__name__}: {exc}），本次没有规则提示"
        return payload

    matched = base.match(context)

    # 因"需求单没给这个维度"而未参与判断的规则：**不写出来就是沉默漏判**。
    # 例：`CR-0059`（Wiper 修光片）限定了刀具，需求单没写刀具时它既不命中、
    # 也不进 unchecked，读者根本不知道库里还有这么一条。
    matched_ids = {hit.rule.rule_id for hit in matched}
    payload["pending"] = pending_summary(base.rules, context, matched_ids=matched_ids)
    # 给了条件却没有规则用它 = 覆盖缺口，与"条件没给"分开记
    payload["uncovered_features"] = list(uncovered_features(base.rules, context))
    payload["material_coverage"] = material_coverage(base.rules, context)

    payload["hits"] = [
        {
            "rule_id": hit.rule.rule_id,
            "statement": hit.rule.statement,
            "why": list(hit.hits),
            "evidence": [item.to_dict() for item in hit.rule.evidence],
        }
        for hit in matched
    ]
    if not matched:
        payload["note"] = "规则库没有命中——这是「库没覆盖到」，不等于「这个零件没有工艺要求」"
    return payload

REQUIRED_SPEC_FIELDS: tuple[str, ...] = (
    "part_no",
    "material",
    "blank_diameter_mm",
    "blank_length_mm",
)
"""需求单必填字段。缺一个就**停在第一步**——带着半个需求去调 CAM，是拿机床赌运气。"""


@dataclass(frozen=True)
class RunResult:
    """一次编排的结果。`summary` 是给人看的一句话（CLI 直接打印它）。"""

    task: Task
    ok: bool
    summary: str

    @property
    def task_id(self) -> str:
        return self.task.task_id

    @property
    def state(self) -> TaskState:
        return self.task.state


def _ms(started: float) -> int:
    return int((time.perf_counter() - started) * 1000)


def _rel(store: TaskStore, path: Path) -> str:
    return path.resolve().relative_to(store.root.resolve()).as_posix()


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def _read_spec(spec_path: Path) -> tuple[dict, str]:
    """读需求单并校验。返回 `(spec, 错误说明)`，错误说明为空表示通过。"""
    try:
        raw = spec_path.read_text(encoding="utf-8")
    except OSError as exc:
        return {}, f"读不了需求单 {spec_path.name}：{exc}"
    try:
        spec = json.loads(raw)
    except json.JSONDecodeError as exc:
        return {}, f"需求单不是合法 JSON：{exc}"
    if not isinstance(spec, dict):
        return {}, "需求单顶层必须是对象（{...}）"
    # 注意用 `in (None, "")` 而不是 `not spec.get(...)`：直径写 0 是**值不合法**，
    # 应该报"必须是正数"；用 falsy 判断会把它误报成"缺字段"，把使用者引向错的方向
    missing = [name for name in REQUIRED_SPEC_FIELDS if spec.get(name) in (None, "")]
    if missing:
        return {}, f"需求单缺字段：{'、'.join(missing)}"
    for name in ("blank_diameter_mm", "blank_length_mm"):
        value = spec.get(name)
        if not isinstance(value, (int, float)) or value <= 0:
            return {}, f"字段 {name} 必须是正数，实际是 {value!r}"
    return spec, ""


def _advance(
    store: TaskStore,
    task: Task,
    to: TaskState,
    *,
    by: str,
    reason: str = "",
    elapsed_ms: int = 0,
    artifacts: tuple[str, ...] = (),
) -> None:
    """推进状态并**同时**写 `task.json` 与 `tasks.log`——两处都给，缺一处就得靠人拼。"""
    record = task.transition(
        to, by=by, reason=reason, elapsed_ms=elapsed_ms, artifacts=artifacts
    )
    store.save(task)
    store.append_log(task, record)


def _stop(
    store: TaskStore,
    task: Task,
    to: TaskState,
    *,
    by: str,
    reason: str,
    elapsed_ms: int = 0,
    artifacts: tuple[str, ...] = (),
) -> RunResult:
    _advance(
        store,
        task,
        to,
        by=by,
        reason=reason,
        elapsed_ms=elapsed_ms,
        artifacts=artifacts,
    )
    return RunResult(task=task, ok=False, summary=reason)


def run_task(
    store: TaskStore,
    spec_path: str | Path,
    *,
    task_id: str | None = None,
    cam: FakeCamNode | None = None,
    max_retries: int = 1,
    checker=None,
    rules_path: str | Path = DEFAULT_RULES_PATH,
    use_rules: bool = True,
    controller: ControllerProfile | None = None,
) -> RunResult:
    """跑一条任务。

    Args:
        store: 任务落盘位置。
        spec_path: 零件需求单（JSON）。
        task_id: 给定时**重放**该任务（产物原地覆盖，不新建目录）；不给则新建。
        cam: CAM 节点；默认 `FakeCamNode()`（全成功）。
        max_retries: 超时后的重试次数上限（默认 1，与验收 ② 一致）。
        checker: 静态检查函数（注入假函数可以测"检查不通过"的分支而不依赖规则）。
            **只接受程序文本**；要换控制器档案请用 `controller`，别在这里包一层。
        controller: 控制器档案（代码表 + 行程）。不给就用出厂示例档案——
            档案名会写进 `check.json`，也会写进迁移记录，事后能看出"按什么判的"。

    Returns:
        `RunResult`：`ok` 只在状态为"完成"时为真。
    """
    spec_file = Path(spec_path)
    if task_id:
        task = store.load(task_id)
        if task.history:
            _advance(
                store,
                task,
                TaskState.PENDING_PARSE,
                by=REPLAY,
                reason=f"重放需求单 {spec_file.name}",
            )
    else:
        task = store.create()

    work_dir = store.dir_for(task.task_id)

    # ---- [1/3] 解析 ----
    started = time.perf_counter()
    spec, error = _read_spec(spec_file)
    elapsed = _ms(started)
    if error:
        return _stop(
            store, task, TaskState.FAILED, by="parse", reason=error, elapsed_ms=elapsed
        )

    parsed_path = work_dir / "parsed.json"
    _write_json(
        parsed_path,
        {"task_id": task.task_id, "source": spec_file.name, "spec": spec},
    )
    task.artifacts["parsed"] = _rel(store, parsed_path)

    # ---- [1.5/3] 查规则（**只记录提示，不影响 CAM 生成什么**）----
    rule_note = ""
    if use_rules:
        consultation = consult_rules(spec, rules_path)
        rules_file = work_dir / "rules.json"
        _write_json(rules_file, consultation)
        task.artifacts["rules"] = _rel(store, rules_file)
        hits = consultation["hits"]
        rule_note = f"，规则命中 {len(hits)} 条" if hits else "，规则未命中"
        if consultation["note"]:
            rule_note += f"（{consultation['note']}）"

    _advance(
        store,
        task,
        TaskState.PENDING_GENERATE,
        by="parse",
        reason=f"需求单校验通过{rule_note}",
        elapsed_ms=elapsed,
        artifacts=("parsed", "rules") if use_rules else ("parsed",),
    )

    # ---- [2/3] 生成（只有超时才重试）----
    node = cam or FakeCamNode()
    attempt = 0
    while True:
        attempt += 1
        result = node.generate(
            CamRequest(task_id=task.task_id, spec=spec, out_dir=work_dir)
        )
        task.attempts["generate"] = attempt
        if not result.ok and result.timed_out and attempt <= max_retries:
            continue
        break

    if not result.ok:
        if result.timed_out:
            reason = (
                f"CAM 节点超时：已尝试 {attempt} 次（重试上限 {max_retries}），"
                "原因不明，转人工"
            )
            return _stop(
                store,
                task,
                TaskState.NEEDS_REVIEW,
                by="generate",
                reason=reason,
                elapsed_ms=result.elapsed_ms,
            )
        reason = f"CAM 节点返回错误码 {result.error_code}，重试无意义，转异常"
        return _stop(
            store,
            task,
            TaskState.FAILED,
            by="generate",
            reason=reason,
            elapsed_ms=result.elapsed_ms,
        )

    if not result.program.strip():
        reason = "CAM 报成功但产物为空（program 为空），转人工核查"
        return _stop(
            store,
            task,
            TaskState.NEEDS_REVIEW,
            by="generate",
            reason=reason,
            elapsed_ms=result.elapsed_ms,
        )

    program_path = work_dir / "program.nc"
    program_path.parent.mkdir(parents=True, exist_ok=True)
    program_path.write_text(result.program, encoding="utf-8", newline="\n")
    task.artifacts["program"] = _rel(store, program_path)

    # ---- [2.5/3] 按规则核对程序（**只核得动的那些**，见 rule_check 的说明）----
    audit_note = ""
    artifacts = ("program",)
    if use_rules:
        audit_payload = check_rules(result.program, spec, rules_path)
        audit_path = work_dir / "rule_audit.json"
        _write_json(audit_path, audit_payload)
        task.artifacts["rule_audit"] = _rel(store, audit_path)
        artifacts = ("program", "rule_audit")
        counts = audit_payload.get("counts") or {}
        if counts:
            audit_note = (
                f"，规则核对 {counts['checked']} 条"
                f"（违背 {counts['violations']}）"
                f"，不可机检 {counts['unchecked']} 条"
            )

    # 规则核对发现违背就**停在这里**：报了违背还让任务走到"完成"，
    # 等于报警不拦——那这套核对就只是日志，不是把关。
    violations = (audit_payload.get("counts") or {}).get("violations", 0) if use_rules else 0
    if violations:
        items = audit_payload.get("violations") or []
        rule_ids = sorted({rid for item in items for rid in item.get("rule_ids") or []})
        detail = "；".join(
            f"{item.get('param', '参数')} {item.get('found')} 超出 "
            f"{item['limit']['low']}~{item['limit']['high']}"
            for item in items
        )
        reason = (
            f"规则核对发现 {violations} 处违背（{'、'.join(rule_ids)}）：{detail}，转人工"
        )
        _advance(
            store,
            task,
            TaskState.NEEDS_REVIEW,
            by="generate",
            reason=reason,
            elapsed_ms=result.elapsed_ms,
            artifacts=artifacts,
        )
        return RunResult(task=task, ok=False, summary=reason)

    _advance(
        store,
        task,
        TaskState.PENDING_CHECK,
        by="generate",
        reason=f"第 {attempt} 次调用成功{audit_note}",
        elapsed_ms=result.elapsed_ms,
        artifacts=artifacts,
    )

    # ---- [3/3] 静态检查（复用第 1 周那份检查器，不写第二份）----
    # 档案默认走"出厂示例"，但**名字一定要落进产物**：同一段程序按不同档案会得出
    # 不同结论（G21/G20、行程、安全 Z），不写清依据，事后争不出对错。
    active_controller = controller or ControllerProfile.default()
    if checker is None:

        def check_text(text: str) -> Report:
            return check_program(text, profile=active_controller)

    else:
        # 注入的 checker 只收文本（测试用），此时档案信息仍写进报告统计
        def check_text(text: str) -> Report:
            report = checker(text)
            report.stats.setdefault("controller", {"name": active_controller.name})
            return report

    started = time.perf_counter()
    report: Report = check_text(result.program)
    elapsed = _ms(started)
    check_path = work_dir / "check.json"
    _write_json(check_path, report.to_dict())
    task.artifacts["check"] = _rel(store, check_path)

    if report.ok:
        _advance(
            store,
            task,
            TaskState.DONE,
            by="check",
            reason=f"静态检查通过（档案：{active_controller.name}）",
            elapsed_ms=elapsed,
            artifacts=("check",),
        )
        blocks = report.stats.get("blocks", 0)
        return RunResult(
            task=task,
            ok=True,
            summary=f"{task.task_id} 完成：{blocks} 个程序段，0 error",
        )

    rules = sorted(
        {issue.rule_id for issue in report.issues if issue.severity == "error"}
    )
    reason = f"静态检查不通过：{'、'.join(rules)}（详见 check.json），转人工"
    _advance(
        store,
        task,
        TaskState.NEEDS_REVIEW,
        by="check",
        reason=reason,
        elapsed_ms=elapsed,
        artifacts=("check",),
    )
    return RunResult(task=task, ok=False, summary=reason)


RULE_PREVIEW = 2
"""`show_task` 里显示几条规则。**不显示全部**：22 条刷屏等于没显示，人只会跳过这一段。"""


def _controller_of(rel: str | None, store: TaskStore) -> str:
    """从 `check.json` 里取档案名；读不到就返回空串（**不猜**成"默认档案"）。"""
    if not rel:
        return ""
    try:
        payload = json.loads((store.root / rel).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return ""
    controller = (payload.get("stats") or {}).get("controller") or {}
    name = str(controller.get("name") or "")
    if not name:
        return ""
    g_count = controller.get("g_codes")
    m_count = controller.get("m_codes")
    if isinstance(g_count, int) and isinstance(m_count, int):
        return f"{name}（认 {g_count} 个 G / {m_count} 个 M）"
    return name


def _pending_lines(payload: dict) -> list[str]:
    """因"需求单没给这个条件"而未参与判断的规则——**不写就是沉默漏判**。"""
    counts = (payload.get("pending") or {}).get("counts") or {}
    if not counts:
        return []
    detail = "、".join(f"{dim} {num} 条" for dim, num in sorted(counts.items()))
    return [f"  另有 {detail}规则因需求单没给对应条件而未参与判断"]


def _rule_preview(store: TaskStore, task: Task, limit: int = RULE_PREVIEW) -> list[str]:
    """读 `rules.json`，渲染成"编号 + 结论 + 出处"。

    **先查文件内容、再说话**：`--no-rules` 时没有这个产物，规则库不可用时文件里是 note——
    两种情况都必须如实显示，不能让"没有这一段"被理解成"没有规则"。
    """
    rel = task.artifacts.get("rules")
    if not rel:
        return ["  （本次未查规则库，用默认参数跑）"]
    path = store.root / rel
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return [f"  （rules.json 读不出来：{type(exc).__name__}）"]

    hits = payload.get("hits") or []
    if not hits:
        # 一条都没命中时更要说清"为什么"：可能是库没覆盖，也可能是条件没给
        return [f"  {payload.get('note') or '规则未命中'}", *_pending_lines(payload)]

    lines: list[str] = []
    for hit in hits[:limit]:
        evidence = (hit.get("evidence") or [{}])[0]
        where = f"{evidence.get('source', '?')}:{evidence.get('locator', '?')}"
        lines.append(f"  [{hit.get('rule_id')}] {hit.get('statement', '')}")
        lines.append(f"        依据：{where}")
    if len(hits) > limit:
        lines.append(f"  （另有 {len(hits) - limit} 条，见 rules.json）")
    if payload.get("operation_assumed"):
        lines.append(f"  注：需求单未写工序，按「{payload['operation_assumed']}」匹配")
    lines.extend(_pending_lines(payload))
    gaps = payload.get("uncovered_features") or []
    if gaps:
        # 与"不可机检"、"未参与判断"都不同：这是**库里根本没有**这类条件
        lines.append(
            f"  注意：特征「{'、'.join(gaps)}」在库里没有任何规则用到（覆盖缺口，不是条件问题）"
        )
    coverage = payload.get("material_coverage") or {}
    if coverage.get("material") and not coverage.get("mentioned"):
        lines.append(f"  注意：材料「{coverage['material']}」在库里没有任何规则提到（覆盖缺口）")
    elif coverage.get("material") and not coverage.get("with_numbers"):
        lines.append(
            f"  注意：材料「{coverage['material']}」有 {coverage['mentioned']} 条规则提到，"
            "但没有一条给具体切削参数（覆盖不完整）"
        )
    lines.append("  规则只作提示，裁决权在工艺员")
    return lines


def _audit_preview(store: TaskStore, task: Task) -> list[str]:
    """一句话交代"核了几条、违了几条、剩下几条靠人"。

    **必须把"不可机检"说出来**：只报"违背 0 条"会让人以为全查过了。
    """
    rel = task.artifacts.get("rule_audit")
    if not rel:  # pragma: no cover —— 调用方已判断
        return []
    try:
        payload = json.loads((store.root / rel).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return [f"  （rule_audit.json 读不出来：{type(exc).__name__}）"]
    if payload.get("error"):
        return [f"  {payload['error']}"]

    counts = payload.get("counts") or {}
    lines = [
        (
            f"  核对 {counts.get('checked', 0)} 条 / 违背 {counts.get('violations', 0)} 条"
            f" / 不可机检 {counts.get('unchecked', 0)} 条"
        )
    ]
    for item in payload.get("violations") or []:
        # 并集判定之后一条违背会牵涉多条规则，字段是 `rule_ids`（列表）而不是 `rule_id`
        rule_ids = item.get("rule_ids") or ([item["rule_id"]] if item.get("rule_id") else [])
        param = item.get("param", "参数")
        lines.append(
            f"  ✗ [{('、'.join(rule_ids)) or '未知规则'}] {param} {item.get('found')} 超出 "
            f"{item['limit']['low']}~{item['limit']['high']}"
        )
    reasons: dict[str, int] = {}
    for item in payload.get("unchecked") or []:
        reasons[item["needs"]] = reasons.get(item["needs"], 0) + 1
    if reasons:
        detail = "，".join(f"{name} {num} 条" for name, num in sorted(reasons.items()))
        lines.append(f"  不可机检的原因：{detail}（逐条见 rule_audit.json）")
    pending = (payload.get("pending") or {}).get("counts") or {}
    if pending:
        # 和"不可机检"分开说：那是"给了条件但判不了"，这是"连条件都没给"
        detail = "、".join(f"{dim} {num} 条" for dim, num in sorted(pending.items()))
        lines.append(f"  另有 {detail}规则因需求单没给对应条件而未参与判断")
    return lines


def show_task(store: TaskStore, task_id: str) -> str:
    """把任务渲染成一段能直接贴进汇报的文字。"""
    task = store.load(task_id)
    lines = [f"{task.task_id}  当前状态：{task.state}"]
    if task.artifacts:
        lines.append("产物：")
        lines.extend(f"  - {name}：{path}" for name, path in task.artifacts.items())
    # 档案名放头部：它决定"这段程序按什么判"，埋在迁移记录里等于没写
    controller = _controller_of(task.artifacts.get("check"), store)
    if controller:
        lines.append(f"检查档案：{controller}")

    if "rules" in task.artifacts or task.state is not TaskState.PENDING_PARSE:
        lines.append("规则提示：")
        lines.extend(_rule_preview(store, task))
    if "rule_audit" in task.artifacts:
        lines.append("规则校验：")
        lines.extend(_audit_preview(store, task))
    feedback = [entry for entry in store.load_feedback() if entry.task_id == task.task_id]
    if feedback:
        # 同一条规则改过主意时只显示最后一次，和 statistics 的口径一致
        latest = {entry.rule_id: entry for entry in feedback}
        from .task import VERDICTS

        lines.append("人工反馈：")
        for rule_id, entry in sorted(latest.items()):
            tail = f"（{entry.why}）" if entry.why else ""
            lines.append(f"  {rule_id}：{VERDICTS[entry.verdict]}{tail}")
    if task.attempts:
        lines.append(
            "尝试次数："
            + "，".join(f"{key} {value} 次" for key, value in task.attempts.items())
        )
    lines.append("迁移记录：")
    for record in task.history:
        stamp = record.at.replace("T", " ")[:19]
        lines.append(
            f"  {stamp}  {record.frm} → {record.to}  [{record.by}]"
            f"  {record.elapsed_ms}ms" + (f"  {record.reason}" if record.reason else "")
        )
    return "\n".join(lines)
