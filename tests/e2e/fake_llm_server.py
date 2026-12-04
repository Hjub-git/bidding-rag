#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Zero-dependency OpenAI-compatible Fake LLM Stub Server for E2E & unit tests.

Listens on 0.0.0.0:18080 by default (configurable via FAKE_LLM_HOST / FAKE_LLM_PORT)
and implements:
- GET /health -> 200 {"status": "ok"}
- POST /v1/chat/completions (and /chat/completions alias):
  - stream=True: valid OpenAI SSE chunks containing [S1] citation + data: [DONE]
  - stream=False: deterministic JSON routing for compliance, tender analysis,
    evaluation summary, and intent/rewrite prompts.
"""

from __future__ import annotations

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import re
import signal
import sys
import time
from typing import Any, Dict, List, Optional, Tuple
import uuid


_CHUNK_ID_RE = re.compile(r"-\s*\[([^\]]+)\]\s*\(page=")


def _flatten_messages(messages: Any) -> Tuple[str, str]:
    """Return (full_prompt, user_prompt) extracted from OpenAI messages list."""
    if not isinstance(messages, list):
        return "", ""
    all_parts: List[str] = []
    user_parts: List[str] = []
    for msg in messages:
        if not isinstance(msg, dict):
            continue
        role = str(msg.get("role") or "").strip().lower()
        content = msg.get("content")
        if isinstance(content, list):
            text = "\n".join(
                str(item.get("text") or "")
                for item in content
                if isinstance(item, dict)
            )
        elif content is None:
            text = ""
        else:
            text = str(content)
        if text:
            all_parts.append(text)
            if role == "user":
                user_parts.append(text)
    return "\n".join(all_parts), "\n".join(user_parts)


def _extract_bid_section(full_prompt: str, user_prompt: str) -> str:
    """Extract the bid-response snippet so tender requirements do not trigger bid rules."""
    for marker in ("【投标文件响应片段】：", "【首轮候选片段】：", "<<<BID_RESPONSE"):
        idx = full_prompt.find(marker)
        if idx != -1:
            return full_prompt[idx + len(marker) :]
    return user_prompt or full_prompt


def _extract_user_question(full_prompt: str) -> str:
    marker = "用户问题："
    idx = full_prompt.rfind(marker)
    if idx != -1:
        tail = full_prompt[idx + len(marker) :].strip()
        first_line = tail.splitlines()[0].strip() if tail else ""
        if first_line.startswith("输出："):
            first_line = ""
        return first_line or "招标文件核心要求"
    return "招标文件核心要求"


def build_compliance_decision(full_prompt: str, user_prompt: str) -> Dict[str, str]:
    """Deterministic compliance classification based on bid response keywords."""
    bid_text = _extract_bid_section(full_prompt, user_prompt)
    if any(kw in bid_text for kw in ("弹性", "浮动", "区间", "未检索到", "含糊")):
        return {
            "status": "NEEDS_REVIEW",
            "bid_response": "投标响应存在弹性或区间浮动表述，暂无法确定是否完全满足工期/指标要求",
            "deviation_desc": "投标响应含弹性/浮动表述，存在履约不确定性，需人工复核裁决",
            "confidence": "LOW",
        }
    if any(
        kw in bid_text
        for kw in ("12个月", "低于要求", "低于招标", "负偏离", "不满足", "1500W", "1.5kW", "不达标")
    ):
        return {
            "status": "NEGATIVE_DEVIATION",
            "bid_response": "投标响应指标（如12个月质保等）低于招标文件实质性要求",
            "deviation_desc": "投标响应参数或期限低于招标文件最低要求，构成实质性负偏离",
            "confidence": "HIGH",
        }
    return {
        "status": "COMPLIANT",
        "bid_response": "投标文件已明确响应并完全满足招标文件该项条款要求",
        "deviation_desc": "投标响应与招标文件要求一致，无偏离",
        "confidence": "HIGH",
    }


def route_non_streaming_response(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Build deterministic OpenAI Chat Completions JSON response."""
    model = str(payload.get("model") or "deepseek-chat")
    messages = payload.get("messages") or []
    has_tools = bool(payload.get("tools"))
    full_prompt, user_prompt = _flatten_messages(messages)

    completion_id = f"chatcmpl-stub-{uuid.uuid4().hex[:12]}"
    created_ts = int(time.time())

    # 1. Intent & query rewrite
    if "chat|list|search" in full_prompt or (
        "意图分类" in full_prompt and "用户问题：" in full_prompt
    ):
        q = _extract_user_question(full_prompt)
        q_low = q.lower()
        if any(h in q for h in ("哪些文档", "有什么文档", "文档列表", "哪些文件")):
            intent = "list"
        elif len(q) <= 8 and any(h in q_low for h in ("你好", "您好", "hi", "hello", "谢谢")):
            intent = "chat"
        else:
            intent = "search"
        content_obj = {"intent": intent, "query": q}
        return _wrap_completion(completion_id, created_ts, model, content_obj)

    # 2. Quick compliance check (BiddingAnalyzer.check_compliance)
    if "<<<BID_RESPONSE" in full_prompt or "overall_risk" in full_prompt:
        decision = build_compliance_decision(full_prompt, user_prompt)
        status_map = {
            "COMPLIANT": "PASS",
            "NEGATIVE_DEVIATION": "FAIL",
            "NEEDS_REVIEW": "RISK",
        }
        mapped = status_map.get(decision["status"], "RISK")
        content_obj = {
            "overall_risk": "HIGH" if mapped == "FAIL" else ("MEDIUM" if mapped == "RISK" else "LOW"),
            "pass_count": 1 if mapped == "PASS" else 0,
            "fail_count": 1 if mapped == "FAIL" else 0,
            "risk_count": 1 if mapped == "RISK" else 0,
            "missing_count": 0,
            "summary": decision["deviation_desc"],
            "items": [
                {
                    "requirement": "招标文件实质性条款要求",
                    "bid_response": decision["bid_response"],
                    "status": mapped,
                    "reason": decision["deviation_desc"],
                    "suggestion": "" if mapped == "PASS" else "请评标委员会重点复核或按条款审议",
                    "source_sid": "S1",
                    "page": 1,
                }
            ],
        }
        return _wrap_completion(completion_id, created_ts, model, content_obj)

    # 3. Cross-document compliance / deviation table / slow-path review agent
    if any(
        kw in full_prompt
        for kw in (
            "跨文档合规",
            "偏离表",
            "条款",
            "投标文件响应片段",
            "首轮候选片段",
            "COMPLIANT|NEGATIVE_DEVIATION",
        )
    ):
        decision = build_compliance_decision(full_prompt, user_prompt)
        if has_tools:
            chunk_ids = _CHUNK_ID_RE.findall(full_prompt)
            finalize_args = {
                "status": decision["status"],
                "evidence_chunk_ids": chunk_ids[:2],
                "bid_response": decision["bid_response"],
                "reason": decision["deviation_desc"],
                "confidence": decision["confidence"],
            }
            return {
                "id": completion_id,
                "object": "chat.completion",
                "created": created_ts,
                "model": model,
                "choices": [
                    {
                        "index": 0,
                        "message": {
                            "role": "assistant",
                            "content": "",
                            "tool_calls": [
                                {
                                    "id": f"call_stub_{uuid.uuid4().hex[:8]}",
                                    "type": "function",
                                    "function": {
                                        "name": "finalize",
                                        "arguments": json.dumps(finalize_args, ensure_ascii=False),
                                    },
                                }
                            ],
                        },
                        "finish_reason": "tool_calls",
                    }
                ],
                "usage": {"prompt_tokens": 64, "completion_tokens": 36, "total_tokens": 100},
            }
        return _wrap_completion(completion_id, created_ts, model, decision)

    # 4. Tender analysis / 标书体检
    if (
        "标书智能体检" in full_prompt
        or "disqualification_redlines" in full_prompt
        or ("招标" in full_prompt and any(kw in full_prompt for kw in ("分析", "体检", "key_metrics")))
    ):
        content_obj = {
            "summary": "本项目已完成标书结构化智能体检，已提取预算限价、交货期、质保期及★废标红线条款。",
            "key_metrics": {
                "budget_limit": "5000000元",
                "bid_bond": "50000元",
                "delivery_period": "合同签订后60日历天",
                "warranty_period": "不少于36个月",
                "bid_deadline": None,
                "payment_terms": "验收合格后按合同约定支付",
            },
            "disqualification_redlines": [
                {
                    "title": "质保期实质性要求",
                    "detail": "★免费质保期须不少于36个月，低于36个月作废标处理",
                    "severity": "critical",
                    "source_sid": "S1",
                    "page": 1,
                }
            ],
            "scoring_criteria": [
                {
                    "dimension": "技术分",
                    "weight": "50分",
                    "rule": "根据技术规格响应及偏离情况综合评分",
                    "source_sid": "S1",
                }
            ],
            "qualification_requirements": [
                {
                    "item": "具有独立法人资格及有效营业执照",
                    "source_sid": "S1",
                }
            ],
        }
        return _wrap_completion(completion_id, created_ts, model, content_obj)

    # 5. Evaluation summary / 评标 / 汇总
    if any(kw in full_prompt for kw in ("评标", "汇总", "综合评审", "综述")):
        content_obj = {
            "summary": (
                "经评标委员会综合评审汇总，已完成各投标人资格与合规初审、技术与商务分项评分及"
                "评标基准价测算，推荐综合得分排名第一的有效投标人为第一中标候选人。"
            ),
            "overall_status": "PASS",
            "recommendation": "推荐第一中标候选人按程序公示定标",
            "highlights": [
                "合规性审查及人工复核条款均已形成可追溯审计记录",
                "有效投标人技术分、商务分及总分排序已复核无误",
            ],
        }
        return _wrap_completion(completion_id, created_ts, model, content_obj)

    # 6. Generic JSON fallback
    content_obj = {
        "status": "ok",
        "summary": "Fake LLM stub deterministic response",
    }
    return _wrap_completion(completion_id, created_ts, model, content_obj)


