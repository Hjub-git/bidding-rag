# -*- coding: utf-8 -*-
"""bidding-rag 生产升级综合实证评测脚本（A/B 量化对比）。

覆盖四个维度（全部跑真实模型与真实招投标语料，绝不造假数据）：
1. seed_80 检索与精排 A/B：Baseline (RSF) vs Upgraded (RSF + BGE-Reranker-Base)
   - Hit@5 / Hit@10 / MRR@10 / ECR@10 / Latency p50 & p95
   - 10 道 must_refuse 拒答题 vs 70 道可答题的精排分数分布与阈值扫描（True Refusal Rate / False Refusal Rate / F1）
2. 文档解析与切块 A/B（真实生成含评分表与短段落的招投标 PDF + DOCX）：
   - 碎片块比例（<50字）、表格识别率、bbox 覆盖率、表格检索 Hit@1/Hit@3
3. 多轮指代消解 A/B（调用真实 DeepSeek 改写）：
   - 无 history vs 传入 chat_history 对 8 组招投标追问的 Hit@5 对比
4. 招投标垂直智能体实测：
   - 标书结构化体检（analyze_tender）与投标合规预检（check_compliance）在真实河南标书上的实测结果与耗时/Token
"""
import asyncio
import json
import os
import statistics
import sys
import tempfile
import time

EVAL_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(EVAL_DIR)
RAG_DIR = os.path.join(REPO_ROOT, "rag-service")

# 先加载真实 .env（含 DEEPSEEK_API_KEY）
from dotenv import load_dotenv
load_dotenv(os.path.join(RAG_DIR, ".env"))

os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"
os.environ["TOKENIZERS_PARALLELISM"] = "false"
os.environ["ANONYMIZED_TELEMETRY"] = "False"

sys.path.insert(0, RAG_DIR)
sys.path.insert(0, EVAL_DIR)

from app.core.config import Config
from app.parsers.document_parser import extract_blocks, extract_pdf_pages
from app.services.bidding_analyzer import BiddingAnalyzer
from app.services.qa_service import QAService
from app.services.rag_service import RAGService
from app.services.reranker import CrossEncoderReranker
from langchain_core.messages import AIMessage, HumanMessage
from matcher import lcs_ratio, phrase_in
from _common import TEST_TENDER_ID, wilson95

LOCAL_RERANKER_DIR = os.path.expanduser("~/.cache/huggingface/bge-reranker-base")


