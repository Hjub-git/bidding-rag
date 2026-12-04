"""文档解析器：支持 PDF（版面+跨页表格表头继承+扫描/混合页OCR+bbox坐标）、Word（合并单元格二维网格还原+页眉页脚+文本框）、PPT、Excel（横幅表头识别）、TXT。

v3 生产升级：
- PDF：利用 PyMuPDF ``page.find_tables()`` 提取真实表格为 Markdown，支持跨页表格自动继承上一页表头；
  放宽扫描/混合页 OCR 触发条件，不因页面误检 ``table_rects`` 而跳过整页 OCR；
  每个 block 附带归一化 ``bbox=[x0, y0, x1, y1]``（0~1）与总页数 ``page_count``。
- DOCX：解析 ``w:tcPr/w:gridSpan`` 与 ``w:tcPr/w:vMerge`` 精确还原合并单元格二维网格，彻底消除列错位；
  同时提取页眉、页脚及文本框（``w:txbxContent``）内容。
- XLSX：自动识别合并标题横幅行（如“XX项目报价表”），保留为标题说明并取真实列头行作为 Markdown 表头。
"""
from io import BytesIO
import logging
import math
import os
import re
import zipfile
from typing import Any, Dict, List, Optional, Tuple

import fitz
from docx import Document
from docx.oxml.ns import qn
from docx.text.paragraph import Paragraph
from pptx import Presentation
from openpyxl import load_workbook

from app.core.config import Config
from app.services.ocr_service import OCRService

logger = logging.getLogger("rag_qa")

_HEADING_STYLE_RE = re.compile(r"(heading|标题|title)", re.IGNORECASE)
_CLAUSE_HEADING_RE = re.compile(
    r"^\s*(第[一二三四五六七八九十百千\d]+[章节篇部条款]|[一二三四五六七八九十]+、|\d+(\.\d+){0,3}\s+)"
)
_TABLE_HEADER_KEYWORDS = (
    "序号", "编号", "项目", "名称", "指标", "参数", "要求", "规格", "型号",
    "分值", "评分", "权重", "标准", "单位", "数量", "单价", "总价", "金额",
    "备注", "条款", "类别", "内容", "item", "criteria", "score", "name",
)
_ROW_INDEX_RE = re.compile(r"^\s*(?:★|▲|\*)?\s*(?:\d+(?:\.\d+)*|\(\d+\)|（\d+）)\s*$")


def _check_zip_safety_source(zf_source, disk_size: int) -> None:
    """校验 OpenXML 压缩包（路径或内存字节流）的解压总大小与压缩比，防范 Zip Bomb。"""
    max_decompressed_bytes = Config.MAX_DECOMPRESSED_MB * 1024 * 1024
    max_ratio = Config.MAX_ZIP_RATIO

    try:
        with zipfile.ZipFile(zf_source, "r") as zf:
            total_uncompressed = sum(info.file_size for info in zf.infolist())
    except zipfile.BadZipFile as exc:
        raise ValueError("压缩文档格式损坏，无法解析") from exc

    if total_uncompressed > max_decompressed_bytes:
        raise ValueError("压缩文档解压体积超限，疑似异常文件")
    if (
        disk_size > 0
        and total_uncompressed > 10 * 1024 * 1024
        and (total_uncompressed / disk_size) > max_ratio
    ):
        raise ValueError("压缩文档解压体积超限，疑似异常文件")


def _check_zip_safety(file_path: str) -> None:
    """打开 Office OpenXML 文档（.docx/.pptx/.xlsx）前校验解压总大小与压缩比，防范 Zip Bomb。"""
    try:
        disk_size = os.path.getsize(file_path)
    except OSError:
        disk_size = 0
    _check_zip_safety_source(file_path, disk_size)


def _clean_table_rows(rows) -> List[List[str]]:
    """清洗二维表格单元格的空白与管道符，剔除全空行与全空幽灵列（兼容 PyMuPDF 1.27+ 相邻框线空列）。"""
    cleaned: List[List[str]] = []
    for row in rows or []:
        cells = [
            re.sub(r"\s+", " ", ("" if c is None else str(c))).replace("|", "\\|").strip()
            for c in row
        ]
        if any(cells):
            cleaned.append(cells)
    if not cleaned:
        return []
    col_count = max(len(r) for r in cleaned)
    padded = [r + [""] * (col_count - len(r)) for r in cleaned]
    keep_cols = [c for c in range(col_count) if any(r[c] for r in padded)]
    if not keep_cols:
        return []
    return [[r[c] for c in keep_cols] for r in padded]


