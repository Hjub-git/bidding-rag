# -*- coding: utf-8 -*-
"""Unit tests for CollusionAgent (P0 围标串标与雷同性智能排查 Agent)."""

import os
import tempfile
import pytest
from fastapi.testclient import TestClient

from app.core.config import Config
from app.services.collusion_agent import CollusionAgent
from app.main import app


@pytest.fixture
def agent():
    return CollusionAgent()


@pytest.fixture
def client():
    return TestClient(app)


def test_extract_file_metadata_fallback(agent):
    """测试不存在文件的元数据提取容错回退."""
    res = agent.extract_file_metadata("non_existent_file.docx")
    assert res["author"] == ""
    assert res["last_modified_by"] == ""
    assert res["created_at"] == ""


def test_extract_file_metadata_docx(agent, tmp_path, monkeypatch):
    """测试白名单目录内 docx 文档元数据属性提取."""
    from docx import Document

    monkeypatch.setattr(Config, "UPLOAD_ROOT", str(tmp_path))
    tmp_path_file = str(tmp_path / "bid_a.docx")

    doc = Document()
    doc.add_paragraph("测试正文段落")
    core = doc.core_properties
    core.author = "张三"
    core.last_modified_by = "李四"
    core.title = "标书A"
    doc.save(tmp_path_file)

    meta = agent.extract_file_metadata(tmp_path_file)
    assert meta["author"] == "张三"
    assert meta["last_modified_by"] == "李四"
    assert meta["title"] == "标书A"
    assert meta["file_type"] == "docx"


def test_extract_file_metadata_pdf(agent, tmp_path, monkeypatch):
    """测试白名单目录内 pdf 文档元数据提取."""
    import fitz

    monkeypatch.setattr(Config, "UPLOAD_ROOT", str(tmp_path))
    tmp_path_file = str(tmp_path / "bid_b.pdf")

    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((50, 50), "PDF 内容")
    doc.set_metadata({
        "author": "王五",
        "creator": "WPS Writer",
        "producer": "PyMuPDF",
        "title": "标书B",
        "creationDate": "D:20261120103000",
    })
    doc.save(tmp_path_file)
    doc.close()

    meta = agent.extract_file_metadata(tmp_path_file)
    assert meta["author"] == "王五"
    assert meta["creator"] == "WPS Writer"
    assert "2026-11-20" in meta["created_at"]
    assert meta["file_type"] == "pdf"


def test_text_similarity_single_snippet_capped_at_low(agent):
    """P1-3：单段文本雷同最高仅判 LOW，不再仅凭单段相似度误判 HIGH。"""
    text_a = "本项目采用双机热备高可用架构部署，主备节点通过心跳线实时同步状态数据，故障切换时间小于3秒。"
    text_b = "本项目采用双机热备高可用架构部署，主备节点通过心跳线实时同步状态数据，故障切换时间小于5秒。"  # 仅差一个数字

    chunks = [
        {"bidder_name": "厂商甲", "bid_id": 101, "content": text_a, "page": 12},
        {"bidder_name": "厂商乙", "bid_id": 102, "content": text_b, "page": 15},
    ]

    alerts = agent.analyze_text_similarity(chunks, threshold=0.8)
    assert len(alerts) == 1
    alert = alerts[0]
    assert alert["bidder_a"] == "厂商甲"
    assert alert["bidder_b"] == "厂商乙"
    assert alert["match_count"] == 1
    assert alert["max_snippet_sim"] >= 0.8
    assert alert["coverage_rate"] > 0.8
    assert alert["similarity_rate"] == alert["coverage_rate"]
    assert alert["risk"] == "LOW"
    assert len(alert["matched_snippets"]) == 1
    snippet = alert["matched_snippets"][0]
    assert snippet["page_a"] == 12
    assert snippet["page_b"] == 15


