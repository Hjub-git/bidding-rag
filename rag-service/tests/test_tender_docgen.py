# -*- coding: utf-8 -*-
"""Phase 2（场景 6：招标文件智能生成）单元测试：

覆盖范围：
1. TemplateLoader：3 套标准模板加载、6 章节完整性、路径穿越（../ 等）拦截
2. ParameterFiller：零 LLM 确定性填充、千分位两位小数金额格式化、缺省【待补充：xxx】零幻觉、HIGH 置信度标注
3. ClauseGenerator：httpx.AsyncClient(trust_env=False) 并行生成 03/05、05 醒目草案横幅、API 缺失/异常优雅降级不 500
4. SelfAuditor：全部 4 条硬规则（权重≠100、保证金>2%、过期/非法日期与公开招标<20天警告、缺核心章节）+ 单次 JSON 软规则与降级
5. DocxExporter：输出合法 .docx 字节流，python-docx 读回校验封面、分章标题、段落与 Markdown 转真实 Word Table
6. FastAPI 4 个内部端点：X-Internal-Token 鉴权（401）、正常响应与 400 参数校验
"""

import asyncio
from datetime import date, timedelta
import io
import json
import os
import sys

from docx import Document
from fastapi.testclient import TestClient
import httpx
import pytest

_RAG_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _RAG_DIR not in sys.path:
    sys.path.insert(0, _RAG_DIR)

os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"
os.environ.setdefault("DEEPSEEK_API_KEY", "sk-pytest-offline-dummy")
os.environ.setdefault("RAG_INTERNAL_TOKEN", "pytest-secure-internal-token-2026")

from app.core.config import Config  # noqa: E402
from app.services import tender_docgen as docgen_mod  # noqa: E402
from app.services.tender_docgen import (  # noqa: E402
    ALLOWED_TEMPLATE_IDS,
    ClauseGenerator,
    DocxExporter,
    ParameterFiller,
    SelfAuditor,
    TemplateLoader,
)


def _sample_params(days_ahead: int = 35):
    return {
        "project_number": "HNZB-2026-0630",
        "tender_unit_name": "河南省某三甲医院",
        "equipment_name": "高端数字减影血管造影系统（DSA）",
        "model": "DSA-Pro 3000（参考）",
        "quantity": 1,
        "budget_limit": 6300000,
        "deposit": 0,
        "deadline": (date.today() + timedelta(days=days_ahead)).isoformat(),
        "delivery_period": "60天",
        "warranty_period": "12个月",
        "payment_terms": "设备到货验收合格后支付95%，余款5%质保期满无息结清",
        "packaging_requirements": "原厂防潮防震木箱包装，符合医疗器械冷链/恒温运输规范",
        "description": "用于介入手术室心血管及外周血管造影检查与微创介入治疗。",
    }


def _sample_weights():
    return {"price": 30, "technical": 50, "commercial": 20}


def _sample_qualifications():
    return [
        "具有独立承担民事责任的能力，提供有效营业执照",
        "具有第二类/第三类医疗器械经营许可证或备案凭证",
        "未被列入失信被执行人及政府采购严重违法失信行为记录名单",
    ]


# ─── 1. 第 1 层 TemplateLoader 测试 ────────────────────────────────────────


def test_template_loader_lists_and_loads_all_three_templates():
    loader = TemplateLoader()
    templates = loader.list_templates()
    assert [t["template_id"] for t in templates] == list(ALLOWED_TEMPLATE_IDS)

    expected_keys = [
        "01_招标公告",
        "02_投标人须知前附表",
        "03_评标办法",
        "04_合同主要条款",
        "05_技术规格书",
        "06_投标文件格式要求",
    ]
    for tid in ALLOWED_TEMPLATE_IDS:
        loaded = loader.load_template(tid)
        assert loaded["meta"]["template_id"] == tid
        chapters = loaded["chapters"]
        assert [c["key"] for c in chapters] == expected_keys
        assert all(c["content"].strip() for c in chapters)


@pytest.mark.parametrize(
    "bad_id",
    [
        "../prompts",
        "..\\prompts",
        "../../etc/passwd",
        "public_tender/../invited_tender",
        "unknown_template",
        "",
        "   ",
    ],
)
def test_template_loader_blocks_path_traversal_and_invalid_ids(bad_id):
    loader = TemplateLoader()
    with pytest.raises(ValueError):
        loader.load_template(bad_id)


# ─── 2. 第 2 层 ParameterFiller（零 LLM 零幻觉）测试 ────────────────────────


