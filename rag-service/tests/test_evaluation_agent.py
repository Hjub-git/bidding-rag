# -*- coding: utf-8 -*-
"""Phase 4: 专家评标打分与综合评审报告生成单元测试."""

import io
import os
import sys
import pytest
from docx import Document
from fastapi.testclient import TestClient

_RAG_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _RAG_DIR not in sys.path:
    sys.path.insert(0, _RAG_DIR)

os.environ.setdefault("RAG_INTERNAL_TOKEN", "pytest-secure-internal-token-2026")

from app.core.config import Config
from app.main import app
from app.services.evaluation_agent import (
    EvaluationAgent,
    STATUS_FAIL,
    STATUS_PASS,
)


@pytest.fixture
def agent():
    return EvaluationAgent()


@pytest.fixture
def client():
    return TestClient(app)


def test_calculate_scores_normal(agent):
    bids_data = [
        {
            "bid_id": 101,
            "bidder_name": "上海电气成套设备有限公司",
            "bid_price": 5000000.0,
            "delivery_period": "60日历天",
            "warranty_period": "36个月",
        },
        {
            "bid_id": 102,
            "bidder_name": "江苏重工机械装备有限公司",
            "bid_price": 4800000.0,  # 最低报价 -> 基准价
            "delivery_period": "45日历天",
            "warranty_period": "24个月",
        },
        {
            "bid_id": 103,
            "bidder_name": "浙江智能工业技术制造厂",
            "bid_price": 5200000.0,
            "delivery_period": "55日历天",
            "warranty_period": "24个月",
        },
    ]

    compliance_reports = {
        101: {
            "overall_status": STATUS_PASS,
            "technical_deviation_table": [
                {"item": "电机功率储备系数", "status": "POSITIVE_DEVIATION", "reward": 1.5},
            ],
            "business_deviation_table": [],
        },
        102: {
            "overall_status": STATUS_PASS,
            "technical_deviation_table": [
                {"item": "备品备件供应年限", "status": "NEGATIVE_DEVIATION", "deduction": 2.0},
            ],
            "business_deviation_table": [],
        },
        103: {
            "overall_status": STATUS_PASS,
            "technical_deviation_table": [
                {"item": "控制箱防护等级", "status": "NEGATIVE_DEVIATION", "deduction": 3.0},
                {"item": "出厂试验报告完整度", "status": "MISSING", "deduction": 4.0},
            ],
            "business_deviation_table": [],
        },
    }

    scoring_rules = {
        "technical_max_score": 50.0,
        "business_max_score": 40.0,
        "other_max_score": 10.0,
    }

    tender_info = {
        "project_name": "自动化立体仓储堆垛机组采购",
        "project_number": "ZB-2026-088",
    }

    result = agent.calculate_scores(
        tender_id=88,
        bids_data=bids_data,
        compliance_reports=compliance_reports,
        scoring_rules=scoring_rules,
        tender_info=tender_info,
    )

    assert result["tender_id"] == 88
    assert result["base_price"] == 4800000.0
    assert result["valid_bid_count"] == 3
    assert result["disqualified_count"] == 0
    assert len(result["ranking_list"]) == 3

    # 验证投标人 102 (基准价) 的商务分得满分 40.0
    s_102 = next(s for s in result["scoring_summary"] if s["bid_id"] == 102)
    assert s_102["business_score"] == 40.0
    # 50 - 2.0 = 48.0
    assert s_102["technical_score"] == 48.0
    # 48.0 + 40.0 + 10.0 = 98.0
    assert s_102["total_score"] == 98.0

    # 验证投标人 101 的技术分奖励上限为 50.0，商务分为 38.4，总分 98.4
    s_101 = next(s for s in result["scoring_summary"] if s["bid_id"] == 101)
    assert s_101["technical_score"] == 50.0  # 50 + 1.5 封顶 50.0
    expected_biz_101 = round((4800000.0 / 5000000.0) * 40.0, 2)
    assert s_101["business_score"] == expected_biz_101
    assert s_101["total_score"] == 98.4

    # 综合得分 101(98.4) > 102(98.0) > 103(89.92)
    assert result["ranking_list"][0]["bid_id"] == 101
    assert result["ranking_list"][0]["rank"] == 1
    assert result["ranking_list"][1]["bid_id"] == 102
    assert result["ranking_list"][1]["rank"] == 2
    assert result["ranking_list"][2]["bid_id"] == 103
    assert result["ranking_list"][2]["rank"] == 3