def test_text_similarity_coverage_high_and_medium(agent):
    """P1-3：基于独创 shingle 覆盖率与匹配段数综合判定 HIGH / MEDIUM。"""
    p1 = "第一部分：本项目采用双机热备高可用架构部署，主备节点通过心跳线实时同步状态数据，故障切换时间小于3秒。"
    p2 = "第二部分：设备冷却系统采用全封闭闭环液冷循环散热架构，具备漏液实时光电报警与自动断电保护机制。"
    p3 = "第三部分：远程监控平台支持HL7与DICOM3.0双协议无损归档，并与医院PACS中心实现毫秒级异步镜像备份。"

    # 3 段匹配且覆盖率 >= 0.35 -> HIGH
    chunks_high = [
        {"bidder_name": "厂商甲", "bid_id": 101, "content": p1, "page": 1},
        {"bidder_name": "厂商甲", "bid_id": 101, "content": p2, "page": 2},
        {"bidder_name": "厂商甲", "bid_id": 101, "content": p3, "page": 3},
        {"bidder_name": "厂商乙", "bid_id": 102, "content": p1, "page": 4},
        {"bidder_name": "厂商乙", "bid_id": 102, "content": p2, "page": 5},
        {"bidder_name": "厂商乙", "bid_id": 102, "content": p3, "page": 6},
    ]
    alerts_high = agent.analyze_text_similarity(chunks_high, threshold=0.8)
    assert len(alerts_high) == 1
    assert alerts_high[0]["match_count"] == 3
    assert alerts_high[0]["coverage_rate"] >= 0.35
    assert alerts_high[0]["risk"] == "HIGH"

    # 2 段匹配 + 多段差异化独立内容，使 coverage_rate 落在 [0.15, 0.50) 之间 -> MEDIUM
    extra_a = [
        "厂商甲独立章程A：本项目项目管理团队拟由资深注册电气工程师担任总负责，制定详细进度甘特图与周报制度。",
        "厂商甲独立章程B：工厂具备全自动SMT贴片生产线及恒温老化测试车间，出厂前执行七十二小时连续满载拷机。",
        "厂商甲独立章程C：针对高压电源系统配备三级浪涌保护与医疗隔离变压器，有效抑制电网谐波干扰与接地漏电流。",
        "厂商甲独立章程D：提供原厂直属备品备件中心库清单，涵盖高压电缆、球管冷却油泵及精密传感控制板等关键部件。",
        "厂商甲独立章程E：培训方案包含临床操作医师上机实操、医学工程科预防性维护拆装及软件故障代码排查三大课程。",
        "厂商甲独立章程F：环境保护与辐射防护合规声明，所有焊接及涂装材料均符合欧盟RoHS指令与国家医用电气安全标准。",
    ]
    extra_b = [
        "厂商乙独立方案1：施工现场踏勘表明机房净高三米二，需提前预留承重钢梁预埋件并铺设防静电环氧地坪。",
        "厂商乙独立方案2：物流运输采用气垫减震恒温特种厢式货车直达医院指定卸货平台，全程配备三维冲击记录仪监控。",
        "厂商乙独立方案3：软件著作权与网络安全等级保护三级测评报告齐全，支持国密算法加密传输及患者隐私脱敏。",
        "厂商乙独立方案4：设立二十四小时全国统一客服热线与远程桌面诊断通道，常规软件参数问题十五分钟内在线解决。",
        "厂商乙独立方案5：承诺在质保期满后十年内持续供应原厂正规配件，且人工工时费及常规耗材价格不高于本次投标报价。",
        "厂商乙独立方案6：应急预案明确了台风洪涝、市政停电及突发公共卫生事件期间的备用机动保障车调拨与支援流程。",
    ]
    chunks_med = (
        [{"bidder_name": "厂商甲", "bid_id": 201, "content": x, "page": 1} for x in [p1, p2] + extra_a]
        + [{"bidder_name": "厂商乙", "bid_id": 202, "content": x, "page": 1} for x in [p1, p2] + extra_b]
    )
    alerts_med = agent.analyze_text_similarity(chunks_med, threshold=0.8)
    assert len(alerts_med) == 1
    assert alerts_med[0]["match_count"] == 2
    assert 0.15 <= alerts_med[0]["coverage_rate"] < 0.50
    assert alerts_med[0]["risk"] == "MEDIUM"


