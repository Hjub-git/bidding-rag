"""问答服务：多轮指代消解 + 混合检索 + Cross-Encoder 精排 + 校准拒答 + 流式生成 + 可观测统计。"""
import asyncio
import json
import logging
import re
import time
from pathlib import Path

from langchain_core.messages import HumanMessage, SystemMessage, AIMessage

from app.core.config import Config
from app.core.llm_utils import create_deepseek_llm, extract_first_json_object
from app.core.logging_config import current_trace_id
from app.core.metrics import (
    RAG_CITATION_OUT_OF_BOUNDS_TOTAL,
    RAG_QA_CACHE_HITS_TOTAL,
    RAG_QA_CACHE_MISSES_TOTAL,
    RAG_QA_CACHE_TOKENS_SAVED_TOTAL,
    RAG_REFUSAL_TOTAL,
    RAG_TTFT_SECONDS,
)
from app.services.qa_cache import qa_cache as default_qa_cache

logger = logging.getLogger("rag_qa")

_PRECISE_PATTERN = re.compile(r"第[一二三四五六七八九十百千\d]+[章节条]")
_CITE_PATTERN = re.compile(r"\[S(\d+)\]")


def _check_citations(answer, valid_sids):
    bad = []
    for num in _CITE_PATTERN.findall(answer or ""):
        sid = "S%d" % int(num)
        if sid not in valid_sids and sid not in bad:
            bad.append(sid)
    return sorted(bad, key=lambda s: int(s[1:]))


def _extract_precise(query):
    return list(dict.fromkeys(_PRECISE_PATTERN.findall(query or "")))


_LIST_HINTS = ("哪些文档", "有什么文档", "文档列表", "哪些文件", "什么文件", "都有啥", "存了啥")
_CHAT_HINTS = ("你好", "您好", "hi", "hello", "谢谢", "多谢", "在吗", "你是谁", "你能做什么")


def _rule_intent(query):
    q = query or ""
    if any(h in q for h in _LIST_HINTS):
        return "list"
    if len(q.strip()) <= 8 and any(h in q.lower() for h in _CHAT_HINTS):
        return "chat"
    return "search"


def _format_history_block(chat_history):
    """抽取最近 N 轮对话历史供多轮指代消解使用（仅取简短摘录，避免冲淡当前问句）。"""
    if not chat_history:
        return ""
    max_msgs = max(0, Config.REWRITE_HISTORY_TURNS * 2)
    if max_msgs == 0:
        return ""
    lines = []
    for msg in chat_history[-max_msgs:]:
        if isinstance(msg, HumanMessage):
            role, content = "用户", str(msg.content or "")
        elif isinstance(msg, AIMessage):
            role, content = "助手", str(msg.content or "")
        elif isinstance(msg, dict):
            r = msg.get("role")
            if r not in ("user", "assistant"):
                continue
            role = "用户" if r == "user" else "助手"
            content = str(msg.get("content") or "")
        else:
            continue
        clean = re.sub(r"\s+", " ", content).strip()[:120]
        if clean:
            lines.append(f"{role}：{clean}")
    if not lines:
        return ""
    return "【最近对话上下文（仅用于消解指代与补全省略主语）】\n" + "\n".join(lines) + "\n\n"


def _parse_bbox(raw_bbox):
    if not raw_bbox:
        return None
    if isinstance(raw_bbox, list):
        return raw_bbox
    if isinstance(raw_bbox, str):
        try:
            val = json.loads(raw_bbox)
            if isinstance(val, list) and len(val) == 4:
                return val
        except Exception:
            return None
    return None


_PROMPT_FILE = Path(__file__).resolve().parent.parent.parent / "prompts" / "qa_prompts.txt"


def _load_prompts():
    with open(_PROMPT_FILE, "r", encoding="utf-8") as f:
        content = f.read()

    sections = {}
    current_section = None
    current_lines = []
    for line in content.split("\n"):
        if line.startswith("=== ") and line.endswith(" ==="):
            if current_section:
                sections[current_section] = "\n".join(current_lines).strip()
            current_section = line[4:-4].strip()
            current_lines = []
        else:
            current_lines.append(line)
    if current_section:
        sections[current_section] = "\n".join(current_lines).strip()
    return sections