def _table_to_markdown(rows) -> str:
    """将二维单元格数组转为规整 Markdown 表格，自动清洗换行与空行。"""
    cleaned = _clean_table_rows(rows)
    if not cleaned:
        return ""
    col_count = max(len(r) for r in cleaned)
    normalized = [r + [""] * (col_count - len(r)) for r in cleaned]
    header = "| " + " | ".join(normalized[0]) + " |"
    sep = "| " + " | ".join(["---"] * col_count) + " |"
    body = ["| " + " | ".join(r) + " |" for r in normalized[1:]]
    return "\n".join([header, sep] + body)


def _looks_like_data_row(first_row: List[str], prev_header: List[str]) -> bool:
    """判断跨页续表首行是否更像数据行（而非重复表头行）。"""
    if not first_row or not prev_header:
        return False
    norm_first = [c.strip().lower() for c in first_row]
    norm_prev = [c.strip().lower() for c in prev_header]
    if norm_first == norm_prev:
        return False

    # 统计首行命中常见表头关键词的单元格数
    header_hits = sum(
        1 for cell in norm_first
        if cell and any(kw in cell for kw in _TABLE_HEADER_KEYWORDS) and len(cell) <= 16
    )
    prev_header_hits = sum(
        1 for cell in norm_prev
        if cell and any(kw in cell for kw in _TABLE_HEADER_KEYWORDS) and len(cell) <= 16
    )

    # 若首行包含明显序号或具体数字/参数值，而上一页表头不含数字，则极可能是数据续行
    first_cell_is_index = bool(first_row[0] and _ROW_INDEX_RE.match(first_row[0]))
    first_has_digits = any(bool(re.search(r"\d", c)) for c in first_row)
    prev_has_digits = any(bool(re.search(r"\d", c)) for c in prev_header)

    if first_cell_is_index:
        return True
    if first_has_digits and not prev_has_digits and header_hits < max(2, prev_header_hits):
        return True
    if header_hits == 0 and prev_header_hits >= 1:
        return True
    return False


def _rect_overlap_ratio(inner, outer):
    """计算 inner bbox 落在 outer bbox 内的面积占比（用于剔除表格内重复文本）。"""
    ix0 = max(inner[0], outer[0])
    iy0 = max(inner[1], outer[1])
    ix1 = min(inner[2], outer[2])
    iy1 = min(inner[3], outer[3])
    if ix1 <= ix0 or iy1 <= iy0:
        return 0.0
    inter = (ix1 - ix0) * (iy1 - iy0)
    area = max((inner[2] - inner[0]) * (inner[3] - inner[1]), 1e-6)
    return inter / area


def _norm_bbox(rect, width, height):
    if not rect or width <= 0 or height <= 0:
        return None
    return [
        round(max(0.0, min(1.0, rect[0] / width)), 4),
        round(max(0.0, min(1.0, rect[1] / height)), 4),
        round(max(0.0, min(1.0, rect[2] / width)), 4),
        round(max(0.0, min(1.0, rect[3] / height)), 4),
    ]