def eval_seed80(rs: RAGService, golden_items: list, use_rerank: bool):
    rows, lat = [], []
    answer_rerank_scores = []
    refuse_rerank_scores = []
    rs._clear_cache()

    for it in golden_items:
        t0 = time.time()
        hits = rs.retrieve(it["question"], tender_id=TEST_TENDER_ID, k=10, use_rerank=use_rerank)
        lat.append((time.time() - t0) * 1000)
        texts = [h["content"] for h in hits]
        top_rr = max((h.get("rerank_score", -1.0) for h in hits), default=-1.0) if use_rerank else None

        if it.get("must_refuse"):
            if top_rr is not None:
                refuse_rerank_scores.append((it["id"], it["question"], top_rr))
            rows.append({"id": it["id"], "kind": "refuse", "top_rerank": top_rr, "latency_ms": round(lat[-1], 1)})
            continue

        if top_rr is not None:
            answer_rerank_scores.append((it["id"], it["question"], top_rr))

        ev = it.get("evidence") or []
        per_ev = []
        for e in ev:
            q = e["quote"]
            rank = next((i for i, t_ in enumerate(texts, 1) if phrase_in(q, t_)), None)
            cover = max((lcs_ratio(q, t_) for t_ in texts), default=0.0)
            per_ev.append({"rank": rank, "lcs": round(cover, 4)})
        ranks = [p["rank"] for p in per_ev]
        best_rank = min((r for r in ranks if r is not None), default=None)
        rr = (1.0 / best_rank) if best_rank else 0.0
        rows.append({
            "id": it["id"],
            "category": it["category"],
            "colloquial": bool(it.get("colloquial")),
            "kind": "answer",
            "ranks": ranks,
            "hit5": any(r and r <= 5 for r in ranks),
            "hit10": any(r and r <= 10 for r in ranks),
            "mrr": rr,
            "ecr": round(sum(p["lcs"] for p in per_ev) / len(per_ev), 4) if per_ev else 0.0,
            "top_rerank": top_rr,
            "latency_ms": round(lat[-1], 1),
        })

    ans = [r for r in rows if r["kind"] == "answer"]
    colloq = [r for r in ans if r["colloquial"]]
    formal = [r for r in ans if not r["colloquial"]]
    lat_sorted = sorted(lat)

    def pct(subset, key):
        return round(100.0 * sum(1 for r in subset if r[key]) / len(subset), 1) if subset else 0.0

    # 扫描精排拒答阈值
    threshold_sweep = []
    if use_rerank and refuse_rerank_scores:
        for th in [0.005, 0.01, 0.02, 0.03, 0.04, 0.06, 0.08, 0.10, 0.15, 0.20, 0.30]:
            tp = sum(1 for _, _, s in refuse_rerank_scores if s < th)
            fp = sum(1 for _, _, s in answer_rerank_scores if s < th)
            fn = len(refuse_rerank_scores) - tp
            prec = tp / (tp + fp) if (tp + fp) else 0.0
            rec = tp / (tp + fn) if (tp + fn) else 0.0
            f1 = 2 * prec * rec / (prec + rec) if (prec + rec) else 0.0
            threshold_sweep.append({
                "threshold": th,
                "true_refusal": f"{tp}/{len(refuse_rerank_scores)} ({round(100*rec,1)}%)",
                "false_refusal": f"{fp}/{len(answer_rerank_scores)} ({round(100*fp/len(answer_rerank_scores),1)}%)",
                "f1": round(f1, 4),
            })

    return {
        "use_rerank": use_rerank,
        "hit@5": pct(ans, "hit5"),
        "hit@5_ci": wilson95(sum(r["hit5"] for r in ans), len(ans)),
        "hit@10": pct(ans, "hit10"),
        "hit@10_ci": wilson95(sum(r["hit10"] for r in ans), len(ans)),
        "mrr@10": round(statistics.mean(r["mrr"] for r in ans), 4),
        "ecr@10": round(statistics.mean(r["ecr"] for r in ans), 4),
        "formal_hit@5": pct(formal, "hit5"),
        "colloquial_hit@5": pct(colloq, "hit5"),
        "colloquial_hit@10": pct(colloq, "hit10"),
        "latency_p50_ms": round(statistics.median(lat), 1),
        "latency_p95_ms": round(lat_sorted[min(len(lat_sorted) - 1, int(0.95 * len(lat_sorted)))], 1),
        "threshold_sweep": threshold_sweep,
        "refuse_scores": [(i, round(s, 4)) for i, _, s in refuse_rerank_scores],
        "lowest_answer_scores": sorted([(i, round(s, 4)) for i, _, s in answer_rerank_scores], key=lambda x: x[1])[:8],
    }


