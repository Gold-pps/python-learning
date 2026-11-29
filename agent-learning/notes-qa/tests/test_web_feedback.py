"""网页上的人工反馈：点"采纳/否决/拿不准"要落盘，且与命令行共用一份数据。"""

from __future__ import annotations

import json

import pytest
from web.feedback import VERDICTS, append, stats
from web.server import DEFAULT_FEEDBACK_PATH, create_app


def test_append_writes_one_json_line(tmp_path):
    path = tmp_path / "feedback.jsonl"

    entry = append(path, session="s1", rule_id="cr-0095", verdict="adopt", why="区间对")

    assert entry["rule_id"] == "CR-0095", "规则号统一大写，免得统计时分成两个键"
    assert entry["task_id"] == "web-s1"
    lines = path.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])["verdict"] == "adopt"


def test_changing_mind_in_the_same_session_counts_once(tmp_path):
    """同一会话内改主意只算最后一次；换会话算新记录。"""
    path = tmp_path / "feedback.jsonl"

    append(path, session="s1", rule_id="CR-0095", verdict="reject")
    append(path, session="s1", rule_id="CR-0095", verdict="adopt")
    append(path, session="s2", rule_id="CR-0095", verdict="adopt")

    result = stats(path)
    assert result["total"] == 2
    assert result["by_rule"]["CR-0095"] == {"adopt": 2, "reject": 0, "unsure": 0}


def test_stats_split_web_and_task_sources(tmp_path):
    """网页写的和命令行写的在同一份文件里，统计时要能分开看。"""
    path = tmp_path / "feedback.jsonl"
    path.write_text(
        json.dumps({"task_id": "TURN-2026-0010", "rule_id": "CR-0095", "verdict": "adopt"})
        + "\n",
        encoding="utf-8",
    )
    append(path, session="s1", rule_id="CR-0099", verdict="unsure")

    result = stats(path)
    assert result["by_source"] == {"web": 1, "task": 1}


def test_empty_file_reports_no_rate_instead_of_zero(tmp_path):
    result = stats(tmp_path / "none.jsonl")

    assert result["total"] == 0
    assert result["adopt_rate"] is None, "0% 会被读成'全被否决'"


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"session": "", "rule_id": "CR-1", "verdict": "adopt"}, "session"),
        ({"session": "s", "rule_id": "", "verdict": "adopt"}, "rule_id"),
        ({"session": "s", "rule_id": "CR-1", "verdict": "部分采纳"}, "verdict"),
    ],
)
def test_bad_input_is_rejected_with_a_readable_message(tmp_path, kwargs, message):
    with pytest.raises(ValueError, match=message):
        append(tmp_path / "f.jsonl", **kwargs)


def test_endpoint_records_and_reports(tmp_path):
    """走一遍真实 HTTP：POST 记录 → GET 汇总。"""
    from fastapi.testclient import TestClient

    path = tmp_path / "feedback.jsonl"
    with TestClient(create_app(static_dir=tmp_path, feedback_path=path)) as client:
        posted = client.post(
            "/api/feedback",
            json={"session": "s1", "rule_id": "CR-0095", "verdict": "adopt", "why": "对"},
        )
        assert posted.status_code == 200, posted.text

        bad = client.post(
            "/api/feedback", json={"session": "s1", "rule_id": "CR-0095", "verdict": "ok"}
        )
        assert bad.status_code == 400

        summary = client.get("/api/feedback/stats").json()

    assert summary["total"] == 1
    assert summary["by_verdict"]["adopt"] == 1
    assert set(VERDICTS) == {"adopt", "reject", "unsure"}


def test_default_path_is_shared_with_the_task_cli():
    """默认写到 `process-ai/.tasks/feedback.jsonl`——与 `task feedback` 同一份。"""
    assert DEFAULT_FEEDBACK_PATH.name == "feedback.jsonl"
    assert DEFAULT_FEEDBACK_PATH.parent.name == ".tasks"
    assert "process-ai" in DEFAULT_FEEDBACK_PATH.parts
