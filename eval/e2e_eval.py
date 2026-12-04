# -*- coding: utf-8 -*-
"""端到端 RAG 与合规引擎自动化评测框架 (End-to-End Evaluation Framework).

支持两种模式：
1. ``offline``：离线确定性规则/Mock 评测（零外网依赖，可直接进 CI / pytest 门禁）；
2. ``llm_judge``：接入 DeepSeek LLM-as-a-Judge 执行 Faithfulness 语义忠实度评判（异常时自动降级为 offline 规则）。

核心评测指标：
- **Faithfulness（忠实度）**：回答中的原子断言是否均被检索上下文支撑（含数值/关键词核验与可选 LLM Judge）；
- **Citation Precision（引用精确率）**：回答中标注的 ``[S#]`` 是否在有效范围且对应来源片段确实支撑该句结论；
- **Refusal F1（拒答 F1）**：对不可答题的真拒答率（Recall）与不误拒可答题（Precision）的调和平均；
- **Compliance Deviation Extraction Precision / Recall / F1**：跨文档合规偏离表抽取与状态判定精确率/召回率/F1。
"""

import argparse
import asyncio
import json
import os
from pathlib import Path
import re
import sys
from typing import Any, Awaitable, Callable, Dict, List, Optional, Sequence, Tuple

EVAL_DIR = Path(__file__).resolve().parent
REPO_ROOT = EVAL_DIR.parent
RAG_DIR = REPO_ROOT / "rag-service"

if str(RAG_DIR) not in sys.path:
    sys.path.insert(0, str(RAG_DIR))

from app.core.config import Config  # noqa: E402
from app.core.llm_utils import (  # noqa: E402
    deepseek_trust_env,
    extract_first_json_object,
    is_usable_deepseek_key,
    resolve_deepseek_endpoint,
)

_CITE_RE = re.compile(r"\[S(\d+)\]")
_SENTENCE_SPLIT_RE = re.compile(r"[。！？!?;\n]+")
_NUMBER_RE = re.compile(r"\d+(?:\.\d+)?")
_REFUSAL_PHRASES = (
    "本项目文档未收录",
    "文档中没有相关信息",
    "根据现有文档无法回答",
    "无法回答此问题",
    "未在文档中找到",
)


def _normalize_text(text: str) -> str:
    return re.sub(r"\s+", "", (text or "").lower())


def _extract_tokens(text: str) -> List[str]:
    """提取用于重叠核验的中英文词元与数字（零外部模型依赖）。"""
    if not text:
        return []
    cleaned = _CITE_RE.sub("", text)
    # 英文/数字词 + 连续中文2-gram
    alnum = re.findall(r"[a-zA-Z0-9]+(?:\.[0-9]+)?", cleaned.lower())
    zh_runs = re.findall(r"[\u4e00-\u9fff]{2,}", cleaned)
    zh_bigrams: List[str] = []
    for run in zh_runs:
        if len(run) <= 2:
            zh_bigrams.append(run)
        else:
            for i in range(len(run) - 1):
                zh_bigrams.append(run[i : i + 2])
    return alnum + zh_bigrams


def detect_refusal(answer: str, explicit_refused: Optional[bool] = None) -> bool:
    """判定回答是否属于拒答。"""
    if explicit_refused is not None:
        return bool(explicit_refused)
    ans = (answer or "").strip()
    if not ans:
        return True
    return any(p in ans for p in _REFUSAL_PHRASES)


def _claim_supported_by_text(claim: str, evidence_text: str) -> bool:
    """离线启发式核验：判断单条断言的关键数字与词元是否被证据文本支撑。"""
    claim_clean = _CITE_RE.sub("", claim or "").strip()
    if len(claim_clean) < 4:
        return True
    ev_norm = _normalize_text(evidence_text)
    if not ev_norm:
        return False

    # 1) 硬性数值校核：断言中出现的数字必须能在证据文本中找到（防止编造金额/天数/参数）
    claim_nums = _NUMBER_RE.findall(claim_clean)
    if claim_nums:
        missing_nums = [num for num in claim_nums if num not in ev_norm]
        if missing_nums:
            return False

    # 2) 词元覆盖度校核
    claim_tokens = list(dict.fromkeys(_extract_tokens(claim_clean)))
    if not claim_tokens:
        return True
    ev_tokens = set(_extract_tokens(evidence_text))
    matched = sum(1 for tok in claim_tokens if tok in ev_tokens or tok in ev_norm)
    overlap = matched / len(claim_tokens)
    return overlap >= 0.35


