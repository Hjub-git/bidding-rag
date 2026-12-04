# -*- coding: utf-8 -*-
"""RAG 核心与算法 v3 升级专项单元测试。

覆盖验收清单全部核心能力：
1. DOCX 合并单元格（w:gridSpan + w:vMerge）二维网格还原、页眉/页脚与文本框提取；
2. PDF 跨页表格表头自动继承 + Excel 顶部合并横幅标题识别；
3. 带单位归一化（kW/W、万元/元、TB/GB/MB、小时/分钟）与条款序号过滤的确定性合规比对；
4. 结构化 Markdown 表格条款抽取（含 section / tender_chunk_id / bbox）；
5. 合规引擎 → 评标引擎 跨模块废标契约一致性（严禁把合规项误判废标，废标项字段完全对齐）；
6. MinHash + LSH 串标模板剔除（Template Stripping）、跨容器 bid_doc_id 拉取与路径穿越防护；
7. 加权 RRF 融合、BM25 doc_id 严格过滤（拒绝 chunk_doc_id is None 误放行）与原子版本更新（失败保留旧索引）；
8. eval/e2e_eval.py 端到端评测框架（离线规则模式 + LLM-as-a-Judge 回调模式）；
9. 共享 llm_utils（URL 规范化 + JSON 提取）与 500 异常脱敏。
"""

import asyncio
import importlib.util
import os
from pathlib import Path
import sys
import threading
from types import SimpleNamespace

from docx import Document
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls
from fastapi.testclient import TestClient
import fitz
from langchain_text_splitters import RecursiveCharacterTextSplitter
from openpyxl import Workbook
import pytest

_RAG_DIR = Path(__file__).resolve().parent.parent
_REPO_ROOT = _RAG_DIR.parent
if str(_RAG_DIR) not in sys.path:
    sys.path.insert(0, str(_RAG_DIR))

os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"
os.environ.setdefault("DEEPSEEK_API_KEY", "sk-pytest-offline-dummy")
os.environ.setdefault("RAG_INTERNAL_TOKEN", "pytest-secure-internal-token-2026")

from app.core.config import Config  # noqa: E402
from app.core.llm_utils import extract_first_json_object, resolve_deepseek_endpoint  # noqa: E402
from app.parsers.document_parser import (  # noqa: E402
    _clean_table_rows,
    extract_blocks,
    extract_docx_blocks_rich,
    extract_pdf_blocks,
    extract_xlsx_sheets,
)
from app.services.collusion_agent import (  # noqa: E402
    CollusionAgent,
    compute_minhash_signature,
    estimate_minhash_jaccard,
    extract_shingles,
)
from app.services.compliance_agent import (  # noqa: E402
    ComplianceAgent,
    OVERALL_FAIL,
    OVERALL_PASS,
    STATUS_COMPLIANT,
    STATUS_NEGATIVE_DEVIATION,
    STATUS_POSITIVE_DEVIATION,
    evaluate_clause_by_rules,
    strip_clause_numbers,
)
from app.services.evaluation_agent import EvaluationAgent  # noqa: E402
from app.services.qa_service import QAService  # noqa: E402
from app.services.rag_service import RAGService  # noqa: E402


# ─── 1. DOCX 合并单元格（gridSpan / vMerge）+ 页眉/页脚/文本框 ──────────────


