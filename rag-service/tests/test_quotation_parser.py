# -*- coding: utf-8 -*-
"""P1 报价清单 Excel 解析接口与串标单价规律端到端单测。"""

from io import BytesIO
import os
import sys

from fastapi.testclient import TestClient
from openpyxl import Workbook
import pytest

_RAG_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _RAG_DIR not in sys.path:
    sys.path.insert(0, _RAG_DIR)

os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"
os.environ.setdefault("VECTOR_STORE", "chroma")
os.environ.setdefault("DEEPSEEK_API_KEY", "sk-pytest-offline-dummy")
os.environ.setdefault("RAG_INTERNAL_TOKEN", "pytest-secure-internal-token-2026")

from app.core.config import Config  # noqa: E402
from app.parsers.document_parser import parse_quotation_excel  # noqa: E402
from app.services.collusion_agent import CollusionAgent  # noqa: E402


def _wb_to_bytes(wb: Workbook) -> bytes:
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


@pytest.fixture()
def api_client(monkeypatch):
    test_token = "pytest-secure-internal-token-2026"
    monkeypatch.setattr(Config, "INTERNAL_TOKEN", test_token)
    monkeypatch.setattr(Config, "PRELOAD_ON_STARTUP", False)
    import app.main as main_mod

    monkeypatch.setattr(main_mod, "_rag_service", None)
    with TestClient(main_mod.app) as client:
        yield client, test_token


def test_parse_standard_quotation_excel_with_currency_cleanup():
    """标准报价表解析：自动清洗货币符号（¥、,、元）并计算 item_count 与 total_amount。"""
    wb = Workbook()
    ws = wb.active
    ws.title = "分项报价"
    ws.append(["序号", "设备名称", "数量", "含税单价", "合价"])
    ws.append([1, "数字减影血管造影机", 1, "¥1,200,000.00元", "¥1,200,000.00元"])
    ws.append([2, "高压注射器", 2, "￥45,000", "90,000元"])
    ws.append([3, "医用诊断显示器", 4, 15000, None])  # 缺合价时按 单价 * 数量 自动计算
    ws.append(["合计", None, None, None, "1,350,000"])

    res = parse_quotation_excel(_wb_to_bytes(wb), "standard.xlsx")
    assert res["item_count"] == 3
    assert len(res["items"]) == 3
    assert res["items"][0] == {
        "item_name": "数字减影血管造影机",
        "unit_price": 1200000.0,
        "quantity": 1.0,
        "total_price": 1200000.0,
    }
    assert res["items"][1] == {
        "item_name": "高压注射器",
        "unit_price": 45000.0,
        "quantity": 2.0,
        "total_price": 90000.0,
    }
    assert res["items"][2] == {
        "item_name": "医用诊断显示器",
        "unit_price": 15000.0,
        "quantity": 4.0,
        "total_price": 60000.0,
    }
    assert res["total_amount"] == 1350000.0


def test_parse_quotation_excel_skips_merged_banner_and_cover_sheet():
    """带顶部合并横幅、工程说明行与封面页的报价表应智能跳过横幅并提取有效报价工作表。"""
    wb = Workbook()
    cover = wb.active
    cover.title = "投标文件封面"
    cover.append(["XX三甲医院医疗设备采购项目投标报价文件"])
    cover.append(["投标人：中原医疗科技有限公司"])

    ws = wb.create_sheet("设备分项报价表")
    ws.append(["XX三甲医院DSA及配套设备分项报价一览表", None, None, None, None])
    ws.merge_cells("A1:E1")
    ws.append(["工程编号：ZB-2026-088", None, "币种：人民币", None, None])
    ws.merge_cells("A2:B2")
    ws.append(["序号", "品目名称", "工程量", "投标单价（元）", "小计"])
    ws.append([1, "主控图像重建服务器", 1, "¥280,000.00", "¥280,000.00"])
    ws.append([2, "闭环液冷散热机组", 2, "65,000元", "130,000元"])

    res = parse_quotation_excel(_wb_to_bytes(wb), "banner_quotation.xlsm")
    assert res["item_count"] == 2
    assert res["items"][0]["item_name"] == "主控图像重建服务器"
    assert res["items"][0]["unit_price"] == 280000.0
    assert res["items"][1]["item_name"] == "闭环液冷散热机组"
    assert res["items"][1]["unit_price"] == 65000.0
    assert res["items"][1]["quantity"] == 2.0
    assert res["total_amount"] == 410000.0


