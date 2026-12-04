# -*- coding: utf-8 -*-
"""慢路径 · 投标合规审查真 Agent（显式异步状态机：plan -> act -> check -> finalize）。

设计边界：
1. 仅用于首轮未高置信命中（retrieval_miss / NEEDS_REVIEW / LOW）的疑难条款；
2. 最多执行 max_steps=4 轮、max_tokens=4000 预算、timeout=25.0s 硬超时；
3. 支持注入 llm_caller 供离线单测与 A/B 基准评测确定性复用，生产默认直连 DeepSeek Function Calling。
"""

import asyncio
import json
import logging
from typing import Any, Awaitable, Callable, Dict, List, Optional

import httpx

from app.agents.tools import (
    TOOL_SCHEMAS,
    ToolContext,
    execute_tool_call,
)
from app.core.circuit_breaker import deepseek_circuit_breaker
from app.core.config import Config
from app.core.llm_utils import (
    deepseek_trust_env,
    extract_first_json_object,
    is_usable_deepseek_key,
    resolve_deepseek_endpoint,
)
from app.core.metrics import (
    COMPLIANCE_AGENT_INVOCATIONS_TOTAL,
    COMPLIANCE_AGENT_STEPS,
)

logger = logging.getLogger("rag_qa")

LLMCallerType = Callable[[List[Dict[str, Any]], List[Dict[str, Any]]], Awaitable[Dict[str, Any]]]

_SYSTEM_PROMPT = (
    "你是严谨的政府采购投标合规审查专家。首轮检索未能高置信定位或判定该条款，请你自主规划并调用工具完成核查：\n"
    "1. 【Plan/Act】先使用 search_bid_doc 用同义词、设备部件、参数别名或简写重新检索投标文件；\n"
    "2. 【Check】若命中片段位于表格或上下文被截断，调用 read_neighbors 扩展相邻块；若涉及数值/单位/工期/质保换算，必须调用 compare_quantity；\n"
    "3. 【Finalize】一旦获取足够证据或完成数值比对，应立即调用 finalize 提交结论（避免重复检索同一内容），且 evidence_chunk_ids 只能填写工具实际返回过的 chunk_id。\n"
    "严禁凭空臆测或伪造 chunk_id；确实无法确认时，status 必须选择 NEEDS_REVIEW 或 MISSING。"
)


class _CircuitBreakerOpenError(Exception):
    """DeepSeek 熔断器处于 OPEN 状态，跳过远程调用并立即触发安全降级。"""