def test_text_similarity_normal(agent):
    """测试正常无雷同的文本比对."""
    text_a = "本项目采用双机热备高可用架构部署，主备节点通过心跳线实时同步状态数据。"
    text_b = "我方提供原厂三年免费上门质保服务，配备专业持证售后服务工程师。"

    chunks = [
        {"bidder_name": "厂商甲", "bid_id": 101, "content": text_a, "page": 1},
        {"bidder_name": "厂商乙", "bid_id": 102, "content": text_b, "page": 1},
    ]

    alerts = agent.analyze_text_similarity(chunks, threshold=0.8)
    assert len(alerts) == 0


def test_quotation_pattern_fixed_markup(agent):
    """测试清单分项单价规律性上浮5%协同作价识别."""
    bids_prices = [
        {
            "bidder_name": "厂商A",
            "bid_id": 1,
            "total_price": 100000.0,
            "items": [
                {"item_name": "核心交换机", "unit_price": 10000.0},
                {"item_name": "防火墙", "unit_price": 20000.0},
                {"item_name": "服务器", "unit_price": 30000.0},
            ]
        },
        {
            "bidder_name": "厂商B",
            "bid_id": 2,
            "total_price": 105000.0,
            "items": [
                {"item_name": "核心交换机", "unit_price": 10500.0},  # 1.05x
                {"item_name": "防火墙", "unit_price": 21000.0},      # 1.05x
                {"item_name": "服务器", "unit_price": 31500.0},      # 1.05x
            ]
        }
    ]

    alerts = agent.analyze_quotation_patterns(bids_prices)
    assert len(alerts) >= 1
    markup_alert = next((a for a in alerts if "分项单价规律性上浮" in a.get("pattern", "")), None)
    assert markup_alert is not None
    assert markup_alert["risk"] == "MEDIUM"
    assert markup_alert["pattern"] == "分项单价规律性上浮5%"
    assert markup_alert["ratio"] == pytest.approx(1.05, 0.001)
    assert markup_alert["std_dev"] < 0.005


def test_quotation_pattern_identical_price(agent):
    """测试两家投标总价100%完全一致的串标特征."""
    bids_prices = [
        {"bidder_name": "厂商A", "bid_id": 1, "total_price": 500000.0},
        {"bidder_name": "厂商B", "bid_id": 2, "total_price": 500000.0},
    ]
    alerts = agent.analyze_quotation_patterns(bids_prices)
    assert len(alerts) == 1
    assert alerts[0]["risk"] == "HIGH"
    assert "完全一致" in alerts[0]["pattern"]