_PROMPTS = _load_prompts()


def _init_langfuse():
    """可选 Langfuse 观测：未配置密钥时返回 None，零运行时开销。"""
    if not (Config.LANGFUSE_PUBLIC_KEY and Config.LANGFUSE_SECRET_KEY):
        return None
    try:
        from langfuse import Langfuse

        client = Langfuse(
            public_key=Config.LANGFUSE_PUBLIC_KEY,
            secret_key=Config.LANGFUSE_SECRET_KEY,
            host=Config.LANGFUSE_HOST,
        )
        logger.info("Langfuse LLMOps 观测已启用：%s", Config.LANGFUSE_HOST)
        return client
    except Exception as exc:
        logger.warning("Langfuse 初始化失败，已自动降级关闭：%s", exc)
        return None


class QAService:
    """问答服务：多轮指代消解 → 混合检索+精排 → 校准拒答 → 流式生成。"""

    def __init__(self, rag_service, qa_cache=None):
        self.rag_service = rag_service
        self.llm_stream = create_deepseek_llm(Config.STREAM_TEMPERATURE, streaming=True)
        self.llm_classify = create_deepseek_llm(0.0, streaming=False)
        self.langfuse = _init_langfuse()
        self.qa_cache = qa_cache if qa_cache is not None else default_qa_cache

    def _get_qa_cache(self):
        return getattr(self, "qa_cache", None) or default_qa_cache

    def _get_project_doc_version(self, tender_id) -> str:
        if tender_id is None:
            return "v0"
        getter = getattr(self.rag_service, "get_project_doc_version", None)
        if callable(getter):
            try:
                ver = getter(tender_id)
                if ver:
                    return str(ver)
            except Exception:
                pass
        return "v0"

    # ── 异步主路径（SSE v2）──

    async def execute_stream_async(self, query, chat_history=None, tender_id=None):
        is_single_turn = (not chat_history or len(chat_history) == 0) and (tender_id is not None)
        cache_write_info = None

        if is_single_turn:
            doc_version = self._get_project_doc_version(tender_id)
            cache = self._get_qa_cache()
            cached = cache.get(tender_id, doc_version, query)
            if cached is not None:
                t_hit = time.time()
                RAG_QA_CACHE_HITS_TOTAL.inc()
                tokens_saved = int(cached.get("_tokens_saved") or 0)
                if tokens_saved > 0:
                    RAG_QA_CACHE_TOKENS_SAVED_TOTAL.inc(tokens_saved)

                yield {"type": "status", "text": "命中知识库问答缓存，正在快速输出..."}
                cached_sources = list(cached.get("sources") or [])
                yield {"type": "sources", "items": cached_sources}

                answer_text = str(cached.get("answer") or "")
                seg_size = 24
                for idx in range(0, len(answer_text), seg_size):
                    yield {"type": "token", "text": answer_text[idx : idx + seg_size]}

                latency_ms = int((time.time() - t_hit) * 1000)
                yield {
                    "type": "done",
                    "finish_reason": "stop",
                    "cache_hit": True,
                    "doc_version": doc_version,
                    "stats": {
                        "hit_count": int(cached.get("hit_count") or len(cached_sources)),
                        "refused": False,
                        "answer_len": len(answer_text),
                        "latency_ms": latency_ms,
                        "rewrite_ms": 0,
                        "retrieve_ms": 0,
                        "ttft_ms": latency_ms,
                        "top_score": cached.get("top_score"),
                        "top_rerank_score": cached.get("top_rerank_score"),
                        "low_confidence": bool(cached.get("low_confidence", False)),
                        "prompt_tokens": 0,
                        "completion_tokens": 0,
                        "tokens_saved": tokens_saved,
                        "cache_hit": True,
                        "doc_version": doc_version,
                    },
                }
                return

            RAG_QA_CACHE_MISSES_TOTAL.inc()
            cache_write_info = {
                "tender_id": tender_id,
                "doc_version": doc_version,
                "query": query,
            }

        t_rw = time.time()
        intent, rewritten, rw_tokens = await self._classify_and_rewrite_with_usage(
            query, chat_history=chat_history
        )
        rewrite_ms = int((time.time() - t_rw) * 1000)

        boost_keywords = list(dict.fromkeys(
            _extract_precise(query) + _extract_precise(rewritten)
        ))

        if intent == "chat":
            async for ev in self._stream_chat_async(query, chat_history, tender_id, rewrite_ms, rw_tokens):
                yield ev
            return

        if intent == "list":
            async for ev in self._stream_doc_list_async(chat_history, tender_id):
                yield ev
            return

        async for ev in self._stream_search_async(
            rewritten, boost_keywords, chat_history, tender_id,
            original_query=query, rewrite_ms=rewrite_ms, rw_tokens=rw_tokens,
            cache_write_info=cache_write_info,
        ):
            yield ev

    async def _classify_and_rewrite_async(self, query, chat_history=None):
        """保持与 eval/o2_rewrite_eval.py 100% 兼容的返回签名 ``(intent, rewritten)``。"""
        intent, rewritten, _usage = await self._classify_and_rewrite_with_usage(
            query, chat_history=chat_history
        )
        return intent, rewritten

    async def _classify_and_rewrite_with_usage(self, query, chat_history=None):
        start = time.time()
        intent, rewritten = _rule_intent(query), query
        usage = {"prompt_tokens": 0, "completion_tokens": 0}
        try:
            self._ensure_classify_loop()
            history_block = _format_history_block(chat_history)
            prompt = _PROMPTS["INTENT_AND_REWRITE"].format(
                query=query, history_block=history_block
            )
            response = await self.llm_classify.ainvoke(prompt)
            intent, rewritten = self._parse_intent_rewrite(response.content, query)
            um = getattr(response, "usage_metadata", None) or {}
            usage["prompt_tokens"] = int(um.get("input_tokens") or 0)
            usage["completion_tokens"] = int(um.get("output_tokens") or 0)
        except Exception as e:
            logger.warning("[改写] 失败: %s: %s，降级为原 query", type(e).__name__, e)
            intent, rewritten = _rule_intent(query), query

        # 严格脱敏日志：只记录长度、是否变化与耗时
        logger.info(
            "trace_id=%s [改写] q_len=%d rw_len=%d changed=%s history=%s intent=%s latency_ms=%d",
            current_trace_id.get(), len(query or ""), len(rewritten or ""),
            rewritten != query, bool(chat_history), intent, int((time.time() - start) * 1000),
        )
        return intent, rewritten, usage

    @staticmethod
    def _parse_intent_rewrite(raw, query):
        text = raw if isinstance(raw, str) else ("" if raw is None else str(raw))
        text = text.strip()
        if text.startswith("```"):
            text = text.strip("`").strip()
            if text[:4].lower() == "json":
                text = text[4:].strip()

        obj_text = extract_first_json_object(text)
        if not obj_text:
            raise ValueError("输出里没有 JSON 对象")
        obj = json.loads(obj_text)
        if not isinstance(obj, dict):
            raise ValueError("JSON 不是对象")

        intent = str(obj.get("intent") or "").strip().lower()
        if intent not in ("chat", "list", "search"):
            intent = _rule_intent(query)

        if intent in ("chat", "list"):
            return intent, query

        rw = obj.get("query")
        if not isinstance(rw, str) or not rw.strip():
            raise ValueError("缺少 query 字段或为空")
        rw = rw.strip().strip('"').strip("“”").strip()
        rw = re.sub(r"\s+", " ", rw)
        if not rw:
            raise ValueError("改写结果为空")
        if len(rw) > 200:
            raise ValueError("改写结果过长(%d 字)" % len(rw))
        return intent, rw

    def _ensure_classify_loop(self):
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        if getattr(self, "_classify_loop", None) is not loop:
            self._classify_loop = loop
            self.llm_classify = create_deepseek_llm(0.0, streaming=False)

    async def _classify_intent_async(self, query):
        intent, _rewritten = await self._classify_and_rewrite_async(query)
        return intent

    async def _stream_chat_async(self, query, chat_history, tender_id=None, rewrite_ms=0, rw_tokens=None):
        t_start = time.time()
        yield {"type": "status", "text": "正在回复..."}
        messages = [SystemMessage(content=self._build_system_prompt(tender_id))]
        if chat_history:
            max_messages = Config.MAX_CHAT_HISTORY_TURNS * 2
            for msg in chat_history[-max_messages:]:
                if isinstance(msg, (HumanMessage, AIMessage)):
                    messages.append(msg)
        messages.append(HumanMessage(content=query))

        answer_len = 0
        gen_prompt_tok = 0
        gen_comp_tok = 0
        async for chunk in self.llm_stream.astream(messages):
            um = getattr(chunk, "usage_metadata", None) or {}
            if um:
                gen_prompt_tok = max(gen_prompt_tok, int(um.get("input_tokens") or 0))
                gen_comp_tok = max(gen_comp_tok, int(um.get("output_tokens") or 0))
            if chunk.content:
                answer_len += len(chunk.content)
                yield {"type": "token", "text": chunk.content}

        rw_tokens = rw_tokens or {}
        prompt_tokens = int(rw_tokens.get("prompt_tokens") or 0) + gen_prompt_tok
        completion_tokens = int(rw_tokens.get("completion_tokens") or 0) + gen_comp_tok
        yield {"type": "done", "finish_reason": "stop", "stats": {
            "hit_count": 0, "refused": False, "answer_len": answer_len,
            "latency_ms": int((time.time() - t_start) * 1000),
            "rewrite_ms": rewrite_ms,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
        }}

    async def _stream_doc_list_async(self, chat_history, tender_id=None):
        """按项目严格隔离列出当前招标项目已入库的文档清单。"""
        t_start = time.time()
        if tender_id is None:
            text = "未指定招标项目，无法查询文档列表。"
        else:
            docs = await asyncio.to_thread(self.rag_service.get_all_documents, tender_id)
            if not docs:
                text = "当前招标项目尚未上传已入库的招标文件。"
            else:
                lines = [f"当前项目共已入库 {len(docs)} 份文档："]
                for i, d in enumerate(docs, 1):
                    pages = f"，共 {d['page_count']} 页" if d.get("page_count") else ""
                    chunks = d.get("chunks") or 0
                    lines.append(f"{i}. {d.get('name', '未命名文档')}（{chunks} 个索引片段{pages}）")
                text = "\n".join(lines)
        yield {"type": "token", "text": text}
        yield {"type": "done", "finish_reason": "stop", "stats": {
            "hit_count": 0, "refused": False, "answer_len": len(text),
            "latency_ms": int((time.time() - t_start) * 1000),
        }}

    async def _stream_search_async(
        self, query, boost_keywords, chat_history,
        tender_id=None, original_query=None, rewrite_ms=0, rw_tokens=None,
        cache_write_info=None,
    ):
        t_start = time.time()
        yield {"type": "status", "text": "正在混合检索与精排知识库..."}
        ret_start = time.time()

        # 放入线程池执行 CPU 密集的 Embedding / BM25 / Cross-Encoder，绝不阻塞 FastAPI 事件循环
        results = await asyncio.to_thread(
            self.rag_service.retrieve,
            query, tender_id, Config.FUSED_K, boost_keywords,
        )
        retrieve_ms = int((time.time() - ret_start) * 1000)
        ask_query = original_query or query

        logger.info(
            "trace_id=%s [检索] tender=%s q_len=%d hits=%d retrieve_ms=%d",
            current_trace_id.get(), tender_id, len(query or ""), len(results), retrieve_ms,
        )

        # 启用 PROMPT_K 截断（精排 Top-6 进 LLM，减少噪声与约 40% prompt token）
        prompt_results = results[: Config.PROMPT_K] if results else []

        items = []
        for i, res in enumerate(prompt_results, 1):
            md = res.get("metadata") or {}
            item_obj = {
                "sid": f"S{i}",
                "doc": res.get("source", ""),
                "doc_id": md.get("doc_id"),
                "page": md.get("page_start"),
                "section": md.get("section_no"),
                "is_table": md.get("type") == "table",
                "bbox": _parse_bbox(md.get("bbox")),
                "quote": (res.get("content") or "")[:180],
                "score": round(float(res.get("vector_sim") or 0.0), 4),
            }
            if res.get("bm25_score") is not None:
                item_obj["bm25_score"] = round(float(res["bm25_score"]), 4)
            if "rerank_score" in res:
                item_obj["rerank_score"] = round(float(res["rerank_score"]), 4)
            items.append(item_obj)

        # 判定是否触发拒答：
        # 1) 本项目零命中；或
        # 2) 启用了 Cross-Encoder 精排，且最高精排概率低于校准阈值（解决向量检索恒返回 chunk 无法拒答的痛点）
        has_rerank = bool(items and "rerank_score" in items[0])
        top_rerank = max((it.get("rerank_score", 0.0) for it in items), default=0.0) if has_rerank else None
        top_score = max((it["score"] for it in items), default=0.0)

        should_refuse = (not prompt_results) or (
            Config.RERANK_REFUSAL_THRESHOLD > 0
            and has_rerank
            and top_rerank is not None
            and top_rerank < Config.RERANK_REFUSAL_THRESHOLD
        )

        if should_refuse:
            yield {"type": "sources", "items": []}
            text = "本项目文档未收录该信息，无法回答。"
            refusal_reason = "zero_hits" if not prompt_results else "low_rerank"
            RAG_REFUSAL_TOTAL.labels(reason=refusal_reason).inc()
            reason = "zero_hits" if not prompt_results else f"low_rerank({top_rerank:.4f})"
            logger.info("trace_id=%s [拒答] tender=%s reason=%s refused=1",
                        current_trace_id.get(), tender_id, reason)
            rw_tokens = rw_tokens or {}
            yield {"type": "token", "text": text}
            yield {"type": "done", "finish_reason": "refused", "stats": {
                "hit_count": 0, "refused": True, "answer_len": len(text),
                "latency_ms": int((time.time() - t_start) * 1000),
                "rewrite_ms": rewrite_ms, "retrieve_ms": retrieve_ms,
                "top_score": round(top_score, 4),
                "top_rerank_score": round(top_rerank, 4) if top_rerank is not None else None,
                "prompt_tokens": int(rw_tokens.get("prompt_tokens") or 0),
                "completion_tokens": int(rw_tokens.get("completion_tokens") or 0),
            }}
            return

        yield {"type": "sources", "items": items}

        # 避免仅 BM25 命中（无 vector_sim）时因 top_score==0 误报低置信
        top_is_bm25_only = bool(
            prompt_results
            and prompt_results[0].get("vector_sim") is None
            and float(prompt_results[0].get("bm25_score") or 0.0) > 0.0
        )
        if has_rerank and top_rerank is not None:
            low_confidence = top_rerank < 0.25
        elif top_is_bm25_only:
            low_confidence = False
        else:
            low_confidence = top_score < Config.LOW_CONFIDENCE_THRESHOLD

        # 父子 / 相邻块上下文扩展（防跨块条款或表格截断；放入线程池避免阻塞事件循环）
        def _expand_all():
            blocks = []
            for it, res in zip(items, prompt_results):
                ctx_text = self.rag_service.expand_context(res)
                sec_tag = f"（{it['section']}）" if it.get("section") else ""
                blocks.append(f"[{it['sid']}]{sec_tag} {ctx_text}")
            return "\n\n".join(blocks)

        context = await asyncio.to_thread(_expand_all)

        messages = [SystemMessage(content=self._build_system_prompt(tender_id))]
        if chat_history:
            max_messages = Config.MAX_CHAT_HISTORY_TURNS * 2
            for msg in chat_history[-max_messages:]:
                if isinstance(msg, (HumanMessage, AIMessage)):
                    messages.append(msg)
        messages.append(HumanMessage(
            content=_PROMPTS["USER"].format(context=context, query=ask_query)
        ))

        yield {"type": "status", "text": "正在生成回答..."}
        chunk_count = 0
        answer_len = 0
        ttft_ms = 0
        gen_start = time.time()
        answer_parts = []
        gen_prompt_tok = 0
        gen_comp_tok = 0

        async for chunk in self.llm_stream.astream(messages):
            um = getattr(chunk, "usage_metadata", None) or {}
            if um:
                gen_prompt_tok = max(gen_prompt_tok, int(um.get("input_tokens") or 0))
                gen_comp_tok = max(gen_comp_tok, int(um.get("output_tokens") or 0))
            if chunk.content:
                chunk_count += 1
                if chunk_count == 1:
                    ttft_sec = time.time() - gen_start
                    ttft_ms = int(ttft_sec * 1000)
                    RAG_TTFT_SECONDS.observe(ttft_sec)
                    logger.info("trace_id=%s [生成] ttft_ms=%d", current_trace_id.get(), ttft_ms)
                answer_len += len(chunk.content)
                answer_parts.append(chunk.content)
                yield {"type": "token", "text": chunk.content}

        gen_ms = int((time.time() - gen_start) * 1000)
        logger.info("trace_id=%s [生成] chunks=%d answer_len=%d gen_ms=%d",
                    current_trace_id.get(), chunk_count, answer_len, gen_ms)

        valid_sids = {it["sid"] for it in items}
        invalid_cite = _check_citations("".join(answer_parts), valid_sids)
        if invalid_cite:
            RAG_CITATION_OUT_OF_BOUNDS_TOTAL.inc()
            logger.warning(
                "[引用] invalid_cite trace_id=%s tender_id=%s hit=%d 越界=%s",
                current_trace_id.get(), tender_id, len(prompt_results), ",".join(invalid_cite),
            )

        rw_tokens = rw_tokens or {}
        total_prompt_tokens = int(rw_tokens.get("prompt_tokens") or 0) + gen_prompt_tok
        total_completion_tokens = int(rw_tokens.get("completion_tokens") or 0) + gen_comp_tok
        total_ms = int((time.time() - t_start) * 1000)

        self._report_langfuse(
            trace_id=current_trace_id.get(), tender_id=tender_id,
            hit_count=len(prompt_results), rewrite_ms=rewrite_ms,
            retrieve_ms=retrieve_ms, ttft_ms=ttft_ms, total_ms=total_ms,
            prompt_tokens=total_prompt_tokens, completion_tokens=total_completion_tokens,
            top_rerank=top_rerank, invalid_cite=invalid_cite,
        )

        answer_text = "".join(answer_parts)
        if cache_write_info is not None and answer_text:
            self._get_qa_cache().set(
                cache_write_info["tender_id"],
                cache_write_info["doc_version"],
                cache_write_info["query"],
                {
                    "answer": answer_text,
                    "sources": items,
                    "doc_version": cache_write_info["doc_version"],
                    "prompt_tokens": total_prompt_tokens,
                    "completion_tokens": total_completion_tokens,
                    "hit_count": len(prompt_results),
                    "top_score": round(top_score, 4),
                    "top_rerank_score": round(top_rerank, 4) if top_rerank is not None else None,
                    "low_confidence": low_confidence,
                },
            )

        done_stats = {
            "hit_count": len(prompt_results),
            "refused": False,
            "answer_len": answer_len,
            "latency_ms": total_ms,
            "rewrite_ms": rewrite_ms,
            "retrieve_ms": retrieve_ms,
            "ttft_ms": ttft_ms,
            "top_score": round(top_score, 4),
            "top_rerank_score": round(top_rerank, 4) if top_rerank is not None else None,
            "low_confidence": low_confidence,
            "invalid_cite": invalid_cite,
            "prompt_tokens": total_prompt_tokens,
            "completion_tokens": total_completion_tokens,
            "cache_hit": False,
        }
        done_event = {"type": "done", "finish_reason": "stop", "cache_hit": False, "stats": done_stats}
        if cache_write_info is not None:
            done_stats["doc_version"] = cache_write_info["doc_version"]
            done_event["doc_version"] = cache_write_info["doc_version"]
        yield done_event

    def _report_langfuse(self, **kwargs):
        if self.langfuse is None:
            return
        try:
            self.langfuse.trace(
                id=kwargs.get("trace_id") or None,
                name="bidding-rag-qa",
                metadata=kwargs,
            )
        except Exception:
            pass

    def _build_system_prompt(self, tender_id=None):
        return _PROMPTS["SYSTEM"].format(
            doc_list="（当前项目文档清单已按项目严格隔离，仅基于本项目文档作答。）"
        )
