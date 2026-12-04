"""OCR 前置处理流水线单元测试：

覆盖：
1. OCRService 单例、就绪检测与异常安全；
2. 正常文本 PDF 不触发 OCR，保持毫秒级原生提取速度；
3. PyMuPDF 内置 CJK 字体栅格化生成的纯图片扫描件 PDF 自动触发 OCR，精准还原文字与统一信用代码/数字；
4. 混合文档（文字页 + 扫描页）页码溯源保真（page 字段严格对齐）；
5. extract_pdf_blocks 与 extract_pdf_pages OCR 增强适配验证。
"""
import re
import time
from unittest.mock import patch

import fitz

from app.services.ocr_service import OCRService
from app.parsers.document_parser import (
    extract_pdf_blocks,
    extract_pdf_pages,
    parse_pdf,
)


def _render_lines_to_png_bytes(
    lines: list,
    width: int = 820,
    height: int = 260,
    fontsize: int = 18,
    dpi: int = 200,
) -> bytes:
    """使用 PyMuPDF 内置 helv/china-s 字体分别渲染 ASCII 与中文并栅格化为 PNG（零系统字体依赖）。"""
    tmp_doc = fitz.open()
    try:
        tmp_page = tmp_doc.new_page(width=width, height=height)
        y_offset = 40 + fontsize
        line_step = max(36, int(fontsize * 2.2))
        for line in lines:
            x_offset = 36.0
            for seg in re.findall(r"[\x00-\x7f]+|[^\x00-\x7f]+", line):
                fontname = "helv" if seg.isascii() else "china-s"
                tmp_page.insert_text(
                    (x_offset, y_offset),
                    seg,
                    fontsize=fontsize,
                    fontname=fontname,
                    color=(0, 0, 0),
                )
                x_offset += fitz.get_text_length(seg, fontname=fontname, fontsize=fontsize)
            y_offset += line_step
        pix = tmp_page.get_pixmap(dpi=dpi, alpha=False)
        return pix.tobytes("png")
    finally:
        tmp_doc.close()


def _create_text_pdf(path: str, text: str) -> None:
    """使用 PyMuPDF 创建原生文字 PDF。"""
    doc = fitz.open()
    page = doc.new_page(width=600, height=800)
    page.insert_text((50, 80), text, fontsize=12, fontname="china-s")
    doc.save(path)
    doc.close()


def _create_scanned_image_pdf(path: str, lines: list) -> None:
    """将纯栅格图片嵌入新 PDF 页面生成无文本层扫描件 PDF。"""
    width, height = 820, 260
    png_bytes = _render_lines_to_png_bytes(lines, width=width, height=height, fontsize=18)
    out_doc = fitz.open()
    try:
        out_page = out_doc.new_page(width=width, height=height)
        out_page.insert_image(out_page.rect, stream=png_bytes)
        out_doc.save(path)
    finally:
        out_doc.close()


# ─── 1. OCRService 基础与单例 ──────────────────────────────────────────────────

def test_ocr_service_singleton():
    """验证 OCRService 单例机制正常运作。"""
    s1 = OCRService.get_instance()
    s2 = OCRService()
    assert s1 is s2
    assert s1.is_available() is True


def test_ocr_service_extract_text_direct():
    """验证 OCRService 直接接收图片字节提取文本及置信度。"""
    png_bytes = _render_lines_to_png_bytes(
        ["91110108MA00TEST"],
        width=500,
        height=120,
        fontsize=20,
    )

    service = OCRService.get_instance()
    text, conf = service.extract_text_from_image(png_bytes)
    assert "91110108MA00TEST" in text.replace(" ", "")
    assert conf > 0.5


# ─── 2. 正常文本 PDF 不触发 OCR（毫秒级响应） ──────────────────────────────────

def test_normal_text_pdf_bypasses_ocr(tmp_path):
    """对于原生文本充足的正常 PDF，绝不触发 OCR，保持毫秒级极速提取。"""
    normal_pdf = tmp_path / "normal_bid.pdf"
    content = (
        "第一章 招标公告\n"
        "招标项目编号：TC2026-XYZ-001\n"
        "招标人名称：国家某重点智能工程项目指挥部\n"
        "本次招标采购内容为分布式 AI 算力中心调度引擎及高可用存储节点，"
        "所有投标文件必须在2026年12月31日前递交。"
    )
    _create_text_pdf(str(normal_pdf), content)

    # 监控 extract_text_from_pixmap 是否被调用
    with patch.object(
        OCRService, "extract_text_from_pixmap", wraps=OCRService.get_instance().extract_text_from_pixmap
    ) as mock_ocr:
        t0 = time.perf_counter()
        results = parse_pdf(str(normal_pdf))
        duration = time.perf_counter() - t0

        # OCR 绝不触发
        assert mock_ocr.call_count == 0

        # 毫秒级极速完成（放宽阈值至 0.5s 以兼容共享 CI CPU 抖动）
        assert duration < 0.5, f"原生文本提取耗时过长: {duration:.4f}s"

        assert len(results) == 1
        page_res = results[0]
        assert page_res["page"] == 1
        assert page_res["is_ocr"] is False
        assert page_res["metadata"]["is_ocr"] is False
        assert "TC2026-XYZ-001" in page_res["text"]