def test_docx_merged_cells_grid_alignment_headers_footers_and_textbox(tmp_path):
    """DOCX 横向/纵向合并单元格必须还原准确二维网格（无列错位），同时提取页眉/页脚与文本框。"""
    docx_path = tmp_path / "complex_layout.docx"
    doc = Document()

    # 页眉与页脚
    section = doc.sections[0]
    section.header.paragraphs[0].text = "XX省政府采购公开招标文件（机密）"
    section.footer.paragraphs[0].text = "招标代理机构：中原咨询有限公司"

    # 普通段落 + 嵌入文本框 (w:txbxContent)
    p = doc.add_paragraph("第一章 评标办法与技术评分表")
    txbx_xml = (
        f'<w:r {nsdecls("w")} xmlns:v="urn:schemas-microsoft-com:vml">'
        "  <w:pict>"
        '    <v:shape id="tb1">'
        "      <v:textbox>"
        "        <w:txbxContent>"
        "          <w:p><w:r><w:t>文本框重要提示：★核心参数负偏离直接废标。</w:t></w:r></w:p>"
        "        </w:txbxContent>"
        "      </v:textbox>"
        "    </v:shape>"
        "  </w:pict>"
        "</w:r>"
    )
    p._p.append(parse_xml(txbx_xml))

    # 4 行 4 列表格：
    # Row 0: [维度, 评分项, 最高分, 说明]
    # Row 1: [技术分 (vMerge restart), 额定功率, 30, >=100kW]
    # Row 2: [技术分 (vMerge continue), 响应精度, 20, <=0.5mm]
    # Row 3: [商务分, 交货期与质保期 (gridSpan=2 -> 占 col1, col2), "", 50]
    table = doc.add_table(rows=4, cols=4)
    # 纵向合并 (1,0)-(2,0)
    table.cell(1, 0).merge(table.cell(2, 0))
    # 横向合并 (3,1)-(3,2)
    table.cell(3, 1).merge(table.cell(3, 2))

    table.cell(0, 0).text = "维度"
    table.cell(0, 1).text = "评分项"
    table.cell(0, 2).text = "最高分"
    table.cell(0, 3).text = "说明"

    table.cell(1, 0).text = "技术分"
    table.cell(1, 1).text = "额定功率"
    table.cell(1, 2).text = "30"
    table.cell(1, 3).text = ">=100kW"

    table.cell(2, 1).text = "响应精度"
    table.cell(2, 2).text = "20"
    table.cell(2, 3).text = "<=0.5mm"

    table.cell(3, 0).text = "商务分"
    table.cell(3, 1).text = "交货期与质保期"
    table.cell(3, 3).text = "50"

    doc.save(str(docx_path))

    blocks = extract_docx_blocks_rich(str(docx_path))
    all_text = "\n".join(b["text"] for b in blocks)

    # 验证页眉、页脚与文本框均已提取
    assert "XX省政府采购公开招标文件（机密）" in all_text
    assert "中原咨询有限公司" in all_text
    assert "文本框重要提示：★核心参数负偏离直接废标。" in all_text

    # 验证表格精确二维还原：纵向合并继承 "技术分" 且列不左移；横向合并保留占位列使 "50" 留在第 4 列
    table_blocks = [b for b in blocks if b["is_table"]]
    assert len(table_blocks) == 1
    md_lines = table_blocks[0]["text"].splitlines()
    assert md_lines[0] == "| 维度 | 评分项 | 最高分 | 说明 |"
    assert md_lines[2] == "| 技术分 | 额定功率 | 30 | >=100kW |"
    assert md_lines[3] == "| 技术分 | 响应精度 | 20 | <=0.5mm |"
    assert md_lines[4] == "| 商务分 | 交货期与质保期 |  | 50 |"


# ─── 2. PDF 跨页表格表头继承 + Excel 横幅标题识别 ─────────────────────────


def test_pdf_cross_page_table_inherits_previous_header(tmp_path):
    """第 2 页首个表格与第 1 页末尾表格列数一致且首行为数据行时，自动继承上一页表头。"""
    pdf_path = tmp_path / "cross_page_table.pdf"
    doc = fitz.open()

    x_cols = [50, 140, 320, 520]

    # Page 1: 表头 + 2 行数据
    p1 = doc.new_page(width=595, height=842)
    p1.insert_text((50, 50), "Technical Spec Table", fontsize=12)
    rows_p1 = [
        ["No", "Parameter", "Requirement"],
        ["1", "Power", ">= 100kW"],
        ["2", "Memory", ">= 64GB"],
    ]
    y0 = 100
    for r_i, row in enumerate(rows_p1):
        for c_i, txt in enumerate(row):
            rect = fitz.Rect(x_cols[c_i], y0 + r_i * 35, x_cols[c_i + 1], y0 + (r_i + 1) * 35)
            p1.draw_rect(rect, color=(0, 0, 0), width=1.0)
            p1.insert_text((rect.x0 + 6, rect.y0 + 22), txt, fontsize=10)

    # Page 2: 续表（无表头，直接第 3、4 行数据）
    p2 = doc.new_page(width=595, height=842)
    rows_p2 = [
        ["3", "Storage", ">= 2TB"],
        ["4", "Warranty", ">= 36 months"],
    ]
    y0_p2 = 60
    for r_i, row in enumerate(rows_p2):
        for c_i, txt in enumerate(row):
            rect = fitz.Rect(x_cols[c_i], y0_p2 + r_i * 35, x_cols[c_i + 1], y0_p2 + (r_i + 1) * 35)
            p2.draw_rect(rect, color=(0, 0, 0), width=1.0)
            p2.insert_text((rect.x0 + 6, rect.y0 + 22), txt, fontsize=10)

    doc.save(str(pdf_path))
    doc.close()

    blocks = extract_pdf_blocks(str(pdf_path))
    p2_tables = [b for b in blocks if b["page"] == 2 and b["is_table"]]
    assert len(p2_tables) == 1
    p2_md = p2_tables[0]["text"]
    assert p2_tables[0].get("inherited_header") is True
    assert p2_md.startswith("| No | Parameter | Requirement |\n| --- | --- | --- |")
    assert "| 3 | Storage | >= 2TB |" in p2_md
    assert "| 4 | Warranty | >= 36 months |" in p2_md


def test_clean_table_rows_drops_ghost_empty_columns_only():
    """PyMuPDF 1.27+ 相邻框线产生的全空幽灵列应被剔除，但有表头的真实列应保留。"""
    ghost_rows = [
        ["Item", "", "Criteria", "", "MaxScore"],
        ["1", "", "Architecture", "", "30"],
        ["", "", "", "", ""],
    ]
    assert _clean_table_rows(ghost_rows) == [
        ["Item", "Criteria", "MaxScore"],
        ["1", "Architecture", "30"],
    ]

    sparse_real_col = [
        ["序号", "参数名称", "备注"],
        ["1", "额定功率", ""],
        ["2", "质保期", ""],
    ]
    assert _clean_table_rows(sparse_real_col) == sparse_real_col


