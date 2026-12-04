# -*- coding: utf-8 -*-
"""生成 100% 架空虚构的招投标示范文件包（PDF / DOCX / 分项报价 XLSX）。

用途：
    为 `scripts/seed-demo.ps1 -Yes` 提供可直接上传入库、合规审查、串标检测与 PDF 原文
    bbox 高亮的真实可用测试标书，全部地区、企业与人员名称均为架空虚构，不含真实敏感信息。

用法：
    python scripts/generate_demo_files.py
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import fitz
from docx import Document
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill

ROOT_DIR = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT_DIR / "demo-fixtures"

_FONT_CANDIDATES = (
    r"C:\Windows\Fonts\simhei.ttf",
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\simsun.ttc",
    r"C:\Windows\Fonts\NotoSansSC-VF.ttf",
)


def _find_cjk_font() -> Optional[str]:
    for path in _FONT_CANDIDATES:
        if os.path.exists(path):
            return path
    return None


def _write_pdf(output_path: Path, title: str, pages_content: List[Dict[str, Any]]) -> None:
    """使用 PyMuPDF 生成多页中文版面 PDF（含真实表格线框，便于 find_tables 与 bbox 高亮）。"""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    font_file = _find_cjk_font()
    fontname = "zhfont" if font_file else "china-s"

    doc = fitz.open()
    for p_idx, page_spec in enumerate(pages_content, 1):
        page = doc.new_page(width=595, height=842)
        if font_file:
            page.insert_font(fontname=fontname, fontfile=font_file)

        y = 48.0
        if p_idx == 1:
            page.insert_text((48, y), title, fontname=fontname, fontsize=15, color=(0.11, 0.25, 0.55))
            y += 28
            page.draw_line((48, y), (547, y), color=(0.11, 0.25, 0.55), width=1.2)
            y += 18

        heading = page_spec.get("heading")
        if heading:
            page.insert_text((48, y), heading, fontname=fontname, fontsize=12, color=(0.1, 0.12, 0.16))
            y += 22

        for para in page_spec.get("paragraphs", []):
            rect = fitz.Rect(48, y, 547, y + 180)
            used = page.insert_textbox(
                rect,
                para,
                fontname=fontname,
                fontsize=10.5,
                lineheight=1.45,
                color=(0.15, 0.17, 0.2),
            )
            # insert_textbox 返回剩余可用高度；估算文本块实际占用高度
            lines = max(1, (len(para) // 42) + para.count("\n") + 1)
            approx_h = min(175.0, lines * 16.5 + 8.0)
            if used >= 0:
                approx_h = max(approx_h, 180.0 - used + 8.0)
            y += approx_h

        table = page_spec.get("table")
        if table:
            rows = table["rows"]
            col_widths = table["widths"]
            row_h = 26.0
            x0 = 48.0
            total_w = sum(col_widths)
            for r_idx, row in enumerate(rows):
                if y + row_h > 790:
                    break
                if r_idx == 0:
                    page.draw_rect(
                        fitz.Rect(x0, y, x0 + total_w, y + row_h),
                        color=(0.45, 0.52, 0.62),
                        fill=(0.93, 0.95, 0.98),
                        width=0.8,
                    )
                cx = x0
                for c_idx, cell_text in enumerate(row):
                    cw = col_widths[c_idx]
                    cell_rect = fitz.Rect(cx, y, cx + cw, y + row_h)
                    page.draw_rect(cell_rect, color=(0.55, 0.6, 0.68), width=0.6)
                    page.insert_textbox(
                        fitz.Rect(cx + 4, y + 4, cx + cw - 4, y + row_h - 2),
                        str(cell_text),
                        fontname=fontname,
                        fontsize=9.2,
                        lineheight=1.25,
                        color=(0.12, 0.14, 0.18),
                    )
                    cx += cw
                y += row_h
            y += 14

        footer = f"第 {p_idx} 页 · 架空示范文档（仅用于系统演示）"
        page.insert_text((48, 812), footer, fontname=fontname, fontsize=8.5, color=(0.5, 0.55, 0.6))

    doc.save(str(output_path))
    doc.close()


def _write_docx(output_path: Path, title: str, sections: List[Dict[str, Any]]) -> None:
    """生成带真实段落、表格与页眉的 DOCX 文档。"""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    doc = Document()
    header_p = doc.sections[0].header.paragraphs[0]
    header_p.text = f"{title}（演示档案）"
    doc.add_heading(title, level=1)

    for sec in sections:
        if sec.get("heading"):
            doc.add_heading(sec["heading"], level=2)
        for p in sec.get("paragraphs", []):
            doc.add_paragraph(p)
        table_rows = sec.get("table")
        if table_rows:
            tbl = doc.add_table(rows=len(table_rows), cols=len(table_rows[0]))
            tbl.style = "Table Grid"
            for r_i, row in enumerate(table_rows):
                for c_i, val in enumerate(row):
                    tbl.cell(r_i, c_i).text = str(val)

    doc.save(str(output_path))


def _write_quotation_xlsx(
    output_path: Path,
    banner_title: str,
    items: Sequence[Tuple[str, str, str, float, float]],
) -> None:
    """生成带顶部合并横幅的分项报价清单 Excel，适配 parse_quotation_excel。"""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    wb = Workbook()
    ws = wb.active
    ws.title = "分项报价清单"

    ws.merge_cells("A1:G1")
    ws["A1"] = banner_title
    ws["A1"].font = Font(bold=True, size=13)
    ws["A1"].alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[1].height = 28

    headers = ["序号", "品目名称", "规格型号与配置", "单位", "数量", "投标单价(元)", "合价(元)"]
    ws.append(headers)
    header_fill = PatternFill(start_color="E8EEF7", end_color="E8EEF7", fill_type="solid")
    for col_idx in range(1, len(headers) + 1):
        cell = ws.cell(row=2, column=col_idx)
        cell.font = Font(bold=True)
        cell.fill = header_fill

    total_sum = 0.0
    for idx, (name, spec, unit, qty, unit_price) in enumerate(items, 1):
        line_total = round(qty * unit_price, 2)
        total_sum += line_total
        ws.append([idx, name, spec, unit, qty, unit_price, line_total])

    ws.append(["合计", "", "", "", "", "", round(total_sum, 2)])
    wb.save(str(output_path))


def build_all_demo_files() -> Dict[str, List[Path]]:
    created: Dict[str, List[Path]] = {"tp001": [], "tp002": [], "tp003": []}

    # ------------------------------------------------------------------
    # 1. TP-2026-001 青岚市政务算力云平台一期建设（招标PDF + 3投标PDF + 3报价XLSX）
    # ------------------------------------------------------------------
    tp1_dir = OUT_DIR / "tp001_qinglan_cloud"
    tp1_tender = tp1_dir / "青岚市政务算力云平台一期建设_招标文件.pdf"
    _write_pdf(
        tp1_tender,
        "青岚市政务算力云平台一期建设 公开招标文件（TP-2026-001）",
        [
            {
                "heading": "第一章 招标公告与系统清标边界说明",
                "paragraphs": [
                    "招标代理机构：青岚市公共资源清标代理中心（云溪新区清河大道88号）。",
                    "本项目预算最高控制价为人民币 520.00 万元，投标保证金 10.00 万元，应于投标截止前缴纳并在投标结束 5 个工作日内按规退还。",
                    "开标解密后进入智能清标与评标委员会评审环节，实质性条款（标★项）未满足将直接判定否决投标。",
                ],
            },
            {
                "heading": "第二章 商务实质性要求（★ 废标红线）",
                "paragraphs": [
                    "★2.1 质保期限：整套算力云平台硬件与软件系统原厂免费质保期 >= 36个月（自终验合格之日起算）。",
                    "★2.2 交付工期：合同签订后 <= 60日历天完成全部设备到货、上架联调及业务割接上线。",
                    "2.3 付款节点：合同生效付30%，设备到货验收付40%，系统初验合格付25%，质保期满付5%尾款。",
                ],
                "table": {
                    "widths": [70, 140, 195, 94],
                    "rows": [
                        ["条款编号", "核查指标", "招标要求（实质性指标）", "偏离后果"],
                        ["★2.1", "免费质保期", "质保期 >= 36个月", "负偏离即废标"],
                        ["★2.2", "交货上线工期", "交货期 <= 60日历天", "负偏离即废标"],
                        ["★3.2", "电源冗余功率", "机箱电源冗余功率 >= 2kW", "负偏离即废标"],
                        ["★3.4", "安全与信创资质", "须具等保三级及信创入围证书", "缺漏即废标"],
                    ],
                },
            },
            {
                "heading": "第三章 技术规范与评标办法",
                "paragraphs": [
                    "★3.2 电源冗余功率：超融合计算节点须配置双路热插拔冗余电源，单模块额定功率 >= 2kW（2000W）。",
                    "★3.4 信创与等保资质：投标人须提供国家信息安全等级保护三级备案证明及自主安全可靠测评目录入围文件。",
                    "评标办法采用综合评估法（总分100分：技术部分60分 + 商务报价部分40分），5名及以上评委打分须剔除一个最高分和一个最低分。",
                ],
            },
        ],
    )
    created["tp001"].append(tp1_tender)

    shared_text_a = (
        "云管平台采用自研双通道异步编排总线，针对政务专网波峰波谷特征动态调度计算节点休眠唤醒策略，"
        "确保业务峰期算力弹性扩容延迟低于15秒。"
    )
    shared_text_b = (
        "在等保三级加固方案中，本项目部署东西向微隔离探针与国密算法传输隧道，所有运维操作均记录不可篡改审计轨迹。"
    )

    tp1_bid1 = tp1_dir / "青禾云联_投标文件.pdf"
    _write_pdf(
        tp1_bid1,
        "青禾云联信息技术有限公司 投标文件（TP-2026-001）",
        [
            {
                "heading": "一、商务响应与实质性条款承诺",
                "paragraphs": [
                    "投标人：青禾云联信息技术有限公司（青岚市明湖高新区科创一路18号）。投标总报价：4,850,000.00 元。",
                    "1. 质保期承诺：我公司承诺提供自项目终验合格之日起 3 年（36个月）原厂免费质保与7x24小时驻场响应。",
                    "2. 交货与实施周期：我公司将积极配合建设方机房就绪进度安排供货与迁移，常规实施周期约45至75天分批完成上线。",
                ],
            },
            {
                "heading": "二、技术参数偏离响应与方案阐述",
                "paragraphs": [
                    "电源冗余规格：配置双路 2200W 白金级热插拔冗余电源模块，完全满足电源冗余 >= 2kW 要求。",
                    "安全与信创资质：已随标书附等保三级测评备案证明与财政安全可靠目录入围证书扫描件。",
                    shared_text_a,
                    shared_text_b,
                ],
            },
        ],
    )
    created["tp001"].append(tp1_bid1)

    tp1_bid2 = tp1_dir / "岚川数智_投标文件.pdf"
    _write_pdf(
        tp1_bid2,
        "岚川数智科技股份有限公司 投标文件（TP-2026-001）",
        [
            {
                "heading": "一、商务响应与报价汇总",
                "paragraphs": [
                    "投标人：岚川数智科技股份有限公司（苍梧市栖霞科技园B座6层）。投标总报价：5,092,500.00 元。",
                    "1. 质保期承诺：本公司对本项目全部硬件与平台软件提供 12个月 免费质保，期满后按年收取维保费。",
                    "2. 交货期承诺：合同签署后 55日历天 内完成全部设备到货及系统联调。",
                ],
            },
            {
                "heading": "二、技术规格与实施架构说明",
                "paragraphs": [
                    "电源冗余配置：计算节点配备双路 1500W 冗余电源模块（支持市电双路接入）。",
                    "安全与信创资质：具备完整等保三级评测证明及安全可靠测评证书。",
                    shared_text_a,
                    shared_text_b,
                ],
            },
        ],
    )
    created["tp001"].append(tp1_bid2)

    tp1_bid3 = tp1_dir / "澄海矩元_投标文件.pdf"
    _write_pdf(
        tp1_bid3,
        "澄海矩元系统工程有限公司 投标文件（TP-2026-001）",
        [
            {
                "heading": "一、商务及交付承诺",
                "paragraphs": [
                    "投标人：澄海矩元系统工程有限公司（青岚市澄海港区智造大道45号）。投标总报价：4,726,000.00 元。",
                    "1. 质保期响应：我司提供 48个月 原厂免费上门质保服务（优于招标要求36个月）。",
                    "2. 交付工期响应：合同签订后 45日历天 完成到货、部署与全业务割接上线。",
                ],
            },
            {
                "heading": "二、技术方案与资质证明",
                "paragraphs": [
                    "电源冗余配置：标配双路 2400W 钛金级热插拔冗余电源，高于2kW招标指标。",
                    "资质响应：已附等保三级备案证明及信创目录核心芯片/整机适配认证。",
                    "项目采用自研网格化监控视图与双活存储自动仲裁机制，保障政务云关键业务连续运行。",
                ],
            },
        ],
    )
    created["tp001"].append(tp1_bid3)

    tp1_items_1 = [
        ("国产化超融合计算节点", "双路鲲鹏920/512GB/15.36TB NVMe", "台", 8, 260000.0),
        ("分布式全闪存块存储系统", "有效容量200TB双控冗余", "套", 1, 1120000.0),
        ("政务云管与统一运维平台软件", "支持异构纳管及计量计费", "套", 1, 680000.0),
        ("等保三级云安全防护套件", "云防火墙/WAF/态势感知", "套", 1, 520000.0),
        ("系统集成迁移与三年驻场运维", "含业务系统平滑上云", "项", 1, 450000.0),
    ]
    tp1_items_2 = [(n, s, u, q, round(p * 1.05, 2)) for (n, s, u, q, p) in tp1_items_1]
    tp1_items_3 = [
        ("国产化超融合计算节点", "双路海光C86/512GB/15.36TB NVMe", "台", 8, 248000.0),
        ("分布式全闪存块存储系统", "有效容量200TB双控冗余", "套", 1, 1090000.0),
        ("政务云管与统一运维平台软件", "支持异构纳管及计量计费", "套", 1, 712000.0),
        ("等保三级云安全防护套件", "云防火墙/WAF/态势感知", "套", 1, 490000.0),
        ("系统集成迁移与三年驻场运维", "含业务系统平滑上云", "项", 1, 450000.0),
    ]
    for fname, title, items in [
        ("青禾云联_青岚政务云分项报价清单.xlsx", "青岚市政务算力云平台一期建设 分项报价清单（青禾云联）", tp1_items_1),
        ("岚川数智_青岚政务云分项报价清单.xlsx", "青岚市政务算力云平台一期建设 分项报价清单（岚川数智）", tp1_items_2),
        ("澄海矩元_青岚政务云分项报价清单.xlsx", "青岚市政务算力云平台一期建设 分项报价清单（澄海矩元）", tp1_items_3),
    ]:
        xp = tp1_dir / fname
        _write_quotation_xlsx(xp, title, items)
        created["tp001"].append(xp)

    # ------------------------------------------------------------------
    # 2. TP-2026-002 青岚第一人民医院核心网络与影像集成项目（1 招标PDF + 4 投标DOCX + 4 报价XLSX）
    # ------------------------------------------------------------------
    tp2_dir = OUT_DIR / "tp002_hospital_his"
    tp2_tender = tp2_dir / "青岚第一人民医院核心网络与影像集成项目_招标文件.pdf"
    _write_pdf(
        tp2_tender,
        "青岚第一人民医院核心网络与影像集成项目 招标文件（TP-2026-002）",
        [
            {
                "heading": "一、项目概况与核心实质性要求",
                "paragraphs": [
                    "采购组织方：青岚市公共资源清标代理中心。预算控制价：410.00 万元，投标保证金 8.00 万元。",
                    "★1.1 质保要求：整套医院核心网络及集成总线须提供 >= 36个月 免费原厂质保。",
                    "★1.2 割接及容灾指标：夜间割接业务中断时间 <= 5分钟，容灾备份一体机 RPO <= 5分钟。",
                    "★1.3 医疗接口资质：须具备 HL7 / FHIR 医疗信息互联互通集成实施能力证明。",
                ],
            }
        ],
    )
    created["tp002"].append(tp2_tender)

    for bidder, price, warranty, rpo, q_items, q_fname in [
        (
            "青禾云联",
            3680000.0,
            "36个月",
            "3分钟",
            [
                ("医院双活核心交换机", "100G QSFP28框式", "台", 2, 620000.0),
                ("临床信息集成平台与ESB总线", "HL7/FHIR交互", "套", 1, 1180000.0),
                ("万兆接入交换机及PoE汇聚", "48口医疗级", "台", 24, 32000.0),
                ("院区容灾备份一体机与实施", "RPO<=5分钟", "套", 1, 492000.0),
            ],
            "青禾云联_青岚医院网络报价表.xlsx",
        ),
        (
            "岚川数智",
            3810000.0,
            "36个月",
            "4分钟",
            [
                ("医院双活核心交换机", "100G QSFP28框式", "台", 2, 650000.0),
                ("临床信息集成平台与ESB总线", "HL7/FHIR交互", "套", 1, 1210000.0),
                ("万兆接入交换机及PoE汇聚", "48口医疗级", "台", 24, 32500.0),
                ("院区容灾备份一体机与实施", "RPO<=5分钟", "套", 1, 520000.0),
            ],
            "岚川数智_青岚医院网络报价表.xlsx",
        ),
        (
            "澄海矩元",
            3590000.0,
            "48个月",
            "2分钟",
            [
                ("医院双活核心交换机", "100G QSFP28框式", "台", 2, 605000.0),
                ("临床信息集成平台与ESB总线", "HL7/FHIR交互", "套", 1, 1150000.0),
                ("万兆接入交换机及PoE汇聚", "48口医疗级", "台", 24, 31000.0),
                ("院区容灾备份一体机与实施", "RPO<=5分钟", "套", 1, 486000.0),
            ],
            "澄海矩元_青岚医院网络报价表.xlsx",
        ),
        (
            "星枢智算",
            3745000.0,
            "36个月",
            "5分钟",
            [
                ("医院双活核心交换机", "100G QSFP28框式", "台", 2, 635000.0),
                ("临床信息集成平台与ESB总线", "HL7/FHIR交互", "套", 1, 1195000.0),
                ("万兆接入交换机及PoE汇聚", "48口医疗级", "台", 24, 32000.0),
                ("院区容灾备份一体机与实施", "RPO<=5分钟", "套", 1, 512000.0),
            ],
            "星枢智算_青岚医院网络报价表.xlsx",
        ),
    ]:
        dp = tp2_dir / f"{bidder}_投标文件.docx"
        _write_docx(
            dp,
            f"{bidder} 医疗核心网络集成投标文件（TP-2026-002）",
            [
                {
                    "heading": "1. 关键响应表",
                    "paragraphs": [f"投标单位：{bidder}，投标总价：{price:,.2f} 元。"],
                    "table": [
                        ["指标项", "招标要求", "投标响应"],
                        ["质保期限", ">= 36个月", warranty],
                        ["容灾RPO", "<= 5分钟", rpo],
                        ["医疗总线协议", "支持HL7/FHIR", "全面支持HL7 v2/v3及FHIR R4"],
                    ],
                }
            ],
        )
        created["tp002"].append(dp)
        xp = tp2_dir / q_fname
        _write_quotation_xlsx(xp, f"青岚第一人民医院项目 分项报价表（{bidder}）", q_items)
        created["tp002"].append(xp)

    # ------------------------------------------------------------------
    # 3. TP-2026-003 澄海港区微电网储能与配电系统采购（1 招标PDF + 2 投标DOCX + 2 报价XLSX：演示不足3家流标）
    # ------------------------------------------------------------------
    tp3_dir = OUT_DIR / "tp003_port_ess"
    tp3_tender = tp3_dir / "澄海港区微电网储能与配电系统采购_招标文件.pdf"
    _write_pdf(
        tp3_tender,
        "澄海港区微电网储能与配电系统采购 招标文件（TP-2026-003）",
        [
            {
                "heading": "一、储能系统技术规范与安全要求",
                "paragraphs": [
                    "采购代理：青岚市公共资源清标代理中心。本项目拟采购 4 套 1MWh 磷酸铁锂储能预制舱及 PCS 变流升压一体机。",
                    "★1.1 质保要求：电芯及储能整站系统免费质保期 >= 60个月。",
                    "★1.2 消防规范：须配置 PACK 级早期探测 + 全氟己酮自动灭火装置 + 防爆泄压模块。",
                ],
            }
        ],
    )
    created["tp003"].append(tp3_tender)

    for bidder, price, items, q_fname in [
        (
            "澄海矩元",
            6280000.0,
            [
                ("磷酸铁锂储能预制舱(1MWh)", "IP54带全氟己酮PACK消防", "套", 4, 1120000.0),
                ("PCS变流升压一体机", "500kW双向变流", "台", 4, 290000.0),
                ("EMS能量管理与并网保护柜", "支持峰谷套利", "套", 1, 640000.0),
            ],
            "澄海矩元_澄海储能报价单.xlsx",
        ),
        (
            "苍梧玄衡",
            6120000.0,
            [
                ("磷酸铁锂储能预制舱(1MWh)", "IP54带全氟己酮PACK消防", "套", 4, 1090000.0),
                ("PCS变流升压一体机", "500kW双向变流", "台", 4, 285000.0),
                ("EMS能量管理与并网保护柜", "支持峰谷套利", "套", 1, 620000.0),
            ],
            "苍梧玄衡_澄海储能报价单.xlsx",
        ),
    ]:
        dp = tp3_dir / f"{bidder}_投标文件.docx"
        _write_docx(
            dp,
            f"{bidder} 澄海港区微电网储能投标文件（TP-2026-003）",
            [
                {
                    "heading": "1. 储能实质性指标响应",
                    "paragraphs": [
                        f"投标单位：{bidder}，总报价：{price:,.2f} 元。",
                        "质保承诺：提供 60个月 储能整站原厂免费质保。",
                        "消防配置：每舱配置PACK级复合探测器与全氟己酮灭火装置及防爆泄压通道。",
                    ],
                }
            ],
        )
        created["tp003"].append(dp)
        xp = tp3_dir / q_fname
        _write_quotation_xlsx(xp, f"澄海港区微电网储能项目 分项报价表（{bidder}）", items)
        created["tp003"].append(xp)

    return created


if __name__ == "__main__":
    result = build_all_demo_files()
    total = sum(len(v) for v in result.values())
    print(f"Generated {total} demo files under {OUT_DIR}:")
    for key, paths in result.items():
        print(f"  [{key}] {len(paths)} files")