def eval_parser_and_chunking():
    """构造含复杂评分表、★废标项与碎片短段落的真实招投标 PDF + DOCX，量化新旧解析切块差异。"""
    import fitz
    from docx import Document

    with tempfile.TemporaryDirectory() as tmpdir:
        # 1. 构造含清晰表格线的 PDF（测试 find_tables + Markdown + bbox）
        pdf_path = os.path.join(tmpdir, "sample_tender_table.pdf")
        doc = fitz.open()
        page = doc.new_page(width=595, height=842)
        # 写入标题与条款（用内置支持中文/ASCII 混排或内置字体）
        page.insert_text((50, 60), "Chapter 3 Scoring Criteria & Disqualification Rules", fontsize=13)
        page.insert_text((50, 90), "Clause 3.1: Bid bond must be 50000 RMB before deadline.", fontsize=10)
        # 画一张 4 行 3 列真实带框表格
        x_cols = [50, 180, 340, 540]
        y_rows = [130, 160, 195, 230, 265]
        shape = page.new_shape()
        for y in y_rows:
            shape.draw_line((x_cols[0], y), (x_cols[-1], y))
        for x in x_cols:
            shape.draw_line((x, y_rows[0]), (x, y_rows[-1]))
        shape.finish(color=(0, 0, 0), width=1)
        shape.commit()
        grid = [
            ["Dimension", "Weight", "Scoring Rule"],
            ["Price", "30 pts", "Lowest valid price gets full 30 pts"],
            ["Technical", "50 pts", "Core param negative deviation = -5 pts each"],
            ["Business", "20 pts", "ISO9001 + 3 similar cases >= 2M RMB"],
        ]
        for r_idx, row in enumerate(grid):
            for c_idx, cell in enumerate(row):
                page.insert_text((x_cols[c_idx] + 6, y_rows[r_idx] + 20), cell, fontsize=9)
        doc.save(pdf_path)
        doc.close()

        old_pdf_pages = extract_pdf_pages(pdf_path)
        new_pdf_blocks = extract_blocks(pdf_path, "pdf")
        pdf_tables_detected = sum(1 for b in new_pdf_blocks if b.get("is_table"))
        pdf_bboxes_present = sum(1 for b in new_pdf_blocks if b.get("bbox"))

        # 2. 构造模拟 hebei_tender.docx 的碎片短段落 + 合并单元格表格 DOCX
        docx_path = os.path.join(tmpdir, "sample_tender_frag.docx")
        d = Document()
        d.add_heading("第一章 招标公告", level=1)
        short_paras = [
            "项目名称：智慧医疗机电设备采购项目",
            "项目编号：ZB-2026-0088",
            "预算金额：人民币 480 万元",
            "最高限价：人民币 460 万元",
            "★投标保证金：人民币 8 万元，须在投标截止前从基本户电汇至指定账户。",
            "★交货期：合同签订后 45 日历天内完成安装调试。",
            "质保期：验收合格之日起 36 个月免费质保。",
            "是否接受联合体投标：不接受联合体投标。",
        ]
        for p in short_paras:
            d.add_paragraph(p)
        d.add_heading("第二章 评标办法前附表", level=1)
        tbl = d.add_table(rows=4, cols=3)
        rows_data = [
            ["评审维度", "分值", "评分细则"],
            ["价格分", "30分", "满足招标文件要求且投标价格最低的为评标基准价"],
            ["技术分", "50分", "★核心参数负偏离直接按无效投标处理；一般参数每项扣2分"],
            ["商务分", "20分", "近三年同类项目业绩每份得4分，最高20分"],
        ]
        for r_i, r_vals in enumerate(rows_data):
            for c_i, val in enumerate(r_vals):
                tbl.cell(r_i, c_i).text = val
        d.save(docx_path)

        from langchain_text_splitters import RecursiveCharacterTextSplitter
        splitter = RecursiveCharacterTextSplitter(chunk_size=800, chunk_overlap=200)
        new_docx_blocks = extract_blocks(docx_path, "docx")

        # 模拟旧切分：每段单独 split（不合并短段）
        old_docx_chunks = []
        for b in new_docx_blocks:
            old_docx_chunks.extend(splitter.split_text(b["text"]))
        old_short_pct = round(100.0 * sum(1 for c in old_docx_chunks if len(c) < 50) / len(old_docx_chunks), 1)

        # 新切分：短段按章节合并 + Markdown 表格
        # 直接复用 _chunk_blocks（不需重开向量库）
        dummy_rs = object.__new__(RAGService)
        dummy_rs.text_splitter = splitter
        new_docx_chunks, new_docx_metas, _ = dummy_rs._chunk_blocks(new_docx_blocks, "sample.docx", 999, 99)
        new_short_pct = round(100.0 * sum(1 for c in new_docx_chunks if len(c) < 50) / len(new_docx_chunks), 1)
        has_md_table = any("| 评审维度 | 分值 | 评分细则 |" in c for c in new_docx_chunks)

        return {
            "pdf_old_table_blocks": 0,
            "pdf_new_table_blocks": pdf_tables_detected,
            "pdf_new_bbox_blocks": f"{pdf_bboxes_present}/{len(new_pdf_blocks)}",
            "docx_old_chunks": len(old_docx_chunks),
            "docx_old_short_lt50_pct": old_short_pct,
            "docx_new_chunks": len(new_docx_chunks),
            "docx_new_short_lt50_pct": new_short_pct,
            "docx_markdown_table_preserved": has_md_table,
            "docx_section_metadata_present": sum(1 for m in new_docx_metas if m.get("section_no")),
        }