def test_calculate_scores_with_disqualification(agent):
    bids_data = [
        {
            "bid_id": 201,
            "bidder_name": "合格投标人A",
            "bid_price": 3000000.0,
        },
        {
            "bid_id": 202,
            "bidder_name": "废标单位B（价格极低但实质性缺漏）",
            "bid_price": 1000000.0,  # 尽管价格最低，但因废标不能成为基准价
        },
        {
            "bid_id": 203,
            "bidder_name": "合格投标人C",
            "bid_price": 3200000.0,
        },
    ]

    compliance_reports = [
        {
            "bid_id": 201,
            "overall_status": STATUS_PASS,
        },
        {
            "bid_id": 202,
            "overall_status": STATUS_FAIL,
            "summary": "未提供特种设备生产许可证，触发否决投标红线",
            "disqualification_items": [
                {"item": "资质审查", "reason": "未提交生产许可证", "clause": "招标公告第3条"}
            ],
        },
        {
            "bid_id": 203,
            "overall_status": STATUS_PASS,
        },
    ]

    result = agent.calculate_scores(
        tender_id=99,
        bids_data=bids_data,
        compliance_reports=compliance_reports,
    )

    assert result["valid_bid_count"] == 2
    assert result["disqualified_count"] == 1
    # 基准价必须由有效标 201 决定，绝不能被废标 202 污染
    assert result["base_price"] == 3000000.0

    # 废标单位进入废标汇总
    disq = result["disqualification_summary"]
    assert len(disq) == 1
    assert disq[0]["bid_id"] == 202
    assert "特种设备" in disq[0]["reason"] or "生产许可" in disq[0]["reason"]

    # 推荐名单仅含 2 家有效投标单位
    assert len(result["ranking_list"]) == 2
    assert all(r["bid_id"] != 202 for r in result["ranking_list"])


def test_calculate_scores_empty_and_all_disqualified(agent):
    # 空数据
    res_empty = agent.calculate_scores(tender_id=1, bids_data=[])
    assert res_empty["valid_bid_count"] == 0
    assert res_empty["ranking_list"] == []
    assert res_empty["base_price"] == 0.0

    # 全废标
    bids = [{"bid_id": 1, "bidder_name": "X", "bid_price": 0.0}]
    res_disq = agent.calculate_scores(tender_id=2, bids_data=bids)
    assert res_disq["valid_bid_count"] == 0
    assert res_disq["disqualified_count"] == 1
    assert res_disq["ranking_list"] == []


def test_generate_evaluation_docx(agent):
    bids_data = [
        {"bid_id": 1, "bidder_name": "制造厂甲", "bid_price": 2000000.0, "delivery_period": "30天"},
        {"bid_id": 2, "bidder_name": "制造厂乙", "bid_price": 2200000.0, "delivery_period": "35天"},
        {"bid_id": 3, "bidder_name": "制造厂丙", "bid_price": 2100000.0, "delivery_period": "40天"},
    ]
    report_data = agent.calculate_scores(
        tender_id=10,
        bids_data=bids_data,
        tender_info={"project_name": "数控加工中心采购", "project_number": "SK-2026-001"},
    )

    docx_bytes = agent.generate_evaluation_docx(report_data)
    assert docx_bytes.startswith(b"PK\x03\x04")  # 校验标准 ZIP/DOCX 魔数

    # 读取生成的 Word 文档并验证表格与章节段落
    doc = Document(io.BytesIO(docx_bytes))
    full_text = "\n".join(p.text for p in doc.paragraphs)
    assert "评标委员会综合评审报告" in full_text
    assert "SK-2026-001" in full_text
    assert "一、项目基本概况" in full_text
    assert "六、评标委员会成员签字确认" in full_text

    # 验证包含关键表格（概况表、开标表、打分表、推荐表、签字表）
    assert len(doc.tables) >= 5


