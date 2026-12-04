# -*- coding: utf-8 -*-
"""P0-1/P0-2 防默认放行、双后端 get_neighbors 与 ComplianceReviewAgent 真 Agent 单元测试。"""

import asyncio
import json
import os
import sys
import threading
from typing import Any, Dict, List

import pytest

_RAG_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _RAG_DIR not in sys.path:
    sys.path.insert(0, _RAG_DIR)

os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"
os.environ.setdefault("DEEPSEEK_API_KEY", "sk-pytest-offline-dummy")
os.environ.setdefault("RAG_INTERNAL_TOKEN", "pytest-secure-internal-token-2026")

from app.agents.compliance_review_agent import ComplianceReviewAgent  # noqa: E402
from app.agents.tools import TOOL_SCHEMAS, ToolContext, execute_tool_call  # noqa: E402
from app.core.config import Config  # noqa: E402
from app.services.compliance_agent import (  # noqa: E402
    CONFIDENCE_HIGH,
    CONFIDENCE_LOW,
    ComplianceAgent,
    OVERALL_RISK,
    STATUS_COMPLIANT,
    STATUS_MISSING,
    STATUS_NEEDS_REVIEW,
    STATUS_NEGATIVE_DEVIATION,
    _parse_llm_alignment_result,
    evaluate_clause_by_rules,
)
from app.services.rag_service import RAGService  # noqa: E402


# ── 1. P0-1：防默认放行（规则引擎 + LLM 非法/空 status 解析） ───────────────


def test_p01_rule_engine_rejects_response_trap_and_length_fallback():
    """含“响应”字样但实质减配/含糊，以及长度>=15的含糊文本，严禁自动判 COMPLIANT。"""
    # 1) 含“响应”字样但减配关键词命中 -> NEGATIVE_DEVIATION
    st1, _, _, _ = evaluate_clause_by_rules(
        "技术参数",
        "★须配置双路计算处理单元",
        "我方响应招标文件要求，实际采用单路标准版处理单元（减配替代）",
        is_starred=True,
    )
    assert st1 == STATUS_NEGATIVE_DEVIATION

    # 2) 含“响应”字样但语义含糊（无强肯定表达）-> NEEDS_REVIEW + LOW（不再自动 COMPLIANT）
    st2, _, _, conf2 = evaluate_clause_by_rules(
        "技术参数",
        "★须配备独立医用诊断工作站及双屏显示器",
        "我方响应本条款要求，具体配置待定并按后续协商方案供货",
        is_starred=True,
    )
    assert st2 == STATUS_NEEDS_REVIEW
    assert conf2 == CONFIDENCE_LOW

    # 3) 强肯定表达且无负偏离 -> 才可判 COMPLIANT
    st3, _, _, conf3 = evaluate_clause_by_rules(
        "技术参数",
        "★须配备独立医用诊断工作站",
        "我方完全响应并完全满足招标文件要求，无偏离",
        is_starred=True,
    )
    assert st3 == STATUS_COMPLIANT
    assert conf3 == CONFIDENCE_HIGH

    # 4) 资质类 len > 20 但混入“补办/响应”且无明确已提供证据 -> 严禁放行
    st4, _, _, conf4 = evaluate_clause_by_rules(
        "商务条款",
        "★投标人须具备有效的辐射安全许可证",
        "我方积极响应本项目资质要求，相关证件拟于中标后再行办理提供",
        is_starred=True,
    )
    assert st4 == STATUS_NEEDS_REVIEW
    assert conf4 == CONFIDENCE_LOW

    # 5) 工期/交货期包含“弹性/浮动”等不确定表述 -> 严禁按单点极值快判，转 NEEDS_REVIEW + LOW
    st5, _, _, conf5 = evaluate_clause_by_rules(
        "商务条款",
        "★交货期：合同签订后 <= 60日历天完成到货安装。",
        "交货期响应：常规供货周期约 45 至 75 天弹性排期，具体进度可随现场条件浮动调整。",
        is_starred=True,
    )
    assert st5 == STATUS_NEEDS_REVIEW
    assert conf5 == CONFIDENCE_LOW


def test_p01_llm_invalid_or_empty_status_and_default_confidence():
    """LLM 返回非法/空 status 一律降级 NEEDS_REVIEW，缺省 confidence 一律填 LOW。"""
    st_bad, _, _, conf_bad = _parse_llm_alignment_result(
        {"status": "PARTIAL_OK", "confidence": "HIGH", "bid_response": "含糊"},
        "含糊片段",
    )
    assert st_bad == STATUS_NEEDS_REVIEW
    assert conf_bad == CONFIDENCE_LOW

    st_empty, _, _, conf_empty = _parse_llm_alignment_result(
        {"status": "", "bid_response": "空状态"},
        "空状态片段",
    )
    assert st_empty == STATUS_NEEDS_REVIEW
    assert conf_empty == CONFIDENCE_LOW

    # 合法状态但缺省 confidence -> 不得默认 HIGH，必须填 LOW
    st_valid, _, _, conf_missing = _parse_llm_alignment_result(
        {"status": "COMPLIANT", "bid_response": "完全满足"},
        "完全满足",
    )
    assert st_valid == STATUS_COMPLIANT
    assert conf_missing == CONFIDENCE_LOW