def test_parameter_filler_deterministic_formatting_and_missing_placeholders():
    loader = TemplateLoader()
    filler = ParameterFiller()
    tpl = loader.load_template("public_tender")

    params = _sample_params()
    # 故意删除 payment_terms 与 packaging_requirements，验证零编造标记
    del params["payment_terms"]
    params["packaging_requirements"] = "   "

    sections, _ctx = filler.fill_sections(
        template_data=tpl,
        params=params,
        scoring_weights=_sample_weights(),
        qualifications=_sample_qualifications(),
    )
    by_key = {s["key"]: s for s in sections}

    # 确定性章节 01/02/04/06 必须 HIGH 且 ai_generated=False
    for det_key in ("01_招标公告", "02_投标人须知前附表", "04_合同主要条款", "06_投标文件格式要求"):
        assert by_key[det_key]["confidence"] == "HIGH"
        assert by_key[det_key]["ai_generated"] is False
        assert "{{" not in by_key[det_key]["content"]

    # 精确格式化：金额千分位+两位小数，保证金 0 显式标明不收取，缺省项标【待补充：xxx】
    ch01 = by_key["01_招标公告"]["content"]
    ch02 = by_key["02_投标人须知前附表"]["content"]
    ch04 = by_key["04_合同主要条款"]["content"]

    assert "6,300,000.00 元" in ch01
    assert "0.00 元（本项目不收取保证金）" in ch01
    assert "HNZB-2026-0630" in ch02
    assert "60天" in ch04
    assert "12个月" in ch04
    assert "【待补充：付款方式与条件】" in ch02
    assert "【待补充：包装与运输要求】" in ch04
    assert "价格分 30 分；技术分 50 分；商务分 20 分（合计 100 分）" in ch02
    assert "1. 具有独立承担民事责任的能力" in ch01


# ─── 3. 第 3 层 ClauseGenerator（Mock + 降级）测试 ──────────────────────────


def test_clause_generator_parallel_mock_and_trust_env_false(monkeypatch):
    loader = TemplateLoader()
    filler = ParameterFiller()
    tpl = loader.load_template("public_tender")
    params = _sample_params()
    sections, ctx = filler.fill_sections(tpl, params, _sample_weights(), _sample_qualifications())

    captured_calls = []

    class FakeResponse:
        def __init__(self, content, pt, ct):
            self._content = content
            self._pt = pt
            self._ct = ct

        def raise_for_status(self):
            return None

        def json(self):
            return {
                "choices": [{"message": {"content": self._content}}],
                "usage": {"prompt_tokens": self._pt, "completion_tokens": self._ct},
            }

    class FakeAsyncClient:
        def __init__(self, **kwargs):
            captured_calls.append({"client_kwargs": kwargs})

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, json=None, headers=None):
            user_msg = json["messages"][1]["content"]
            captured_calls.append({"url": url, "user_msg": user_msg})
            if "价格分计算公式" in user_msg:
                md = (
                    "| 评审大类 | 评分细项 | 分值 | 评分标准 |\n"
                    "| --- | --- | --- | --- |\n"
                    "| 价格分 | 报价得分 | 30 | 低价优先法 |\n"
                    "| 技术分 | 核心性能 | 50 | 逐项核验 |\n"
                    "| 商务分 | 售后保障 | 20 | 质保响应 |"
                )
                return FakeResponse(md, 200, 120)
            md = (
                "| 序号 | 参数类别 | 技术指标名称 | 技术规格要求 | 偏离要求 |\n"
                "| --- | --- | --- | --- | --- |\n"
                "| 1 | 探测器 | 有效视野 | ≥30cm×30cm 非晶硅平板探测器 | 满足或优于 |"
            )
            return FakeResponse(md, 180, 110)

    monkeypatch.setattr(Config, "DEEPSEEK_API_KEY", "sk-test-valid")
    monkeypatch.setattr(httpx, "AsyncClient", FakeAsyncClient)

    gen = ClauseGenerator()
    updated, usage = asyncio.run(
        gen.complete_sections(sections, tpl["meta"], ctx, params, _sample_weights(), _sample_qualifications())
    )
    by_key = {s["key"]: s for s in updated}

    # 验证 trust_env=False 被严格传递
    client_inits = [c["client_kwargs"] for c in captured_calls if "client_kwargs" in c]
    assert len(client_inits) == 2
    assert all(kw["trust_env"] is False for kw in client_inits)

    # 仅 03 与 05 被 AI 补全，其余确定性章节保持 HIGH / ai_generated=False
    assert by_key["01_招标公告"]["ai_generated"] is False
    assert by_key["02_投标人须知前附表"]["ai_generated"] is False
    assert by_key["04_合同主要条款"]["ai_generated"] is False
    assert by_key["06_投标文件格式要求"]["ai_generated"] is False

    assert by_key["03_评标办法"]["ai_generated"] is True
    assert by_key["03_评标办法"]["confidence"] == "MEDIUM"
    assert "低价优先法" in by_key["03_评标办法"]["content"]

    assert by_key["05_技术规格书"]["ai_generated"] is True
    assert by_key["05_技术规格书"]["confidence"] == "LOW"
    assert "【AI 建议草案，请专业人员逐项核实】" in by_key["05_技术规格书"]["content"]
    assert "非晶硅平板探测器" in by_key["05_技术规格书"]["content"]
    assert usage == {"prompt_tokens": 380, "completion_tokens": 230}