def extract_pdf_blocks(pdf_path: str):
    """版面感知 PDF 解析：表格还原为 Markdown（支持跨页继承表头）+ 扫描/混合页 OCR + 归一化 bbox。"""
    blocks = []
    prev_page_last_header: Optional[List[str]] = None
    prev_page_num: int = -1

    with fitz.open(pdf_path) as doc:
        total_pages = len(doc)
        if total_pages > Config.MAX_PDF_PAGES:
            raise ValueError(f"PDF 页数超限（共 {total_pages} 页，最大支持 {Config.MAX_PDF_PAGES} 页）")

        for page_idx, page in enumerate(doc, 1):
            pw = float(page.rect.width or 1.0)
            ph = float(page.rect.height or 1.0)

            native_page_text = (page.get_text() or "").strip()
            native_char_count = len(re.sub(r"\s+", "", native_page_text))
            has_images = bool(page.get_images())

            # 放宽扫描/混合页 OCR 触发条件：只要原生有效字符 < 30 且存在图片，优先走 OCR，
            # 不因页面扫描框线被 find_tables() 误检为 table_rects 而跳过整页 OCR。
            if native_char_count < 30 and has_images:
                ocr = OCRService.get_instance()
                if ocr.is_available():
                    try:
                        pix = page.get_pixmap(dpi=150)
                        ocr_text, _ = ocr.extract_text_from_pixmap(pix)
                        if ocr_text:
                            merged_text = (
                                f"{native_page_text}\n{ocr_text}".strip()
                                if native_page_text
                                else ocr_text.strip()
                            )
                            blocks.append({
                                "text": merged_text,
                                "page": page_idx,
                                "page_count": total_pages,
                                "is_table": False,
                                "is_ocr": True,
                                "metadata": {"page": page_idx, "is_ocr": True},
                                "bbox": [0.0, 0.0, 1.0, 1.0],
                            })
                            prev_page_last_header = None
                            prev_page_num = page_idx
                            continue
                    except Exception as exc:
                        logger.warning("PDF 第 %d 页 blocks OCR 降级失败: %s", page_idx, exc)

            page_items = []
            table_rects = []
            page_tables_meta: List[Tuple[float, List[str]]] = []

            # 1) 提取结构化表格（PyMuPDF >= 1.23 内置 find_tables）
            if hasattr(page, "find_tables"):
                try:
                    tabs = page.find_tables()
                    raw_tabs = sorted(
                        list(getattr(tabs, "tables", []) or []),
                        key=lambda t: (round(float(t.bbox[1]), 1), round(float(t.bbox[0]), 1)),
                    )
                    for tab_i, tab in enumerate(raw_tabs):
                        raw_rows = tab.extract()
                        cleaned_rows = _clean_table_rows(raw_rows)
                        if not cleaned_rows:
                            continue

                        col_count = max(len(r) for r in cleaned_rows)
                        normalized_rows = [r + [""] * (col_count - len(r)) for r in cleaned_rows]

                        # 跨页续表检测：本页首个表格与上一页末尾表格列数一致且首行更像数据行时继承表头
                        inherited = False
                        if (
                            tab_i == 0
                            and prev_page_last_header is not None
                            and prev_page_num == page_idx - 1
                            and col_count == len(prev_page_last_header)
                            and _looks_like_data_row(normalized_rows[0], prev_page_last_header)
                        ):
                            normalized_rows = [list(prev_page_last_header)] + normalized_rows
                            inherited = True

                        if len(normalized_rows) < 2 and not inherited:
                            continue

                        md = _table_to_markdown(normalized_rows)
                        if not md:
                            continue

                        rect = tuple(tab.bbox)
                        table_rects.append(rect)
                        header_for_next = list(normalized_rows[0])
                        page_tables_meta.append((rect[1], header_for_next))
                        page_items.append({
                            "y": rect[1],
                            "x": rect[0],
                            "text": md,
                            "page": page_idx,
                            "page_count": total_pages,
                            "is_table": True,
                            "inherited_header": inherited,
                            "bbox": _norm_bbox(rect, pw, ph),
                        })
                except Exception as exc:
                    logger.debug("PDF 第 %d 页表格提取回退纯文本: %s", page_idx, exc)

            # 2) 提取非表格区域的文本块，保持物理阅读序并记录坐标
            raw_blocks = page.get_text("blocks") or []
            text_segments = []
            for rb in raw_blocks:
                # rb = (x0, y0, x1, y1, text, block_no, block_type)
                if len(rb) < 7 or rb[6] != 0:
                    continue
                txt = (rb[4] or "").strip()
                if not txt:
                    continue
                rect = (rb[0], rb[1], rb[2], rb[3])
                if any(_rect_overlap_ratio(rect, tr) > 0.6 for tr in table_rects):
                    continue
                text_segments.append((rect[1], rect[0], txt, rect))

            # 若本页没有表格，整页保持连续文本（与旧版页级切分兼容，减少跨段碎片）
            if not table_rects:
                if native_page_text:
                    if text_segments:
                        xs0 = min(r[3][0] for r in text_segments)
                        ys0 = min(r[3][1] for r in text_segments)
                        xs1 = max(r[3][2] for r in text_segments)
                        ys1 = max(r[3][3] for r in text_segments)
                        bbox = _norm_bbox((xs0, ys0, xs1, ys1), pw, ph)
                    else:
                        bbox = None
                    blocks.append({
                        "text": native_page_text,
                        "page": page_idx,
                        "page_count": total_pages,
                        "is_table": False,
                        "is_ocr": False,
                        "metadata": {"page": page_idx, "is_ocr": False},
                        "bbox": bbox,
                    })
                prev_page_last_header = None
                prev_page_num = page_idx
                continue

            # 有表格的页面：把位于表格上/中/下的相邻文本段分别合并，再与表格按纵坐标排序
            table_rects_sorted = sorted(table_rects, key=lambda r: r[1])
            text_segments.sort(key=lambda item: (round(item[0], 1), round(item[1], 1)))

            buckets = {}
            for y, x, txt, rect in text_segments:
                slot = 0
                for tr in table_rects_sorted:
                    if y >= tr[3] - 2:
                        slot += 1
                buckets.setdefault(slot, []).append((y, x, txt, rect))

            for slot_items in buckets.values():
                combined_text = "\n".join(it[2] for it in slot_items)
                xs0 = min(it[3][0] for it in slot_items)
                ys0 = min(it[3][1] for it in slot_items)
                xs1 = max(it[3][2] for it in slot_items)
                ys1 = max(it[3][3] for it in slot_items)
                page_items.append({
                    "y": ys0,
                    "x": xs0,
                    "text": combined_text,
                    "page": page_idx,
                    "page_count": total_pages,
                    "is_table": False,
                    "bbox": _norm_bbox((xs0, ys0, xs1, ys1), pw, ph),
                })

            page_items.sort(key=lambda it: (round(it["y"], 1), round(it["x"], 1)))
            for it in page_items:
                it.pop("y", None)
                it.pop("x", None)
                blocks.append(it)

            # 记录本页最后一个元素是否为表格，若是则留存其表头供下一页跨页续表继承
            if page_items and page_items[-1].get("is_table") and page_tables_meta:
                page_tables_meta.sort(key=lambda pair: pair[0])
                prev_page_last_header = page_tables_meta[-1][1]
            else:
                prev_page_last_header = None
            prev_page_num = page_idx

    non_ws_chars = sum(len(re.sub(r"\s+", "", b.get("text") or "")) for b in blocks)
    if total_pages >= 3 and non_ws_chars < 20:
        raise ValueError("PDF 疑似纯图片扫描件（未提取到有效文字），请先进行 OCR 文字识别后再上传")

    return blocks