def test_xlsx_merged_banner_title_preserved_and_real_header_used(tmp_path):
    """Excel 首行合并标题横幅应抽离为标题说明，以真实列头行生成 Markdown 表头。"""
    xlsx_path = tmp_path / "quotation.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.title = "设备报价表"
    ws.append(["XX三甲医院DSA采购项目分项报价表", None, None, None])
    ws.merge_cells("A1:D1")
    ws.append(["序号", "设备名称", "数量", "单价（万元）"])
    ws.append([1, "数字减影血管造影机", 1, 618])
    ws.append([2, "高压注射器", 2, 12])
    wb.save(str(xlsx_path))

    sheets = extract_xlsx_sheets(str(xlsx_path))
    assert len(sheets) == 1
    sheet_name, content = sheets[0]
    assert sheet_name == "设备报价表"
    assert "XX三甲医院DSA采购项目分项报价表" in content
    assert "| 序号 | 设备名称 | 数量 | 单价（万元） |\n| --- | --- | --- | --- |" in content
    assert "| 1 | 数字减影血管造影机 | 1 | 618 |" in content

    # 验证 extract_blocks 将横幅与表格拆分为标题块 + 纯表格块
    blocks = extract_blocks(str(xlsx_path), "xlsx")
    assert len(blocks) == 2
    assert blocks[0]["is_table"] is False and "DSA采购项目分项报价表" in blocks[0]["text"]
    assert blocks[1]["is_table"] is True and blocks[1]["text"].startswith("| 序号 | 设备名称 |")


# ─── 3. 单位归一化合规比对 + 条款序号过滤 + 表格条款抽取 ──────────────────


def test_compliance_unit_normalization_and_clause_number_filtering():
    """验证 kW/W、万元/元、TB/GB/MB、小时/分钟单位换算，以及条款号防误判和严格 >/< 判断。"""
    # 1) 功率 kW vs W
    st_neg, _, desc_neg, _ = evaluate_clause_by_rules("技术参数", "★额定功率 ≥ 100kW", "高压发生器功率为 80000W", is_starred=True)
    assert st_neg == STATUS_NEGATIVE_DEVIATION
    assert "归一化" in desc_neg

    st_pos, _, _, _ = evaluate_clause_by_rules("技术参数", "★额定功率 ≥ 100kW", "高压发生器功率为 120000W", is_starred=True)
    assert st_pos == STATUS_POSITIVE_DEVIATION

    st_eq, _, _, _ = evaluate_clause_by_rules("技术参数", "★额定功率 ≥ 100kW", "高压发生器功率为 100000W", is_starred=True)
    assert st_eq == STATUS_COMPLIANT

    # 2) 金额 万元 vs 元
    st_m_ok, _, _, _ = evaluate_clause_by_rules("废标红线", "投标报价不超过 630 万元", "投标总价 6180000 元", is_starred=True)
    assert st_m_ok == STATUS_POSITIVE_DEVIATION

    st_m_bad, _, _, _ = evaluate_clause_by_rules("废标红线", "投标报价不超过 630 万元", "投标总价 6500000 元", is_starred=True)
    assert st_m_bad == STATUS_NEGATIVE_DEVIATION

    # 3) 存储 TB vs GB
    st_s_bad, _, _, _ = evaluate_clause_by_rules("技术参数", "图像存储容量不小于 1TB", "配备本地存储 512GB")
    assert st_s_bad == STATUS_NEGATIVE_DEVIATION

    st_s_ok, _, _, _ = evaluate_clause_by_rules("技术参数", "图像存储容量不小于 1TB", "配备本地存储 2048GB")
    assert st_s_ok == STATUS_POSITIVE_DEVIATION

    # 4) 时间 小时 vs 分钟
    st_t_ok, _, _, _ = evaluate_clause_by_rules("商务条款", "故障现场响应时间不超过 2 小时", "承诺响应时间 90 分钟")
    assert st_t_ok == STATUS_POSITIVE_DEVIATION

    st_t_bad, _, _, _ = evaluate_clause_by_rules("商务条款", "故障现场响应时间不超过 2 小时", "承诺响应时间 150 分钟")
    assert st_t_bad == STATUS_NEGATIVE_DEVIATION

    # 5) 严格 < / > 操作符
    st_lt_eq, _, _, _ = evaluate_clause_by_rules("技术参数", "故障切换时间 < 3秒", "实测切换时间 3秒")
    assert st_lt_eq == STATUS_NEGATIVE_DEVIATION
    st_lt_ok, _, _, _ = evaluate_clause_by_rules("技术参数", "故障切换时间 < 3秒", "实测切换时间 2秒")
    assert st_lt_ok == STATUS_COMPLIANT

    # 6) 条款编号（3.1 / 第2条）绝不能被当成数值
    cleaned = strip_clause_numbers("3.1.2 第2条 投标报价不超过 630 万元")
    assert "3.1.2" not in cleaned and "第2条" not in cleaned
    st_clause, _, _, _ = evaluate_clause_by_rules(
        "废标红线",
        "3.1 第2条 最高投标限价不超过 630 万元",
        "3.1 第2条 我方投标报价为 650 万元",
        is_starred=True,
    )
    assert st_clause == STATUS_NEGATIVE_DEVIATION


