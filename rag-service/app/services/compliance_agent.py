# -*- coding: utf-8 -*-
"""Phase 3: 跨文档合规比对与偏离表生成 Agent (Cross-Document Compliance Agent).

功能与架构：
1. 结构化条款抽取：优先解析 Markdown 表格行与带编号/星号条款（★/▲/必须/不得/否决），保留章节、chunk_id 与 bbox；
2. 基于 RAG / 向量检索对投标文件（scoped to bid_doc_id）进行定向召回与并发对齐（asyncio.Semaphore(5) + 复用 AsyncClient）；
3. 带单位归一化的确定性数值引擎（kW/W、万元/元、GB/MB/TB、年/月/日/天、小时/分钟），自动过滤条款序号防误判；
4. 严格废标契约：disqualification_items 仅收录真正触发废标（status != COMPLIANT/POSITIVE_DEVIATION）的红线条款，
   并统一输出 parameter_name/clause、tender_requirement、deviation_desc/reason，与 EvaluationAgent 100% 契约对齐；
5. 优雅降级与 Prometheus 监控打点（compliance_check_duration_seconds）。
"""

import asyncio
import json
import logging
import math
import re
import time
from typing import Any, Dict, List, Optional, Tuple

import httpx

from app.agents.tools import score_query_against_text, split_bid_content_paragraphs
from app.core.circuit_breaker import deepseek_circuit_breaker
from app.core.config import Config
from app.core.llm_utils import (
    deepseek_trust_env,
    extract_first_json_object,
    is_usable_deepseek_key,
    resolve_deepseek_endpoint,
)
from app.core.metrics import COMPLIANCE_CHECK_DURATION

logger = logging.getLogger("rag_qa")

# 针对招标文件的核心审查维度探针
_TENDER_REQUIREMENT_PROBES = [
    ("废标红线", "否决投标 废标 无效投标 实质性要求 星号 ★ 不得有负偏离 资格审查不合格"),
    ("技术参数", "主要技术参数 规格型号 额定功率 精度 关键指标 带*号条款 必须满足"),
    ("商务条款", "交货期 工期 免费质保期 付款方式 支付比例 投标保证金 售后服务响应"),
    ("资质审查", "投标人资质 营业执照 生产许可 经营许可证 授权委托书 业绩要求 审计报告"),
]

# 状态枚举常量
STATUS_COMPLIANT = "COMPLIANT"
STATUS_NEGATIVE_DEVIATION = "NEGATIVE_DEVIATION"
STATUS_POSITIVE_DEVIATION = "POSITIVE_DEVIATION"
STATUS_MISSING = "MISSING"
STATUS_NEEDS_REVIEW = "NEEDS_REVIEW"

_VALID_CLAUSE_STATUSES = {
    STATUS_COMPLIANT,
    STATUS_NEGATIVE_DEVIATION,
    STATUS_POSITIVE_DEVIATION,
    STATUS_MISSING,
    STATUS_NEEDS_REVIEW,
}

# 置信度常量
CONFIDENCE_HIGH = "HIGH"
CONFIDENCE_MEDIUM = "MEDIUM"
CONFIDENCE_LOW = "LOW"

# 总体合规状态
OVERALL_PASS = "PASS"
OVERALL_FAIL = "FAIL"
OVERALL_RISK = "RISK"

# 物理与商务单位归一化表：unit_key -> (dimension, factor_to_base, base_unit_display)
_UNIT_SPEC: Dict[str, Tuple[str, float, str]] = {
    # 功率 -> W
    "mw": ("power", 1_000_000.0, "W"),
    "兆瓦": ("power", 1_000_000.0, "W"),
    "kw": ("power", 1_000.0, "W"),
    "千瓦": ("power", 1_000.0, "W"),
    "w": ("power", 1.0, "W"),
    "瓦": ("power", 1.0, "W"),
    # 金额 -> 元
    "亿元": ("money", 100_000_000.0, "元"),
    "亿": ("money", 100_000_000.0, "元"),
    "万元": ("money", 10_000.0, "元"),
    "万": ("money", 10_000.0, "元"),
    "千元": ("money", 1_000.0, "元"),
    "元": ("money", 1.0, "元"),
    # 存储 -> MB
    "tb": ("storage", 1_048_576.0, "MB"),
    "gb": ("storage", 1_024.0, "MB"),
    "mb": ("storage", 1.0, "MB"),
    "kb": ("storage", 1.0 / 1_024.0, "MB"),
    # 时间 -> 分钟 (min)
    "年": ("time", 365.0 * 24.0 * 60.0, "分钟"),
    "个月": ("time", 30.0 * 24.0 * 60.0, "分钟"),
    "月": ("time", 30.0 * 24.0 * 60.0, "分钟"),
    "日历天": ("time", 24.0 * 60.0, "分钟"),
    "工作日": ("time", 24.0 * 60.0, "分钟"),
    "天": ("time", 24.0 * 60.0, "分钟"),
    "日": ("time", 24.0 * 60.0, "分钟"),
    "小时": ("time", 60.0, "分钟"),
    "时": ("time", 60.0, "分钟"),
    "h": ("time", 60.0, "分钟"),
    "hr": ("time", 60.0, "分钟"),
    "分钟": ("time", 1.0, "分钟"),
    "分": ("time", 1.0, "分钟"),
    "min": ("time", 1.0, "分钟"),
    "秒": ("time", 1.0 / 60.0, "分钟"),
    # 百分比 -> %
    "%": ("percent", 1.0, "%"),
}

# 按长度降序排列单位模式，确保 "万元" 优先于 "万"、"日历天" 优先于 "日"、"kW" 优先于 "W"
_UNIT_PATTERN = "|".join(
    re.escape(u) for u in sorted(_UNIT_SPEC.keys(), key=len, reverse=True)
)

# 条款编号清洗模式：仅剔除“第X条/章/款”及位于句首/分句首的序号（如 “3.1 ”、“3.1.2 ”、“(1)”、“1、”），
# 绝不误删句中正常的小数金额或技术参数（如 “不超过 630.00 万元”、“0.5 mm”）。
_CLAUSE_CN_RE = re.compile(r"(?:[★▲*]+\s*)?第[一二三四五六七八九十百千\d]+[章节条款项部篇]")
_CLAUSE_LEAD_NUM_RE = re.compile(
    r"(?:^|(?<=[\n;；。]))"
    r"\s*(?:[★▲*]+\s*)?"
    r"(?:"
    r"\d+(?:\.\d+){1,4}(?=\s*(?:[\u4e00-\u9fffA-Za-z★▲*第（(]|$))"
    r"|\d+[、.)）]\s*"
    r"|[（(]\d+[)）]\s*"
    r")",
)

_MD_TABLE_SEP_RE = re.compile(r"^\s*\|?(?:\s*:?-{2,}:?\s*\|)+\s*:?-{2,}:?\s*\|?\s*$")
_STAR_OR_MANDATORY_RE = re.compile(r"(★|▲|\*号|星号|否决|废标|无效投标|必须|不得|实质性)")
_NUMBERED_CLAUSE_RE = re.compile(
    r"^\s*(?:[★▲*]\s*)?(?:第[一二三四五六七八九十百千\d]+[章节条款项]|\d+(?:\.\d+){0,3}[\s、.)）]|[（(]\d+[)）])"
)
_UNCERTAIN_PERIOD_RE = re.compile(r"(弹性|浮动|视现场|待协商|另行约定|暂定)")


