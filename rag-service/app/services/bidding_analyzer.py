"""招投标垂直智能分析服务：标书结构化体检（废标红线/评分表/资质）与投标合规/清标核查。"""
import asyncio
import json
import logging
import time
from typing import Dict, List

from langchain_deepseek import ChatDeepSeek

from app.core.llm_utils import create_deepseek_llm, extract_first_json_object
from app.services.qa_service import _PROMPTS

logger = logging.getLogger("rag_qa")

# 针对标书结构化体检的 4 个定向检索维度（精准覆盖招投标核心风险面）
_ANALYSIS_PROBES = [
    ("核心指标", "项目预算 最高限价 投标保证金 交货期 工期 质保期 投标截止时间 开标时间 付款方式"),
    ("废标红线", "否决投标 废标 无效投标 实质性要求 星号 ★ 必须满足 资格审查不通过 串通投标"),
    ("评标办法", "评标办法 评分标准 价格分 技术分 商务分 权重 综合评分法 最低评标价法"),
    ("资格门槛", "投标人资格要求 资质证书 营业执照 业绩要求 联合体投标 授权委托书 信用记录"),
]


def _build_llm(temperature: float = 0.0) -> ChatDeepSeek:
    return create_deepseek_llm(temperature=temperature, streaming=False)


def _dedup_chunks(chunks_lists: List[List[dict]], max_total: int = 16) -> List[dict]:
    """合并多路定向召回并按 (doc_id, chunk_index) 或文本前缀去重。"""
    seen = set()
    merged = []
    # 轮询交错取，保证 4 个维度都能均衡进上下文
    max_len = max((len(lst) for lst in chunks_lists), default=0)
    for pos in range(max_len):
        for lst in chunks_lists:
            if pos >= len(lst):
                continue
            item = lst[pos]
            md = item.get("metadata") or {}
            key = (
                f"{md.get('doc_id')}#{md.get('chunk_index')}"
                if md.get("doc_id") is not None and md.get("chunk_index") is not None
                else (item.get("content") or "").strip()[:160]
            )
            if key in seen:
                continue
            seen.add(key)
            merged.append(item)
            if len(merged) >= max_total:
                return merged
    return merged


def _format_context_and_sources(chunks: List[dict]):
    sources = []
    ctx_parts = []
    for idx, res in enumerate(chunks, 1):
        sid = f"S{idx}"
        md = res.get("metadata") or {}
        page = md.get("page_start")
        sec = md.get("section_no")
        page_label = f"第{page}页" if page else "无页码"
        sec_label = f" | {sec}" if sec else ""
        content = res.get("content") or ""
        sources.append({
            "sid": sid,
            "doc": res.get("source", ""),
            "doc_id": md.get("doc_id"),
            "page": page,
            "section": sec,
            "quote": content[:180],
        })
        ctx_parts.append(f"[{sid}]（{res.get('source', '')} {page_label}{sec_label}）\n{content}")
    return "\n\n".join(ctx_parts), sources


