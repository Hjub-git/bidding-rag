"""共享 Word (.docx) 样式与排版辅助函数（供评标报告导出与招标文件导出复用）。"""
from typing import Optional, Tuple

from docx import Document
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Inches, Pt, RGBColor


def configure_chinese_fonts(
    doc: Document,
    font_name: str = "Microsoft YaHei",
    size_pt: float = 10.5,
    color_rgb: Optional[Tuple[int, int, int]] = None,
) -> None:
    """配置 Word 文档全局中文字体（含 w:eastAsia 东亚字体映射）与字号。"""
    normal = doc.styles["Normal"]
    normal.font.name = font_name
    normal.font.size = Pt(size_pt)
    if color_rgb is not None:
        normal.font.color.rgb = RGBColor(*color_rgb)
    rpr = normal._element.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = OxmlElement("w:rFonts")
        rpr.insert(0, rfonts)
    rfonts.set(qn("w:eastAsia"), font_name)


def shade_cell(cell, fill_hex: str) -> None:
    """为 Word 表格单元格设置底纹背景色（十六进制 RGB，如 'D9E2F3'）。"""
    tc_pr = cell._tc.get_or_add_tcPr()
    shd = parse_xml(f'<w:shd {nsdecls("w")} w:fill="{fill_hex}"/>')
    tc_pr.append(shd)


def set_cell_margins(
    cell,
    top: int = 120,
    bottom: int = 120,
    left: int = 160,
    right: int = 160,
) -> None:
    """设置 Word 表格单元格内边距（单位 dxa，20 dxa = 1 pt）。"""
    tc_pr = cell._tc.get_or_add_tcPr()
    tc_mar = parse_xml(
        f'<w:tcMar {nsdecls("w")}>'
        f'<w:top w:w="{top}" w:type="dxa"/>'
        f'<w:bottom w:w="{bottom}" w:type="dxa"/>'
        f'<w:left w:w="{left}" w:type="dxa"/>'
        f'<w:right w:w="{right}" w:type="dxa"/>'
        f"</w:tcMar>"
    )
    tc_pr.append(tc_mar)


def set_page_margins(
    doc: Document,
    top_inches: float = 1.0,
    bottom_inches: float = 1.0,
    left_inches: float = 1.1,
    right_inches: float = 1.1,
) -> None:
    """设置文档各节的页边距（英寸）。"""
    for section in doc.sections:
        section.top_margin = Inches(top_inches)
        section.bottom_margin = Inches(bottom_inches)
        section.left_margin = Inches(left_inches)
        section.right_margin = Inches(right_inches)
