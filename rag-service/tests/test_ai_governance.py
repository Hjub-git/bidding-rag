# -*- coding: utf-8 -*-
"""AI Governance 单元测试与集成验收：

覆盖范围：
1. LLMCircuitBreaker 滑动窗口状态机（CLOSED -> OPEN -> HALF_OPEN -> CLOSED/OPEN、冷却拒绝、单探针并发控制、Prometheus 打点）
2. 熔断 OPEN 时 ComplianceAgent 与 ComplianceReviewAgent 自动跳过远程请求并安全降级
3. QACache（键规范、LRU/TTL、Redis 不可用降级）与 QAService + RAGService doc_version 一致性缓存（命中不调 LLM、process_document/delete_document 变更版本自动失效）
4. GET /api/governance/metrics 鉴权与响应结构校验 + /metrics Prometheus 治理指标导出
"""

import asyncio
import json
import os
import sys
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

_RAG_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _RAG_DIR not in sys.path:
    sys.path.insert(0, _RAG_DIR)

os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"
os.environ.setdefault("DEEPSEEK_API_KEY", "sk-pytest-offline-dummy")
os.environ.setdefault("RAG_INTERNAL_TOKEN", "pytest-secure-internal-token-2026")

from app.agents.compliance_review_agent import ComplianceReviewAgent  # noqa: E402
from app.core.circuit_breaker import LLMCircuitBreaker, deepseek_circuit_breaker  # noqa: E402
from app.core.config import Config  # noqa: E402
from app.core.metrics import (  # noqa: E402
    LLM_CIRCUIT_BREAKER_FALLBACKS_TOTAL,
    LLM_CIRCUIT_BREAKER_STATE,
    RAG_QA_CACHE_HITS_TOTAL,
    RAG_QA_CACHE_MISSES_TOTAL,
    RAG_QA_CACHE_TOKENS_SAVED_TOTAL,
)
from app.services.compliance_agent import (  # noqa: E402
    CONFIDENCE_LOW,
    ComplianceAgent,
    STATUS_NEEDS_REVIEW,
    STATUS_POSITIVE_DEVIATION,
)
from app.services.qa_cache import QACache, qa_cache  # noqa: E402
from app.services.qa_service import QAService  # noqa: E402
from app.services.rag_service import RAGService  # noqa: E402


class _FakeClock:
    def __init__(self, start: float = 100.0):
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture(autouse=True)
def _reset_governance_singletons():
    deepseek_circuit_breaker.reset()
    qa_cache.clear()
    yield
    deepseek_circuit_breaker.reset()
    qa_cache.clear()


# ── 1. LLMCircuitBreaker 状态机测试 ──────────────────────────────────────────