def test_detect_collusion_comprehensive_high_risk(agent):
    """测试综合判定高危围标串标场景：元数据同源 + 正文雷同 + 报价上浮."""
    bids_data = [
        {
            "bid_id": 1,
            "bidder_name": "北京启航科技有限公司",
            "metadata": {
                "author": "张工",
                "last_modified_by": "张工",
                "created_at": "2026-11-20 10:00:00"
            },
            "chunks": [
                {"content": "本方案采用Kubernetes集群分布式微服务架构，容器调度引擎采用CRI-O，网络插件采用Calico。", "page": 5}
            ],
            "total_price": 2000000.0,
            "items": [
                {"item_name": "刀片服务器", "unit_price": 50000.0},
                {"item_name": "存储阵列", "unit_price": 100000.0}
            ]
        },
        {
            "bid_id": 2,
            "bidder_name": "北京宏图信息技术有限公司",
            "metadata": {
                "author": "张工",  # 同一作者
                "last_modified_by": "张工",  # 同一修改人
                "created_at": "2026-11-20 10:00:00"  # 同一创建时间
            },
            "chunks": [
                {"content": "本方案采用Kubernetes集群分布式微服务架构，容器调度引擎采用CRI-O，网络插件采用Calico。", "page": 8}  # 100% 雷同正文
            ],
            "total_price": 2100000.0,
            "items": [
                {"item_name": "刀片服务器", "unit_price": 52500.0},  # 1.05x
                {"item_name": "存储阵列", "unit_price": 105000.0}   # 1.05x
            ]
        }
    ]

    report = agent.detect_collusion(tender_id=888, bids_data=bids_data)
    assert report["tender_id"] == 888
    assert report["overall_risk_level"] == "HIGH"
    assert len(report["metadata_alerts"]) >= 1
    assert any(a["field"] == "Author" for a in report["metadata_alerts"])
    assert len(report["text_similarity_alerts"]) >= 1
    assert len(report["quotation_alerts"]) >= 1
    assert "高危" in report["summary"]
    assert "建议评标委员会依法对涉嫌串标单位的投标予以否决" in report["summary"]


def test_detect_collusion_normal_case(agent):
    """测试完全独立、正常无违规的标段比对."""
    bids_data = [
        {
            "bid_id": 1,
            "bidder_name": "甲公司",
            "metadata": {"author": "赵某", "last_modified_by": "赵某", "created_at": "2026-11-10 09:00:00"},
            "chunks": [{"content": "甲公司拥有二十年专业机电设备制造与安装经验，售后网点覆盖全国。", "page": 1}],
            "total_price": 1800000.0
        },
        {
            "bid_id": 2,
            "bidder_name": "乙公司",
            "metadata": {"author": "钱某", "last_modified_by": "孙某", "created_at": "2026-11-18 16:30:00"},
            "chunks": [{"content": "乙公司严格按照ISO9001质量管理体系要求进行现场标准化施工与调试。", "page": 2}],
            "total_price": 1950000.0
        }
    ]

    report = agent.detect_collusion(tender_id=999, bids_data=bids_data)
    assert report["tender_id"] == 999
    assert report["overall_risk_level"] == "NORMAL"
    assert len(report["metadata_alerts"]) == 0
    assert len(report["text_similarity_alerts"]) == 0
    assert len(report["quotation_alerts"]) == 0
    assert "正常（NORMAL）" in report["summary"]


def test_api_collusion_endpoint(client):
    """测试 FastAPI POST /api/collusion/analyze HTTP 端点（鉴权与功能）."""
    headers = {"X-Internal-Token": Config.INTERNAL_TOKEN}
    payload = {
        "tender_id": 123,
        "bids_data": [
            {
                "bid_id": 10,
                "bidder_name": "企业A",
                "metadata": {"author": "同源作者A"},
                "chunks": [{"content": "一段足够长且完全相同的技术规格描述段落内容，用于验证雷同检测算法有效性。", "page": 1}]
            },
            {
                "bid_id": 20,
                "bidder_name": "企业B",
                "metadata": {"author": "同源作者A"},
                "chunks": [{"content": "一段足够长且完全相同的技术规格描述段落内容，用于验证雷同检测算法有效性。", "page": 1}]
            }
        ]
    }

    # 1. 验证无 Token 访问被拒绝 401
    resp_no_token = client.post("/api/collusion/analyze", json=payload)
    assert resp_no_token.status_code == 401

    # 2. 带有效 Token 成功访问
    resp = client.post("/api/collusion/analyze", headers=headers, json=payload)
    assert resp.status_code == 200
    data = resp.json()
    assert data["tender_id"] == 123
    assert data["overall_risk_level"] == "HIGH"
    assert len(data["metadata_alerts"]) >= 1
    assert len(data["text_similarity_alerts"]) >= 1