def test_fastapi_evaluation_endpoints(client):
    headers = {"X-Internal-Token": Config.INTERNAL_TOKEN}
    calc_payload = {
        "tender_id": 77,
        "bids_data": [
            {"bid_id": 1, "bidder_name": "投标人A", "bid_price": 100000.0},
            {"bid_id": 2, "bidder_name": "投标人B", "bid_price": 110000.0},
        ],
        "tender_info": {"project_name": "工业机器人项目", "project_number": "ROBOT-2026"},
    }

    # 0. 验证无 Token 访问被拒绝 401
    resp_no_auth = client.post("/api/evaluation/calculate", json=calc_payload)
    assert resp_no_auth.status_code == 401

    # 1. /api/evaluation/calculate
    resp_calc = client.post("/api/evaluation/calculate", headers=headers, json=calc_payload)
    assert resp_calc.status_code == 200
    calc_res = resp_calc.json()
    assert calc_res["tender_id"] == 77
    assert len(calc_res["ranking_list"]) == 2
    assert calc_res["base_price"] == 100000.0

    # 2. 重复路由 /api/evaluation/generate-report 已移除并收口至 /api/evaluation/calculate
    resp_removed = client.post("/api/evaluation/generate-report", headers=headers, json=calc_payload)
    assert resp_removed.status_code == 404
    assert calc_res["project_number"] == "ROBOT-2026"

    # 3. /api/evaluation/export-docx
    resp_docx = client.post(
        "/api/evaluation/export-docx",
        headers=headers,
        json={"report_data": calc_res},
    )
    assert resp_docx.status_code == 200
    assert resp_docx.headers["content-type"].startswith("application/vnd.openxmlformats-officedocument")
    assert resp_docx.content.startswith(b"PK\x03\x04")


def test_evaluation_agent_never_disqualifies_needs_review_and_emits_warnings(agent):
    """P0-1 契约：NEEDS_REVIEW 严禁触发自动废标，且需汇总进 manual_review_warnings。"""
    bids_data = [
        {"bid_id": 301, "bidder_name": "待复核供应商甲", "bid_price": 4500000.0},
        {"bid_id": 302, "bidder_name": "正常供应商乙", "bid_price": 4800000.0},
    ]
    compliance_reports = [
        {
            "bid_id": 301,
            "overall_status": "RISK",
            "disqualification_items": [
                {
                    "parameter_name": "★核心冷却系统",
                    "clause": "第四章 核心冷却系统",
                    "status": "NEEDS_REVIEW",
                    "reason": "首轮检索置信度不足，需人工复核",
                    "is_starred": True,
                }
            ],
            "review_required_items": [
                {
                    "parameter_name": "★核心冷却系统",
                    "clause": "第四章 核心冷却系统",
                    "status": "NEEDS_REVIEW",
                    "reason": "首轮检索置信度不足，需人工复核",
                    "is_starred": True,
                }
            ],
            "technical_deviation_table": [
                {"parameter_name": "★核心冷却系统", "status": "NEEDS_REVIEW"},
            ],
            "business_deviation_table": [],
        },
        {
            "bid_id": 302,
            "overall_status": STATUS_PASS,
            "disqualification_items": [],
            "review_required_items": [],
            "technical_deviation_table": [],
            "business_deviation_table": [],
        },
    ]

    result = agent.calculate_scores(
        tender_id=108,
        bids_data=bids_data,
        compliance_reports=compliance_reports,
    )

    assert result["disqualified_count"] == 0
    assert result["valid_bid_count"] == 2
    assert result["base_price"] == 4500000.0
    assert len(result["ranking_list"]) == 2
    assert len(result["manual_review_warnings"]) == 1
    warn = result["manual_review_warnings"][0]
    assert warn["bid_id"] == 301
    assert warn["status"] == "NEEDS_REVIEW"
    assert warn["is_starred"] is True

    # 模拟从 MySQL 持久化表加载的合规报告（仅保留 deviation tables，无 transient review_required_items）
    db_loaded_reports = [
        {
            "bid_id": 301,
            "overall_status": "RISK",
            "disqualification_items": [],
            "technical_deviation_table": [
                {
                    "parameter_name": "★闭环冷却精度",
                    "clause": "技术规格书 4.2",
                    "status": "NEEDS_REVIEW",
                    "deviation_desc": "响应含糊，需人工复核",
                    "is_starred": True,
                }
            ],
            "business_deviation_table": [],
        }
    ]
    res_from_db = agent.calculate_scores(
        tender_id=109,
        bids_data=[{"bid_id": 301, "bidder_name": "待复核供应商甲", "bid_price": 4500000.0}],
        compliance_reports=db_loaded_reports,
    )
    assert res_from_db["disqualified_count"] == 0
    assert len(res_from_db["manual_review_warnings"]) == 1
    assert res_from_db["manual_review_warnings"][0]["parameter_name"] == "★闭环冷却精度"


