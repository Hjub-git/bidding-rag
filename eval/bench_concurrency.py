# -*- coding: utf-8 -*-
"""P2 轻量并发压测脚本：并发发起文档上传（/api/ingest/upload）与流式 SSE 问答（/api/chat）。

支持两种模式：
1. ``dryrun``：基于本地 ASGI (httpx.ASGITransport) + 异步 Mock 引擎，零外部依赖验证并发调度、TTFT/E2E 百分位统计与 JSON 报告输出；
2. ``live``  ：直连运行中的 RAG FastAPI 服务（如 http://127.0.0.1:8000），真实压测并发文档入库与 SSE 首字延迟（TTFT）。

用法：
    python eval/bench_concurrency.py --mode dryrun
    python eval/bench_concurrency.py --mode live --base-url http://127.0.0.1:8000 --concurrency 3
"""

import argparse
import asyncio
import json
import math
import os
import sys
import time
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

import httpx
from dotenv import load_dotenv

EVAL_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(EVAL_DIR)
RAG_DIR = os.path.join(REPO_ROOT, "rag-service")

if RAG_DIR not in sys.path:
    sys.path.insert(0, RAG_DIR)

load_dotenv(os.path.join(REPO_ROOT, ".env"), override=False)
load_dotenv(os.path.join(RAG_DIR, ".env"), override=False)

DEFAULT_OUT = os.path.join(EVAL_DIR, "runs", "bench_concurrency_report.json")


def compute_percentile(values: List[float], pct: float) -> float:
    """线性插值百分位计算（pct 范围 0~100），空列表返回 0.0。"""
    if not values:
        return 0.0
    ordered = sorted(float(v) for v in values)
    if len(ordered) == 1:
        return round(ordered[0], 2)
    rank = (max(0.0, min(100.0, pct)) / 100.0) * (len(ordered) - 1)
    lo = int(math.floor(rank))
    hi = int(math.ceil(rank))
    if lo == hi:
        return round(ordered[lo], 2)
    frac = rank - lo
    return round(ordered[lo] + (ordered[hi] - ordered[lo]) * frac, 2)


def summarize_results(
    mode: str,
    base_url: str,
    concurrency: int,
    worker_results: List[Dict[str, Any]],
    wall_time_ms: float,
) -> Dict[str, Any]:
    """汇总并发压测指标：TTFT P50/P95、端到端耗时 P95、错误率。"""
    upload_latencies: List[float] = []
    chat_ttfts: List[float] = []
    chat_latencies: List[float] = []
    e2e_latencies: List[float] = []

    total_requests = 0
    failed_requests = 0

    for r in worker_results:
        total_requests += 2  # 每个并发工作单元含 1 次 upload + 1 次 SSE chat
        if r.get("upload_ok"):
            upload_latencies.append(float(r["upload_ms"]))
        else:
            failed_requests += 1

        if r.get("chat_ok"):
            chat_latencies.append(float(r["chat_ms"]))
            if r.get("ttft_ms") is not None:
                chat_ttfts.append(float(r["ttft_ms"]))
        else:
            failed_requests += 1

        if r.get("upload_ok") and r.get("chat_ok"):
            e2e_latencies.append(float(r["e2e_ms"]))

    error_rate = round((failed_requests / total_requests) * 100.0, 2) if total_requests else 0.0
    return {
        "mode": mode,
        "base_url": base_url,
        "concurrency": concurrency,
        "total_workers": len(worker_results),
        "total_requests": total_requests,
        "failed_requests": failed_requests,
        "error_rate_pct": error_rate,
        "wall_time_ms": round(wall_time_ms, 2),
        "ttft_p50_ms": compute_percentile(chat_ttfts, 50),
        "ttft_p95_ms": compute_percentile(chat_ttfts, 95),
        "upload_p95_ms": compute_percentile(upload_latencies, 95),
        "chat_p95_ms": compute_percentile(chat_latencies, 95),
        "e2e_p95_ms": compute_percentile(e2e_latencies, 95),
        "workers": worker_results,
    }


