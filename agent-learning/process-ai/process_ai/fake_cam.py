"""假 NX CAM 节点：**没有许可证也能把编排测完**（第五阶段 H2）。

它替代的是这条链上"真工业软件"那一环：

```text
补制造条件 → 候选工艺方案 → [NX CAM 任务配置 → 刀轨计算 → 后处理] → 候选 NC 程序
                                    └── 本文件模拟的就是这三步 ──┘
```

契约（真适配器要按这个实现，`tests/test_cam_contract.py` 逐条验）：

1. `generate(request) -> CamResult`，**不许抛异常**——超时、错误码、产物缺失三种失败
   都要用返回值表达。理由：抛异常的适配器会让编排层分不清"节点坏了"和"节点说不行"；
2. `elapsed_ms` 必须由适配器自己填（真节点是外部进程，编排层测不到它的内部耗时）；
3. 失败分两类，**别混**：
   - `timed_out=True`：不知道里面发生了什么 → 编排层**可以重试**；
   - `error_code="CAM_XXX"`：明确的业务错误（缺刀具、参数越界）→ 重试没意义，直接异常；
4. 成功但没有产物（`ok=True, program=""`）是合法的返回——现实中"报成功但文件没生成"
   确实会发生，编排层必须能识别，而不是当成成功。

`FakeCamNode` 的失败是**按调用次数**注入的：`fail_times=1` 表示第一次失败、第二次成功，
这正是验收 ② 要的场景（重试 1 次后恢复）。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_PROGRAM = """%
O0001 (FakeCamNode 生成的候选程序：只用于跑通编排，不是真刀轨)
G21 G40 G99
T0101
G54
G97 S800 M03
G0 X52 Z2
G1 Z-30 F0.2
G1 X48
G0 X100 Z100
M05
M30
%
"""
"""默认可选程序：**必须能通过 `nc_check`**（否则"生成成功"下来就是检查不通过，
演示时看不出编排跑通了没）。改它以后要跑 `pytest tests/test_fake_cam.py`。"""

CAM_BUSY = "CAM_BUSY"
"""示例错误码：机床被占用。属于"明确业务错误"，重试没意义。"""


@dataclass(frozen=True)
class CamRequest:
    """给节点的一次请求。`spec` 是解析后的零件需求单（dict）。"""

    task_id: str
    spec: dict
    out_dir: Path


@dataclass(frozen=True)
class CamResult:
    """节点的返回。**三种失败都能表达**，看 `timed_out` / `error_code` / `program`。"""

    ok: bool
    program: str = ""
    error_code: str = ""
    timed_out: bool = False
    elapsed_ms: int = 0
    detail: str = ""


@dataclass
class FakeCamNode:
    """按调用次数注入失败的假节点。

    Args:
        fail_times: 前几次调用失败（0 表示全成功）。第 `fail_times + 1` 次开始成功。
        timeout: 失败时用"超时"表达，否则用 `error_code`。
        error_code: `timeout=False` 时返回的错误码。
        drop_artifact: 成功但**不给产物**（模拟"报成功、文件没生成"）。
        program: 覆盖默认产物程序（用来造"生成出来就有错"的场景）。
        delay_ms: 每次调用先睡这么久（验证耗时是否被记录；测试里别给太大）。
    """

    fail_times: int = 0
    timeout: bool = False
    error_code: str = CAM_BUSY
    drop_artifact: bool = False
    program: str | None = None
    delay_ms: int = 0
    calls: int = field(default=0, init=False)

    def generate(self, request: CamRequest) -> CamResult:
        self.calls += 1
        started = time.perf_counter()
        if self.delay_ms:
            time.sleep(self.delay_ms / 1000)

        if self.calls <= self.fail_times:
            elapsed = int((time.perf_counter() - started) * 1000)
            if self.timeout:
                return CamResult(
                    ok=False,
                    timed_out=True,
                    elapsed_ms=max(elapsed, 1),
                    detail=f"第 {self.calls} 次调用超时（模拟）",
                )
            return CamResult(
                ok=False,
                error_code=self.error_code,
                elapsed_ms=elapsed,
                detail=f"第 {self.calls} 次调用返回错误码 {self.error_code}",
            )

        elapsed = int((time.perf_counter() - started) * 1000)
        if self.drop_artifact:
            return CamResult(
                ok=True,
                program="",
                elapsed_ms=elapsed,
                detail="报成功，但没有产物文件（模拟）",
            )
        return CamResult(
            ok=True,
            program=self.program if self.program is not None else DEFAULT_PROGRAM,
            elapsed_ms=elapsed,
            detail=f"任务 {request.task_id} 生成完成",
        )
