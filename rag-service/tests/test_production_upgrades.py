# -*- coding: utf-8 -*-
"""Phase 0 生产加固与核心引擎单元测试：

覆盖范围：
1. 配置纠偏默认值校验（RERANK_MAX_LENGTH=512 / RERANK_CANDIDATES=20 / RERANK_REFUSAL_THRESHOLD=0.0 / NEIGHBOR_WINDOW=0）
2. Zip Bomb 防护（解压总大小上限 + 高压缩比拦截）
3. PDF 页数上限（extract_pdf_blocks / extract_pdf_pages / extract_pdf_text）+ 纯图片扫描件明确提示
4. PDF 结构化表格提取（find_tables 转 Markdown + 归一化 bbox）+ DOCX 碎片段落合并与大表按行切分重复表头
5. CrossEncoderReranker 单次 Sigmoid 校准数学正确性 + 1200 字截断上限 + 远程 /rerank API 与超时降级 + 离线降级
6. QAService 拒答闸门安全（阈值=0.0 绝不误拒；sources 帧严格在拒答判定后发出）
7. FastAPI TestClient 端点与鉴权测试（/api/health、/live、/ready、401、403、400）
"""

import asyncio
import os
import sys
import zipfile
from types import SimpleNamespace

import fitz
import httpx
import pytest
from docx import Document
from fastapi.testclient import TestClient
from langchain_text_splitters import RecursiveCharacterTextSplitter

_RAG_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _RAG_DIR not in sys.path:
    sys.path.insert(0, _RAG_DIR)

# 测试全离线运行，不触碰外网
os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"
os.environ.setdefault("DEEPSEEK_API_KEY", "sk-pytest-offline-dummy")
os.environ.setdefault("RAG_INTERNAL_TOKEN", "pytest-secure-internal-token-2026")

from app.core.config import Config  # noqa: E402
from app.parsers.document_parser import (  # noqa: E402
    _check_zip_safety,
    extract_docx_blocks_rich,
    extract_docx_text,
    extract_pdf_blocks,
    extract_pdf_pages,
    extract_pdf_text,
    extract_pptx_text,
    extract_xlsx_sheets,
)
from app.services.qa_service import QAService  # noqa: E402
from app.services.rag_service import RAGService  # noqa: E402
from app.services.reranker import CrossEncoderReranker  # noqa: E402


# ─── 1. 精排与安全配置默认值回归检查 ──────────────────────────────────────

def test_config_production_defaults():
    """验证 Phase 0 实测锁定的生产默认参数：CPU 环境 RERANK_ENABLED 默认关闭，精排窗口 512/20，安全阈保守关闭。"""
    assert Config.RERANK_ENABLED is False
    assert Config.RERANK_MAX_LENGTH == 512
    assert Config.RERANK_CANDIDATES == 20
    assert Config.RERANK_REFUSAL_THRESHOLD == 0.0
    assert Config.NEIGHBOR_WINDOW == 0
    assert Config.MAX_DECOMPRESSED_MB == 200
    assert Config.MAX_PDF_PAGES == 1000
    assert Config.MAX_ZIP_RATIO == 100
    assert isinstance(Config.RERANK_API_URL, str)
    assert isinstance(Config.RERANK_API_KEY, str)
    assert Config.RERANK_API_TIMEOUT > 0


# ─── 2. Zip Bomb 防护测试 ─────────────────────────────────────────────────

def _make_high_ratio_zip(path, payload_bytes: int):
    """构造高压缩比小 zip（全零负载在 DEFLATE 下压缩比 > 500:1）。"""
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        zf.writestr("word/document.xml", b"0" * payload_bytes)


def test_zip_bomb_blocked_by_decompressed_size_limit(tmp_path, monkeypatch):
    """临时调小 MAX_DECOMPRESSED_MB，高压缩比小 zip 在解析 .docx/.pptx/.xlsx 前精准拦截。"""
    bomb_docx = tmp_path / "bomb.docx"
    # 2MB 全零文本压成几 KB 的高压缩比 zip
    _make_high_ratio_zip(bomb_docx, 2 * 1024 * 1024)
    assert bomb_docx.stat().st_size < 50 * 1024

    monkeypatch.setattr(Config, "MAX_DECOMPRESSED_MB", 1)

    with pytest.raises(ValueError, match="压缩文档解压体积超限，疑似异常文件"):
        _check_zip_safety(str(bomb_docx))

    for fn in (extract_docx_blocks_rich, extract_docx_text, extract_pptx_text, extract_xlsx_sheets):
        with pytest.raises(ValueError, match="压缩文档解压体积超限，疑似异常文件"):
            fn(str(bomb_docx))