def test_circuit_breaker_state_machine_full_lifecycle():
    """验证 CLOSED -> OPEN -> HALF_OPEN -> CLOSED 状态流转、冷却未到拒绝及单次试探保护。"""
    clock = _FakeClock(1000.0)
    cb = LLMCircuitBreaker(
        window_size=10,
        failure_threshold=3,
        failure_rate_threshold=0.5,
        cooldown_seconds=30.0,
        time_fn=clock,
    )

    assert cb.state == LLMCircuitBreaker.CLOSED
    assert LLM_CIRCUIT_BREAKER_STATE._value.get() == 0
    assert cb.allow_request() is True

    # 2 次失败未达 failure_threshold=3，保持 CLOSED
    cb.record_failure()
    cb.record_failure()
    assert cb.state == LLMCircuitBreaker.CLOSED
    assert cb.allow_request() is True

    # 第 3 次失败（3/3 = 1.0 >= 0.5 且 >= 3）触发跳闸进入 OPEN
    cb.record_failure()
    stats = cb.get_stats()
    assert stats["state"] == "OPEN"
    assert stats["trip_count"] == 1
    assert stats["total_calls"] == 3
    assert stats["window_failure_rate"] == 1.0
    assert LLM_CIRCUIT_BREAKER_STATE._value.get() == 2

    # 冷却时间未到（+10s < 30s）：拒绝请求并可打点 fallback
    clock.advance(10.0)
    assert cb.allow_request() is False
    before_fb = LLM_CIRCUIT_BREAKER_FALLBACKS_TOTAL._value.get()
    cb.record_fallback()
    assert cb.get_stats()["fallback_count"] == 1
    assert LLM_CIRCUIT_BREAKER_FALLBACKS_TOTAL._value.get() == before_fb + 1

    # 冷却期满（再 +20s，总计 +30s）：进入 HALF_OPEN，仅放行 1 次试探请求
    clock.advance(20.0)
    assert cb.allow_request() is True
    assert cb.state == LLMCircuitBreaker.HALF_OPEN
    assert LLM_CIRCUIT_BREAKER_STATE._value.get() == 1
    # 试探请求尚未返回前，并发第二个请求应被拦截
    assert cb.allow_request() is False

    # 若试探失败：重回 OPEN 并重新计算冷却期
    cb.record_failure()
    assert cb.state == LLMCircuitBreaker.OPEN
    assert cb.get_stats()["trip_count"] == 2
    assert cb.allow_request() is False

    # 再次冷却期满进入 HALF_OPEN，试探成功 -> 恢复 CLOSED
    clock.advance(30.0)
    assert cb.allow_request() is True
    assert cb.state == LLMCircuitBreaker.HALF_OPEN
    cb.record_success()
    assert cb.state == LLMCircuitBreaker.CLOSED
    assert LLM_CIRCUIT_BREAKER_STATE._value.get() == 0
    assert cb.get_stats()["window_failure_rate"] == 0.0
    assert cb.allow_request() is True


def test_circuit_breaker_requires_both_count_and_rate_thresholds():
    """10 次调用中仅 3 次失败（失败率 0.3 < 0.5）不应跳闸；高失败率时才跳闸。"""
    cb = LLMCircuitBreaker(window_size=10, failure_threshold=3, failure_rate_threshold=0.5)
    for _ in range(7):
        cb.record_success()
    for _ in range(3):
        cb.record_failure()
    assert cb.state == LLMCircuitBreaker.CLOSED
    assert cb.get_stats()["window_failure_rate"] == 0.3


# ── 2. 熔断降级接入 ComplianceAgent 与 ComplianceReviewAgent ─────────────────