def strip_clause_numbers(text: str) -> str:
    """移除条款序号（如 '3.1'、'第2条'、'(1)'），避免规则引擎将序号误识别为参数数值。"""
    if not text:
        return ""
    # 先剥离句首多级数字序号（如 "3.1.2 第2条 ..."），再剥离中文条款号（如 "第2条"）
    cleaned = _CLAUSE_LEAD_NUM_RE.sub(" ", text)
    cleaned = _CLAUSE_CN_RE.sub(" ", cleaned)
    # 若剥离中文条款号后句首暴露出紧随的编号（如 "第2条 (1) ..."），再清理一次句首编号
    cleaned = _CLAUSE_LEAD_NUM_RE.sub(" ", cleaned)
    return cleaned


def normalize_unit_value(value: float, unit: Optional[str]) -> Tuple[Optional[str], float, str]:
    """将 (数值, 单位) 归一化到同量纲基准单位，返回 (dimension, normalized_value, base_unit_display)。"""
    if not unit:
        return None, float(value), ""
    key = unit.strip().lower()
    spec = _UNIT_SPEC.get(key)
    if spec is None:
        return None, float(value), unit.strip()
    dim, factor, base_unit = spec
    return dim, float(value) * factor, base_unit


def extract_quantities_with_units(text: str) -> List[Tuple[float, str, Optional[str], float, str]]:
    """提取清洗条款序号后的全部带单位/纯数值，返回 [(raw_val, raw_unit, dim, norm_val, base_unit), ...]。"""
    cleaned = strip_clause_numbers(text)
    if not cleaned:
        return []
    # 忽略类似 "ISO9001" / "GB/T19001" 等字母紧连的标准编号中的数字
    pattern = re.compile(
        rf"(?<![A-Za-z0-9_.])(\d+(?:\.\d+)?)\s*(?:个)?({_UNIT_PATTERN})?(?![A-Za-z0-9_])",
        re.IGNORECASE,
    )
    out: List[Tuple[float, str, Optional[str], float, str]] = []
    for m in pattern.finditer(cleaned):
        raw_val = float(m.group(1))
        raw_unit = (m.group(2) or "").strip()
        dim, norm_val, base_unit = normalize_unit_value(raw_val, raw_unit)
        out.append((raw_val, raw_unit, dim, norm_val, base_unit))
    return out


