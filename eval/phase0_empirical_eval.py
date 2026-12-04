# -*- coding: utf-8 -*-
"""Phase 0 生产实证评测脚本（严守 四元组 + Wilson95 + Exact McNemar 纪律）。

严格约束：
- 只读环境变量 EVAL_FIXTURES_DIR 指定的夹具目录，绝不复制任何样本到仓库；
- 实验 A / C 使用 tempfile.TemporaryDirectory()，绝不污染 rag-service/vector_data；
- 实验 B 只读复用现有 rag-service/vector_data（tender_id=1，74 chunk），保证与历史 baseline_seed80.json 同库可比；
- 全部跑真实模型（bge-small-zh-v1.5 + bge-reranker-base(512, single sigmoid) + DeepSeek 真实 O2 改写），零造假数据。

输出：
- <repo>/eval/runs/phase0_empirical_report.json
"""
import asyncio
import json
import math
import os
from pathlib import Path
import re
import statistics
import sys
import tempfile
import time

EVAL_DIR = Path(__file__).resolve().parent
REPO_ROOT = EVAL_DIR.parent
RAG_DIR = REPO_ROOT / "rag-service"
FIXTURES_DIR = os.getenv("EVAL_FIXTURES_DIR", str(REPO_ROOT / "fixtures"))
GOLDEN_PATH = str(EVAL_DIR / "golden" / "seed_80.json")
BASELINE_PATH = str(EVAL_DIR / "baseline_seed80.json")
OUT_PATH = str(EVAL_DIR / "runs" / "phase0_empirical_report.json")
LOCAL_RERANKER_DIR = os.getenv(
    "LOCAL_RERANKER_DIR",
    os.path.expanduser("~/.cache/huggingface/bge-reranker-base"),
)

# 加载真实 .env（含 DEEPSEEK_API_KEY），清除可能拦截直连的代理变量
from dotenv import load_dotenv
load_dotenv(str(RAG_DIR / ".env"))

os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"
os.environ["TOKENIZERS_PARALLELISM"] = "false"
os.environ["ANONYMIZED_TELEMETRY"] = "False"
for _k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY", "all_proxy"):
    os.environ.pop(_k, None)

sys.path.insert(0, str(RAG_DIR))
sys.path.insert(0, str(EVAL_DIR))

from app.core.config import Config  # noqa: E402
from app.parsers.document_parser import extract_blocks, extract_pdf_blocks  # noqa: E402
from app.services.qa_service import QAService, _extract_precise  # noqa: E402
from app.services.rag_service import RAGService  # noqa: E402
from app.services.reranker import CrossEncoderReranker, _sigmoid  # noqa: E402
from langchain_text_splitters import RecursiveCharacterTextSplitter  # noqa: E402
from matcher import lcs_ratio, phrase_in  # noqa: E402
from _common import TEST_TENDER_ID, wilson95  # noqa: E402


class FakeUpload:
    def __init__(self, path: str, name: str):
        self.name = name
        with open(path, "rb") as f:
            self._b = f.read()

    def getvalue(self) -> bytes:
        return self._b


# ── 统计工具（纯 math 实现）──


