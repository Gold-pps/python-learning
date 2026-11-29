"""假 CAM 节点的**契约测试**（第五阶段 H2 验收 ④）。

契约测试的意思是：以后换成真的 NX CAM 适配器，这一组测试**原样拿来验它**。
所以断言只碰契约，不碰实现细节——尤其不要断言"它内部睡了几毫秒"。

四条契约：

1. 成功时给非空程序，且**默认程序必须能通过静态检查**（否则演示看不出编排跑通了）；
2. 超时用 `timed_out=True` 表达，**不许抛异常**；
3. 错误码用 `error_code` 表达，且能原样传出来；
4. "报成功但没有产物"是合法返回，编排层要能识别。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from process_ai import CamRequest, CamResult, FakeCamNode, check_program


@pytest.fixture
def request_(tmp_path):
    return CamRequest(
        task_id="TURN-2026-0001",
        spec={"part_no": "DEMO", "material": "45 钢"},
        out_dir=tmp_path,
    )


def test_success_returns_a_program_that_passes_the_checker(request_):
    result = FakeCamNode().generate(request_)

    assert isinstance(result, CamResult)
    assert result.ok is True
    assert result.program.strip()
    assert result.error_code == ""
    assert result.timed_out is False
    assert check_program(result.program).ok is True, (
        "默认产物必须能通过静态检查——否则「生成成功」这一步就永远走不到完成"
    )


def test_timeout_is_reported_as_a_value_not_an_exception(request_):
    result = FakeCamNode(fail_times=1, timeout=True).generate(request_)

    assert result.ok is False
    assert result.timed_out is True
    assert result.error_code == "", "超时不是业务错误码，两者别混"


def test_error_code_passes_through_unchanged(request_):
    result = FakeCamNode(fail_times=1, error_code="CAM_TOOL_MISSING").generate(request_)

    assert result.ok is False
    assert result.timed_out is False
    assert result.error_code == "CAM_TOOL_MISSING"


def test_dropping_the_artifact_is_a_success_with_empty_program(request_):
    result = FakeCamNode(drop_artifact=True).generate(request_)

    assert result.ok is True
    assert result.program == "", "报成功但没产物：编排层必须自己识别，别指望节点报错"


def test_failure_is_injected_by_call_count(request_):
    """`fail_times=1` 的语义是"第一次失败、第二次成功"——重试测试全靠它。"""
    node = FakeCamNode(fail_times=1, timeout=True)

    first = node.generate(request_)
    second = node.generate(request_)

    assert first.ok is False and second.ok is True
    assert node.calls == 2


def test_elapsed_is_reported_by_the_node(request_):
    """耗时由节点自己填：真节点是外部进程，编排层测不到它内部。"""
    result = FakeCamNode(delay_ms=5).generate(request_)

    assert result.elapsed_ms >= 0
    assert isinstance(Path(request_.out_dir), Path)