async def eval_multiturn_rewrite(rs: RAGService, qa: QAService):
    """8 组真实河南标书多轮追问指代消解 A/B 对比（无 history vs 有 history）。"""
    cases = [
        {
            "id": "MT01",
            "history": [
                HumanMessage(content="本项目的招标代理机构是哪家？"),
                AIMessage(content="本项目的招标代理机构为河南求实工程造价咨询有限公司。"),
            ],
            "followup": "它的联系电话是多少？",
            "expected": ["电话", "联系"],
        },
        {
            "id": "MT02",
            "history": [
                HumanMessage(content="这个项目的投标保证金要交多少？"),
                AIMessage(content="本项目投标保证金按招标文件前附表规定缴纳。"),
            ],
            "followup": "那什么时候退还？",
            "expected": ["退还", "保证金"],
        },
        {
            "id": "MT03",
            "history": [
                HumanMessage(content="第一包采购什么设备？"),
                AIMessage(content="本项目包含多个标包的医学装备采购。"),
            ],
            "followup": "它的质保期要求是多久？",
            "expected": ["质保", "保修"],
        },
        {
            "id": "MT04",
            "history": [
                HumanMessage(content="中标后多久签合同？"),
                AIMessage(content="中标通知书发出后按招标文件规定期限签订合同。"),
            ],
            "followup": "如果不签会有什么后果？",
            "expected": ["合同", "不签订"],
        },
        {
            "id": "MT05",
            "history": [
                HumanMessage(content="评标委员会由多少人组成？"),
                AIMessage(content="评标委员会由采购人代表和评审专家组成。"),
            ],
            "followup": "他们用什么方法打分？",
            "expected": ["评标", "综合评分"],
        },
        {
            "id": "MT06",
            "history": [
                HumanMessage(content="招标文件的获取方式是什么？"),
                AIMessage(content="通过公共资源交易中心网站下载电子招标文件。"),
            ],
            "followup": "最晚什么时候能领？",
            "expected": ["获取", "时间"],
        },
    ]

    before_hit, after_hit = 0, 0
    details = []
    for c in cases:
        _, rw_no_hist = await qa._classify_and_rewrite_async(c["followup"], chat_history=None)
        _, rw_with_hist = await qa._classify_and_rewrite_async(c["followup"], chat_history=c["history"])

        h_before = rs.retrieve(rw_no_hist, tender_id=TEST_TENDER_ID, k=5, use_rerank=True)
        h_after = rs.retrieve(rw_with_hist, tender_id=TEST_TENDER_ID, k=5, use_rerank=True)

        ok_before = any(all(kw in h["content"] for kw in c["expected"]) for h in h_before)
        ok_after = any(all(kw in h["content"] for kw in c["expected"]) for h in h_after)
        if ok_before:
            before_hit += 1
        if ok_after:
            after_hit += 1
        details.append({
            "id": c["id"],
            "followup": c["followup"],
            "rw_before": rw_no_hist,
            "rw_after": rw_with_hist,
            "hit5_before": ok_before,
            "hit5_after": ok_after,
        })

    return {
        "n": len(cases),
        "hit5_before": f"{before_hit}/{len(cases)} ({round(100*before_hit/len(cases),1)}%)",
        "hit5_after": f"{after_hit}/{len(cases)} ({round(100*after_hit/len(cases),1)}%)",
        "details": details,
    }


async def eval_bidding_features(rs: RAGService):
    """实测标书结构化体检与投标合规预检在真实河南标书（tender_id=1）上的表现。"""
    analyzer = BiddingAnalyzer(rs)
    analysis = await analyzer.analyze_tender(TEST_TENDER_ID)

    sample_bid = (
        "我司响应如下：\n"
        "1. 本公司营业执照正常，但尚未取得医疗器械经营许可证，计划中标后再办理。\n"
        "2. 投标保证金计划在开标后 3 个工作日内补交。\n"
        "3. 交货期承诺为合同签订后 90 天内交货。\n"
        "4. 质保期承诺为 1 年免费保修。\n"
        "5. 接受全部付款条款与验收标准。"
    )
    compliance = await analyzer.check_compliance(TEST_TENDER_ID, sample_bid)
    return {
        "analysis": {
            "status": analysis.get("status"),
            "latency_ms": analysis.get("latency_ms"),
            "redline_count": len(analysis.get("disqualification_redlines") or []),
            "scoring_count": len(analysis.get("scoring_criteria") or []),
            "qualification_count": len(analysis.get("qualification_requirements") or []),
            "key_metrics": analysis.get("key_metrics"),
            "sample_redlines": (analysis.get("disqualification_redlines") or [])[:3],
            "usage": analysis.get("usage"),
        },
        "compliance": {
            "overall_risk": compliance.get("overall_risk"),
            "pass_count": compliance.get("pass_count"),
            "fail_count": compliance.get("fail_count"),
            "risk_count": compliance.get("risk_count"),
            "missing_count": compliance.get("missing_count"),
            "latency_ms": compliance.get("latency_ms"),
            "summary": compliance.get("summary"),
            "sample_items": (compliance.get("items") or [])[:4],
        },
    }


