# -*- coding: utf-8 -*-
"""seed_80 检索未命中（Miss）归因分析与 Context Recall 评测脚本。

功能：
1. 离线读取 eval/golden/seed_80.json 与 eval/baseline_seed80.json：
   - 统计 Top-5 未命中的 19 道题（及 Top-10 未命中的 12 道题）；
   - 按四维根因归因：口语表达鸿沟（colloquial）、切片边界截断（chunk_boundary）、表格结构/跨单元（table）、邻块上下文缺失（neighbor）；
   - 计算并输出 Context Recall@5、Context Recall@10 与 Mean LCS Context Recall (ECR@10)；
   - 输出 JSON 报告至 eval/runs/miss_analysis_report.json。
2. 可选 `--live` 模式：
   - 当本地 eval/vector_base 存在且嵌入模型缓存可用时，对 RAG_NEIGHBOR_WINDOW=0 vs 1 做单变量 A/B 对照。

用法：
    python eval/analyze_misses.py
    python eval/analyze_misses.py --live
"""

import argparse
import json
import os
import statistics
import sys
import time
from typing import Any, Dict, List

EVAL_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(EVAL_DIR)
RAG_DIR = os.path.join(REPO_ROOT, "rag-service")

GOLDEN_PATH = os.path.join(EVAL_DIR, "golden", "seed_80.json")
BASELINE_PATH = os.path.join(EVAL_DIR, "baseline_seed80.json")
DEFAULT_OUT = os.path.join(EVAL_DIR, "runs", "miss_analysis_report.json")


def _classify_miss_reason(golden_item: Dict[str, Any], baseline_row: Dict[str, Any]) -> Dict[str, Any]:
    """对单道 Top-5 未命中题进行四维归因（主归因 + 多标签）。"""
    qid = golden_item["id"]
    question = golden_item.get("question") or ""
    ev_list = golden_item.get("evidence") or []
    quote = ev_list[0].get("quote", "") if ev_list else ""
    is_colloquial = bool(golden_item.get("colloquial"))
    ecr = float(baseline_row.get("ecr") or 0.0)
    ranks = baseline_row.get("ranks") or [None]
    best_rank = min((r for r in ranks if r is not None), default=None)

    tags: List[str] = []
    if is_colloquial:
        tags.append("colloquial")

    # 表格类信号：带冒号参数表、功率/角度/寸/时间起止区间、评分项分值
    table_signals = ("：", "≥", "≤", "W ", "mm", "寸", "2024 年", "得分", "弯曲角度")
    if any(sig in quote for sig in table_signals) or golden_item.get("category") == "数值":
        tags.append("table")

    # 切片边界截断：部分重叠明显（0.2 < ecr < 1.0）或前文主语/条款头落在邻块（如“其报价合理性的...”、“但这些品牌...”）
    boundary_prefixes = ("但", "其", "还需", "自本公告")
    if (0.2 < ecr < 1.0) or quote.startswith(boundary_prefixes):
        tags.append("chunk_boundary")

    # 邻块依赖：证据跨句/续句或处于 Top-6..10 但上下文需相邻块串联
    if quote.startswith(("但", "其", "还需")) or (0.25 <= ecr < 1.0) or (best_rank is not None and best_rank > 5):
        tags.append("neighbor")

    # 主归因优先级判定：
    # 1) 形式书面题却低 ECR（如 Q01/Q23）-> 表格/切片边界；
    # 2) 口语题且非 Top-10 但有较高截断重叠/续句 -> 切片边界/邻块；
    # 3) 口语题排在 6~10 或纯语义鸿沟 -> 口语（colloquial）或表格（table）。
    if not is_colloquial:
        primary = "table" if "table" in tags else "chunk_boundary"
    elif "chunk_boundary" in tags and ecr >= 0.28:
        primary = "chunk_boundary"
    elif "neighbor" in tags and best_rank is None and "table" not in tags and ecr >= 0.25:
        primary = "neighbor"
    elif "table" in tags and golden_item.get("category") == "数值" and best_rank is None:
        primary = "table"
    elif is_colloquial:
        primary = "colloquial"
    else:
        primary = "neighbor"

    if not tags:
        tags.append(primary)

    return {
        "id": qid,
        "category": golden_item.get("category"),
        "colloquial": is_colloquial,
        "best_rank": best_rank,
        "ecr": ecr,
        "page": ev_list[0].get("page") if ev_list else None,
        "primary_cause": primary,
        "cause_tags": sorted(set(tags)),
        "question": question,
        "evidence_quote": quote,
    }


