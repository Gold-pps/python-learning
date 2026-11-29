"""数控车削 G 代码静态检查：`文本 → token → 模态状态机 → 8 条规则 → Report`。

**核心不是写 8 个正则，而是把模态状态做对。**

模态（modal）＝"上一段说了算，直到被改写"。所以检查器必须逐段推进一个状态：
当前运动方式、绝对/增量、工件坐标系、单位、刀补、进给、转速、主轴转没转，还有
**当前刀尖位置**——位置本身也是模态量（增量编程要拿它累加）。

两个容易踩的语义细节，都在代码里显式处理：

1. **同组覆盖、跨组叠加**：`G0 G1` 同属"运动"组，一个程序段里同时出现就是矛盾；
   而 `G21 G40 G99` 分属三组，叠加是正常的（正确样例里第一段就是这么写的）；
2. **X 是直径、I 是半径**：车床按直径编程，`X40` 指直径 40mm；而圆弧圆心偏置
   `I` 是相对起点的**半径**偏移。所以本工具只做一致性检查，**不做几何求解**——
   混着算会把"看起来对"的数字当成对。

对任意文本都必须返回 `Report`，不抛异常（空串、只有注释、乱码、超长都算）；
超长时只检查前 `MAX_PROGRAM_CHARS` 并如实记进 `notes`，不假装查完了。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, field, replace
from pathlib import Path

from .rules import (
    BASIS_LABELS,
    CODE_TO_GROUP,
    COMP_ON_CODES,
    CUTTING_CODES,
    KNOWN_G_CODES,
    KNOWN_M_CODES,
    PROGRAM_END_CODES,
    RULES,
    Rule,
)

MAX_PROGRAM_CHARS = 200_000
"""单次检查的字符上限（约 200 KB，足够几万个程序段）。