def test_zip_bomb_blocked_by_compression_ratio(tmp_path, monkeypatch):
    """总解压体积未超 MAX_DECOMPRESSED_MB 但超 10MB 且压缩比超 MAX_ZIP_RATIO 时仍被拦截。"""
    bomb_xlsx = tmp_path / "ratio_bomb.xlsx"
    # 12MB 全零负载，压缩后约 12KB，压缩比 ~1000 > MAX_ZIP_RATIO(100)
    _make_high_ratio_zip(bomb_xlsx, 12 * 1024 * 1024)
    assert bomb_xlsx.stat().st_size < 100 * 1024

    monkeypatch.setattr(Config, "MAX_DECOMPRESSED_MB", 200)
    monkeypatch.setattr(Config, "MAX_ZIP_RATIO", 100)

    with pytest.raises(ValueError, match="压缩文档解压体积超限，疑似异常文件"):
        extract_xlsx_sheets(str(bomb_xlsx))


# ─── 3. PDF 页数上限 & 纯图片扫描件提示测试 ──────────────────────────────

def test_pdf_page_limit_enforced(tmp_path, monkeypatch):
    """超过 Config.MAX_PDF_PAGES 时，三大 PDF 提取入口均抛明确 ValueError。"""
    pdf_path = tmp_path / "many_pages.pdf"
    doc = fitz.open()
    for i in range(6):
        page = doc.new_page()
        page.insert_text((72, 72), f"Page {i + 1} bidding tender specification clause text.")
    doc.save(str(pdf_path))
    doc.close()

    monkeypatch.setattr(Config, "MAX_PDF_PAGES", 5)

    for fn in (extract_pdf_blocks, extract_pdf_pages, extract_pdf_text):
        with pytest.raises(ValueError, match="PDF 页数超限"):
            fn(str(pdf_path))


def test_scanned_blank_pdf_raises_actionable_ocr_error(tmp_path):
    """>=3 页且提取有效字符数 <20 的纯空白/扫描件 PDF 应抛出明确 OCR 提示。"""
    scanned_pdf = tmp_path / "scanned.pdf"
    doc = fitz.open()
    for _ in range(3):
        doc.new_page()  # 空白页（模拟纯图片无文字层扫描件）
    doc.save(str(scanned_pdf))
    doc.close()

    with pytest.raises(
        ValueError,
        match=r"PDF 疑似纯图片扫描件（未提取到有效文字），请先进行 OCR 文字识别后再上传",
    ):
        extract_pdf_blocks(str(scanned_pdf))


# ─── 4. PDF 表格提取 + DOCX 碎片段落合并与大表按行切分重复表头 ────────────

def test_pdf_table_extraction_markdown_and_normalized_bbox(tmp_path):
    """PDF 内嵌边框表格由 find_tables 提取为 Markdown，且返回归一化 bbox 与 page_count。"""
    pdf_path = tmp_path / "with_table.pdf"
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)

    # 表格上方正文
    page.insert_text((50, 60), "Chapter 1 Technical Evaluation Overview", fontsize=12)

    # 绘制标准 3x3 网格表格
    x_cols = [50, 180, 340, 520]
    y_rows = [100, 135, 170, 205]
    headers_and_rows = [
        ["Item", "Criteria", "MaxScore"],
        ["1", "Architecture", "30"],
        ["2", "Security", "25"],
    ]
    for r_idx, row_vals in enumerate(headers_and_rows):
        for c_idx, cell_text in enumerate(row_vals):
            rect = fitz.Rect(x_cols[c_idx], y_rows[r_idx], x_cols[c_idx + 1], y_rows[r_idx + 1])
            page.draw_rect(rect, color=(0, 0, 0), width=1.0)
            page.insert_text((rect.x0 + 8, rect.y0 + 22), cell_text, fontsize=10)

    # 表格下方正文
    page.insert_text((50, 260), "Notes: All mandatory items must pass compliance review.", fontsize=11)

    doc.save(str(pdf_path))
    doc.close()

    blocks = extract_pdf_blocks(str(pdf_path))
    assert blocks, "应解析出至少一个内容块"

    table_blocks = [b for b in blocks if b["is_table"]]
    text_blocks = [b for b in blocks if not b["is_table"]]

    assert len(table_blocks) == 1, f"期望识别出 1 个表格块，实际 blocks={blocks}"
    tb = table_blocks[0]
    assert "| Item | Criteria | MaxScore |" in tb["text"]
    assert "| --- | --- | --- |" in tb["text"]
    assert "| 1 | Architecture | 30 |" in tb["text"]
    assert "| 2 | Security | 25 |" in tb["text"]
    assert tb["page"] == 1
    assert tb["page_count"] == 1

    bbox = tb["bbox"]
    assert isinstance(bbox, list) and len(bbox) == 4
    assert all(0.0 <= coord <= 1.0 for coord in bbox)
    assert bbox[0] < bbox[2] and bbox[1] < bbox[3]

    combined_text = "\n".join(b["text"] for b in text_blocks)
    assert "Technical Evaluation Overview" in combined_text
    assert "mandatory items must pass" in combined_text
    for b in text_blocks:
        assert b["bbox"] is not None
        assert all(0.0 <= coord <= 1.0 for coord in b["bbox"])


