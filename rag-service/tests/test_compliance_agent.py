# -*- coding: utf-8 -*-
"""Phase 3（场景 1：跨文档合规比对与偏离表生成 Agent）单元测试。

测试覆盖：
1. 确定性解析工具函数（parse_period_to_days, parse_warranty_to_months, parse_numeric_constraint）；
2. 确定性规则比对引擎：工期偏离、质保期偏离、资质响应、带★硬参数比对；
3. 双向页码溯源（tender_page vs bid_page）与原文证据锚定；
4. 总体合规状态推导（PASS, FAIL, RISK）及废标红线一票否决；
5. 空知识库优雅安全降级；
6. 文本型投标响应（bid_content）直接对齐；
7. FastAPI 端点鉴权与入参校验（401 / 422 / 200）。
"""

import asyncio
import os
import sys
from typing import Any, Dict, List

from fastapi.testclient import TestClient
import pytest

_RAG_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _RAG_DIR not in sys.path:
    sys.path.insert(0, _RAG_DIR)

os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"
os.environ.setdefault("DEEPSEEK_API_KEY", "sk-pytest-offline-dummy")
os.environ.setdefault("RAG_INTERNAL_TOKEN", "pytest-secure-internal-token-2026")

from app.core.config import Config  # noqa: E402
from app.services.compliance_agent import (  # noqa: E402
    ComplianceAgent,
    STATUS_COMPLIANT,
    STATUS_MISSING,
    STATUS_NEGATIVE_DEVIATION,
    STATUS_POSITIVE_DEVIATION,
    OVERALL_FAIL,
    OVERALL_PASS,
    OVERALL_RISK,
    evaluate_clause_by_rules,
    parse_numeric_constraint,
    parse_period_to_days,
    parse_warranty_to_months,
)


# ── 1. 规则解析工具测试 ────────────────────────────────────────────────────────


def test_parse_period_to_days():
    assert parse_period_to_days("60个日历天") == 60
    assert parse_period_to_days("合同签订后45天内") == 45
    assert parse_period_to_days("供货期：2个月") == 60
    assert parse_period_to_days("1年交付") == 365
    assert parse_period_to_days("") is None


def test_parse_warranty_to_months():
    assert parse_warranty_to_months("免费质保24个月") == 24
    assert parse_warranty_to_months("质保期不少于3年") == 36
    assert parse_warranty_to_months("保修期60天") == 2
    assert parse_warranty_to_months("") is None


def test_parse_numeric_constraint():
    op1, val1 = parse_numeric_constraint("额定输出功率 ≥ 100kW")
    assert op1 == ">=" and val1 == 100.0

    op2, val2 = parse_numeric_constraint("最高投标限价不超过 630.00 万元")
    assert op2 == "<=" and val2 == 630.0

    op3, val3 = parse_numeric_constraint("设备数量等于 2 台")
    assert op3 == "==" and val3 == 2.0


# ── 2. 条款规则比对引擎测试 ──────────────────────────────────────────────────


def test_evaluate_delivery_period_deviations():
    # 正偏离：投标 45 天 < 招标文件 60 天
    st_pos, resp_pos, desc_pos, _ = evaluate_clause_by_rules("商务条款", "交货期：60个日历天", "承诺交货期：45天")
    assert st_pos == STATUS_POSITIVE_DEVIATION
    assert "优于" in desc_pos or "正偏离" in desc_pos or "提前" in desc_pos

    # 合规：投标 60 天 == 招标文件 60 天
    st_comp, _, desc_comp, _ = evaluate_clause_by_rules("商务条款", "交货期：60个日历天", "承诺交货期：60天")
    assert st_comp == STATUS_COMPLIANT

    # 负偏离：投标 90 天 > 招标文件 60 天
    st_neg, _, desc_neg, _ = evaluate_clause_by_rules("商务条款", "交货期：60个日历天", "承诺交货期：90天")
    assert st_neg == STATUS_NEGATIVE_DEVIATION
    assert "负偏离" in desc_neg or "超出" in desc_neg


def test_evaluate_warranty_period_deviations():
    # 正偏离：投标 36 个月 > 招标文件 24 个月
    st_pos, _, _, _ = evaluate_clause_by_rules("商务条款", "免费质保期不少于24个月", "承诺提供36个月质保")
    assert st_pos == STATUS_POSITIVE_DEVIATION

    # 合规：投标 24 个月 == 招标文件 24 个月
    st_comp, _, _, _ = evaluate_clause_by_rules("商务条款", "免费质保期不少于24个月", "承诺提供24个月质保")
    assert st_comp == STATUS_COMPLIANT

    # 负偏离：投标 12 个月 < 招标文件 24 个月
    st_neg, _, _, _ = evaluate_clause_by_rules("商务条款", "免费质保期不少于24个月", "提供12个月免费质保")
    assert st_neg == STATUS_NEGATIVE_DEVIATION