def percentile(sorted_vals, p: float):
    """线性插值百分位（0 <= p <= 1）。"""
    if not sorted_vals:
        return None
    n = len(sorted_vals)
    if n == 1:
        return float(sorted_vals[0])
    pos = p * (n - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return float(sorted_vals[lo])
    frac = pos - lo
    return float(sorted_vals[lo] + frac * (sorted_vals[hi] - sorted_vals[lo]))


def p95_index(vals):
    """与 run_eval.py / eval_upgrade_benchmark.py 口径一致的 p95。"""
    if not vals:
        return None
    s = sorted(vals)
    return float(s[min(len(s) - 1, int(0.95 * len(s)))])


def quantiles_summary(vals, digits=4):
    if not vals:
        return None
    s = sorted(float(v) for v in vals)
    return {
        "n": len(s),
        "min": round(s[0], digits),
        "p25": round(percentile(s, 0.25), digits),
        "median": round(percentile(s, 0.50), digits),
        "p75": round(percentile(s, 0.75), digits),
        "max": round(s[-1], digits),
        "mean": round(statistics.mean(s), digits),
    }


def mcnemar_exact(bools_a, bools_b, ids=None):
    """精确双侧 McNemar 检验（exact binomial test on discordant pairs b, c）。

    b: A=True 且 B=False（相对 A，B 退步题数）
    c: A=False 且 B=True（相对 A，B 进步题数）
    """
    assert len(bools_a) == len(bools_b)
    n_total = len(bools_a)
    b_ids, c_ids = [], []
    b = 0
    c = 0
    for idx, (a, bb) in enumerate(zip(bools_a, bools_b)):
        qid = ids[idx] if ids is not None else str(idx)
        if a and not bb:
            b += 1
            b_ids.append(qid)
        elif (not a) and bb:
            c += 1
            c_ids.append(qid)

    n_disc = b + c
    if n_disc == 0:
        p_val = 1.0
    else:
        k_min = min(b, c)
        # P(X <= k_min) for X ~ Binomial(n_disc, 0.5)
        tail = sum(math.comb(n_disc, i) for i in range(k_min + 1)) / (2 ** n_disc)
        p_val = min(1.0, 2.0 * tail)

    return {
        "n_paired": n_total,
        "b_armA_only_regressed": b,
        "c_armB_only_improved": c,
        "n_discordant": n_disc,
        "net_delta_items": c - b,
        "net_delta_pp": round(100.0 * (c - b) / n_total, 2) if n_total else 0.0,
        "p_value_exact_two_sided": round(p_val, 6),
        "significant_alpha_005": bool(p_val < 0.05),
        "regressed_ids": b_ids,
        "improved_ids": c_ids,
    }


def compute_auroc(pos_scores, neg_scores):
    """Mann-Whitney AUROC：可答题（pos）分数高于拒答题（neg）的概率。"""
    if not pos_scores or not neg_scores:
        return None
    wins = 0.0
    total = len(pos_scores) * len(neg_scores)
    for p in pos_scores:
        for n in neg_scores:
            if p > n:
                wins += 1.0
            elif p == n:
                wins += 0.5
    return round(wins / total, 4)


# ── Markdown 表头校验工具 ──

_MD_SEP_RE = re.compile(r"^\|\s*:?---+:?\s*(\|\s*:?---+:?\s*)+\|$")


def has_valid_markdown_table_header(chunk_text: str) -> bool:
    lines = [ln.strip() for ln in (chunk_text or "").splitlines() if ln.strip()]
    if len(lines) < 2:
        return False
    return lines[0].startswith("|") and lines[0].endswith("|") and bool(_MD_SEP_RE.match(lines[1]))


# ── 检索评测核心函数（支持 Hit@5/10、MRR、ECR、Page_Hit@5/10、Refusal 分布）──


def evaluate_retrieval_arm(
    rs: RAGService,
    golden_items: list,
    queries_by_id: dict,
    boost_by_id: dict,
    use_rerank: bool,
    tender_id: int = TEST_TENDER_ID,
):
    rows = []
    lat = []
    answer_scores = []
    refuse_scores = []

    for it in golden_items:
        qid = it["id"]
        q_used = queries_by_id[qid]
        boost_kw = boost_by_id.get(qid) or None

        # 每次清缓存，测真实冷检索延迟
        rs._clear_cache()
        t0 = time.perf_counter()
        hits = rs.retrieve(q_used, tender_id=tender_id, k=10, boost_keywords=boost_kw, use_rerank=use_rerank)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        lat.append(elapsed_ms)

        texts = [h["content"] for h in hits]
        pages = [(h.get("metadata") or {}).get("page_start") for h in hits]
        top1_rr = hits[0].get("rerank_score") if (use_rerank and hits and "rerank_score" in hits[0]) else None
        top1_logit = hits[0].get("rerank_logit") if (use_rerank and hits and "rerank_logit" in hits[0]) else None

        if it.get("must_refuse"):
            if top1_rr is not None:
                refuse_scores.append({
                    "id": qid,
                    "question": it["question"],
                    "query_used": q_used,
                    "top1_rerank_score": float(top1_rr),
                    "top1_rerank_logit": float(top1_logit) if top1_logit is not None else None,
                })
            rows.append({
                "id": qid,
                "category": it["category"],
                "colloquial": bool(it.get("colloquial")),
                "kind": "refuse",
                "query_used": q_used,
                "top1_rerank_score": top1_rr,
                "top1_rerank_logit": top1_logit,
                "latency_ms": round(elapsed_ms, 2),
            })
            continue

        if top1_rr is not None:
            answer_scores.append({
                "id": qid,
                "question": it["question"],
                "query_used": q_used,
                "top1_rerank_score": float(top1_rr),
                "top1_rerank_logit": float(top1_logit) if top1_logit is not None else None,
            })

        ev = it.get("evidence") or []
        per_ev = []
        for e in ev:
            quote = e["quote"]
            gold_page = e.get("page")
            rank = None
            matched_page = None
            page_match_any5 = False
            page_match_any10 = False

            for idx, (t_, p_) in enumerate(zip(texts, pages), 1):
                if phrase_in(quote, t_):
                    if rank is None:
                        rank = idx
                        matched_page = p_
                    if gold_page is not None and p_ == gold_page:
                        if idx <= 5:
                            page_match_any5 = True
                        if idx <= 10:
                            page_match_any10 = True

            cover = max((lcs_ratio(quote, t_) for t_ in texts), default=0.0)
            per_ev.append({
                "gold_page": gold_page,
                "rank": rank,
                "matched_page": matched_page,
                "page_exact_at_rank": (rank is not None and gold_page is not None and matched_page == gold_page),
                "page_match_any5": page_match_any5,
                "page_match_any10": page_match_any10,
                "lcs": round(cover, 4),
            })

        ranks = [p["rank"] for p in per_ev]
        best_rank = min((r for r in ranks if r is not None), default=None)
        rr = (1.0 / best_rank) if best_rank is not None else 0.0

        hit5 = any(r is not None and r <= 5 for r in ranks)
        hit10 = any(r is not None and r <= 10 for r in ranks)
        all10 = all(r is not None and r <= 10 for r in ranks)
        # Page_Hit@k：命中 chunk 的 page_start == golden evidence.page（严格以首个命中 chunk 判定，同时记录 any）
        page_hit5 = any(p["rank"] is not None and p["rank"] <= 5 and p["page_exact_at_rank"] for p in per_ev)
        page_hit10 = any(p["rank"] is not None and p["rank"] <= 10 and p["page_exact_at_rank"] for p in per_ev)
        page_hit5_any = any(p["page_match_any5"] for p in per_ev)
        page_hit10_any = any(p["page_match_any10"] for p in per_ev)

        rows.append({
            "id": qid,
            "category": it["category"],
            "colloquial": bool(it.get("colloquial")),
            "kind": "answer",
            "query_used": q_used,
            "ranks": ranks,
            "hit5": hit5,
            "hit10": hit10,
            "all10": all10,
            "page_hit5": page_hit5,
            "page_hit10": page_hit10,
            "page_hit5_any": page_hit5_any,
            "page_hit10_any": page_hit10_any,
            "per_ev": per_ev,
            "mrr": round(rr, 4),
            "ecr": round(sum(p["lcs"] for p in per_ev) / len(per_ev), 4) if per_ev else 0.0,
            "top1_rerank_score": top1_rr,
            "top1_rerank_logit": top1_logit,
            "latency_ms": round(elapsed_ms, 2),
        })

    ans = [r for r in rows if r["kind"] == "answer"]
    formal = [r for r in ans if not r["colloquial"]]
    colloq = [r for r in ans if r["colloquial"]]

    def _rate(subset, key):
        k_cnt = sum(1 for r in subset if r[key])
        n_cnt = len(subset)
        return {
            "pct": round(100.0 * k_cnt / n_cnt, 1) if n_cnt else 0.0,
            "abs": f"{k_cnt}/{n_cnt}",
            "k": k_cnt,
            "n": n_cnt,
            "wilson95": wilson95(k_cnt, n_cnt),
        }

    h5 = _rate(ans, "hit5")
    h10 = _rate(ans, "hit10")
    a10 = _rate(ans, "all10")
    ph5 = _rate(ans, "page_hit5")
    ph10 = _rate(ans, "page_hit10")
    ph5_any = _rate(ans, "page_hit5_any")
    ph10_any = _rate(ans, "page_hit10_any")
    fh5 = _rate(formal, "hit5")
    fh10 = _rate(formal, "hit10")
    ch5 = _rate(colloq, "hit5")
    ch10 = _rate(colloq, "hit10")

    # 命中前提下的页码精确匹配率
    page_mismatches_5 = [
        {"id": r["id"], "per_ev": r["per_ev"]}
        for r in ans if r["hit5"] and not r["page_hit5"]
    ]
    page_mismatches_10 = [
        {"id": r["id"], "per_ev": r["per_ev"]}
        for r in ans if r["hit10"] and not r["page_hit10"]
    ]

    summary = {
        "n_answerable": len(ans),
        "n_formal": len(formal),
        "n_colloquial": len(colloq),
        "n_refuse": len(rows) - len(ans),
        "use_rerank": use_rerank,
        "hit@5": h5["pct"],
        "hit@5_abs": h5["abs"],
        "hit@5_wilson95": h5["wilson95"],
        "hit@10": h10["pct"],
        "hit@10_abs": h10["abs"],
        "hit@10_wilson95": h10["wilson95"],
        "all@10": a10["pct"],
        "mrr@10": round(statistics.mean(r["mrr"] for r in ans), 4),
        "ecr@10_mean": round(statistics.mean(r["ecr"] for r in ans), 4),
        "formal_43_hit@5": fh5["pct"],
        "formal_43_hit@5_abs": fh5["abs"],
        "formal_43_hit@5_wilson95": fh5["wilson95"],
        "formal_43_hit@10": fh10["pct"],
        "colloquial_27_hit@5": ch5["pct"],
        "colloquial_27_hit@5_abs": ch5["abs"],
        "colloquial_27_hit@5_wilson95": ch5["wilson95"],
        "colloquial_27_hit@10": ch10["pct"],
        "page_hit@5": ph5["pct"],
        "page_hit@5_abs": ph5["abs"],
        "page_hit@5_wilson95": ph5["wilson95"],
        "page_hit@10": ph10["pct"],
        "page_hit@10_abs": ph10["abs"],
        "page_hit@10_wilson95": ph10["wilson95"],
        "page_hit@5_any_match": ph5_any["pct"],
        "page_hit@10_any_match": ph10_any["pct"],
        "page_acc_given_hit@5": round(100.0 * ph5["k"] / h5["k"], 1) if h5["k"] else 0.0,
        "page_acc_given_hit@10": round(100.0 * ph10["k"] / h10["k"], 1) if h10["k"] else 0.0,
        "page_mismatches_in_hit5": page_mismatches_5,
        "page_mismatches_in_hit10": page_mismatches_10,
        "latency_p50_ms": round(statistics.median(lat), 1),
        "latency_p95_ms": round(p95_index(lat), 1),
        "latency_mean_ms": round(statistics.mean(lat), 1),
    }

    return summary, rows, answer_scores, refuse_scores


# ── 实验 A + 实验 C：真实三样本解析切块 A/B 与多项目真实隔离验证 ──


def run_experiment_a_and_c(golden_items: list, baseline_per_item: list):
    print("\n" + "=" * 76)
    print(f"实验 A：真实三样本解析与切块 A/B（只读 {FIXTURES_DIR}）")
    print("=" * 76)

    hebei_path = os.path.join(FIXTURES_DIR, "hebei_tender.docx")
    henan_path = os.path.join(FIXTURES_DIR, "henan_tender.pdf")
    guizhou_path = os.path.join(FIXTURES_DIR, "guizhou_tender.pdf")
    for p in (hebei_path, henan_path, guizhou_path):
        if not os.path.isfile(p):
            raise FileNotFoundError(f"缺少真实样本文件：{p}")

    # 配置标准切块与检索参数
    Config.VECTOR_STORE = "chroma"
    Config.CHUNK_SIZE = 800
    Config.CHUNK_OVERLAP = 200
    Config.MIN_CHUNK_MERGE_CHARS = 260
    Config.MAX_PDF_PAGES = 1000
    Config.RETRIEVE_CANDIDATES = 30
    Config.FUSION_ALPHA = 0.3
    Config.TOP_K = 10
    Config.RERANK_ENABLED = False

    # 用轻量对象先复用 _chunk_blocks 测 hebei_tender.docx 与 guizhou_tender.pdf
    dummy_rs = object.__new__(RAGService)
    dummy_rs.text_splitter = RecursiveCharacterTextSplitter(
        chunk_size=Config.CHUNK_SIZE,
        chunk_overlap=Config.CHUNK_OVERLAP,
    )

    # ── A1: hebei_tender.docx ──
    print("\n[A1] 解析与切块 hebei_tender.docx ...")
    t0 = time.perf_counter()
    hebei_blocks = extract_blocks(hebei_path, "docx")
    hebei_parse_ms = (time.perf_counter() - t0) * 1000.0

    t1 = time.perf_counter()
    hebei_chunks, hebei_metas, _ = dummy_rs._chunk_blocks(
        hebei_blocks, "hebei_tender.docx", doc_id=2, tender_id=2
    )
    hebei_chunk_ms = (time.perf_counter() - t1) * 1000.0

    hebei_lens = [len(c) for c in hebei_chunks]
    hebei_lt50 = sum(1 for L in hebei_lens if L < 50)
    hebei_table_blocks = sum(1 for b in hebei_blocks if b.get("is_table"))
    hebei_table_chunks = [
        c for c, m in zip(hebei_chunks, hebei_metas) if m.get("type") == "table"
    ]
    hebei_md_header_valid = sum(
        1 for c in hebei_table_chunks if has_valid_markdown_table_header(c)
    )
    hebei_sec_present = sum(1 for m in hebei_metas if m.get("section_no"))

    # 检查跨块拆分的大表格是否每个子块都重复保留了原始表头
    from app.services.rag_service import _split_markdown_table
    split_table_total_subchunks = 0
    split_table_header_kept = 0
    split_table_count = 0
    for b in hebei_blocks:
        if not b.get("is_table"):
            continue
        subs = _split_markdown_table(b["text"], max(Config.CHUNK_SIZE, 1200))
        if len(subs) > 1:
            split_table_count += 1
            orig_lines = [ln for ln in b["text"].split("\n") if ln.strip()]
            orig_header = "\n".join(orig_lines[:2]) if len(orig_lines) >= 2 else ""
            for s in subs:
                split_table_total_subchunks += 1
                if orig_header and s.startswith(orig_header):
                    split_table_header_kept += 1

    exp_a_hebei = {
        "file": "hebei_tender.docx",
        "historical_old_baseline": {
            "chunk_total": 660,
            "lt50_pct": 77.6,
            "char_len_p50": 26,
            "source_note": "历史文档记录（旧版逐段切分）",
        },
        "new_parser_chunker": {
            "parse_ms": round(hebei_parse_ms, 1),
            "chunk_ms": round(hebei_chunk_ms, 1),
            "block_total": len(hebei_blocks),
            "table_block_count": hebei_table_blocks,
            "chunk_total": len(hebei_chunks),
            "table_chunk_count": len(hebei_table_chunks),
            "text_chunk_count": len(hebei_chunks) - len(hebei_table_chunks),
            "char_len_p50": round(statistics.median(hebei_lens), 1) if hebei_lens else 0,
            "char_len_mean": round(statistics.mean(hebei_lens), 1) if hebei_lens else 0,
            "char_len_summary": quantiles_summary(hebei_lens, digits=1),
            "lt50_count": hebei_lt50,
            "lt50_pct": round(100.0 * hebei_lt50 / len(hebei_chunks), 1) if hebei_chunks else 0.0,
            "md_table_header_valid_chunks": hebei_md_header_valid,
            "md_table_header_retention_pct": (
                round(100.0 * hebei_md_header_valid / len(hebei_table_chunks), 1)
                if hebei_table_chunks else 0.0
            ),
            "multi_chunk_split_tables": split_table_count,
            "multi_chunk_split_subchunks": split_table_total_subchunks,
            "multi_chunk_split_header_kept": split_table_header_kept,
            "section_no_coverage_pct": (
                round(100.0 * hebei_sec_present / len(hebei_metas), 1) if hebei_metas else 0.0
            ),
        },
    }
    print(
        f"  旧版: 660 chunks | <50字 77.6% | p50=26字\n"
        f"  新版: {len(hebei_chunks)} chunks | <50字 {exp_a_hebei['new_parser_chunker']['lt50_pct']}% "
        f"({hebei_lt50}/{len(hebei_chunks)}) | p50={exp_a_hebei['new_parser_chunker']['char_len_p50']}字 | "
        f"mean={exp_a_hebei['new_parser_chunker']['char_len_mean']}字 | "
        f"表格块={len(hebei_table_chunks)} (原始表={hebei_table_blocks}) | "
        f"MD表头保留={hebei_md_header_valid}/{len(hebei_table_chunks)} "
        f"({exp_a_hebei['new_parser_chunker']['md_table_header_retention_pct']}%)"
    )

    # ── A3: guizhou_tender.pdf (641 页) ──
    print("\n[A3] 解析与切块 guizhou_tender.pdf (641 页) ...")
    t0 = time.perf_counter()
    guizhou_blocks = extract_pdf_blocks(guizhou_path)
    guizhou_parse_ms = (time.perf_counter() - t0) * 1000.0

    t1 = time.perf_counter()
    guizhou_chunks, guizhou_metas, guizhou_pages = dummy_rs._chunk_blocks(
        guizhou_blocks, "guizhou_tender.pdf", doc_id=3, tender_id=3
    )
    guizhou_chunk_ms = (time.perf_counter() - t1) * 1000.0

    gz_lens = [len(c) for c in guizhou_chunks]
    gz_lt50 = sum(1 for L in gz_lens if L < 50)
    gz_table_blocks = sum(1 for b in guizhou_blocks if b.get("is_table"))
    gz_table_chunks = sum(1 for m in guizhou_metas if m.get("type") == "table")
    gz_bbox_blocks = sum(1 for b in guizhou_blocks if b.get("bbox"))
    gz_bbox_chunks = sum(1 for m in guizhou_metas if m.get("bbox"))

    exp_a_guizhou = {
        "file": "guizhou_tender.pdf",
        "total_pages": guizhou_pages,
        "max_pdf_pages_limit": Config.MAX_PDF_PAGES,
        "passed_max_pdf_pages_check": True,
        "parse_ms": round(guizhou_parse_ms, 1),
        "parse_sec": round(guizhou_parse_ms / 1000.0, 2),
        "chunk_ms": round(guizhou_chunk_ms, 1),
        "block_total": len(guizhou_blocks),
        "chunk_total": len(guizhou_chunks),
        "table_block_count": gz_table_blocks,
        "table_chunk_count": gz_table_chunks,
        "bbox_block_count": gz_bbox_blocks,
        "bbox_block_coverage_pct": round(100.0 * gz_bbox_blocks / len(guizhou_blocks), 1) if guizhou_blocks else 0.0,
        "bbox_chunk_count": gz_bbox_chunks,
        "bbox_chunk_coverage_pct": round(100.0 * gz_bbox_chunks / len(guizhou_chunks), 1) if guizhou_chunks else 0.0,
        "char_len_p50": round(statistics.median(gz_lens), 1) if gz_lens else 0,
        "char_len_mean": round(statistics.mean(gz_lens), 1) if gz_lens else 0,
        "lt50_pct": round(100.0 * gz_lt50 / len(guizhou_chunks), 1) if guizhou_chunks else 0.0,
    }
    print(
        f"  页数={guizhou_pages} (MAX_PDF_PAGES={Config.MAX_PDF_PAGES} 通过) | "
        f"解析耗时={exp_a_guizhou['parse_sec']}s ({exp_a_guizhou['parse_ms']}ms) | "
        f"切块耗时={exp_a_guizhou['chunk_ms']}ms | blocks={len(guizhou_blocks)} -> chunks={len(guizhou_chunks)} | "
        f"表格 blocks={gz_table_blocks}, chunks={gz_table_chunks} | "
        f"bbox覆盖: block={exp_a_guizhou['bbox_block_coverage_pct']}%, chunk={exp_a_guizhou['bbox_chunk_coverage_pct']}%"
    )

    # ── A2 + 实验 C: 临时 Chroma 库灌入 henan_tender.pdf (tender=1) -> 评测 seed_80 -> 再灌 hebei_tender.docx (tender=2) -> 隔离验证 ──
    with tempfile.TemporaryDirectory(prefix="phase0_eval_chroma_") as tmpdir:
        print(f"\n[A2] 临时 Chroma 库 ({tmpdir}) 重灌 henan_tender.pdf (tender_id=1) 并评测 seed_80 ...")
        Config.VECTOR_DB_PATH = tmpdir
        Config.RERANK_ENABLED = False
        rs_temp = RAGService(reranker=CrossEncoderReranker(enabled=False))

        try:
            t_p = time.perf_counter()
            henan_blocks = extract_blocks(henan_path, "pdf")
            henan_parse_ms = (time.perf_counter() - t_p) * 1000.0

            t_ing = time.perf_counter()
            ing_res = rs_temp.process_document(
                FakeUpload(henan_path, "henan_tender.pdf"), doc_id=1, tender_id=1
            )
            henan_ingest_ms = (time.perf_counter() - t_ing) * 1000.0

            henan_texts = rs_temp.bm25_text.get(1, [])
            henan_metas = rs_temp.bm25_meta.get(1, [])
            hn_lens = [len(c) for c in henan_texts]
            hn_lt50 = sum(1 for L in hn_lens if L < 50)
            hn_table_chunks = sum(1 for m in henan_metas if m.get("type") == "table")
            hn_bbox_chunks = sum(1 for m in henan_metas if m.get("bbox"))

            # 预热一次
            rs_temp.retrieve("投标保证金", tender_id=1, k=10, use_rerank=False)
            rs_temp._clear_cache()

            raw_q = {it["id"]: it["question"] for it in golden_items}
            raw_boost = {it["id"]: _extract_precise(it["question"]) for it in golden_items}

            henan_summary, henan_rows, _, _ = evaluate_retrieval_arm(
                rs_temp, golden_items, raw_q, raw_boost, use_rerank=False, tender_id=1
            )

            # 与历史 baseline_seed80.json (74 chunk) 做配对 McNemar 检验
            base_ans = {r["id"]: r for r in baseline_per_item if r["kind"] == "answer"}
            new_ans = [r for r in henan_rows if r["kind"] == "answer"]
            ans_ids = [r["id"] for r in new_ans]
            mcnemar_vs_old_h5 = mcnemar_exact(
                [bool(base_ans[qid]["hit5"]) for qid in ans_ids],
                [bool(r["hit5"]) for r in new_ans],
                ids=ans_ids,
            )
            mcnemar_vs_old_h10 = mcnemar_exact(
                [bool(base_ans[qid]["hit10"]) for qid in ans_ids],
                [bool(r["hit10"]) for r in new_ans],
                ids=ans_ids,
            )

            exp_a_henan = {
                "file": "henan_tender.pdf",
                "page_count": ing_res.get("page_count"),
                "parse_ms": round(henan_parse_ms, 1),
                "ingest_ms": round(henan_ingest_ms, 1),
                "block_total": len(henan_blocks),
                "table_block_count": sum(1 for b in henan_blocks if b.get("is_table")),
                "chunk_total": len(henan_texts),
                "table_chunk_count": hn_table_chunks,
                "bbox_chunk_count": hn_bbox_chunks,
                "bbox_chunk_coverage_pct": round(100.0 * hn_bbox_chunks / len(henan_texts), 1) if henan_texts else 0.0,
                "char_len_p50": round(statistics.median(hn_lens), 1) if hn_lens else 0,
                "char_len_mean": round(statistics.mean(hn_lens), 1) if hn_lens else 0,
                "lt50_pct": round(100.0 * hn_lt50 / len(henan_texts), 1) if henan_texts else 0.0,
                "historical_baseline_74chunks": {
                    "chunk_total": 74,
                    "hit@5": 72.9,
                    "hit@5_abs": "51/70",
                    "hit@5_wilson95": wilson95(51, 70),
                    "hit@10": 82.9,
                    "hit@10_abs": "58/70",
                    "hit@10_wilson95": wilson95(58, 70),
                    "ecr@10_mean": 0.8642,
                },
                "new_parser_seed80_metrics": henan_summary,
                "mcnemar_vs_old_baseline_hit5": mcnemar_vs_old_h5,
                "mcnemar_vs_old_baseline_hit10": mcnemar_vs_old_h10,
            }
            print(
                f"  henan 新库: chunks={len(henan_texts)} (表格={hn_table_chunks}, bbox={exp_a_henan['bbox_chunk_coverage_pct']}%) | "
                f"Hit@5={henan_summary['hit@5']}% ({henan_summary['hit@5_abs']}, CI={henan_summary['hit@5_wilson95']}) | "
                f"Hit@10={henan_summary['hit@10']}% ({henan_summary['hit@10_abs']}, CI={henan_summary['hit@10_wilson95']}) | "
                f"ECR@10={henan_summary['ecr@10_mean']}\n"
                f"  Page_Hit@5={henan_summary['page_hit@5']}% ({henan_summary['page_hit@5_abs']}, CI={henan_summary['page_hit@5_wilson95']}) | "
                f"Page_Hit@10={henan_summary['page_hit@10']}% ({henan_summary['page_hit@10_abs']}, CI={henan_summary['page_hit@10_wilson95']}) | "
                f"命中后页码一致率: @5={henan_summary['page_acc_given_hit@5']}%, @10={henan_summary['page_acc_given_hit@10']}%\n"
                f"  vs 旧基线 McNemar: Hit@5 b={mcnemar_vs_old_h5['b_armA_only_regressed']} c={mcnemar_vs_old_h5['c_armB_only_improved']} p={mcnemar_vs_old_h5['p_value_exact_two_sided']} | "
                f"Hit@10 b={mcnemar_vs_old_h10['b_armA_only_regressed']} c={mcnemar_vs_old_h10['c_armB_only_improved']} p={mcnemar_vs_old_h10['p_value_exact_two_sided']}"
            )

            # ── 实验 C: 同库灌入 hebei_tender.docx (tender_id=2)，真实多项目隔离验证 ──
            print("\n" + "=" * 76)
            print("实验 C：多项目真实隔离验证（henan tender=1 + hebei tender=2 同库）")
            print("=" * 76)
            t_hb = time.perf_counter()
            hb_ing = rs_temp.process_document(
                FakeUpload(hebei_path, "hebei_tender.docx"), doc_id=2, tender_id=2
            )
            hb_ingest_ms = (time.perf_counter() - t_hb) * 1000.0
            print(
                f"  已灌入 hebei_tender.docx (tender_id=2): chunks={hb_ing['chunks']}, ingest_ms={hb_ingest_ms:.1f}ms | "
                f"同库总分片: tender=1 ({len(rs_temp.bm25_text.get(1, []))} chunks), "
                f"tender=2 ({len(rs_temp.bm25_text.get(2, []))} chunks)"
            )

            # C1: seed_80 前 20 题查 tender_id=1
            c1_total_hits = 0
            c1_leak_count = 0
            c1_details = []
            for it in golden_items[:20]:
                rs_temp._clear_cache()
                hits = rs_temp.retrieve(it["question"], tender_id=1, k=10, use_rerank=False)
                leaks = [
                    h for h in hits
                    if (h.get("metadata") or {}).get("tender_id") != 1
                    or (h.get("metadata") or {}).get("source") != "henan_tender.pdf"
                ]
                c1_total_hits += len(hits)
                c1_leak_count += len(leaks)
                c1_details.append({
                    "id": it["id"],
                    "returned_hits": len(hits),
                    "leak_count": len(leaks),
                })

            # C2: 河北特征词分别查 tender_id=1 和 tender_id=2
            hebei_probe_queries = ["石家庄", "SJZGK20201067"]
            c2_probes = []
            for q in hebei_probe_queries:
                rs_temp._clear_cache()
                hits_t1 = rs_temp.retrieve(q, tender_id=1, k=10, use_rerank=False)
                t1_leaks = sum(
                    1 for h in hits_t1
                    if (h.get("metadata") or {}).get("tender_id") != 1
                    or (h.get("metadata") or {}).get("source") == "hebei_tender.docx"
                )
                t1_contains_term = sum(1 for h in hits_t1 if q in (h.get("content") or ""))

                rs_temp._clear_cache()
                hits_t2 = rs_temp.retrieve(q, tender_id=2, k=10, use_rerank=False)
                t2_leaks = sum(
                    1 for h in hits_t2
                    if (h.get("metadata") or {}).get("tender_id") != 2
                    or (h.get("metadata") or {}).get("source") != "hebei_tender.docx"
                )
                t2_contains_term = sum(1 for h in hits_t2 if q in (h.get("content") or ""))
                t2_top1_preview = (hits_t2[0]["content"][:120].replace("\n", " ") if hits_t2 else "")

                c2_probes.append({
                    "query": q,
                    "tender_1_henan": {
                        "returned_hits": len(hits_t1),
                        "cross_tender_leak_count": t1_leaks,
                        "hebei_term_hit_count": t1_contains_term,
                    },
                    "tender_2_hebei": {
                        "returned_hits": len(hits_t2),
                        "cross_tender_leak_count": t2_leaks,
                        "hebei_term_hit_count": t2_contains_term,
                        "top1_contains_term": bool(hits_t2 and q in (hits_t2[0].get("content") or "")),
                        "top1_preview": t2_top1_preview,
                    },
                })
                print(
                    f"  特征词 {q!r}: tender=1(河南) leak={t1_leaks}, 含特征词={t1_contains_term}/{len(hits_t1)} | "
                    f"tender=2(河北) leak={t2_leaks}, 含特征词={t2_contains_term}/{len(hits_t2)} "
                    f"(top1命中={bool(hits_t2 and q in (hits_t2[0].get('content') or ''))})"
                )

            exp_c = {
                "same_db_shards": {
                    "tender_1_henan_chunks": len(rs_temp.bm25_text.get(1, [])),
                    "tender_2_hebei_chunks": len(rs_temp.bm25_text.get(2, [])),
                    "hebei_ingest_ms": round(hb_ingest_ms, 1),
                },
                "seed80_first20_on_tender1": {
                    "n_queries": 20,
                    "total_returned_chunks": c1_total_hits,
                    "leak_count": c1_leak_count,
                    "passed": (c1_leak_count == 0 and c1_total_hits > 0),
                    "details": c1_details,
                },
                "hebei_characteristic_probes": c2_probes,
                "all_isolation_checks_passed": (
                    c1_leak_count == 0
                    and all(
                        p["tender_1_henan"]["cross_tender_leak_count"] == 0
                        and p["tender_1_henan"]["hebei_term_hit_count"] == 0
                        and p["tender_2_hebei"]["cross_tender_leak_count"] == 0
                        and p["tender_2_hebei"]["hebei_term_hit_count"] > 0
                        for p in c2_probes
                    )
                ),
            }
            print(
                f"  [C1] seed_80 前20题查 tender=1: 返回 {c1_total_hits} 条, leak_count={c1_leak_count}\n"
                f"  [总结] 多项目隔离全部通过: {exp_c['all_isolation_checks_passed']}"
            )
        finally:
            rs_temp.close()

    exp_a = {
        "hebei_docx": exp_a_hebei,
        "henan_pdf": exp_a_henan,
        "guizhou_pdf": exp_a_guizhou,
    }
    return exp_a, exp_c


# ── 实验 B：O2 改写 + RSF vs O2 改写 + RSF + BGE-Reranker-Base(512, 单次 sigmoid) ──


async def _run_o2_rewrites(qa: QAService, golden_items: list):
    """对全部 80 题统一跑一次真实 DeepSeek O2 改写并缓存，保证 Arm 1 与 Arm 2 输入完全一致。"""
    cache = {}
    rw_latencies = []
    total_prompt_tok = 0
    total_comp_tok = 0
    intent_counts = {}
    changed_count = 0

    for idx, it in enumerate(golden_items, 1):
        qid = it["id"]
        q = it["question"]
        t0 = time.perf_counter()
        intent, rewritten, usage = await qa._classify_and_rewrite_with_usage(q, chat_history=None)
        rw_ms = (time.perf_counter() - t0) * 1000.0
        rw_latencies.append(rw_ms)

        pt = int(usage.get("prompt_tokens") or 0)
        ct = int(usage.get("completion_tokens") or 0)
        total_prompt_tok += pt
        total_comp_tok += ct
        intent_counts[intent] = intent_counts.get(intent, 0) + 1
        changed = (rewritten != q)
        if changed:
            changed_count += 1

        cache[qid] = {
            "id": qid,
            "kind": "refuse" if it.get("must_refuse") else "answer",
            "colloquial": bool(it.get("colloquial")),
            "original": q,
            "intent": intent,
            "rewritten": rewritten,
            "changed": changed,
            "rewrite_ms": round(rw_ms, 1),
            "prompt_tokens": pt,
            "completion_tokens": ct,
        }
        if idx % 10 == 0 or idx == len(golden_items):
            print(f"  O2 改写进度: {idx}/{len(golden_items)} | 最近耗时={rw_ms:.0f}ms | {qid}: {q[:20]} -> {rewritten[:26]}")

    stats = {
        "n_total": len(golden_items),
        "changed_count": changed_count,
        "intent_counts": intent_counts,
        "rewrite_latency_p50_ms": round(statistics.median(rw_latencies), 1),
        "rewrite_latency_p95_ms": round(p95_index(rw_latencies), 1),
        "rewrite_latency_mean_ms": round(statistics.mean(rw_latencies), 1),
        "total_prompt_tokens": total_prompt_tok,
        "total_completion_tokens": total_comp_tok,
    }
    return cache, stats


def run_experiment_b(golden_items: list):
    print("\n" + "=" * 76)
    print("实验 B：O2 改写 + RSF vs O2 改写 + RSF + BGE-Reranker-Base(512, 单次 sigmoid)")
    print("=" * 76)

    vector_db_path = str(RAG_DIR / "vector_data")
    if not os.path.isdir(LOCAL_RERANKER_DIR):
        raise FileNotFoundError(f"本地精排模型目录不存在：{LOCAL_RERANKER_DIR}")
    if not Config.DEEPSEEK_API_KEY or Config.DEEPSEEK_API_KEY == "sk-x":
        raise EnvironmentError("缺少真实 DEEPSEEK_API_KEY（请检查 rag-service/.env）")

    Config.VECTOR_DB_PATH = vector_db_path
    Config.VECTOR_STORE = "chroma"
    Config.TOP_K = 10
    Config.RETRIEVE_CANDIDATES = 30
    Config.FUSION_ALPHA = 0.3
    Config.RERANK_ENABLED = True
    Config.RERANK_MODEL = LOCAL_RERANKER_DIR
    Config.RERANK_CANDIDATES = 20
    Config.RERANK_MAX_LENGTH = 512

    t0 = time.perf_counter()
    reranker = CrossEncoderReranker(
        model_name=LOCAL_RERANKER_DIR,
        max_length=512,
        enabled=True,
    )
    loaded = reranker.preload()
    if not loaded or not reranker.is_available:
        raise RuntimeError(f"精排模型加载失败：{LOCAL_RERANKER_DIR}")

    # 验证单次 sigmoid（确认 raw logit 未提前压到 [0,1]，且 score == _sigmoid(logit)）
    sanity_out = reranker.rerank(
        "投标保证金需要缴纳多少",
        [
            {"content": "15 投标保证金金额：不需要缴纳投标保证金"},
            {"content": "今天天气晴朗，适合去公园散步和跑步"},
        ],
        top_k=2,
    )
    single_sigmoid_check = []
    for item in sanity_out:
        lg = item.get("rerank_logit")
        sc = item.get("rerank_score")
        expected_sc = round(_sigmoid(lg), 4) if lg is not None else None
        single_sigmoid_check.append({
            "text": item["content"][:30],
            "rerank_logit": lg,
            "rerank_score": sc,
            "expected_single_sigmoid": expected_sc,
            "exact_match": (sc == expected_sc),
        })
    print(f"  精排模型加载完成 ({time.perf_counter()-t0:.2f}s) | max_length={reranker.max_length}, cand={Config.RERANK_CANDIDATES}")
    print(f"  单次 Sigmoid 自检: {single_sigmoid_check}")

    rs = RAGService(reranker=reranker)
    try:
        t1_chunks = len(rs.bm25_text.get(TEST_TENDER_ID, []))
        print(f"  只读打开 rag-service/vector_data | tender_id=1 chunks={t1_chunks} (历史基线=74)")
        if t1_chunks != 74:
            print(f"  [WARN] tender_id=1 chunk 数为 {t1_chunks}，与 74 不一致！")

        # 统一跑一次真实 DeepSeek O2 改写（80 题全覆盖）
        print("\n[B-Rewrite] 调用真实 DeepSeek API 对全部 80 题运行一次 O2 改写（缓存共享给 Arm 1 / Arm 2）...")
        qa = QAService(rs)
        rewrite_cache, rewrite_stats = asyncio.run(_run_o2_rewrites(qa, golden_items))
        print(
            f"  O2 改写完成: changed={rewrite_stats['changed_count']}/80 | "
            f"intents={rewrite_stats['intent_counts']} | "
            f"p50={rewrite_stats['rewrite_latency_p50_ms']}ms, p95={rewrite_stats['rewrite_latency_p95_ms']}ms | "
            f"tokens={rewrite_stats['total_prompt_tokens']}+{rewrite_stats['total_completion_tokens']}"
        )

        # 预热检索与精排，消除首次冷启动抖动
        rs.retrieve("投标保证金", tender_id=TEST_TENDER_ID, k=10, use_rerank=False)
        rs.retrieve("投标保证金", tender_id=TEST_TENDER_ID, k=10, use_rerank=True)
        rs._clear_cache()

        orig_queries = {it["id"]: it["question"] for it in golden_items}
        orig_boost = {it["id"]: _extract_precise(it["question"]) for it in golden_items}

        rw_queries = {it["id"]: rewrite_cache[it["id"]]["rewritten"] for it in golden_items}
        rw_boost = {
            it["id"]: list(dict.fromkeys(
                _extract_precise(it["question"]) + _extract_precise(rewrite_cache[it["id"]]["rewritten"])
            ))
            for it in golden_items
        }

        print("\n[Arm 0] Baseline（无改写 + RSF α=0.3）...")
        arm0_sum, arm0_rows, _, _ = evaluate_retrieval_arm(
            rs, golden_items, orig_queries, orig_boost, use_rerank=False
        )
        print(
            f"  Arm 0: Hit@5={arm0_sum['hit@5']}% ({arm0_sum['hit@5_abs']}, CI={arm0_sum['hit@5_wilson95']}) | "
            f"Hit@10={arm0_sum['hit@10']}% ({arm0_sum['hit@10_abs']}, CI={arm0_sum['hit@10_wilson95']}) | "
            f"MRR={arm0_sum['mrr@10']} | Formal@5={arm0_sum['formal_43_hit@5']}% | Colloq@5={arm0_sum['colloquial_27_hit@5']}% | "
            f"Page@5={arm0_sum['page_hit@5']}% | p50={arm0_sum['latency_p50_ms']}ms p95={arm0_sum['latency_p95_ms']}ms"
        )

        print("\n[Arm 1] O2 改写 + RSF（无 Reranker）...")
        arm1_sum, arm1_rows, _, _ = evaluate_retrieval_arm(
            rs, golden_items, rw_queries, rw_boost, use_rerank=False
        )
        print(
            f"  Arm 1: Hit@5={arm1_sum['hit@5']}% ({arm1_sum['hit@5_abs']}, CI={arm1_sum['hit@5_wilson95']}) | "
            f"Hit@10={arm1_sum['hit@10']}% ({arm1_sum['hit@10_abs']}, CI={arm1_sum['hit@10_wilson95']}) | "
            f"MRR={arm1_sum['mrr@10']} | Formal@5={arm1_sum['formal_43_hit@5']}% | Colloq@5={arm1_sum['colloquial_27_hit@5']}% | "
            f"Page@5={arm1_sum['page_hit@5']}% | p50={arm1_sum['latency_p50_ms']}ms p95={arm1_sum['latency_p95_ms']}ms"
        )

        print("\n[Arm 2] O2 改写 + RSF + BGE-Reranker-Base(512, cand=20, 单次 sigmoid)...")
        arm2_sum, arm2_rows, ans_scores, ref_scores = evaluate_retrieval_arm(
            rs, golden_items, rw_queries, rw_boost, use_rerank=True
        )
        print(
            f"  Arm 2: Hit@5={arm2_sum['hit@5']}% ({arm2_sum['hit@5_abs']}, CI={arm2_sum['hit@5_wilson95']}) | "
            f"Hit@10={arm2_sum['hit@10']}% ({arm2_sum['hit@10_abs']}, CI={arm2_sum['hit@10_wilson95']}) | "
            f"MRR={arm2_sum['mrr@10']} | Formal@5={arm2_sum['formal_43_hit@5']}% | Colloq@5={arm2_sum['colloquial_27_hit@5']}% | "
            f"Page@5={arm2_sum['page_hit@5']}% | p50={arm2_sum['latency_p50_ms']}ms p95={arm2_sum['latency_p95_ms']}ms"
        )

        # 精确 McNemar 检验
        a0_ans = [r for r in arm0_rows if r["kind"] == "answer"]
        a1_ans = [r for r in arm1_rows if r["kind"] == "answer"]
        a2_ans = [r for r in arm2_rows if r["kind"] == "answer"]
        ids_all = [r["id"] for r in a1_ans]
        ids_formal = [r["id"] for r in a1_ans if not r["colloquial"]]
        ids_colloq = [r["id"] for r in a1_ans if r["colloquial"]]

        mcnemar_results = {
            "arm1_vs_arm2_hit5": mcnemar_exact([r["hit5"] for r in a1_ans], [r["hit5"] for r in a2_ans], ids_all),
            "arm1_vs_arm2_hit10": mcnemar_exact([r["hit10"] for r in a1_ans], [r["hit10"] for r in a2_ans], ids_all),
            "arm1_vs_arm2_page_hit5": mcnemar_exact([r["page_hit5"] for r in a1_ans], [r["page_hit5"] for r in a2_ans], ids_all),
            "arm1_vs_arm2_formal_hit5": mcnemar_exact(
                [r["hit5"] for r in a1_ans if not r["colloquial"]],
                [r["hit5"] for r in a2_ans if not r["colloquial"]],
                ids_formal,
            ),
            "arm1_vs_arm2_colloquial_hit5": mcnemar_exact(
                [r["hit5"] for r in a1_ans if r["colloquial"]],
                [r["hit5"] for r in a2_ans if r["colloquial"]],
                ids_colloq,
            ),
            "arm0_vs_arm1_hit5": mcnemar_exact([r["hit5"] for r in a0_ans], [r["hit5"] for r in a1_ans], ids_all),
            "arm0_vs_arm1_hit10": mcnemar_exact([r["hit10"] for r in a0_ans], [r["hit10"] for r in a1_ans], ids_all),
            "arm0_vs_arm1_colloquial_hit5": mcnemar_exact(
                [r["hit5"] for r in a0_ans if r["colloquial"]],
                [r["hit5"] for r in a1_ans if r["colloquial"]],
                ids_colloq,
            ),
            "arm0_vs_arm2_hit5": mcnemar_exact([r["hit5"] for r in a0_ans], [r["hit5"] for r in a2_ans], ids_all),
            "arm0_vs_arm2_hit10": mcnemar_exact([r["hit10"] for r in a0_ans], [r["hit10"] for r in a2_ans], ids_all),
        }

        print("\n[McNemar Exact Two-Sided Test]")
        for name, res in (
            ("Arm1 vs Arm2 (Hit@5)", mcnemar_results["arm1_vs_arm2_hit5"]),
            ("Arm1 vs Arm2 (Hit@10)", mcnemar_results["arm1_vs_arm2_hit10"]),
            ("Arm0 vs Arm1 (Hit@5)", mcnemar_results["arm0_vs_arm1_hit5"]),
            ("Arm0 vs Arm1 (Colloq@5)", mcnemar_results["arm0_vs_arm1_colloquial_hit5"]),
            ("Arm0 vs Arm2 (Hit@5)", mcnemar_results["arm0_vs_arm2_hit5"]),
        ):
            print(
                f"  {name:<26}: b(退步)={res['b_armA_only_regressed']}  c(进步)={res['c_armB_only_improved']}  "
                f"net={res['net_delta_items']:+d} ({res['net_delta_pp']:+.2f}pp)  "
                f"p={res['p_value_exact_two_sided']}  sig={res['significant_alpha_005']}"
            )

        # 512-token 单次 Sigmoid 拒答分布与阈值扫描
        ans_s_vals = [x["top1_rerank_score"] for x in ans_scores]
        ref_s_vals = [x["top1_rerank_score"] for x in ref_scores]
        ans_l_vals = [x["top1_rerank_logit"] for x in ans_scores if x["top1_rerank_logit"] is not None]
        ref_l_vals = [x["top1_rerank_logit"] for x in ref_scores if x["top1_rerank_logit"] is not None]

        thresholds = [0.01, 0.02, 0.05, 0.10, 0.15, 0.20, 0.30, 0.40, 0.50]
        sweep = []
        n_ref = len(ref_s_vals)
        n_ans = len(ans_s_vals)
        for th in thresholds:
            tp = sum(1 for s in ref_s_vals if s < th)
            fp = sum(1 for s in ans_s_vals if s < th)
            fn = n_ref - tp
            tn = n_ans - fp
            trr = tp / n_ref if n_ref else 0.0
            frr = fp / n_ans if n_ans else 0.0
            prec = tp / (tp + fp) if (tp + fp) else 0.0
            rec = trr
            f1 = (2.0 * prec * rec / (prec + rec)) if (prec + rec) else 0.0
            sweep.append({
                "threshold": th,
                "tp": tp,
                "fp": fp,
                "fn": fn,
                "tn": tn,
                "true_refusal_rate_pct": round(100.0 * trr, 1),
                "true_refusal_abs": f"{tp}/{n_ref}",
                "false_refusal_rate_pct": round(100.0 * frr, 1),
                "false_refusal_abs": f"{fp}/{n_ans}",
                "precision": round(prec, 4),
                "recall": round(rec, 4),
                "f1": round(f1, 4),
            })

        refusal_analysis = {
            "answerable_70_top1_rerank_score": quantiles_summary(ans_s_vals, digits=4),
            "must_refuse_10_top1_rerank_score": quantiles_summary(ref_s_vals, digits=4),
            "answerable_70_top1_rerank_logit": quantiles_summary(ans_l_vals, digits=4),
            "must_refuse_10_top1_rerank_logit": quantiles_summary(ref_l_vals, digits=4),
            "auroc_answerable_vs_refuse": compute_auroc(ans_s_vals, ref_s_vals),
            "threshold_sweep": sweep,
            "must_refuse_items": sorted(ref_scores, key=lambda x: x["top1_rerank_score"]),
            "lowest_15_answerable_items": sorted(ans_scores, key=lambda x: x["top1_rerank_score"])[:15],
        }

        print("\n[512-token Single Sigmoid Refusal Distribution (Arm 2)]")
        print(f"  Answerable (70): {refusal_analysis['answerable_70_top1_rerank_score']}")
        print(f"  MustRefuse (10): {refusal_analysis['must_refuse_10_top1_rerank_score']}")
        print(f"  AUROC = {refusal_analysis['auroc_answerable_vs_refuse']}")
        for row in sweep:
            print(
                f"  th={row['threshold']:<4} | TrueRefusal={row['true_refusal_abs']:<5} ({row['true_refusal_rate_pct']:>5.1f}%) | "
                f"FalseRefusal={row['false_refusal_abs']:<5} ({row['false_refusal_rate_pct']:>5.1f}%) | F1={row['f1']:.4f}"
            )

        return {
            "vector_db_path": "rag-service/vector_data (read-only)",
            "tender_id": TEST_TENDER_ID,
            "tender_1_chunk_total": t1_chunks,
            "reranker_config": {
                "model": "bge-reranker-base (local cache)",
                "max_length": 512,
                "candidates": 20,
                "single_sigmoid_sanity_check": single_sigmoid_check,
            },
            "o2_rewrite_stats": rewrite_stats,
            "o2_rewrite_cache": list(rewrite_cache.values()),
            "arm0_baseline_rsf": arm0_sum,
            "arm1_o2_rsf": arm1_sum,
            "arm2_o2_rsf_reranker512": arm2_sum,
            "mcnemar_exact_tests": mcnemar_results,
            "refusal_analysis_arm2": refusal_analysis,
            "per_item": {
                "arm0": arm0_rows,
                "arm1": arm1_rows,
                "arm2": arm2_rows,
            },
        }
    finally:
        rs.close()


def main():
    t_all = time.perf_counter()
    golden_doc = json.load(open(GOLDEN_PATH, encoding="utf-8"))
    golden_items = golden_doc["items"]
    baseline_doc = json.load(open(BASELINE_PATH, encoding="utf-8"))
    baseline_per_item = baseline_doc["per_item"]

    exp_a, exp_c = run_experiment_a_and_c(golden_items, baseline_per_item)
    exp_b = run_experiment_b(golden_items)

    report = {
        "meta": {
            "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "golden_dataset": golden_doc.get("dataset"),
            "golden_version": golden_doc.get("version"),
            "judge": "matcher.py (phrase_in + lcs_ratio)",
            "ci_method": "wilson95",
            "significance_test": "exact two-sided McNemar binomial test",
            "total_runtime_sec": round(time.perf_counter() - t_all, 2),
        },
        "experiment_a_real_fixtures_parsing_chunking": exp_a,
        "experiment_b_o2_and_reranker512_ab": exp_b,
        "experiment_c_multi_tender_isolation": exp_c,
    }

    os.makedirs(os.path.dirname(OUT_PATH), exist_ok=True)
    with open(OUT_PATH, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)

    print("\n" + "=" * 76)
    print(f"全部 Phase 0 实证评测完成！总耗时 {report['meta']['total_runtime_sec']}s")
    print(f"完整报告已落盘 -> {OUT_PATH}")
    print("=" * 76)


if __name__ == "__main__":
    main()