def test_docx_short_paragraphs_merged_and_large_table_repeats_header(tmp_path):
    """DOCX 短段落应合并避免碎片，超大表格应按行切分且每个子块重复表头。"""
    docx_path = tmp_path / "tender_sample.docx"
    doc = Document()
    doc.add_heading("第一章 项目技术要求", level=1)
    for i in range(10):
        doc.add_paragraph(f"第{i + 1}条：系统需支持高可用部署与实时备份。")

    # 构造超大表格（> 1200 字，触发 _split_markdown_table 按行切分）
    table = doc.add_table(rows=1, cols=3)
    hdr = table.rows[0].cells
    hdr[0].text = "序号"
    hdr[1].text = "评分项"
    hdr[2].text = "详细评分标准说明"

    for i in range(1, 35):
        row_cells = table.add_row().cells
        row_cells[0].text = str(i)
        row_cells[1].text = f"技术指标项{i}"
        row_cells[2].text = f"投标人需提供第{i}项完整架构方案、压力测试报告与安全加固说明，每缺一项扣两分。"

    doc.save(str(docx_path))

    blocks = extract_docx_blocks_rich(str(docx_path))
    assert any(not b["is_table"] for b in blocks)
    assert any(b["is_table"] for b in blocks)

    # 构造轻量 RAGService 实例测试产品 _chunk_blocks 逻辑（无需加载嵌入模型）
    rs = object.__new__(RAGService)
    rs.text_splitter = RecursiveCharacterTextSplitter(
        chunk_size=Config.CHUNK_SIZE,
        chunk_overlap=Config.CHUNK_OVERLAP,
    )

    chunks, metadatas, _page_count = rs._chunk_blocks(
        blocks, name="tender_sample.docx", doc_id=101, tender_id=501
    )

    text_chunks = [c for c, m in zip(chunks, metadatas) if m["type"] == "text"]
    table_chunks = [c for c, m in zip(chunks, metadatas) if m["type"] == "table"]

    # 10 条短段落 + 1 标题应合并为极少 chunk（远小于 11 块），根治 <50 字碎片
    assert len(text_chunks) <= 2, f"短段落未合并，得到 {len(text_chunks)} 个文本块"
    assert all(len(c) >= 100 for c in text_chunks)
    assert "第1条" in text_chunks[0] and "第10条" in text_chunks[-1]

    # 大表必须被按行切分成 >=2 块，且每一块都自带完整表头与分隔线
    assert len(table_chunks) >= 2, f"大表应切分为多个子块，实际 {len(table_chunks)}"
    expected_header = "| 序号 | 评分项 | 详细评分标准说明 |\n| --- | --- | --- |"
    for idx, tc in enumerate(table_chunks):
        assert tc.startswith(expected_header), f"第 {idx} 个表格子块缺少重复表头：{tc[:120]}"


# ─── 5. CrossEncoderReranker 单次 Sigmoid / 远程 API / 离线降级 ──────────

