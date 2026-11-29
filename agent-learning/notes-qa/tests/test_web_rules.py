"""规则查询接口（`/api/rules`）：离线、0 元、与索引解耦。

这一组钉三件事：
1. 规则命中要带出处（`文件:页码`），并带上边界声明；
2. 索引不可用时**只降级证据侧**，规则照常给（两套东西不该一起失效）；
3. 口令保护与问题长度校验与 `/api/ask` 一致。
"""

from __future__ import annotations

import json
from pathlib import Path

from _web_fakes import HITS, FakeRetriever
from fastapi.testclient import TestClient
from web.server import create_app

RULE = {
    "rule_id": "CR-9001",
    "statement": "车螺纹选刀垫时，角度应在 -2°至 4° 范围内",
    "applies_to": {"materials": [], "features": ["螺纹"], "operations": ["车削"]},
    "evidence": [
        {
            "source": "车削工艺/测试手册.pdf",
            "locator": "第 39 页",
            "quote": "可用的刀垫为-2º至4º (以1º递增)",
        }
    ],
    "origin": "extracted",
    "parameters": {"刀垫角度范围_deg": "-2至4"},
    "note": "",
}


def write_rules(tmp_path: Path) -> Path:
    path = tmp_path / "rules.jsonl"
    path.write_text(json.dumps(RULE, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def make_client(tmp_path: Path, *, token: str | None = None) -> TestClient:
    return TestClient(
        create_app(
            retriever=FakeRetriever(fallback=HITS),
            token=token,
            log_path=None,
            rules_path=write_rules(tmp_path),
        )
    )


def test_rules_endpoint_returns_hits_with_citation(tmp_path):
    with make_client(tmp_path) as client:
        resp = client.post(
            "/api/rules",
            json={"question": "车螺纹怎么选刀垫", "features": ["螺纹"], "operation": "车削"},
        )

    body = resp.json()
    assert resp.status_code == 200
    assert body["rules"][0]["rule"]["rule_id"] == "CR-9001"
    assert body["rules"][0]["rule"]["evidence"][0]["locator"] == "第 39 页"
    assert body["cost_cny"] == 0.0, "这条路径不调模型，成本写死 0"
    assert "裁决权在工艺员" in body["boundary"], "边界声明要出到前端"
    assert body["evidence"], "证据侧也要给（假检索器有命中）"


def test_evidence_items_are_flat_with_text(tmp_path):
    """前端直接读 `source_path` / `locator` / `text`（扁平）。

    这条断言来自一次真实事故：前端写成 `item.chunk.xxx`，界面上的证据全渲染成 `1. [] …`，
    而接口返回的其实是扁平的 `SearchHit.to_dict()`。字段名变了不报错，只是显示成空。
    """
    with make_client(tmp_path) as client:
        body = client.post("/api/rules", json={"question": "车螺纹选刀垫"}).json()

    item = body["evidence"][0]
    assert "source_path" in item and "locator" in item and "text" in item
    assert "chunk" not in item, "别加一层嵌套：前端与导出都按扁平读"


def test_rules_endpoint_reports_the_part_context(tmp_path):
    with make_client(tmp_path) as client:
        body = client.post(
            "/api/rules",
            json={
                "question": "车螺纹怎么选刀垫",
                "material": "45钢",
                "features": ["螺纹", "外圆"],
                "operation": "车削",
            },
        ).json()

    assert body["context"]["material"] == "45钢"
    assert body["context"]["features"] == ["螺纹", "外圆"]


def test_empty_question_is_rejected(tmp_path):
    with make_client(tmp_path) as client:
        resp = client.post("/api/rules", json={"question": "   "})

    assert resp.status_code == 400
    assert "不能为空" in resp.json()["detail"]


def test_rules_endpoint_requires_token_when_configured(tmp_path):
    with make_client(tmp_path, token="s3cret") as client:
        assert client.post("/api/rules", json={"question": "x"}).status_code == 401
        ok = client.post(
            "/api/rules", json={"question": "x"}, headers={"X-Token": "s3cret"}
        )

    assert ok.status_code == 200


def test_missing_rulebase_says_so_instead_of_crashing(tmp_path):
    client = TestClient(
        create_app(
            retriever=FakeRetriever(fallback=HITS),
            token=None,
            log_path=None,
            rules_path=tmp_path / "没有这个文件.jsonl",
        )
    )
    with client:
        resp = client.post("/api/rules", json={"question": "车螺纹"})

    assert resp.status_code == 503
    assert "规则库不可用" in resp.json()["detail"]


def test_index_outage_only_drops_the_evidence_side(tmp_path):
    """索引没建好时规则照常给——规则库在 `process-ai/rules/`，与 `data/index` 是两套东西。"""
    client = TestClient(
        create_app(
            index_dir=tmp_path / "还没建库",
            retriever=None,
            token=None,
            log_path=None,
            rules_path=write_rules(tmp_path),
        )
    )
    with client:
        body = client.post(
            "/api/rules", json={"question": "车螺纹怎么选刀垫", "features": ["螺纹"]}
        ).json()

    assert body["rules"], "规则侧不该被索引拖垮"
    assert body["evidence"] == []


def test_page_ships_the_rules_panel(tmp_path):
    """面板没了接口也就没人用得上——首页必须有这几个 id。"""
    with make_client(tmp_path) as client:
        page = client.get("/").text

    for element in ('id="rq"', 'id="rmat"', 'id="rfeat"', 'id="rop"', 'id="rbtn"', 'id="rout"'):
        assert element in page, element