def test_budget_limit_disqualifies_over_limit_and_excludes_from_base_price(agent):
    """最高投标限价（budget_limit）法定废标红线：超限价自动判废标并剔除基准价计算。"""
    bids_data = [
        {"bid_id": 401, "bidder_name": "超限价投标人A", "bid_price": 5500000.0},
        {"bid_id": 402, "bidder_name": "压线合规投标人B", "bid_price": 5000000.0},
        {"bid_id": 403, "bidder_name": "低价合规投标人C", "bid_price": 4600000.0},
    ]

    # 数字字符串形式的 budget_limit（兼容 "5,000,000" / "5000000" / 5000000）
    res = agent.calculate_scores(
        tender_id=400,
        bids_data=bids_data,
        tender_info={"project_name": "超限价校验项目", "budget_limit": "5000000"},
    )

    assert res["valid_bid_count"] == 2
    assert res["disqualified_count"] == 1
    assert res["base_price"] == 4600000.0
    assert res["price_benchmark"] == 4600000.0
    assert res["score_source"] == "AI_DRAFT"
    assert "AI 辅助试算初稿（待评标委员会专家正式签署确认）" in res["summary"]

    disq = res["disqualification_summary"]
    assert len(disq) == 1
    assert disq[0]["bid_id"] == 401
    assert "超过最高投标限价/控制价" in disq[0]["reason"]
    assert "5500000" in disq[0]["reason"]
    assert "5000000" in disq[0]["reason"]

    # 废标单位在 scoring_summary 中排末位且 total_score == 0
    last_row = res["scoring_summary"][-1]
    assert last_row["bid_id"] == 401
    assert last_row["is_disqualified"] is True
    assert last_row["total_score"] == 0.0

    # 校验所有有效标均超限价时，基准价为 0 且推荐列表为空
    res_all_over = agent.calculate_scores(
        tender_id=401,
        bids_data=[{"bid_id": 401, "bidder_name": "超限价投标人A", "bid_price": 5500000.0}],
        tender_info={"budget_limit": 5000000.0},
    )
    assert res_all_over["valid_bid_count"] == 0
    assert res_all_over["disqualified_count"] == 1
    assert res_all_over["base_price"] == 0.0
    assert res_all_over["ranking_list"] == []