def _build_dryrun_app():
    """构建带内存轻量 Mock 的 FastAPI ASGI 实例，用于离线验证压测全链路与统计逻辑。"""
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")
    os.environ.setdefault("VECTOR_STORE", "chroma")
    os.environ.setdefault("DEEPSEEK_API_KEY", "sk-dryrun-bench-dummy")
    os.environ.setdefault("RAG_INTERNAL_TOKEN", "bench-dryrun-internal-token-2026")

    import app.main as main_mod
    from app.core.config import Config

    Config.PRELOAD_ON_STARTUP = False
    if not Config.INTERNAL_TOKEN or len(Config.INTERNAL_TOKEN) < 16:
        Config.INTERNAL_TOKEN = "bench-dryrun-internal-token-2026"

    class MockRAGService:
        store_backend = "chroma"
        reranker = None

        def process_document(self, file_obj, doc_id: int, tender_id: int, replace_existing: bool = True):
            time.sleep(0.015)
            content_len = len(file_obj.getvalue())
            return {"chunks": max(1, content_len // 50), "page_count": 1}

        def retrieve(self, query: str, tender_id: int = None, k: int = 10, **kwargs):
            return [
                {
                    "content": "第三章 投标人须知：投标保证金为人民币 10 万元，交货期为 45 日历天。",
                    "source": "dryrun_tender.txt",
                    "final_score": 0.91,
                    "metadata": {"doc_id": 1, "page_start": 3, "section_no": "第三章"},
                }
            ]

        def close(self):
            return None

    class MockQAService:
        def __init__(self, rag_service):
            self.rag_service = rag_service
            self.langfuse = None

        async def execute_stream_async(self, query: str, chat_history=None, tender_id=None):
            yield {"type": "status", "text": "正在检索招标文件..."}
            await asyncio.sleep(0.025)
            yield {
                "type": "sources",
                "items": [{"sid": "S1", "source": "dryrun_tender.txt", "page": 3, "content": "投标保证金为人民币 10 万元"}],
            }
            for tok in ["根据招标文件[S1]，", "本项目投标保证金为", "人民币 10 万元，", "交货期为 45 日历天。"]:
                await asyncio.sleep(0.012)
                yield {"type": "token", "text": tok}
            yield {
                "type": "done",
                "finish_reason": "stop",
                "stats": {"hit_count": 1, "refused": False, "answer_len": 30},
            }

    mock_rag = MockRAGService()
    main_mod._rag_service = mock_rag
    main_mod._qa_service = MockQAService(mock_rag)
    main_mod._ready = True
    return main_mod.app, Config.INTERNAL_TOKEN


async def _run_single_worker(
    client: httpx.AsyncClient,
    worker_idx: int,
    tender_id: int,
    token: str,
) -> Dict[str, Any]:
    """单个并发工作单元：先上传样本文档，再发起流式 SSE 问答并记录 TTFT 与 E2E。"""
    headers = {"X-Internal-Token": token}
    doc_id = 9000 + worker_idx
    sample_text = (
        f"第{worker_idx + 1}标段招标文件补充说明：\n"
        "★投标保证金金额为人民币 10 万元整；交货期为合同签订后 45 日历天内完成安装验收。\n"
        "★设备质保期不少于 36 个月，核心高压发生器额定输出功率不小于 100kW。\n"
    ).encode("utf-8")

    t_e2e_start = time.perf_counter()
    upload_ok = False
    upload_ms = 0.0
    upload_error: Optional[str] = None

    t_up0 = time.perf_counter()
    try:
        up_resp = await client.post(
            "/api/ingest/upload",
            headers=headers,
            data={"doc_id": str(doc_id), "tender_id": str(tender_id)},
            files={"file": (f"bench_doc_{worker_idx}.txt", sample_text, "text/plain")},
        )
        upload_ms = (time.perf_counter() - t_up0) * 1000.0
        if up_resp.status_code == 200:
            upload_ok = True
        else:
            upload_error = f"HTTP {up_resp.status_code}: {up_resp.text[:160]}"
    except Exception as exc:
        upload_ms = (time.perf_counter() - t_up0) * 1000.0
        upload_error = f"{type(exc).__name__}: {exc}"

    chat_ok = False
    chat_ms = 0.0
    ttft_ms: Optional[float] = None
    chat_error: Optional[str] = None
    token_events = 0

    t_chat0 = time.perf_counter()
    try:
        async with client.stream(
            "POST",
            "/api/chat",
            headers=headers,
            json={
                "query": "本项目投标保证金和交货期要求分别是什么？",
                "tender_id": tender_id,
                "chat_history": [],
            },
        ) as resp:
            if resp.status_code != 200:
                body = await resp.aread()
                chat_error = f"HTTP {resp.status_code}: {body.decode('utf-8', errors='replace')[:160]}"
            else:
                saw_done = False
                async for line in resp.aiter_lines():
                    line = line.strip()
                    if not line.startswith("data:"):
                        continue
                    raw = line[5:].strip()
                    if not raw:
                        continue
                    try:
                        ev = json.loads(raw)
                    except json.JSONDecodeError:
                        continue
                    ev_type = ev.get("type")
                    if ev_type == "token":
                        token_events += 1
                        if ttft_ms is None:
                            ttft_ms = (time.perf_counter() - t_chat0) * 1000.0
                    elif ev_type == "error":
                        chat_error = ev.get("message") or "SSE error event"
                    elif ev_type == "done":
                        saw_done = True
                        if ttft_ms is None:
                            ttft_ms = (time.perf_counter() - t_chat0) * 1000.0
                if chat_error is None and saw_done:
                    chat_ok = True
                elif chat_error is None:
                    chat_error = "SSE stream ended without done event"
    except Exception as exc:
        chat_error = f"{type(exc).__name__}: {exc}"
    finally:
        chat_ms = (time.perf_counter() - t_chat0) * 1000.0

    e2e_ms = (time.perf_counter() - t_e2e_start) * 1000.0
    return {
        "worker": worker_idx,
        "doc_id": doc_id,
        "upload_ok": upload_ok,
        "upload_ms": round(upload_ms, 2),
        "upload_error": upload_error,
        "chat_ok": chat_ok,
        "chat_ms": round(chat_ms, 2),
        "ttft_ms": round(ttft_ms, 2) if ttft_ms is not None else None,
        "token_events": token_events,
        "chat_error": chat_error,
        "e2e_ms": round(e2e_ms, 2),
    }


async def run_concurrency_bench(
    mode: str = "dryrun",
    base_url: str = "http://127.0.0.1:8000",
    concurrency: int = 3,
    tender_id: int = 1,
    token: Optional[str] = None,
    out_path: str = DEFAULT_OUT,
) -> Dict[str, Any]:
    """执行并发压测并写入 JSON 报告。"""
    concurrency = max(1, int(concurrency))

    if mode == "dryrun":
        asgi_app, dryrun_token = _build_dryrun_app()
        effective_token = token or dryrun_token
        effective_base = "http://asgi-dryrun"
        transport = httpx.ASGITransport(app=asgi_app)
        async with httpx.AsyncClient(transport=transport, base_url=effective_base, timeout=30.0) as client:
            t_wall0 = time.perf_counter()
            worker_results = await asyncio.gather(
                *[_run_single_worker(client, idx, tender_id, effective_token) for idx in range(concurrency)]
            )
            wall_time_ms = (time.perf_counter() - t_wall0) * 1000.0
    else:
        effective_token = (token or os.getenv("RAG_INTERNAL_TOKEN") or "").strip()
        if not effective_token:
            raise RuntimeError("live 模式需要提供 --token 或环境变量 RAG_INTERNAL_TOKEN")
        effective_base = base_url.rstrip("/")
        async with httpx.AsyncClient(base_url=effective_base, timeout=60.0) as client:
            t_wall0 = time.perf_counter()
            worker_results = await asyncio.gather(
                *[_run_single_worker(client, idx, tender_id, effective_token) for idx in range(concurrency)]
            )
            wall_time_ms = (time.perf_counter() - t_wall0) * 1000.0

    report = summarize_results(
        mode=mode,
        base_url=effective_base,
        concurrency=concurrency,
        worker_results=list(worker_results),
        wall_time_ms=wall_time_ms,
    )

    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="RAG Concurrency Benchmark (Upload + SSE Chat)")
    parser.add_argument("--mode", choices=["dryrun", "live"], default="dryrun")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--concurrency", type=int, default=3)
    parser.add_argument("--tender-id", type=int, default=1)
    parser.add_argument("--token", default=None)
    parser.add_argument("--out", "--output", dest="out", default=DEFAULT_OUT)
    args = parser.parse_args()

    report = asyncio.run(
        run_concurrency_bench(
            mode=args.mode,
            base_url=args.base_url,
            concurrency=args.concurrency,
            tender_id=args.tender_id,
            token=args.token,
            out_path=args.out,
        )
    )

    print(f"=== Concurrency Benchmark ({report['mode']}, concurrency={report['concurrency']}) ===")
    print(
        f"Requests: {report['total_requests']} | Failed: {report['failed_requests']} "
        f"| ErrorRate: {report['error_rate_pct']:.2f}% | WallTime: {report['wall_time_ms']:.2f} ms"
    )
    print(
        f"TTFT P50: {report['ttft_p50_ms']:.2f} ms | TTFT P95: {report['ttft_p95_ms']:.2f} ms | "
        f"Upload P95: {report['upload_p95_ms']:.2f} ms | E2E P95: {report['e2e_p95_ms']:.2f} ms"
    )
    print(f"Report saved to: {args.out}")
    return 0 if report["failed_requests"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