def extract_blocks(file_path: str, file_type: str):
    """返回 ``[{"text": str, "page": int|None, "is_table": bool, ...}]``。

    - PDF：版面感知提取（表格 Markdown + 跨页表头继承 + OCR + 归一化 bbox + page_count）；
    - docx：按 body 顺序提取段落（含文本框）、合并单元格精确还原后的 Markdown 表格及页眉/页脚；
    - pptx/xlsx/txt：保留结构化块。
    """
    if file_type == "pdf":
        return extract_pdf_blocks(file_path)
    if file_type == "docx":
        return extract_docx_blocks_rich(file_path)
    if file_type == "pptx":
        return [{"text": extract_pptx_text(file_path), "page": None, "is_table": False}]
    if file_type == "xlsx":
        out = []
        for sheet_name, banner, md in _extract_xlsx_sheets_structured(file_path):
            if banner:
                out.append({
                    "text": banner,
                    "page": None,
                    "is_table": False,
                    "is_heading": True,
                    "section_hint": sheet_name,
                })
            if md.strip():
                out.append({
                    "text": md,
                    "page": None,
                    "is_table": True,
                    "section_hint": sheet_name,
                })
        return out
    if file_type == "txt":
        return [{"text": extract_txt_text(file_path), "page": None, "is_table": False}]
    raise ValueError("不支持的文件类型")


def parse_pdf(
    pdf_path: str,
    ocr_threshold: int = 30,
    dpi: int = 150,
):
    """逐页解析 PDF，原生文本优先，纯图片/扫描页智能降级 OCR 识别。"""
    results = []
    ocr_service = OCRService.get_instance()
    with fitz.open(pdf_path) as doc:
        total_pages = len(doc)
        if total_pages > Config.MAX_PDF_PAGES:
            raise ValueError(f"PDF 页数超限（共 {total_pages} 页，最大支持 {Config.MAX_PDF_PAGES} 页）")

        for page_idx, page in enumerate(doc, 1):
            raw_text = page.get_text() or ""
            native_text = raw_text.strip()
            char_count = len(re.sub(r"\s+", "", native_text))

            has_images = bool(page.get_images())
            is_ocr = False
            confidence = None
            final_text = native_text

            # 智能分支判定：原生字符数 < 阈值且存在图像元素，触发 OCR 识别
            if char_count < ocr_threshold and has_images and ocr_service.is_available():
                try:
                    pix = page.get_pixmap(dpi=dpi)
                    ocr_text, ocr_conf = ocr_service.extract_text_from_pixmap(pix)
                    if ocr_text:
                        is_ocr = True
                        confidence = ocr_conf
                        final_text = f"{native_text}\n{ocr_text}".strip() if native_text else ocr_text.strip()
                except Exception as exc:
                    logger.warning("PDF 第 %d 页 OCR 降级失败: %s", page_idx, exc)

            results.append({
                "page": page_idx,
                "text": final_text,
                "is_ocr": is_ocr,
                "confidence": confidence,
                "metadata": {
                    "page": page_idx,
                    "is_ocr": is_ocr,
                    "page_count": total_pages,
                },
            })

    return results


