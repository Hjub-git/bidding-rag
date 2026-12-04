# -*- coding: utf-8 -*-
"""ComplianceReviewAgent 原子工具集与 Citation Grounding Guard。

核心安全约束：
1. Schema 绝不暴露 tender_id / bid_doc_id，所有检索与邻块读取均由 ToolContext 强注入锁定；
2. 每次检索/读邻块返回的 chunk_id 自动登记到 ctx.seen_chunk_ids 白名单；
3. finalize 工具执行 Citation Grounding Guard：肯定/偏离结论必须引用白名单内的 chunk_id，
   若证据为空或包含未检索的伪造 ID，代码层强制降级为 NEEDS_REVIEW + LOW 并标记 evidence_ungrounded=True。
"""

import asyncio
from dataclasses import dataclass, field
import json
import re
import time
from typing import Any, Dict, Iterable, List, Optional, Set

import jieba

from app.core.metrics import COMPLIANCE_AGENT_TOOL_CALLS_TOTAL

_QUERY_STOPWORDS = {
    "要求", "投标", "招标", "文件", "项目", "提供", "满足", "必须",
    "不得", "应当", "以及", "或者", "相关", "规定", "说明", "进行",
}

_GROUNDABLE_STATUSES = {
    "COMPLIANT",
    "POSITIVE_DEVIATION",
    "NEGATIVE_DEVIATION",
}
_ALL_VALID_STATUSES = _GROUNDABLE_STATUSES | {"MISSING", "NEEDS_REVIEW"}
_VALID_CONFIDENCES = {"HIGH", "MEDIUM", "LOW"}


def split_bid_content_paragraphs(bid_content: Optional[str]) -> List[Dict[str, Any]]:
    """将纯文本 bid_content 切分为带 text_p{idx} ID 的段落列表。"""
    if not bid_content or not bid_content.strip():
        return []
    raw_lines = [ln.strip() for ln in bid_content.splitlines() if len(ln.strip()) >= 2]
    if not raw_lines:
        raw_lines = [bid_content.strip()]
    return [
        {
            "chunk_id": f"text_p{idx}",
            "chunk_index": idx,
            "page": None,
            "content": text,
            "metadata": {"chunk_id": f"text_p{idx}", "chunk_index": idx},
        }
        for idx, text in enumerate(raw_lines)
    ]


def _extract_query_tokens(query: str) -> List[str]:
    """提取去重查询词元（jieba 分词 + 去纯标点），用于纯文本段落与无分 mock 打分。"""
    raw_tokens = [
        t.strip().lower()
        for t in jieba.cut(query or "")
        if len(t.strip()) >= 2 and not re.fullmatch(r"[\W_]+", t.strip())
    ]
    deduped: List[str] = []
    seen: Set[str] = set()
    for tok in raw_tokens:
        if tok not in seen:
            seen.add(tok)
            deduped.append(tok)
    non_stop = [t for t in deduped if t not in _QUERY_STOPWORDS]
    return non_stop if non_stop else deduped


def score_query_against_text(query: str, text: str) -> float:
    """计算查询词元在目标文本中的命中覆盖率 [0.0, 1.0]。"""
    tokens = _extract_query_tokens(query)
    if not tokens or not text:
        return 0.0
    text_low = text.lower()
    matched = sum(1 for tok in tokens if tok in text_low)
    return matched / len(tokens)


@dataclass
class ToolContext:
    """强注入隔离的 Agent 工具执行上下文。"""

    tender_id: int
    bid_doc_id: Optional[int] = None
    bid_content: Optional[str] = None
    rag_service: Any = None
    initial_chunk_ids: Iterable[str] = field(default_factory=list)
    seen_chunk_ids: Set[str] = field(default_factory=set)
    chunk_pages: Dict[str, Any] = field(default_factory=dict)
    trace: List[Dict[str, Any]] = field(default_factory=list)
    tool_calls_count: int = 0
    paragraphs: List[Dict[str, Any]] = field(default_factory=list)
    final_decision: Optional[Dict[str, Any]] = None

    def __post_init__(self) -> None:
        for cid in self.initial_chunk_ids:
            if cid:
                self.seen_chunk_ids.add(str(cid))
        if not self.paragraphs and self.bid_content:
            self.paragraphs = split_bid_content_paragraphs(self.bid_content)

    def register_hits(self, hits: List[Dict[str, Any]]) -> List[str]:
        """登记工具返回的 chunk_id 到白名单并缓存页码。"""
        ids: List[str] = []
        for h in hits:
            cid = h.get("chunk_id")
            if cid:
                cid_str = str(cid)
                self.seen_chunk_ids.add(cid_str)
                if h.get("page") is not None:
                    self.chunk_pages[cid_str] = h.get("page")
                ids.append(cid_str)
        return ids