def test_evaluate_qualification_requirements():
    # 合规：提供营业执照及医疗器械许可证
    st_comp, _, _, _ = evaluate_clause_by_rules("资质审查", "投标人须具备有效的医疗器械经营许可证", "已提供有效的医疗器械经营许可证（编号：粤食药监械123456号）")
    assert st_comp == STATUS_COMPLIANT

    # 负偏离：证书正在办理中或缺失
    st_neg, _, desc_neg, _ = evaluate_clause_by_rules("资质审查", "投标人须具备有效的医疗器械经营许可证", "医疗器械经营许可证正在办理中，尚未取得")
    assert st_neg == STATUS_NEGATIVE_DEVIATION

    # 缺漏未响应
    st_miss, _, _, _ = evaluate_clause_by_rules("资质审查", "投标人须具备辐射安全许可证", "")
    assert st_miss == STATUS_MISSING


def test_evaluate_starred_technical_parameters():
    # 带星号技术参数高出要求（正偏离）
    st_pos, _, _, _ = evaluate_clause_by_rules("技术参数", "★额定输出功率不小于 100kW", "高压发生器功率为 105kW", is_starred=True)
    assert st_pos == STATUS_POSITIVE_DEVIATION

    # 带星号技术参数完全符合（合规）
    st_comp, _, _, _ = evaluate_clause_by_rules("技术参数", "★额定输出功率不小于 100kW", "高压发生器额定功率 100kW", is_starred=True)
    assert st_comp == STATUS_COMPLIANT

    # 带星号技术参数低于要求（负偏离，废标点）
    st_neg, _, _, _ = evaluate_clause_by_rules("技术参数", "★额定输出功率不小于 100kW", "高压发生器功率为 80kW", is_starred=True)
    assert st_neg == STATUS_NEGATIVE_DEVIATION


# ── 3. ComplianceAgent 跨文档全流程与双向页码溯源测试 ────────────────────────────


class MockRAGService:
    """模拟 RAG 检索器：可区分 tender_doc_id 与 bid_doc_id 并返回带页码的 chunk。"""

    def __init__(self, tender_chunks: List[Dict], bid_chunks: List[Dict]):
        self.tender_chunks = tender_chunks
        self.bid_chunks = bid_chunks

    def retrieve(self, query: str, tender_id: int = None, k: int = 4, doc_id: int = None, **kwargs):
        # 若检索 bid_doc_id，则返回投标文件切片
        if doc_id == 200:
            return self.bid_chunks[:k]
        # 否则默认返回招标文件实质性切片
        return self.tender_chunks[:k]


def test_compliance_agent_full_flow_with_dual_page_grounding():
    tender_chunks = [
        {
            "content": "★第三条 投标报价超过最高投标限价630万元的作否决投标处理。\n交货期要求：合同签订后60个日历天内全部交付。\n★额定输出功率不小于 100kW。\n免费质保期：验收合格后24个月。",
            "source": "招标文件.pdf",
            "metadata": {"doc_id": 100, "page_start": 8, "tender_id": 1},
        }
    ]
    bid_chunks = [
        {
            "content": "我方承诺交货期为45个日历天，完全满足现场紧急投产需求。\n配置高压发生器输出功率达到105kW。\n自验收之日起提供36个月免费质保服务。\n投标报价为618万元整。",
            "source": "投标文件.pdf",
            "metadata": {"doc_id": 200, "page_start": 32, "tender_id": 1},
        }
    ]

    mock_rag = MockRAGService(tender_chunks, bid_chunks)
    agent = ComplianceAgent(rag_service=mock_rag)

    report = asyncio.run(
        agent.analyze_compliance(
            tender_id=1,
            bid_id=10,
            tender_doc_id=100,
            bid_doc_id=200,
        )
    )

    assert report["tender_id"] == 1
    assert report["bid_id"] == 10
    assert report["overall_status"] == OVERALL_PASS
    assert report["pass_count"] >= 3
    assert report["fail_count"] == 0
    assert "合规通过" in report["summary"] or "无偏离" in report["summary"]

    # 校验双向页码溯源
    all_items = report["disqualification_items"] + report["technical_deviation_table"] + report["business_deviation_table"]
    assert len(all_items) > 0
    for item in all_items:
        assert item["tender_page"] == 8
        assert item["bid_page"] == 32
        assert len(item["tender_quote"]) > 0
        assert len(item["bid_quote"]) > 0
        assert item["confidence"] in ("HIGH", "MEDIUM", "LOW")