def extract_pdf_pages(pdf_path):
    """逐页返回 ``[(page_no, text)]``，page_no 从 1 开始（内置 OCR 智能降级）。"""
    parsed = parse_pdf(pdf_path)
    return [(item["page"], item["text"]) for item in parsed]


# ── DOCX 高精度解析：合并单元格二维网格还原 + 页眉页脚 + 文本框 ──────────────


def _extract_tc_text(tc_elem) -> str:
    """提取单个 Word 单元格 (<w:tc>) 内的全部非空段落文本。"""
    parts: List[str] = []
    for p_el in tc_elem.findall(qn("w:p")):
        texts = [t.text for t in p_el.findall(f".//{qn('w:t')}") if t.text]
        line = "".join(texts).strip()
        if line:
            parts.append(line)
    return " ".join(parts).strip()


def _parse_docx_table_grid(tbl_elem) -> List[List[str]]:
    """通过解析 OOXML w:tcPr/w:gridSpan 与 w:tcPr/w:vMerge 还原真实二维表格网格，彻底消除合并单元格列错位。"""
    tbl_grid = tbl_elem.find(qn("w:tblGrid"))
    grid_cols = len(tbl_grid.findall(qn("w:gridCol"))) if tbl_grid is not None else 0

    rows_grid: List[List[str]] = []
    vmerge_carry: Dict[int, str] = {}
    max_cols = grid_cols

    for tr in tbl_elem.findall(qn("w:tr")):
        row_cells: List[str] = []
        col_idx = 0

        # 支持行前空列偏移（w:trPr/w:gridBefore）
        tr_pr = tr.find(qn("w:trPr"))
        if tr_pr is not None:
            grid_before = tr_pr.find(qn("w:gridBefore"))
            if grid_before is not None:
                try:
                    before_n = int(grid_before.get(qn("w:val"), "0"))
                except (TypeError, ValueError):
                    before_n = 0
                if before_n > 0:
                    row_cells.extend([""] * before_n)
                    col_idx += before_n

        for tc in tr.findall(qn("w:tc")):
            tc_pr = tc.find(qn("w:tcPr"))
            span = 1
            vmerge_state: Optional[str] = None  # None | "restart" | "continue"

            if tc_pr is not None:
                gs = tc_pr.find(qn("w:gridSpan"))
                if gs is not None:
                    try:
                        span = max(1, int(gs.get(qn("w:val"), "1")))
                    except (TypeError, ValueError):
                        span = 1

                vm = tc_pr.find(qn("w:vMerge"))
                if vm is not None:
                    val = (vm.get(qn("w:val")) or "").strip().lower()
                    vmerge_state = "restart" if val == "restart" else "continue"

            cell_text = _extract_tc_text(tc)

            if vmerge_state == "continue":
                # 纵向续合并单元格：继承上一行同列的合并主文本，保证每行语义完整且列对齐
                for offset in range(span):
                    c = col_idx + offset
                    inherited = vmerge_carry.get(c, "")
                    row_cells.append(cell_text if (cell_text and offset == 0) else inherited)
            else:
                for offset in range(span):
                    c = col_idx + offset
                    val_to_put = cell_text if offset == 0 else ""
                    row_cells.append(val_to_put)
                    if vmerge_state == "restart":
                        vmerge_carry[c] = val_to_put
                    else:
                        vmerge_carry.pop(c, None)

            col_idx += span

        if col_idx > max_cols:
            max_cols = col_idx
        if any(c.strip() for c in row_cells):
            rows_grid.append(row_cells)

    # 统一补齐所有行列宽至 max_cols
    if max_cols > 0:
        rows_grid = [r + [""] * (max_cols - len(r)) for r in rows_grid]
    return rows_grid


