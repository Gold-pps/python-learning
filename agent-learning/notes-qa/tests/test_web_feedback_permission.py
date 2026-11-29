"""反馈写不进去时，要给出"怎么修"，而不是一段 ASGI 栈。

实测（2026-11-29）：IDE 终端里的 Python 跑在低完整性级别，`agent-learning/` 被打上 Medium 标签
（Windows 的 no-write-up 规则），于是 `POST /api/feedback` 直接 500 + 满屏 traceback，
使用者只能看到 `PermissionError: [Errno 13]`，不知道要去改目录标签。

这里用 monkeypatch 造 PermissionError：靠文件系统"造一个不可写路径"在 Windows 上不可靠
（把父路径占成文件得到的是 NotADirectoryError，不是权限错）。
"""

from __future__ import annotations

from pathlib import Path

import pytest
import web.feedback as feedback_module
from fastapi.testclient import TestClient
from web.feedback import FeedbackUnavailable, append
from web.server import create_app

STATIC = Path(__file__).resolve().parents[1] / "web" / "static"


def deny_writes(monkeypatch):
    """让 jsonl 的追加写抛 PermissionError，模拟低完整性进程写高标签目录。"""

    def fake_open(self, *args, **kwargs):
        raise PermissionError(13, "拒绝访问。", str(self))

    monkeypatch.setattr(Path, "open", fake_open)


def test_append_turns_permission_error_into_a_fixable_message(monkeypatch, tmp_path):
    deny_writes(monkeypatch)

    with pytest.raises(FeedbackUnavailable) as info:
        append(tmp_path / "feedback.jsonl", session="s1", rule_id="CR-0014", verdict="adopt")

    message = str(info.value)
    assert "写不进反馈文件" in message
    assert "icacls" in message, "要给出可直接照抄的修复命令"
    assert "完整性" in message, "要说清是权限级别问题，不是输入问题"


def test_interface_returns_503_not_500(monkeypatch, tmp_path):
    def boom(*args, **kwargs):
        raise FeedbackUnavailable("写不进反馈文件：/tmp/x\n处理：icacls 一下")

    monkeypatch.setattr(feedback_module, "append", boom)
    app = create_app(
        index_dir=tmp_path,
        log_path=tmp_path / "usage.jsonl",
        static_dir=STATIC,
        feedback_path=tmp_path / "feedback.jsonl",
        token="",
    )
    client = TestClient(app, raise_server_exceptions=False)

    resp = client.post(
        "/api/feedback",
        json={"session": "s1", "rule_id": "CR-0014", "verdict": "adopt"},
    )

    assert resp.status_code == 503, "权限问题不是用户输入错（400），也不是未知异常（500）"
    assert "icacls" in resp.json()["detail"]
