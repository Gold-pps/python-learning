"""规则目录：8 条规则的**文案是数据**，不散落在 `if` 里。

这么分开有两个理由，都不是洁癖：

1. 阶段 3 要加"结构化工艺规则库"，那时规则的形状是"可查询的数据"，现在先按那个形状写；
2. **依据要能被单独审阅**。每条规则都带 `basis`（依据原文）与 `basis_kind`（档位），
   档位只有三档，不许混写：

   - `standard`：ISO 6983 这类标准对**程序段字格式**的规定；
   - `manual`：控制器/机床手册与参数（例如行程范围、刀补的生效条件）；
   - `inference`：工程惯例，**我的推断**，默认值必须按你的机床改。

   把"推断"讲成"标准"是这类工具最容易犯的错：使用者会以为检查器说了算。

白名单同样是数据：`KNOWN_G_CODES` 只收这台车床（FANUC 0i 口径）常见的那批。
**宁可漏报也不瞎报**——不认识的代码报成错误，等于逼使用者关掉检查器。
"""

from __future__ import annotations

from dataclasses import dataclass

BASIS_STANDARD = "standard"
BASIS_MANUAL = "manual"
BASIS_INFERENCE = "inference"

BASIS_LABELS = {
    BASIS_STANDARD: "标准",
    BASIS_MANUAL: "手册",
    BASIS_INFERENCE: "推断",
}


@dataclass(frozen=True)
class Rule:
    """一条规则的静态描述。**不包含判定逻辑**——判定在 `nc_check.py`。"""

    rule_id: str
    title: str
    severity: str
    basis: str
    basis_kind: str
    why: str
    hint: str

    @property
    def is_error(self) -> bool:
        return self.severity == "error"


RULES: dict[str, Rule] = {
    "E001_UNKNOWN_CODE": Rule(
        rule_id="E001_UNKNOWN_CODE",
        title="未知或不支持的 G / M 代码",
        severity="error",
        basis="ISO 6983-1 只规定程序段的字地址格式；具体可用 G 代码由控制器实现定义。"
        "本表按 FANUC 0i 车床常见口径收录。",
        basis_kind=BASIS_MANUAL,
        why="写错一位数（G71 写成 G17）时控制器可能静默忽略，程序照跑但结果不对——"
        "这类错误靠看代码几乎发现不了。",
        hint="对照机床手册确认该代码；确认是可用的新指令后，把它加进 KNOWN_G_CODES。",
    ),
    "E002_ARC_PARAM": Rule(
        rule_id="E002_ARC_PARAM",
        title="圆弧参数不一致",
        severity="error",
        basis="ISO 6983-1：G2/G3 的圆弧由圆心偏置 I/J/K 或半径 R 二者之一确定。"
        "车床默认 G18（ZX 平面），圆心偏置用 I（X 向）与 K（Z 向）。",
        basis_kind=BASIS_STANDARD,
        why="I/K 与 R 同时给出时控制器取哪个由实现决定；两者都缺时圆弧无法成形；"
        "R=0、圆心偏移全为 0、起点终点重合，都会算出退化的圆弧。",
        hint="保留一种写法：要么给 I/K，要么给 R；并确认起点终点确实不同。",
    ),
    "E003_MODAL_MISSING": Rule(
        rule_id="E003_MODAL_MISSING",
        title="模态未定义或程序段自相矛盾",
        severity="error",
        basis="ISO 6983-1：同一程序段内同组 G 代码只应出现一个；"
        "运动方式（G0/G1/G2/G3）是模态量，**段与段之间延续**。",
        basis_kind=BASIS_STANDARD,
        why="模态就是「上一段说了算，直到被改写」。没有前置运动指令就给坐标，"
        "控制器用什么模态取决于上电状态或上一道程序，结果不可复现。",
        hint="在第一个带坐标的程序段之前显式写 G0（快速定位）。",
    ),
    "E004_TRAVEL_LIMIT": Rule(
        rule_id="E004_TRAVEL_LIMIT",
        title="坐标超出行程范围",
        severity="error",
        basis="行程由机床参数（软限位）决定，不是标准值。这里的默认范围是示例。",
        basis_kind=BASIS_MANUAL,
        why="超程在真机上会撞硬限位；在仿真里则表现为「这段程序跑不完」，"
        "而错误信息通常只说轴超程、不说哪一行。",
        hint="按机床实际软限位改 TravelLimits，或修正坐标。注意 X 是**直径**编程。",
    ),
    "E005_TOOL_COMP": Rule(
        rule_id="E005_TOOL_COMP",
        title="刀具补偿未配对",
        severity="error",
        basis="控制器手册：G41/G42 建立刀尖半径补偿，G40 取消；"
        "补偿生效需要先选刀（T 指令）并给出刀补号（D 或 T 后两位）。",
        basis_kind=BASIS_MANUAL,
        why="补偿没取消就换刀或回参考点，下一段的轨迹会带着偏移跑——"
        "而它看起来只是「尺寸差了一点」。",
        hint="在退刀段之前加 G40；并在 G41/G42 之前用 T 选刀。",
    ),
    "E006_NO_END": Rule(
        rule_id="E006_NO_END",
        title="缺少程序结束指令",
        severity="error",
        basis="ISO 6983-1：M02（程序结束）/ M30（结束并复位到程序头）。",
        basis_kind=BASIS_STANDARD,
        why="没有结束符时，不同控制器对「文件到末尾」的处理不一样："
        "有的直接停、有的等下一段。CNC 上表现为程序停在半路。",
        hint="在最后一行加 M30（需要复位到程序头）或 M02。",
    ),
    "E007_FEED_INVALID": Rule(
        rule_id="E007_FEED_INVALID",
        title="切削进给未定义或为零",
        severity="error",
        basis="ISO 6983-1：G1/G2/G3（切削进给）使用 F 字；F 是模态量。",
        basis_kind=BASIS_STANDARD,
        why="F 缺省或为 0 时，有的控制器报错，有的**按 0 进给空跑**——"
        "程序走完、工件没动，最难查的一类「没加工出来」。",
        hint="在第一次 G1 之前给 F（如 F0.2，单位由 G94/G95 决定）；检查 F0 是不是漏敲了数字。",
    ),
    "E008_UNIT_UNDECLARED": Rule(
        rule_id="E008_UNIT_UNDECLARED",
        title="未声明单位，或单位自相矛盾",
        severity="error",
        basis="ISO 6983-1：G20 为英寸、G21 为毫米，坐标与进给的**数值含义**由它决定。"
        "本检查的行程判据（X 0~250、Z -400~200）按毫米给出。",
        basis_kind=BASIS_STANDARD,
        why="不声明单位时，同一段 `G1 Z-30` 到底是 30 毫米还是 30 英寸说不清——"
        "判行程就失去依据。程序里先写 G21 后写 G20 更糟：前半段坐标按毫米、"
        "后半段按英寸，靠读代码几乎发现不了。",
        hint="在程序开头写 G21（毫米）或 G20（英寸）；同一程序只保留一种。"
        "声明 G20 时本检查会跳过行程比对（毫米基准无法换算），并在备注里写明。",
    ),
    "W001_UNSAFE_Z": Rule(
        rule_id="W001_UNSAFE_Z",
        title="未从安全 Z 高度起刀 / 退刀",
        severity="warning",
        basis="工程惯例，**不是标准**：起刀点应高于工件与卡盘的安全距离。"
        "具体高度随机床、工件、夹具而变，默认 2 mm 只是示例。",
        basis_kind=BASIS_INFERENCE,
        why="从工件表面高度起刀或就地停在工件旁，换刀/回零时容易撞件。"
        "它不一定是错的（某些工况刻意贴近），所以只报提示、不阻断。",
        hint="第一段用 G0 退到安全 Z，结束前也回到安全点；或用 --safe-z 改阈值。",
    ),
}