def _extract_textbox_texts(element) -> List[str]:
    """从元素子树中提取文本框（w:txbxContent）段落文本，自动跳过 mc:Fallback 防重复。"""
    results: List[str] = []
    seen_in_elem = set()
    txbx_tag = qn("w:txbxContent")
    p_tag = qn("w:p")
    t_tag = qn("w:t")

    def _is_in_mc_fallback(node) -> bool:
        parent = node.getparent()
        while parent is not None and parent is not element:
            if parent.tag.endswith("}Fallback"):
                return True
            parent = parent.getparent()
        return False

    for txbx in element.iter(txbx_tag):
        if _is_in_mc_fallback(txbx):
            continue
        tb_lines: List[str] = []
        for p_el in txbx.findall(f".//{p_tag}"):
            line = "".join(t.text for t in p_el.findall(f".//{t_tag}") if t.text).strip()
            if line:
                tb_lines.append(line)
        merged = "\n".join(tb_lines).strip()
        if merged and merged not in seen_in_elem:
            seen_in_elem.add(merged)
            results.append(merged)
    return results


def _extract_docx_headers_footers(doc: Document) -> Tuple[List[str], List[str]]:
    """提取 DOCX 各节非空页眉与页脚文本（跨节去重）。"""
    headers: List[str] = []
    footers: List[str] = []
    seen_h = set()
    seen_f = set()

    for section in doc.sections:
        for container, target, seen in (
            (section.header, headers, seen_h),
            (section.footer, footers, seen_f),
        ):
            if container is None:
                continue
            lines = [p.text.strip() for p in container.paragraphs if p.text and p.text.strip()]
            for tbl in container.tables:
                grid = _parse_docx_table_grid(tbl._tbl)
                md = _table_to_markdown(grid)
                if md:
                    lines.append(md)
            combined = "\n".join(lines).strip()
            if combined and combined not in seen:
                seen.add(combined)
                target.append(combined)

    return headers, footers


def extract_docx_blocks_rich(docx_path):
    """按 body 顺序返回结构化块列表：支持合并单元格精确还原、页眉/页脚与文本框内容提取。"""
    _check_zip_safety(docx_path)
    doc = Document(docx_path)
    blocks = []

    headers, footers = _extract_docx_headers_footers(doc)
    for h_text in headers:
        blocks.append({
            "text": f"[页眉] {h_text}",
            "page": None,
            "is_table": False,
            "is_heading": False,
        })

    for child in doc.element.body.iterchildren():
        if child.tag == qn("w:p"):
            para = Paragraph(child, doc)
            text = para.text.strip()
            if text:
                style_name = getattr(getattr(para, "style", None), "name", "") or ""
                is_heading = bool(
                    _HEADING_STYLE_RE.search(style_name)
                    or (len(text) <= 60 and _CLAUSE_HEADING_RE.match(text))
                )
                blocks.append({
                    "text": text,
                    "page": None,
                    "is_table": False,
                    "is_heading": is_heading,
                })
            # 补充提取该段落内嵌的文本框（w:txbxContent）
            for tb_text in _extract_textbox_texts(child):
                if tb_text and tb_text != text:
                    blocks.append({
                        "text": tb_text,
                        "page": None,
                        "is_table": False,
                        "is_heading": False,
                    })
        elif child.tag == qn("w:tbl"):
            rows_grid = _parse_docx_table_grid(child)
            md = _table_to_markdown(rows_grid)
            if md:
                blocks.append({
                    "text": md,
                    "page": None,
                    "is_table": True,
                    "is_heading": False,
                })
        else:
            # 兼容内容控件（w:sdt）等容器内嵌套的文本框
            for tb_text in _extract_textbox_texts(child):
                blocks.append({
                    "text": tb_text,
                    "page": None,
                    "is_table": False,
                    "is_heading": False,
                })

    for f_text in footers:
        blocks.append({
            "text": f"[页脚] {f_text}",
            "page": None,
            "is_table": False,
            "is_heading": False,
        })

    return blocks


def extract_pdf_text(pdf_path):
    text = ""
    with fitz.open(pdf_path) as doc:
        if len(doc) > Config.MAX_PDF_PAGES:
            raise ValueError(f"PDF 页数超限（共 {len(doc)} 页，最大支持 {Config.MAX_PDF_PAGES} 页）")
        for page in doc:
            text += page.get_text()
    return text


def extract_docx_text(docx_path):
    _check_zip_safety(docx_path)
    doc = Document(docx_path)
    return "\n".join([p.text for p in doc.paragraphs])


def extract_pptx_text(pptx_path):
    _check_zip_safety(pptx_path)
    prs = Presentation(pptx_path)
    text = ""
    for slide in prs.slides:
        for shape in slide.shapes:
            if hasattr(shape, "text"):
                text += shape.text + "\n"
    return text


def extract_xlsx_text(xlsx_path):
    return "\n".join(t for _, t in extract_xlsx_sheets(xlsx_path))


