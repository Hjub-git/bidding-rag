# -*- coding: utf-8 -*-
"""Phase 4: 专家评标打分、综合评审报告生成与导出 Agent (Evaluation Agent).

功能与架构：
1. 废标初审与自动剔除：
   依据 Phase 3 合规比对与偏离表结果，若投标文件判定为 FAIL 或存在实质性废标红线，直接列入废标汇总名单，
   不参与后续基准价确定与综合评分排名。
2. 技术标细粒度打分：
   技术标满分基准（默认 50 分）。无偏离得满分，负偏离按项扣减，严重缺漏加大扣分，正偏离适当奖励（上限为满分）。
3. 商务标打分（低价优先法）：
   剔除废标后的最低有效投标报价作为评标基准价（满分 40 分）。
   其他有效投标人的商务得分按照：(评标基准价 / 投标报价) * 商务满分 进行计算；支持商务负偏离扣分修正。
4. 综合得分矩阵与中标候选人推荐：
   综合得分 = 技术得分 + 商务得分 + 综合资信得分（默认 10 分）。
   严格按综合得分降序排列（同分时低价优先、技术分高者优先），推荐前 1~3 名中标候选人。
5. 《评标委员会综合评审报告》标准 Word 导出：
   基于 python-docx 渲染具备法律效力与规范排版的标准评审报告，包含项目基本概况、开标记录、废标明细、
   分项得分矩阵、推荐中标候选人表以及评标委员会成员签字栏。
"""

import io
import logging
import math
import os
import re
from datetime import datetime
from typing import Any, Dict, List, Optional, Union

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Pt, RGBColor

from app.core.docx_utils import (
    configure_chinese_fonts,
    set_cell_margins,
    set_page_margins,
    shade_cell,
)

logger = logging.getLogger("evaluation_agent")

STATUS_PASS = "PASS"
STATUS_FAIL = "FAIL"
STATUS_RISK = "RISK"

SCORE_SOURCE_EXPERT_CONSENSUS = "EXPERT_CONSENSUS"
SCORE_SOURCE_AI_DRAFT = "AI_DRAFT"


def _safe_float(value: Any, default: float = 0.0) -> float:
    """安全将值转换为有限浮点数，避免 NaN/Inf/None 传播。"""
    if value is None or isinstance(value, bool):
        return default
    try:
        num = float(value)
    except (ValueError, TypeError):
        return default
    return num if math.isfinite(num) else default


def _safe_int(value: Any, default: int = 0) -> int:
    """安全将值转换为整数。"""
    if value is None or isinstance(value, bool):
        return default
    try:
        return int(float(value))
    except (ValueError, TypeError):
        return default