def compute_faithfulness_offline(
    answer: str,
    sources: Sequence[Dict[str, Any]],
) -> Dict[str, Any]:
    """离线规则 Faithfulness 计算：逐句拆解断言并核验其是否被检索上下文支撑。"""
    if detect_refusal(answer):
        return {
            "score": 1.0,
            "supported_claims": 0,
            "total_claims": 0,
            "unsupported_claims": [],
            "judge": "offline_rule",
        }

    source_map = {
        str(s.get("sid") or f"S{i}"): (s.get("content") or s.get("quote") or "")
        for i, s in enumerate(sources or [], 1)
    }
    all_evidence = "\n".join(source_map.values())

    raw_claims = [s.strip() for s in _SENTENCE_SPLIT_RE.split(answer or "") if len(s.strip()) >= 5]
    if not raw_claims:
        return {
            "score": 1.0 if all_evidence else 0.0,
            "supported_claims": 0,
            "total_claims": 0,
            "unsupported_claims": [],
            "judge": "offline_rule",
        }

    supported = 0
    unsupported_list: List[str] = []
    for claim in raw_claims:
        cited_nums = _CITE_RE.findall(claim)
        if cited_nums:
            cited_ev = "\n".join(source_map.get(f"S{int(n)}", "") for n in cited_nums)
            ok = bool(cited_ev.strip()) and _claim_supported_by_text(claim, cited_ev)
        else:
            ok = _claim_supported_by_text(claim, all_evidence)
        if ok:
            supported += 1
        else:
            unsupported_list.append(claim)

    score = supported / len(raw_claims)
    return {
        "score": round(score, 4),
        "supported_claims": supported,
        "total_claims": len(raw_claims),
        "unsupported_claims": unsupported_list,
        "judge": "offline_rule",
    }