def test_reranker_single_sigmoid_calibration_and_1200_char_window():
    """mock predict 返回 raw logits [-5.0, 0.0, 5.0]，断言单次 sigmoid 校准为 [0.0067, 0.5, 0.9933]。"""
    reranker = CrossEncoderReranker(enabled=True, api_url="")
    captured_pairs = []

    class DummyCrossEncoder:
        def predict(self, pairs, batch_size=None, show_progress_bar=False):
            captured_pairs.extend(pairs)
            return [-5.0, 0.0, 5.0]

    reranker._model = DummyCrossEncoder()

    long_content = "投标保证金条款" + ("甲" * 900)
    candidates = [
        {"id": "low", "content": "无关内容A", "metadata": {"section_no": "第一章"}},
        {"id": "mid", "content": "部分相关B", "metadata": {}},
        {"id": "high", "content": long_content, "metadata": {"section_no": "第三章"}},
    ]

    ranked = reranker.rerank("投标保证金比例是多少", candidates, top_k=3)

    # 验证不会在 600 字提前截断（放宽至 1200 字）
    assert len(captured_pairs[2][1]) > 800

    # 按 rerank_score 降序排列
    assert [r["id"] for r in ranked] == ["high", "mid", "low"]

    by_id = {r["id"]: r for r in ranked}
    assert by_id["low"]["rerank_score"] == pytest.approx(0.0067, abs=1e-4)
    assert by_id["mid"]["rerank_score"] == pytest.approx(0.5, abs=1e-4)
    assert by_id["high"]["rerank_score"] == pytest.approx(0.9933, abs=1e-4)
    assert [by_id["low"]["rerank_logit"], by_id["mid"]["rerank_logit"], by_id["high"]["rerank_logit"]] == [
        -5.0, 0.0, 5.0
    ]


def test_reranker_offline_graceful_degradation(monkeypatch):
    """本地模型加载失败（如离线无缓存）时，优雅降级返回原顺序而不抛异常。"""
    reranker = CrossEncoderReranker(
        model_name="nonexistent-org/nonexistent-reranker-model",
        enabled=True,
        api_url="",
    )

    def _boom_ensure():
        reranker._load_failed = True
        return False

    monkeypatch.setattr(reranker, "_ensure_loaded", _boom_ensure)

    candidates = [
        {"id": "c1", "content": "候选一"},
        {"id": "c2", "content": "候选二"},
        {"id": "c3", "content": "候选三"},
    ]
    res = reranker.rerank("查询", candidates, top_k=2)
    assert [r["id"] for r in res] == ["c1", "c2"]
    assert all("rerank_score" not in r for r in res)
    assert reranker.is_available is False


def test_reranker_remote_api_and_timeout_degradation(monkeypatch):
    """配置 RERANK_API_URL 时走标准 /rerank POST 且 trust_env=False；超时异常优雅降级。"""
    captured = {}

    class FakeResp:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "results": [
                    {"index": 1, "relevance_score": 0.9123},
                    {"index": 0, "relevance_score": 0.2345},
                ]
            }

    class FakeClient:
        def __init__(self, **kwargs):
            captured["client_kwargs"] = kwargs

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, json=None, headers=None):
            captured["url"] = url
            captured["json"] = json
            captured["headers"] = headers
            return FakeResp()

    monkeypatch.setattr(httpx, "Client", FakeClient)

    reranker = CrossEncoderReranker(
        model_name="BAAI/bge-reranker-v2-m3",
        enabled=True,
        api_url="http://rerank.local:8080/v1",
        api_key="test-rerank-key",
        api_timeout=5.0,
    )
    assert reranker.is_available is True

    candidates = [
        {"id": "a", "content": "第一段内容"},
        {"id": "b", "content": "第二段高度相关内容"},
    ]
    res = reranker.rerank("测试查询", candidates, top_k=2)

    assert captured["client_kwargs"]["trust_env"] is False
    assert captured["url"] == "http://rerank.local:8080/v1/rerank"
    assert captured["headers"]["Authorization"] == "Bearer test-rerank-key"
    assert captured["json"]["model"] == "BAAI/bge-reranker-v2-m3"
    assert captured["json"]["query"] == "测试查询"
    assert captured["json"]["top_n"] == 2
    assert len(captured["json"]["documents"]) == 2
    assert [r["id"] for r in res] == ["b", "a"]
    assert res[0]["rerank_score"] == 0.9123

    # 模拟超时异常 → 优雅降级为原顺序，绝不崩溃
    class TimeoutClient(FakeClient):
        def post(self, url, json=None, headers=None):
            raise httpx.ReadTimeout("remote rerank timeout")

    monkeypatch.setattr(httpx, "Client", TimeoutClient)
    degraded = reranker.rerank("测试查询", candidates, top_k=2)
    assert [r["id"] for r in degraded] == ["a", "b"]
    assert all("rerank_score" not in r for r in degraded)