def _parse_budget_limit(value: Any) -> Optional[float]:
    """解析最高投标限价/控制价（支持数字或常见人民币金额字符串）；无效或未设置返回 None。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        num = float(value)
        return num if math.isfinite(num) else None
    s = str(value).strip()
    if not s:
        return None
    s_norm = (
        s.replace(",", "")
        .replace("，", "")
        .replace("人民币", "")
        .replace("￥", "")
        .replace("¥", "")
        .strip()
    )
    multiplier = 1.0
    if "万元" in s_norm or s_norm.endswith("万"):
        multiplier = 10000.0
        s_norm = s_norm.replace("万元", "").replace("万", "").strip()
    else:
        s_norm = s_norm.replace("元", "").strip()
    m = re.fullmatch(r"[-+]?\d+(?:\.\d+)?", s_norm)
    if not m:
        return None
    try:
        num = float(m.group(0)) * multiplier
        return num if math.isfinite(num) else None
    except ValueError:
        return None


class EvaluationAgent:
    """专家评标打分与综合评审报告生成 Agent."""

    def __init__(self):
        pass

    def calculate_scores(
        self,
        tender_id: int,
        bids_data: List[Dict[str, Any]],
        compliance_reports: Optional[Union[Dict[int, Any], List[Dict[str, Any]]]] = None,
        scoring_rules: Optional[Dict[str, Any]] = None,
        tender_info: Optional[Dict[str, Any]] = None,
        expert_consensus_scores: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """依据评分规则与偏离表计算技术分、商务分、综合总分与推荐排名.

        :param tender_id: 招标项目 ID
        :param bids_data: 各投标方基础数据列表 [{bid_id, bidder_name/company_name, bid_price, ...}]
        :param compliance_reports: Phase 3 生成的各标书合规报告（可为 bid_id 映射字典或列表）
        :param scoring_rules: 评分细则与权重配置
        :param tender_info: 招标项目元数据（标题、编号、预算/最高投标限价 budget_limit 等）
        :param expert_consensus_scores: 评标委员会专家正式汇总分列表（可选）
        :return: 包含评分汇总、废标明细、推荐排名和基准价的报告字典
        """
        rules = scoring_rules or {}
        tech_max = _safe_float(rules.get("technical_max_score"), 50.0)
        biz_max = _safe_float(rules.get("business_max_score"), 40.0)
        other_max = _safe_float(rules.get("other_max_score"), 10.0)
        neg_tech_deduct = _safe_float(rules.get("negative_deviation_deduction"), 3.0)
        missing_deduct = _safe_float(rules.get("missing_deduction"), 4.0)
        pos_tech_reward = _safe_float(rules.get("positive_deviation_reward"), 1.0)
        neg_biz_deduct = _safe_float(rules.get("business_negative_deduction"), 2.0)

        raw_budget_limit = tender_info.get("budget_limit") if isinstance(tender_info, dict) else None
        budget_limit = _parse_budget_limit(raw_budget_limit)
        if budget_limit is not None and budget_limit <= 0:
            budget_limit = None

        # 整理合规报告映射表
        comp_map: Dict[int, Dict[str, Any]] = {}
        if compliance_reports:
            if isinstance(compliance_reports, dict):
                for k, v in compliance_reports.items():
                    try:
                        comp_map[int(k)] = v if isinstance(v, dict) else {}
                    except (ValueError, TypeError):
                        pass
            elif isinstance(compliance_reports, list):
                for item in compliance_reports:
                    if isinstance(item, dict) and "bid_id" in item:
                        try:
                            comp_map[int(item["bid_id"])] = item
                        except (ValueError, TypeError):
                            pass

        disqualification_summary: List[Dict[str, Any]] = []
        manual_review_warnings: List[Dict[str, Any]] = []
        valid_bids: List[Dict[str, Any]] = []

        # 1. 废标初审与剔除
        for bid in bids_data:
            bid_id = int(bid.get("bid_id", bid.get("id", 0)))
            bidder_name = (
                bid.get("bidder_name")
                or bid.get("company_name")
                or bid.get("manufacturer_name")
                or f"投标人-{bid_id}"
            )
            raw_price = bid.get("bid_price", bid.get("price", 0.0))
            bid_price = _safe_float(raw_price, 0.0)

            creport = comp_map.get(bid_id, {})
            overall_status = creport.get("overall_status", STATUS_PASS)
            disq_items = creport.get("disqualification_items") or []

            # 汇总各标书需要人工复核的条目（含 review_required_items、disqualification_items 与技术/商务偏离表中的 NEEDS_REVIEW）
            seen_warning_keys = set()

            def _append_manual_review_warning(item_dict: Dict[str, Any], default_reason: str) -> None:
                clause = (
                    item_dict.get("clause")
                    or item_dict.get("parameter_name")
                    or item_dict.get("item")
                    or "未命名条款"
                )
                param_name = item_dict.get("parameter_name") or clause
                reason = (
                    item_dict.get("reason")
                    or item_dict.get("deviation_desc")
                    or default_reason
                )
                keys = {(bid_id, str(clause)), (bid_id, str(param_name))}
                if keys & seen_warning_keys:
                    return
                seen_warning_keys.update(keys)
                manual_review_warnings.append({
                    "bid_id": bid_id,
                    "bidder_name": bidder_name,
                    "clause": clause,
                    "parameter_name": param_name,
                    "status": "NEEDS_REVIEW",
                    "reason": reason,
                    "is_starred": bool(item_dict.get("is_starred")),
                })

            for rev_item in (creport.get("review_required_items") or []):
                if not isinstance(rev_item, dict):
                    continue
                _append_manual_review_warning(rev_item, "合规审查置信度不足，需人工复核")

            for table_key in ("technical_deviation_table", "business_deviation_table"):
                for tbl_item in (creport.get(table_key) or []):
                    if not isinstance(tbl_item, dict):
                        continue
                    if str(tbl_item.get("status") or "").strip().upper() == "NEEDS_REVIEW":
                        _append_manual_review_warning(tbl_item, "合规审查置信度不足，需人工复核")

            # 判定废标红线：价格非正、超过最高投标限价、总体判定为 FAIL、或存在非空废标判定项
            is_disqualified = False
            disq_reasons = []

            if bid_price <= 0:
                is_disqualified = True
                disq_reasons.append("投标报价为零或无效")

            if budget_limit is not None and budget_limit > 0 and bid_price > budget_limit:
                is_disqualified = True
                disq_reasons.append(
                    f"投标总价（{bid_price:.2f}）超过最高投标限价/控制价（{budget_limit:.2f}）"
                )

            if overall_status == STATUS_FAIL:
                is_disqualified = True
                summary_text = creport.get("summary") or "合规审查未通过（实质性条款不符合）"
                disq_reasons.append(summary_text)

            if isinstance(disq_items, list) and len(disq_items) > 0:
                for d in disq_items:
                    if isinstance(d, dict):
                        # 契约防御：严禁把合规/正偏离/待人工复核(NEEDS_REVIEW)条目误判为废标
                        item_status = str(d.get("status") or "").strip().upper()
                        if item_status in ("COMPLIANT", "POSITIVE_DEVIATION", "PASS"):
                            continue
                        if item_status == "NEEDS_REVIEW":
                            _append_manual_review_warning(
                                d, "条款判定为 NEEDS_REVIEW，不自动废标，请人工复核"
                            )
                            continue
                        is_disqualified = True
                        clause = (
                            d.get("clause")
                            or d.get("parameter_name")
                            or d.get("item")
                            or "第3章 评标办法实质性响应条款"
                        )
                        reason = (
                            d.get("reason")
                            or d.get("deviation_desc")
                            or d.get("tender_requirement")
                            or "触发招标文件废标条款"
                        )
                        disq_reasons.append(f"{clause}: {reason}")
                    elif isinstance(d, str) and d.strip():
                        is_disqualified = True
                        disq_reasons.append(d.strip())

            if is_disqualified:
                combined_reason = "；".join(disq_reasons) if disq_reasons else "不满足招标文件实质性要求"
                disqualification_summary.append({
                    "bid_id": bid_id,
                    "bidder_name": bidder_name,
                    "bid_price": bid_price,
                    "reason": combined_reason,
                    "clause": "招标文件第一卷 投标人须知第 3.5 款否决投标条款",
                })
            else:
                valid_bids.append({
                    "bid_id": bid_id,
                    "bidder_name": bidder_name,
                    "bid_price": bid_price,
                    "delivery_period": bid.get("delivery_period", "按招标文件要求"),
                    "warranty_period": bid.get("warranty_period", "按招标文件要求"),
                    "creport": creport,
                    "raw_bid": bid,
                })

        # 2. 商务标评标基准价确定（低价优先法）
        if valid_bids:
            base_price = min(b["bid_price"] for b in valid_bids)
        else:
            base_price = 0.0

        # 3. 详细打分计算（优先采纳评标委员会专家正式汇总分，否则回退规则试算初稿）
        consensus_map: Dict[int, Dict[str, Any]] = {}
        if isinstance(expert_consensus_scores, list):
            for entry in expert_consensus_scores:
                if not isinstance(entry, dict) or "bid_id" not in entry:
                    continue
                try:
                    c_bid_id = int(entry["bid_id"])
                except (ValueError, TypeError):
                    continue
                expert_cnt = _safe_int(entry.get("submitted_expert_count"), 0)
                if expert_cnt <= 0:
                    continue
                consensus_map[c_bid_id] = {
                    "avg_technical_score": _safe_float(entry.get("avg_technical_score"), 0.0),
                    "avg_business_score": _safe_float(entry.get("avg_business_score"), 0.0),
                    "avg_total_score": _safe_float(entry.get("avg_total_score"), 0.0),
                    "submitted_expert_count": expert_cnt,
                    "extreme_trimmed": bool(entry.get("extreme_trimmed", False)),
                }

        matched_consensus = [
            consensus_map[item["bid_id"]]
            for item in valid_bids
            if item["bid_id"] in consensus_map
        ]
        use_expert_consensus = len(matched_consensus) > 0
        score_source = SCORE_SOURCE_EXPERT_CONSENSUS if use_expert_consensus else SCORE_SOURCE_AI_DRAFT
        expert_count = max((c["submitted_expert_count"] for c in matched_consensus), default=0)
        extreme_trimmed = any(c["extreme_trimmed"] for c in matched_consensus) if use_expert_consensus else False

        scoring_summary: List[Dict[str, Any]] = []

        for item in valid_bids:
            bid_id = item["bid_id"]
            bidder_name = item["bidder_name"]
            bid_price = item["bid_price"]
            creport = item["creport"]

            if use_expert_consensus and bid_id in consensus_map:
                consensus = consensus_map[bid_id]
                tech_score = round(consensus["avg_technical_score"], 2)
                biz_score = round(consensus["avg_business_score"], 2)
                total_score = round(consensus["avg_total_score"], 2)
                other_score = round(max(0.0, total_score - tech_score - biz_score), 2)
            else:
                # --- 技术标打分 ---
                tech_score = tech_max
                tech_dev_table = creport.get("technical_deviation_table") or []
                if isinstance(tech_dev_table, list):
                    for row in tech_dev_table:
                        if not isinstance(row, dict):
                            continue
                        status = row.get("status")
                        if status == "NEGATIVE_DEVIATION":
                            deduct = _safe_float(row.get("deduction"), neg_tech_deduct) if row.get("deduction") is not None else neg_tech_deduct
                            tech_score -= deduct
                        elif status == "MISSING":
                            deduct = _safe_float(row.get("deduction"), missing_deduct) if row.get("deduction") is not None else missing_deduct
                            tech_score -= deduct
                        elif status == "POSITIVE_DEVIATION":
                            reward = _safe_float(row.get("reward"), pos_tech_reward) if row.get("reward") is not None else pos_tech_reward
                            tech_score += reward

                # 约束技术分在 [0, tech_max]
                tech_score = round(max(0.0, min(tech_max, tech_score)), 2)

                # --- 商务标打分 ---
                if base_price > 0 and bid_price > 0:
                    # 标准政府采购与机电设备低价优先法：(基准价 / 投标报价) * 商务满分
                    biz_calc = (base_price / bid_price) * biz_max
                else:
                    biz_calc = 0.0

                biz_dev_table = creport.get("business_deviation_table") or []
                if isinstance(biz_dev_table, list):
                    for row in biz_dev_table:
                        if not isinstance(row, dict):
                            continue
                        status = row.get("status")
                        if status in ("NEGATIVE_DEVIATION", "MISSING"):
                            deduct = _safe_float(row.get("deduction"), neg_biz_deduct) if row.get("deduction") is not None else neg_biz_deduct
                            biz_calc -= deduct

                biz_score = round(max(0.0, min(biz_max, biz_calc)), 2)

                # --- 资信/其他分打分 ---
                other_score = other_max
                risk_count = _safe_int(creport.get("risk_count"), 0)
                if risk_count > 0:
                    other_score = max(0.0, other_score - risk_count * 1.0)
                other_score = round(other_score, 2)

                # --- 综合总分 ---
                total_score = round(tech_score + biz_score + other_score, 2)

            scoring_summary.append({
                "bid_id": bid_id,
                "bidder_name": bidder_name,
                "bid_price": bid_price,
                "delivery_period": item["delivery_period"],
                "warranty_period": item["warranty_period"],
                "technical_score": tech_score,
                "business_score": biz_score,
                "other_score": other_score,
                "total_score": total_score,
                "is_disqualified": False,
                "overall_status": creport.get("overall_status", STATUS_PASS),
                "rank": 0,
            })

        # 4. 排序与排名：按总分降序；若总分相同，按价格升序（低价优先），再按技术分降序
        scoring_summary.sort(
            key=lambda x: (-x["total_score"], x["bid_price"], -x["technical_score"], x["bid_id"])
        )

        for idx, s in enumerate(scoring_summary):
            s["rank"] = idx + 1

        # 5. 推荐中标候选人名单（第 1~3 名）
        ranking_list: List[Dict[str, Any]] = []
        for s in scoring_summary[:3]:
            ranking_list.append({
                "rank": s["rank"],
                "bid_id": s["bid_id"],
                "bidder_name": s["bidder_name"],
                "bid_price": s["bid_price"],
                "total_score": s["total_score"],
                "technical_score": s["technical_score"],
                "business_score": s["business_score"],
                "delivery_period": s["delivery_period"],
            })

        # 将被废标单位也补充进打分汇总底部，明确标记为废标
        for d in disqualification_summary:
            scoring_summary.append({
                "bid_id": d["bid_id"],
                "bidder_name": d["bidder_name"],
                "bid_price": d["bid_price"],
                "delivery_period": "-",
                "warranty_period": "-",
                "technical_score": 0.0,
                "business_score": 0.0,
                "other_score": 0.0,
                "total_score": 0.0,
                "is_disqualified": True,
                "overall_status": STATUS_FAIL,
                "disqualification_reason": d["reason"],
                "rank": None,
            })

        proj_name = ""
        proj_no = ""
        if tender_info:
            proj_name = tender_info.get("equipment_name") or tender_info.get("project_name", "")
            proj_no = tender_info.get("project_number", "")

        report_title = f"{proj_name} 评标委员会综合评审报告" if proj_name else f"项目 #{tender_id} 评标委员会综合评审报告"

        if score_source == SCORE_SOURCE_EXPERT_CONSENSUS:
            trim_clause = "，已依法剔除最高分与最低分" if extreme_trimmed else ""
            score_source_note = (
                f"本报告采用评标委员会专家正式签署汇总评分（{expert_count}名专家参与）{trim_clause}。"
            )
        else:
            score_source_note = "AI 辅助试算初稿（待评标委员会专家正式签署确认）。"

        base_price_desc = f"¥{base_price:,.2f} 元" if base_price > 0 else "无有效基准价"
        limit_desc = f"、最高投标限价 ¥{budget_limit:,.2f} 元" if budget_limit is not None else ""
        summary_text = (
            f"{score_source_note} 本项目共核验 {len(bids_data)} 家投标文件"
            f"（有效投标 {len(valid_bids)} 家，废标 {len(disqualification_summary)} 家{limit_desc}），"
            f"评标基准价为 {base_price_desc}。"
        )

        return {
            "tender_id": tender_id,
            "report_title": report_title.strip(),
            "project_name": proj_name,
            "project_number": proj_no,
            "score_source": score_source,
            "score_source_note": score_source_note,
            "expert_count": expert_count,
            "extreme_trimmed": extreme_trimmed,
            "summary": summary_text,
            "budget_limit": budget_limit,
            "base_price": base_price,
            "price_benchmark": base_price,
            "scoring_rules": {
                "technical_max_score": tech_max,
                "business_max_score": biz_max,
                "other_max_score": other_max,
                "price_scoring_method": "低价优先法（以最低有效投标价为基准价）",
            },
            "scoring_summary": scoring_summary,
            "ranking_list": ranking_list,
            "disqualification_summary": disqualification_summary,
            "manual_review_warnings": manual_review_warnings,
            "valid_bid_count": len(valid_bids),
            "disqualified_count": len(disqualification_summary),
            "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }

    # -------------------------------------------------------------------------
    # Word 文档导出渲染
    # -------------------------------------------------------------------------

    @staticmethod
    def _configure_fonts(doc: Document) -> None:
        """全局中文字体（微软雅黑）与字号适配."""
        configure_chinese_fonts(doc, font_name="Microsoft YaHei", size_pt=10.5, color_rgb=(0x33, 0x33, 0x33))

    @staticmethod
    def _shade_cell(cell, fill_hex: str) -> None:
        """单元格背景着色."""
        shade_cell(cell, fill_hex)

    @staticmethod
    def _set_cell_margins(cell, top: int = 120, bottom: int = 120, left: int = 160, right: int = 160) -> None:
        """设置单元格内部边距（单位 dxa，20 dxa = 1 pt）."""
        set_cell_margins(cell, top=top, bottom=bottom, left=left, right=right)

    def generate_evaluation_docx(
        self,
        report_data: Dict[str, Any],
        output_path: Optional[str] = None,
    ) -> bytes:
        """基于标准评审业务模板生成排版庄重、法律严密的《评标委员会综合评审报告》Word 文档.

        :param report_data: calculate_scores 返回的完整报告结构
        :param output_path: 可选保存文件的磁盘绝对路径
        :return: 生成的 docx 二进制字节流
        """
        doc = Document()
        self._configure_fonts(doc)

        # 页面边距配置：A4 规格，标准页边距 (上下 2.54cm，左右 2.8cm)
        set_page_margins(doc, top_inches=1.0, bottom_inches=1.0, left_inches=1.1, right_inches=1.1)

        title = report_data.get("report_title") or "评标委员会综合评审报告"
        proj_name = report_data.get("project_name") or "机电设备采购与安装项目"
        proj_no = report_data.get("project_number") or "-"
        tender_id = report_data.get("tender_id") or "-"
        generated_at = report_data.get("generated_at") or datetime.now().strftime("%Y-%m-%d")
        base_price = _safe_float(
            report_data.get("base_price", report_data.get("price_benchmark", 0.0)), 0.0
        )
        score_source = str(report_data.get("score_source") or SCORE_SOURCE_AI_DRAFT).strip().upper()
        expert_count = _safe_int(report_data.get("expert_count"), 0)
        extreme_trimmed = bool(report_data.get("extreme_trimmed", False))
        score_source_note = str(report_data.get("score_source_note") or "").strip()
        if not score_source_note:
            if score_source == SCORE_SOURCE_EXPERT_CONSENSUS:
                trim_clause = "，已依法剔除最高分与最低分" if extreme_trimmed else ""
                score_source_note = (
                    f"本报告采用评标委员会专家正式签署汇总评分（{expert_count}名专家参与）{trim_clause}。"
                )
            else:
                score_source_note = "AI 辅助试算初稿（待评标委员会专家正式签署确认）。"
        summary_text = str(report_data.get("summary") or "").strip()

        scoring_summary = report_data.get("scoring_summary") or []
        ranking_list = report_data.get("ranking_list") or []
        disq_summary = report_data.get("disqualification_summary") or []

        # ---------------------------------------------------------
        # 1. 报告大标题
        # ---------------------------------------------------------
        p_title = doc.add_paragraph()
        p_title.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p_title.paragraph_format.space_before = Pt(12)
        p_title.paragraph_format.space_after = Pt(8)
        run_title = p_title.add_run(title)
        run_title.font.size = Pt(18)
        run_title.font.bold = True
        run_title.font.color.rgb = RGBColor(0x1E, 0x3A, 0x8A)  # Navy Deep Blue

        p_sub = doc.add_paragraph()
        p_sub.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p_sub.paragraph_format.space_after = Pt(8)
        run_sub = p_sub.add_run(f"项目编号：{proj_no}    评审日期：{generated_at.split(' ')[0]}")
        run_sub.font.size = Pt(10.5)
        run_sub.font.color.rgb = RGBColor(0x64, 0x74, 0x8B)

        p_source_banner = doc.add_paragraph()
        p_source_banner.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p_source_banner.paragraph_format.space_after = Pt(16)
        run_banner = p_source_banner.add_run(f"【评审声明】{score_source_note}")
        run_banner.font.size = Pt(10.5)
        run_banner.font.bold = True
        run_banner.font.color.rgb = (
            RGBColor(0x04, 0x78, 0x57)
            if score_source == SCORE_SOURCE_EXPERT_CONSENSUS
            else RGBColor(0xB4, 0x53, 0x09)
        )

        # ---------------------------------------------------------
        # 2. 一、项目基本概况
        # ---------------------------------------------------------
        h1 = doc.add_paragraph()
        h1.paragraph_format.space_before = Pt(14)
        h1.paragraph_format.space_after = Pt(6)
        r = h1.add_run("一、项目基本概况")
        r.font.size = Pt(13)
        r.font.bold = True
        r.font.color.rgb = RGBColor(0x0F, 0x17, 0x2A)

        score_source_label = (
            f"评标委员会专家正式汇总（{expert_count}名专家）"
            if score_source == SCORE_SOURCE_EXPERT_CONSENSUS
            else "AI 辅助试算初稿（待专家确认）"
        )
        info_table = doc.add_table(rows=4, cols=4)
        info_table.style = "Table Grid"
        info_table.alignment = WD_TABLE_ALIGNMENT.CENTER
        info_matrix = [
            ("项目名称", proj_name, "项目编号", proj_no),
            ("标段/项目ID", str(tender_id), "评标办法", "综合评估法（低价优先法）"),
            ("评标基准价", f"¥ {base_price:,.2f} 元" if base_price > 0 else "无有效基准价", "有效投标数量", f"{report_data.get('valid_bid_count', 0)} 家"),
            ("评分数据来源", score_source_label, "废标/无效数量", f"{report_data.get('disqualified_count', 0)} 家"),
        ]
        for row_idx, row_data in enumerate(info_matrix):
            cells = info_table.rows[row_idx].cells
            for col_idx, text in enumerate(row_data):
                cells[col_idx].text = ""
                p = cells[col_idx].paragraphs[0]
                p.alignment = WD_ALIGN_PARAGRAPH.LEFT
                run = p.add_run(text)
                run.font.size = Pt(9.5)
                self._set_cell_margins(cells[col_idx], top=100, bottom=100, left=140, right=140)
                if col_idx in (0, 2):
                    self._shade_cell(cells[col_idx], "F1F5F9")
                    run.font.bold = True

        # ---------------------------------------------------------
        # 3. 二、开标情况一览表
        # ---------------------------------------------------------
        doc.add_paragraph()
        h2 = doc.add_paragraph()
        h2.paragraph_format.space_before = Pt(14)
        h2.paragraph_format.space_after = Pt(6)
        r = h2.add_run("二、开标情况一览")
        r.font.size = Pt(13)
        r.font.bold = True
        r.font.color.rgb = RGBColor(0x0F, 0x17, 0x2A)

        total_bids = len(scoring_summary)
        open_table = doc.add_table(rows=1 + max(1, total_bids), cols=5)
        open_table.style = "Table Grid"
        open_table.alignment = WD_TABLE_ALIGNMENT.CENTER
        headers_open = ["序号", "投标人名称", "投标报价（元）", "交货工期", "初审状态"]
        hdr_cells = open_table.rows[0].cells
        for i, h in enumerate(headers_open):
            hdr_cells[i].text = ""
            p = hdr_cells[i].paragraphs[0]
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            run = p.add_run(h)
            run.font.bold = True
            run.font.size = Pt(9.5)
            self._shade_cell(hdr_cells[i], "1E3A8A")
            run.font.color.rgb = RGBColor(0xFF, 0xFF, 0xFF)
            self._set_cell_margins(hdr_cells[i], top=120, bottom=120)

        if total_bids == 0:
            row_cells = open_table.rows[1].cells
            row_cells[0].merge(row_cells[4])
            row_cells[0].paragraphs[0].add_run("暂无投标方递交记录").font.size = Pt(9.5)
        else:
            for idx, item in enumerate(scoring_summary):
                row_cells = open_table.rows[idx + 1].cells
                status_txt = "废标/无效" if item.get("is_disqualified") else "符合要求"
                vals = [
                    str(idx + 1),
                    item.get("bidder_name", "-"),
                    f"¥ {item.get('bid_price', 0.0):,.2f}",
                    str(item.get("delivery_period", "-")),
                    status_txt,
                ]
                for c_idx, val in enumerate(vals):
                    row_cells[c_idx].text = ""
                    p = row_cells[c_idx].paragraphs[0]
                    p.alignment = WD_ALIGN_PARAGRAPH.CENTER if c_idx != 1 else WD_ALIGN_PARAGRAPH.LEFT
                    run = p.add_run(val)
                    run.font.size = Pt(9.5)
                    self._set_cell_margins(row_cells[c_idx], top=90, bottom=90)
                    if c_idx == 4 and item.get("is_disqualified"):
                        run.font.color.rgb = RGBColor(0xDC, 0x26, 0x26)
                        run.font.bold = True

        # ---------------------------------------------------------
        # 4. 三、符合性审查与废标情况汇总
        # ---------------------------------------------------------
        doc.add_paragraph()
        h3 = doc.add_paragraph()
        h3.paragraph_format.space_before = Pt(14)
        h3.paragraph_format.space_after = Pt(6)
        r = h3.add_run("三、符合性审查与废标情况汇总")
        r.font.size = Pt(13)
        r.font.bold = True
        r.font.color.rgb = RGBColor(0x0F, 0x17, 0x2A)

        p_disq_intro = doc.add_paragraph()
        p_disq_intro.paragraph_format.space_after = Pt(6)
        if disq_summary:
            p_disq_intro.add_run(
                f"经评标委员会审查，本项目共有 {len(disq_summary)} 家投标人因未通过实质性响应或触发废标红线，依法作否决投标处理："
            ).font.size = Pt(10)

            disq_table = doc.add_table(rows=1 + len(disq_summary), cols=4)
            disq_table.style = "Table Grid"
            disq_table.alignment = WD_TABLE_ALIGNMENT.CENTER
            disq_headers = ["序号", "废标单位名称", "废标条款依据", "具体否决原因"]
            for i, h in enumerate(disq_headers):
                c = disq_table.rows[0].cells[i]
                c.text = ""
                p = c.paragraphs[0]
                p.alignment = WD_ALIGN_PARAGRAPH.CENTER
                run = p.add_run(h)
                run.font.bold = True
                run.font.size = Pt(9.5)
                self._shade_cell(c, "FEE2E2")  # Light red header
                run.font.color.rgb = RGBColor(0x99, 0x1B, 0x1B)
                self._set_cell_margins(c, top=100, bottom=100)

            for idx, d in enumerate(disq_summary):
                row_cells = disq_table.rows[idx + 1].cells
                d_vals = [
                    str(idx + 1),
                    d.get("bidder_name", "-"),
                    d.get("clause", "招标文件实质性条款要求"),
                    d.get("reason", "未满足招标文件要求"),
                ]
                for c_idx, val in enumerate(d_vals):
                    row_cells[c_idx].text = ""
                    p = row_cells[c_idx].paragraphs[0]
                    p.alignment = WD_ALIGN_PARAGRAPH.CENTER if c_idx == 0 else WD_ALIGN_PARAGRAPH.LEFT
                    run = p.add_run(val)
                    run.font.size = Pt(9.5)
                    self._set_cell_margins(row_cells[c_idx], top=90, bottom=90)
                    if c_idx == 3:
                        run.font.color.rgb = RGBColor(0xB9, 0x1C, 0x1C)
        else:
            p_disq_intro.add_run(
                "经评标委员会对所有投标文件的资质、有效性及实质性响应内容严格初审，所有投标单位均符合招标文件要求，无废标或否决投标情形。"
            ).font.size = Pt(10)

        # ---------------------------------------------------------
        # 5. 四、评标委员会详细评审与综合得分矩阵
        # ---------------------------------------------------------
        doc.add_paragraph()
        h4 = doc.add_paragraph()
        h4.paragraph_format.space_before = Pt(14)
        h4.paragraph_format.space_after = Pt(6)
        r = h4.add_run("四、详细评审与综合得分表")
        r.font.size = Pt(13)
        r.font.bold = True
        r.font.color.rgb = RGBColor(0x0F, 0x17, 0x2A)

        p_score_intro = doc.add_paragraph()
        p_score_intro.paragraph_format.space_after = Pt(6)
        r_score_intro = p_score_intro.add_run(summary_text or score_source_note)
        r_score_intro.font.size = Pt(10)

        score_headers = ["排序", "投标人名称", "技术标得分", "商务标得分", "资信其他分", "综合总分", "评审结论"]
        valid_bids_sorted = [s for s in scoring_summary if not s.get("is_disqualified")]
        score_table = doc.add_table(rows=1 + max(1, len(valid_bids_sorted)), cols=7)
        score_table.style = "Table Grid"
        score_table.alignment = WD_TABLE_ALIGNMENT.CENTER
        for i, h in enumerate(score_headers):
            c = score_table.rows[0].cells[i]
            c.text = ""
            p = c.paragraphs[0]
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            run = p.add_run(h)
            run.font.bold = True
            run.font.size = Pt(9.5)
            self._shade_cell(c, "1E3A8A")
            run.font.color.rgb = RGBColor(0xFF, 0xFF, 0xFF)
            self._set_cell_margins(c, top=120, bottom=120)

        if not valid_bids_sorted:
            row_cells = score_table.rows[1].cells
            row_cells[0].merge(row_cells[6])
            row_cells[0].paragraphs[0].add_run("无有效投标方进入详细打分程序").font.size = Pt(9.5)
        else:
            for idx, item in enumerate(valid_bids_sorted):
                row_cells = score_table.rows[idx + 1].cells
                rank = item.get("rank", idx + 1)
                rank_str = f"第 {rank} 名" if rank else "-"
                row_vals = [
                    rank_str,
                    item.get("bidder_name", "-"),
                    f"{item.get('technical_score', 0.0):.2f}",
                    f"{item.get('business_score', 0.0):.2f}",
                    f"{item.get('other_score', 0.0):.2f}",
                    f"{item.get('total_score', 0.0):.2f}",
                    "推荐候选" if rank and rank <= 3 else "有效标",
                ]
                for c_idx, val in enumerate(row_vals):
                    row_cells[c_idx].text = ""
                    p = row_cells[c_idx].paragraphs[0]
                    p.alignment = WD_ALIGN_PARAGRAPH.LEFT if c_idx == 1 else WD_ALIGN_PARAGRAPH.CENTER
                    run = p.add_run(val)
                    run.font.size = Pt(9.5)
                    self._set_cell_margins(row_cells[c_idx], top=90, bottom=90)
                    if c_idx == 0 and rank == 1:
                        run.font.bold = True
                        run.font.color.rgb = RGBColor(0xB4, 0x53, 0x09)  # Gold
                    if c_idx == 5:
                        run.font.bold = True

        # ---------------------------------------------------------
        # 6. 五、推荐中标候选人名单
        # ---------------------------------------------------------
        doc.add_paragraph()
        h5 = doc.add_paragraph()
        h5.paragraph_format.space_before = Pt(14)
        h5.paragraph_format.space_after = Pt(6)
        r = h5.add_run("五、推荐中标候选人名单")
        r.font.size = Pt(13)
        r.font.bold = True
        r.font.color.rgb = RGBColor(0x0F, 0x17, 0x2A)

        cand_headers = ["候选人位次", "中标候选人名称", "投标报价（元）", "综合得分", "工期承诺"]
        cand_table = doc.add_table(rows=1 + max(1, len(ranking_list)), cols=5)
        cand_table.style = "Table Grid"
        cand_table.alignment = WD_TABLE_ALIGNMENT.CENTER
        for i, h in enumerate(cand_headers):
            c = cand_table.rows[0].cells[i]
            c.text = ""
            p = c.paragraphs[0]
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            run = p.add_run(h)
            run.font.bold = True
            run.font.size = Pt(9.5)
            self._shade_cell(c, "047857")  # Deep Emerald
            run.font.color.rgb = RGBColor(0xFF, 0xFF, 0xFF)
            self._set_cell_margins(c, top=120, bottom=120)

        if not ranking_list:
            row_cells = cand_table.rows[1].cells
            row_cells[0].merge(row_cells[4])
            row_cells[0].paragraphs[0].add_run("未能产生有效推荐中标候选人").font.size = Pt(9.5)
        else:
            rank_names = ["第一中标候选人", "第二中标候选人", "第三中标候选人"]
            for idx, cand in enumerate(ranking_list):
                row_cells = cand_table.rows[idx + 1].cells
                name_badge = rank_names[idx] if idx < len(rank_names) else f"第{idx+1}中标候选人"
                cand_vals = [
                    name_badge,
                    cand.get("bidder_name", "-"),
                    f"¥ {cand.get('bid_price', 0.0):,.2f}",
                    f"{cand.get('total_score', 0.0):.2f} 分",
                    str(cand.get("delivery_period", "-")),
                ]
                for c_idx, val in enumerate(cand_vals):
                    row_cells[c_idx].text = ""
                    p = row_cells[c_idx].paragraphs[0]
                    p.alignment = WD_ALIGN_PARAGRAPH.LEFT if c_idx == 1 else WD_ALIGN_PARAGRAPH.CENTER
                    run = p.add_run(val)
                    run.font.size = Pt(9.5)
                    self._set_cell_margins(row_cells[c_idx], top=100, bottom=100)
                    if c_idx == 0:
                        run.font.bold = True
                        if idx == 0:
                            self._shade_cell(row_cells[c_idx], "FEF3C7")  # Gold accent
                            run.font.color.rgb = RGBColor(0x92, 0x40, 0x0E)
                    if c_idx == 3:
                        run.font.bold = True

        # ---------------------------------------------------------
        # 7. 六、评标委员会成员签字栏
        # ---------------------------------------------------------
        doc.add_paragraph()
        h6 = doc.add_paragraph()
        h6.paragraph_format.space_before = Pt(16)
        h6.paragraph_format.space_after = Pt(8)
        r = h6.add_run("六、评标委员会成员签字确认")
        r.font.size = Pt(13)
        r.font.bold = True
        r.font.color.rgb = RGBColor(0x0F, 0x17, 0x2A)

        p_sign_note = doc.add_paragraph()
        p_sign_note.paragraph_format.space_after = Pt(8)
        p_sign_note.add_run(
            "评标委员会全体成员已确认上述评标全过程公平、公正、科学、合法，各评审分项记录属实，对最终评审结论及推荐候选人无异议："
        ).font.size = Pt(10)

        sign_table = doc.add_table(rows=5, cols=4)
        sign_table.style = "Table Grid"
        sign_table.alignment = WD_TABLE_ALIGNMENT.CENTER
        sign_matrix = [
            ("专家组职责", "专家姓名", "签名确认", "签署日期"),
            ("评标委员会主任", "", "", "    年   月   日"),
            ("技术评审专家", "", "", "    年   月   日"),
            ("商务/经济专家", "", "", "    年   月   日"),
            ("监督代表/公证员", "", "", "    年   月   日"),
        ]
        for r_idx, r_data in enumerate(sign_matrix):
            cells = sign_table.rows[r_idx].cells
            for c_idx, txt in enumerate(r_data):
                cells[c_idx].text = ""
                p = cells[c_idx].paragraphs[0]
                p.alignment = WD_ALIGN_PARAGRAPH.CENTER
                run = p.add_run(txt)
                run.font.size = Pt(9.5)
                self._set_cell_margins(cells[c_idx], top=120, bottom=120)
                if r_idx == 0:
                    self._shade_cell(cells[c_idx], "F1F5F9")
                    run.font.bold = True

        # 保存字节流与可选路径
        buffer = io.BytesIO()
        doc.save(buffer)
        docx_bytes = buffer.getvalue()

        if output_path:
            os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
            with open(output_path, "wb") as f:
                f.write(docx_bytes)

        return docx_bytes