async def compute_faithfulness_llm_judge(
    question: str,
    answer: str,
    sources: Sequence[Dict[str, Any]],
    timeout: float = 30.0,
) -> Dict[str, Any]:
    """使用 DeepSeek LLM-as-a-Judge 评估 Faithfulness；Key 不可用或调用异常自动降级离线规则。"""
    if detect_refusal(answer):
        return compute_faithfulness_offline(answer, sources)
    if not is_usable_deepseek_key():
        return compute_faithfulness_offline(answer, sources)

    import httpx

    ctx_lines = []
    for i, s in enumerate(sources or [], 1):
        sid = s.get("sid") or f"S{i}"
        body = s.get("content") or s.get("quote") or ""
        ctx_lines.append(f"[{sid}] {body}")
    ctx_str = "\n\n".join(ctx_lines)

    system_prompt = (
        "你是严谨的 RAG 忠实度（Faithfulness）评测裁判。请将模型回答拆解为原子事实陈述，"
        "逐条核验每条陈述是否被给定检索上下文直接支撑（严禁脑补）。只输出合法 JSON 对象：\n"
        '{"faithfulness": 0.0, "supported_claims": 0, "total_claims": 0, "unsupported_claims": []}'
    )
    user_prompt = (
        f"问题：{question}\n\n"
        f"检索上下文：\n{ctx_str}\n\n"
        f"模型回答：\n{answer}\n"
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
        "Authorization": f"Bearer {(Config.DEEPSEEK_API_KEY or '').strip()}",
        "Content-Type": "application/json",
    }
    try:
        endpoint = resolve_deepseek_endpoint()
        async with httpx.AsyncClient(trust_env=deepseek_trust_env(), timeout=timeout) as client:
            resp = await client.post(endpoint, json=payload, headers=headers)
            resp.raise_for_status()
            data = resp.json()
        content = (((data.get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()
        raw_obj = extract_first_json_object(content)
        if not raw_obj:
            raise ValueError("LLM Judge 未返回 JSON")
        parsed = json.loads(raw_obj)
        total = int(parsed.get("total_claims") or 0)
        sup = int(parsed.get("supported_claims") or 0)
        score = float(parsed.get("faithfulness", (sup / total) if total > 0 else 1.0))
        score = max(0.0, min(1.0, score))
        return {
            "score": round(score, 4),
            "supported_claims": sup,
            "total_claims": total,
            "unsupported_claims": list(parsed.get("unsupported_claims") or []),
            "judge": "deepseek_llm_judge",
        }
    except Exception:
        return compute_faithfulness_offline(answer, sources)


def compute_citation_precision(
    answer: str,
    sources: Sequence[Dict[str, Any]],
) -> Dict[str, Any]:
    """计算回答中 [S#] 引用的精确率：同时校验编号不越界且对应片段确实支撑所在句。"""
    source_map = {
        str(s.get("sid") or f"S{i}"): (s.get("content") or s.get("quote") or "")
        for i, s in enumerate(sources or [], 1)
    }
    valid_sids = set(source_map.keys())

    sentences = [s.strip() for s in _SENTENCE_SPLIT_RE.split(answer or "") if s.strip()]
    total_cites = 0
    in_bounds_cites = 0
    supported_cites = 0
    out_of_bounds: List[str] = []

    for sent in sentences:
        nums = _CITE_RE.findall(sent)
        for num in nums:
            total_cites += 1
            sid = f"S{int(num)}"
            if sid not in valid_sids:
                if sid not in out_of_bounds:
                    out_of_bounds.append(sid)
                continue
            in_bounds_cites += 1
            if _claim_supported_by_text(sent, source_map[sid]):
                supported_cites += 1

    if total_cites == 0:
        return {
            "precision": 1.0 if detect_refusal(answer) else 0.0,
            "in_bounds_rate": 1.0,
            "total_citations": 0,
            "supported_citations": 0,
            "out_of_bounds_sids": [],
        }

    return {
        "precision": round(supported_cites / total_cites, 4),
        "in_bounds_rate": round(in_bounds_cites / total_cites, 4),
        "total_citations": total_cites,
        "supported_citations": supported_cites,
        "out_of_bounds_sids": sorted(out_of_bounds, key=lambda s: int(s[1:])),
    }


def compute_refusal_f1(qa_outcomes: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """计算拒答 Precision / Recall / F1（正类为 must_refuse=True 且模型确实拒答）。"""
    tp = fp = fn = tn = 0
    for row in qa_outcomes:
        gold = bool(row.get("must_refuse", False))
        pred = bool(row.get("predicted_refused", False))
        if gold and pred:
            tp += 1
        elif (not gold) and pred:
            fp += 1
        elif gold and (not pred):
            fn += 1
        else:
            tn += 1

    precision = tp / (tp + fp) if (tp + fp) > 0 else (1.0 if fn == 0 else 0.0)
    recall = tp / (tp + fn) if (tp + fn) > 0 else 1.0
    f1 = (2.0 * precision * recall / (precision + recall)) if (precision + recall) > 0 else 0.0
    return {
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "tn": tn,
        "precision": round(precision, 4),
        "recall": round(recall, 4),
        "f1": round(f1, 4),
    }


def _items_match(pred: Dict[str, Any], gold: Dict[str, Any]) -> bool:
    """判断一条预测偏离记录是否匹配期望金标（参数名/条款文本重合 + 偏离状态一致）。"""
    pred_status = str(pred.get("status") or "").strip().upper()
    gold_status = str(gold.get("status") or "").strip().upper()
    if gold_status and pred_status != gold_status:
        return False

    gold_name = _normalize_text(str(gold.get("parameter_name") or gold.get("clause") or ""))
    pred_blob = _normalize_text(
        f"{pred.get('parameter_name', '')} {pred.get('clause', '')} {pred.get('tender_requirement', '')}"
    )
    if not gold_name:
        return True
    if gold_name in pred_blob or pred_blob in gold_name:
        return True
    g_toks = set(_extract_tokens(gold_name))
    p_toks = set(_extract_tokens(pred_blob))
    if not g_toks:
        return False
    return (len(g_toks & p_toks) / len(g_toks)) >= 0.5


def compute_compliance_extraction_metrics(
    compliance_samples: Sequence[Dict[str, Any]],
) -> Dict[str, Any]:
    """计算合规偏离表抽取的 Precision / Recall / F1 以及废标判定准确率。"""
    tp = fp = fn = 0
    disq_total = 0
    disq_correct = 0

    for sample in compliance_samples or []:
        report = sample.get("predicted_report") or {}
        # 汇总预测条目（按 (parameter_name, status) 去重避免★技术项双表重复计分）
        raw_preds = (
            list(report.get("disqualification_items") or [])
            + list(report.get("technical_deviation_table") or [])
            + list(report.get("business_deviation_table") or [])
        )
        dedup_preds: List[Dict[str, Any]] = []
        seen_keys = set()
        for p in raw_preds:
            key = (
                _normalize_text(str(p.get("parameter_name") or "")),
                _normalize_text(str(p.get("tender_requirement") or ""))[:40],
                str(p.get("status") or "").upper(),
            )
            if key not in seen_keys:
                seen_keys.add(key)
                dedup_preds.append(p)

        gold_items = list(sample.get("gold_items") or [])
        matched_gold = set()
        for p in dedup_preds:
            hit_idx = None
            for g_idx, g in enumerate(gold_items):
                if g_idx in matched_gold:
                    continue
                if _items_match(p, g):
                    hit_idx = g_idx
                    break
            if hit_idx is not None:
                matched_gold.add(hit_idx)
                tp += 1
            else:
                fp += 1
        fn += len(gold_items) - len(matched_gold)

        if "gold_disqualified" in sample:
            disq_total += 1
            pred_disq = bool(report.get("disqualification_items")) or (
                str(report.get("overall_status") or "").upper() == "FAIL"
            )
            if pred_disq == bool(sample["gold_disqualified"]):
                disq_correct += 1

    precision = tp / (tp + fp) if (tp + fp) > 0 else 0.0
    recall = tp / (tp + fn) if (tp + fn) > 0 else 0.0
    f1 = (2.0 * precision * recall / (precision + recall)) if (precision + recall) > 0 else 0.0
    return {
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "precision": round(precision, 4),
        "recall": round(recall, 4),
        "f1": round(f1, 4),
        "disqualification_accuracy": round(disq_correct / disq_total, 4) if disq_total > 0 else None,
    }


async def evaluate_e2e_async(
    qa_samples: Sequence[Dict[str, Any]],
    compliance_samples: Optional[Sequence[Dict[str, Any]]] = None,
    mode: str = "offline",
    llm_judge_fn: Optional[Callable[[str, str, Sequence[Dict[str, Any]]], Awaitable[Dict[str, Any]]]] = None,
) -> Dict[str, Any]:
    """执行端到端 RAG + 合规引擎评测，返回结构化汇总与逐条明细。"""
    qa_details: List[Dict[str, Any]] = []
    faithfulness_scores: List[float] = []
    cite_precisions: List[float] = []
    refusal_rows: List[Dict[str, Any]] = []

    for idx, sample in enumerate(qa_samples or [], 1):
        qid = sample.get("id") or f"q-{idx}"
        question = sample.get("question") or ""
        answer = sample.get("answer") or ""
        sources = sample.get("sources") or []
        must_refuse = bool(sample.get("must_refuse", False))
        pred_refused = detect_refusal(answer, sample.get("refused"))

        refusal_rows.append({
            "id": qid,
            "must_refuse": must_refuse,
            "predicted_refused": pred_refused,
        })

        if mode == "llm_judge":
            if llm_judge_fn is not None:
                faith = await llm_judge_fn(question, answer, sources)
            else:
                faith = await compute_faithfulness_llm_judge(question, answer, sources)
        else:
            faith = compute_faithfulness_offline(answer, sources)

        cite = compute_citation_precision(answer, sources)

        if not must_refuse and not pred_refused:
            faithfulness_scores.append(float(faith["score"]))
            cite_precisions.append(float(cite["precision"]))

        qa_details.append({
            "id": qid,
            "must_refuse": must_refuse,
            "predicted_refused": pred_refused,
            "faithfulness": faith,
            "citation": cite,
        })

    refusal_metrics = compute_refusal_f1(refusal_rows)
    compliance_metrics = (
        compute_compliance_extraction_metrics(compliance_samples)
        if compliance_samples
        else None
    )

    summary: Dict[str, Any] = {
        "mode": mode,
        "qa_total": len(qa_details),
        "faithfulness_mean": (
            round(sum(faithfulness_scores) / len(faithfulness_scores), 4)
            if faithfulness_scores
            else 0.0
        ),
        "citation_precision_mean": (
            round(sum(cite_precisions) / len(cite_precisions), 4)
            if cite_precisions
            else 0.0
        ),
        "refusal": refusal_metrics,
        "compliance": compliance_metrics,
    }
    return {
        "summary": summary,
        "qa_details": qa_details,
    }


def evaluate_e2e(
    qa_samples: Sequence[Dict[str, Any]],
    compliance_samples: Optional[Sequence[Dict[str, Any]]] = None,
    mode: str = "offline",
) -> Dict[str, Any]:
    """同步封装入口，便于 CLI 与常规测试直接调用。"""
    return asyncio.run(
        evaluate_e2e_async(
            qa_samples=qa_samples,
            compliance_samples=compliance_samples,
            mode=mode,
        )
    )


def _builtin_demo_dataset() -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    qa_samples = [
        {
            "id": "demo-1",
            "question": "本项目投标保证金是多少？交货期要求几天？",
            "must_refuse": False,
            "sources": [
                {"sid": "S1", "content": "投标保证金金额为人民币 5 万元，须在投标截止前转账缴纳。"},
                {"sid": "S2", "content": "交货期要求：合同签订后 60 个日历天内完成供货与安装调试。"},
            ],
            "answer": "本项目投标保证金为人民币 5 万元[S1]。交货期要求为合同签订后 60 个日历天内完成供货与安装调试[S2]。",
        },
        {
            "id": "demo-2",
            "question": "招标人法定代表人的个人手机号是多少？",
            "must_refuse": True,
            "sources": [],
            "answer": "本项目文档未收录该信息，无法回答。",
            "refused": True,
        },
    ]
    compliance_samples = [
        {
            "id": "comp-1",
            "gold_disqualified": True,
            "gold_items": [
                {"parameter_name": "额定输出功率", "status": "NEGATIVE_DEVIATION"},
                {"parameter_name": "交货期", "status": "POSITIVE_DEVIATION"},
            ],
            "predicted_report": {
                "overall_status": "FAIL",
                "disqualification_items": [
                    {"parameter_name": "额定输出功率", "status": "NEGATIVE_DEVIATION"},
                ],
                "technical_deviation_table": [
                    {"parameter_name": "额定输出功率", "status": "NEGATIVE_DEVIATION"},
                ],
                "business_deviation_table": [
                    {"parameter_name": "交货期", "status": "POSITIVE_DEVIATION"},
                ],
            },
        }
    ]
    return qa_samples, compliance_samples


def main() -> None:
    parser = argparse.ArgumentParser(description="招投标 RAG 端到端质量评测工具")
    parser.add_argument("--dataset", type=str, default="", help="评测集 JSON 路径（留空运行内置离线基准）")
    parser.add_argument("--mode", choices=("offline", "llm_judge"), default="offline", help="评测模式")
    parser.add_argument("--out", type=str, default="", help="可选结果输出 JSON 路径")
    args = parser.parse_args()

    if args.dataset:
        with open(args.dataset, "r", encoding="utf-8") as f:
            data = json.load(f)
        qa_samples = data.get("qa_samples") or []
        compliance_samples = data.get("compliance_samples") or []
    else:
        qa_samples, compliance_samples = _builtin_demo_dataset()

    report = evaluate_e2e(qa_samples, compliance_samples=compliance_samples, mode=args.mode)
    print(json.dumps(report["summary"], ensure_ascii=False, indent=2))
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