def test_expert_consensus_scores_override_and_docx_notice(agent, client):
    """传入有效 expert_consensus_scores 时采用专家汇总分并标注 EXPERT_CONSENSUS；未传时为 AI_DRAFT。"""
    headers = {"X-Internal-Token": Config.INTERNAL_TOKEN}
    bids_data = [
        {"bid_id": 501, "bidder_name": "供应商甲", "bid_price": 4000000.0, "delivery_period": "30天"},
        {"bid_id": 502, "bidder_name": "供应商乙", "bid_price": 4200000.0, "delivery_period": "35天"},
        {"bid_id": 503, "bidder_name": "超限价供应商丙", "bid_price": 5100000.0, "delivery_period": "25天"},
    ]
    tender_info = {
        "project_name": "高端医疗影像设备采购",
        "project_number": "YL-2026-099",
        "budget_limit": 5000000.0,
    }

    # 1. 未传 expert_consensus_scores -> AI_DRAFT
    draft_resp = client.post(
        "/api/evaluation/calculate",
        headers=headers,
        json={"tender_id": 500, "bids_data": bids_data, "tender_info": tender_info},
    )
    assert draft_resp.status_code == 200
    draft_data = draft_resp.json()
    assert draft_data["score_source"] == "AI_DRAFT"
    assert draft_data["base_price"] == 4000000.0
    assert draft_data["price_benchmark"] == 4000000.0
    assert "AI 辅助试算初稿（待评标委员会专家正式签署确认）" in draft_data["summary"]

    draft_docx = agent.generate_evaluation_docx(draft_data)
    draft_doc = Document(io.BytesIO(draft_docx))
    draft_text = "\n".join(p.text for p in draft_doc.paragraphs)
    assert "AI 辅助试算初稿（待评标委员会专家正式签署确认）" in draft_text

    # 2. 传入有效 expert_consensus_scores -> EXPERT_CONSENSUS（覆盖规则分并按专家总分排序）
    consensus_payload = [
        {
            "bid_id": 501,
            "avg_technical_score": 41.0,
            "avg_business_score": 38.0,
            "avg_total_score": 86.0,
            "submitted_expert_count": 5,
            "extreme_trimmed": True,
        },
        {
            "bid_id": 502,
            "avg_technical_score": 47.5,
            "avg_business_score": 36.5,
            "avg_total_score": 93.0,
            "submitted_expert_count": 5,
            "extreme_trimmed": True,
        },
        {
            # 即使专家列表误带入了已废标单位 503，仍必须保持废标在末位且 total_score=0
            "bid_id": 503,
            "avg_technical_score": 49.0,
            "avg_business_score": 39.0,
            "avg_total_score": 98.0,
            "submitted_expert_count": 5,
            "extreme_trimmed": True,
        },
    ]

    cons_resp = client.post(
        "/api/evaluation/calculate",
        headers=headers,
        json={
            "tender_id": 500,
            "bids_data": bids_data,
            "tender_info": tender_info,
            "expert_consensus_scores": consensus_payload,
        },
    )
    assert cons_resp.status_code == 200
    cons_data = cons_resp.json()
    assert cons_data["score_source"] == "EXPERT_CONSENSUS"
    assert cons_data["base_price"] == 4000000.0
    assert cons_data["price_benchmark"] == 4000000.0
    assert "本报告采用评标委员会专家正式签署汇总评分（5名专家参与）" in cons_data["summary"]
    assert "已依法剔除最高分与最低分" in cons_data["summary"]

    # 按专家总分降序：502(93.0) > 501(86.0)，废标 503(0.0) 居末
    assert cons_data["ranking_list"][0]["bid_id"] == 502
    assert cons_data["ranking_list"][0]["total_score"] == 93.0
    assert cons_data["ranking_list"][1]["bid_id"] == 501
    assert cons_data["ranking_list"][1]["total_score"] == 86.0

    s_502 = next(s for s in cons_data["scoring_summary"] if s["bid_id"] == 502)
    assert s_502["technical_score"] == 47.5
    assert s_502["business_score"] == 36.5
    assert s_502["other_score"] == 9.0
    assert s_502["total_score"] == 93.0

    s_503 = cons_data["scoring_summary"][-1]
    assert s_503["bid_id"] == 503
    assert s_503["is_disqualified"] is True
    assert s_503["total_score"] == 0.0

    # 验证导出 Word 文档包含专家签署汇总与去极值声明
    docx_resp = client.post(
        "/api/evaluation/export-docx",
        headers=headers,
        json={"report_data": cons_data},
    )
    assert docx_resp.status_code == 200
    cons_doc = Document(io.BytesIO(docx_resp.content))
    cons_text = "\n".join(p.text for p in cons_doc.paragraphs)
    assert "本报告采用评标委员会专家正式签署汇总评分（5名专家参与）" in cons_text
    assert "已依法剔除最高分与最低分" in cons_text