def test_compliance_agent_and_review_agent_bypass_remote_when_circuit_open(monkeypatch):
    """熔断 OPEN 时，ComplianceAgent 与 ComplianceReviewAgent 均跳过远程调用并安全降级。"""
    monkeypatch.setattr(Config, "DEEPSEEK_API_KEY", "sk-live-test-key-for-circuit-breaker")
    monkeypatch.setattr(Config, "COMPLIANCE_AGENT_ENABLED", True)
    monkeypatch.setattr(Config, "COMPLIANCE_RETRIEVAL_MIN_SCORE", 0.15)

    # 禁止任何真实 httpx 请求发出
    def _forbid_http(*args, **kwargs):
        raise AssertionError("熔断器 OPEN 时禁止发起任何远程 DeepSeek HTTP 请求")

    monkeypatch.setattr(httpx.AsyncClient, "post", _forbid_http)

    # 手动打满 3 次失败使全局 deepseek_circuit_breaker 进入 OPEN
    for _ in range(3):
        deepseek_circuit_breaker.record_failure()
    assert deepseek_circuit_breaker.state == "OPEN"

    class GovernanceStubRAG:
        def retrieve(self, query, tender_id=None, k=4, doc_id=None, **kwargs):
            if doc_id == 200:
                return [
                    {
                        "content": (
                            "高压发生器额定输出功率 120000W。\n"
                            "我方承诺按后续工程实际情况另行协商确定具体实施方案。"
                        ),
                        "metadata": {"doc_id": 200, "chunk_index": 1, "page_start": 12},
                        "final_score": 0.90,
                    }
                ]
            return [
                {
                    "content": (
                        "★额定输出功率不小于 100kW。\n"
                        "设备运行稳定性：必须满足连续无故障稳定运行要求。"
                    ),
                    "metadata": {"doc_id": 100, "chunk_index": 0, "page_start": 3},
                }
            ]

    agent = ComplianceAgent(rag_service=GovernanceStubRAG())
    report = asyncio.run(
        agent.analyze_compliance(tender_id=1, bid_id=9, tender_doc_id=100, bid_doc_id=200)
    )

    assert report["agent_stats"]["circuit_breaker_state"] == "OPEN"
    assert report["agent_stats"]["circuit_fallbacks"] >= 1

    rows = report["technical_deviation_table"] + report["business_deviation_table"]
    power_row = next(r for r in rows if "功率" in r["tender_requirement"])
    vague_row = next(r for r in rows if "稳定性" in r["tender_requirement"])

    # 确定性单位换算规则快路径正常工作（120000W > 100kW -> POSITIVE_DEVIATION）
    assert power_row["status"] == STATUS_POSITIVE_DEVIATION
    # 拿不准的条款标 NEEDS_REVIEW + LOW 并附明确熔断降级原因
    assert vague_row["status"] == STATUS_NEEDS_REVIEW
    assert vague_row["confidence"] == CONFIDENCE_LOW
    assert "LLM 服务熔断降级，已回退规则快路径并转人工复核" in vague_row["deviation_desc"]

    # 直接调用 ComplianceReviewAgent（无注入 llm_caller）同样跳过远程调用并安全降级
    before_fb = LLM_CIRCUIT_BREAKER_FALLBACKS_TOTAL._value.get()
    review_agent = ComplianceReviewAgent(rag_service=GovernanceStubRAG())
    slow_res = asyncio.run(
        review_agent.review_clause(
            tender_id=1,
            bid_doc_id=200,
            bid_content=None,
            requirement={"title": "稳定性", "category": "技术参数", "requirement_desc": "连续稳定运行", "is_starred": False},
            initial_hits=[{"chunk_id": "200_1", "score": 0.1, "content": "含糊说明"}],
        )
    )
    assert slow_res["status"] == STATUS_NEEDS_REVIEW
    assert slow_res["confidence"] == CONFIDENCE_LOW
    assert slow_res["degraded_by_circuit_breaker"] is True
    assert LLM_CIRCUIT_BREAKER_FALLBACKS_TOTAL._value.get() == before_fb + 1


def test_compliance_review_agent_custom_llm_caller_not_blocked_by_open_breaker():
    """离线测试注入自定义 llm_caller 时，不受全局熔断器状态干扰。"""
    for _ in range(3):
        deepseek_circuit_breaker.record_failure()
    assert deepseek_circuit_breaker.state == "OPEN"

    async def custom_caller(messages, tools):
        return {
            "usage": {"total_tokens": 50},
            "tool_calls": [
                {
                    "id": "c1",
                    "type": "function",
                    "function": {
                        "name": "finalize",
                        "arguments": json.dumps(
                            {
                                "status": "COMPLIANT",
                                "evidence_chunk_ids": ["200_0"],
                                "bid_response": "已明确满足",
                                "reason": "自定义离线调用",
                                "confidence": "HIGH",
                            },
                            ensure_ascii=False,
                        ),
                    },
                }
            ],
        }

    review_agent = ComplianceReviewAgent(rag_service=None, llm_caller=custom_caller)
    res = asyncio.run(
        review_agent.review_clause(
            tender_id=1,
            bid_doc_id=200,
            bid_content=None,
            requirement={"title": "条款", "category": "商务条款", "requirement_desc": "满足要求"},
            initial_hits=[{"chunk_id": "200_0", "score": 0.8, "content": "完全满足"}],
        )
    )
    assert res["status"] == "COMPLIANT"
    assert res["degraded_by_circuit_breaker"] is False


# ── 3. doc_version 一致性问答缓存测试 ─────────────────────────────────────────