def _extract_xlsx_sheets_structured(xlsx_path) -> List[Tuple[str, str, str]]:
    """按 sheet 返回 ``[(sheet_name, banner_text, markdown_table)]``，自动分离顶部合并标题横幅行。"""
    _check_zip_safety(xlsx_path)
    wb = load_workbook(xlsx_path, read_only=True, data_only=True)
    try:
        out: List[Tuple[str, str, str]] = []
        for sheet in wb:
            rows = []
            for row in sheet.iter_rows(values_only=True):
                if any(c is not None and str(c).strip() for c in row):
                    rows.append(list(row))
            if not rows:
                continue

            # 若顶部行非空单元格数显著少于下一行（常见合并标题横幅，如“XX项目报价表”），
            # 自动将其抽离为标题说明，取真实列头行作为 Markdown 表头。
            banner_lines: List[str] = []
            header_start = 0
            max_banner_rows = min(3, len(rows) - 1)
            while header_start < max_banner_rows:
                cur_non_empty = [
                    str(c).strip() for c in rows[header_start]
                    if c is not None and str(c).strip()
                ]
                next_non_empty = [
                    str(c).strip() for c in rows[header_start + 1]
                    if c is not None and str(c).strip()
                ]
                if (
                    len(next_non_empty) >= 2
                    and len(cur_non_empty) <= max(1, len(next_non_empty) // 2)
                    and len(cur_non_empty) < len(next_non_empty)
                ):
                    banner_lines.append(" ".join(cur_non_empty))
                    header_start += 1
                else:
                    break

            table_rows = rows[header_start:]
            md = _table_to_markdown(table_rows)
            banner = "\n".join(banner_lines).strip()
            if md or banner:
                out.append((sheet.title, banner, md))
        return out
    finally:
        wb.close()


def extract_xlsx_sheets(xlsx_path):
    """按 sheet 返回 ``[(sheet_name, markdown_text)]``，自动保留横幅标题并以真实列头构建 Markdown 表格。"""
    out = []
    for sheet_name, banner, md in _extract_xlsx_sheets_structured(xlsx_path):
        combined = f"{banner}\n\n{md}".strip() if (banner and md) else (md or banner)
        if combined:
            out.append((sheet_name, combined))
    return out


def extract_txt_text(txt_path):
    encodings = ["utf-8", "gbk", "gb2312", "latin-1"]
    for enc in encodings:
        try:
            with open(txt_path, "r", encoding=enc) as f:
                return f.read()
        except (UnicodeDecodeError, LookupError):
            continue
    raise ValueError(f"无法识别文件编码：{txt_path}")


# ── 报价清单 Excel 结构化解析（对接 CollusionAgent 单价规律性分析）────────────

_QUOT_NAME_KEYS = ("项目名称", "设备名称", "货物名称", "品目名称", "名称", "品目", "设备", "货物")
_QUOT_UNIT_PRICE_KEYS = ("不含税单价", "含税单价", "投标单价", "综合单价", "单价")
_QUOT_QTY_KEYS = ("工程量", "数量")
_QUOT_TOTAL_KEYS = ("合价", "小计", "金额", "总价")
_QUOT_SUMMARY_NAMES = {"合计", "总计", "小计", "投标总价", "总报价", "合计金额", "总金额", "大写", "报价合计"}


def _parse_quotation_number(val: Any) -> Optional[float]:
    """清洗货币符号（¥, ￥, ,, 元等）与空白并解析为有限浮点数。"""
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        num = float(val)
        return num if math.isfinite(num) else None

    s = str(val).strip()
    if not s:
        return None
    cleaned = re.sub(r"(?:RMB|CNY|[¥￥,，\s元人民币$])", "", s, flags=re.IGNORECASE).strip()
    if not cleaned or cleaned in {"-", "--", "/", "无", "N/A", "NA"}:
        return None
    try:
        num = float(cleaned)
        return num if math.isfinite(num) else None
    except ValueError:
        return None


def _detect_quotation_columns(header_row: List[Any]) -> Dict[str, Optional[int]]:
    """识别报价表表头中的名称列、单价列、数量列（可选）与合价列（可选）。"""
    cols: Dict[str, Optional[int]] = {
        "name": None,
        "unit_price": None,
        "quantity": None,
        "total_price": None,
    }
    for idx, cell in enumerate(header_row):
        norm = re.sub(r"[\s\n\r（）()【】\[\]:：/]+", "", str(cell or "")).lower()
        if not norm:
            continue
        if cols["unit_price"] is None and any(k in norm for k in _QUOT_UNIT_PRICE_KEYS):
            cols["unit_price"] = idx
        elif cols["total_price"] is None and any(k in norm for k in _QUOT_TOTAL_KEYS):
            cols["total_price"] = idx
        elif cols["quantity"] is None and any(k in norm for k in _QUOT_QTY_KEYS):
            cols["quantity"] = idx
        elif cols["name"] is None and any(k in norm for k in _QUOT_NAME_KEYS):
            cols["name"] = idx
    return cols


def parse_quotation_excel(file_bytes: bytes, filename: str = "quotation.xlsx") -> Dict[str, Any]:
    """解析报价清单 Excel（.xlsx/.xlsm），返回标准结构化单价与金额明细。

    自动跳过顶部合并标题横幅/工程说明行，读取首个包含有效报价表的工作表；
    若工作簿缺少名称列或单价列，抛出清晰的 ``ValueError``。
    """
    if not file_bytes:
        raise ValueError(f"报价清单文件 {filename} 内容为空")

    _check_zip_safety_source(BytesIO(file_bytes), len(file_bytes))

    try:
        wb = load_workbook(BytesIO(file_bytes), read_only=True, data_only=True)
    except Exception as exc:
        raise ValueError(f"无法读取 Excel 报价文件 {filename}：{exc}") from exc

    saw_name_col = False
    saw_unit_price_col = False
    saw_both_cols = False

    try:
        for sheet in wb:
            rows: List[List[Any]] = []
            for row in sheet.iter_rows(values_only=True):
                if any(c is not None and str(c).strip() != "" for c in row):
                    rows.append(list(row))
            if not rows:
                continue

            header_idx: Optional[int] = None
            cols: Dict[str, Optional[int]] = {}
            scan_limit = min(len(rows), 20)
            for idx in range(scan_limit):
                detected = _detect_quotation_columns(rows[idx])
                if detected["name"] is not None:
                    saw_name_col = True
                if detected["unit_price"] is not None:
                    saw_unit_price_col = True
                if detected["name"] is not None and detected["unit_price"] is not None:
                    header_idx = idx
                    cols = detected
                    saw_both_cols = True
                    break

            if header_idx is None:
                continue

            name_idx = cols["name"]
            unit_idx = cols["unit_price"]
            qty_idx = cols["quantity"]
            total_idx = cols["total_price"]

            items: List[Dict[str, Any]] = []
            for row in rows[header_idx + 1 :]:
                raw_name = row[name_idx] if name_idx is not None and name_idx < len(row) else None
                item_name = re.sub(r"\s+", " ", str(raw_name or "")).strip()
                if not item_name:
                    continue
                norm_name = re.sub(r"[\s:：()（）]+", "", item_name)
                if norm_name in _QUOT_SUMMARY_NAMES or norm_name.startswith(("合计", "总计", "投标总价")):
                    continue

                raw_unit = row[unit_idx] if unit_idx is not None and unit_idx < len(row) else None
                unit_price = _parse_quotation_number(raw_unit)
                if unit_price is None:
                    continue

                quantity = 1.0
                if qty_idx is not None and qty_idx < len(row):
                    parsed_qty = _parse_quotation_number(row[qty_idx])
                    if parsed_qty is not None:
                        quantity = parsed_qty

                total_price: Optional[float] = None
                if total_idx is not None and total_idx < len(row):
                    total_price = _parse_quotation_number(row[total_idx])
                if total_price is None:
                    total_price = round(unit_price * quantity, 2)

                items.append({
                    "item_name": item_name,
                    "unit_price": round(unit_price, 4),
                    "quantity": round(quantity, 4),
                    "total_price": round(total_price, 2),
                })

            if items:
                total_amount = round(sum(it["total_price"] for it in items), 2)
                return {
                    "items": items,
                    "item_count": len(items),
                    "total_amount": total_amount,
                }
    finally:
        wb.close()

    if not saw_both_cols:
        if not saw_name_col and not saw_unit_price_col:
            raise ValueError("报价表缺少必需列：未识别到名称列（名称/品目/设备/项目名称/货物）与单价列（单价/不含税单价/含税单价/投标单价）")
        if not saw_unit_price_col:
            raise ValueError("报价表缺少必需列：未识别到单价列（需包含单价/不含税单价/含税单价/投标单价）")
        if not saw_name_col:
            raise ValueError("报价表缺少必需列：未识别到名称列（需包含名称/品目/设备/项目名称/货物）")
        raise ValueError("报价表缺少必需列：名称列与单价列未出现在同一表头行")
    raise ValueError("报价表中未解析到有效的报价明细行")