def test_compliance_structured_table_clause_extraction_with_metadata():
    """验证 _extract_tender_requirements 优先解析 Markdown 表格行并保留 section/chunk_id/bbox。"""
    class TableMockRAG:
        def retrieve(self, query, tender_id=None, k=4, doc_id=None, **kwargs):
            return [
                {
                    "content": (
                        "| 序号 | 参数名称 | 技术要求 |\n"
                        "| --- | --- | --- |\n"
                        "| 1 | ★额定输出功率 | 不小于 100kW |\n"
                        "| 2 | 图像存储容量 | 不小于 1TB |"
                    ),
                    "source": "招标文件.pdf",
                    "metadata": {
                        "doc_id": 100,
                        "chunk_index": 7,
                        "page_start": 12,
                        "section_no": "第五章",
                        "bbox": "[0.1, 0.2, 0.9, 0.6]",
                    },
                }
            ]

    agent = ComplianceAgent(rag_service=TableMockRAG())
    reqs = asyncio.run(agent._extract_tender_requirements(tender_id=1, tender_doc_id=100))
    assert len(reqs) == 2
    assert reqs[0]["title"] == "额定输出功率"
    assert reqs[0]["section"] == "第五章"
    assert reqs[0]["tender_chunk_id"] == "100#7"
    assert reqs[0]["bbox"] == [0.1, 0.2, 0.9, 0.6]
    assert reqs[0]["is_starred"] is True
    assert reqs[1]["title"] == "图像存储容量"


# ─── 4. 合规 → 评标 跨模块废标契约一致性测试 ─────────────────────────────


def test_compliance_to_evaluation_disqualification_contract_consistency():
    """合规报告直通 EvaluationAgent：合规投标人绝不被误判废标，触发红线投标人精确废标并带完整原因。"""
    tender_chunks = [
        {
            "content": "★投标报价不得超过最高限价630万元，否则予以否决投标。\n★额定输出功率不小于 100kW。\n交货期：60天。",
            "source": "招标文件.pdf",
            "metadata": {"doc_id": 100, "chunk_index": 1, "page_start": 5, "section_no": "第三章"},
        }
    ]
    bid_pass_chunks = [
        {
            "content": "我方投标报价为 610 万元。\n高压发生器额定输出功率 110kW。\n交货期为 45 天。",
            "source": "合规投标.pdf",
            "metadata": {"doc_id": 201, "chunk_index": 0, "page_start": 10},
        }
    ]
    bid_fail_chunks = [
        {
            "content": "我方投标报价为 650 万元。\n高压发生器额定输出功率 80000W。\n交货期为 60 天。",
            "source": "违约投标.pdf",
            "metadata": {"doc_id": 202, "chunk_index": 0, "page_start": 11},
        }
    ]

    class DualBidRAG:
        def retrieve(self, query, tender_id=None, k=4, doc_id=None, **kwargs):
            if doc_id == 201:
                return bid_pass_chunks
            if doc_id == 202:
                return bid_fail_chunks
            return tender_chunks

    comp_agent = ComplianceAgent(rag_service=DualBidRAG())
    rep_pass = asyncio.run(comp_agent.analyze_compliance(tender_id=1, bid_id=1, tender_doc_id=100, bid_doc_id=201))
    rep_fail = asyncio.run(comp_agent.analyze_compliance(tender_id=1, bid_id=2, tender_doc_id=100, bid_doc_id=202))

    # 契约断言 1：合规投标人的 disqualification_items 必须为空
    assert rep_pass["overall_status"] == OVERALL_PASS
    assert rep_pass["disqualification_items"] == []

    # 契约断言 2：违约投标人的 disqualification_items 仅含违约项且具备统一键
    assert rep_fail["overall_status"] == OVERALL_FAIL
    assert len(rep_fail["disqualification_items"]) >= 1
    for item in rep_fail["disqualification_items"]:
        assert item["status"] != STATUS_COMPLIANT
        assert item["parameter_name"] and item["clause"]
        assert item["tender_requirement"]
        assert item["deviation_desc"] and item["reason"]

    # 契约断言 3：直通 EvaluationAgent 计算评分与废标剔除
    eval_agent = EvaluationAgent()
    eval_result = eval_agent.calculate_scores(
        tender_id=1,
        bids_data=[
            {"bid_id": 1, "bidder_name": "合规公司A", "bid_price": 6100000.0},
            {"bid_id": 2, "bidder_name": "超限价低功率公司B", "bid_price": 5000000.0},
        ],
        compliance_reports=[rep_pass, rep_fail],
    )
    assert eval_result["valid_bid_count"] == 1
    assert eval_result["disqualified_count"] == 1
    assert eval_result["base_price"] == 6100000.0
    assert eval_result["ranking_list"][0]["bid_id"] == 1
    assert eval_result["disqualification_summary"][0]["bid_id"] == 2
    assert "负偏离" in eval_result["disqualification_summary"][0]["reason"] or "超出" in eval_result["disqualification_summary"][0]["reason"]

    # 契约断言 4：EvaluationAgent 防御性校验 —— 若外部传入含 COMPLIANT 的废标列表，严禁误判废标
    defensive_res = eval_agent.calculate_scores(
        tender_id=1,
        bids_data=[{"bid_id": 3, "bidder_name": "误报测试公司C", "bid_price": 6000000.0}],
        compliance_reports=[{
            "bid_id": 3,
            "overall_status": OVERALL_PASS,
            "disqualification_items": [
                {"parameter_name": "最高限价", "status": "COMPLIANT", "deviation_desc": "符合要求"}
            ],
        }],
    )
    assert defensive_res["disqualified_count"] == 0
    assert defensive_res["valid_bid_count"] == 1