# ─── 3. 纯图片扫描件 PDF 自动降级 OCR 识别 ────────────────────────────────────

def test_scanned_image_pdf_triggers_ocr(tmp_path):
    """测试纯图片扫描件 PDF 能被自动探测并调用 OCR 成功还原出企业资质与法定代表人。"""
    scanned_pdf = tmp_path / "scanned_qualification.pdf"
    target_lines = [
        "营业执照注册号 91110108MA00XXXX",
        "法定代表人：张三",
    ]
    _create_scanned_image_pdf(str(scanned_pdf), target_lines)

    # 验证原生的 PyMuPDF 确实无法提取文字
    doc = fitz.open(str(scanned_pdf))
    assert len(doc[0].get_text().strip()) == 0
    doc.close()

    # 执行包含智能降级 OCR 的解析流水线
    results = parse_pdf(str(scanned_pdf))
    assert len(results) == 1

    page_res = results[0]
    assert page_res["page"] == 1
    assert page_res["is_ocr"] is True
    assert page_res["metadata"]["page"] == 1
    assert page_res["metadata"]["is_ocr"] is True
    assert page_res["confidence"] > 0.8

    extracted_text = page_res["text"]
    assert "91110108MA00XXXX" in extracted_text.replace(" ", "")
    assert "法定代表人" in extracted_text
    assert "张三" in extracted_text


# ─── 4. 多页混合 PDF 页码溯源保真 ──────────────────────────────────────────

def test_mixed_pages_pdf_page_traceability(tmp_path):
    """测试多页混合文档（文字页 + 扫描页）能正确保留 page 索引与 metadata。"""
    mixed_pdf = tmp_path / "mixed_tender.pdf"

    # 生成 1 张纯图片扫描页字节待插入第二页（零系统字体依赖）
    cert_png = _render_lines_to_png_bytes(
        ["ISO9001 质量管理体系认证证书 编号：CN-2026-9988"],
        width=820,
        height=180,
        fontsize=18,
    )

    doc = fitz.open()

    # 第 1 页：原生文本
    p1 = doc.new_page(width=600, height=800)
    p1.insert_text((50, 100), "这是第一页投标函声明，具备完全民事行为能力与资质。", fontsize=14, fontname="china-s")

    # 第 2 页：纯图片扫描证书
    p2 = doc.new_page(width=600, height=800)
    p2.insert_image(fitz.Rect(50, 50, 550, 180), stream=cert_png)

    doc.save(str(mixed_pdf))
    doc.close()

    results = parse_pdf(str(mixed_pdf))
    assert len(results) == 2

    # 第 1 页：原生提取，is_ocr=False
    assert results[0]["page"] == 1
    assert results[0]["is_ocr"] is False
    assert results[0]["metadata"]["page"] == 1
    assert "投标函声明" in results[0]["text"]

    # 第 2 页：OCR 降级提取，is_ocr=True，页码保持为 2
    assert results[1]["page"] == 2
    assert results[1]["is_ocr"] is True
    assert results[1]["metadata"]["page"] == 2
    assert "ISO9001" in results[1]["text"]
    assert "CN-2026-9988" in results[1]["text"].replace(" ", "")


# ─── 5. extract_pdf_blocks 与 extract_pdf_pages 适配回归 ──────────────────────

def test_extract_pdf_blocks_with_scanned_pdf(tmp_path):
    """验证 extract_pdf_blocks 能正确将扫描件内容转为块结构并附加 metadata。"""
    scanned_pdf = tmp_path / "scanned_doc.pdf"
    _create_scanned_image_pdf(str(scanned_pdf), ["授权委托书 被授权人：李四 身份证号：110101199001011234"])

    blocks = extract_pdf_blocks(str(scanned_pdf))
    assert len(blocks) >= 1
    block = blocks[0]
    assert block["page"] == 1
    assert block.get("is_ocr") is True
    assert block["metadata"]["is_ocr"] is True
    assert "授权委托书" in block["text"]
    assert "李四" in block["text"]


def test_extract_pdf_pages_returns_ocr_text(tmp_path):
    """验证 extract_pdf_pages 对扫描件也能返回识别出的文本元组。"""
    scanned_pdf = tmp_path / "scanned_page.pdf"
    _create_scanned_image_pdf(str(scanned_pdf), ["银行资信证明 存款余额：50000000元"])

    pages = extract_pdf_pages(str(scanned_pdf))
    assert len(pages) == 1
    page_no, page_text = pages[0]
    assert page_no == 1
    assert "50000000" in page_text