def test_clause_generator_graceful_degradation_when_api_key_missing(monkeypatch):
    loader = TemplateLoader()
    filler = ParameterFiller()
    tpl = loader.load_template("public_tender")
    params = _sample_params()
    sections, ctx = filler.fill_sections(tpl, params, _sample_weights(), _sample_qualifications())

    monkeypatch.setattr(Config, "DEEPSEEK_API_KEY", "")
    gen = ClauseGenerator()
    updated, usage = asyncio.run(
        gen.complete_sections(sections, tpl["meta"], ctx, params, _sample_weights(), _sample_qualifications())
    )
    by_key = {s["key"]: s for s in updated}

    assert usage == {"prompt_tokens": 0, "completion_tokens": 0}
    for k in ("03_评标办法", "05_技术规格书"):
        assert "{{" not in by_key[k]["content"]
        assert by_key[k]["ai_generated"] is False
        assert by_key[k]["warning"]
    assert "【AI 建议草案，请专业人员逐项核实】" in by_key["05_技术规格书"]["content"]


# ─── 4. 第 4 层 SelfAuditor（4 硬规则 + 3 软规则）测试 ─────────────────────


def _complete_sections():
    loader = TemplateLoader()
    filler = ParameterFiller()
    tpl = loader.load_template("public_tender")
    sections, _ = filler.fill_sections(tpl, _sample_params(), _sample_weights(), _sample_qualifications())
    for s in sections:
        s["content"] = s["content"].replace("{{ai_scoring_details}}", "评分细则占位").replace("{{ai_tech_specs}}", "参数占位")
    return sections


def test_self_auditor_hard_rules_all_pass_for_valid_tender():
    auditor = SelfAuditor()
    report = asyncio.run(
        auditor.audit(
            params=_sample_params(days_ahead=30),
            scoring_weights={"price": 30, "technical": 50, "commercial": 20},
            sections=_complete_sections(),
            run_soft_rules=False,
            template_id="public_tender",
        )
    )
    assert report["passed"] is True
    assert report["error_count"] == 0
    assert report["warning_count"] == 0
    assert report["issues"] == []


def test_self_auditor_catches_all_four_hard_rule_violations():
    auditor = SelfAuditor()
    bad_params = _sample_params()
    bad_params["deadline"] = (date.today() - timedelta(days=2)).isoformat()  # 过期截止日
    bad_params["budget_limit"] = 6300000
    bad_params["deposit"] = 200000  # > 6300000 * 2% = 126000

    # 缺第 4 章合同与第 5 章技术规格书
    incomplete_sections = [
        s for s in _complete_sections() if s["key"] not in ("04_合同主要条款", "05_技术规格书")
    ]

    report = asyncio.run(
        auditor.audit(
            params=bad_params,
            scoring_weights={"price": 30, "technical": 40, "commercial": 20},  # 合计 90 ≠ 100
            sections=incomplete_sections,
            run_soft_rules=False,
            template_id="public_tender",
        )
    )
    assert report["passed"] is False
    assert report["error_count"] == 4
    rules = {i["rule"]: i for i in report["issues"]}
    assert set(rules.keys()) == {
        "score_weights_sum",
        "date_chain",
        "deposit_cap",
        "required_chapters",
    }
    assert all(i["type"] == "hard" and i["severity"] == "error" for i in rules.values())
    assert "90" in rules["score_weights_sum"]["message"]
    assert "早于当前日期" in rules["date_chain"]["message"]
    assert "126,000.00" in rules["deposit_cap"]["message"]
    assert "合同条款" in rules["required_chapters"]["message"]
    assert "技术规格书" in rules["required_chapters"]["message"]