# ── 2. P0-2：Top-3 检索门槛（retrieval_miss vs MISSING）与 ★ NEEDS_REVIEW ──


def test_p02_retrieval_miss_vs_explicit_missing_and_starred_needs_review(monkeypatch):
    """验证 retrieval_miss -> NEEDS_REVIEW（不进废标表，触发 RISK），高置信写明不提供 -> MISSING。"""
    monkeypatch.setattr(Config, "COMPLIANCE_RETRIEVAL_MIN_SCORE", 0.15)
    monkeypatch.setattr(Config, "COMPLIANCE_AGENT_ENABLED", False)

    class MissThenExplicitRAG:
        def retrieve(self, query, tender_id=None, k=4, doc_id=None, **kwargs):
            if doc_id == 200:
                if "冷却" in query:
                    # 低分 retrieval_miss
                    return [
                        {
                            "content": "设备外壳采用静音万向脚轮，外观精美。",
                            "metadata": {"doc_id": 200, "chunk_index": 0, "page_start": 4},
                            "final_score": 0.06,
                        }
                    ]
                # 高置信命中且明确写明不提供
                return [
                    {
                        "content": "关于备品备件清单：本公司写明不提供（响应为空）。",
                        "metadata": {"doc_id": 200, "chunk_index": 1, "page_start": 8},
                        "final_score": 0.85,
                    }
                ]
            return [
                {
                    "content": "★冷却系统技术参数须采用闭环液冷散热。\n一般商务条款（付款及备品备件）：备品备件清单应随标书提交。",
                    "metadata": {"doc_id": 100, "chunk_index": 0, "page_start": 2},
                }
            ]

    agent = ComplianceAgent(rag_service=MissThenExplicitRAG())
    report = asyncio.run(
        agent.analyze_compliance(tender_id=1, bid_id=11, tender_doc_id=100, bid_doc_id=200)
    )

    assert report["overall_status"] == OVERALL_RISK
    assert report["review_count"] == 1
    assert report["risk_count"] == 1
    assert report["disqualification_items"] == []  # NEEDS_REVIEW 严禁进废标表，且非★ MISSING 不废标
    assert report["review_required_items"][0]["status"] == STATUS_NEEDS_REVIEW
    assert report["business_deviation_table"][0]["status"] == STATUS_MISSING

    # bid_content 0 命中应返回 alignment_state == "retrieval_miss"
    miss_res = asyncio.run(
        agent._retrieve_bid_alignment(
            query="闭环液冷散热系统",
            tender_id=1,
            bid_content="我公司成立十周年庆典宣传册介绍。\n办公地址位于高新区。",
        )
    )
    assert miss_res["alignment_state"] == "retrieval_miss"
    assert miss_res["top_score"] == 0.0


# ── 3. 双后端 RAGService.get_neighbors ──────────────────────────────────────


def test_rag_service_get_neighbors_dual_backends():
    """验证 Chroma 回退模式与 Qdrant 模式下的 get_neighbors 统一返回契约。"""
    # 1) Chroma / 回退模式（基于 bm25_text / bm25_meta）
    rs_chroma = object.__new__(RAGService)
    rs_chroma._lock = threading.RLock()
    rs_chroma.store_backend = "chroma"
    rs_chroma.qdrant_store = None
    rs_chroma.bm25_text = {
        1: ["第0段内容", "第1段内容", "第2段内容", "第3段内容", "其他文档内容"]
    }
    rs_chroma.bm25_meta = {
        1: [
            {"tender_id": 1, "doc_id": 50, "chunk_index": 0, "page_start": 1},
            {"tender_id": 1, "doc_id": 50, "chunk_index": 1, "page_start": 1},
            {"tender_id": 1, "doc_id": 50, "chunk_index": 2, "page_start": 2},
            {"tender_id": 1, "doc_id": 50, "chunk_index": 3, "page_start": 2},
            {"tender_id": 1, "doc_id": 99, "chunk_index": 0, "page_start": 1},
        ]
    }

    nb_chroma = rs_chroma.get_neighbors(tender_id=1, doc_id=50, chunk_id="50_1", window=1)
    assert [n["chunk_index"] for n in nb_chroma] == [0, 1, 2]
    assert [n["chunk_id"] for n in nb_chroma] == ["50_0", "50_1", "50_2"]
    assert nb_chroma[1]["content"] == "第1段内容"
    assert nb_chroma[2]["page"] == 2

    # 2) Qdrant 模式（调用 _qdrant_store.get_neighbors）
    class StubQdrantStore:
        def get_neighbors(self, tender_id: int, doc_id: int, wanted: List[int]) -> Dict[int, dict]:
            assert tender_id == 7 and doc_id == 88 and wanted == [1, 2, 3]
            return {
                1: {"doc_id": 88, "chunk_index": 1, "page_start": 5, "content": "Q块1"},
                2: {"doc_id": 88, "chunk_index": 2, "page_start": 5, "content": "Q块2"},
                3: {"doc_id": 88, "chunk_index": 3, "page_start": 6, "content": "Q块3"},
            }

    rs_qdrant = object.__new__(RAGService)
    rs_qdrant._lock = threading.RLock()
    rs_qdrant.store_backend = "qdrant"
    rs_qdrant._qdrant_store = StubQdrantStore()

    nb_qdrant = rs_qdrant.get_neighbors(tender_id=7, doc_id=88, chunk_id="88_2", window=1)
    assert [n["chunk_index"] for n in nb_qdrant] == [1, 2, 3]
    assert [n["chunk_id"] for n in nb_qdrant] == ["88_1", "88_2", "88_3"]
    assert nb_qdrant[1]["content"] == "Q块2"
    assert nb_qdrant[2]["content"] == "Q块3"