async def _call_deepseek_alignment(
    tender_req: str,
    bid_chunk: str,
    category: str,
    timeout: float = 30.0,
    client: Optional[httpx.AsyncClient] = None,
    respect_circuit_breaker: bool = True,
) -> Optional[Dict[str, Any]]:
    """调用 LLM 进行语义对齐与偏离判定，复用共享 AsyncClient；熔断开启或异常时返回降级信号/None。"""
    if not is_usable_deepseek_key():
        return None

    if respect_circuit_breaker and not deepseek_circuit_breaker.allow_request():
        deepseek_circuit_breaker.record_fallback()
        return {"_circuit_open": True}

    api_key = (Config.DEEPSEEK_API_KEY or "").strip()
    endpoint = resolve_deepseek_endpoint()
    system_prompt = (
        "你是一位严谨的政府采购与招投标合规审查专家。\n"
        "任务：根据给定的【招标文件要求】与【投标文件响应片段】，逐条比对判定响应状态并分析偏离。\n"
        "判定结果必须为以下五种之一：\n"
        "- COMPLIANT: 合规/无偏离（完全响应或优于指标且无负偏离）\n"
        "- NEGATIVE_DEVIATION: 负偏离/不达标（参数指标低于要求、工期超期、质保不足、未满足★废标项）\n"
        "- POSITIVE_DEVIATION: 正偏离/优于要求（质保期更长、性能更优、服务承诺更好）\n"
        "- MISSING: 未响应/缺漏（已高置信定位对应位置但响应为空或明确不提供）\n"
        "- NEEDS_REVIEW: 证据不足/表述含糊/需人工复核（无法确凿判定合规或偏离时必须选此项，严禁默认放行）\n"
        "必须且仅返回一个合法的 JSON 对象，格式如下：\n"
        "{\n"
        '  "status": "COMPLIANT|NEGATIVE_DEVIATION|POSITIVE_DEVIATION|MISSING|NEEDS_REVIEW",\n'
        '  "bid_response": "提炼的投标响应摘要说明",\n'
        '  "deviation_desc": "偏离情况具体说明",\n'
        '  "confidence": "HIGH|MEDIUM|LOW"\n'
        "}"
    )
    user_prompt = (
        f"条款分类：{category}\n"
        f"【招标文件要求】：\n{tender_req}\n\n"
        f"【投标文件响应片段】：\n{bid_chunk}\n"
    )

    payload = {
        "model": Config.DEEPSEEK_MODEL,
        "temperature": 0.0,
        "max_tokens": 500,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    try:
        if client is not None:
            resp = await client.post(endpoint, json=payload, headers=headers)
        else:
            async with httpx.AsyncClient(trust_env=deepseek_trust_env(), timeout=timeout) as local_client:
                resp = await local_client.post(endpoint, json=payload, headers=headers)
        if resp.status_code == 200:
            data = resp.json()
            content = (((data.get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()
            parsed_json = extract_first_json_object(content)
            if parsed_json:
                parsed_obj = json.loads(parsed_json)
                if isinstance(parsed_obj, dict):
                    usage = data.get("usage") or {}
                    p_tok = int(usage.get("prompt_tokens") or 0)
                    c_tok = int(usage.get("completion_tokens") or 0)
                    t_tok = int(usage.get("total_tokens") or (p_tok + c_tok) or 0)
                    parsed_obj["_usage"] = {
                        "prompt_tokens": p_tok,
                        "completion_tokens": c_tok,
                        "total_tokens": t_tok,
                    }
                    if respect_circuit_breaker:
                        deepseek_circuit_breaker.record_success()
                else:
                    if respect_circuit_breaker:
                        deepseek_circuit_breaker.record_failure()
                return parsed_obj
            if respect_circuit_breaker:
                deepseek_circuit_breaker.record_failure()
        else:
            if respect_circuit_breaker:
                deepseek_circuit_breaker.record_failure()
            logger.warning("LLM alignment returned HTTP %s", resp.status_code)
    except Exception as e:
        if respect_circuit_breaker:
            deepseek_circuit_breaker.record_failure()
        logger.debug("LLM alignment call skipped/failed: %s", e)
    return None


def parse_period_to_days(text: str) -> Optional[int]:
    """提取文本中的天数/月数/年数换算为日历天数（自动剔除条款编号）。"""
    if not text:
        return None
    cleaned = strip_clause_numbers(text)
    m_days = re.search(r"(\d+)\s*(?:个)?(?:日历天|工作日|天|日)", cleaned)
    if m_days:
        return int(m_days.group(1))
    m_months = re.search(r"(\d+)\s*(?:个)?月", cleaned)
    if m_months:
        return int(m_months.group(1)) * 30
    m_years = re.search(r"(\d+)\s*年", cleaned)
    if m_years:
        return int(m_years.group(1)) * 365
    return None


def parse_warranty_to_months(text: str) -> Optional[int]:
    """提取文本中的质保期换算为月数（自动剔除条款编号）。"""
    if not text:
        return None
    cleaned = strip_clause_numbers(text)
    m_months = re.search(r"(\d+)\s*(?:个)?月", cleaned)
    if m_months:
        return int(m_months.group(1))
    m_years = re.search(r"(\d+)\s*年", cleaned)
    if m_years:
        return int(m_years.group(1)) * 12
    m_days = re.search(r"(\d+)\s*(?:个)?(?:日历天|工作日|天|日)", cleaned)
    if m_days:
        return max(1, int(m_days.group(1)) // 30)
    return None


def parse_numeric_constraint_with_unit(
    text: str,
) -> Optional[Tuple[str, float, str, Optional[str], float, str]]:
    """提取带单位归一化的数值约束 (op, raw_val, raw_unit, dim, norm_val, base_unit)。

    支持精确区分 >=、<=、>、<、==，并自动剥离条款编号防误匹配。
    """
    if not text:
        return None
    cleaned = strip_clause_numbers(text)

    # 1) <= 约束（优先匹配否定组合词，避免被“超过/大于”误拆）
    m_le = re.search(
        rf"(≤|<=|不得超过|不超过|不高于|不大于|最多|至多|最高投标限价为?|最高限价为?|最高)\s*(\d+(?:\.\d+)?)\s*(?:个)?({_UNIT_PATTERN})?",
        cleaned,
        re.IGNORECASE,
    )
    if m_le:
        val = float(m_le.group(2))
        unit = (m_le.group(3) or "").strip()
        dim, norm_val, base_unit = normalize_unit_value(val, unit)
        return ("<=", val, unit, dim, norm_val, base_unit)

    # 2) >= 约束
    m_ge = re.search(
        rf"(≥|>=|不得小于|不小于|不少于|不得低于|不低于|至少|最低)\s*(\d+(?:\.\d+)?)\s*(?:个)?({_UNIT_PATTERN})?",
        cleaned,
        re.IGNORECASE,
    )
    if m_ge:
        val = float(m_ge.group(2))
        unit = (m_ge.group(3) or "").strip()
        dim, norm_val, base_unit = normalize_unit_value(val, unit)
        return (">=", val, unit, dim, norm_val, base_unit)

    # 3) 严格 < 约束（如 "< 3秒"、"小于 50ms"、"低于 100"）
    m_lt = re.search(
        rf"(?<![<>≤≥=不])(<|小于|低于)\s*(\d+(?:\.\d+)?)\s*(?:个)?({_UNIT_PATTERN})?",
        cleaned,
        re.IGNORECASE,
    )
    if m_lt:
        val = float(m_lt.group(2))
        unit = (m_lt.group(3) or "").strip()
        dim, norm_val, base_unit = normalize_unit_value(val, unit)
        return ("<", val, unit, dim, norm_val, base_unit)

    # 4) 严格 > 约束（如 "> 100kW"、"大于 500"、"高于 95%"；排除“超过最高限价作否决”反面句式）
    m_gt = re.search(
        rf"(?<![<>≤≥=不])(>|大于|高于|超过)\s*(\d+(?:\.\d+)?)\s*(?:个)?({_UNIT_PATTERN})?",
        cleaned,
        re.IGNORECASE,
    )
    if m_gt:
        op_word = m_gt.group(1)
        val = float(m_gt.group(2))
        unit = (m_gt.group(3) or "").strip()
        dim, norm_val, base_unit = normalize_unit_value(val, unit)
        # 若句式为“超过 X 作否决/废标”，语义上是上限约束 <= X
        if op_word == "超过" and any(w in cleaned for w in ("否决", "废标", "无效")):
            return ("<=", val, unit, dim, norm_val, base_unit)
        return (">", val, unit, dim, norm_val, base_unit)

    # 5) 等于约束
    m_eq = re.search(
        rf"(?:(?<![<>!≤≥=])=|等于|为)\s*(\d+(?:\.\d+)?)\s*(?:个)?({_UNIT_PATTERN})?",
        cleaned,
        re.IGNORECASE,
    )
    if m_eq:
        val = float(m_eq.group(1))
        unit = (m_eq.group(2) or "").strip()
        dim, norm_val, base_unit = normalize_unit_value(val, unit)
        return ("==", val, unit, dim, norm_val, base_unit)

    return None


def parse_numeric_constraint(text: str) -> Optional[Tuple[str, float]]:
    """兼容旧签名：提取数值约束条件 (op, value)，如 ('>=', 100.0)。"""
    res = parse_numeric_constraint_with_unit(text)
    if res is None:
        return None
    return (res[0], res[1])


def _select_matching_bid_quantity(
    target_text: str,
    full_text: str,
    expected_dim: Optional[str],
) -> Optional[Tuple[float, str, Optional[str], float, str]]:
    """优先从最相关行挑选与招标要求同量纲的投标数值，其次回退全文同量纲或首个清洗后数值。"""
    for txt in (target_text, full_text):
        quantities = extract_quantities_with_units(txt)
        if not quantities:
            continue
        if expected_dim is not None:
            same_dim = [q for q in quantities if q[2] == expected_dim]
            if same_dim:
                return same_dim[0]
        # 若招标条款无单位，或投标未写单位，取首个清洗掉序号后的数值
        if expected_dim is None:
            return quantities[0]
        unitless = [q for q in quantities if q[2] is None]
        if unitless:
            return unitless[0]
    return None


def evaluate_clause_by_rules(
    category: str,
    tender_desc: str,
    bid_text: str,
    is_starred: bool = False,
) -> Tuple[str, str, str, str]:
    """确定性规则比对引擎（对工期、质保、资质、带单位归一化的★硬参数零幻觉比对）。

    返回: (status, bid_response, deviation_desc, confidence)
    """
    tender_desc_clean = (tender_desc or "").strip()
    bid_text_clean = (bid_text or "").strip()

    if not bid_text_clean or "未检索到" in bid_text_clean:
        return (
            STATUS_MISSING,
            "未见明确响应说明或材料",
            f"未在投标文件中检索到与【{tender_desc_clean[:40]}】相关的响应条款",
            CONFIDENCE_HIGH,
        )

    # 若 bid_text 包含多行，先提取与当前条款最相关的行，避免不同参数数值相互干扰
    target_bid_text = bid_text_clean
    if "\n" in bid_text_clean:
        lines = [l.strip() for l in bid_text_clean.split("\n") if l.strip()]
        keywords = [
            w for w in re.split(r"[\s,;，；、★▲*:：#0123456789.【】（）()|]+", tender_desc_clean)
            if len(w) >= 2
        ]
        scored_lines = []
        for l in lines:
            sc = sum(1 for kw in keywords if kw in l)
            scored_lines.append((sc, l))
        scored_lines.sort(key=lambda x: x[0], reverse=True)
        if scored_lines and scored_lines[0][0] > 0:
            target_bid_text = scored_lines[0][1]

    # 1. 工期 / 交货期比对
    if any(k in tender_desc_clean for k in ("交货期", "工期", "供货期限", "交付时间")):
        if _UNCERTAIN_PERIOD_RE.search(target_bid_text):
            return (
                STATUS_NEEDS_REVIEW,
                target_bid_text[:80],
                "投标工期/交货期响应包含弹性或浮动表述，存在履约不确定性，需结合上下文或人工复核",
                CONFIDENCE_LOW,
            )
        t_days = parse_period_to_days(tender_desc_clean)
        b_days = parse_period_to_days(target_bid_text)
        if b_days is None:
            b_days = parse_period_to_days(bid_text_clean)
        if t_days is not None and b_days is not None:
            if b_days < t_days:
                return (
                    STATUS_POSITIVE_DEVIATION,
                    f"承诺工期 {b_days} 天",
                    f"承诺工期 {b_days} 天优于招标文件要求 {t_days} 天（提前交付）",
                    CONFIDENCE_HIGH,
                )
            if b_days == t_days:
                return (
                    STATUS_COMPLIANT,
                    f"承诺工期 {b_days} 天",
                    f"承诺工期 {b_days} 天与招标文件要求完全一致，满足要求",
                    CONFIDENCE_HIGH,
                )
            return (
                STATUS_NEGATIVE_DEVIATION,
                f"承诺工期 {b_days} 天",
                f"承诺工期 {b_days} 天超出招标文件要求上限 {t_days} 天（负偏离）",
                CONFIDENCE_HIGH,
            )

    # 2. 质保期比对
    if any(k in tender_desc_clean for k in ("质保期", "保修期", "质量保证期")):
        t_w = parse_warranty_to_months(tender_desc_clean)
        b_w = parse_warranty_to_months(target_bid_text)
        if b_w is None:
            b_w = parse_warranty_to_months(bid_text_clean)
        if t_w is not None and b_w is not None:
            if b_w > t_w:
                return (
                    STATUS_POSITIVE_DEVIATION,
                    f"承诺质保期 {b_w} 个月",
                    f"承诺质保期 {b_w} 个月长于招标文件要求 {t_w} 个月（正偏离）",
                    CONFIDENCE_HIGH,
                )
            if b_w == t_w:
                return (
                    STATUS_COMPLIANT,
                    f"承诺质保期 {b_w} 个月",
                    f"承诺质保期 {b_w} 个月符合招标文件要求，无偏离",
                    CONFIDENCE_HIGH,
                )
            return (
                STATUS_NEGATIVE_DEVIATION,
                f"承诺质保期 {b_w} 个月",
                f"承诺质保期 {b_w} 个月短于招标文件要求 {t_w} 个月（负偏离）",
                CONFIDENCE_HIGH,
            )

    # 3. 资质审查比对
    if "资质" in category or any(k in tender_desc_clean for k in ("营业执照", "许可证", "资质", "授权书", "资格")):
        negatives = ["未提供", "不具备", "缺少", "未附", "正在办理", "失效", "过期", "不满足"]
        if any(neg in target_bid_text for neg in negatives) or any(neg in bid_text_clean for neg in negatives):
            return (
                STATUS_NEGATIVE_DEVIATION,
                "资质证明存在缺漏或不满足",
                "投标文件显示对应资质未满足或正在办理，属于实质性负偏离",
                CONFIDENCE_HIGH,
            )
        positives = ["已提供", "具备", "附有", "有效", "证书编号", "原厂授权", "完全满足"]
        if any(pos in target_bid_text for pos in positives):
            return (
                STATUS_COMPLIANT,
                "已提供相关资质证书与证明文件",
                "已响应并提供相应资质证明，符合招标文件要求",
                CONFIDENCE_HIGH,
            )

    # 4. 带单位归一化的数值型参数比对（支持 kW/W、万元/元、GB/MB/TB、年/月/天/小时/分钟 与 >=, <=, >, <, ==）
    constraint = parse_numeric_constraint_with_unit(tender_desc_clean)
    if constraint is not None:
        op, t_raw, t_unit, t_dim, t_norm, base_unit = constraint
        bid_qty = _select_matching_bid_quantity(target_bid_text, bid_text_clean, t_dim)
        if bid_qty is not None:
            b_raw, b_unit, b_dim, b_norm, _ = bid_qty
            # 若双方有同一物理量纲，按归一化后的基准值比对；否则按原值比对
            if t_dim is not None and b_dim == t_dim:
                t_cmp, b_cmp = t_norm, b_norm
                b_disp = f"{b_raw:g}{b_unit}"
                t_disp = f"{t_raw:g}{t_unit}"
                unit_note = f"（已归一化至 {base_unit}：{b_cmp:g} vs {t_cmp:g}）" if b_unit.lower() != t_unit.lower() else ""
            else:
                t_cmp, b_cmp = t_raw, b_raw
                b_disp = f"{b_raw:g}{b_unit}"
                t_disp = f"{t_raw:g}{t_unit}"
                unit_note = ""

            eps = 1e-9
            is_equal = math.isclose(b_cmp, t_cmp, rel_tol=1e-9, abs_tol=eps)

            if op == ">=":
                if b_cmp > t_cmp and not is_equal:
                    return (
                        STATUS_POSITIVE_DEVIATION,
                        f"参数值为 {b_disp}",
                        f"响应参数 {b_disp} 优于要求值 {t_disp}{unit_note}（正偏离）",
                        CONFIDENCE_HIGH,
                    )
                if is_equal:
                    return (
                        STATUS_COMPLIANT,
                        f"参数值为 {b_disp}",
                        f"响应参数 {b_disp} 完全符合要求值 {t_disp}{unit_note}",
                        CONFIDENCE_HIGH,
                    )
                return (
                    STATUS_NEGATIVE_DEVIATION,
                    f"参数值为 {b_disp}",
                    f"响应参数 {b_disp} 低于要求值 {t_disp}{unit_note}（负偏离）",
                    CONFIDENCE_HIGH,
                )

            if op == ">":
                if b_cmp > t_cmp and not is_equal:
                    return (
                        STATUS_COMPLIANT,
                        f"参数值为 {b_disp}",
                        f"响应参数 {b_disp} 严格高于要求阈值 {t_disp}{unit_note}，符合要求",
                        CONFIDENCE_HIGH,
                    )
                return (
                    STATUS_NEGATIVE_DEVIATION,
                    f"参数值为 {b_disp}",
                    f"响应参数 {b_disp} 未达到严格大于 {t_disp} 的要求{unit_note}（负偏离）",
                    CONFIDENCE_HIGH,
                )

            if op == "<=":
                if b_cmp < t_cmp and not is_equal:
                    return (
                        STATUS_POSITIVE_DEVIATION,
                        f"参数值为 {b_disp}",
                        f"响应参数 {b_disp} 优于要求上限 {t_disp}{unit_note}",
                        CONFIDENCE_HIGH,
                    )
                if is_equal:
                    return (
                        STATUS_COMPLIANT,
                        f"参数值为 {b_disp}",
                        f"响应参数 {b_disp} 符合要求上限 {t_disp}{unit_note}",
                        CONFIDENCE_HIGH,
                    )
                return (
                    STATUS_NEGATIVE_DEVIATION,
                    f"参数值为 {b_disp}",
                    f"响应参数 {b_disp} 超出要求上限 {t_disp}{unit_note}（负偏离）",
                    CONFIDENCE_HIGH,
                )

            if op == "<":
                if b_cmp < t_cmp and not is_equal:
                    return (
                        STATUS_COMPLIANT,
                        f"参数值为 {b_disp}",
                        f"响应参数 {b_disp} 严格低于要求阈值 {t_disp}{unit_note}，符合要求",
                        CONFIDENCE_HIGH,
                    )
                return (
                    STATUS_NEGATIVE_DEVIATION,
                    f"参数值为 {b_disp}",
                    f"响应参数 {b_disp} 未满足严格小于 {t_disp} 的要求{unit_note}（负偏离）",
                    CONFIDENCE_HIGH,
                )

            if op == "==":
                if is_equal:
                    return (
                        STATUS_COMPLIANT,
                        f"参数值为 {b_disp}",
                        f"响应参数 {b_disp} 精确匹配要求值 {t_disp}{unit_note}",
                        CONFIDENCE_HIGH,
                    )
                return (
                    STATUS_NEGATIVE_DEVIATION,
                    f"参数值为 {b_disp}",
                    f"响应参数 {b_disp} 与要求值 {t_disp} 不一致{unit_note}（负偏离）",
                    CONFIDENCE_HIGH,
                )

    # 5. 通用关键词语义倾向比对（严禁宽泛 "响应" 或长度兜底放行）
    neg_keywords = (
        "不满足", "负偏离", "无法提供", "低于", "有差异", "减配",
        "降配", "缩水", "不响应", "取消", "不达标", "不符合",
    )
    missing_keywords = (
        "响应为空", "未填写", "空白", "未响应", "无响应",
        "写明不提供", "不予提供", "暂不提供", "不提供", "未提供", "未附",
    )
    pos_keywords = ("优于", "正偏离", "超出", "更高")
    strong_affirmatives = ("完全满足", "无偏离", "完全响应", "全部满足", "完全符合", "已按要求", "符合要求")

    has_negative = any(k in target_bid_text for k in neg_keywords)
    has_missing = any(k in target_bid_text for k in missing_keywords)

    if has_negative:
        return (
            STATUS_NEGATIVE_DEVIATION,
            target_bid_text[:60],
            "投标文件明确标注或存在不满足/负偏离/减配情形",
            CONFIDENCE_HIGH if is_starred else CONFIDENCE_MEDIUM,
        )
    if has_missing:
        return (
            STATUS_MISSING,
            target_bid_text[:60],
            "已定位相关条款但响应为空或明确不提供",
            CONFIDENCE_HIGH,
        )
    if any(k in target_bid_text for k in pos_keywords):
        return (
            STATUS_POSITIVE_DEVIATION,
            target_bid_text[:60],
            "投标响应指标优于招标文件要求（正偏离）",
            CONFIDENCE_MEDIUM,
        )
    if any(k in target_bid_text for k in strong_affirmatives):
        return (
            STATUS_COMPLIANT,
            target_bid_text[:60],
            "响应内容明确且满足招标文件实质性要求，无偏离",
            CONFIDENCE_HIGH,
        )

    return (
        STATUS_NEEDS_REVIEW,
        target_bid_text[:60] or "未见有效内容",
        "响应表述含糊或未命中确定性合规规则，需由审查Agent或人工复核",
        CONFIDENCE_LOW,
    )


def _parse_bbox_meta(raw_bbox: Any) -> Optional[List[float]]:
    if not raw_bbox:
        return None
    if isinstance(raw_bbox, list) and len(raw_bbox) == 4:
        return raw_bbox
    if isinstance(raw_bbox, str):
        try:
            val = json.loads(raw_bbox)
            if isinstance(val, list) and len(val) == 4:
                return val
        except Exception:
            return None
    return None


def _split_md_cells(line: str) -> List[str]:
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    return [c.strip() for c in s.split("|")]


def _extract_clauses_from_chunk(content: str, fallback_category: str) -> List[Tuple[str, str, int]]:
    """从单个 chunk 中结构化提取 (title, requirement_desc, priority) 列表。

    优先级：
    - 3：Markdown 表格数据行（精准提取参数名列 + 要求描述列）；
    - 2：带星号/强制词（★/▲/必须/不得/否决）或带条款编号的规范条款；
    - 1：其他有效实质性句子行。
    """
    lines = [ln.strip() for ln in (content or "").splitlines() if ln.strip()]
    if not lines:
        return []

    extracted: List[Tuple[str, str, int]] = []
    i = 0
    n = len(lines)

    while i < n:
        ln = lines[i]
        # 1) Markdown 表格块结构化解析
        if "|" in ln and i + 1 < n and _MD_TABLE_SEP_RE.match(lines[i + 1]):
            header_cells = _split_md_cells(ln)
            i += 2
            while i < n and "|" in lines[i] and not _MD_TABLE_SEP_RE.match(lines[i]):
                row_cells = _split_md_cells(lines[i])
                i += 1
                non_empty = [c for c in row_cells if c]
                if not non_empty:
                    continue
                # 智能推断参数名列（跳过纯序号列）与要求描述
                param_name = ""
                desc_parts: List[str] = []
                for col_idx, val in enumerate(row_cells):
                    if not val:
                        continue
                    hdr = header_cells[col_idx] if col_idx < len(header_cells) else ""
                    if not param_name and not re.fullmatch(r"[★▲*]?\d+(?:\.\d+)*", val):
                        param_name = val
                    desc_parts.append(f"{hdr}：{val}" if hdr else val)
                req_desc = "；".join(desc_parts)
                if len(req_desc) < 6:
                    continue
                title = (param_name or non_empty[0])[:30].strip("0123456789. 、：:*-★▲#")
                if not title or len(title) < 2:
                    title = f"{fallback_category}要求"
                extracted.append((title, req_desc, 3))
            continue

        # 2) 普通行（跳过 Markdown 分隔线和纯短标题）
        if _MD_TABLE_SEP_RE.match(ln) or len(ln) < 6:
            i += 1
            continue

        is_priority_clause = bool(_STAR_OR_MANDATORY_RE.search(ln) or _NUMBERED_CLAUSE_RE.match(ln))
        priority = 2 if is_priority_clause else 1

        # 从“参数名：具体要求”中精准抽取参数标题
        colon_match = re.match(r"^\s*([^：:。；;]{2,26})[：:]\s*(.+)$", ln)
        if colon_match:
            raw_title = colon_match.group(1)
        else:
            raw_title = ln[:22]
        title = re.sub(r"^\s*[★▲*]?\s*(?:第[一二三四五六七八九十百千\d]+[章节条款项]|\d+(?:\.\d+)*)\s*", "", raw_title)
        title = title.strip("0123456789. 、：:*-★▲#（）()").strip()
        if not title or len(title) < 2:
            title = f"{fallback_category}要求"

        extracted.append((title, ln, priority))
        i += 1

    # 按优先级降序排序（保持同优先级原始文档顺序）
    extracted.sort(key=lambda item: item[2], reverse=True)
    return extracted


def _parse_llm_alignment_result(
    alignment_result: Dict[str, Any],
    bid_chunk_text: str,
) -> Tuple[str, str, str, str]:
    """安全解析单次 LLM 对齐 JSON：非法或空 status 一律降级 NEEDS_REVIEW，缺省 confidence 一律 LOW。"""
    raw_status = str(alignment_result.get("status") or "").strip().upper()
    if raw_status in _VALID_CLAUSE_STATUSES:
        status = raw_status
        raw_conf = str(alignment_result.get("confidence") or "").strip().upper()
        confidence = (
            raw_conf
            if raw_conf in (CONFIDENCE_HIGH, CONFIDENCE_MEDIUM, CONFIDENCE_LOW)
            else CONFIDENCE_LOW
        )
    else:
        status = STATUS_NEEDS_REVIEW
        confidence = CONFIDENCE_LOW

    bid_resp_desc = alignment_result.get("bid_response") or (
        bid_chunk_text[:80] if bid_chunk_text else "未见有效响应说明"
    )
    default_desc = (
        "LLM 返回状态为空或非法，已安全降级为人工复核"
        if status == STATUS_NEEDS_REVIEW
        else "经 AI 语义分析核对"
    )
    dev_desc = alignment_result.get("deviation_desc") or default_desc
    return status, bid_resp_desc, dev_desc, confidence


class ComplianceAgent:
    """招标文件与投标文件 跨文档合规比对与偏离表生成 Agent。"""

    MAX_CONCURRENT_LLM = 5

    def __init__(
        self,
        rag_service,
        timeout: float = 30.0,
        agent_runner: Optional[Any] = None,
        llm_caller: Optional[Any] = None,
        respect_circuit_breaker: bool = True,
    ):
        self.rag_service = rag_service
        self.timeout = timeout
        self.agent_runner = agent_runner
        self.llm_caller = llm_caller
        self.respect_circuit_breaker = bool(respect_circuit_breaker)

    def _get_or_create_agent_runner(self) -> Any:
        if self.agent_runner is not None:
            return self.agent_runner
        from app.agents.compliance_review_agent import ComplianceReviewAgent

        return ComplianceReviewAgent(
            rag_service=self.rag_service,
            llm_caller=self.llm_caller,
            respect_circuit_breaker=self.respect_circuit_breaker,
        )

    async def analyze_compliance(
        self,
        tender_id: int,
        bid_id: int,
        tender_doc_id: Optional[int] = None,
        bid_doc_id: Optional[int] = None,
        bid_content: Optional[str] = None,
    ) -> Dict[str, Any]:
        """执行跨文档合规比对，生成具有双向页码溯源与置信度标签的结构化偏离表报告。"""
        t0 = time.time()
        t0_perf = time.perf_counter()
        logger.info(
            "开始跨文档合规比对 tender_id=%s bid_id=%s tender_doc_id=%s bid_doc_id=%s",
            tender_id, bid_id, tender_doc_id, bid_doc_id,
        )

        try:
            # ── Step 1: 结构化提取招标文件实质性条款 ──
            tender_requirements = await self._extract_tender_requirements(
                tender_id=tender_id, tender_doc_id=tender_doc_id
            )

            if not tender_requirements:
                report = {
                    "tender_id": tender_id,
                    "bid_id": bid_id,
                    "tender_doc_id": tender_doc_id,
                    "bid_doc_id": bid_doc_id,
                    "overall_status": OVERALL_RISK,
                    "summary": "该项目暂无已入库的招标文件切片，无法执行跨文档合规比对，请先上传入库标书。",
                    "disqualification_items": [],
                    "technical_deviation_table": [],
                    "business_deviation_table": [],
                    "review_required_items": [],
                    "pass_count": 0,
                    "fail_count": 0,
                    "risk_count": 0,
                    "review_count": 0,
                    "agent_stats": {
                        "fast_path_count": 0,
                        "agent_path_count": 0,
                        "total_tool_calls": 0,
                        "avg_steps": 0.0,
                        "prompt_tokens": 0,
                        "completion_tokens": 0,
                        "total_tokens": 0,
                        "circuit_breaker_state": deepseek_circuit_breaker.get_stats()["state"],
                        "circuit_fallbacks": 0,
                    },
                    "latency_ms": int((time.time() - t0) * 1000),
                }
                COMPLIANCE_CHECK_DURATION.labels(status="no_documents").observe(time.perf_counter() - t0_perf)
                return report

            # ── Step 2: 快慢双路径并发比对（Semaphore(5) + 复用单一 AsyncClient）──
            semaphore = asyncio.Semaphore(self.MAX_CONCURRENT_LLM)
            use_llm = is_usable_deepseek_key()
            has_agent_capability = (
                self.agent_runner is not None
                or self.llm_caller is not None
                or use_llm
            )

            async def _evaluate_one(
                req: Dict[str, Any],
                http_client: Optional[httpx.AsyncClient],
            ) -> Tuple[Dict[str, Any], Dict[str, Any]]:
                category = req["category"]
                req_text = req["requirement_desc"]
                title = req["title"]
                is_starred = req["is_starred"]

                bid_hit = await self._retrieve_bid_alignment(
                    query=f"{title} {req_text[:80]}",
                    tender_id=tender_id,
                    bid_doc_id=bid_doc_id,
                    bid_content=bid_content,
                )
                alignment_state = bid_hit.get("alignment_state", "empty")
                bid_chunk_text = bid_hit.get("content", "")
                b_page = bid_hit.get("page")
                b_quote = bid_hit.get("quote", "")
                hits = bid_hit.get("hits") or []
                evidence_chunk_ids = [h["chunk_id"] for h in hits if h.get("chunk_id")]

                review_mode = "fast"
                agent_trace: List[Dict[str, Any]] = []
                tool_calls_count = 0
                steps_taken = 0
                item_prompt_tokens = 0
                item_completion_tokens = 0
                item_total_tokens = 0
                circuit_open = False
                circuit_fallback_count = 0

                if alignment_state == "retrieval_miss":
                    status = STATUS_NEEDS_REVIEW
                    bid_resp_desc = "首轮检索置信度不足，未能高置信定位投标响应"
                    dev_desc = (
                        f"首轮 Top-3 检索最高分 {bid_hit.get('top_score', 0.0):.3f} "
                        f"低于置信门槛 {Config.COMPLIANCE_RETRIEVAL_MIN_SCORE:.2f}（retrieval_miss）"
                    )
                    confidence = CONFIDENCE_LOW
                else:
                    rule_status, rule_resp, rule_desc, rule_conf = evaluate_clause_by_rules(
                        category=category,
                        tender_desc=req_text,
                        bid_text=bid_chunk_text,
                        is_starred=is_starred,
                    )
                    if (
                        alignment_state == "matched"
                        and (rule_status == STATUS_NEEDS_REVIEW or rule_conf != CONFIDENCE_HIGH)
                        and use_llm
                    ):
                        async with semaphore:
                            alignment_result = await _call_deepseek_alignment(
                                tender_req=req_text,
                                bid_chunk=bid_chunk_text,
                                category=category,
                                timeout=self.timeout,
                                client=http_client,
                                respect_circuit_breaker=self.respect_circuit_breaker,
                            )
                        if alignment_result is not None and alignment_result.get("_circuit_open"):
                            circuit_open = True
                            circuit_fallback_count += 1
                            if rule_status == STATUS_NEEDS_REVIEW:
                                status = STATUS_NEEDS_REVIEW
                                bid_resp_desc = rule_resp
                                dev_desc = f"{rule_desc}（LLM 服务熔断降级，已回退规则快路径并转人工复核）"
                                confidence = CONFIDENCE_LOW
                            else:
                                status, bid_resp_desc, dev_desc, confidence = (
                                    rule_status,
                                    rule_resp,
                                    f"{rule_desc}（LLM 服务熔断降级，已回退规则快路径）",
                                    rule_conf,
                                )
                        elif alignment_result is not None:
                            u = alignment_result.get("_usage") or {}
                            item_prompt_tokens += int(u.get("prompt_tokens") or 0)
                            item_completion_tokens += int(u.get("completion_tokens") or 0)
                            item_total_tokens += int(u.get("total_tokens") or 0)
                            status, bid_resp_desc, dev_desc, confidence = _parse_llm_alignment_result(
                                alignment_result, bid_chunk_text
                            )
                        else:
                            status, bid_resp_desc, dev_desc, confidence = (
                                rule_status, rule_resp, rule_desc, rule_conf
                            )
                    else:
                        status, bid_resp_desc, dev_desc, confidence = (
                            rule_status, rule_resp, rule_desc, rule_conf
                        )

                # 慢路径：针对 retrieval_miss / NEEDS_REVIEW / LOW 置信条款启动真 Agent
                # 若已在快路径遇到真实 LLM 熔断降级且无自定义测试 agent_runner/llm_caller，则跳过远程慢路径直接保留规则快路径结果
                bypass_slow_due_to_cb = (
                    circuit_open
                    and self.agent_runner is None
                    and self.llm_caller is None
                )
                needs_slow_path = (
                    not bypass_slow_due_to_cb
                    and Config.COMPLIANCE_AGENT_ENABLED
                    and has_agent_capability
                    and (
                        alignment_state == "retrieval_miss"
                        or status == STATUS_NEEDS_REVIEW
                        or confidence == CONFIDENCE_LOW
                    )
                )
                if needs_slow_path:
                    review_mode = "agent"
                    runner = self._get_or_create_agent_runner()
                    async with semaphore:
                        if hasattr(runner, "review_clause"):
                            agent_res = await runner.review_clause(
                                tender_id=tender_id,
                                bid_doc_id=bid_doc_id,
                                bid_content=bid_content,
                                requirement=req,
                                initial_hits=hits,
                                initial_reason=dev_desc,
                                client=http_client,
                            )
                        else:
                            agent_res = await runner(
                                tender_id=tender_id,
                                bid_doc_id=bid_doc_id,
                                bid_content=bid_content,
                                requirement=req,
                                initial_hits=hits,
                                initial_reason=dev_desc,
                            )
                    if agent_res.get("degraded_by_circuit_breaker"):
                        circuit_fallback_count += 1
                    raw_agent_status = str(agent_res.get("status") or "").strip().upper()
                    status = (
                        raw_agent_status
                        if raw_agent_status in _VALID_CLAUSE_STATUSES
                        else STATUS_NEEDS_REVIEW
                    )
                    bid_resp_desc = agent_res.get("bid_response") or bid_resp_desc
                    dev_desc = agent_res.get("deviation_desc") or dev_desc
                    raw_agent_conf = str(agent_res.get("confidence") or "").strip().upper()
                    confidence = (
                        raw_agent_conf
                        if raw_agent_conf in (CONFIDENCE_HIGH, CONFIDENCE_MEDIUM, CONFIDENCE_LOW)
                        else CONFIDENCE_LOW
                    )
                    evidence_chunk_ids = list(agent_res.get("evidence_chunk_ids") or [])
                    agent_trace = list(agent_res.get("agent_trace") or [])
                    tool_calls_count = int(agent_res.get("tool_calls_count") or len(agent_trace))
                    steps_taken = int(
                        agent_res.get("steps_taken")
                        or len({t.get("step") for t in agent_trace if t.get("step") is not None})
                        or 1
                    )
                    item_prompt_tokens += int(agent_res.get("prompt_tokens") or 0)
                    item_completion_tokens += int(agent_res.get("completion_tokens") or 0)
                    item_total_tokens += int(agent_res.get("tokens_used") or 0)
                    chunk_pages = agent_res.get("chunk_pages") or {}
                    for cid in evidence_chunk_ids:
                        if cid in chunk_pages and chunk_pages[cid] is not None:
                            b_page = chunk_pages[cid]
                            break

                clause_label = f"{req['section']} {title}".strip() if req.get("section") else title
                item: Dict[str, Any] = {
                    "category": category,
                    "parameter_name": title,
                    "clause": clause_label,
                    "section": req.get("section"),
                    "tender_requirement": req_text,
                    "tender_page": req["tender_page"],
                    "tender_quote": req["tender_quote"],
                    "tender_chunk_id": req.get("tender_chunk_id"),
                    "bbox": req.get("bbox"),
                    "bid_response": bid_resp_desc,
                    "bid_page": b_page,
                    "bid_quote": b_quote if b_quote else (bid_chunk_text[:160] if bid_chunk_text else "未检索到响应内容"),
                    "evidence_chunk_ids": evidence_chunk_ids,
                    "status": status,
                    "deviation_desc": dev_desc,
                    "reason": dev_desc,
                    "confidence": confidence,
                    "is_starred": is_starred,
                    "review_mode": review_mode,
                    "agent_trace": agent_trace,
                    "_tool_calls_count": tool_calls_count,
                    "_steps_taken": steps_taken,
                    "_prompt_tokens": item_prompt_tokens,
                    "_completion_tokens": item_completion_tokens,
                    "_total_tokens": item_total_tokens,
                    "_circuit_fallback_count": circuit_fallback_count,
                }
                return req, item

            if use_llm:
                async with httpx.AsyncClient(
                    trust_env=deepseek_trust_env(), timeout=self.timeout
                ) as shared_client:
                    evaluated_pairs = await asyncio.gather(
                        *[_evaluate_one(req, shared_client) for req in tender_requirements]
                    )
            else:
                evaluated_pairs = await asyncio.gather(
                    *[_evaluate_one(req, None) for req in tender_requirements]
                )

            # ── Step 3: 汇总统计快慢路径指标并清理内部计数键，按严格契约分表 ──
            all_evaluated = [item for _req, item in evaluated_pairs]
            fast_path_count = sum(1 for it in all_evaluated if it.get("review_mode") == "fast")
            agent_items = [it for it in all_evaluated if it.get("review_mode") == "agent"]
            agent_path_count = len(agent_items)
            total_tool_calls = sum(int(it.pop("_tool_calls_count", 0)) for it in all_evaluated)
            total_agent_steps = sum(int(it.pop("_steps_taken", 0)) for it in all_evaluated)
            total_prompt_tokens = sum(int(it.pop("_prompt_tokens", 0)) for it in all_evaluated)
            total_completion_tokens = sum(int(it.pop("_completion_tokens", 0)) for it in all_evaluated)
            total_tokens = sum(int(it.pop("_total_tokens", 0)) for it in all_evaluated)
            total_circuit_fallbacks = sum(int(it.pop("_circuit_fallback_count", 0)) for it in all_evaluated)
            avg_steps = round(total_agent_steps / agent_path_count, 2) if agent_path_count > 0 else 0.0

            disqualification_items: List[Dict[str, Any]] = []
            technical_deviation_table: List[Dict[str, Any]] = []
            business_deviation_table: List[Dict[str, Any]] = []
            review_required_items: List[Dict[str, Any]] = []

            d_idx = 1
            t_idx = 1
            b_idx = 1

            for req, item in evaluated_pairs:
                category = req["category"]
                status = item["status"]
                is_starred = bool(item.get("is_starred"))
                # 严禁将 NEEDS_REVIEW 收入 disqualification_items
                is_violation = status in (STATUS_NEGATIVE_DEVIATION, STATUS_MISSING)

                if status == STATUS_NEEDS_REVIEW:
                    review_required_items.append(dict(item))

                if is_violation and (category == "废标红线" or is_starred):
                    disq_entry = dict(item)
                    disq_entry["item_no"] = f"D-{d_idx:02d}"
                    d_idx += 1
                    disqualification_items.append(disq_entry)
                    if category == "技术参数":
                        tech_entry = dict(item)
                        tech_entry["item_no"] = f"T-{t_idx:02d}"
                        t_idx += 1
                        technical_deviation_table.append(tech_entry)
                elif category == "技术参数":
                    item["item_no"] = f"T-{t_idx:02d}"
                    t_idx += 1
                    technical_deviation_table.append(item)
                else:
                    item["item_no"] = f"B-{b_idx:02d}"
                    b_idx += 1
                    business_deviation_table.append(item)

            # ── Step 4: 汇总统计与总体合规状态推导（按评估条目去重统计）──
            pass_count = sum(
                1 for it in all_evaluated if it["status"] in (STATUS_COMPLIANT, STATUS_POSITIVE_DEVIATION)
            )
            fail_count = sum(1 for it in all_evaluated if it["status"] == STATUS_NEGATIVE_DEVIATION)
            risk_count = sum(1 for it in all_evaluated if it["status"] == STATUS_MISSING)
            review_count = len(review_required_items)

            has_disq = len(disqualification_items) > 0
            if has_disq:
                overall_status = OVERALL_FAIL
            elif fail_count > 0 or risk_count > 0 or review_count > 0:
                overall_status = OVERALL_RISK
            else:
                overall_status = OVERALL_PASS

            # ── Step 5: 合规摘要总结 ──
            summary_parts = [
                f"本次审查共核验 {len(all_evaluated)} 项实质性条款。",
                (
                    f"其中合规/无偏离项 {pass_count} 项，负偏离项 {fail_count} 项，"
                    f"缺漏项 {risk_count} 项，待人工复核项 {review_count} 项。"
                ),
            ]
            if overall_status == OVERALL_FAIL:
                reasons = []
                if any(it["category"] == "废标红线" for it in disqualification_items):
                    reasons.append("触发废标红线条款")
                if any(it["category"] == "技术参数" and it.get("is_starred") for it in disqualification_items):
                    reasons.append("关键★技术参数负偏离/未响应")
                if not reasons:
                    reasons.append("触发实质性否决投标红线")
                summary_parts.append(f"【废标预警】因{'及'.join(reasons)}，综合判定结果为 FAIL。")
            elif overall_status == OVERALL_RISK:
                summary_parts.append("【风险提示】存在指标负偏离、响应缺漏或待复核条款，建议评标委员会或投标方重点复核。")
            else:
                summary_parts.append("【合规通过】所有条款均完全响应且无负偏离，符合招标文件要求。")

            summary = " ".join(summary_parts)
            latency_ms = int((time.time() - t0) * 1000)

            report = {
                "tender_id": tender_id,
                "bid_id": bid_id,
                "tender_doc_id": tender_doc_id,
                "bid_doc_id": bid_doc_id,
                "overall_status": overall_status,
                "summary": summary,
                "disqualification_items": disqualification_items,
                "technical_deviation_table": technical_deviation_table,
                "business_deviation_table": business_deviation_table,
                "review_required_items": review_required_items,
                "pass_count": pass_count,
                "fail_count": fail_count,
                "risk_count": risk_count,
                "review_count": review_count,
                "agent_stats": {
                    "fast_path_count": fast_path_count,
                    "agent_path_count": agent_path_count,
                    "total_tool_calls": total_tool_calls,
                    "avg_steps": avg_steps,
                    "prompt_tokens": total_prompt_tokens,
                    "completion_tokens": total_completion_tokens,
                    "total_tokens": total_tokens,
                    "circuit_breaker_state": deepseek_circuit_breaker.get_stats()["state"],
                    "circuit_fallbacks": total_circuit_fallbacks,
                },
                "latency_ms": latency_ms,
            }
            COMPLIANCE_CHECK_DURATION.labels(status=overall_status.lower()).observe(
                time.perf_counter() - t0_perf
            )
            logger.info(
                "跨文档合规比对完成 tender_id=%s bid_id=%s status=%s pass=%d fail=%d risk=%d review=%d disq=%d latency_ms=%d",
                tender_id, bid_id, overall_status, pass_count, fail_count, risk_count,
                review_count, len(disqualification_items), latency_ms,
            )
            return report
        except Exception:
            COMPLIANCE_CHECK_DURATION.labels(status="error").observe(time.perf_counter() - t0_perf)
            raise

    async def _extract_tender_requirements(
        self,
        tender_id: int,
        tender_doc_id: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """从已入库的招标文件中结构化提取实质性审查条款清单（表格行 + 编号/星号条款优先）。"""
        def _fetch_chunks():
            results = []
            for category_name, query_str in _TENDER_REQUIREMENT_PROBES:
                hits = self.rag_service.retrieve(
                    query_str,
                    tender_id=tender_id,
                    doc_id=tender_doc_id,
                    k=4,
                )
                for h in hits:
                    results.append((category_name, h))
            return results

        chunk_pairs = await asyncio.to_thread(_fetch_chunks)
        if not chunk_pairs:
            return []

        requirements: List[Dict[str, Any]] = []
        seen_texts = set()

        for category_name, hit in chunk_pairs:
            content = (hit.get("content") or "").strip()
            if not content:
                continue

            md = hit.get("metadata") or {}
            page = md.get("page_start") or md.get("page")
            doc_id = md.get("doc_id")
            chunk_idx = md.get("chunk_index")
            section = md.get("section_no")
            bbox = _parse_bbox_meta(md.get("bbox"))
            tender_chunk_id = (
                f"{doc_id}#{chunk_idx}"
                if doc_id is not None and chunk_idx is not None
                else (str(chunk_idx) if chunk_idx is not None else None)
            )

            clauses = _extract_clauses_from_chunk(content, category_name)
            for title, line, _priority in clauses:
                dedup_key = re.sub(r"\s+", "", line)[:60]
                if dedup_key in seen_texts:
                    continue
                seen_texts.add(dedup_key)

                is_starred = bool(_STAR_OR_MANDATORY_RE.search(line))

                # 归一化分类（基于语义特征精准分流至三大表）
                actual_category = category_name
                if "否决" in line or "废标" in line or "无效投标" in line:
                    actual_category = "废标红线"
                elif any(k in line for k in ("交货期", "工期", "质保期", "保修期", "付款", "保证金", "资质", "营业执照", "许可证")):
                    actual_category = "商务条款"
                elif any(k in line for k in ("功率", "参数", "指标", "技术", "规格", "型号", "探测器", "精度", "容量", "内存", "硬盘", "响应时间")):
                    actual_category = "技术参数"
                elif actual_category == "资质审查":
                    actual_category = "商务条款"

                requirements.append({
                    "category": actual_category,
                    "title": title,
                    "section": section,
                    "requirement_desc": line,
                    "tender_doc_id": doc_id,
                    "tender_chunk_id": tender_chunk_id,
                    "tender_page": page,
                    "tender_quote": line[:160],
                    "bbox": bbox,
                    "is_starred": is_starred,
                })
                if len(requirements) >= 20:
                    break
            if len(requirements) >= 20:
                break

        return requirements

    async def _retrieve_bid_alignment(
        self,
        query: str,
        tender_id: int,
        bid_doc_id: Optional[int] = None,
        bid_content: Optional[str] = None,
    ) -> Dict[str, Any]:
        """定向检索投标文件 Top-3 切片，计算置信得分与 alignment_state（empty / retrieval_miss / matched）。"""
        # 1. 若指定了 bid_doc_id，则通过 RAG 混合检索（k=3）
        if bid_doc_id is not None:
            def _search_bid_doc():
                return self.rag_service.retrieve(
                    query,
                    tender_id=tender_id,
                    doc_id=bid_doc_id,
                    k=3,
                )

            hits = await asyncio.to_thread(_search_bid_doc)
            if not hits:
                return {
                    "content": "",
                    "page": None,
                    "quote": "",
                    "hits": [],
                    "top_score": 0.0,
                    "alignment_state": "empty",
                }

            formatted_hits: List[Dict[str, Any]] = []
            for idx, h in enumerate(hits):
                md = h.get("metadata") or {}
                raw_cidx = md.get("chunk_index", idx)
                chunk_id = str(md.get("chunk_id") or h.get("chunk_id") or f"{bid_doc_id}_{raw_cidx}")
                page = md.get("page_start") or md.get("page") or h.get("page")
                content = h.get("content") or ""
                raw_score: Optional[float] = None
                for key in ("final_score", "rerank_score", "vector_sim", "bm25_score", "score"):
                    if h.get(key) is not None:
                        raw_score = float(h[key])
                        break
                if raw_score is None:
                    raw_score = score_query_against_text(query, content)
                formatted_hits.append({
                    "chunk_id": chunk_id,
                    "chunk_index": raw_cidx,
                    "page": page,
                    "score": round(float(raw_score), 4),
                    "content": content,
                })

            top_score = max((h["score"] for h in formatted_hits), default=0.0)
            alignment_state = (
                "retrieval_miss"
                if top_score < Config.COMPLIANCE_RETRIEVAL_MIN_SCORE
                else "matched"
            )
            combined_content = "\n".join(h["content"] for h in formatted_hits if h["content"])
            top = formatted_hits[0]
            return {
                "content": combined_content,
                "page": top["page"],
                "quote": (top["content"] or "")[:180],
                "hits": formatted_hits,
                "top_score": round(top_score, 4),
                "alignment_state": alignment_state,
            }

        # 2. 若传入了文本形式的 bid_content：切分 text_p{idx} 并计算关键词命中率
        if bid_content and bid_content.strip():
            paragraphs = split_bid_content_paragraphs(bid_content)
            scored_hits: List[Dict[str, Any]] = []
            for p in paragraphs:
                sc = score_query_against_text(query, p["content"])
                if sc > 0:
                    scored_hits.append({
                        "chunk_id": p["chunk_id"],
                        "chunk_index": p["chunk_index"],
                        "page": None,
                        "score": round(sc, 4),
                        "content": p["content"],
                    })
            scored_hits.sort(key=lambda x: x["score"], reverse=True)
            top_hits = scored_hits[:3]
            top_score = max((h["score"] for h in top_hits), default=0.0)
            if not top_hits or top_score < Config.COMPLIANCE_RETRIEVAL_MIN_SCORE:
                alignment_state = "retrieval_miss"
            else:
                alignment_state = "matched"
            combined_content = "\n".join(h["content"] for h in top_hits if h["content"])
            return {
                "content": combined_content,
                "page": None,
                "quote": (top_hits[0]["content"][:180] if top_hits else ""),
                "hits": top_hits,
                "top_score": round(top_score, 4),
                "alignment_state": alignment_state,
            }

        # 3. 兜底未检索到
        return {
            "content": "",
            "page": None,
            "quote": "",
            "hits": [],
            "top_score": 0.0,
            "alignment_state": "empty",
        }
