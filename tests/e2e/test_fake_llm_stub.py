#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unit tests for fake_llm_server.py on an ephemeral local port."""

from __future__ import annotations

import json
import sys
import threading
from pathlib import Path
from typing import Iterator, List

import httpx
import pytest

E2E_DIR = Path(__file__).resolve().parent
if str(E2E_DIR) not in sys.path:
    sys.path.insert(0, str(E2E_DIR))

import fake_llm_server  # noqa: E402


@pytest.fixture(scope="module")
def fake_llm_url() -> Iterator[str]:
    server = fake_llm_server.create_server("127.0.0.1", 0)
    host, port = server.server_address
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://{host}:{port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5.0)


def test_health_endpoint(fake_llm_url: str) -> None:
    with httpx.Client(base_url=fake_llm_url, trust_env=False, timeout=5.0) as client:
        resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


def test_non_streaming_compliance_routing(fake_llm_url: str) -> None:
    with httpx.Client(base_url=fake_llm_url, trust_env=False, timeout=5.0) as client:
        # 1. 弹性 / 浮动 -> NEEDS_REVIEW + LOW
        r_review = client.post(
            "/v1/chat/completions",
            json={
                "model": "deepseek-chat",
                "stream": False,
                "messages": [
                    {"role": "system", "content": "跨文档合规偏离表条款比对"},
                    {
                        "role": "user",
                        "content": (
                            "【招标文件要求】：交货期 <= 60天\n"
                            "【投标文件响应片段】：常规周期45-75天弹性排期，可浮动调整"
                        ),
                    },
                ],
            },
        )
        assert r_review.status_code == 200
        j_review = json.loads(r_review.json()["choices"][0]["message"]["content"])
        assert j_review["status"] == "NEEDS_REVIEW"
        assert j_review["confidence"] == "LOW"

        # 2. 12个月 -> NEGATIVE_DEVIATION
        r_neg = client.post(
            "/v1/chat/completions",
            json={
                "model": "deepseek-chat",
                "stream": False,
                "messages": [
                    {"role": "system", "content": "跨文档合规偏离表条款比对"},
                    {
                        "role": "user",
                        "content": (
                            "【招标文件要求】：质保期 >= 36个月\n"
                            "【投标文件响应片段】：提供12个月免费质保"
                        ),
                    },
                ],
            },
        )
        assert r_neg.status_code == 200
        j_neg = json.loads(r_neg.json()["choices"][0]["message"]["content"])
        assert j_neg["status"] == "NEGATIVE_DEVIATION"

        # 3. 其余 -> COMPLIANT
        r_ok = client.post(
            "/v1/chat/completions",
            json={
                "model": "deepseek-chat",
                "stream": False,
                "messages": [
                    {"role": "system", "content": "跨文档合规偏离表条款比对"},
                    {
                        "role": "user",
                        "content": (
                            "【招标文件要求】：质保期 >= 36个月，不得低于36个月\n"
                            "【投标文件响应片段】：提供36个月原厂免费质保，完全满足"
                        ),
                    },
                ],
            },
        )
        assert r_ok.status_code == 200
        j_ok = json.loads(r_ok.json()["choices"][0]["message"]["content"])
        assert j_ok["status"] == "COMPLIANT"


def test_non_streaming_tender_analysis_and_evaluation_routing(fake_llm_url: str) -> None:
    with httpx.Client(base_url=fake_llm_url, trust_env=False, timeout=5.0) as client:
        r_tender = client.post(
            "/v1/chat/completions",
            json={
                "model": "deepseek-chat",
                "stream": False,
                "messages": [
                    {"role": "user", "content": "请对招标文件进行智能体检分析"}
                ],
            },
        )
        assert r_tender.status_code == 200
        j_tender = json.loads(r_tender.json()["choices"][0]["message"]["content"])
        assert "summary" in j_tender
        assert "key_metrics" in j_tender
        assert isinstance(j_tender["disqualification_redlines"], list)

        r_eval = client.post(
            "/v1/chat/completions",
            json={
                "model": "deepseek-chat",
                "stream": False,
                "messages": [
                    {"role": "user", "content": "请生成评标委员会综合评审汇总综述"}
                ],
            },
        )
        assert r_eval.status_code == 200
        j_eval = json.loads(r_eval.json()["choices"][0]["message"]["content"])
        assert "summary" in j_eval
        assert j_eval["overall_status"] == "PASS"


def test_streaming_sse_format_and_citation(fake_llm_url: str) -> None:
    chunks: List[dict] = []
    saw_done = False

    with httpx.Client(base_url=fake_llm_url, trust_env=False, timeout=5.0) as client:
        with client.stream(
            "POST",
            "/v1/chat/completions",
            json={
                "model": "deepseek-chat",
                "stream": True,
                "messages": [
                    {"role": "system", "content": "只根据[S1]文档作答"},
                    {"role": "user", "content": "质保期要求是多少？"},
                ],
            },
        ) as resp:
            assert resp.status_code == 200
            assert "text/event-stream" in resp.headers.get("content-type", "")
            for line in resp.iter_lines():
                if not line:
                    continue
                assert line.startswith("data: "), f"Invalid SSE line: {line!r}"
                data_part = line[len("data: ") :]
                if data_part == "[DONE]":
                    saw_done = True
                    continue
                obj = json.loads(data_part)
                assert "choices" in obj and isinstance(obj["choices"], list)
                assert "delta" in obj["choices"][0]
                chunks.append(obj)

    assert saw_done is True
    assert len(chunks) >= 2
    full_text = "".join(
        (c["choices"][0]["delta"].get("content") or "")
        for c in chunks
    )
    assert "[S1]" in full_text
    assert chunks[-1]["choices"][0]["finish_reason"] == "stop"


def test_non_streaming_tool_calls_and_intent_rewrite(fake_llm_url: str) -> None:
    with httpx.Client(base_url=fake_llm_url, trust_env=False, timeout=5.0) as client:
        # Slow-path ComplianceReviewAgent tool_calls -> finalize
        r_tool = client.post(
            "/v1/chat/completions",
            json={
                "model": "deepseek-chat",
                "stream": False,
                "tools": [{"type": "function", "function": {"name": "finalize"}}],
                "messages": [
                    {"role": "system", "content": "投标合规审查专家"},
                    {
                        "role": "user",
                        "content": (
                            "【招标文件要求】：★交货期 <= 60天\n"
                            "【首轮候选片段】：\n- [doc1_5] (page=2, score=0.72): 常规45至75天弹性排期"
                        ),
                    },
                ],
            },
        )
        assert r_tool.status_code == 200
        msg = r_tool.json()["choices"][0]["message"]
        assert len(msg["tool_calls"]) == 1
        fn = msg["tool_calls"][0]["function"]
        assert fn["name"] == "finalize"
        args = json.loads(fn["arguments"])
        assert args["status"] == "NEEDS_REVIEW"
        assert args["confidence"] == "LOW"
        assert args["evidence_chunk_ids"] == ["doc1_5"]

        # Intent & rewrite
        r_rw = client.post(
            "/v1/chat/completions",
            json={
                "model": "deepseek-chat",
                "stream": False,
                "messages": [
                    {
                        "role": "user",
                        "content": '意图分类：{{"intent": "chat|list|search"}}\n用户问题：质保期是多少？',
                    }
                ],
            },
        )
        assert r_rw.status_code == 200
        rw_obj = json.loads(r_rw.json()["choices"][0]["message"]["content"])
        assert rw_obj["intent"] == "search"
        assert "质保期" in rw_obj["query"]