class ComplianceReviewAgent:
    """显式异步状态机合规审查 Agent（plan -> act -> check -> finalize）。"""

    def __init__(
        self,
        rag_service: Any,
        max_steps: int = 4,
        max_tokens: int = 12000,
        timeout: float = 25.0,
        llm_caller: Optional[LLMCallerType] = None,
        respect_circuit_breaker: bool = True,
    ) -> None:
        self.rag_service = rag_service
        self.max_steps = max(1, int(max_steps))
        self.max_tokens = max(100, int(max_tokens))
        self.timeout = float(timeout)
        self.llm_caller = llm_caller
        self.respect_circuit_breaker = bool(respect_circuit_breaker)

    async def _call_deepseek_tools(
        self,
        messages: List[Dict[str, Any]],
        tools: List[Dict[str, Any]],
        client: Optional[httpx.AsyncClient] = None,
    ) -> Dict[str, Any]:
        """调用 DeepSeek Chat Completions Function Calling 接口。"""
        if self.llm_caller is not None:
            return await self.llm_caller(messages, tools)

        if not is_usable_deepseek_key():
            raise RuntimeError("DEEPSEEK_API_KEY 不可用，无法执行线上 Agent 推理")

        if self.respect_circuit_breaker and not deepseek_circuit_breaker.allow_request():
            deepseek_circuit_breaker.record_fallback()
            raise _CircuitBreakerOpenError("DeepSeek LLM 熔断开启，跳过远程 Agent 请求")

        endpoint = resolve_deepseek_endpoint()
        headers = {
            "Authorization": f"Bearer {(Config.DEEPSEEK_API_KEY or '').strip()}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": Config.DEEPSEEK_MODEL,
            "temperature": 0.0,
            "max_tokens": 800,
            "messages": messages,
            "tools": tools,
            "tool_choice": "auto",
        }
        try:
            if client is not None:
                resp = await client.post(endpoint, json=payload, headers=headers)
            else:
                async with httpx.AsyncClient(trust_env=deepseek_trust_env(), timeout=self.timeout) as local_client:
                    resp = await local_client.post(endpoint, json=payload, headers=headers)
            resp.raise_for_status()
            data = resp.json()
            if self.respect_circuit_breaker:
                deepseek_circuit_breaker.record_success()
            return data
        except _CircuitBreakerOpenError:
            raise
        except Exception:
            if self.respect_circuit_breaker:
                deepseek_circuit_breaker.record_failure()
            raise

    @staticmethod
    def _parse_assistant_message(raw_resp: Dict[str, Any]) -> tuple:
        """统一提取 assistant message、tool_calls 与消耗 token 数。"""
        usage = raw_resp.get("usage") or {}
        prompt_tokens = int(usage.get("prompt_tokens") or 0)
        completion_tokens = int(usage.get("completion_tokens") or 0)
        step_tokens = int(usage.get("total_tokens") or (prompt_tokens + completion_tokens) or 0)

        if "choices" in raw_resp and raw_resp["choices"]:
            msg = (raw_resp["choices"][0] or {}).get("message") or {}
        else:
            msg = raw_resp

        content = msg.get("content") or ""
        tool_calls = msg.get("tool_calls") or []
        assistant_msg: Dict[str, Any] = {"role": "assistant", "content": content}
        if tool_calls:
            assistant_msg["tool_calls"] = tool_calls
        return assistant_msg, content, tool_calls, step_tokens, prompt_tokens, completion_tokens

    @staticmethod
    def _build_user_prompt(
        requirement: Dict[str, Any],
        initial_hits: Optional[List[Dict[str, Any]]],
        initial_reason: str,
    ) -> str:
        req_desc = requirement.get("requirement_desc") or ""
        title = requirement.get("title") or ""
        cat = requirement.get("category") or ""
        starred = "是（★实质性废标项）" if requirement.get("is_starred") else "否"

        hit_lines: List[str] = []
        for h in (initial_hits or [])[:3]:
            cid = h.get("chunk_id") or "unknown"
            sc = h.get("score", 0.0)
            pg = h.get("page")
            snippet = (h.get("content") or "")[:240].replace("\n", " ")
            hit_lines.append(f"- [{cid}] (page={pg}, score={sc}): {snippet}")
        hits_block = "\n".join(hit_lines) if hit_lines else "（首轮未检索到有效候选片段）"

        return (
            f"【条款标题】：{title}\n"
            f"【条款分类】：{cat} | 【是否★条款】：{starred}\n"
            f"【招标文件要求】：{req_desc}\n"
            f"【触发慢路径原因】：{initial_reason or '首轮检索未高置信命中'}\n"
            f"【首轮候选片段】：\n{hits_block}\n\n"
            "请按 plan -> act -> check -> finalize 状态机调用工具完成核查。"
        )

    @staticmethod
    def _degrade_result(
        ctx: ToolContext,
        reason: str,
        tokens_used: int,
        steps_taken: int,
        outcome: str = "fallback",
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        degraded_by_circuit_breaker: bool = False,
    ) -> Dict[str, Any]:
        COMPLIANCE_AGENT_STEPS.observe(steps_taken)
        COMPLIANCE_AGENT_INVOCATIONS_TOTAL.labels(outcome=outcome).inc()
        return {
            "status": "NEEDS_REVIEW",
            "bid_response": "慢路径审查未能在预算内得出确定结论",
            "deviation_desc": reason,
            "confidence": "LOW",
            "evidence_chunk_ids": sorted(ctx.seen_chunk_ids)[:3],
            "evidence_ungrounded": False,
            "agent_trace": ctx.trace,
            "tool_calls_count": ctx.tool_calls_count,
            "tokens_used": tokens_used,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "steps_taken": steps_taken,
            "degraded_by_circuit_breaker": degraded_by_circuit_breaker,
        }

    async def _run_loop(
        self,
        ctx: ToolContext,
        messages: List[Dict[str, Any]],
        client: Optional[httpx.AsyncClient] = None,
    ) -> Dict[str, Any]:
        tokens_used = 0
        prompt_tokens_total = 0
        completion_tokens_total = 0
        steps_taken = 0

        for step in range(1, self.max_steps + 1):
            if tokens_used >= self.max_tokens:
                return self._degrade_result(
                    ctx,
                    f"Agent Token 预算耗尽（{tokens_used}/{self.max_tokens}），降级人工复核",
                    tokens_used,
                    steps_taken,
                    prompt_tokens=prompt_tokens_total,
                    completion_tokens=completion_tokens_total,
                )

            steps_taken = step
            try:
                raw_resp = await self._call_deepseek_tools(messages, TOOL_SCHEMAS, client=client)
            except _CircuitBreakerOpenError:
                return self._degrade_result(
                    ctx,
                    "LLM 服务熔断降级，已回退规则快路径并转人工复核",
                    tokens_used,
                    steps_taken - 1,
                    prompt_tokens=prompt_tokens_total,
                    completion_tokens=completion_tokens_total,
                    degraded_by_circuit_breaker=True,
                )
            (
                assistant_msg,
                content,
                tool_calls,
                step_tokens,
                step_prompt_tokens,
                step_completion_tokens,
            ) = self._parse_assistant_message(raw_resp)
            tokens_used += step_tokens if step_tokens > 0 else 150
            prompt_tokens_total += step_prompt_tokens
            completion_tokens_total += step_completion_tokens
            messages.append(assistant_msg)

            if not tool_calls:
                # 若模型未走 tool_calls 而直接输出 JSON，尝试经 finalize 白名单校验兜底
                parsed_json = extract_first_json_object(content)
                if parsed_json:
                    try:
                        data = json.loads(parsed_json)
                        if isinstance(data, dict) and data.get("status"):
                            await execute_tool_call(ctx, step, "finalize", data)
                    except Exception:
                        pass
                if ctx.final_decision is not None:
                    break
                if step < self.max_steps:
                    messages.append({
                        "role": "user",
                        "content": "请调用工具（search_bid_doc / read_neighbors / compare_quantity / finalize）继续核查或提交最终结果。",
                    })
                    continue
                break

            for idx, tc in enumerate(tool_calls):
                fn = tc.get("function") or {}
                t_name = str(fn.get("name") or tc.get("name") or "").strip()
                t_args = fn.get("arguments") if "arguments" in fn else tc.get("arguments", {})
                t_id = tc.get("id") or f"call_{step}_{idx}"

                tool_out = await execute_tool_call(ctx, step, t_name, t_args)
                messages.append({
                    "role": "tool",
                    "tool_call_id": t_id,
                    "content": json.dumps(tool_out, ensure_ascii=False),
                })

            if ctx.final_decision is not None:
                break

        if ctx.final_decision is None:
            return self._degrade_result(
                ctx,
                f"Agent 达到最大步数限制（max_steps={self.max_steps}）仍未调用 finalize，安全降级人工复核",
                tokens_used,
                steps_taken,
                prompt_tokens=prompt_tokens_total,
                completion_tokens=completion_tokens_total,
            )

        dec = ctx.final_decision
        COMPLIANCE_AGENT_STEPS.observe(steps_taken)
        COMPLIANCE_AGENT_INVOCATIONS_TOTAL.labels(outcome=dec["status"].lower()).inc()
        return {
            "status": dec["status"],
            "bid_response": dec["bid_response"],
            "deviation_desc": dec["deviation_desc"],
            "confidence": dec["confidence"],
            "evidence_chunk_ids": dec["evidence_chunk_ids"],
            "evidence_ungrounded": dec["evidence_ungrounded"],
            "agent_trace": ctx.trace,
            "tool_calls_count": ctx.tool_calls_count,
            "tokens_used": tokens_used,
            "prompt_tokens": prompt_tokens_total,
            "completion_tokens": completion_tokens_total,
            "steps_taken": steps_taken,
            "chunk_pages": ctx.chunk_pages,
            "degraded_by_circuit_breaker": False,
        }

    async def review_clause(
        self,
        tender_id: int,
        bid_doc_id: Optional[int],
        bid_content: Optional[str],
        requirement: Dict[str, Any],
        initial_hits: Optional[List[Dict[str, Any]]] = None,
        initial_reason: str = "",
        client: Optional[httpx.AsyncClient] = None,
    ) -> Dict[str, Any]:
        """对单条疑难条款执行显式多步 Agent 审查并强制执行证据白名单校验。"""
        initial_ids = [
            str(h.get("chunk_id"))
            for h in (initial_hits or [])
            if h.get("chunk_id")
        ]
        ctx = ToolContext(
            tender_id=tender_id,
            bid_doc_id=bid_doc_id,
            bid_content=bid_content,
            rag_service=self.rag_service,
            initial_chunk_ids=initial_ids,
        )
        ctx.register_hits(initial_hits or [])

        messages = [
            {"role": "system", "content": _SYSTEM_PROMPT},
            {
                "role": "user",
                "content": self._build_user_prompt(requirement, initial_hits, initial_reason),
            },
        ]

        try:
            return await asyncio.wait_for(
                self._run_loop(ctx, messages, client=client),
                timeout=self.timeout,
            )
        except asyncio.TimeoutError:
            if self.llm_caller is None and self.respect_circuit_breaker:
                deepseek_circuit_breaker.record_failure()
            logger.warning("ComplianceReviewAgent 超时（timeout=%.1fs），降级 NEEDS_REVIEW", self.timeout)
            return self._degrade_result(
                ctx,
                f"Agent 审查超时（>{self.timeout:.1f}s），安全降级人工复核",
                tokens_used=0,
                steps_taken=len({t["step"] for t in ctx.trace}),
            )
        except Exception as exc:
            logger.warning("ComplianceReviewAgent 执行异常（%s），降级 NEEDS_REVIEW", exc)
            return self._degrade_result(
                ctx,
                f"Agent 审查异常（{type(exc).__name__}），安全降级人工复核",
                tokens_used=0,
                steps_taken=len({t["step"] for t in ctx.trace}),
            )