def test_self_auditor_public_tender_short_notice_period_warning():
    auditor = SelfAuditor()
    short_params = _sample_params(days_ahead=10)

    # 公开招标不足 20 天 → warning（但不阻塞 passed）
    rep_pub = asyncio.run(
        auditor.audit(
            params=short_params,
            scoring_weights=_sample_weights(),
            sections=_complete_sections(),
            run_soft_rules=False,
            template_id="public_tender",
        )
    )
    assert rep_pub["passed"] is True
    assert rep_pub["error_count"] == 0
    assert rep_pub["warning_count"] == 1
    assert rep_pub["issues"][0]["rule"] == "date_chain"
    assert rep_pub["issues"][0]["severity"] == "warning"
    assert "第二十四条" in rep_pub["issues"][0]["message"]

    # 竞争性谈判 10 天不触发公开招标 20 天警告
    rep_cn = asyncio.run(
        auditor.audit(
            params=short_params,
            scoring_weights=_sample_weights(),
            sections=_complete_sections(),
            run_soft_rules=False,
            template_id="competitive_negotiation",
        )
    )
    assert rep_cn["warning_count"] == 0


def test_self_auditor_soft_rules_single_call_json_and_degradation(monkeypatch):
    auditor = SelfAuditor()
    call_count = {"n": 0}

    async def fake_deepseek(**kwargs):
        call_count["n"] += 1
        assert kwargs.get("json_mode") is True
        payload = {
            "issues": [
                {
                    "rule": "cross_chapter_contradiction",
                    "severity": "error",
                    "chapter": "第二章 vs 第四章",
                    "message": "第二章供货期为60天，第四章合同条款为90天，存在跨章矛盾。",
                    "suggestion": "请统一各章节供货期为60天。",
                },
                {
                    "rule": "unknown_rule_should_be_ignored",
                    "severity": "error",
                    "chapter": "全文",
                    "message": "应被过滤",
                    "suggestion": "",
                },
            ]
        }
        return json.dumps(payload, ensure_ascii=False), {"prompt_tokens": 500, "completion_tokens": 80}

    monkeypatch.setattr(docgen_mod, "_call_deepseek_chat", fake_deepseek)
    report = asyncio.run(
        auditor.audit(
            params=_sample_params(days_ahead=30),
            scoring_weights=_sample_weights(),
            sections=_complete_sections(),
            run_soft_rules=True,
            template_id="public_tender",
        )
    )
    assert call_count["n"] == 1  # 3 条软规则严格合并为单次调用
    assert report["passed"] is False
    assert report["error_count"] == 1
    assert len(report["issues"]) == 1
    assert report["issues"][0]["rule"] == "cross_chapter_contradiction"
    assert report["issues"][0]["type"] == "soft"
    assert report["usage"] == {"prompt_tokens": 500, "completion_tokens": 80}

    # 模拟 LLM 超时 → 软规则优雅降级为 warning，绝不抛异常
    async def boom_deepseek(**kwargs):
        raise httpx.ReadTimeout("soft audit timeout")

    monkeypatch.setattr(docgen_mod, "_call_deepseek_chat", boom_deepseek)
    degraded = asyncio.run(
        auditor.audit(
            params=_sample_params(days_ahead=30),
            scoring_weights=_sample_weights(),
            sections=_complete_sections(),
            run_soft_rules=True,
            template_id="public_tender",
        )
    )
    assert degraded["passed"] is True
    assert degraded["error_count"] == 0
    assert degraded["warning_count"] == 1
    assert degraded["issues"][0]["rule"] == "soft_audit_unavailable"


# ─── 5. DocxExporter Word 导出合法性测试 ───────────────────────────────────


def test_docx_exporter_renders_headings_paragraphs_and_real_word_tables():
    exporter = DocxExporter()
    sections = _complete_sections()
    docx_bytes = exporter.export(
        title="河南省某三甲医院 DSA 采购项目公开招标文件",
        project_number="HNZB-2026-0630",
        sections=sections,
    )
    assert isinstance(docx_bytes, bytes) and len(docx_bytes) > 4000
    assert docx_bytes[:2] == b"PK"  # 标准 OOXML zip 魔数

    # 用 python-docx 读回校验段落、分章标题与真实 Word 表格
    doc = Document(io.BytesIO(docx_bytes))
    all_para_text = "\n".join(p.text for p in doc.paragraphs if p.text.strip())
    assert "河南省某三甲医院 DSA 采购项目公开招标文件" in all_para_text
    assert "项目编号：HNZB-2026-0630" in all_para_text
    assert "第一章 招标公告" in all_para_text
    assert "第二章 投标人须知前附表" in all_para_text
    assert "第四章 合同主要条款" in all_para_text
    assert "6,300,000.00 元" in all_para_text

    # 第二章与第六章的 Markdown 表格应自动转换为至少 2 张真实 Word Table
    assert len(doc.tables) >= 2
    first_table_text = "\n".join(
        cell.text for row in doc.tables[0].rows for cell in row.cells
    )
    assert "条款名称" in first_table_text
    assert "编列内容" in first_table_text
    assert "HNZB-2026-0630" in first_table_text