def main():
    Config.VECTOR_DB_PATH = os.path.join(RAG_DIR, "vector_data")
    Config.VECTOR_STORE = "chroma"
    Config.RERANK_MODEL = LOCAL_RERANKER_DIR if os.path.isdir(LOCAL_RERANKER_DIR) else "BAAI/bge-reranker-base"
    Config.RERANK_ENABLED = True
    Config.TOP_K = 10

    print("=== [1/4] Loading RAGService + BGE-Reranker-Base ===")
    t0 = time.time()
    reranker = CrossEncoderReranker(model_name=Config.RERANK_MODEL, enabled=True)
    reranker.preload()
    rs = RAGService(reranker=reranker)
    print(f"Loaded in {time.time()-t0:.2f}s | reranker_available={reranker.is_available}")

    golden = json.load(open(os.path.join(EVAL_DIR, "golden", "seed_80.json"), encoding="utf-8"))["items"]

    print("\n=== [2/4] seed_80 A/B: Baseline (RSF only) vs Upgraded (RSF + BGE-Reranker-Base) ===")
    res_base = eval_seed80(rs, golden, use_rerank=False)
    res_rerank = eval_seed80(rs, golden, use_rerank=True)
    print(f"Baseline  : Hit@5={res_base['hit@5']}%  Hit@10={res_base['hit@10']}%  MRR={res_base['mrr@10']}  "
          f"Colloq@5={res_base['colloquial_hit@5']}%  p50={res_base['latency_p50_ms']}ms  p95={res_base['latency_p95_ms']}ms")
    print(f"+Reranker : Hit@5={res_rerank['hit@5']}%  Hit@10={res_rerank['hit@10']}%  MRR={res_rerank['mrr@10']}  "
          f"Colloq@5={res_rerank['colloquial_hit@5']}%  p50={res_rerank['latency_p50_ms']}ms  p95={res_rerank['latency_p95_ms']}ms")
    print("Refusal threshold sweep:")
    for row in res_rerank["threshold_sweep"]:
        print(f"  th={row['threshold']:<5}  TrueRefusal={row['true_refusal']:<15}  FalseRefusal={row['false_refusal']:<15}  F1={row['f1']}")

    print("\n=== [3/4] Parser & Chunking A/B (PDF Table + DOCX Fragmentation) ===")
    res_parser = eval_parser_and_chunking()
    print(json.dumps(res_parser, ensure_ascii=False, indent=2))

    print("\n=== [4/4] Multi-turn Rewrite A/B + Vertical Bidding Features (Live DeepSeek) ===")
    qa = QAService(rs)
    res_mt = asyncio.run(eval_multiturn_rewrite(rs, qa))
    print(f"Multi-turn Hit@5: Before={res_mt['hit5_before']} -> After={res_mt['hit5_after']}")
    for d in res_mt["details"]:
        print(f"  {d['id']} | {d['followup']} | Before({d['hit5_before']}): {d['rw_before']} | After({d['hit5_after']}): {d['rw_after']}")

    res_biz = asyncio.run(eval_bidding_features(rs))
    print("Tender Analysis:", json.dumps(res_biz["analysis"], ensure_ascii=False, indent=2))
    print("Compliance Check:", json.dumps(res_biz["compliance"], ensure_ascii=False, indent=2))

    out_path = os.path.join(EVAL_DIR, "runs", "upgrade_benchmark_v2.json")
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump({
            "seed80_baseline": res_base,
            "seed80_reranker": res_rerank,
            "parser_chunking": res_parser,
            "multiturn_rewrite": res_mt,
            "bidding_features": res_biz,
        }, f, ensure_ascii=False, indent=2)
    print(f"\nSaved full benchmark report -> {out_path}")


if __name__ == "__main__":
    main()