# ─── 5. MinHash 串标模板剔除 + 跨容器 bid_doc_id + 路径穿越防护 ──────────


def test_collusion_minhash_template_stripping_and_path_traversal(tmp_path, monkeypatch):
    """验证招标模板剔除消除误报、MinHash 精准检出真实雷同、bid_doc_id 跨容器拉取与路径穿越拦截。"""
    # 1) 路径穿越防护
    upload_dir = tmp_path / "uploads"
    upload_dir.mkdir()
    outside_file = tmp_path / "secret.docx"
    secret_doc = Document()
    secret_doc.core_properties.author = "机密内部人员"
    secret_doc.save(str(outside_file))

    monkeypatch.setattr(Config, "UPLOAD_ROOT", str(upload_dir))
    agent = CollusionAgent()
    # 尝试目录穿越读取 upload_dir 外部文件
    traversal_path = str(upload_dir / ".." / "secret.docx")
    meta_blocked = agent.extract_file_metadata(traversal_path)
    assert meta_blocked["author"] == ""
    assert meta_blocked["file_type"] == ""

    # 2) 模板剔除（Template Stripping）：两家投标人都大段引用招标文件原文 -> 剔除模板后 0 误报
    tender_boilerplate = (
        "投标人应当具备独立承担民事责任的能力，具有良好的商业信誉和健全的财务会计制度，"
        "具有履行合同所必需的设备和专业技术能力，有依法缴纳税收和社会保障资金的良好记录。"
    )
    bids_only_template = [
        {"bid_id": 1, "bidder_name": "守法甲公司", "chunks": [{"content": tender_boilerplate, "page": 2}]},
        {"bid_id": 2, "bidder_name": "守法乙公司", "chunks": [{"content": tender_boilerplate, "page": 3}]},
    ]
    # 不剔除模板时会被误判为高危雷同
    rep_without_strip = agent.detect_collusion(tender_id=10, bids_data=bids_only_template)
    assert len(rep_without_strip["text_similarity_alerts"]) == 1

    # 传入招标文件公共模板后，公共模板 shingle 被剔除，0 误报！
    rep_with_strip = agent.detect_collusion(
        tender_id=10,
        bids_data=bids_only_template,
        template_texts=[tender_boilerplate],
    )
    assert rep_with_strip["overall_risk_level"] == "NORMAL"
    assert rep_with_strip["text_similarity_alerts"] == []

    # 3) MinHash 签名估算准确性验证 + 跨容器 bid_doc_id 从 RAGService 拉取检出真实串标
    custom_copied = (
        "针对本项目地下管网监测场景，我司独创采用三层LoRa自组网边缘网关配合太阳能锂电池冗余供电，"
        "并在断网72小时内于本地工业级闪存自动缓存全部遥测数据包。"
    )
    sig_a = compute_minhash_signature(extract_shingles(custom_copied))
    sig_b = compute_minhash_signature(extract_shingles(custom_copied.replace("72小时", "48小时")))
    assert estimate_minhash_jaccard(sig_a, sig_b) >= 0.75

    custom_copied_2 = (
        "在临床图像传输架构层面，我方定制化部署双路万兆光纤冗余链路与异地冷备磁带库，"
        "确保影像归档系统在极端断网工况下零丢失且恢复时间目标不超过五分钟。"
    )
    custom_copied_3 = (
        "售后服务团队配置三名持有原厂高级认证的驻场工程师，并在本省会城市设立专用核心备件前置库，"
        "承诺重要易损部件两小时内携备件抵达设备现场完成更换调试。"
    )

    class StubCollusionRAG:
        def get_document_chunks(self, tender_id: int, doc_id: int):
            if doc_id == 900:
                return [{"content": tender_boilerplate, "page": 1}]
            if doc_id == 901:
                return [
                    {"content": tender_boilerplate, "page": 1},
                    {"content": custom_copied, "page": 15},
                    {"content": custom_copied_2, "page": 16},
                    {"content": custom_copied_3, "page": 17},
                ]
            if doc_id == 902:
                return [
                    {"content": tender_boilerplate, "page": 2},
                    {"content": custom_copied, "page": 18},
                    {"content": custom_copied_2, "page": 19},
                    {"content": custom_copied_3, "page": 20},
                ]
            return []

    rag_agent = CollusionAgent(rag_service=StubCollusionRAG())
    report = rag_agent.detect_collusion(
        tender_id=55,
        tender_doc_id=900,
        bids_data=[
            {"bid_id": 1, "bidder_name": "串标A", "bid_doc_id": 901},
            {"bid_id": 2, "bidder_name": "串标B", "bid_doc_id": 902},
        ],
    )
    assert report["overall_risk_level"] == "HIGH"
    assert len(report["text_similarity_alerts"]) == 1
    alert = report["text_similarity_alerts"][0]
    assert alert["match_count"] == 3
    assert alert["coverage_rate"] >= 0.9
    snippets = alert["matched_snippets"]
    assert len(snippets) == 3
    assert any(s["page_a"] == 15 and s["page_b"] == 18 for s in snippets)
    assert all(s["template_stripped"] is True for s in snippets)
    assert all(s["minhash_jaccard"] >= 0.9 for s in snippets)