# ─── 6. QAService 拒答闸门安全测试 ───────────────────────────────────────

def test_qa_refusal_gate_disabled_when_threshold_zero_and_sources_order(monkeypatch):
    """阈值=0.0 时绝不误拒；阈值>0 命中拒答时 sources 空帧严格在拒答判定后发出。"""

    class FakeRAG:
        def retrieve(self, query, tender_id, k, boost_keywords):
            return [
                {
                    "content": "第三章 投标保证金为人民币十万元整。",
                    "source": "tender.pdf",
                    "vector_sim": 0.72,
                    "rerank_score": 0.01,
                    "metadata": {"doc_id": 1, "page_start": 3, "section_no": "第三章", "type": "text"},
                }
            ]

        def expand_context(self, res):
            return res["content"]

    class FakeStreamLLM:
        async def astream(self, messages):
            yield SimpleNamespace(content="根据[S1]，投标保证金为十万元。", usage_metadata={})

    qa = object.__new__(QAService)
    qa.rag_service = FakeRAG()
    qa.llm_stream = FakeStreamLLM()
    qa.langfuse = None

    async def _collect():
        events = []
        async for ev in qa._stream_search_async(
            "保证金多少", [], chat_history=None, tender_id=1, original_query="保证金多少"
        ):
            events.append(ev)
        return events

    # 默认阈值 0.0：即使 rerank_score 仅 0.01 也绝不误拒
    monkeypatch.setattr(Config, "RERANK_REFUSAL_THRESHOLD", 0.0)
    events_open = asyncio.run(_collect())
    done_open = [e for e in events_open if e["type"] == "done"][0]
    sources_open = [e for e in events_open if e["type"] == "sources"][0]
    assert done_open["finish_reason"] == "stop"
    assert done_open["stats"]["refused"] is False
    assert len(sources_open["items"]) == 1

    # 显式开启阈值 0.1：rerank_score=0.01 < 0.1 触发拒答，sources 返回空列表而非先发非空引用
    monkeypatch.setattr(Config, "RERANK_REFUSAL_THRESHOLD", 0.1)
    events_refused = asyncio.run(_collect())
    sources_refused = [e for e in events_refused if e["type"] == "sources"]
    done_refused = [e for e in events_refused if e["type"] == "done"][0]
    assert len(sources_refused) == 1
    assert sources_refused[0]["items"] == []
    assert done_refused["finish_reason"] == "refused"
    assert done_refused["stats"]["refused"] is True


# ─── 7. FastAPI TestClient 端点与安全鉴权测试 ────────────────────────────

@pytest.fixture()
def api_client(monkeypatch):
    """提供隔离配置的 FastAPI TestClient，不触发模型预加载。"""
    test_token = "pytest-secure-internal-token-2026"
    monkeypatch.setattr(Config, "INTERNAL_TOKEN", test_token)
    monkeypatch.setattr(Config, "DEEPSEEK_API_KEY", "sk-pytest-dummy-key")
    monkeypatch.setattr(Config, "PRELOAD_ON_STARTUP", False)

    import app.main as main_mod

    monkeypatch.setattr(main_mod, "_rag_service", None)
    monkeypatch.setattr(main_mod, "_analyzer", None)
    with TestClient(main_mod.app) as client:
        yield client, test_token


def test_health_endpoints(api_client, monkeypatch):
    client, _token = api_client

    r_health = client.get("/api/health")
    assert r_health.status_code == 200
    assert r_health.json()["status"] == "ok"

    r_live = client.get("/api/health/live")
    assert r_live.status_code == 200
    assert r_live.json() == {"status": "alive"}

    r_ready = client.get("/api/health/ready")
    assert r_ready.status_code == 200
    assert r_ready.json()["status"] == "ready"

    # 缺失 DEEPSEEK_API_KEY 时 readiness 应返回 503
    monkeypatch.setattr(Config, "DEEPSEEK_API_KEY", None)
    r_not_ready = client.get("/api/health/ready")
    assert r_not_ready.status_code == 503
    assert r_not_ready.json()["status"] == "not_ready"