def test_qa_cache_lru_ttl_and_redis_fallback():
    """验证 QACache 键规范、LRU 淘汰、TTL 过期以及 Redis 异常自动降级本地存储。"""
    clock = _FakeClock(500.0)
    cache = QACache(
        max_size=2,
        ttl=60.0,
        redis_url="redis://127.0.0.1:6399/0",  # 无 Redis 服务，应无缝降级 memory
        time_fn=clock,
    )
    assert cache.get_stats()["backend"] == "memory"

    k1 = cache.make_cache_key(10, "v1-abc", "  投标保证金 是多少？ ")
    k2 = cache.make_cache_key(10, "v1-abc", "投标保证金 是多少？")
    assert k1 == k2
    assert k1.startswith("qa:v1:10:v1-abc:")

    cache.set(10, "v1", "Q1", {"answer": "A1", "sources": [], "prompt_tokens": 300, "completion_tokens": 100})
    cache.set(10, "v1", "Q2", {"answer": "A2", "sources": [], "prompt_tokens": 400, "completion_tokens": 100})
    assert cache.get(10, "v1", "Q1")["answer"] == "A1"  # Q1 变最新，Q2 变最老

    # 插入 Q3 触发 max_size=2 LRU 淘汰最老的 Q2
    cache.set(10, "v1", "Q3", {"answer": "A3", "sources": [], "prompt_tokens": 200, "completion_tokens": 50})
    assert cache.get(10, "v1", "Q2") is None
    assert cache.get(10, "v1", "Q3")["answer"] == "A3"

    # TTL 到期自动失效
    clock.advance(61.0)
    assert cache.get(10, "v1", "Q1") is None

    stats = cache.get_stats()
    assert stats["hits"] == 2
    assert stats["misses"] == 2
    assert stats["hit_rate"] == 0.5
    assert stats["estimated_tokens_saved"] == 650
    assert stats["estimated_cost_saved_rmb"] > 0