def test_parse_quotation_excel_missing_unit_price_raises_400_and_auth_check(api_client):
    """缺少单价列时抛出 ValueError，接口返回 400；缺少 X-Internal-Token 返回 401；非法后缀返回 400。"""
    client, token = api_client

    wb_bad = Workbook()
    ws_bad = wb_bad.active
    ws_bad.append(["序号", "货物名称", "数量", "备注"])
    ws_bad.append([1, "高频高压发生器", 2, "标配"])
    bad_bytes = _wb_to_bytes(wb_bad)

    with pytest.raises(ValueError, match="单价列"):
        parse_quotation_excel(bad_bytes, "no_price.xlsx")

    # 1) 未带 X-Internal-Token -> 401
    r_unauth = client.post(
        "/api/quotation/parse",
        files={"file": ("no_price.xlsx", bad_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert r_unauth.status_code == 401

    # 2) 非 .xlsx/.xlsm 后缀 -> 400
    r_ext = client.post(
        "/api/quotation/parse",
        headers={"X-Internal-Token": token},
        files={"file": ("quote.csv", b"name,price\nA,100", "text/csv")},
    )
    assert r_ext.status_code == 400

    # 3) 缺少单价列的 Excel -> 400
    r_bad = client.post(
        "/api/quotation/parse",
        headers={"X-Internal-Token": token},
        files={"file": ("no_price.xlsx", bad_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert r_bad.status_code == 400
    assert "单价列" in r_bad.json()["detail"]


def test_quotation_parse_endpoint_to_collusion_proportional_alert_e2e(api_client):
    """端到端：通过 /api/quotation/parse 解析两家报价单并喂给 CollusionAgent 命中等比例单价预警。"""
    client, token = api_client

    def _make_bid_xlsx(factor: float) -> bytes:
        wb = Workbook()
        ws = wb.active
        ws.append(["XX项目分项报价表", None, None, None])
        ws.merge_cells("A1:D1")
        ws.append(["项目名称", "数量", "不含税单价", "金额"])
        base_items = [
            ("医用高压发生器", 1, 500000.0),
            ("平板探测器", 2, 300000.0),
            ("三维图像工作站", 1, 180000.0),
            ("应急UPS电源", 2, 40000.0),
        ]
        for name, qty, price in base_items:
            up = round(price * factor, 2)
            ws.append([name, qty, f"¥{up:,.2f}", f"¥{up * qty:,.2f}"])
        return _wb_to_bytes(wb)

    r_a = client.post(
        "/api/quotation/parse",
        headers={"X-Internal-Token": token},
        files={"file": ("bid_a.xlsx", _make_bid_xlsx(1.0), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert r_a.status_code == 200
    parsed_a = r_a.json()

    r_b = client.post(
        "/api/quotation/parse",
        headers={"X-Internal-Token": token},
        files={"file": ("bid_b.xlsx", _make_bid_xlsx(1.05), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert r_b.status_code == 200
    parsed_b = r_b.json()

    assert parsed_a["item_count"] == 4
    assert parsed_b["item_count"] == 4

    collusion_agent = CollusionAgent()
    alerts = collusion_agent.analyze_quotation_patterns([
        {"bidder_name": "投标人甲", "total_amount": parsed_a["total_amount"], "items": parsed_a["items"]},
        {"bidder_name": "投标人乙", "total_amount": parsed_b["total_amount"], "items": parsed_b["items"]},
    ])
    assert any("分项单价规律性上浮5%" in a["pattern"] for a in alerts)
    unit_alert = next(a for a in alerts if "分项单价" in a["pattern"])
    assert unit_alert["ratio"] == pytest.approx(1.05, abs=1e-4)
    assert unit_alert["risk"] == "MEDIUM"