# ── 4. Agent 工具注入防越权、证据白名单防伪造、步数熔断与慢路径 agent_trace ──


def test_agent_tool_schema_isolation_and_context_override():
    """Tool JSON Schema 绝不暴露 tender_id/bid_doc_id；即便模型传入伪造 ID 也被剥离并强注入锁定。"""
    search_schema = next(t for t in TOOL_SCHEMAS if t["function"]["name"] == "search_bid_doc")
    props = search_schema["function"]["parameters"]["properties"]
    assert "tender_id" not in props
    assert "bid_doc_id" not in props

    captured = {}

    class SpyRAG:
        def retrieve(self, query, tender_id=None, doc_id=None, k=3):
            captured["tender_id"] = tender_id
            captured["doc_id"] = doc_id
            return [
                {
                    "content": "循环水冷温控架构",
                    "metadata": {"doc_id": doc_id, "chunk_index": 4, "page_start": 10},
                    "final_score": 0.9,
                }
            ]

    ctx = ToolContext(tender_id=42, bid_doc_id=888, rag_service=SpyRAG())
    res = asyncio.run(
        execute_tool_call(
            ctx,
            step=1,
            tool_name="search_bid_doc",
            raw_args={"query": "水冷", "tender_id": 9999, "bid_doc_id": 7777},
        )
    )
    assert captured == {"tender_id": 42, "doc_id": 888}
    assert "888_4" in ctx.seen_chunk_ids
    assert res["chunk_ids"] == ["888_4"]


def test_agent_citation_grounding_guard_blocks_fabricated_evidence():
    """Citation Grounding Guard：引用不在 seen_chunk_ids 的伪造 ID 或空证据时强制降级 NEEDS_REVIEW+LOW。"""
    ctx = ToolContext(tender_id=1, bid_doc_id=200, initial_chunk_ids=["200_0"])

    # 1) 伪造不存在的 chunk_id "999_99"
    res1 = asyncio.run(
        execute_tool_call(
            ctx,
            step=1,
            tool_name="finalize",
            raw_args={
                "status": "COMPLIANT",
                "evidence_chunk_ids": ["999_99"],
                "bid_response": "伪造合规",
                "reason": "编造依据",
                "confidence": "HIGH",
            },
        )
    )
    assert res1["status"] == STATUS_NEEDS_REVIEW
    assert res1["confidence"] == CONFIDENCE_LOW
    assert res1["evidence_ungrounded"] is True

    # 2) 空 evidence_chunk_ids 企图宣称 NEGATIVE_DEVIATION
    ctx2 = ToolContext(tender_id=1, bid_doc_id=200, initial_chunk_ids=["200_0"])
    res2 = asyncio.run(
        execute_tool_call(
            ctx2,
            step=1,
            tool_name="finalize",
            raw_args={
                "status": "NEGATIVE_DEVIATION",
                "evidence_chunk_ids": [],
                "bid_response": "无依据偏离",
                "reason": "未给引用",
                "confidence": "HIGH",
            },
        )
    )
    assert res2["status"] == STATUS_NEEDS_REVIEW
    assert res2["confidence"] == CONFIDENCE_LOW
    assert res2["evidence_ungrounded"] is True