TOOL_SCHEMAS: List[Dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "search_bid_doc",
            "description": "在当前投标文件中按关键词或语义查询相关响应片段（支持同义词、型号、证书名改写检索）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "检索查询词，建议包含具体参数名、设备部件、资质名称或替代词",
                    },
                    "k": {
                        "type": "integer",
                        "description": "返回片段数量，默认 3（范围 1~5）",
                        "default": 3,
                    },
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_neighbors",
            "description": "读取指定 chunk_id 前后相邻片段，解决表格跨块或条款说明被截断问题。",
            "parameters": {
                "type": "object",
                "properties": {
                    "chunk_id": {
                        "type": "string",
                        "description": "已检索到的片段 chunk_id",
                    },
                    "window": {
                        "type": "integer",
                        "description": "前后扩展窗口大小，默认 1（范围 1~2）",
                        "default": 1,
                    },
                },
                "required": ["chunk_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "compare_quantity",
            "description": "调用确定性单位换算规则引擎比对数值/工期/质保期要求与投标响应（严禁心算）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "tender_text": {
                        "type": "string",
                        "description": "招标文件数值或时间要求原文",
                    },
                    "bid_text": {
                        "type": "string",
                        "description": "投标文件对应的数值或时间响应原文",
                    },
                },
                "required": ["tender_text", "bid_text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "finalize",
            "description": "提交最终合规审查结论与已检索到的证据 chunk_id 列表。",
            "parameters": {
                "type": "object",
                "properties": {
                    "status": {
                        "type": "string",
                        "enum": [
                            "COMPLIANT",
                            "NEGATIVE_DEVIATION",
                            "POSITIVE_DEVIATION",
                            "MISSING",
                            "NEEDS_REVIEW",
                        ],
                    },
                    "evidence_chunk_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "支持本结论的 chunk_id 列表，必须来自已检索结果",
                    },
                    "bid_response": {
                        "type": "string",
                        "description": "提炼后的投标文件响应摘要",
                    },
                    "reason": {
                        "type": "string",
                        "description": "判定依据与偏离说明",
                    },
                    "confidence": {
                        "type": "string",
                        "enum": ["HIGH", "MEDIUM", "LOW"],
                        "default": "MEDIUM",
                    },
                },
                "required": ["status", "evidence_chunk_ids", "bid_response", "reason"],
            },
        },
    },
]


def _format_rag_hits(raw_hits: List[Dict[str, Any]], doc_id: Optional[int], query: str) -> List[Dict[str, Any]]:
    formatted: List[Dict[str, Any]] = []
    for idx, hit in enumerate(raw_hits or []):
        md = hit.get("metadata") or {}
        raw_cidx = md.get("chunk_index", idx)
        cid = md.get("chunk_id") or hit.get("chunk_id") or f"{doc_id}_{raw_cidx}"
        content = hit.get("content") or ""
        score: Optional[float] = None
        for key in ("final_score", "rerank_score", "vector_sim", "bm25_score", "score"):
            if hit.get(key) is not None:
                score = float(hit[key])
                break
        if score is None:
            score = score_query_against_text(query, content)
        formatted.append({
            "chunk_id": str(cid),
            "chunk_index": raw_cidx,
            "page": md.get("page_start") or md.get("page") or hit.get("page"),
            "score": round(float(score), 4),
            "content": content,
        })
    return formatted