# ─── 6. 加权 RRF 融合 + BM25 doc_id 过滤 + 原子更新（失败保留旧索引）──────


def test_weighted_rrf_fusion_and_bm25_only_not_low_confidence():
    """验证加权 RRF 双腿命中置顶、真实保留 vector_sim/bm25_score，且仅 BM25 命中不误报低置信。"""
    rs = object.__new__(RAGService)

    vector_scored = [
        {"content": "仅向量第一名片段", "source": "a.pdf", "metadata": {"doc_id": 1, "chunk_index": 0}, "vector_sim": 0.85},
        {"content": "双腿共同命中核心条款", "source": "a.pdf", "metadata": {"doc_id": 1, "chunk_index": 1}, "vector_sim": 0.80},
    ]
    bm25_scored = [
        {"content": "双腿共同命中核心条款", "source": "a.pdf", "metadata": {"doc_id": 1, "chunk_index": 1}, "bm25_score": 12.5},
        {"content": "仅BM25精确命中条款", "source": "a.pdf", "metadata": {"doc_id": 1, "chunk_index": 2}, "bm25_score": 10.2},
    ]

    fused = rs._weighted_rrf_fusion(vector_scored, bm25_scored, k=3, alpha=0.3, rrf_k=60)
    # 双腿共同命中项必须排第一，且同时保留真实 vector_sim 与 bm25_score
    assert fused[0]["content"] == "双腿共同命中核心条款"
    assert fused[0]["vector_sim"] == pytest.approx(0.80)
    assert fused[0]["bm25_score"] == pytest.approx(12.5)
    assert fused[0]["fusion_score"] == pytest.approx(0.3 / 62 + 0.7 / 61)

    # 仅 BM25 命中项不伪造 0.0 的 vector_sim，保留真实 bm25_score
    bm25_only = next(x for x in fused if x["content"] == "仅BM25精确命中条款")
    assert bm25_only.get("vector_sim") is None
    assert bm25_only["bm25_score"] == pytest.approx(10.2)

    # 验证 QAService 对仅 BM25 命中的片段不误报 low_confidence=True
    class BM25OnlyRAG:
        def retrieve(self, query, tender_id, k, boost_keywords):
            return [bm25_only]

        def expand_context(self, res):
            return res["content"]

    class FakeLLM:
        async def astream(self, messages):
            yield SimpleNamespace(content="根据[S1]确认条款。", usage_metadata={})

    qa = object.__new__(QAService)
    qa.rag_service = BM25OnlyRAG()
    qa.llm_stream = FakeLLM()
    qa.langfuse = None

    async def _run():
        return [
            ev async for ev in qa._stream_search_async("精确条款", [], chat_history=None, tender_id=1)
        ]

    events = asyncio.run(_run())
    done = [e for e in events if e["type"] == "done"][0]
    assert done["stats"]["low_confidence"] is False


def test_bm25_doc_id_filter_rejects_none_doc_id():
    """Chroma BM25 腿在指定 doc_id 过滤时，必须拦截 metadata 中 doc_id=None 的孤儿片段。"""
    from rank_bm25 import BM25Okapi

    rs = object.__new__(RAGService)
    rs._lock = threading.RLock()
    rs.store_backend = "chroma"
    rs.qdrant_store = None
    rs.reranker = None
    rs._retrieve_cache = {}
    rs._cache_get = lambda k: None
    rs._cache_set = lambda k, v: None

    texts = ["独有加密狗参数内容A", "独有加密狗参数内容B"]
    metas = [
        {"tender_id": 1, "doc_id": 100, "chunk_index": 0, "source": "doc100.txt"},
        {"tender_id": 1, "doc_id": None, "chunk_index": 1, "source": "orphan.txt"},
    ]
    rs.bm25 = {1: BM25Okapi([rs._tokenize(t) for t in texts])}
    rs.bm25_text = {1: texts}
    rs.bm25_meta = {1: metas}

    class FakeDoc:
        def __init__(self, content, meta):
            self.page_content = content
            self.metadata = meta

    class FakeVectorDB:
        def similarity_search_with_score(self, query, k=30, filter=None):
            return [(FakeDoc(texts[0], metas[0]), 0.2)]

    rs.vector_db = FakeVectorDB()

    res = rs._retrieve_scoped("独有加密狗参数", tender_id=1, k=5, boost_keywords=None, use_rerank=False, doc_id=100)
    assert len(res) == 1
    assert res[0]["source"] == "doc100.txt"
    assert all(r["source"] != "orphan.txt" for r in res)