def test_compliance_agent_disqualification_fail_trigger():
    """测试废标红线（最高限价被超出）触发整体判定为 FAIL。"""
    tender_chunks = [
        {
            "content": "★投标报价不得超过最高限价630万元，否则予以否决投标。\n交货期：60天。",
            "source": "招标文件.pdf",
            "metadata": {"doc_id": 100, "page_start": 5, "tender_id": 2},
        }
    ]
    bid_chunks = [
        {
            "content": "我方投标总报价为 650 万元整，因进口关税上涨有所调价。\n交货期为60天。",
            "source": "投标文件.pdf",
            "metadata": {"doc_id": 200, "page_start": 12, "tender_id": 2},
        }
    ]

    mock_rag = MockRAGService(tender_chunks, bid_chunks)
    agent = ComplianceAgent(rag_service=mock_rag)

    report = asyncio.run(
        agent.analyze_compliance(
            tender_id=2,
            bid_id=20,
            tender_doc_id=100,
            bid_doc_id=200,
        )
    )

    assert report["overall_status"] == OVERALL_FAIL
    assert report["fail_count"] >= 1
    assert "废标预警" in report["summary"] or "FAIL" in report["summary"]


def test_compliance_agent_empty_tender_fallback():
    """测试招标项目无入库文档时的优雅降级。"""
    mock_rag = MockRAGService([], [])
    agent = ComplianceAgent(rag_service=mock_rag)

    report = asyncio.run(
        agent.analyze_compliance(
            tender_id=999,
            bid_id=99,
        )
    )

    assert report["overall_status"] == OVERALL_RISK
    assert report["pass_count"] == 0
    assert "暂无已入库的招标文件" in report["summary"]


def test_compliance_agent_direct_bid_content():
    """测试直接传入 bid_content 文本形式而非 bid_doc_id。"""
    tender_chunks = [
        {
            "content": "交货期要求：60天内。\n免费质保期：24个月。",
            "source": "标书.pdf",
            "metadata": {"doc_id": 100, "page_start": 10, "tender_id": 3},
        }
    ]
    mock_rag = MockRAGService(tender_chunks, [])
    agent = ComplianceAgent(rag_service=mock_rag)

    bid_text = "我公司承诺：合同生效后40天内完成交付；提供整机免费质保24个月。"
    report = asyncio.run(
        agent.analyze_compliance(
            tender_id=3,
            bid_id=30,
            tender_doc_id=100,
            bid_content=bid_text,
        )
    )

    assert report["overall_status"] == OVERALL_PASS
    assert report["pass_count"] >= 2


# ── 4. FastAPI 端点鉴权与入参校验测试 ──────────────────────────────────────────


@pytest.fixture
def api_client(monkeypatch):
    test_token = "pytest-secure-internal-token-2026"
    monkeypatch.setattr(Config, "INTERNAL_TOKEN", test_token)
    monkeypatch.setattr(Config, "PRELOAD_ON_STARTUP", False)
    import app.main as main_mod

    monkeypatch.setattr(main_mod, "_rag_service", None)
    monkeypatch.setattr(main_mod, "_compliance_agent", None)
    with TestClient(main_mod.app) as client:
        yield client, test_token


def test_endpoint_unauthorized_without_token(api_client):
    client, _ = api_client
    resp = client.post("/api/compliance/analyze", json={"tender_id": 1, "bid_id": 1})
    assert resp.status_code == 401


def test_endpoint_missing_parameters_validation(api_client):
    client, token = api_client
    # 缺少 bid_id
    resp = client.post(
        "/api/compliance/analyze",
        headers={"X-Internal-Token": token},
        json={"tender_id": 1},
    )
    assert resp.status_code == 422  # Pydantic 校验失败


def test_endpoint_success_with_mocked_agent(api_client, monkeypatch):
    client, token = api_client
    import app.main as main_mod

    class StubComplianceAgent:
        async def analyze_compliance(self, tender_id, bid_id, **kwargs):
            return {
                "tender_id": tender_id,
                "bid_id": bid_id,
                "overall_status": OVERALL_PASS,
                "summary": "测试通过",
                "disqualification_items": [],
                "technical_deviation_table": [],
                "business_deviation_table": [],
                "pass_count": 5,
                "fail_count": 0,
                "risk_count": 0,
                "latency_ms": 10,
            }

    monkeypatch.setattr(main_mod, "_compliance_agent", StubComplianceAgent())

    resp = client.post(
        "/api/compliance/analyze",
        headers={"X-Internal-Token": token},
        json={"tender_id": 100, "bid_id": 200},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["tender_id"] == 100
    assert data["bid_id"] == 200
    assert data["overall_status"] == OVERALL_PASS
    assert data["pass_count"] == 5