def test_qa_service_doc_version_cache_hit_and_invalidation_on_doc_change(tmp_path, monkeypatch):
    """同 doc_version 二轮问直接命中（不调 LLM/检索）；process_document / delete_document 变更版本后立即失效。"""
    monkeypatch.setattr(Config, "VECTOR_STORE", "chroma")
    monkeypatch.setattr(Config, "VECTOR_DB_PATH", str(tmp_path / "vec_db"))
    monkeypatch.setattr(Config, "RERANK_ENABLED", False)
    monkeypatch.setattr(Config, "RERANK_REFUSAL_THRESHOLD", 0.0)

    # 构造轻量真实 RAGService（保留完整 process_document / delete_document / get_project_doc_version，mock 向量库与嵌入）
    rs = object.__new__(RAGService)
    import threading
    from collections import OrderedDict

    rs._lock = threading.RLock()
    rs.store_backend = "chroma"
    rs.qdrant_store = None
    rs.reranker = None
    rs._retrieve_cache = OrderedDict()
    rs._project_doc_versions = {}
    rs._project_doc_version_seq = {}
    rs._map_file = str(tmp_path / "vec_db" / "doc_chunk_map.json")
    rs.doc_chunk_map = {}
    rs.bm25_index = None
    rs._bm25_texts = []
    rs._bm25_metadatas = []
    rs.bm25 = {}
    rs.bm25_text = {}
    rs.bm25_meta = {}
    rs._chunk_lookup = {}

    class DummyEmbeddings:
        def embed_documents(self, texts):
            return [[0.1, 0.2, 0.3, 0.4] for _ in texts]

    class DummyVectorDB:
        def __init__(self):
            self.docs = {}

        def add_texts(self, texts, metadatas=None):
            ids = []
            for idx, (t, m) in enumerate(zip(texts, metadatas or [{} for _ in texts])):
                cid = f"cid_{len(self.docs)}_{idx}"
                self.docs[cid] = (t, m)
                ids.append(cid)
            return ids

        def delete(self, ids=None):
            for cid in ids or []:
                self.docs.pop(cid, None)

        def get(self, include=None):
            return {
                "ids": list(self.docs.keys()),
                "documents": [v[0] for v in self.docs.values()],
                "metadatas": [v[1] for v in self.docs.values()],
            }

        def similarity_search_with_score(self, query, k=10, filter=None):
            return []

    class DummySplitter:
        def split_text(self, text):
            return [text]

    rs.embeddings = DummyEmbeddings()
    rs.vector_db = DummyVectorDB()
    rs.text_splitter = DummySplitter()
    rs._flush_vector_db = lambda: None

    # 跟踪 retrieve / LLM 调用次数
    call_counts = {"retrieve": 0, "classify": 0, "stream": 0}

    def fake_retrieve(query, tender_id=None, k=10, boost_keywords=None, **kwargs):
        call_counts["retrieve"] += 1
        return [
            {
                "content": "第三章 投标保证金为人民币二十万元整。",
                "source": "tender_v1.txt",
                "vector_sim": 0.91,
                "metadata": {
                    "doc_id": 10,
                    "page_start": 3,
                    "section_no": "第三章",
                    "type": "text",
                    "bbox": "[0.1, 0.2, 0.8, 0.3]",
                },
            }
        ]

    rs.retrieve = fake_retrieve

    class FakeUploadedFile:
        def __init__(self, name: str, data: bytes):
            self.name = name
            self._data = data

        def getvalue(self) -> bytes:
            return self._data

    v_init = rs.get_project_doc_version(1)
    assert v_init == "v0"

    # 首次入库文档 -> doc_version 自动变更
    res1 = rs.process_document(
        FakeUploadedFile("tender.txt", "第三章 投标保证金为人民币二十万元整。".encode("utf-8")),
        doc_id=10,
        tender_id=1,
        replace_existing=True,
    )
    v1 = rs.get_project_doc_version(1)
    assert v1 != v_init
    assert res1["project_doc_version"] == v1

    qa = object.__new__(QAService)
    qa.rag_service = rs
    qa.langfuse = None
    qa.qa_cache = qa_cache
    qa._ensure_classify_loop = lambda: None

    class SpyClassifyLLM:
        async def ainvoke(self, prompt):
            call_counts["classify"] += 1
            return SimpleNamespace(
                content='{"intent": "search", "query": "投标保证金是多少"}',
                usage_metadata={"input_tokens": 80, "output_tokens": 20},
            )

    class SpyStreamLLM:
        async def astream(self, messages):
            call_counts["stream"] += 1
            yield SimpleNamespace(
                content="根据招标文件[S1]，投标保证金为人民币二十万元整。",
                usage_metadata={"input_tokens": 300, "output_tokens": 45},
            )

    qa.llm_classify = SpyClassifyLLM()
    qa.llm_stream = SpyStreamLLM()

    async def _ask(q, history=None):
        events = []
        async for ev in qa.execute_stream_async(q, chat_history=history, tender_id=1):
            events.append(ev)
        return events

    hits_before = RAG_QA_CACHE_HITS_TOTAL._value.get()
    misses_before = RAG_QA_CACHE_MISSES_TOTAL._value.get()
    saved_before = RAG_QA_CACHE_TOKENS_SAVED_TOTAL._value.get()

    # 1) 第一轮：缓存未命中，调用检索与 LLM，随后写入缓存
    ev1 = asyncio.run(_ask("投标保证金是多少？"))
    done1 = next(e for e in ev1 if e["type"] == "done")
    assert done1["cache_hit"] is False
    assert done1["doc_version"] == v1
    assert call_counts == {"retrieve": 1, "classify": 1, "stream": 1}
    assert RAG_QA_CACHE_MISSES_TOTAL._value.get() == misses_before + 1

    # 2) 第二轮（相同问句，含大小写/空白差异）：直接命中缓存，零检索与零 LLM 调用
    ev2 = asyncio.run(_ask("  投标保证金是多少？  "))
    done2 = next(e for e in ev2 if e["type"] == "done")
    sources2 = next(e for e in ev2 if e["type"] == "sources")
    answer2 = "".join(e["text"] for e in ev2 if e["type"] == "token")
    assert done2["cache_hit"] is True
    assert done2["doc_version"] == v1
    assert sources2["items"][0]["bbox"] == [0.1, 0.2, 0.8, 0.3]
    assert "二十万元" in answer2
    assert call_counts == {"retrieve": 1, "classify": 1, "stream": 1}
    assert RAG_QA_CACHE_HITS_TOTAL._value.get() == hits_before + 1
    assert RAG_QA_CACHE_TOKENS_SAVED_TOTAL._value.get() > saved_before

    # 3) 多轮带 history 对话不走单轮缓存
    ev_hist = asyncio.run(_ask("投标保证金是多少？", history=[{"role": "user", "content": "上文"}]))
    assert call_counts["retrieve"] == 2
    assert next(e for e in ev_hist if e["type"] == "done")["cache_hit"] is False

    # 4) 文档版本替换（process_document）：doc_version 变更，旧缓存自动失效穿透
    rs.process_document(
        FakeUploadedFile("tender_v2.txt", "第三章 投标保证金调整为人民币三十万元整。".encode("utf-8")),
        doc_id=10,
        tender_id=1,
        replace_existing=True,
    )
    v2 = rs.get_project_doc_version(1)
    assert v2 != v1

    ev3 = asyncio.run(_ask("投标保证金是多少？"))
    done3 = next(e for e in ev3 if e["type"] == "done")
    assert done3["cache_hit"] is False
    assert done3["doc_version"] == v2
    assert call_counts["retrieve"] == 3

    # 5) 文档删除（delete_document）：doc_version 再次变更，旧缓存立即失效
    rs.delete_document("10")
    v3 = rs.get_project_doc_version(1)
    assert v3 != v2

    ev4 = asyncio.run(_ask("投标保证金是多少？"))
    done4 = next(e for e in ev4 if e["type"] == "done")
    assert done4["cache_hit"] is False
    assert done4["doc_version"] == v3
    assert call_counts["retrieve"] == 4