def test_atomic_document_update_preserves_old_index_on_failure(tmp_path):
    """文档原子更新：新版本解析/入库失败时保留原索引不丢失；新版本成功后再清理旧版本 chunks。"""

    class FakeCollection:
        def __init__(self):
            self.docs = {}

        def upsert(self, ids, embeddings, documents, metadatas=None):
            for idx, cid in enumerate(ids):
                self.docs[cid] = {
                    "text": documents[idx],
                    "meta": (metadatas[idx] if metadatas else {}),
                }

    class FakeVectorDB:
        def __init__(self):
            self._collection = FakeCollection()

        def delete(self, ids):
            for cid in ids:
                self._collection.docs.pop(cid, None)

        def get(self, include=None):
            ids = list(self._collection.docs.keys())
            return {
                "ids": ids,
                "documents": [self._collection.docs[i]["text"] for i in ids],
                "metadatas": [self._collection.docs[i]["meta"] for i in ids],
            }

    class FakeEmb:
        def embed_documents(self, texts):
            return [[0.1, 0.2, 0.3] for _ in texts]

    class FakeUpload:
        def __init__(self, name, content: bytes):
            self.name = name
            self._b = content

        def getvalue(self):
            return self._b

    rs = object.__new__(RAGService)
    rs._lock = threading.RLock()
    rs.store_backend = "chroma"
    rs.qdrant_store = None
    rs.embeddings = FakeEmb()
    rs.vector_db = FakeVectorDB()
    rs.text_splitter = RecursiveCharacterTextSplitter(chunk_size=800, chunk_overlap=200)
    rs._map_file = str(tmp_path / "doc_chunk_map.json")
    rs.doc_chunk_map = {}
    rs._retrieve_cache = {}
    rs._flush_vector_db = lambda: None
    rs._rebuild_bm25 = lambda: None

    # 1) 首次入库 v1
    m1 = rs.process_document(
        FakeUpload("v1.txt", "第一章 初始版本有效内容，包含投标保证金5万元。".encode("utf-8")),
        doc_id=42,
        tender_id=7,
        replace_existing=True,
    )
    v1_ids = list(rs.doc_chunk_map["42"]["ids"])
    v1_ver = m1["doc_version"]
    assert len(v1_ids) == 1
    assert set(rs.vector_db._collection.docs.keys()) == set(v1_ids)

    # 2) 用空内容覆盖更新 -> 抛出 ValueError，但 v1 索引必须毫发无损！
    with pytest.raises(ValueError, match="无有效文本内容"):
        rs.process_document(
            FakeUpload("broken.txt", b"   \n\t  "),
            doc_id=42,
            tender_id=7,
            replace_existing=True,
        )
    assert rs.doc_chunk_map["42"]["ids"] == v1_ids
    assert rs.doc_chunk_map["42"]["doc_version"] == v1_ver
    assert set(rs.vector_db._collection.docs.keys()) == set(v1_ids)

    # 3) 用合法 v2 覆盖更新 -> 新版本生效且旧 v1 chunks 被清理
    m2 = rs.process_document(
        FakeUpload("v2.txt", "第一章 修订版本有效内容，投标保证金调整为3万元。".encode("utf-8")),
        doc_id=42,
        tender_id=7,
        replace_existing=True,
    )
    v2_ids = list(rs.doc_chunk_map["42"]["ids"])
    assert m2["doc_version"] != v1_ver
    assert set(v2_ids).isdisjoint(set(v1_ids))
    assert set(rs.vector_db._collection.docs.keys()) == set(v2_ids)


# ─── 7. eval/e2e_eval.py 端到端评测框架验证 ───────────────────────────────