KNOWN_G_CODES: frozenset[str] = frozenset(
    {
        "G0",
        "G1",
        "G2",
        "G3",
        "G4",
        "G17",
        "G18",
        "G19",
        "G20",
        "G21",
        "G28",
        "G32",
        "G40",
        "G41",
        "G42",
        "G50",
        "G53",
        "G54",
        "G55",
        "G56",
        "G57",
        "G58",
        "G59",
        "G65",
        "G66",
        "G68",
        "G70",
        "G71",
        "G72",
        "G73",
        "G74",
        "G75",
        "G76",
        "G90",
        "G91",
        "G92",
        "G94",
        "G95",
        "G96",
        "G97",
        "G98",
        "G99",
    }
)

KNOWN_M_CODES: frozenset[str] = frozenset(
    {
        "M0",
        "M1",
        "M2",
        "M3",
        "M4",
        "M5",
        "M6",  # 换刀（有的车床用 T 指令，M6 也常见）
        "M8",
        "M9",
        "M10",  # 卡盘夹紧
        "M11",  # 卡盘松开
        "M19",  # 主轴定向
        "M30",
        "M98",
        "M99",
    }
)

# 模态组：同组内后写的覆盖先写的，**同一程序段里出现两个就是矛盾**。
G_CODE_GROUPS: dict[str, frozenset[str]] = {
    "motion": frozenset({"G0", "G1", "G2", "G3"}),
    "plane": frozenset({"G17", "G18", "G19"}),
    "unit": frozenset({"G20", "G21"}),
    "comp": frozenset({"G40", "G41", "G42"}),
    "wcs": frozenset({"G54", "G55", "G56", "G57", "G58", "G59"}),
    "distance": frozenset({"G90", "G91"}),
    "feedmode": frozenset({"G94", "G95"}),
    "speedmode": frozenset({"G96", "G97"}),
    "retract": frozenset({"G98", "G99"}),
}

CODE_TO_GROUP: dict[str, str] = {
    code: group for group, codes in G_CODE_GROUPS.items() for code in codes
}

CUTTING_CODES: frozenset[str] = frozenset({"G1", "G2", "G3"})
PROGRAM_END_CODES: frozenset[str] = frozenset({"M2", "M30"})
COMP_ON_CODES: frozenset[str] = frozenset({"G41", "G42"})