def test_internal_token_auth_and_endpoint_guards(api_client):
    client, token = api_client

    # 1) 缺少 X-Internal-Token → 401
    r_missing = client.get("/api/documents", params={"tender_id": 1})
    assert r_missing.status_code == 401

    # 2) 错误 X-Internal-Token → 401
    r_wrong = client.get(
        "/api/documents",
        params={"tender_id": 1},
        headers={"X-Internal-Token": "wrong-token-value"},
    )
    assert r_wrong.status_code == 401

    # 3) 旧上传接口 /api/documents/upload 已彻底移除（被 /api/documents/{doc_name} DELETE 路由拦截返回 405 或 404）
    r_legacy = client.post(
        "/api/documents/upload",
        headers={"X-Internal-Token": token},
        files={"file": ("sample.txt", b"hello world", "text/plain")},
    )
    assert r_legacy.status_code in (404, 405)

    # 4) /api/ingest/upload 缺少 tender_id → 400
    r_no_tender = client.post(
        "/api/ingest/upload",
        headers={"X-Internal-Token": token},
        data={"doc_id": "10"},
        files={"file": ("sample.txt", b"hello world", "text/plain")},
    )
    assert r_no_tender.status_code == 400
    assert "tender_id" in r_no_tender.json()["detail"]


# ─── 8. 废弃留言答疑链路清理与清标视角 Prompt 回归验证 ─────────────────────


def test_draft_reply_legacy_chain_removed(api_client):
    """验证 /api/draft-reply 路由、DraftReplyRequest 与废弃同义词扩展/草稿方法已彻底移除。"""
    import app.main as main_mod
    import app.services.bidding_analyzer as analyzer_mod
    from app.services.qa_service import _PROMPTS

    client, token = api_client

    resp = client.post(
        "/api/draft-reply",
        headers={"X-Internal-Token": token},
        json={"tender_id": 1, "message_title": "咨询", "message_content": "保证金是多少？"},
    )
    assert resp.status_code == 404

    assert not hasattr(main_mod, "DraftReplyRequest")
    assert not hasattr(analyzer_mod, "_BIDDING_SYNONYM_GROUPS")
    assert not hasattr(analyzer_mod, "_expand_bidding_query")
    assert not hasattr(analyzer_mod.BiddingAnalyzer, "draft_message_reply")
    assert "MESSAGE_REPLY_DRAFT" not in _PROMPTS

    compliance_prompt = _PROMPTS["COMPLIANCE_CHECK"]
    assert "评标委员会" in compliance_prompt
    assert "澄清函" in compliance_prompt
    assert "投标人自查" not in compliance_prompt
    assert "最需优先整改" not in compliance_prompt
    assert "整改建议" not in compliance_prompt


# ─── 9. 冷启动防同线程自死锁 & 非阻塞事件循环回归验证 ──────────────────────