async def _tool_search_bid_doc(ctx: ToolContext, args: Dict[str, Any]) -> Dict[str, Any]:
    query = str(args.get("query") or "").strip()
    if not query:
        return {"hits": [], "chunk_ids": [], "error": "query 不能为空"}
    try:
        k = max(1, min(5, int(args.get("k", 3))))
    except (ValueError, TypeError):
        k = 3

    formatted: List[Dict[str, Any]] = []
    if ctx.bid_doc_id is not None and ctx.rag_service is not None:
        raw_hits = await asyncio.to_thread(
            ctx.rag_service.retrieve,
            query,
            tender_id=ctx.tender_id,
            doc_id=ctx.bid_doc_id,
            k=k,
        )
        formatted = _format_rag_hits(raw_hits, ctx.bid_doc_id, query)
    elif ctx.paragraphs:
        scored = []
        for p in ctx.paragraphs:
            sc = score_query_against_text(query, p["content"])
            if sc > 0:
                scored.append({
                    "chunk_id": p["chunk_id"],
                    "chunk_index": p["chunk_index"],
                    "page": p["page"],
                    "score": round(sc, 4),
                    "content": p["content"],
                })
        scored.sort(key=lambda x: x["score"], reverse=True)
        formatted = scored[:k]

    chunk_ids = ctx.register_hits(formatted)
    compact_hits = [
        {
            "chunk_id": h["chunk_id"],
            "page": h["page"],
            "score": h["score"],
            "content": h["content"][:500],
        }
        for h in formatted
    ]
    return {
        "hits": compact_hits,
        "chunk_ids": chunk_ids,
        "summary": f"检索到 {len(compact_hits)} 条候选片段",
    }


async def _tool_read_neighbors(ctx: ToolContext, args: Dict[str, Any]) -> Dict[str, Any]:
    chunk_id = str(args.get("chunk_id") or "").strip()
    if not chunk_id:
        return {"neighbors": [], "chunk_ids": [], "error": "chunk_id 不能为空"}
    try:
        window = max(1, min(2, int(args.get("window", 1))))
    except (ValueError, TypeError):
        window = 1

    neighbors: List[Dict[str, Any]] = []
    if ctx.bid_doc_id is not None and ctx.rag_service is not None and hasattr(ctx.rag_service, "get_neighbors"):
        raw = await asyncio.to_thread(
            ctx.rag_service.get_neighbors,
            ctx.tender_id,
            ctx.bid_doc_id,
            chunk_id,
            window=window,
        )
        for item in raw or []:
            md = item.get("metadata") or {}
            cid = item.get("chunk_id") or md.get("chunk_id") or f"{ctx.bid_doc_id}_{item.get('chunk_index', 0)}"
            neighbors.append({
                "chunk_id": str(cid),
                "chunk_index": item.get("chunk_index"),
                "page": item.get("page") or md.get("page_start") or md.get("page"),
                "content": (item.get("content") or "")[:500],
            })
    elif ctx.paragraphs:
        target_idx = None
        m = re.match(r"^text_p(\d+)$", chunk_id)
        if m:
            target_idx = int(m.group(1))
        else:
            for p in ctx.paragraphs:
                if p["chunk_id"] == chunk_id:
                    target_idx = p["chunk_index"]
                    break
        if target_idx is not None:
            lo = max(0, target_idx - window)
            hi = min(len(ctx.paragraphs) - 1, target_idx + window)
            for p in ctx.paragraphs[lo : hi + 1]:
                neighbors.append({
                    "chunk_id": p["chunk_id"],
                    "chunk_index": p["chunk_index"],
                    "page": p["page"],
                    "content": p["content"][:500],
                })

    chunk_ids = ctx.register_hits(neighbors)
    return {
        "neighbors": neighbors,
        "chunk_ids": chunk_ids,
        "summary": f"扩展读取 {len(neighbors)} 个邻块",
    }


async def _tool_compare_quantity(ctx: ToolContext, args: Dict[str, Any]) -> Dict[str, Any]:
    from app.services.compliance_agent import evaluate_clause_by_rules

    tender_text = str(args.get("tender_text") or "")
    bid_text = str(args.get("bid_text") or "")
    category = "商务条款" if any(k in tender_text for k in ("交货期", "工期", "质保期", "保修期", "响应时间")) else "技术参数"
    status, bid_resp, dev_desc, conf = evaluate_clause_by_rules(
        category=category,
        tender_desc=tender_text,
        bid_text=bid_text,
    )
    return {
        "status": status,
        "bid_response": bid_resp,
        "deviation_desc": dev_desc,
        "confidence": conf,
        "chunk_ids": [],
        "summary": f"确定性数值比对结论: {status} ({conf})",
    }