def analyze_offline(golden_path: str = GOLDEN_PATH, baseline_path: str = BASELINE_PATH) -> Dict[str, Any]:
    with open(golden_path, "r", encoding="utf-8") as f:
        golden_data = json.load(f)
    with open(baseline_path, "r", encoding="utf-8") as f:
        baseline_data = json.load(f)

    golden_map = {it["id"]: it for it in golden_data["items"]}
    answer_rows = [r for r in baseline_data["per_item"] if r.get("kind") == "answer"]
    n_answer = len(answer_rows)

    hit5_cnt = sum(1 for r in answer_rows if r.get("hit5"))
    hit10_cnt = sum(1 for r in answer_rows if r.get("hit10"))
    mean_ecr = statistics.mean(float(r.get("ecr") or 0.0) for r in answer_rows) if answer_rows else 0.0

    misses_at_5 = [r for r in answer_rows if not r.get("hit5")]
    misses_at_10 = [r for r in answer_rows if not r.get("hit10")]

    attributed = [_classify_miss_reason(golden_map[r["id"]], r) for r in misses_at_5]

    primary_counts = {
        "colloquial": 0,
        "table": 0,
        "chunk_boundary": 0,
        "neighbor": 0,
    }
    tag_counts = {
        "colloquial": 0,
        "table": 0,
        "chunk_boundary": 0,
        "neighbor": 0,
    }
    for a in attributed:
        primary_counts[a["primary_cause"]] = primary_counts.get(a["primary_cause"], 0) + 1
        for tg in a["cause_tags"]:
            tag_counts[tg] = tag_counts.get(tg, 0) + 1

    return {
        "dataset": golden_data.get("dataset"),
        "baseline_version": baseline_data.get("golden_version"),
        "n_answerable": n_answer,
        "context_recall_at_5": round((hit5_cnt / n_answer) * 100, 1) if n_answer else 0.0,
        "context_recall_at_10": round((hit10_cnt / n_answer) * 100, 1) if n_answer else 0.0,
        "mean_context_ecr_at_10": round(mean_ecr, 4),
        "miss_at_5_count": len(misses_at_5),
        "miss_at_10_count": len(misses_at_10),
        "primary_attribution_counts": primary_counts,
        "multi_tag_counts": tag_counts,
        "misses": attributed,
    }