def test_cold_start_getters_no_deadlock_and_singleton_reuse(monkeypatch):
    """验证冷启动状态下嵌套调用 get_rag_service() 不会因非重入锁发生同线程自死锁，并发下复用同一 RAGService 单例。"""
    import threading
    import time
    import app.main as main_mod
    import app.services.bidding_analyzer as analyzer_mod
    import app.services.qa_service as qa_service_mod

    rag_init_count = 0
    count_lock = threading.Lock()

    class FakeRAGService:
        def __init__(self):
            nonlocal rag_init_count
            time.sleep(0.02)
            with count_lock:
                rag_init_count += 1
            self.store_backend = "memory"
            self.reranker = None

        def retrieve(self, *args, **kwargs):
            return []

        def close(self):
            pass

    def _reset_cold_state():
        monkeypatch.setattr(main_mod, "_rag_service", None)
        monkeypatch.setattr(main_mod, "_qa_service", None)
        monkeypatch.setattr(main_mod, "_analyzer", None)
        monkeypatch.setattr(main_mod, "_compliance_agent", None)
        monkeypatch.setattr(main_mod, "_collusion_agent", None)
        monkeypatch.setattr(main_mod, "_ready", False)

    monkeypatch.setattr(main_mod, "RAGService", FakeRAGService)
    monkeypatch.setattr(qa_service_mod, "create_deepseek_llm", lambda *a, **kw: SimpleNamespace())
    monkeypatch.setattr(analyzer_mod, "create_deepseek_llm", lambda *a, **kw: SimpleNamespace())
    monkeypatch.setattr(Config, "LANGFUSE_PUBLIC_KEY", "")
    monkeypatch.setattr(Config, "DEEPSEEK_API_KEY", "sk-pytest-dummy-key")

    def _run_with_timeout(fn, timeout=2.0):
        result_box = {}
        err_box = {}

        def _target():
            try:
                result_box["value"] = fn()
            except BaseException as exc:
                err_box["error"] = exc

        t = threading.Thread(target=_target, daemon=True)
        t.start()
        t.join(timeout=timeout)
        assert not t.is_alive(), f"{fn.__name__} 在冷启动时发生死锁或超时（>{timeout}s）"
        if "error" in err_box:
            raise err_box["error"]
        return result_box["value"]

    # 1) 单线程冷启动分别验证：每个 getter 都会在持锁期间嵌套调用 get_rag_service()
    for getter in (
        main_mod.get_compliance_agent,
        main_mod.get_qa_service,
        main_mod.get_analyzer,
    ):
        _reset_cold_state()
        rag_init_count = 0
        svc = _run_with_timeout(getter, timeout=2.0)
        assert svc is not None
        assert svc.rag_service is main_mod._rag_service
        assert rag_init_count == 1

    # 2) 并发冷启动：6 个线程同时触发三类 getter，2s 内全部返回且全局仅构造 1 个 RAGService 单例
    _reset_cold_state()
    rag_init_count = 0
    getters = [
        main_mod.get_compliance_agent,
        main_mod.get_compliance_agent,
        main_mod.get_qa_service,
        main_mod.get_qa_service,
        main_mod.get_analyzer,
        main_mod.get_analyzer,
    ]
    barrier = threading.Barrier(len(getters))
    results = [None] * len(getters)
    errors = []

    def _worker(idx, fn):
        try:
            barrier.wait(timeout=2.0)
            results[idx] = fn()
        except BaseException as exc:
            errors.append((idx, exc))

    threads = [
        threading.Thread(target=_worker, args=(i, fn), daemon=True)
        for i, fn in enumerate(getters)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=2.0)
        assert not t.is_alive(), "并发冷启动存在线程未在 2s 内返回（疑似死锁）"

    assert not errors, f"并发冷启动异常: {errors}"
    assert rag_init_count == 1, f"期望 RAGService 仅初始化 1 次，实际 {rag_init_count}"
    assert all(r is not None for r in results)
    rag_instances = {id(r.rag_service) for r in results}
    assert len(rag_instances) == 1, "所有服务必须复用同一个 RAGService 单例"
    assert results[0] is results[1]
    assert results[2] is results[3]
    assert results[4] is results[5]


def test_async_route_cold_start_does_not_block_event_loop(monkeypatch):
    """验证 async 路由首次冷加载服务时通过 asyncio.to_thread 在工作线程初始化，不阻塞事件循环。"""
    import time
    import app.main as main_mod

    init_thread_names = []

    class SlowAnalyzer:
        async def analyze_tender(self, tender_id: int):
            return {"tender_id": tender_id, "status": "ok"}

    def _slow_get_analyzer():
        import threading
        init_thread_names.append(threading.current_thread().name)
        time.sleep(0.15)
        return SlowAnalyzer()

    monkeypatch.setattr(main_mod, "_analyzer", None)
    monkeypatch.setattr(main_mod, "get_analyzer", _slow_get_analyzer)

    async def _run():
        import threading
        caller_thread = threading.current_thread().name
        ticks = 0

        async def _heartbeat():
            nonlocal ticks
            for _ in range(5):
                await asyncio.sleep(0.02)
                ticks += 1

        req = main_mod.AnalyzeRequest(tender_id=123)
        resp, _ = await asyncio.gather(main_mod.analyze_tender(req), _heartbeat())
        return resp, ticks, caller_thread

    resp, ticks, caller_thread = asyncio.run(_run())
    assert resp == {"tender_id": 123, "status": "ok"}
    assert ticks == 5, "事件循环在冷启动初始化期间被阻塞"
    assert init_thread_names and init_thread_names[0] != caller_thread
