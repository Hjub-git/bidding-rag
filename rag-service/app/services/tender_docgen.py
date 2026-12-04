"""招标文件智能生成四层流水线引擎（Phase 2 / 场景 6）：

第 1 层 TemplateLoader   : 白名单加载招投标标准模板与章节，严防路径穿越。
第 2 层 ParameterFiller  : 零 LLM 零幻觉确定性填充（01/02/04/06 标 HIGH），缺省标【待补充：xxx】。
第 3 层 ClauseGenerator  : 仅补全 03 评标办法细则（MEDIUM）与 05 技术规格书草案（LOW），并行 DeepSeek 调用且优雅降级。
第 4 层 SelfAuditor      : 4 条确定性硬规则 + 单次结构化 JSON 3 条软规则自审校验。
导出层  DocxExporter     : 基于 python-docx 生成含封面、分级标题与真实 Word 表格的 .docx 字节流。
"""
import asyncio
from datetime import date, datetime
import io
import json
import logging
import os
from pathlib import Path
import re
import time
from typing import Any, Dict, List, Optional, Tuple

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Pt, RGBColor
import httpx

from app.core.config import Config
from app.core.docx_utils import configure_chinese_fonts, shade_cell
from app.core.llm_utils import (
    deepseek_trust_env,
    extract_first_json_object,
    resolve_deepseek_endpoint,
)

logger = logging.getLogger("rag_qa")

# 允许加载的标准模板白名单（固定顺序，严禁目录穿越）
ALLOWED_TEMPLATE_IDS: Tuple[str, ...] = (
    "public_tender",
    "invited_tender",
    "competitive_negotiation",
)

# 占位符缺失时的明确中文标签（零编造）
_PLACEHOLDER_LABELS: Dict[str, str] = {
    "project_number": "项目编号",
    "tender_unit_name": "招标人/采购单位名称",
    "equipment_name": "采购设备/标的名称",
    "model": "规格型号",
    "quantity": "采购数量",
    "budget_limit": "预算金额/最高限价",
    "deposit": "投标保证金",
    "deadline": "投标截止时间",
    "delivery_period": "供货期/交货期",
    "warranty_period": "免费质保期",
    "payment_terms": "付款方式与条件",
    "packaging_requirements": "包装与运输要求",
    "qualifications_block": "投标人资格要求",
    "scoring_summary": "评分权重分配",
    "description": "项目概况与技术需求描述",
}

_WEIGHT_LABELS: Dict[str, str] = {
    "price": "价格分",
    "technical": "技术分",
    "commercial": "商务分",
    "service": "售后服务分",
    "qualification": "资质业绩分",
}

_AI_PLACEHOLDERS = {"ai_scoring_details", "ai_tech_specs"}
_DRAFT_BANNER_KEY = "【AI 建议草案，请专业人员逐项核实】"
_DRAFT_BANNER_LINE = (
    "> **【AI 建议草案，请专业人员逐项核实】** "
    "以下技术规格参数表由 AI 基于设备名称与项目描述生成，仅供专业人员参考核定，严禁未经核实直接对外发布。"
)

_REQUIRED_CHAPTER_SPECS: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    ("招标公告", ("招标公告", "投标邀请", "谈判公告", "采购公告", "01_")),
    ("投标人须知", ("投标人须知", "供应商须知", "02_")),
    ("评标办法", ("评标办法", "评审办法", "评审方法", "评分标准", "03_")),
    ("合同条款", ("合同主要条款", "合同条款", "合同协议", "04_")),
    ("技术规格书", ("技术规格书", "技术规格", "技术要求", "采购需求", "05_")),
)

_SOFT_RULE_NAMES = {
    "cross_chapter_contradiction",
    "unfair_exclusion",
    "brand_bias",
}


# ── 通用解析与工具函数 ─────────────────────────────────────────────────────