class BiddingAnalyzer:
    """面向招投标真实业务的结构化分析与合规预检引擎。"""

    def __init__(self, rag_service):
        self.rag_service = rag_service

    async def analyze_tender(self, tender_id: int) -> Dict:
        """抽取某招标项目的核心指标、★废标红线、评分标准与资格门槛。"""
        t0 = time.time()

        def _retrieve_all():
            buckets = []
            for _label, q in _ANALYSIS_PROBES:
                hits = self.rag_service.retrieve(q, tender_id=tender_id, k=6)
                buckets.append(hits)
            return _dedup_chunks(buckets, max_total=16)

        chunks = await asyncio.to_thread(_retrieve_all)
        if not chunks:
            return {
                "tender_id": tender_id,
                "status": "no_documents",
                "summary": "该项目暂无已入库招标文件，请先上传标书后再执行智能体检。",
                "key_metrics": {},
                "disqualification_redlines": [],
                "scoring_criteria": [],
                "qualification_requirements": [],
                "sources": [],
                "latency_ms": int((time.time() - t0) * 1000),
            }

        context, sources = _format_context_and_sources(chunks)
        prompt = _PROMPTS["TENDER_ANALYSIS"].format(context=context)
        llm = _build_llm(temperature=0.0)
        resp = await llm.ainvoke(prompt)
        raw_obj = extract_first_json_object(resp.content or "")
        if not raw_obj:
            raise ValueError("标书结构化分析模型未返回有效 JSON")
        parsed = json.loads(raw_obj)

        usage = getattr(resp, "usage_metadata", None) or {}
        parsed["tender_id"] = tender_id
        parsed["status"] = "ready"
        parsed["sources"] = sources
        parsed["latency_ms"] = int((time.time() - t0) * 1000)
        parsed["usage"] = {
            "prompt_tokens": int(usage.get("input_tokens") or 0),
            "completion_tokens": int(usage.get("output_tokens") or 0),
        }
        logger.info("标书智能体检完成 tender_id=%s chunks=%d redlines=%d latency_ms=%d",
                    tender_id, len(chunks),
                    len(parsed.get("disqualification_redlines") or []),
                    parsed["latency_ms"])
        return parsed

    async def check_compliance(self, tender_id: int, bid_content: str) -> Dict:
        """对照招标文件要求核查投标响应文本，识别负偏离与废标红线风险。"""
        t0 = time.time()
        bid_text = (bid_content or "").strip()
        if not bid_text:
            raise ValueError("投标响应内容不能为空")
        bid_excerpt = bid_text[:6000]

        def _retrieve_requirements():
            buckets = [
                self.rag_service.retrieve(
                    "否决投标 废标 实质性要求 资格要求 投标保证金 交货期 质保期",
                    tender_id=tender_id, k=8,
                ),
                self.rag_service.retrieve(bid_excerpt[:400], tender_id=tender_id, k=8),
            ]
            return _dedup_chunks(buckets, max_total=14)

        chunks = await asyncio.to_thread(_retrieve_requirements)
        if not chunks:
            return {
                "tender_id": tender_id,
                "overall_risk": "UNKNOWN",
                "summary": "该项目暂无已入库招标文件，无法执行合规比对。",
                "pass_count": 0,
                "fail_count": 0,
                "risk_count": 0,
                "missing_count": 0,
                "items": [],
                "sources": [],
                "latency_ms": int((time.time() - t0) * 1000),
            }

        context, sources = _format_context_and_sources(chunks)
        prompt = _PROMPTS["COMPLIANCE_CHECK"].format(context=context, bid_content=bid_excerpt)
        llm = _build_llm(temperature=0.0)
        resp = await llm.ainvoke(prompt)
        raw_obj = extract_first_json_object(resp.content or "")
        if not raw_obj:
            raise ValueError("合规预检模型未返回有效 JSON")
        parsed = json.loads(raw_obj)

        items = parsed.get("items") or []
        parsed["pass_count"] = sum(1 for it in items if str(it.get("status")).upper() == "PASS")
        parsed["fail_count"] = sum(1 for it in items if str(it.get("status")).upper() == "FAIL")
        parsed["risk_count"] = sum(1 for it in items if str(it.get("status")).upper() == "RISK")
        parsed["missing_count"] = sum(1 for it in items if str(it.get("status")).upper() == "MISSING")
        parsed["tender_id"] = tender_id
        parsed["sources"] = sources
        parsed["latency_ms"] = int((time.time() - t0) * 1000)

        logger.info("投标合规预检完成 tender_id=%s risk=%s fail=%d risk_cnt=%d latency_ms=%d",
                    tender_id, parsed.get("overall_risk"),
                    parsed["fail_count"], parsed["risk_count"], parsed["latency_ms"])
        return parsed