def _apply_citation_grounding_guard(ctx: ToolContext, args: Dict[str, Any]) -> Dict[str, Any]:
    """执行 Citation Grounding Guard，拦截无依据或伪造 chunk_id 的放行/偏离结论。"""
    raw_status = str(args.get("status") or "").strip().upper()
    status = raw_status if raw_status in _ALL_VALID_STATUSES else "NEEDS_REVIEW"

    raw_conf = str(args.get("confidence") or "").strip().upper()
    confidence = raw_conf if raw_conf in _VALID_CONFIDENCES else "LOW"
    if raw_status not in _ALL_VALID_STATUSES:
        confidence = "LOW"

    raw_ids = args.get("evidence_chunk_ids") or []
    if isinstance(raw_ids, str):
        raw_ids = [raw_ids]
    evidence_ids = [str(cid).strip() for cid in raw_ids if str(cid).strip()]

    bid_response = str(args.get("bid_response") or "").strip() or "未提取有效响应摘要"
    reason = str(args.get("reason") or "").strip() or "Agent 完成条款核验"
    evidence_ungrounded = False

    if status in _GROUNDABLE_STATUSES:
        ungrounded_ids = [cid for cid in evidence_ids if cid not in ctx.seen_chunk_ids]
        if not evidence_ids or ungrounded_ids:
            evidence_ungrounded = True
            status = "NEEDS_REVIEW"
            confidence = "LOW"
            reason = f"[证据白名单拦截：证据为空或存在未检索 ID {ungrounded_ids}] {reason}"
            evidence_ids = [cid for cid in evidence_ids if cid in ctx.seen_chunk_ids]
    else:
        # 对 MISSING / NEEDS_REVIEW 也剥离未见过 ID，防止幻觉引用透传
        ungrounded_ids = [cid for cid in evidence_ids if cid not in ctx.seen_chunk_ids]
        if ungrounded_ids:
            evidence_ungrounded = True
            evidence_ids = [cid for cid in evidence_ids if cid in ctx.seen_chunk_ids]

    decision = {
        "status": status,
        "evidence_chunk_ids": evidence_ids,
        "bid_response": bid_response,
        "deviation_desc": reason,
        "confidence": confidence,
        "evidence_ungrounded": evidence_ungrounded,
        "chunk_ids": evidence_ids,
        "summary": f"finalize={status} ({confidence}), grounded={not evidence_ungrounded}",
    }
    ctx.final_decision = decision
    return decision


async def execute_tool_call(
    ctx: ToolContext,
    step: int,
    tool_name: str,
    raw_args: Any,
) -> Dict[str, Any]:
    """调度执行单个原子工具，强制剥离越权参数并记录审计轨迹与 Prometheus 指标。"""
    t0 = time.perf_counter()
    if isinstance(raw_args, str):
        try:
            args = json.loads(raw_args) if raw_args.strip() else {}
        except Exception:
            args = {}
    elif isinstance(raw_args, dict):
        args = dict(raw_args)
    else:
        args = {}

    # 强制防御：剥离任何 LLM 试图注入的租户/文档标识
    sanitized_args = {k: v for k, v in args.items() if k not in ("tender_id", "bid_doc_id", "doc_id")}

    ctx.tool_calls_count += 1
    COMPLIANCE_AGENT_TOOL_CALLS_TOTAL.labels(tool=tool_name).inc()

    if tool_name == "search_bid_doc":
        result = await _tool_search_bid_doc(ctx, sanitized_args)
    elif tool_name == "read_neighbors":
        result = await _tool_read_neighbors(ctx, sanitized_args)
    elif tool_name == "compare_quantity":
        result = await _tool_compare_quantity(ctx, sanitized_args)
    elif tool_name == "finalize":
        result = _apply_citation_grounding_guard(ctx, sanitized_args)
    else:
        result = {
            "error": f"未知工具: {tool_name}",
            "chunk_ids": [],
            "summary": f"忽略未知工具调用 {tool_name}",
        }

    latency_ms = int((time.perf_counter() - t0) * 1000)
    ctx.trace.append({
        "step": step,
        "tool": tool_name,
        "args": sanitized_args,
        "summary": result.get("summary") or tool_name,
        "chunk_ids": list(result.get("chunk_ids") or []),
        "latency_ms": latency_ms,
    })
    return result