存在的理由：`check_nc_program` 是**别的 Agent 调用的**，它可能把整个文件的重复内容
贴进来。超限时**不报错**，只查前 `MAX_PROGRAM_CHARS` 个字符并在 `notes` 里说明——
"查了一部分"要说出来，不能假装查完（T41 的教训）。
"""

_WORD = re.compile(r"([A-Za-z])\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+))")

UNIT_CODES: frozenset[str] = frozenset({"G20", "G21"})
"""声明单位的两个代码：G20 英寸、G21 毫米。"""


@dataclass(frozen=True)
class TravelLimits:
    """机床行程与安全 Z。**默认值是示例，不是标准**（依据档位：推断 / 手册）。

    X 按**直径**计（车床习惯）：`x_max=250` 表示最大加工直径 250mm。
    `z_max=200` 是给换刀点留的余量——`G0 X100 Z100` 这种退刀写法太常见，
    把正向行程卡在 50 会让真程序全红，那是误报而不是发现。
    """

    x_min: float = 0.0
    x_max: float = 250.0
    z_min: float = -400.0
    z_max: float = 200.0
    safe_z: float = 2.0


@dataclass(frozen=True)
class ControllerProfile:
    """一种控制器的规则集：支持哪些 G/M 代码、行程多少、安全高度多少。

    为什么要有它：《实验室实施方案》第一阶段验收写的是「**一种控制器规则明确**」，
    而此前这三样都写死在代码里——换一台机床就得改源码，等于"一个脚本"而不是"一套工具"。

    `g_codes` / `m_codes` 是**该控制器认得**的代码集合：不在集合里就报 E001，
    而不是"本程序不认识的都算错"。同一条 `G71`，有的控制器支持、有的不认，
    这个差别只能由档案来表达。

    **档案里的值必须能追到出处**：出厂示例用 `note` 写明"示例值，未经实机核对"，
    不要拿它当验收依据。
    """

    name: str
    g_codes: frozenset[str]
    m_codes: frozenset[str]
    limits: TravelLimits = field(default_factory=TravelLimits)
    note: str = ""

    @classmethod
    def default(cls) -> ControllerProfile:
        """出厂档案：代码表与行程都取既有默认值，行为与加这一层之前完全一致。"""
        return cls(
            name="通用（出厂示例）",
            g_codes=KNOWN_G_CODES,
            m_codes=KNOWN_M_CODES,
            note="代码表与行程均为通用示例，未经任何实机核对；正式使用请按机床手册另建档案",
        )

    @classmethod
    def from_dict(
        cls, data: dict, *, source: str = ""
    ) -> ControllerProfile:
        if not isinstance(data, dict):
            raise TypeError(f"{source or '控制器档案'}：内容必须是对象")
        name = str(data.get("name") or "").strip()
        if not name:
            raise ValueError(f"{source or '控制器档案'}：缺少 name（要能看出是哪台机床/系统）")

        def codes(key: str, fallback: frozenset[str]) -> frozenset[str]:
            raw = data.get(key)
            if raw is None:  # 不给就继承默认，避免"少写一项就全红"
                return fallback
            if not isinstance(raw, list) or not all(isinstance(x, str) for x in raw):
                raise ValueError(f"{source or '控制器档案'}：{key} 必须是字符串数组")
            return frozenset(code.strip().upper() for code in raw if code.strip())

        limits_raw = data.get("limits") or {}
        if not isinstance(limits_raw, dict):
            raise TypeError(f"{source or '控制器档案'}：limits 必须是对象")
        base = TravelLimits()
        limits = TravelLimits(
            x_min=float(limits_raw.get("x_min", base.x_min)),
            x_max=float(limits_raw.get("x_max", base.x_max)),
            z_min=float(limits_raw.get("z_min", base.z_min)),
            z_max=float(limits_raw.get("z_max", base.z_max)),
            safe_z=float(limits_raw.get("safe_z", base.safe_z)),
        )
        return cls(
            name=name,
            g_codes=codes("g_codes", KNOWN_G_CODES),
            m_codes=codes("m_codes", KNOWN_M_CODES),
            limits=limits,
            note=str(data.get("note") or ""),
        )

    @classmethod
    def load(cls, path: str | Path) -> ControllerProfile:
        """从 JSON 读档案。读不了/字段错都抛 `ValueError`，消息里带文件路径。"""
        target = Path(path)
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
        except OSError as exc:
            raise ValueError(f"控制器档案读不了：{target}（{exc}）") from exc
        except json.JSONDecodeError as exc:
            raise ValueError(f"控制器档案不是合法 JSON：{target}（{exc}）") from exc
        try:
            return cls.from_dict(data, source=str(target))
        except TypeError as exc:  # 类型错也是"档案不该这样写"，对调用方统一成 ValueError
            raise ValueError(str(exc)) from exc

    def describe(self) -> str:
        return (
            f"{self.name}：认 {len(self.g_codes)} 个 G 代码、{len(self.m_codes)} 个 M 代码；"
            f"行程 X {self.limits.x_min:g}~{self.limits.x_max:g}、"
            f"Z {self.limits.z_min:g}~{self.limits.z_max:g}；安全 Z {self.limits.safe_z:g}"
        )


@dataclass(frozen=True)
class Issue:
    """一条问题。规则元数据（严重级/依据/建议）**去 `RULES` 里取**，不在这里复制。

    复制一份的后果是"改文案漏改一处"，而那正是 T41/T43 那一类错误的形状。
    """

    line_no: int
    rule_id: str
    message: str
    block: str = ""

    @property
    def rule(self) -> Rule:
        return RULES[self.rule_id]

    @property
    def severity(self) -> str:
        return self.rule.severity

    @property
    def basis(self) -> str:
        return self.rule.basis

    @property
    def basis_kind(self) -> str:
        return self.rule.basis_kind

    @property
    def hint(self) -> str:
        return self.rule.hint

    def to_dict(self) -> dict:
        return {
            "line_no": self.line_no,
            "rule_id": self.rule_id,
            "severity": self.severity,
            "message": self.message,
            "basis": self.basis,
            "basis_kind": self.basis_kind,
            "hint": self.hint,
            "block": self.block,
        }


@dataclass(frozen=True)
class Report:
    """检查结果。**CLI 与 MCP 共用这一份**（两处各写一份必然漂移，T43）。"""

    issues: tuple[Issue, ...]
    stats: dict
    notes: tuple[str, ...] = ()

    @property
    def counts(self) -> dict[str, int]:
        return {
            "error": sum(1 for issue in self.issues if issue.severity == "error"),
            "warning": sum(1 for issue in self.issues if issue.severity == "warning"),
        }

    @property
    def ok(self) -> bool:
        """没有 error 就算通过。**warning 不阻断**——安全 Z 那类只是提示。"""
        return self.counts["error"] == 0

    def to_dict(self) -> dict:
        return {
            "ok": self.ok,
            "counts": self.counts,
            "issues": [issue.to_dict() for issue in self.issues],
            "stats": self.stats,
            "notes": list(self.notes),
        }

    def render_text(self, source: str = "") -> str:
        head = f"{source}：" if source else ""
        counts = self.counts
        lines = [
            (
                f"{head}{self.stats.get('blocks', 0)} 个程序段，"
                f"{counts['error']} 个 error / {counts['warning']} 个 warning"
            )
        ]
        for issue in self.issues:
            label = BASIS_LABELS.get(issue.basis_kind, issue.basis_kind)
            lines.append(
                f"  行 {issue.line_no}  [{issue.rule_id}] {issue.severity}  {issue.message}"
            )
            lines.append(f"        依据[{label}]：{issue.basis}")
            lines.append(f"        建议：{issue.hint}")
            if issue.block:
                lines.append(f"        程序段：{issue.block}")
        for note in self.notes:
            lines.append(f"  提示：{note}")
        if self.ok:
            lines.append("结论：未发现 error（warning 不阻断执行）。")
        return "\n".join(lines)


# ---- 解析 ----


def strip_comments(line: str) -> str:
    """去掉 `(...)` 注释与 `;` 之后的内容。

    只按行处理：真实标准允许括号注释跨程序段，但"一段一行"是行业惯例，
    跨行写法在车床程序里极罕见。未闭合的左括号**只吞掉本行剩余内容**——
    这是刻意选的降级方式：宁可少看一行，也不要把后面几十行静默吃掉。
    """
    out: list[str] = []
    depth = 0
    for char in line:
        if char == "(":
            depth += 1
            continue
        if char == ")":
            if depth:
                depth -= 1
            continue
        if depth:
            continue
        if char == ";":
            break
        out.append(char)
    return "".join(out)


def _format_code(prefix: str, value: float) -> str:
    """`G`+1.0 → `G1`；`G`+54.0 → `G54`；小数码（G4.1）保留一位。"""
    if abs(value - round(value)) < 1e-9:
        return f"{prefix}{round(value)}"
    return f"{prefix}{value:g}"


@dataclass(frozen=True)
class _Block:
    line_no: int
    text: str
    words: dict[str, float]
    duplicates: tuple[str, ...]
    garbage: str
    g_codes: tuple[str, ...]
    m_codes: tuple[str, ...]

    @property
    def has_position(self) -> bool:
        return "X" in self.words or "Z" in self.words


def parse_block(text: str, line_no: int) -> _Block:
    """按"字母 + 数值"切 token。不认的字符**收进 `garbage`**，不抛异常。"""
    words: dict[str, float] = {}
    duplicates: list[str] = []
    g_codes: list[str] = []
    m_codes: list[str] = []
    covered = [False] * len(text)

    for match in _WORD.finditer(text):
        letter = match.group(1).upper()
        value = float(match.group(2))
        for index in range(match.start(), match.end()):
            covered[index] = True
        if letter == "G":
            g_codes.append(_format_code("G", value))
        elif letter == "M":
            m_codes.append(_format_code("M", value))
        elif letter == "O":
            continue  # 程序号 O0001：认识它，但不当坐标用
        else:
            if letter in words:
                duplicates.append(letter)
            words[letter] = value

    garbage = "".join(
        char
        for char, used in zip(text, covered, strict=True)
        if not used and not char.isspace()
    )
    return _Block(
        line_no=line_no,
        text=text,
        words=words,
        duplicates=tuple(duplicates),
        garbage=garbage,
        g_codes=tuple(g_codes),
        m_codes=tuple(m_codes),
    )


def _tool_text(block: _Block) -> str:
    """保留刀具号的**原始写法**（`T0101` 不能变成 `T101`）。

    刀号的前导零有含义（前两位刀位、后两位刀补号），抹掉就把两个刀补混成同一个了。
    """
    for match in _WORD.finditer(block.text):
        if match.group(1).upper() == "T":
            return "T" + match.group(2)
    return "T"


# ---- 模态状态 ----


@dataclass
class _Modal:
    motion: str | None = None
    distance: str | None = None
    plane: str = "G18"
    unit: str = "G21"
    comp: str = "G40"
    wcs: str | None = None
    feedmode: str | None = None
    speedmode: str | None = None
    retract: str | None = None
    feed: float | None = None
    spindle: float | None = None
    spindle_on: bool = False
    tool: str | None = None
    x: float = 0.0
    z: float = 0.0
    moved: bool = False
    comp_line: int | None = None


_MODAL_ATTRS = {
    "motion": "motion",
    "plane": "plane",
    "unit": "unit",
    "distance": "distance",
    "wcs": "wcs",
    "feedmode": "feedmode",
    "speedmode": "speedmode",
    "retract": "retract",
}


class _Checker:
    """逐段推进状态机并求值。一个实例只跑一次（状态在跑的过程中变化）。"""

    def __init__(self, profile: ControllerProfile) -> None:
        self.profile = profile
        self.limits = profile.limits
        self.unit_declared: set[str] = set()
        """程序里**显式写过**的单位代码（G20/G21）。空集 = 一个都没写。

        为什么单独记：`state.unit` 有默认值 G21，光是读它就分不清
        "程序写了 G21" 还是 "程序什么也没写、我替它假定成毫米"。这两件事在
        工艺上的后果完全不同——前者可判，后者判了也没有依据。
        """
        self.first_line = 0
        self.inch_travel_skipped = False
        self.state = _Modal()
        self.issues: list[Issue] = []
        self.notes: list[str] = []
        self.g_seen: set[str] = set()
        self.m_seen: set[str] = set()
        self.tools: list[str] = []
        self.blocks = 0
        self.lines = 0
        self.end_seen = False
        self.modal_reported = False
        self.first_z_checked = False
        self.last_line = 1

    def add(self, rule_id: str, line_no: int, message: str, block: str = "") -> None:
        self.issues.append(
            Issue(line_no=line_no, rule_id=rule_id, message=message, block=block)
        )

    def run(self, text: str) -> Report:
        truncated = len(text) > MAX_PROGRAM_CHARS
        if truncated:
            text = text[:MAX_PROGRAM_CHARS]
            self.notes.append(
                f"程序超过 {MAX_PROGRAM_CHARS} 字符，只检查了前面部分（后面的内容未检查）"
            )

        lines = text.splitlines()
        self.lines = len(lines)
        for line_no, raw in enumerate(lines, start=1):
            cleaned = strip_comments(raw).strip()
            if not cleaned or cleaned.startswith("%"):
                continue
            self.last_line = line_no
            block = parse_block(cleaned, line_no)
            if block.garbage:
                self.notes.append(f"行 {line_no} 有无法识别的内容：{block.garbage!r}")
            if not (block.g_codes or block.m_codes or block.words):
                continue
            self.blocks += 1
            self.handle(block)

        self.finish()
        self.issues.sort(key=lambda issue: (issue.line_no, issue.rule_id))
        return Report(
            issues=tuple(self.issues),
            stats={
                "blocks": self.blocks,
                "lines": self.lines,
                "g_codes": sorted(self.g_seen),
                "m_codes": sorted(self.m_seen),
                "tools": self.tools,
                "position": {
                    "x": round(self.state.x, 3),
                    "z": round(self.state.z, 3),
                },
                "unit": self.state.unit,
                "plane": self.state.plane,
                "truncated": truncated,
            },
            notes=tuple(self.notes),
        )

    # -- 单段处理 --

    def handle(self, block: _Block) -> None:
        if not self.first_line:
            self.first_line = block.line_no
        self.check_codes(block)
        self.apply_modal(block)
        self.apply_words(block)
        self.check_arc(block)
        if block.has_position:
            self.solve_position(block)

    def check_codes(self, block: _Block) -> None:
        unknown_g = [
            code for code in block.g_codes if code not in self.profile.g_codes
        ]
        unknown_m = [
            code for code in block.m_codes if code not in self.profile.m_codes
        ]
        if unknown_g or unknown_m:
            names = "、".join(unknown_g + unknown_m)
            self.add(
                "E001_UNKNOWN_CODE",
                block.line_no,
                f"{names} 不在本工具支持的代码表里",
                block.text,
            )

        # 同组冲突：同组 G 代码只应出现一个（ISO 6983-1）
        by_group: dict[str, list[str]] = {}
        for code in block.g_codes:
            group = CODE_TO_GROUP.get(code)
            if group:
                by_group.setdefault(group, []).append(code)
        conflicts = [codes for codes in by_group.values() if len(set(codes)) > 1]
        if conflicts:
            detail = "；".join(" 与 ".join(dict.fromkeys(codes)) for codes in conflicts)
            self.add(
                "E003_MODAL_MISSING",
                block.line_no,
                f"同一程序段出现同组 G 代码：{detail}（后写的会覆盖，结果取决于实现）",
                block.text,
            )
        if block.duplicates:
            self.add(
                "E003_MODAL_MISSING",
                block.line_no,
                f"同一程序段内重复字：{'、'.join(block.duplicates)}",
                block.text,
            )

    def apply_modal(self, block: _Block) -> None:
        state = self.state
        for code in block.g_codes:
            if code not in self.profile.g_codes:
                continue
            self.g_seen.add(code)
            if code in UNIT_CODES:
                self.unit_declared.add(code)
            if code in COMP_ON_CODES:
                if state.tool is None:
                    self.add(
                        "E005_TOOL_COMP",
                        block.line_no,
                        f"{code} 建立刀补前没有选刀（T 指令）",
                        block.text,
                    )
                state.comp = code
                state.comp_line = block.line_no
                continue
            group = CODE_TO_GROUP.get(code)
            if group is None:
                continue
            if group == "comp":
                # G40 也要落进状态：否则"用了 G40 收尾"这件事记不下来，
                # 配对检查会把正确程序报成未取消（本模块最容易写错的一处）
                state.comp = code
                continue
            attr = _MODAL_ATTRS.get(group)
            if attr is None:  # pragma: no cover —— 组与属性表不同步
                continue
            setattr(state, attr, code)

    def apply_words(self, block: _Block) -> None:
        state = self.state
        words = block.words
        if "T" in words:
            tool = _tool_text(block)
            state.tool = tool
            if tool not in self.tools:
                self.tools.append(tool)
        if "F" in words:
            state.feed = words["F"]
        if "S" in words:
            state.spindle = words["S"]
        for code in block.m_codes:
            self.m_seen.add(code)
            if code in {"M3", "M4"}:
                state.spindle_on = True
            elif code == "M5":
                state.spindle_on = False
            if code in PROGRAM_END_CODES:
                self.end_seen = True

    def check_arc(self, block: _Block) -> None:
        """圆弧参数一致性：只在**已经确定**是 G2/G3 的段落上查。"""
        if self.state.motion not in {"G2", "G3"}:
            return
        words = block.words
        has_offset = any(letter in words for letter in ("I", "J", "K"))
        has_radius = "R" in words

        if has_offset and has_radius:
            self.add(
                "E002_ARC_PARAM",
                block.line_no,
                "圆心偏置（I/K）与半径 R 同时给出，控制器取哪个由实现决定",
                block.text,
            )
        elif not has_offset and not has_radius:
            self.add(
                "E002_ARC_PARAM",
                block.line_no,
                f"{self.state.motion} 既没有圆心偏置（I/K）也没有半径 R，圆弧无法成形",
                block.text,
            )
        elif has_radius and words["R"] == 0:
            self.add(
                "E002_ARC_PARAM", block.line_no, "R 为 0，圆弧退化成一点", block.text
            )
        elif has_offset:
            if "J" in words:
                self.add(
                    "E002_ARC_PARAM",
                    block.line_no,
                    "车床默认 G18（ZX 平面）用 I（X 向）与 K（Z 向），J 属铣床写法",
                    block.text,
                )
            offsets = [words[letter] for letter in ("I", "K") if letter in words]
            if not offsets or all(abs(value) < 1e-9 for value in offsets):
                self.add(
                    "E002_ARC_PARAM",
                    block.line_no,
                    "圆心偏移全为 0，起点即圆心，圆弧半径无从确定",
                    block.text,
                )

    def solve_position(self, block: _Block) -> None:
        state = self.state
        words = block.words
        if state.motion is None:
            if not self.modal_reported:
                self.add(
                    "E003_MODAL_MISSING",
                    block.line_no,
                    "带坐标的程序段之前没有 G0/G1/G2/G3，运动模态未定义",
                    block.text,
                )
                self.modal_reported = True
            return

        incremental = state.distance == "G91"
        target_x = state.x
        target_z = state.z
        if "X" in words:
            target_x = state.x + words["X"] if incremental else words["X"]
        if "Z" in words:
            target_z = state.z + words["Z"] if incremental else words["Z"]

        if (
            state.motion in {"G2", "G3"}
            and "X" in words
            and "Z" in words
            and abs(target_x - state.x) < 1e-9
            and abs(target_z - state.z) < 1e-9
        ):
            self.add(
                "E002_ARC_PARAM",
                block.line_no,
                "圆弧起点与终点重合，圆心与半径无从确定",
                block.text,
            )

        self.check_travel(block, target_x, target_z)
        self.check_feed(block)
        if "Z" in words and not self.first_z_checked:
            self.first_z_checked = True
            if target_z < self.limits.safe_z:
                self.add(
                    "W001_UNSAFE_Z",
                    block.line_no,
                    f"第一个带 Z 的程序段停在 Z{target_z:g}，低于安全高度 "
                    f"{self.limits.safe_z:g}",
                    block.text,
                )

        state.x = target_x
        state.z = target_z
        state.moved = True

    def check_travel(self, block: _Block, target_x: float, target_z: float) -> None:
        if self.state.unit == "G20":
            # 英寸程序：本检查的行程是按毫米给的，硬比会得出"超出 250 英寸"这种假结论。
            # 宁可不判并写明，也不要给一个错的结论。
            if not self.inch_travel_skipped:
                self.inch_travel_skipped = True
                self.notes.append(
                    "程序声明 G20（英寸），行程比对按毫米基准无法直接使用，已跳过 E004"
                )
            return
        limits = self.limits
        problems: list[str] = []
        if "X" in block.words and not (limits.x_min <= target_x <= limits.x_max):
            problems.append(
                f"X{target_x:g}（直径）超出 {limits.x_min:g}~{limits.x_max:g}"
            )
        if "Z" in block.words and not (limits.z_min <= target_z <= limits.z_max):
            problems.append(f"Z{target_z:g} 超出 {limits.z_min:g}~{limits.z_max:g}")
        if problems:
            self.add(
                "E004_TRAVEL_LIMIT", block.line_no, "；".join(problems), block.text
            )

    def check_feed(self, block: _Block) -> None:
        if self.state.motion not in CUTTING_CODES:
            return
        if self.state.feed is None:
            self.add(
                "E007_FEED_INVALID",
                block.line_no,
                f"{self.state.motion} 切削移动但 F 从未定义",
                block.text,
            )
        elif self.state.feed <= 0:
            self.add(
                "E007_FEED_INVALID",
                block.line_no,
                f"{self.state.motion} 切削移动但 F{self.state.feed:g} 不为正",
                block.text,
            )

    # -- 收尾检查 --

    def finish(self) -> None:
        state = self.state
        # 单位没声明：坐标是毫米还是英寸说不清，后面的行程结论都失去依据
        if not self.unit_declared:
            self.add(
                "E008_UNIT_UNDECLARED",
                self.first_line or 1,
                "程序没有声明 G20/G21，坐标按毫米假定；单位不确定时数值含义无法核对",
            )
        elif len(self.unit_declared) > 1:
            self.add(
                "E008_UNIT_UNDECLARED",
                self.first_line or 1,
                "同一程序里既写了 G20 又写了 G21：后写的覆盖前面的，前段坐标含义不确定",
            )
        if not self.end_seen:
            self.add(
                "E006_NO_END",
                self.last_line,
                "程序没有 M30 / M02 结束指令",
            )
        if state.comp in COMP_ON_CODES:
            self.add(
                "E005_TOOL_COMP",
                state.comp_line or self.last_line,
                f"{state.comp} 建立的刀补在程序结束前没有用 G40 取消",
            )
        if state.moved and state.z < self.limits.safe_z:
            self.add(
                "W001_UNSAFE_Z",
                self.last_line,
                f"程序结束时停在 Z{state.z:g}，未退回安全高度 {self.limits.safe_z:g}",
            )


def check_program(
    text: str,
    *,
    limits: TravelLimits | None = None,
    profile: ControllerProfile | None = None,
) -> Report:
    """检查一段 G 代码。**对任意文本都返回 Report，不抛异常。**

    Args:
        text: 程序全文（可含中文注释）。
        limits: 只覆盖行程与安全 Z（保留给老调用方与测试）；传了就在档案基础上替换。
        profile: 控制器档案（代码表 + 行程）。不传用出厂示例档案。

    Returns:
        `Report`：`ok` / `counts` / `issues` / `stats` / `notes`。
    """
    if not isinstance(text, str):  # 外部输入，宽松接住
        text = str(text)
    active = profile or ControllerProfile.default()
    if limits is not None:  # 兼容：只换行程，代码表仍按档案
        active = replace(active, limits=limits)
    report = _Checker(active).run(text)
    # 报告里写清"按哪份档案查的"：方案第一阶段要求"一种控制器规则明确"，
    # 不写档案名，事后无法判断这次检查依据的是什么。
    report.stats["controller"] = {
        "name": active.name,
        "g_codes": len(active.g_codes),
        "m_codes": len(active.m_codes),
        "note": active.note,
    }
    return report


# ---- 命令行 ----


def _forgiving_stdout() -> None:
    """控制台编码兜底：GBK 控制台印不出某些字符时退化成 `?`，不让程序崩掉。

    与仓库里 `make_stdout_forgiving()` 同一个理由（台账 T23），但**不 import 它**——
    `process_ai` 不许依赖 `notes-qa` 的任何东西。
    """
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):  # pragma: no cover —— 非标准流
        pass


def main(argv: list[str] | None = None) -> int:
    """`python -m process_ai <文件>`：打印检查表。有 error 时退出码 1。"""
    parser = argparse.ArgumentParser(
        prog="python -m process_ai",
        description="数控车削 G 代码静态检查（只查语法与结构一致性，不判工艺对错）",
    )
    parser.add_argument("path", help="G 代码文件（UTF-8）")
    parser.add_argument("--json", action="store_true", help="输出 JSON（给程序读）")
    parser.add_argument(
        "--x-max", type=float, default=None, help="最大加工直径（默认 250）"
    )
    parser.add_argument("--x-min", type=float, default=None, help="最小直径（默认 0）")
    parser.add_argument(
        "--z-max", type=float, default=None, help="Z 正向极限（默认 200）"
    )
    parser.add_argument(
        "--z-min", type=float, default=None, help="Z 负向极限（默认 -400）"
    )
    parser.add_argument("--safe-z", type=float, default=None, help="安全 Z（默认 2）")
    parser.add_argument(
        "--controller",
        default=None,
        help=(
            "控制器档案 JSON（代码表 + 行程）。不给就用出厂示例档案——"
            "**那份的代码表与行程都没按实机核对过**，正式判断要指定档案"
        ),
    )
    args = parser.parse_args(argv)

    path = Path(args.path)
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        print(f"读不了文件：{path}（{exc}）", file=sys.stderr)
        return 2

    if args.controller:
        try:
            profile = ControllerProfile.load(args.controller)
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 2
    else:
        profile = ControllerProfile.default()

    # 命令行给的行程覆盖档案里的值（临时试算用）；代码表永远来自档案
    overrides = {
        key: value
        for key, value in (
            ("x_min", args.x_min),
            ("x_max", args.x_max),
            ("z_min", args.z_min),
            ("z_max", args.z_max),
            ("safe_z", args.safe_z),
        )
        if value is not None
    }
    limits = replace(profile.limits, **overrides) if overrides else None
    report = check_program(text, profile=profile, limits=limits)

    if args.json:
        payload = report.to_dict() | {"source": str(path)}
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        _forgiving_stdout()
        print(report.render_text(str(path)))
    return 0 if report.ok else 1


if __name__ == "__main__":  # pragma: no cover —— 入口
    raise SystemExit(main())