# ─── 6. FastAPI 4 个内部端点鉴权（401）与正常响应测试 ───────────────────────


@pytest.fixture()
def tender_api_client(monkeypatch):
    test_token = "pytest-secure-internal-token-2026"
    monkeypatch.setattr(Config, "INTERNAL_TOKEN", test_token)
    monkeypatch.setattr(Config, "DEEPSEEK_API_KEY", "")  # 测试中离线降级不触外网
    monkeypatch.setattr(Config, "PRELOAD_ON_STARTUP", False)

    import app.main as main_mod

    monkeypatch.setattr(main_mod, "_docgen_service", None)
    with TestClient(main_mod.app) as client:
        yield client, test_token


def test_tender_endpoints_require_internal_token_401(tender_api_client):
    client, _token = tender_api_client

    assert client.get("/api/tender/templates").status_code == 401
    assert client.post("/api/tender/generate", json={"template_id": "public_tender"}).status_code == 401
    assert client.post("/api/tender/audit", json={"sections": []}).status_code == 401
    assert client.post("/api/tender/export-docx", json={"sections": []}).status_code == 401

    # 错误令牌同样返回 401
    bad_hdr = {"X-Internal-Token": "invalid-token-123456"}
    assert client.get("/api/tender/templates", headers=bad_hdr).status_code == 401


def test_tender_endpoints_happy_path_and_400_guards(tender_api_client):
    client, token = tender_api_client
    headers = {"X-Internal-Token": token}

    # 1) GET /api/tender/templates
    r_tpl = client.get("/api/tender/templates", headers=headers)
    assert r_tpl.status_code == 200
    tpls = r_tpl.json()["templates"]
    assert [t["template_id"] for t in tpls] == list(ALLOWED_TEMPLATE_IDS)

    # 2) POST /api/tender/generate（非法路径穿越 template_id → 400）
    r_bad_tpl = client.post(
        "/api/tender/generate",
        headers=headers,
        json={"tender_id": 101, "template_id": "../prompts", "params": _sample_params()},
    )
    assert r_bad_tpl.status_code == 400

    # 3) POST /api/tender/generate（合法请求，优雅降级不 500）
    r_gen = client.post(
        "/api/tender/generate",
        headers=headers,
        json={
            "tender_id": 101,
            "template_id": "public_tender",
            "params": _sample_params(days_ahead=30),
            "scoring_weights": _sample_weights(),
            "qualifications": _sample_qualifications(),
            "run_audit": True,
            "run_soft_rules": False,
        },
    )
    assert r_gen.status_code == 200
    gen_data = r_gen.json()
    assert gen_data["tender_id"] == 101
    assert gen_data["template_id"] == "public_tender"
    assert len(gen_data["sections"]) == 6
    assert gen_data["audit"]["passed"] is True
    assert gen_data["audit"]["error_count"] == 0
    assert isinstance(gen_data["latency_ms"], int)

    # 4) POST /api/tender/audit
    r_audit = client.post(
        "/api/tender/audit",
        headers=headers,
        json={
            "tender_id": 101,
            "template_id": "public_tender",
            "params": {**_sample_params(days_ahead=30), "deposit": 200000},
            "scoring_weights": {"price": 30, "technical": 40, "commercial": 20},
            "sections": gen_data["sections"],
            "run_soft_rules": False,
        },
    )
    assert r_audit.status_code == 200
    audit_data = r_audit.json()
    assert audit_data["passed"] is False
    assert audit_data["error_count"] == 2
    assert {i["rule"] for i in audit_data["issues"]} == {"score_weights_sum", "deposit_cap"}

    # 5) POST /api/tender/export-docx（空 sections → 400；正常返回合法 .docx）
    r_empty_export = client.post(
        "/api/tender/export-docx",
        headers=headers,
        json={"title": "空标书", "project_number": "EMPTY-01", "sections": []},
    )
    assert r_empty_export.status_code == 400

    r_export = client.post(
        "/api/tender/export-docx",
        headers=headers,
        json={
            "title": "医学装备公开招标文件",
            "project_number": "HNZB-2026-0630",
            "sections": gen_data["sections"],
        },
    )
    assert r_export.status_code == 200
    assert (
        r_export.headers["content-type"]
        == "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    )
    exported_doc = Document(io.BytesIO(r_export.content))
    assert len(exported_doc.tables) >= 2
    assert any("医学装备公开招标文件" in p.text for p in exported_doc.paragraphs)
