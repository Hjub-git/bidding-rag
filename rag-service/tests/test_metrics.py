# -*- coding: utf-8 -*-
"""Prometheus 监控与指标导出单元测试。

验证范围：
1. /metrics 端点公开且免内部鉴权（Prometheus 私网抓取无 X-Internal-Token 阻拦）；
2. 返回格式遵循 Prometheus 文本格式规范（包含 HELP 与 TYPE 元数据）；
3. 包含 HTTP 请求指标（http_requests_total、http_request_duration_seconds）；
4. 包含自定义业务监控指标（rag_retrieval_duration_seconds、rag_retrieval_total）。
"""

import os
import sys
import pytest
from fastapi.testclient import TestClient

_RAG_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _RAG_DIR not in sys.path:
    sys.path.insert(0, _RAG_DIR)

os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"
os.environ.setdefault("DEEPSEEK_API_KEY", "sk-pytest-offline-dummy")
os.environ.setdefault("RAG_INTERNAL_TOKEN", "pytest-secure-internal-token-2026")

from app.main import app
from app.core.metrics import (
    COMPLIANCE_AGENT_INVOCATIONS_TOTAL,
    COMPLIANCE_AGENT_STEPS,
    COMPLIANCE_AGENT_TOOL_CALLS_TOTAL,
    COMPLIANCE_CHECK_DURATION,
    RAG_CITATION_OUT_OF_BOUNDS_TOTAL,
    RAG_INGEST_TOTAL,
    RAG_REFUSAL_TOTAL,
    RAG_RETRIEVAL_DURATION,
    RAG_RETRIEVAL_TOTAL,
    RAG_TTFT_SECONDS,
)


@pytest.fixture
def client():
    return TestClient(app)


def test_metrics_endpoint_accessible_without_token(client):
    """Prometheus 内部抓取走私有网络，不携带 X-Internal-Token 也能正常抓取 200。"""
    response = client.get("/metrics")
    assert response.status_code == 200
    assert "text/plain" in response.headers.get("content-type", "")
    content = response.text
    assert "# HELP" in content
    assert "# TYPE" in content


def test_metrics_http_requests_recorded(client):
    """请求 API 路由后，Prometheus 指标中记录请求计数与耗时直方图。"""
    # 请求健康探针
    r_health = client.get("/api/health")
    assert r_health.status_code == 200

    metrics_res = client.get("/metrics")
    assert metrics_res.status_code == 200
    text = metrics_res.text

    assert "http_requests_total" in text
    assert "http_request_duration" in text


def test_custom_retrieval_metrics(client):
    """验证 RAG 检索与全部新增业务监控指标已正确导出。"""
    RAG_RETRIEVAL_DURATION.labels(status="success").observe(0.125)
    RAG_RETRIEVAL_TOTAL.labels(status="success").inc()
    RAG_TTFT_SECONDS.observe(0.42)
    RAG_REFUSAL_TOTAL.labels(reason="zero_hits").inc()
    RAG_CITATION_OUT_OF_BOUNDS_TOTAL.inc()
    RAG_INGEST_TOTAL.labels(status="success", file_type="pdf").inc()
    COMPLIANCE_CHECK_DURATION.labels(status="pass").observe(0.31)
    COMPLIANCE_AGENT_INVOCATIONS_TOTAL.labels(outcome="compliant").inc()
    COMPLIANCE_AGENT_TOOL_CALLS_TOTAL.labels(tool="search_bid_doc").inc()
    COMPLIANCE_AGENT_STEPS.observe(2)

    response = client.get("/metrics")
    assert response.status_code == 200
    text = response.text

    assert "rag_retrieval_duration_seconds" in text
    assert 'rag_retrieval_total{status="success"}' in text
    assert "rag_ttft_seconds" in text
    assert 'rag_refusal_total{reason="zero_hits"}' in text
    assert "rag_citation_out_of_bounds_total" in text
    assert 'rag_ingest_total{file_type="pdf",status="success"}' in text
    assert "compliance_check_duration_seconds" in text
    assert "compliance_agent_invocations_total" in text
    assert "compliance_agent_tool_calls_total" in text
    assert "compliance_agent_steps" in text