# ── 4. /api/governance/metrics 鉴权与 Prometheus 导出测试 ─────────────────────


def test_governance_metrics_endpoint_auth_and_payload(monkeypatch):
    """验证 /api/governance/metrics 受 X-Internal-Token 保护且返回熔断器与问答缓存统计。"""
    test_token = "pytest-secure-internal-token-2026"
    monkeypatch.setattr(Config, "INTERNAL_TOKEN", test_token)
    monkeypatch.setattr(Config, "PRELOAD_ON_STARTUP", False)

    import app.main as main_mod

    deepseek_circuit_breaker.record_failure()
    qa_cache.set(1, "v1", "保证金", {"answer": "十万", "sources": [], "prompt_tokens": 120, "completion_tokens": 30})
    _ = qa_cache.get(1, "v1", "保证金")

    with TestClient(main_mod.app) as client:
        # 无 Token -> 401
        r_unauth = client.get("/api/governance/metrics")
        assert r_unauth.status_code == 401

        # 错误 Token -> 401
        r_bad = client.get("/api/governance/metrics", headers={"X-Internal-Token": "wrong-token"})
        assert r_bad.status_code == 401

        # 正确 Token -> 200 且结构完整
        r_ok = client.get("/api/governance/metrics", headers={"X-Internal-Token": test_token})
        assert r_ok.status_code == 200
        data = r_ok.json()
        assert "circuit_breaker" in data
        assert "qa_cache" in data
        assert data["circuit_breaker"]["state"] == "CLOSED"
        assert data["circuit_breaker"]["total_calls"] == 1
        assert "window_failure_rate" in data["circuit_breaker"]
        assert "trip_count" in data["circuit_breaker"]
        assert "fallback_count" in data["circuit_breaker"]

        assert data["qa_cache"]["backend"] in ("memory", "redis")
        assert data["qa_cache"]["hits"] == 1
        assert data["qa_cache"]["estimated_tokens_saved"] == 150
        assert "estimated_cost_saved_rmb" in data["qa_cache"]
        assert data["qa_cache"]["size"] >= 1

        # /metrics 导出全部新增治理指标
        r_prom = client.get("/metrics")
        assert r_prom.status_code == 200
        prom_text = r_prom.text
        assert "llm_circuit_breaker_state" in prom_text
        assert "llm_circuit_breaker_fallbacks_total" in prom_text
        assert "rag_qa_cache_hits_total" in prom_text
        assert "rag_qa_cache_misses_total" in prom_text
        assert "rag_qa_cache_tokens_saved_total" in prom_text