def run_live_neighbor_ab(golden_path: str = GOLDEN_PATH) -> Dict[str, Any]:
    """当本地 eval/vector_base 与离线模型缓存就绪时，对比 RAG_NEIGHBOR_WINDOW=0 vs 1。"""
    vector_db = os.path.join(EVAL_DIR, "vector_base")
    if not os.path.exists(os.path.join(vector_db, "chroma.sqlite3")):
        return {"skipped": True, "reason": "eval/vector_base/chroma.sqlite3 不存在"}

    os.environ["DEEPSEEK_API_KEY"] = os.environ.get("DEEPSEEK_API_KEY") or "sk-x"
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY", "all_proxy"):
        os.environ.pop(k, None)

    if RAG_DIR not in sys.path:
        sys.path.insert(0, RAG_DIR)
    if EVAL_DIR not in sys.path:
        sys.path.insert(0, EVAL_DIR)

    from app.core.config import Config
    from app.services.rag_service import RAGService
    from _common import TEST_TENDER_ID
    from matcher import lcs_ratio, phrase_in

    Config.VECTOR_DB_PATH = vector_db
    try:
        rs = RAGService()
    except Exception as exc:
        return {"skipped": True, "reason": f"RAGService 初始化失败（离线缓存未就绪）: {exc}"}

    if not rs.bm25_text.get(TEST_TENDER_ID):
        rs.close()
        return {"skipped": True, "reason": f"eval/vector_base 中无 tender_id={TEST_TENDER_ID} 的已入库切片"}

    try:
        with open(golden_path, "r", encoding="utf-8") as f:
            golden_items = [it for it in json.load(f)["items"] if not it.get("must_refuse")]

        ab_out: Dict[str, Any] = {}
        for window in (0, 1):
            rs._clear_cache()
            hit5_cnt = 0
            hit10_cnt = 0
            ecrs: List[float] = []
            lats: List[float] = []

            for it in golden_items:
                t0 = time.perf_counter()
                hits = rs.retrieve(it["question"], tender_id=TEST_TENDER_ID, k=10)
                if window > 0:
                    texts = [rs.expand_context(h, window=window) for h in hits]
                else:
                    texts = [h["content"] for h in hits]
                lats.append((time.perf_counter() - t0) * 1000)

                evs = it.get("evidence") or []
                ranks = [
                    next((i for i, txt in enumerate(texts, 1) if phrase_in(e["quote"], txt)), None)
                    for e in evs
                ]
                ecr = statistics.mean(
                    max((lcs_ratio(e["quote"], txt) for txt in texts), default=0.0)
                    for e in evs
                ) if evs else 0.0
                ecrs.append(ecr)
                if any(r and r <= 5 for r in ranks):
                    hit5_cnt += 1
                if any(r and r <= 10 for r in ranks):
                    hit10_cnt += 1

            n = len(golden_items)
            lats_sorted = sorted(lats)
            ab_out[f"neighbor_window_{window}"] = {
                "context_recall_at_5": round((hit5_cnt / n) * 100, 1),
                "context_recall_at_10": round((hit10_cnt / n) * 100, 1),
                "mean_context_ecr_at_10": round(statistics.mean(ecrs), 4),
                "p95_latency_ms": round(lats_sorted[min(n - 1, int(0.95 * n))], 1),
            }
        return {"skipped": False, "results": ab_out}
    finally:
        rs.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Analyze seed_80 retrieval misses & Context Recall")
    parser.add_argument("--golden", default=GOLDEN_PATH)
    parser.add_argument("--baseline", default=BASELINE_PATH)
    parser.add_argument("--out", default=DEFAULT_OUT)
    parser.add_argument("--live", action="store_true", help="Run RAG_NEIGHBOR_WINDOW=0 vs 1 live A/B on eval/vector_base")
    args = parser.parse_args()

    report = analyze_offline(golden_path=args.golden, baseline_path=args.baseline)
    if args.live:
        report["live_neighbor_ab"] = run_live_neighbor_ab(golden_path=args.golden)

    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)

    print("=== seed_80 Miss Attribution & Context Recall ===")
    print(
        f"Answerable={report['n_answerable']} | "
        f"Context Recall@5={report['context_recall_at_5']}% ({report['n_answerable'] - report['miss_at_5_count']}/{report['n_answerable']}) | "
        f"Context Recall@10={report['context_recall_at_10']}% ({report['n_answerable'] - report['miss_at_10_count']}/{report['n_answerable']}) | "
        f"Mean ECR@10={report['mean_context_ecr_at_10']}"
    )
    print(f"Miss@5 count={report['miss_at_5_count']} | Miss@10 count={report['miss_at_10_count']}")
    print("Primary Attribution:", report["primary_attribution_counts"])
    print("Multi-Tag Counts   :", report["multi_tag_counts"])
    if args.live:
        print("Live Neighbor A/B  :", json.dumps(report.get("live_neighbor_ab"), ensure_ascii=False))
    print(f"Report saved to    : {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