def _parse_amount(value: Any) -> Optional[float]:
    """将数字或常见中文金额字符串安全解析为元（float）；无法解析返回 None。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    s = str(value).strip()
    if not s:
        return None
    if s in ("免收", "不收取", "无", "免缴", "不缴纳"):
        return 0.0
    s_norm = s.replace(",", "").replace("，", "").replace("人民币", "").replace("￥", "").replace("¥", "").strip()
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
        return float(m.group(0)) * multiplier
    except ValueError:
        return None


def _parse_deadline_date(value: Any) -> Optional[date]:
    """解析投标截止时间字符串为 date 对象，支持常见 ISO 与中文日期格式。"""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    s = str(value).strip()
    if not s:
        return None

    # 处理中文日期：2026年12月31日 09:30
    cn_match = re.search(r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日", s)
    if cn_match:
        try:
            return date(int(cn_match.group(1)), int(cn_match.group(2)), int(cn_match.group(3)))
        except ValueError:
            return None

    # 截取标准日期前缀（兼容 YYYY-MM-DD / YYYY/MM/DD / ISO8601 带时区）
    iso_match = re.match(r"^(\d{4})[-/](\d{1,2})[-/](\d{1,2})(?:$|[\sT])", s)
    if iso_match:
        try:
            return date(int(iso_match.group(1)), int(iso_match.group(2)), int(iso_match.group(3)))
        except ValueError:
            return None

    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%Y.%m.%d"):
        try:
            return datetime.strptime(s[:10], fmt).date()
        except ValueError:
            continue
    return None


def _normalize_scoring_weights(scoring_weights: Any) -> List[Tuple[str, Optional[float]]]:
    """将 dict 或 list 形态的评分权重规范为 [(展示名, 数值或None), ...]。"""
    items: List[Tuple[str, Optional[float]]] = []
    if isinstance(scoring_weights, dict):
        for k, v in scoring_weights.items():
            label = _WEIGHT_LABELS.get(str(k).strip().lower(), str(k).strip())
            num = _parse_amount(v)
            items.append((label, num))
    elif isinstance(scoring_weights, list):
        for entry in scoring_weights:
            if not isinstance(entry, dict):
                continue
            raw_name = entry.get("name") or entry.get("label") or entry.get("category") or "未命名项"
            label = _WEIGHT_LABELS.get(str(raw_name).strip().lower(), str(raw_name).strip())
            raw_val = entry.get("weight")
            if raw_val is None:
                raw_val = entry.get("score")
            items.append((label, _parse_amount(raw_val)))
    return items


def _sum_usage(*usages: Optional[Dict[str, Any]]) -> Dict[str, int]:
    prompt_tokens = 0
    completion_tokens = 0
    for u in usages:
        if not isinstance(u, dict):
            continue
        prompt_tokens += int(u.get("prompt_tokens") or 0)
        completion_tokens += int(u.get("completion_tokens") or 0)
    return {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
    }


async def _call_deepseek_chat(
    system_prompt: str,
    user_prompt: str,
    temperature: float = 0.2,
    json_mode: bool = False,
    max_tokens: int = 2000,
    timeout: Optional[float] = None,
) -> Tuple[str, Dict[str, int]]:
    """通过 httpx.AsyncClient(trust_env=False) 直接调用 DeepSeek Chat Completions 接口。"""
    api_key = (Config.DEEPSEEK_API_KEY or "").strip()
    if not api_key:
        raise RuntimeError("DEEPSEEK_API_KEY 未配置")

    endpoint = resolve_deepseek_endpoint()
    req_timeout = timeout if timeout is not None else min(float(Config.DEEPSEEK_TIMEOUT), 45.0)
    payload: Dict[str, Any] = {
        "model": Config.DEEPSEEK_MODEL,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    }
    if json_mode:
        payload["response_format"] = {"type": "json_object"}

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }

    async with httpx.AsyncClient(trust_env=deepseek_trust_env(), timeout=req_timeout) as client:
        resp = await client.post(endpoint, json=payload, headers=headers)
        resp.raise_for_status()
        data = resp.json()

    choices = data.get("choices") or []
    if not choices:
        raise ValueError("DeepSeek 返回空 choices")
    content = str(((choices[0] or {}).get("message") or {}).get("content") or "").strip()
    raw_usage = data.get("usage") or {}
    usage = {
        "prompt_tokens": int(raw_usage.get("prompt_tokens") or 0),
        "completion_tokens": int(raw_usage.get("completion_tokens") or 0),
    }
    return content, usage


# ── 第 1 层：模板加载器（白名单 + 防路径穿越） ─────────────────────────────


class TemplateLoader:
    """加载招投标标准模板元数据与章节 Markdown，严防目录穿越。"""

    def __init__(self, templates_dir: Optional[str] = None):
        default_dir = Path(__file__).resolve().parent.parent.parent / "templates"
        self.templates_dir = Path(templates_dir) if templates_dir else default_dir

    def _safe_template_dir(self, template_id: str) -> Path:
        if not isinstance(template_id, str):
            raise ValueError("template_id 必须为字符串")
        tid = template_id.strip()
        if (
            not tid
            or tid not in ALLOWED_TEMPLATE_IDS
            or "/" in tid
            or "\\" in tid
            or ".." in tid
        ):
            raise ValueError(
                f"非法或不支持的模板 ID：{template_id!r}，仅允许：{', '.join(ALLOWED_TEMPLATE_IDS)}"
            )
        root_real = os.path.realpath(str(self.templates_dir))
        target_real = os.path.realpath(os.path.join(root_real, tid))
        if not target_real.startswith(root_real + os.sep):
            raise ValueError("模板路径越界，已拦截")
        target = Path(target_real)
        if not target.is_dir():
            raise ValueError(f"模板目录不存在：{tid}")
        return target

    def _safe_chapter_file(self, template_dir: Path, filename: str) -> Path:
        if not isinstance(filename, str) or "/" in filename or "\\" in filename or ".." in filename:
            raise ValueError(f"非法章节文件名：{filename!r}")
        dir_real = os.path.realpath(str(template_dir))
        file_real = os.path.realpath(os.path.join(dir_real, filename))
        if not file_real.startswith(dir_real + os.sep):
            raise ValueError(f"章节文件路径越界：{filename!r}")
        path = Path(file_real)
        if not path.is_file():
            raise ValueError(f"模板章节文件缺失：{filename}")
        return path

    def list_templates(self) -> List[Dict[str, Any]]:
        results: List[Dict[str, Any]] = []
        for tid in ALLOWED_TEMPLATE_IDS:
            tdir = self._safe_template_dir(tid)
            meta_file = self._safe_chapter_file(tdir, "meta.json")
            with open(meta_file, "r", encoding="utf-8") as f:
                meta = json.load(f)
            results.append(meta)
        return results

    def load_template(self, template_id: str) -> Dict[str, Any]:
        tdir = self._safe_template_dir(template_id)
        meta_file = self._safe_chapter_file(tdir, "meta.json")
        with open(meta_file, "r", encoding="utf-8") as f:
            meta = json.load(f)

        chapters: List[Dict[str, Any]] = []
        for ch_meta in meta.get("chapters") or []:
            ch_file = self._safe_chapter_file(tdir, ch_meta["file"])
            with open(ch_file, "r", encoding="utf-8") as f:
                content = f.read()
            chapters.append({
                "key": ch_meta["key"],
                "file": ch_meta["file"],
                "title": ch_meta["title"],
                "deterministic": bool(ch_meta.get("deterministic", True)),
                "confidence": str(ch_meta.get("confidence", "HIGH")).upper(),
                "content": content,
            })
        return {"meta": meta, "chapters": chapters}


# ── 第 2 层：确定性参数填充器（零 LLM 零幻觉） ─────────────────────────────


class ParameterFiller:
    """零 LLM 确定性参数渲染器：严格格式化数值，缺失字段一律标【待补充：xxx】。"""

    @staticmethod
    def format_money(value: Any, missing_label: str, zero_note: str = "") -> str:
        if value is None or (isinstance(value, str) and not value.strip()):
            return f"【待补充：{missing_label}】"
        parsed = _parse_amount(value)
        if parsed is None:
            return str(value).strip()
        formatted = f"{parsed:,.2f} 元"
        if abs(parsed) < 1e-9 and zero_note:
            return f"{formatted}（{zero_note}）"
        return formatted

    @staticmethod
    def format_quantity(value: Any) -> str:
        if value is None or (isinstance(value, str) and not value.strip()):
            return f"【待补充：{_PLACEHOLDER_LABELS['quantity']}】"
        if isinstance(value, bool):
            return f"【待补充：{_PLACEHOLDER_LABELS['quantity']}】"
        if isinstance(value, int):
            return str(value)
        if isinstance(value, float):
            return str(int(value)) if value.is_integer() else f"{value:g}"
        return str(value).strip()

    @staticmethod
    def format_period(value: Any, default_unit: str, missing_label: str) -> str:
        if value is None or (isinstance(value, str) and not value.strip()):
            return f"【待补充：{missing_label}】"
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            num_str = str(int(value)) if float(value).is_integer() else f"{value:g}"
            return f"{num_str} {default_unit}"
        s = str(value).strip()
        if re.fullmatch(r"\d+(?:\.\d+)?", s):
            return f"{s} {default_unit}"
        return s

    @staticmethod
    def format_text(value: Any, missing_label: str) -> str:
        if value is None:
            return f"【待补充：{missing_label}】"
        s = str(value).strip()
        if not s:
            return f"【待补充：{missing_label}】"
        return s

    @staticmethod
    def format_qualifications(qualifications: Any) -> str:
        if not qualifications:
            return f"【待补充：{_PLACEHOLDER_LABELS['qualifications_block']}】"
        if isinstance(qualifications, str):
            text = qualifications.strip()
            return text if text else f"【待补充：{_PLACEHOLDER_LABELS['qualifications_block']}】"
        if isinstance(qualifications, list):
            cleaned = [str(item).strip() for item in qualifications if str(item).strip()]
            if not cleaned:
                return f"【待补充：{_PLACEHOLDER_LABELS['qualifications_block']}】"
            return "\n".join(f"{idx}. {item}" for idx, item in enumerate(cleaned, 1))
        return f"【待补充：{_PLACEHOLDER_LABELS['qualifications_block']}】"

    @staticmethod
    def format_scoring_summary(scoring_weights: Any) -> str:
        pairs = _normalize_scoring_weights(scoring_weights)
        if not pairs:
            return f"【待补充：{_PLACEHOLDER_LABELS['scoring_summary']}】"
        parts: List[str] = []
        total = 0.0
        all_numeric = True
        for label, val in pairs:
            if val is None:
                all_numeric = False
                parts.append(f"{label}：【待补充】")
            else:
                total += val
                num_str = str(int(val)) if float(val).is_integer() else f"{val:g}"
                parts.append(f"{label} {num_str} 分")
        summary = "；".join(parts)
        if all_numeric:
            tot_str = str(int(total)) if float(total).is_integer() else f"{total:g}"
            summary += f"（合计 {tot_str} 分）"
        return summary

    def build_context(
        self,
        params: Optional[Dict[str, Any]],
        scoring_weights: Any = None,
        qualifications: Any = None,
    ) -> Dict[str, str]:
        p = params if isinstance(params, dict) else {}
        ctx: Dict[str, str] = {
            "project_number": self.format_text(p.get("project_number"), _PLACEHOLDER_LABELS["project_number"]),
            "tender_unit_name": self.format_text(p.get("tender_unit_name"), _PLACEHOLDER_LABELS["tender_unit_name"]),
            "equipment_name": self.format_text(p.get("equipment_name"), _PLACEHOLDER_LABELS["equipment_name"]),
            "model": self.format_text(p.get("model"), _PLACEHOLDER_LABELS["model"]),
            "quantity": self.format_quantity(p.get("quantity")),
            "budget_limit": self.format_money(p.get("budget_limit"), _PLACEHOLDER_LABELS["budget_limit"]),
            "deposit": self.format_money(
                p.get("deposit"),
                _PLACEHOLDER_LABELS["deposit"],
                zero_note="本项目不收取保证金",
            ),
            "deadline": self.format_text(p.get("deadline"), _PLACEHOLDER_LABELS["deadline"]),
            "delivery_period": self.format_period(
                p.get("delivery_period"), "日历天", _PLACEHOLDER_LABELS["delivery_period"]
            ),
            "warranty_period": self.format_period(
                p.get("warranty_period"), "个月", _PLACEHOLDER_LABELS["warranty_period"]
            ),
            "payment_terms": self.format_text(p.get("payment_terms"), _PLACEHOLDER_LABELS["payment_terms"]),
            "packaging_requirements": self.format_text(
                p.get("packaging_requirements"), _PLACEHOLDER_LABELS["packaging_requirements"]
            ),
            "qualifications_block": self.format_qualifications(qualifications),
            "scoring_summary": self.format_scoring_summary(scoring_weights),
            "description": self.format_text(p.get("description"), _PLACEHOLDER_LABELS["description"]),
        }
        # 透传用户额外提供的简单字段（若模板有自定义占位符）
        for k, v in p.items():
            if k not in ctx and k not in _AI_PLACEHOLDERS and isinstance(v, (str, int, float)):
                s = str(v).strip()
                if s:
                    ctx[k] = s
        return ctx

    def render_template_text(
        self,
        text: str,
        context: Dict[str, str],
        preserve_ai_markers: bool = True,
    ) -> str:
        def _replace(match: re.Match) -> str:
            key = match.group(1).strip()
            if preserve_ai_markers and key in _AI_PLACEHOLDERS:
                return match.group(0)
            if key in context:
                return context[key]
            label = _PLACEHOLDER_LABELS.get(key, key)
            return f"【待补充：{label}】"

        return re.sub(r"\{\{\s*([a-zA-Z0-9_]+)\s*\}\}", _replace, text)

    def fill_sections(
        self,
        template_data: Dict[str, Any],
        params: Optional[Dict[str, Any]],
        scoring_weights: Any = None,
        qualifications: Any = None,
    ) -> Tuple[List[Dict[str, Any]], Dict[str, str]]:
        context = self.build_context(params, scoring_weights, qualifications)
        sections: List[Dict[str, Any]] = []
        for ch in template_data.get("chapters") or []:
            is_det = bool(ch.get("deterministic", True))
            rendered = self.render_template_text(
                ch["content"],
                context,
                preserve_ai_markers=not is_det,
            )
            sections.append({
                "key": ch["key"],
                "title": ch["title"],
                "content": rendered,
                "confidence": "HIGH" if is_det else str(ch.get("confidence", "MEDIUM")).upper(),
                "ai_generated": False,
                "deterministic": is_det,
                "warning": "",
            })
        return sections, context


# ── 第 3 层：AI 条款补全器（仅 03 评标办法 & 05 技术规格书） ────────────────


class ClauseGenerator:
    """使用 DeepSeek 并行补全第 03 章评标办法细则与第 05 章技术规格书草案，异常优雅降级。"""

    def __init__(self, timeout: Optional[float] = None):
        self.timeout = timeout

    @staticmethod
    def _fallback_scoring_details(scoring_weights: Any) -> str:
        pairs = _normalize_scoring_weights(scoring_weights)
        rows = [
            "| 评审大类 | 评分细项 | 满分值 | 评分细则说明 |",
            "| --- | --- | --- | --- |",
        ]
        if pairs:
            for label, val in pairs:
                score_str = f"{int(val)}" if (val is not None and float(val).is_integer()) else (
                    f"{val:g}" if val is not None else "待补充"
                )
                rows.append(f"| {label} | 【待人工补全细分标准】 | {score_str} | 请采购人根据项目需求细化量化评审档次 |")
        else:
            rows.append("| 综合评审 | 【待人工补全评分项】 | 100 | 请采购人补充价格、技术与商务详细分值 |")
        return (
            "> **【模板降级提示】** 当前 AI 条款生成暂不可用，以下为标准占位评分框架，请人工补充细则。\n\n"
            + "\n".join(rows)
        )

    @staticmethod
    def _fallback_tech_specs(context: Dict[str, str]) -> str:
        return (
            "> **【模板降级提示】** 当前 AI 技术规格生成暂不可用，以下为标准占位参数表，请专业技术人员逐项填写。\n\n"
            "| 序号 | 参数类别 | 技术指标名称 | 技术规格与性能要求 | 偏离要求 |\n"
            "| --- | --- | --- | --- | --- |\n"
            f"| 1 | 基本配置 | 设备名称与规格 | {context['equipment_name']}（参考型号：{context['model']}，数量：{context['quantity']}） | 实质性响应 |\n"
            "| 2 | 核心性能 | 主要技术指标 | 【待专业技术人员补充客观量化参数，严禁指向唯一品牌】 | 需满足或优于 |\n"
            f"| 3 | 交付与安装 | 供货与调试 | 供货期 {context['delivery_period']}，含运输安装调试及培训 | 实质性响应 |\n"
            f"| 4 | 质保服务 | 免费质保期 | 验收合格后 {context['warranty_period']} 免费质保 | 实质性响应 |"
        )

    async def _generate_scoring_details(
        self,
        template_meta: Dict[str, Any],
        context: Dict[str, str],
        scoring_weights: Any,
        qualifications: Any,
    ) -> Tuple[str, Dict[str, int], bool, str]:
        system_prompt = (
            "你是一位精通《中华人民共和国招标投标法》和《中华人民共和国政府采购法》的资深招投标文件编制专家。\n"
            "你的任务是仅编写《评标办法》中的「详细评分细则」Markdown 段落。\n"
            "铁律约束：\n"
            "1. 严禁修改、编造或覆盖用户提供的任何金额、日期、数量、交货期、质保期或评分大类权重分值。\n"
            "2. 所有细项分值之和必须严格等于对应大类分值及总分，不得增减分值。\n"
            "3. 严禁设置地域限制、特定品牌指向、注册资本门槛或歧视性废标条款。\n"
            "4. 直接输出规范的 Markdown 内容（包含 Markdown 评分细则表格），不要输出额外开场白或代码块围栏。"
        )
        user_prompt = (
            f"采购方式：{template_meta.get('procurement_method', '公开招标')}\n"
            f"采购设备：{context['equipment_name']}（参考型号：{context['model']}，数量：{context['quantity']}）\n"
            f"最高限价：人民币 {context['budget_limit']}\n"
            f"供货期：{context['delivery_period']}；质保期：{context['warranty_period']}\n"
            f"评分权重（必须严格遵守，严禁更改分值）：{context['scoring_summary']}\n"
            f"原始权重数据：{json.dumps(scoring_weights or {}, ensure_ascii=False)}\n"
            f"资格要求：\n{context['qualifications_block']}\n\n"
            "请输出：\n"
            "1. 价格分计算公式（采用低价优先法，满足招标文件要求且投标价格最低的投标报价为评标基准价）；\n"
            "2. 一张完整的 Markdown 评分细则表（列：评审大类 | 评分细项 | 分值 | 量化评分标准），各细项分值严格对齐上述权重；\n"
            "3. 简要的评标汇总与同分排序规则。"
        )
        try:
            text, usage = await _call_deepseek_chat(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                temperature=0.2,
                json_mode=False,
                max_tokens=1600,
                timeout=self.timeout,
            )
            if not text:
                raise ValueError("DeepSeek 返回空评标细则")
            return text, usage, True, ""
        except Exception as exc:
            logger.warning("ClauseGenerator 03_评标办法 AI 生成失败，优雅降级为模板占位: %s", exc)
            return (
                self._fallback_scoring_details(scoring_weights),
                {"prompt_tokens": 0, "completion_tokens": 0},
                False,
                f"评标办法 AI 细化生成失败，已降级为标准占位框架（原因：{exc}）",
            )

    async def _generate_tech_specs(
        self,
        context: Dict[str, str],
        params: Optional[Dict[str, Any]],
    ) -> Tuple[str, Dict[str, int], bool, str]:
        p = params if isinstance(params, dict) else {}
        desc = str(p.get("description") or "").strip() or "暂无补充需求说明，请依据常规行业通用技术标准起草中性参数草案。"
        system_prompt = (
            "你是一位资深招投标技术规格书编制专家，擅长起草合规、客观、无品牌排他性的设备技术规格参数草案。\n"
            "铁律约束：\n"
            "1. 严禁修改任何已给定的采购数量、预算金额、交货期、质保期或包装运输要求。\n"
            "2. 严禁指定唯一品牌、专利号或明显指向特定单一型号的排他参数组合，关键参数须采用区间、≥/≤ 或「满足或优于」中性表述。\n"
            "3. 所有参数仅作建议草案，直接输出规范 Markdown 表格（列：序号 | 参数类别 | 技术指标名称 | 技术规格与性能要求 | 响应要求）以及安装培训与验收要求要点，不要输出代码块围栏。"
        )
        user_prompt = (
            f"采购设备名称：{context['equipment_name']}\n"
            f"参考型号：{context['model']}\n"
            f"采购数量：{context['quantity']}\n"
            f"供货期：{context['delivery_period']}\n"
            f"免费质保期：{context['warranty_period']}\n"
            f"包装与运输要求：{context['packaging_requirements']}\n"
            f"项目技术需求描述：{desc}\n\n"
            "请生成一份结构清晰、客观中立的设备技术规格参数表（8~12 行核心参数）及安装调试/培训验收草案。"
        )
        try:
            text, usage = await _call_deepseek_chat(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                temperature=0.3,
                json_mode=False,
                max_tokens=1800,
                timeout=self.timeout,
            )
            if not text:
                raise ValueError("DeepSeek 返回空技术规格书")
            return text, usage, True, "技术规格书为 AI 建议草案，请专业人员逐项核实后再发布。"
        except Exception as exc:
            logger.warning("ClauseGenerator 05_技术规格书 AI 生成失败，优雅降级为模板占位: %s", exc)
            return (
                self._fallback_tech_specs(context),
                {"prompt_tokens": 0, "completion_tokens": 0},
                False,
                f"技术规格书 AI 草案生成失败，已降级为标准占位表格（原因：{exc}）",
            )

    async def complete_sections(
        self,
        sections: List[Dict[str, Any]],
        template_meta: Dict[str, Any],
        context: Dict[str, str],
        params: Optional[Dict[str, Any]],
        scoring_weights: Any,
        qualifications: Any,
    ) -> Tuple[List[Dict[str, Any]], Dict[str, int]]:
        """并行调用 DeepSeek 仅补全 03 评标办法与 05 技术规格书，其他确定性章节零改动。"""
        idx_03 = next((i for i, s in enumerate(sections) if s["key"] == "03_评标办法"), None)
        idx_05 = next((i for i, s in enumerate(sections) if s["key"] == "05_技术规格书"), None)

        tasks = []
        task_keys = []
        if idx_03 is not None:
            tasks.append(self._generate_scoring_details(template_meta, context, scoring_weights, qualifications))
            task_keys.append("03")
        if idx_05 is not None:
            tasks.append(self._generate_tech_specs(context, params))
            task_keys.append("05")

        if not tasks:
            return sections, {"prompt_tokens": 0, "completion_tokens": 0}

        results = await asyncio.gather(*tasks)
        total_usage = {"prompt_tokens": 0, "completion_tokens": 0}

        for key, (generated_md, usage, ok, warning) in zip(task_keys, results):
            total_usage = _sum_usage(total_usage, usage)
            if key == "03" and idx_03 is not None:
                sec = sections[idx_03]
                if "{{ai_scoring_details}}" in sec["content"]:
                    sec["content"] = sec["content"].replace("{{ai_scoring_details}}", generated_md)
                else:
                    sec["content"] = sec["content"].rstrip() + "\n\n" + generated_md
                sec["ai_generated"] = ok
                sec["confidence"] = "MEDIUM" if ok else "LOW"
                sec["warning"] = warning
            elif key == "05" and idx_05 is not None:
                sec = sections[idx_05]
                if "{{ai_tech_specs}}" in sec["content"]:
                    sec["content"] = sec["content"].replace("{{ai_tech_specs}}", generated_md)
                else:
                    sec["content"] = sec["content"].rstrip() + "\n\n" + generated_md
                # 强制保障第 05 章开头具备醒目【AI 建议草案，请专业人员逐项核实】横幅
                if _DRAFT_BANNER_KEY not in sec["content"]:
                    sec["content"] = f"{_DRAFT_BANNER_LINE}\n\n{sec['content']}"
                sec["ai_generated"] = ok
                sec["confidence"] = "LOW"
                sec["warning"] = warning

        return sections, total_usage


# ── 第 4 层：自审校验器（4 硬规则代码校验 + 3 软规则单次 LLM 校验） ────────


class SelfAuditor:
    """招标文件合规自审器：4 条确定性硬规则 + 单次 JSON 调用 3 条软规则。"""

    def __init__(self, timeout: Optional[float] = None):
        self.timeout = timeout

    def run_hard_rules(
        self,
        params: Optional[Dict[str, Any]],
        scoring_weights: Any,
        sections: Optional[List[Dict[str, Any]]],
        template_id: Optional[str] = None,
        today: Optional[date] = None,
    ) -> List[Dict[str, str]]:
        issues: List[Dict[str, str]] = []
        p = params if isinstance(params, dict) else {}
        sec_list = sections if isinstance(sections, list) else []
        ref_today = today or date.today()

        # 硬规则 1：score_weights_sum（权重分值之和必须等于 100，误差 > 0.01 → error）
        pairs = _normalize_scoring_weights(scoring_weights)
        if not pairs:
            issues.append({
                "rule": "score_weights_sum",
                "type": "hard",
                "severity": "error",
                "chapter": "第三章 评标办法",
                "message": "未提供评分权重配置（scoring_weights 为空），总分无法等于 100 分。",
                "suggestion": "请补充价格分、技术分、商务分等权重项，确保各项分值之和严格等于 100。",
            })
        else:
            invalid_items = [label for label, val in pairs if val is None or val < 0]
            if invalid_items:
                issues.append({
                    "rule": "score_weights_sum",
                    "type": "hard",
                    "severity": "error",
                    "chapter": "第三章 评标办法",
                    "message": f"评分权重存在非法或负分项：{', '.join(invalid_items)}。",
                    "suggestion": "请将所有评分项调整为非负数值，并保证总分等于 100。",
                })
            else:
                total_score = sum(val for _, val in pairs if val is not None)
                if abs(total_score - 100.0) > 0.01:
                    detail_str = " + ".join(
                        f"{label}({val:g})" for label, val in pairs if val is not None
                    )
                    issues.append({
                        "rule": "score_weights_sum",
                        "type": "hard",
                        "severity": "error",
                        "chapter": "第三章 评标办法",
                        "message": f"评分权重之和为 {total_score:g} 分（{detail_str}），不等于 100 分。",
                        "suggestion": "请调整各评分项权重，确保总分严格等于 100.00 分。",
                    })

        # 硬规则 2：date_chain（deadline 格式合法且不得早于今天；公开招标不足 20 天 → warning）
        raw_deadline = p.get("deadline")
        deadline_dt = _parse_deadline_date(raw_deadline)
        if deadline_dt is None:
            issues.append({
                "rule": "date_chain",
                "type": "hard",
                "severity": "error",
                "chapter": "第一章 招标公告 / 第二章 投标人须知前附表",
                "message": f"投标截止时间（deadline={raw_deadline!r}）缺失或日期格式不合法。",
                "suggestion": "请提供合法日期格式（例如 YYYY-MM-DD 或 YYYY-MM-DD HH:MM）。",
            })
        else:
            delta_days = (deadline_dt - ref_today).days
            if delta_days < 0:
                issues.append({
                    "rule": "date_chain",
                    "type": "hard",
                    "severity": "error",
                    "chapter": "第一章 招标公告 / 第二章 投标人须知前附表",
                    "message": f"投标截止日期（{deadline_dt.isoformat()}）早于当前日期（{ref_today.isoformat()}），已过期无效。",
                    "suggestion": "请将投标截止日期调整为未来合法日期。",
                })
            else:
                is_public = self._is_public_tender(template_id, p, sec_list)
                if is_public and delta_days < 20:
                    issues.append({
                        "rule": "date_chain",
                        "type": "hard",
                        "severity": "warning",
                        "chapter": "第一章 招标公告 / 第二章 投标人须知前附表",
                        "message": (
                            f"公开招标投标截止日期（{deadline_dt.isoformat()}）距当前日期仅剩 {delta_days} 天，"
                            "不足 20 日，可能违反《中华人民共和国招标投标法》第二十四条法定最短 20 日公告期规定。"
                        ),
                        "suggestion": "请确认招标文件发出日至投标截止日不少于 20 日，建议将截止日期延后至距今至少 20 天之后。",
                    })

        # 硬规则 3：deposit_cap（budget_limit > 0 且 deposit > budget_limit * 0.02 → error）
        budget = _parse_amount(p.get("budget_limit"))
        deposit = _parse_amount(p.get("deposit"))
        if deposit is not None and deposit < 0:
            issues.append({
                "rule": "deposit_cap",
                "type": "hard",
                "severity": "error",
                "chapter": "第二章 投标人须知前附表",
                "message": f"投标保证金（{deposit:,.2f} 元）不能为负数。",
                "suggestion": "请将投标保证金修改为 0 或不超过预算金额 2% 的合法金额。",
            })
        elif budget is not None and budget > 0 and deposit is not None:
            cap = budget * 0.02
            if deposit > cap + 1e-6:
                ratio = (deposit / budget) * 100.0
                issues.append({
                    "rule": "deposit_cap",
                    "type": "hard",
                    "severity": "error",
                    "chapter": "第二章 投标人须知前附表",
                    "message": (
                        f"投标保证金（{deposit:,.2f} 元，占预算 {ratio:.2f}%）超过预算金额（{budget:,.2f} 元）的 2% 法定上限"
                        f"（上限为 {cap:,.2f} 元），违反《招标投标法实施条例》第二十六条及《政府采购法实施条例》第三十三条。"
                    ),
                    "suggestion": f"请将投标保证金下调至不超过 {cap:,.2f} 元（或设为 0 元免收保证金）。",
                })

        # 硬规则 4：required_chapters（必须涵盖 5 大核心要素且正文非空）
        missing_elements: List[str] = []
        for elem_name, keywords in _REQUIRED_CHAPTER_SPECS:
            found = False
            for sec in sec_list:
                if not isinstance(sec, dict):
                    continue
                key_title = f"{sec.get('key') or ''} {sec.get('title') or ''}"
                content = str(sec.get("content") or "").strip()
                if content and any(kw in key_title for kw in keywords):
                    found = True
                    break
            if not found:
                missing_elements.append(elem_name)

        if missing_elements:
            issues.append({
                "rule": "required_chapters",
                "type": "hard",
                "severity": "error",
                "chapter": " / ".join(missing_elements),
                "message": f"招标文件缺少必备核心章节或章节正文为空：{'、'.join(missing_elements)}。",
                "suggestion": "请补齐招标公告、投标人须知、评标办法、合同条款与技术规格书全部 5 大核心要素。",
            })

        return issues

    @staticmethod
    def _is_public_tender(
        template_id: Optional[str],
        params: Dict[str, Any],
        sections: List[Dict[str, Any]],
    ) -> bool:
        if template_id == "public_tender":
            return True
        if template_id in ("invited_tender", "competitive_negotiation"):
            return False
        method = str(params.get("procurement_method") or "").strip()
        if "公开招标" in method:
            return True
        if any(m in method for m in ("邀请招标", "竞争性谈判")):
            return False
        combined = " ".join(
            f"{s.get('title') or ''} {str(s.get('content') or '')[:300]}"
            for s in sections
            if isinstance(s, dict)
        )
        if "竞争性谈判" in combined or "邀请招标" in combined:
            return False
        return "公开招标" in combined or not combined

    @staticmethod
    def _build_soft_audit_digest(params: Optional[Dict[str, Any]], sections: List[Dict[str, Any]]) -> str:
        parts: List[str] = []
        if isinstance(params, dict) and params:
            safe_params = {
                k: params[k]
                for k in (
                    "project_number",
                    "tender_unit_name",
                    "equipment_name",
                    "model",
                    "quantity",
                    "budget_limit",
                    "deposit",
                    "deadline",
                    "delivery_period",
                    "warranty_period",
                    "payment_terms",
                )
                if k in params
            }
            parts.append("【结构化参数基准】\n" + json.dumps(safe_params, ensure_ascii=False))

        budget_chars = 14000
        per_sec_cap = max(1500, budget_chars // max(len(sections), 1))
        for idx, sec in enumerate(sections, 1):
            if not isinstance(sec, dict):
                continue
            title = sec.get("title") or sec.get("key") or f"第{idx}章"
            content = str(sec.get("content") or "").strip()
            if len(content) > per_sec_cap:
                content = content[:per_sec_cap] + "\n...(内容略)"
            parts.append(f"=== {title} ===\n{content}")
        return "\n\n".join(parts)

    async def run_soft_rules(
        self,
        params: Optional[Dict[str, Any]],
        sections: Optional[List[Dict[str, Any]]],
    ) -> Tuple[List[Dict[str, str]], Dict[str, int]]:
        """将 3 条软规则合并为单次结构化 JSON DeepSeek 调用，快速完成跨章矛盾/排他条款/品牌指向核查。"""
        sec_list = sections if isinstance(sections, list) else []
        if not sec_list:
            return [], {"prompt_tokens": 0, "completion_tokens": 0}

        digest = self._build_soft_audit_digest(params, sec_list)
        system_prompt = (
            "你是一位资深中国招投标合规审计专家。请一次性对招标文件全文执行以下 3 项合规审查，并严格输出单个 JSON 对象：\n"
            "1. cross_chapter_contradiction（跨章节矛盾）：逐一比对各章节（特别是招标公告、投标人须知前附表、评标办法、合同主要条款、技术规格书、投标文件格式）中的"
            "供货期/交货期、免费质保期、预算/最高限价、保证金、采购数量、付款方式与投标截止时间。若不同章节数值不一致（例如第2章写60天而第4章写90天），必须报告 severity=\"error\" 并准确引用两侧原文。\n"
            "2. unfair_exclusion（不合理排他/差别待遇条款）：检查是否存在违反《招投标法实施条例》第三十二条的地域限制、注册资本门槛、特定奖项/不合理业绩规模等排他性废标条款。\n"
            "3. brand_bias（品牌/型号指向性风险）：检查技术规格书是否存在未标注「或同等及以上」的唯一品牌指向、专利锁定或组合排他参数。\n\n"
            "输出严格遵守以下 JSON 结构（不得包含 JSON 以外的任何文字）：\n"
            "{\n"
            "  \"issues\": [\n"
            "    {\n"
            "      \"rule\": \"cross_chapter_contradiction | unfair_exclusion | brand_bias\",\n"
            "      \"severity\": \"error | warning\",\n"
            "      \"chapter\": \"涉及章节\",\n"
            "      \"message\": \"具体问题描述（须引用原文依据或冲突数值）\",\n"
            "      \"suggestion\": \"可执行修改建议\"\n"
            "    }\n"
            "  ]\n"
            "}\n"
            "若某项检查无问题则不要编造问题；若全部合规返回 {\"issues\": []}。"
        )
        user_prompt = f"请审查以下招标文件全文并输出 JSON 报告：\n\n{digest}"

        try:
            raw_text, usage = await _call_deepseek_chat(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                temperature=0.0,
                json_mode=True,
                max_tokens=1200,
                timeout=self.timeout,
            )
            json_str = extract_first_json_object(raw_text)
            if not json_str:
                raise ValueError("软规则审计未返回有效 JSON 对象")
            parsed = json.loads(json_str)
            raw_issues = parsed.get("issues") if isinstance(parsed, dict) else []
            if not isinstance(raw_issues, list):
                raw_issues = []

            normalized: List[Dict[str, str]] = []
            for item in raw_issues:
                if not isinstance(item, dict):
                    continue
                rule = str(item.get("rule") or "").strip()
                if rule not in _SOFT_RULE_NAMES:
                    continue
                sev = str(item.get("severity") or "warning").strip().lower()
                if sev not in ("error", "warning"):
                    sev = "warning"
                msg = str(item.get("message") or "").strip()
                if not msg:
                    continue
                normalized.append({
                    "rule": rule,
                    "type": "soft",
                    "severity": sev,
                    "chapter": str(item.get("chapter") or "全文").strip(),
                    "message": msg,
                    "suggestion": str(item.get("suggestion") or "请人工复核并修订对应条款。").strip(),
                })
            return normalized, usage
        except Exception as exc:
            logger.warning("SelfAuditor 软规则 LLM 审查失败，已降级保留硬规则结果: %s", exc)
            return (
                [{
                    "rule": "soft_audit_unavailable",
                    "type": "soft",
                    "severity": "warning",
                    "chapter": "全文",
                    "message": f"AI 软规则语义审查暂不可用，已完成全部 4 项硬规则校验（原因：{exc}）。",
                    "suggestion": "请检查 DeepSeek 服务可用性后重试，或人工核对跨章节条款一致性。",
                }],
                {"prompt_tokens": 0, "completion_tokens": 0},
            )

    async def audit(
        self,
        params: Optional[Dict[str, Any]],
        scoring_weights: Any,
        sections: Optional[List[Dict[str, Any]]],
        run_soft_rules: bool = True,
        template_id: Optional[str] = None,
        today: Optional[date] = None,
    ) -> Dict[str, Any]:
        t0 = time.time()
        issues = self.run_hard_rules(
            params=params,
            scoring_weights=scoring_weights,
            sections=sections,
            template_id=template_id,
            today=today,
        )
        usage = {"prompt_tokens": 0, "completion_tokens": 0}
        if run_soft_rules:
            soft_issues, soft_usage = await self.run_soft_rules(params=params, sections=sections)
            issues.extend(soft_issues)
            usage = _sum_usage(usage, soft_usage)

        error_count = sum(1 for it in issues if it.get("severity") == "error")
        warning_count = sum(1 for it in issues if it.get("severity") == "warning")
        return {
            "passed": error_count == 0,
            "error_count": error_count,
            "warning_count": warning_count,
            "issues": issues,
            "usage": usage,
            "latency_ms": int((time.time() - t0) * 1000),
        }


# ── Word 导出器（Markdown 表格自动转为真实 Word Table） ─────────────────────


class DocxExporter:
    """将结构化招标文件章节渲染为规范排版的 .docx 字节流。"""

    _TABLE_SEP_RE = re.compile(r"^\s*\|?(?:\s*:?-{2,}:?\s*\|)+\s*:?-{2,}:?\s*\|?\s*$")
    _INLINE_BOLD_RE = re.compile(r"(\*\*[^*]+\*\*)")

    @staticmethod
    def _configure_fonts(doc: Document) -> None:
        configure_chinese_fonts(doc)

    @classmethod
    def _append_rich_runs(cls, paragraph, text: str) -> None:
        parts = cls._INLINE_BOLD_RE.split(text)
        for part in parts:
            if not part:
                continue
            if part.startswith("**") and part.endswith("**") and len(part) > 4:
                run = paragraph.add_run(part[2:-2])
                run.bold = True
            else:
                paragraph.add_run(part)

    @staticmethod
    def _split_md_table_row(line: str) -> List[str]:
        stripped = line.strip()
        if stripped.startswith("|"):
            stripped = stripped[1:]
        if stripped.endswith("|"):
            stripped = stripped[:-1]
        return [cell.strip().replace("**", "") for cell in stripped.split("|")]

    @staticmethod
    def _shade_cell(cell, fill_hex: str) -> None:
        shade_cell(cell, fill_hex)

    @classmethod
    def _render_markdown_table(cls, doc: Document, table_lines: List[str]) -> None:
        if len(table_lines) < 2:
            return
        header = cls._split_md_table_row(table_lines[0])
        data_rows = [cls._split_md_table_row(ln) for ln in table_lines[2:] if ln.strip()]
        num_cols = max([len(header)] + [len(r) for r in data_rows])
        if num_cols <= 0:
            return

        table = doc.add_table(rows=1 + len(data_rows), cols=num_cols)
        table.style = "Table Grid"
        table.alignment = WD_TABLE_ALIGNMENT.CENTER

        # 表头行加粗与淡蓝底纹
        hdr_cells = table.rows[0].cells
        for c_idx in range(num_cols):
            val = header[c_idx] if c_idx < len(header) else ""
            hdr_cells[c_idx].text = ""
            p = hdr_cells[c_idx].paragraphs[0]
            run = p.add_run(val)
            run.bold = True
            run.font.size = Pt(9.5)
            cls._shade_cell(hdr_cells[c_idx], "D9E2F3")

        for r_idx, row_vals in enumerate(data_rows, start=1):
            row_cells = table.rows[r_idx].cells
            for c_idx in range(num_cols):
                val = row_vals[c_idx] if c_idx < len(row_vals) else ""
                row_cells[c_idx].text = ""
                p = row_cells[c_idx].paragraphs[0]
                run = p.add_run(val)
                run.font.size = Pt(9.5)

        doc.add_paragraph("")

    @classmethod
    def _render_markdown_body(cls, doc: Document, markdown_text: str) -> None:
        lines = (markdown_text or "").replace("\r\n", "\n").split("\n")
        i = 0
        total = len(lines)
        while i < total:
            line = lines[i]
            stripped = line.strip()
            if not stripped:
                i += 1
                continue

            # 跳过 Markdown 水平分隔线
            if re.fullmatch(r"[-*_]{3,}", stripped):
                i += 1
                continue

            # Markdown 表格块检测（当前行含 | 且下一行为分隔线）
            if "|" in stripped and i + 1 < total and cls._TABLE_SEP_RE.match(lines[i + 1]):
                table_lines = [lines[i], lines[i + 1]]
                i += 2
                while i < total and "|" in lines[i] and lines[i].strip():
                    table_lines.append(lines[i])
                    i += 1
                cls._render_markdown_table(doc, table_lines)
                continue

            # Markdown 子标题（## / ### / ####）
            heading_match = re.match(r"^(#{1,4})\s+(.+)$", stripped)
            if heading_match:
                hashes, h_text = heading_match.group(1), heading_match.group(2).strip()
                level = min(len(hashes) + 1, 4) if len(hashes) >= 2 else 2
                doc.add_heading(h_text.replace("**", ""), level=level)
                i += 1
                continue

            # 引用块（> ...）用于醒目标注 AI 草案提示
            if stripped.startswith(">"):
                quote_text = stripped.lstrip(">").strip()
                p = doc.add_paragraph()
                p.paragraph_format.left_indent = Pt(14)
                run_prefix = p.add_run("提示：") if not quote_text.startswith("**") else None
                if run_prefix:
                    run_prefix.bold = True
                    run_prefix.font.color.rgb = RGBColor(0x9A, 0x34, 0x12)
                cls._append_rich_runs(p, quote_text)
                for r in p.runs:
                    r.font.color.rgb = RGBColor(0x9A, 0x34, 0x12)
                i += 1
                continue

            # 无序列表项
            if re.match(r"^[-*+]\s+", stripped):
                item_text = re.sub(r"^[-*+]\s+", "", stripped)
                p = doc.add_paragraph(style="List Bullet")
                cls._append_rich_runs(p, item_text)
                i += 1
                continue

            # 普通段落或编号条款
            p = doc.add_paragraph()
            cls._append_rich_runs(p, stripped)
            i += 1

    def export(
        self,
        title: str,
        project_number: str,
        sections: List[Dict[str, Any]],
    ) -> bytes:
        if not sections:
            raise ValueError("导出章节列表（sections）不能为空")

        doc = Document()
        self._configure_fonts(doc)

        # 封面标题与项目编号
        cover_title = doc.add_paragraph()
        cover_title.alignment = WD_ALIGN_PARAGRAPH.CENTER
        cover_title.paragraph_format.space_before = Pt(36)
        cover_title.paragraph_format.space_after = Pt(12)
        title_run = cover_title.add_run((title or "招标文件").strip())
        title_run.bold = True
        title_run.font.size = Pt(22)
        title_run.font.color.rgb = RGBColor(0x1E, 0x3A, 0x5F)

        if project_number and str(project_number).strip():
            sub_p = doc.add_paragraph()
            sub_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            sub_p.paragraph_format.space_after = Pt(20)
            sub_run = sub_p.add_run(f"项目编号：{str(project_number).strip()}")
            sub_run.font.size = Pt(12)
            sub_run.font.color.rgb = RGBColor(0x47, 0x55, 0x69)

        # 分章一级标题与正文渲染
        for idx, sec in enumerate(sections, 1):
            if not isinstance(sec, dict):
                continue
            sec_title = str(sec.get("title") or sec.get("key") or f"第{idx}章").strip()
            doc.add_heading(sec_title, level=1)
            self._render_markdown_body(doc, str(sec.get("content") or ""))

        buf = io.BytesIO()
        doc.save(buf)
        return buf.getvalue()


# ── 总控编排服务（供 FastAPI 路由复用） ────────────────────────────────────


class TenderDocGenService:
    """编排四层招标文件智能生成、合规自审与 Word 导出流水线。"""

    def __init__(
        self,
        templates_dir: Optional[str] = None,
        timeout: Optional[float] = None,
    ):
        self.loader = TemplateLoader(templates_dir=templates_dir)
        self.filler = ParameterFiller()
        self.clause_generator = ClauseGenerator(timeout=timeout)
        self.auditor = SelfAuditor(timeout=timeout)
        self.exporter = DocxExporter()

    def list_templates(self) -> List[Dict[str, Any]]:
        return self.loader.list_templates()

    async def generate(
        self,
        tender_id: Optional[int],
        template_id: str,
        params: Optional[Dict[str, Any]] = None,
        scoring_weights: Any = None,
        qualifications: Any = None,
        run_audit: bool = True,
        run_soft_rules: bool = True,
    ) -> Dict[str, Any]:
        t0 = time.time()
        template_data = self.loader.load_template(template_id)
        meta = template_data["meta"]

        effective_weights = scoring_weights if scoring_weights is not None else meta.get("default_scoring_weights")
        effective_quals = qualifications if qualifications is not None else meta.get("default_qualifications")

        # 第 2 层：确定性填充
        sections, context = self.filler.fill_sections(
            template_data=template_data,
            params=params,
            scoring_weights=effective_weights,
            qualifications=effective_quals,
        )

        # 第 3 层：仅对 03 评标办法 & 05 技术规格书执行 AI 补全
        sections, gen_usage = await self.clause_generator.complete_sections(
            sections=sections,
            template_meta=meta,
            context=context,
            params=params,
            scoring_weights=effective_weights,
            qualifications=effective_quals,
        )

        # 第 4 层：可选合规自审
        audit_report = None
        audit_usage = {"prompt_tokens": 0, "completion_tokens": 0}
        if run_audit:
            audit_report = await self.auditor.audit(
                params=params,
                scoring_weights=effective_weights,
                sections=sections,
                run_soft_rules=run_soft_rules,
                template_id=template_id,
            )
            audit_usage = audit_report.get("usage") or audit_usage

        total_usage = _sum_usage(gen_usage, audit_usage)
        latency_ms = int((time.time() - t0) * 1000)
        logger.info(
            "招标文件智能生成完成 tender_id=%s template_id=%s sections=%d run_audit=%s passed=%s latency_ms=%d",
            tender_id,
            template_id,
            len(sections),
            run_audit,
            audit_report.get("passed") if isinstance(audit_report, dict) else None,
            latency_ms,
        )
        return {
            "tender_id": tender_id,
            "template_id": template_id,
            "sections": sections,
            "audit": audit_report,
            "usage": total_usage,
            "latency_ms": latency_ms,
        }

    async def audit(
        self,
        tender_id: Optional[int],
        params: Optional[Dict[str, Any]],
        scoring_weights: Any,
        sections: Optional[List[Dict[str, Any]]],
        run_soft_rules: bool = True,
        template_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        report = await self.auditor.audit(
            params=params,
            scoring_weights=scoring_weights,
            sections=sections,
            run_soft_rules=run_soft_rules,
            template_id=template_id,
        )
        logger.info(
            "招标文件自审完成 tender_id=%s passed=%s errors=%d warnings=%d soft=%s latency_ms=%d",
            tender_id,
            report["passed"],
            report["error_count"],
            report["warning_count"],
            run_soft_rules,
            report["latency_ms"],
        )
        return report

    def export_docx(
        self,
        title: str,
        project_number: str,
        sections: List[Dict[str, Any]],
    ) -> bytes:
        return self.exporter.export(
            title=title,
            project_number=project_number,
            sections=sections,
        )