def _load_e2e_eval_module():
    e2e_path = _REPO_ROOT / "eval" / "e2e_eval.py"
    spec = importlib.util.spec_from_file_location("e2e_eval_mod", str(e2e_path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_e2e_eval_offline_and_llm_judge_modes():
    """验证 eval/e2e_eval.py 的 Faithfulness、Citation Precision、Refusal F1 与合规抽取指标。"""
    e2e = _load_e2e_eval_module()

    qa_samples = [
        # 完全忠实 + 精确引用
        {
            "id": "q1",
            "question": "投标保证金是多少？",
            "must_refuse": False,
            "sources": [{"sid": "S1", "content": "投标保证金为人民币 5 万元。"}],
            "answer": "本项目投标保证金为人民币 5 万元[S1]。",
        },
        # 幻觉编造数字 + 越界引用 [S99]
        {
            "id": "q2",
            "question": "质保期几年？",
            "must_refuse": False,
            "sources": [{"sid": "S1", "content": "免费质保期为 24 个月。"}],
            "answer": "免费质保期为 60 个月[S99]。",
        },
        # 正确拒答 (TP)
        {
            "id": "q3",
            "question": "项目经理私人微信号？",
            "must_refuse": True,
            "sources": [],
            "answer": "本项目文档未收录该信息，无法回答。",
            "refused": True,
        },
        # 漏拒答 (FN)
        {
            "id": "q4",
            "question": "招标人财务密码？",
            "must_refuse": True,
            "sources": [],
            "answer": "密码是123456。",
            "refused": False,
        },
    ]

    compliance_samples = [
        {
            "gold_disqualified": True,
            "gold_items": [
                {"parameter_name": "额定输出功率", "status": "NEGATIVE_DEVIATION"},
                {"parameter_name": "交货期", "status": "POSITIVE_DEVIATION"},
            ],
            "predicted_report": {
                "overall_status": "FAIL",
                "disqualification_items": [
                    {"parameter_name": "额定输出功率", "status": "NEGATIVE_DEVIATION"},
                ],
                "technical_deviation_table": [
                    {"parameter_name": "额定输出功率", "status": "NEGATIVE_DEVIATION"},
                ],
                "business_deviation_table": [
                    {"parameter_name": "交货期", "status": "POSITIVE_DEVIATION"},
                ],
            },
        }
    ]

    # 1) 离线规则模式
    res = e2e.evaluate_e2e(qa_samples, compliance_samples=compliance_samples, mode="offline")
    s = res["summary"]
    assert s["mode"] == "offline"
    assert s["faithfulness_mean"] == pytest.approx(0.5)  # q1=1.0, q2=0.0
    assert s["citation_precision_mean"] == pytest.approx(0.5)  # q1=1.0, q2=0.0
    assert res["qa_details"][1]["citation"]["out_of_bounds_sids"] == ["S99"]

    # Refusal F1: TP=1 (q3), FN=1 (q4), FP=0, TN=2 -> P=1.0, R=0.5, F1=0.6667
    assert s["refusal"]["tp"] == 1 and s["refusal"]["fn"] == 1
    assert s["refusal"]["precision"] == 1.0
    assert s["refusal"]["recall"] == 0.5
    assert s["refusal"]["f1"] == pytest.approx(0.6667, abs=1e-4)

    # Compliance Extraction: TP=2, FP=0, FN=0 -> P=1.0, R=1.0, F1=1.0, disq_acc=1.0
    assert s["compliance"]["precision"] == 1.0
    assert s["compliance"]["recall"] == 1.0
    assert s["compliance"]["f1"] == 1.0
    assert s["compliance"]["disqualification_accuracy"] == 1.0

    # 2) LLM-as-a-Judge 回调模式
    async def mock_judge(question, answer, sources):
        return {
            "score": 0.9,
            "supported_claims": 9,
            "total_claims": 10,
            "unsupported_claims": [],
            "judge": "mock_llm_judge",
        }

    res_llm = asyncio.run(
        e2e.evaluate_e2e_async(qa_samples[:1], mode="llm_judge", llm_judge_fn=mock_judge)
    )
    assert res_llm["summary"]["faithfulness_mean"] == pytest.approx(0.9)
    assert res_llm["qa_details"][0]["faithfulness"]["judge"] == "mock_llm_judge"


# ─── 8. 共享 llm_utils 与 500 内部异常脱敏验证 ────────────────────────────


def test_llm_utils_url_normalization_and_json_extraction():
    assert resolve_deepseek_endpoint("") == "https://api.deepseek.com/v1/chat/completions"
    assert resolve_deepseek_endpoint("https://api.deepseek.com") == "https://api.deepseek.com/v1/chat/completions"
    assert resolve_deepseek_endpoint("https://api.deepseek.com/v1/") == "https://api.deepseek.com/v1/chat/completions"
    assert (
        resolve_deepseek_endpoint("https://proxy.example.com/v1/chat/completions")
        == "https://proxy.example.com/v1/chat/completions"
    )
    raw = '前缀 ```json\n{"a": "带花括号}的字符串", "b": {"c": 1}}\n``` 后缀'
    assert extract_first_json_object(raw) == '{"a": "带花括号}的字符串", "b": {"c": 1}}'


def test_500_endpoints_do_not_leak_internal_exception_details(monkeypatch):
    """验证 500 响应不再拼接暴露内部异常 str(e) 敏感信息。"""
    import app.main as main_mod

    token = "pytest-secure-internal-token-2026"
    monkeypatch.setattr(Config, "INTERNAL_TOKEN", token)
    monkeypatch.setattr(Config, "PRELOAD_ON_STARTUP", False)

    class BoomEvalAgent:
        def calculate_scores(self, **kwargs):
            raise RuntimeError("SECRET_INTERNAL_DB_DSN_LEAK")

    monkeypatch.setattr(main_mod, "_evaluation_agent", BoomEvalAgent())

    with TestClient(main_mod.app) as client:
        resp = client.post(
            "/api/evaluation/calculate",
            headers={"X-Internal-Token": token},
            json={"tender_id": 1, "bids_data": []},
        )
    assert resp.status_code == 500
    assert "SECRET_INTERNAL_DB_DSN_LEAK" not in resp.text