def test_agent_max_steps_circuit_breaker():
    """步数耗尽（max_steps）未 finalize 时，必须安全降级 NEEDS_REVIEW + LOW。"""
    class StubRAG:
        def retrieve(self, query, tender_id=None, doc_id=None, k=3):
            return [{"content": "无关文本", "metadata": {"doc_id": 200, "chunk_index": 0}, "final_score": 0.1}]

    async def looping_caller(messages, tools):
        return {
            "usage": {"total_tokens": 100},
            "tool_calls": [
                {
                    "id": "c1",
                    "type": "function",
                    "function": {"name": "search_bid_doc", "arguments": json.dumps({"query": "散热"})},
                }
            ],
        }

    review_agent = ComplianceReviewAgent(rag_service=StubRAG(), max_steps=2, llm_caller=looping_caller)
    res = asyncio.run(
        review_agent.review_clause(
            tender_id=1,
            bid_doc_id=200,
            bid_content=None,
            requirement={"title": "冷却系统", "category": "技术参数", "requirement_desc": "★闭环液冷", "is_starred": True},
            initial_hits=[{"chunk_id": "200_0", "score": 0.1, "content": "无关文本"}],
        )
    )
    assert res["status"] == STATUS_NEEDS_REVIEW
    assert res["confidence"] == CONFIDENCE_LOW
    assert res["steps_taken"] == 2
    assert res["tool_calls_count"] == 2


def test_compliance_agent_slow_path_produces_agent_trace_and_stats(monkeypatch):
    """快慢双路径集成：确定性数值走 fast path，retrieval_miss 触发慢路径产出 agent_trace 与 agent_stats。"""
    monkeypatch.setattr(Config, "COMPLIANCE_RETRIEVAL_MIN_SCORE", 0.15)
    monkeypatch.setattr(Config, "COMPLIANCE_AGENT_ENABLED", True)

    class DualPathRAG:
        def retrieve(self, query, tender_id=None, doc_id=None, k=3, **kwargs):
            if doc_id == 200:
                if "水冷" in query or "温控" in query:
                    return [
                        {
                            "content": "设备采用全封闭循环水冷温控架构，完全满足散热要求。",
                            "metadata": {"doc_id": 200, "chunk_index": 2, "page_start": 16},
                            "final_score": 0.88,
                        }
                    ]
                if "冷却" in query:
                    return [
                        {
                            "content": "设备机身外壳涂装描述。",
                            "metadata": {"doc_id": 200, "chunk_index": 0, "page_start": 4},
                            "final_score": 0.08,
                        }
                    ]
                return [
                    {
                        "content": "高压发生器额定功率 120000W。",
                        "metadata": {"doc_id": 200, "chunk_index": 1, "page_start": 10},
                        "final_score": 0.92,
                    }
                ]
            return [
                {
                    "content": "★额定输出功率不小于 100kW。\n★冷却方式技术参数须采用闭环液冷散热。",
                    "metadata": {"doc_id": 100, "chunk_index": 0, "page_start": 3},
                }
            ]

    step_counter = {"n": 0}

    async def scripted_llm(messages, tools):
        step_counter["n"] += 1
        if step_counter["n"] == 1:
            return {
                "usage": {"total_tokens": 250},
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "search_bid_doc", "arguments": json.dumps({"query": "水冷 温控"})},
                    }
                ],
            }
        return {
            "usage": {"total_tokens": 200},
            "tool_calls": [
                {
                    "id": "call_2",
                    "type": "function",
                    "function": {
                        "name": "finalize",
                        "arguments": json.dumps(
                            {
                                "status": "COMPLIANT",
                                "evidence_chunk_ids": ["200_2"],
                                "bid_response": "采用全封闭循环水冷温控架构",
                                "reason": "二次检索命中有效同义方案，完全满足闭环液冷要求",
                                "confidence": "HIGH",
                            },
                            ensure_ascii=False,
                        ),
                    },
                }
            ],
        }

    agent = ComplianceAgent(rag_service=DualPathRAG(), llm_caller=scripted_llm)
    report = asyncio.run(
        agent.analyze_compliance(tender_id=1, bid_id=20, tender_doc_id=100, bid_doc_id=200)
    )

    assert report["overall_status"] == "PASS"
    assert report["pass_count"] == 2
    assert report["agent_stats"]["fast_path_count"] == 1
    assert report["agent_stats"]["agent_path_count"] == 1
    assert report["agent_stats"]["total_tool_calls"] == 2
    assert report["agent_stats"]["avg_steps"] == 2.0

    tech_rows = report["technical_deviation_table"]
    fast_row = next(r for r in tech_rows if r["review_mode"] == "fast")
    agent_row = next(r for r in tech_rows if r["review_mode"] == "agent")
    assert fast_row["agent_trace"] == []
    assert len(agent_row["agent_trace"]) == 2
    assert [t["tool"] for t in agent_row["agent_trace"]] == ["search_bid_doc", "finalize"]
    assert agent_row["evidence_chunk_ids"] == ["200_2"]
    assert agent_row["bid_page"] == 16