def _wrap_completion(
    completion_id: str,
    created_ts: int,
    model: str,
    content_obj: Dict[str, Any],
) -> Dict[str, Any]:
    return {
        "id": completion_id,
        "object": "chat.completion",
        "created": created_ts,
        "model": model,
        "choices": [
            {
                "index": 0,
                "message": {
                    "role": "assistant",
                    "content": json.dumps(content_obj, ensure_ascii=False),
                },
                "finish_reason": "stop",
            }
        ],
        "usage": {
            "prompt_tokens": 48,
            "completion_tokens": 32,
            "total_tokens": 80,
        },
    }


def build_streaming_chunks(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Build OpenAI SSE chunk objects with valid [S1] citation."""
    model = str(payload.get("model") or "deepseek-chat")
    messages = payload.get("messages") or []
    full_prompt, _user_prompt = _flatten_messages(messages)

    completion_id = f"chatcmpl-stream-{uuid.uuid4().hex[:12]}"
    created_ts = int(time.time())

    if "文档中没有相关信息" in full_prompt and "DOCUMENT_CONTEXT" not in full_prompt:
        pieces = ["您好，", "我是招投标智能问答助手，", "请随时提问项目文档内容。"]
    else:
        pieces = [
            "根据本项目招标文件检索结果，",
            "实质性条款对免费质保期（不少于36个月）、",
            "交货期及投标保证金等要求均已明确约定[S1]。",
        ]

    chunks: List[Dict[str, Any]] = []
    for idx, piece in enumerate(pieces):
        delta: Dict[str, Any] = {"content": piece}
        if idx == 0:
            delta["role"] = "assistant"
        chunks.append(
            {
                "id": completion_id,
                "object": "chat.completion.chunk",
                "created": created_ts,
                "model": model,
                "choices": [
                    {
                        "index": 0,
                        "delta": delta,
                        "finish_reason": None,
                    }
                ],
            }
        )

    chunks.append(
        {
            "id": completion_id,
            "object": "chat.completion.chunk",
            "created": created_ts,
            "model": model,
            "choices": [
                {
                    "index": 0,
                    "delta": {},
                    "finish_reason": "stop",
                }
            ],
            "usage": {
                "prompt_tokens": 42,
                "completion_tokens": 28,
                "total_tokens": 70,
            },
        }
    )
    return chunks


class FakeLLMRequestHandler(BaseHTTPRequestHandler):
    """HTTP request handler implementing /health and /v1/chat/completions."""

    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:
        # Keep stdout clean during pytest runs unless FAKE_LLM_VERBOSE=1
        if os.getenv("FAKE_LLM_VERBOSE") == "1":
            super().log_message(format, *args)

    def _send_json(self, status_code: int, body: Dict[str, Any]) -> None:
        raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(raw)
        self.close_connection = True

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path in ("/health", "/v1/health"):
            self._send_json(200, {"status": "ok"})
            return
        if path == "/v1/models":
            self._send_json(
                200,
                {
                    "object": "list",
                    "data": [{"id": "deepseek-chat", "object": "model", "owned_by": "stub"}],
                },
            )
            return
        self._send_json(404, {"error": {"message": f"Not found: {path}"}})

    def do_POST(self) -> None:
        path = self.path.split("?", 1)[0]
        if path not in ("/v1/chat/completions", "/chat/completions"):
            self._send_json(404, {"error": {"message": f"Not found: {path}"}})
            return

        content_len_hdr = self.headers.get("Content-Length")
        try:
            content_len = int(content_len_hdr) if content_len_hdr else 0
        except ValueError:
            self._send_json(400, {"error": {"message": "Invalid Content-Length"}})
            return

        raw_body = self.rfile.read(content_len) if content_len > 0 else b"{}"
        try:
            payload = json.loads(raw_body.decode("utf-8"))
        except Exception:
            self._send_json(400, {"error": {"message": "Invalid JSON body"}})
            return

        if not isinstance(payload, dict):
            self._send_json(400, {"error": {"message": "JSON body must be an object"}})
            return

        if bool(payload.get("stream")):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True

            for chunk in build_streaming_chunks(payload):
                line = f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n".encode("utf-8")
                self.wfile.write(line)
                self.wfile.flush()
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
            return

        resp_obj = route_non_streaming_response(payload)
        self._send_json(200, resp_obj)


class ReusableThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def create_server(host: Optional[str] = None, port: Optional[int] = None) -> ReusableThreadingHTTPServer:
    bind_host = host if host is not None else os.getenv("FAKE_LLM_HOST", "0.0.0.0")
    bind_port = port if port is not None else int(os.getenv("FAKE_LLM_PORT", "18080"))
    return ReusableThreadingHTTPServer((bind_host, bind_port), FakeLLMRequestHandler)


def main() -> None:
    parser = argparse.ArgumentParser(description="OpenAI-compatible Fake LLM Stub Server")
    parser.add_argument("--host", default=os.getenv("FAKE_LLM_HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(os.getenv("FAKE_LLM_PORT", "18080")))
    args = parser.parse_args()

    server = create_server(args.host, args.port)

    def _shutdown(_signum: int, _frame: Any) -> None:
        server.shutdown()
        server.server_close()
        sys.exit(0)

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)

    print(f"Fake LLM stub listening on http://{args.host}:{args.port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
