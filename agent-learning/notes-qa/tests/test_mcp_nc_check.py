"""第 4 个工具 `check_nc_program` 的离线测试（第五阶段 H1）。

它是**跨包**的第一个工具：`notes-qa/mcp_server` → `process_ai`（单向）。
所以这里除了"工具能用"，还要钉两件事：

1. **它不需要索引**：`search_corpus` 那条链路要加载向量模型，而检查器是纯文本处理——
   在"没有语料、没有索引"的机器上也必须能调（CI 上就是这种情况）；
2. **它不收路径**：参数只有程序文本，这是刻意的边界（别的 Agent 调它，
   给一个能读本地文件的参数等于开路径穿越口）。
"""

from __future__ import annotations

import asyncio
import json

import pytest
from mcp_server import server as mcp

BAD_PROGRAM = (
    "G21 G40 G99\n"
    "T0101\n"
    "G0 X52 Z2\n"
    "G1 Z-10 F0.2\n"
    "G0 X300 Z100\n"  # X300 超出行程
    "M30\n"
)
GOOD_PROGRAM = "G21 T0101\nG0 X52 Z2\nG1 Z-10 F0.2\nG0 X100 Z100\nM30\n"


def call(server, name: str, arguments: dict) -> dict:
    """同步调一个工具（`call_tool` 是协程）。

    三种形态都要认（与 `test_mcp_server.py::payload` 同一个理由）：
    `structured_content` 是 dict / 被包成 `{"result": ...}` / 为 `None` 时从文本内容解析。
    """
    result = asyncio.run(server.call_tool(name, arguments))
    data = result.structured_content
    if isinstance(data, dict) and set(data) == {"result"}:
        return data["result"]
    if data is None:
        return json.loads(result.content[0].text)
    return data


@pytest.fixture(autouse=True)
def no_index(monkeypatch):
    """**故意不提供索引**：这条链路不该碰检索器，碰了就说明设计跑偏了。"""
    monkeypatch.delenv("NOTES_QA_INDEX", raising=False)
    mcp.set_retriever(None)
    yield
    mcp.set_retriever(None)


def test_reports_issues_with_line_rule_and_basis():
    server = mcp.build_server()

    result = call(server, "check_nc_program", {"program": BAD_PROGRAM})

    assert result["ok"] is False
    assert result["counts"] == {"error": 1, "warning": 0}
    issue = result["issues"][0]
    assert issue["line_no"] == 5
    assert issue["rule_id"] == "E004_TRAVEL_LIMIT"
    assert issue["severity"] == "error"
    assert issue["basis"] and issue["hint"]
    assert issue["basis_kind"] in {"standard", "manual", "inference"}


def test_clean_program_passes():
    server = mcp.build_server()

    result = call(server, "check_nc_program", {"program": GOOD_PROGRAM})

    assert result["ok"] is True
    assert result["issues"] == []
    assert result["stats"]["blocks"] == 5


def test_blank_program_returns_error_instead_of_raising():
    """外部输入的空值要**返回说明**，不能抛异常（客户端只看得到一句通用错误）。"""
    server = mcp.build_server()

    for blank in ("", "   ", "\n"):
        result = call(server, "check_nc_program", {"program": blank})
        assert result["error"], result


def test_hint_states_the_boundary_so_the_caller_can_repeat_it():
    """边界要随返回值一起走——调用方是 Agent，它得能原样转告使用者。"""
    server = mcp.build_server()

    result = call(server, "check_nc_program", {"program": GOOD_PROGRAM})

    assert "不判工艺" in result["hint"]
    assert "standard" in result["hint"]


def test_tool_has_no_path_argument():
    """只收文本、不收路径：参数表里出现 `path` / `file` 就是把边界开了个口。"""
    server = mcp.build_server()
    tools = {tool.name: tool for tool in asyncio.run(server.list_tools())}

    schema = tools["check_nc_program"].input_schema
    assert set(schema["properties"]) == {"program"}
    assert schema["required"] == ["program"]


def test_check_reports_the_fourth_tool_and_its_backend(tmp_path, monkeypatch, capsys):
    """`--check` 要连**第 4 个工具的后端**一起自检——否则跨包 import 断了也显示"一切正常"。

    自建空索引写在 `tmp_path` 里（台账 T54 的规矩）：`--check` 在索引不就绪时返回 1
    是正确行为，而 CI 上没有 `data/`。
    """
    for name in ("chunks.jsonl", "vectors.npz", "meta.json"):
        (tmp_path / name).write_text("", encoding="utf-8")
    monkeypatch.setenv("NOTES_QA_INDEX", str(tmp_path))

    assert mcp.main(["--check"]) == 0

    report = json.loads(capsys.readouterr().out)
    assert report["nc_check_ready"] is True, report
    assert "check_nc_program" in report["tools"]
    assert len(report["tools"]) == 4
