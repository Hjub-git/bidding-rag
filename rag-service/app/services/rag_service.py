"""RAG 核心服务：文档解析、结构化切片、双存储引擎（Qdrant / Chroma）、混合检索与 Cross-Encoder 精排。"""
import hashlib
import json
import logging
import os
import re
import sqlite3
import tempfile
import threading
import time
import uuid
from collections import OrderedDict
from typing import List, Optional

import jieba
from rank_bm25 import BM25Okapi

from app.core.config import Config

# 必须在导入 HuggingFace 相关库之前设置镜像端点
os.environ.setdefault("HF_ENDPOINT", Config.HF_ENDPOINT)
os.environ.setdefault("ANONYMIZED_TELEMETRY", "False")

from langchain_chroma import Chroma
from langchain_huggingface import HuggingFaceEmbeddings
from langchain_text_splitters import RecursiveCharacterTextSplitter

from app.parsers.document_parser import extract_blocks
from app.services.reranker import CrossEncoderReranker
from app.core.metrics import RAG_RETRIEVAL_DURATION, RAG_RETRIEVAL_TOTAL

logger = logging.getLogger("rag_qa")

# 章节识别与索引版本
_HEADING_RE = re.compile(r"第[一二三四五六七八九十百千\d]+[章节篇]")
CHUNKER_VERSION = "c2"
INDEX_VERSION = "rag_v3"


def _split_markdown_table(table_md: str, max_chars: int):
    """大表格按行切分，并在每个子块自动重复表头（header + sep），防止跨块丢列含义。"""
    if len(table_md) <= max_chars:
        return [table_md]
    lines = [ln for ln in table_md.split("\n") if ln.strip()]
    if len(lines) <= 2:
        return [table_md]
    header = lines[0] + "\n" + lines[1]
    body = lines[2:]
    chunks = []
    cur = [header]
    cur_len = len(header)
    for row in body:
        if cur_len + len(row) + 1 > max_chars and len(cur) > 1:
            chunks.append("\n".join(cur))
            cur = [header, row]
            cur_len = len(header) + len(row) + 1
        else:
            cur.append(row)
            cur_len += len(row) + 1
    if len(cur) > 1 or not chunks:
        chunks.append("\n".join(cur))
    return chunks


class RAGService:
    """RAG 核心服务：嵌入模型、向量存储（Chroma / Qdrant）、混合检索与精排。"""

    def __init__(self, reranker: CrossEncoderReranker = None):
        Config.assert_retrieval_source_allowed()
        Config.validate()

        # 线程安全锁：保护 doc_chunk_map、BM25 分片、LRU 缓存与文档写入
        self._lock = threading.RLock()

        # 初始化嵌入模型（显式开启 L2 归一化，使 Chroma L2 距离与余弦相似度精确对齐：1 - sqL2/2 = cos）
        logger.info("正在加载嵌入模型 %s ...", Config.EMBEDDING_MODEL)
        self.embeddings = HuggingFaceEmbeddings(
            model_name=Config.EMBEDDING_MODEL,
            encode_kwargs={"normalize_embeddings": True},
        )
        logger.info("嵌入模型加载完成")

        # 二阶段 Cross-Encoder 精排器（优雅降级：关闭或无模型时回退一阶段 RSF）
        self.reranker = reranker if reranker is not None else CrossEncoderReranker()

        # 初始化文本分割器
        self.text_splitter = RecursiveCharacterTextSplitter(
            chunk_size=Config.CHUNK_SIZE,
            chunk_overlap=Config.CHUNK_OVERLAP,
        )

        # 存储引擎选择：Qdrant（生产推荐）或 Chroma（本地/离线兼容）
        self.store_backend = "chroma"
        self.qdrant_store = None
        self.vector_db = None

        if Config.VECTOR_STORE == "qdrant" and Config.QDRANT_URL:
            from app.storage.qdrant_store import QdrantHybridStore

            logger.info("启用 Qdrant 混合存储后端：%s (collection=%s)",
                        Config.QDRANT_URL, Config.QDRANT_COLLECTION)
            self.qdrant_store = QdrantHybridStore(
                url=Config.QDRANT_URL,
                collection_name=Config.QDRANT_COLLECTION,
                embeddings=self.embeddings,
                api_key=Config.QDRANT_API_KEY,
            )
            self.store_backend = "qdrant"
        else:
            self.vector_db = self._open_vector_db()
            self._ensure_vector_db_healthy()

        # 文档与块 ID 映射（Chroma 模式持久化到本地 JSON；Qdrant 模式仅作轻量缓存/回退）
        self._map_file = os.path.join(Config.VECTOR_DB_PATH, "doc_chunk_map.json")
        self.doc_chunk_map = self._load_map() if self.store_backend == "chroma" else {}

        # BM25 关键词索引（仅 Chroma 模式使用；Qdrant 模式原生使用稀疏向量索引）
        self.bm25_index = None
        self._bm25_texts = []
        self._bm25_metadatas = []
        self.bm25 = {}
        self.bm25_text = {}
        self.bm25_meta = {}
        # 同文档块快速查找表：(tender_id, doc_id, chunk_index) -> (text, meta)，用于父子/邻块扩展
        self._chunk_lookup = {}

        if self.store_backend == "chroma":
            self._build_bm25_index()

        # 检索结果缓存（LRU）
        self._retrieve_cache = OrderedDict()

        # 项目级文档版本注册表（用于 doc_version 一致性问答缓存自动失效）
        self._project_doc_versions = {}
        self._project_doc_version_seq = {}

    # ── 生命周期与健康检查 ──

    def health_check(self):
        if self.store_backend == "qdrant" and self.qdrant_store is not None:
            return self.qdrant_store.health_check()
        return self._vector_db_probe()

    def close(self):
        """优雅关闭向量存储客户端（供 FastAPI lifespan SIGTERM 与 /api/shutdown 共用）。"""
        with self._lock:
            if self.store_backend == "qdrant" and self.qdrant_store is not None:
                self.qdrant_store.close()
                logger.info("[SHUTDOWN] Qdrant 客户端已关闭")
                return
            if self.vector_db is not None:
                try:
                    self._ensure_vector_db_healthy()
                except Exception as exc:
                    logger.warning("[SHUTDOWN] Chroma 退出前探针异常：%s", exc)
                try:
                    self.vector_db._client.close()
                    logger.info("[SHUTDOWN] Chroma 客户端已优雅 close()")
                except Exception as exc:
                    logger.warning("[SHUTDOWN] Chroma close() 异常（忽略）：%s: %s",
                                   type(exc).__name__, exc)

    # ── 文档-块映射持久化（Chroma 模式）──

    def _load_map(self):
        if not os.path.exists(self._map_file):
            return {}
        try:
            with open(self._map_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                raise ValueError(f"顶层应为 dict，实际是 {type(data).__name__}")
            return data
        except Exception as exc:
            logger.warning("doc_chunk_map.json 不可用（%s: %s），改从向量库 metadata 重建",
                           type(exc).__name__, exc)
            return self._rebuild_map_from_db()

    def _rebuild_map_from_db(self):
        try:
            data = self.vector_db.get(include=["metadatas"])
        except Exception as exc:
            logger.warning("重建 doc_chunk_map 失败（%s: %s），按空映射启动", type(exc).__name__, exc)
            return {}
        rows = {}
        for cid, meta in zip(data["ids"], data.get("metadatas") or []):
            meta = meta or {}
            doc_id = meta.get("doc_id")
            key = str(doc_id) if doc_id is not None else (meta.get("source") or cid)
            bucket = rows.setdefault(key, {"info": {
                "ids": [], "size": 0,
                "name": meta.get("source") or key,
                "doc_id": doc_id,
                "tender_id": meta.get("tender_id"),
                "page_count": meta.get("page_count"),
            }, "items": []})
            bucket["items"].append((meta.get("chunk_index") or 0, cid))
        rebuilt = {}
        for key, bucket in rows.items():
            bucket["items"].sort(key=lambda x: x[0])
            bucket["info"]["ids"] = [cid for _, cid in bucket["items"]]
            rebuilt[key] = bucket["info"]
        logger.warning("已从向量库 metadata 重建 doc_chunk_map：%d 个文档 / %d 个片段",
                       len(rebuilt), len(data["ids"]))
        try:
            self.doc_chunk_map = rebuilt
            self._save_map()
        except Exception:
            pass
        return rebuilt

    def _save_map(self):
        """原子写文档-块映射：线程唯一 .tmp → fsync → os.replace。"""
        os.makedirs(os.path.dirname(self._map_file), exist_ok=True)
        tmp = f"{self._map_file}.{os.getpid()}.{threading.get_ident()}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.doc_chunk_map, f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self._map_file)

    # ── Chroma 向量库健康 / HNSW 自愈 ──

    _HNSW_INDEX_FILES = (
        "index_metadata.pickle", "data_level0.bin", "header.bin",
        "length.bin", "link_lists.bin",
    )

    def _open_vector_db(self):
        return Chroma(
            persist_directory=Config.VECTOR_DB_PATH,
            embedding_function=self.embeddings,
        )

    def _vector_db_probe(self):
        try:
            n = self.vector_db._collection.count()
        except Exception as exc:
            return False, f"{type(exc).__name__}: {exc}"
        try:
            self.vector_db.get(limit=1)
            if n > 0:
                self.vector_db.similarity_search_with_score("健康检查", k=1)
        except Exception as exc:
            return False, f"{type(exc).__name__}: {exc}"
        return True, ""

    def _wal_is_replayable(self):
        db = os.path.join(Config.VECTOR_DB_PATH, "chroma.sqlite3")
        if not os.path.exists(db):
            return True
        try:
            conn = sqlite3.connect(db, timeout=5)
            try:
                q = conn.execute("SELECT COUNT(*) FROM embeddings_queue").fetchone()[0]
                e = conn.execute("SELECT COUNT(*) FROM embeddings").fetchone()[0]
            finally:
                conn.close()
        except Exception as exc:
            logger.warning("读不到 WAL 状态（%s: %s），按不可重放处理", type(exc).__name__, exc)
            return False
        if e <= 0:
            return True
        return q >= e

    def _hnsw_files(self):
        root = Config.VECTOR_DB_PATH
        found = []
        try:
            entries = os.listdir(root)
        except OSError:
            return found
        for name in entries:
            if name.startswith("_"):
                continue
            seg_dir = os.path.join(root, name)
            if not os.path.isdir(seg_dir):
                continue
            for fname in self._HNSW_INDEX_FILES:
                fpath = os.path.join(seg_dir, fname)
                if os.path.isfile(fpath):
                    found.append(fpath)
        return found

    def _quarantine_hnsw_files(self):
        dest = os.path.join(Config.VECTOR_DB_PATH, "_hnsw_broken", time.strftime("%Y%m%d-%H%M%S"))
        moved = []
        for fpath in self._hnsw_files():
            seg = os.path.basename(os.path.dirname(fpath))
            target = os.path.join(dest, f"{seg}__{os.path.basename(fpath)}")
            try:
                os.makedirs(dest, exist_ok=True)
                os.replace(fpath, target)
                moved.append(target)
            except OSError:
                logger.warning("隔离坏索引文件失败（跳过）：%s", fpath)
        return dest, moved

    def _ensure_vector_db_healthy(self, force=False):
        if self.store_backend != "chroma":
            return
        if not force:
            ok, _err = self._vector_db_probe()
            if ok:
                return
        else:
            _err = "调用方已遇到 HNSW 异常"
        logger.warning("检测到向量库不可读（%s），判定 HNSW 索引损坏", _err)
        if not self._wal_is_replayable():
            raise RuntimeError(
                "HNSW 索引损坏，且向量已无法从 chroma.sqlite3 重放"
                "（embeddings_queue 被 compaction 裁剪过），已拒绝自动重建；"
                f"请重新 ingest 受影响的文档。原始报错：{_err}"
            )
        try:
            self.vector_db._client.close()
        except Exception:
            pass
        dest, moved = self._quarantine_hnsw_files()
        self.vector_db = self._open_vector_db()
        ok, err2 = self._vector_db_probe()
        logger.warning("HNSW 索引已从 sqlite 重建（原因：%s）；隔离 %d 个坏文件到 %s；可用=%s",
                       _err, len(moved), dest, ok)
        if not ok:
            raise RuntimeError(f"向量库自愈失败，重建后仍不可读：{err2}")

    # ── 缓存管理（线程安全）──

    def _clear_cache(self):
        with self._lock:
            self._retrieve_cache.clear()

    def _cache_get(self, key):
        if not Config.RETRIEVE_CACHE_ENABLED:
            return None
        with self._lock:
            if key in self._retrieve_cache:
                self._retrieve_cache.move_to_end(key)
                return self._retrieve_cache[key]
            return None

    def _cache_set(self, key, value):
        if not Config.RETRIEVE_CACHE_ENABLED:
            return
        with self._lock:
            if key in self._retrieve_cache:
                self._retrieve_cache.move_to_end(key)
            self._retrieve_cache[key] = value
            while len(self._retrieve_cache) > Config.RETRIEVE_CACHE_MAX_SIZE:
                self._retrieve_cache.popitem(last=False)

    # ── BM25 索引管理（Chroma 模式）──

    @staticmethod
    def _tokenize(text):
        return list(jieba.cut(text or ""))

    @staticmethod
    def _bm25_doc_text(text, meta):
        """将 section_no 与表格标记拼入 BM25 分词文本（修复旧版 section_no 未进 BM25 缺陷）。"""
        sec = (meta or {}).get("section_no")
        if sec and sec not in (text or ""):
            return f"{sec} {text}"
        return text or ""

    def _build_bm25_index(self):
        """从 ChromaDB 读取文档，构建按项目分片的 BM25 索引与邻块查找表。

        优化：生产 v2 模式下跳过全局 BM25Okapi 分词（仅 v1 基线模式构建），节省 ~50% 启动耗时与内存。
        """
        try:
            data = self.vector_db.get(include=["documents", "metadatas"])
        except Exception as exc:
            logger.error("读取向量库失败（%s: %s），尝试重建 HNSW 后重试", type(exc).__name__, exc)
            try:
                self._ensure_vector_db_healthy(force=True)
                data = self.vector_db.get(include=["documents", "metadatas"])
            except Exception as exc2:
                raise RuntimeError(
                    f"向量库读取失败，HNSW 索引损坏且自愈未成功：{type(exc2).__name__}: {exc2}"
                ) from exc2

        if data["ids"]:
            self._bm25_texts = data["documents"]
            self._bm25_metadatas = data["metadatas"]

            if Config.RETRIEVAL_SOURCE == "v1":
                tokenized = [self._tokenize(text) for text in self._bm25_texts]
                self.bm25_index = BM25Okapi(tokenized)
                logger.info("全局 BM25 索引已构建（v1 模式），共 %d 个片段", len(self._bm25_texts))
            else:
                self.bm25_index = None

            shards = {}
            lookup = {}
            for text, meta in zip(self._bm25_texts, self._bm25_metadatas):
                meta = meta or {}
                tid = meta.get("tender_id")
                if tid is None:
                    continue
                shards.setdefault(tid, ([], [], []))
                shards[tid][0].append(text)
                shards[tid][1].append(meta)
                shards[tid][2].append(self._bm25_doc_text(text, meta))

                did = meta.get("doc_id")
                cidx = meta.get("chunk_index")
                if did is not None and cidx is not None:
                    lookup[(tid, did, int(cidx))] = (text, meta)

            self.bm25 = {}
            self.bm25_text = {}
            self.bm25_meta = {}
            for tid, (texts, metas, idx_texts) in shards.items():
                self.bm25[tid] = BM25Okapi([self._tokenize(t) for t in idx_texts])
                self.bm25_text[tid] = texts
                self.bm25_meta[tid] = metas
            self._chunk_lookup = lookup

            if shards:
                logger.info("BM25 分片已构建：%d 个项目（%s），共 %d 个片段",
                            len(shards), ", ".join(str(k) for k in sorted(shards)),
                            sum(len(v[0]) for v in shards.values()))
            else:
                logger.warning("BM25 无任何 tender_id 分片，生产检索将返回空，直到重新 ingest")
        else:
            self.bm25_index = None
            self._bm25_texts = []
            self._bm25_metadatas = []
            self.bm25 = {}
            self.bm25_text = {}
            self.bm25_meta = {}
            self._chunk_lookup = {}
            logger.info("BM25 索引为空（知识库无数据）")

    def _rebuild_bm25(self):
        with self._lock:
            if self.store_backend == "chroma":
                self._build_bm25_index()
            self._clear_cache()

    # ── 父子 / 相邻块上下文扩展 ──

    def expand_context(self, item: dict, window: int = None) -> str:
        """为命中块拼接同文档、同章节的相邻块（防止关键条款或跨页表格在切点断章取义）。"""
        if window is None:
            window = Config.NEIGHBOR_WINDOW
        base_text = item.get("content") or ""
        if window <= 0:
            return base_text

        meta = item.get("metadata") or {}
        tid = meta.get("tender_id")
        did = meta.get("doc_id")
        cidx = meta.get("chunk_index")
        sec = meta.get("section_no")
        if tid is None or did is None or cidx is None:
            return base_text

        cidx = int(cidx)
        wanted = [i for i in range(max(0, cidx - window), cidx + window + 1) if i != cidx]
        if not wanted:
            return base_text

        neighbors = {}
        if self.store_backend == "qdrant" and self.qdrant_store is not None:
            try:
                raw = self.qdrant_store.get_neighbors(tid, did, wanted)
                for idx, pl in raw.items():
                    neighbors[idx] = (pl.get("content") or "", pl)
            except Exception:
                return base_text
        else:
            with self._lock:
                for idx in wanted:
                    hit = self._chunk_lookup.get((tid, did, idx))
                    if hit is not None:
                        neighbors[idx] = hit

        # 按序号组装，只拼接同章节的邻块，避免串入无关章节，且控制总长度 <= 1800 字
        parts = []
        for idx in sorted(list(neighbors.keys()) + [cidx]):
            if idx == cidx:
                parts.append(base_text)
                continue
            ntext, nmeta = neighbors[idx]
            if sec and nmeta.get("section_no") and nmeta.get("section_no") != sec:
                continue
            # 去掉与主块重叠的前后缀，避免重复 token
            if ntext and ntext not in base_text:
                parts.append(ntext)
        merged = "\n".join(parts)
        return merged[:1800] if len(merged) > 1800 else merged

    # ── 混合检索 + Cross-Encoder 精排 ──

    def retrieve(self, query, tender_id=None, k=None, boost_keywords=None, use_rerank=None, doc_id=None):
        """混合检索 + 可选二阶段 Cross-Encoder 精排（支持 tender_id 与 doc_id 双层隔离检索）。"""
        t0 = time.perf_counter()
        try:
            res = self._do_retrieve(query, tender_id=tender_id, k=k, boost_keywords=boost_keywords, use_rerank=use_rerank, doc_id=doc_id)
            RAG_RETRIEVAL_DURATION.labels(status="success").observe(time.perf_counter() - t0)
            RAG_RETRIEVAL_TOTAL.labels(status="success").inc()
            return res
        except Exception:
            RAG_RETRIEVAL_DURATION.labels(status="error").observe(time.perf_counter() - t0)
            RAG_RETRIEVAL_TOTAL.labels(status="error").inc()
            raise

    def _do_retrieve(self, query, tender_id=None, k=None, boost_keywords=None, use_rerank=None, doc_id=None):
        if k is None:
            k = Config.TOP_K

        source = Config.RETRIEVAL_SOURCE

        if source == "v1":
            if not getattr(self, "_warned_v1", False):
                logger.warning("[检索] RAG_RETRIEVAL_SOURCE=v1：走全局基线路径，项目隔离不生效")
                self._warned_v1 = True
        elif tender_id is not None:
            return self._retrieve_scoped(query, tender_id, k, boost_keywords, use_rerank=use_rerank, doc_id=doc_id)
        else:
            raise ValueError(
                "tender_id 必填：禁止全库检索。（复现历史基线请显式设 RAG_RETRIEVAL_SOURCE=v1）"
            )

        # v1 基线兼容路径（仅离线评测复现用）
        cache_key = ("v1", query, k, tuple(boost_keywords or []))
        cached = self._cache_get(cache_key)
        if cached is not None:
            return cached

        semantic_k = k * 2
        semantic_docs = self.vector_db.similarity_search(query, k=semantic_k)

        bm25_results = []
        if self.bm25_index is not None:
            bm25_scores = self.bm25_index.get_scores(self._tokenize(query))
            sorted_indices = sorted(range(len(bm25_scores)), key=lambda i: bm25_scores[i], reverse=True)
            for idx in sorted_indices[:semantic_k]:
                if bm25_scores[idx] > 0:
                    bm25_results.append({
                        "content": self._bm25_texts[idx],
                        "source": self._bm25_metadatas[idx].get("source", "未知文档"),
                    })

        fused = self._rrf_fusion(semantic_docs, bm25_results, k)
        self._cache_set(cache_key, fused)
        return fused

    def _rrf_fusion(self, semantic_docs, bm25_docs, k):
        def _make_key(content):
            return content.strip()[:200]

        rrf_scores = {}
        content_store = {}
        for rank, doc in enumerate(semantic_docs, 1):
            key = _make_key(doc.page_content)
            rrf_scores[key] = rrf_scores.get(key, 0) + 1.0 / (Config.RRF_K + rank)
            content_store.setdefault(key, {
                "content": doc.page_content,
                "source": doc.metadata.get("source", "未知文档"),
            })
        for rank, doc in enumerate(bm25_docs, 1):
            key = _make_key(doc["content"])
            rrf_scores[key] = rrf_scores.get(key, 0) + 1.0 / (Config.RRF_K + rank)
            content_store.setdefault(key, doc)

        sorted_keys = sorted(rrf_scores, key=rrf_scores.get, reverse=True)[:k]
        return [content_store[key] for key in sorted_keys]

    def _retrieve_scoped(self, query, tender_id, k, boost_keywords, use_rerank=None, doc_id=None):
        """生产路径：四层项目隔离混合检索（Dense + Sparse/BM25 → 加权 RRF 融合 → Cross-Encoder 精排）。"""
        do_rerank = Config.RERANK_ENABLED if use_rerank is None else bool(use_rerank)
        cache_key = (
            "scoped", self.store_backend, tender_id, doc_id, query, k,
            Config.FUSION_ALPHA, Config.RRF_K, tuple(boost_keywords or []), do_rerank,
        )
        cached = self._cache_get(cache_key)
        if cached is not None:
            return cached

        cand = max(Config.RETRIEVE_CANDIDATES, k)

        if self.store_backend == "qdrant" and self.qdrant_store is not None:
            vector_scored, bm25_scored = self.qdrant_store.search_hybrid(
                query, tender_id=tender_id, limit=cand, doc_id=doc_id
            )
            if boost_keywords and bm25_scored:
                max_b = max(x["bm25_score"] for x in bm25_scored)
                for item in bm25_scored:
                    if any(kw in item["content"] for kw in boost_keywords):
                        item["bm25_score"] = max(item["bm25_score"], max_b * 1.15)
                bm25_scored.sort(key=lambda x: x["bm25_score"], reverse=True)
            if not vector_scored and not bm25_scored:
                self._cache_set(cache_key, [])
                return []
        else:
            # Chroma 向量腿（内部 where 硬过滤，支持 doc_id 双层过滤）
            chroma_filter = {"tender_id": tender_id}
            if doc_id is not None:
                chroma_filter = {"$and": [{"tender_id": tender_id}, {"doc_id": doc_id}]}
            hits = self.vector_db.similarity_search_with_score(
                query, k=cand, filter=chroma_filter
            )
            vector_scored = []
            for doc, dist in hits:
                vector_sim = max(0.0, min(1.0, 1.0 - float(dist) / 2.0))
                vector_scored.append({
                    "content": doc.page_content,
                    "source": doc.metadata.get("source", "未知文档"),
                    "metadata": doc.metadata,
                    "vector_sim": vector_sim,
                })

            if not hits:
                logger.warning("tender=%s doc=%s 无向量命中：项目没有已入库 chunk，或 chunk 缺 tender_id/doc_id",
                               tender_id, doc_id)
                self._cache_set(cache_key, [])
                return []

            # BM25 分片腿（线程安全快照，严格 doc_id 过滤，拒绝 chunk_doc_id is None 误放行）
            bm25_scored = []
            with self._lock:
                index = self.bm25.get(tender_id)
                texts = self.bm25_text.get(tender_id)
                metas = self.bm25_meta.get(tender_id)

            if index is not None and texts is not None:
                bm25_scores = index.get_scores(self._tokenize(query))
                if boost_keywords:
                    match_indices = [i for i, t in enumerate(texts) if any(kw in t for kw in boost_keywords)]
                    if 0 < len(match_indices) <= 20:
                        max_score = max(bm25_scores) if len(bm25_scores) else 1.0
                        for i in match_indices:
                            bm25_scores[i] = max(bm25_scores[i], max_score)

                order = sorted(range(len(bm25_scores)), key=lambda i: bm25_scores[i], reverse=True)
                for i in order:
                    if len(bm25_scored) >= cand:
                        break
                    if bm25_scores[i] <= 0:
                        continue
                    m = metas[i] or {}
                    if doc_id is not None:
                        chunk_doc_id = m.get("doc_id")
                        if chunk_doc_id is None or str(chunk_doc_id) != str(doc_id):
                            continue
                    bm25_scored.append({
                        "content": texts[i],
                        "source": m.get("source", "未知文档"),
                        "metadata": m,
                        "bm25_score": float(bm25_scores[i]),
                    })

        # 一阶段加权 RRF 融合（消除 z-score 单腿零值错位，保留真实 vector_sim 与 bm25_score）
        rerank_pool_k = max(k, Config.RERANK_CANDIDATES) if do_rerank else k
        fused = self._weighted_rrf_fusion(vector_scored, bm25_scored, rerank_pool_k)

        # 二阶段 Cross-Encoder 精排（若启用且模型可用）
        if do_rerank and self.reranker is not None:
            fused = self.reranker.rerank(query, fused, top_k=k)
        else:
            fused = fused[:k]

        self._cache_set(cache_key, fused)
        return fused

    def _weighted_rrf_fusion(self, vector_scored, bm25_scored, k, alpha=None, rrf_k=None):
        """加权倒数排名融合（Weighted RRF）：对单腿零值免疫，同时保留真实 vector_sim 与 bm25_score。"""
        if alpha is None:
            alpha = Config.FUSION_ALPHA
        if rrf_k is None:
            rrf_k = Config.RRF_K

        def _key(item):
            meta = item.get("metadata") or {}
            if meta.get("doc_id") is not None and meta.get("chunk_index") is not None:
                return f"{meta.get('doc_id')}#{meta.get('chunk_index')}"
            return (item.get("content") or "").strip()[:200]

        scores = {}
        store = {}

        # 按各自腿得分降序排名后再应用 RRF，避免调用方传入未排序列表
        vec_sorted = sorted(
            vector_scored or [],
            key=lambda x: float(x.get("vector_sim") or 0.0),
            reverse=True,
        )
        for rank, item in enumerate(vec_sorted, 1):
            key = _key(item)
            scores[key] = scores.get(key, 0.0) + alpha / (rrf_k + rank)
            if key not in store:
                store[key] = dict(item)
            elif item.get("vector_sim") is not None:
                store[key]["vector_sim"] = float(item["vector_sim"])

        bm25_sorted = sorted(
            bm25_scored or [],
            key=lambda x: float(x.get("bm25_score") or 0.0),
            reverse=True,
        )
        for rank, item in enumerate(bm25_sorted, 1):
            key = _key(item)
            scores[key] = scores.get(key, 0.0) + (1.0 - alpha) / (rrf_k + rank)
            if key not in store:
                entry = dict(item)
                entry.setdefault("bm25_score", float(item.get("bm25_score") or 0.0))
                store[key] = entry
            else:
                if item.get("bm25_score") is not None:
                    store[key]["bm25_score"] = float(item["bm25_score"])
                if store[key].get("vector_sim") is None and item.get("vector_sim") is not None:
                    store[key]["vector_sim"] = float(item["vector_sim"])

        ordered = sorted(scores, key=scores.get, reverse=True)[:k]

        out = []
        for key in ordered:
            item = dict(store[key])
            item["fusion_score"] = float(scores[key])
            out.append(item)
        return out

    def _rsf_fusion(self, vector_scored, bm25_scored, k, alpha=None):
        """兼容旧调用名的加权 RRF 融合入口。"""
        return self._weighted_rrf_fusion(vector_scored, bm25_scored, k, alpha=alpha)

    # ── 结构化块合并与切分 ──

    def _chunk_blocks(self, blocks, name, doc_id, tender_id):
        """智能切片：
        - 表格块：保持完整，超长表格按行切并重复表头；
        - 碎片短段落（如 DOCX 逐段）：按同章节/同页合并至 CHUNK_SIZE 再切分，根治 77% < 50 字碎片问题；
        - 单块大文本（如 txt/整页 PDF）：直接走 RecursiveCharacterTextSplitter，完全兼容现有测试契约。
        """
        merged_units = []
        section_no = None
        buf_texts = []
        buf_page = None
        buf_page_count = None
        buf_section = None
        buf_bbox = None

        def _flush_buf():
            nonlocal buf_texts, buf_page, buf_page_count, buf_section, buf_bbox
            if not buf_texts:
                return
            merged_units.append({
                "text": "\n".join(buf_texts),
                "page": buf_page,
                "page_count": buf_page_count,
                "section_no": buf_section,
                "is_table": False,
                "bbox": buf_bbox,
            })
            buf_texts = []
            buf_page = None
            buf_page_count = None
            buf_section = None
            buf_bbox = None

        for block in blocks:
            text = (block.get("text") or "").strip()
            if not text:
                continue
            m = _HEADING_RE.search(text)
            new_sec = m.group() if m else (block.get("section_hint") or section_no)
            is_table = bool(block.get("is_table"))
            is_heading = bool(block.get("is_heading"))
            page = block.get("page")
            page_count = block.get("page_count")
            bbox = block.get("bbox")

            if is_table:
                _flush_buf()
                if m:
                    section_no = m.group()
                merged_units.append({
                    "text": text,
                    "page": page,
                    "page_count": page_count,
                    "section_no": new_sec,
                    "is_table": True,
                    "bbox": bbox,
                })
                continue

            # 遇到新章节标题、换页、或缓存已达 CHUNK_SIZE 时落盘前一批短段落
            cur_len = sum(len(t) for t in buf_texts) + max(0, len(buf_texts) - 1)
            sec_changed = (m is not None and new_sec != buf_section and buf_texts)
            page_changed = (buf_texts and page != buf_page)
            heading_break = (is_heading and cur_len >= Config.MIN_CHUNK_MERGE_CHARS)
            size_exceeded = (buf_texts and cur_len + len(text) + 1 > Config.CHUNK_SIZE)

            if sec_changed or page_changed or heading_break or size_exceeded:
                _flush_buf()

            if m:
                section_no = m.group()
            if not buf_texts:
                buf_page = page
                buf_page_count = page_count
                buf_section = new_sec
                buf_bbox = bbox
            elif bbox and buf_bbox:
                buf_bbox = [
                    min(buf_bbox[0], bbox[0]),
                    min(buf_bbox[1], bbox[1]),
                    max(buf_bbox[2], bbox[2]),
                    max(buf_bbox[3], bbox[3]),
                ]
            buf_texts.append(text)

        _flush_buf()

        chunks, metadatas = [], []
        doc_page_count = None
        for unit in merged_units:
            if unit.get("page_count"):
                doc_page_count = unit["page_count"]
            if unit["is_table"]:
                # 表格允许稍宽上限（1200 字），超长按行切并重复表头
                sub_texts = _split_markdown_table(unit["text"], max(Config.CHUNK_SIZE, 1200))
            else:
                sub_texts = self.text_splitter.split_text(unit["text"])

            for sub in sub_texts:
                if not sub.strip():
                    continue
                meta = {"source": name}
                if tender_id is not None:
                    meta.update({
                        "tender_id": tender_id,
                        "doc_id": doc_id,
                        "chunk_index": len(chunks),
                        "page_start": unit.get("page"),
                        "page_end": unit.get("page"),
                        "page_count": doc_page_count,
                        "section_no": unit.get("section_no"),
                        "type": "table" if unit["is_table"] else "text",
                        "chunker_version": CHUNKER_VERSION,
                        "index_version": INDEX_VERSION,
                    })
                    if unit.get("bbox"):
                        # Chroma metadata 仅接受基础标量类型，存 JSON 字符串兼容两套引擎
                        meta["bbox"] = json.dumps(unit["bbox"])
                chunks.append(sub)
                metadatas.append(meta)

        return chunks, metadatas, doc_page_count

    # ── 文档管理 ──

    def _compute_embeddings_outside_lock(self, texts, batch=None):
        """在锁外批量计算 Dense Embedding，避免阻塞并发检索与读操作。"""
        if batch is None:
            batch = Config.BATCH_SIZE
        if self.embeddings is None:
            return None
        all_vecs = []
        for i in range(0, len(texts), batch):
            all_vecs.extend(self.embeddings.embed_documents(texts[i : i + batch]))
        return all_vecs

    def process_document(self, uploaded_file, doc_id=None, tender_id=None, replace_existing: bool = False):
        """处理上传文档：版面解析 → 智能切分 → 锁外 Embedding → 原子版本切换写库（失败保留原索引）。"""
        name = uploaded_file.name
        file_content = uploaded_file.getvalue()
        size = len(file_content)
        ext = name.split(".")[-1].lower()

        if ext not in Config.ALLOWED_EXTENSIONS:
            raise ValueError(f"不支持格式：{ext}")
        if size / 1024 / 1024 > Config.MAX_FILE_SIZE_MB:
            raise ValueError(f"文件过大，最大支持{Config.MAX_FILE_SIZE_MB}MB")

        with tempfile.NamedTemporaryFile(delete=False, suffix=f".{ext}") as tmp:
            tmp.write(file_content)
            path = tmp.name

        doc_version = str(uuid.uuid4())
        map_key = str(doc_id) if doc_id is not None else name
        ids = []

        try:
            # 1) 耗时解析、切分与 Embedding 全部放在 self._lock 之外执行
            blocks = extract_blocks(path, ext)
            if not any((b.get("text") or "").strip() for b in blocks):
                raise ValueError("文档无有效文本内容")

            chunks, metadatas, page_count = self._chunk_blocks(blocks, name, doc_id, tender_id)
            if not chunks:
                raise ValueError("文档无有效文本内容")

            for m in metadatas:
                m["doc_version"] = doc_version

            precomputed_embeddings = None
            if self.store_backend == "chroma" and self.embeddings is not None:
                precomputed_embeddings = self._compute_embeddings_outside_lock(chunks)

            # 2) 记录旧版本 chunk IDs（不预先删除；等新版本彻底写成功后再原子切换）
            with self._lock:
                old_info = self.doc_chunk_map.get(map_key) or {}
                old_ids = list(old_info.get("ids") or [])

            # 3) 写入新版本 chunks（Qdrant 网络 IO 也在锁外；Chroma 仅在写盘与映射更新时短持锁）
            if self.store_backend == "qdrant" and self.qdrant_store is not None:
                ids = self.qdrant_store.add_chunks(
                    chunks, metadatas, batch_size=Config.BATCH_SIZE
                )
                with self._lock:
                    self.doc_chunk_map[map_key] = {
                        "ids": ids,
                        "size": size,
                        "name": name,
                        "doc_id": doc_id,
                        "tender_id": tender_id,
                        "page_count": page_count,
                        "doc_version": doc_version,
                    }
                if replace_existing and doc_id is not None:
                    try:
                        self.qdrant_store.delete_by_doc_id_except_version(int(doc_id), doc_version)
                    except Exception as exc:
                        logger.warning("Qdrant 清理旧版本 chunks 失败（不影响新版本）doc_id=%s: %s", doc_id, exc)
            else:
                with self._lock:
                    ids = self._add_batch(
                        chunks,
                        metadatas=metadatas,
                        precomputed_embeddings=precomputed_embeddings,
                    )
                    self.doc_chunk_map[map_key] = {
                        "ids": ids,
                        "size": size,
                        "name": name,
                        "doc_id": doc_id,
                        "tender_id": tender_id,
                        "page_count": page_count,
                        "doc_version": doc_version,
                    }
                    # 新版本已落库且映射指向新版本：再删除旧版本 chunks
                    if replace_existing and old_ids:
                        stale_ids = [cid for cid in old_ids if cid not in set(ids)]
                        if stale_ids:
                            try:
                                self.vector_db.delete(ids=stale_ids)
                            except Exception as exc:
                                logger.warning("Chroma 清理旧版本 chunks 失败（不影响新版本）doc_id=%s: %s", doc_id, exc)
                    self._save_map()

            logger.info("文档处理完成: %s (doc_id=%s, tender_id=%s, version=%s, pages=%s), %d 个片段",
                        name, doc_id, tender_id, doc_version[:8], page_count, len(chunks))

        except Exception:
            if ids:
                try:
                    with self._lock:
                        if self.store_backend == "qdrant" and self.qdrant_store is not None:
                            self.qdrant_store.delete_ids(ids)
                        elif self.vector_db is not None:
                            self.vector_db.delete(ids=ids)
                except Exception:
                    pass
            raise
        finally:
            if os.path.exists(path):
                os.remove(path)

        if self.store_backend == "chroma":
            self._flush_vector_db()
            self._rebuild_bm25()
        else:
            self._clear_cache()

        project_doc_version = (
            self._bump_project_doc_version(tender_id) if tender_id is not None else None
        )

        return {
            "chunks": len(chunks),
            "page_count": page_count,
            "doc_version": doc_version,
            "project_doc_version": project_doc_version,
        }

    def _flush_vector_db(self):
        self._ensure_vector_db_healthy()

    def _add_batch(self, texts, metadatas=None, batch=None, precomputed_embeddings=None):
        if batch is None:
            batch = Config.BATCH_SIZE
        if self.store_backend == "qdrant" and self.qdrant_store is not None:
            return self.qdrant_store.add_chunks(texts, metadatas or [{} for _ in texts], batch_size=batch)
        all_ids = []
        use_precomputed = (
            precomputed_embeddings is not None
            and len(precomputed_embeddings) == len(texts)
            and hasattr(self.vector_db, "_collection")
            and hasattr(self.vector_db._collection, "upsert")
        )
        for i in range(0, len(texts), batch):
            batch_texts = texts[i : i + batch]
            batch_meta = metadatas[i : i + batch] if metadatas else None
            # Chroma 不允许 metadata 值为 None，写入前过滤掉 None 字段
            if batch_meta is not None:
                batch_meta = [{k: v for k, v in (m or {}).items() if v is not None} for m in batch_meta]
            if use_precomputed:
                batch_ids = [str(uuid.uuid4()) for _ in batch_texts]
                batch_embs = precomputed_embeddings[i : i + batch]
                upsert_kwargs = {
                    "ids": batch_ids,
                    "embeddings": batch_embs,
                    "documents": batch_texts,
                }
                if batch_meta is not None and any(batch_meta):
                    upsert_kwargs["metadatas"] = batch_meta
                self.vector_db._collection.upsert(**upsert_kwargs)
                all_ids.extend(batch_ids)
            else:
                ids = self.vector_db.add_texts(batch_texts, metadatas=batch_meta)
                all_ids.extend(ids)
        return all_ids

    @staticmethod
    def _normalize_tender_key(tender_id) -> int:
        try:
            return int(tender_id)
        except (TypeError, ValueError):
            return tender_id

    def get_project_doc_version(self, tender_id: int) -> str:
        """获取指定项目的当前文档版本指纹；未显式变更时基于现有文档生成稳定默认值。"""
        if tender_id is None:
            return "v0"
        tkey = self._normalize_tender_key(tender_id)
        lock = getattr(self, "_lock", None)

        def _lookup() -> str:
            versions = getattr(self, "_project_doc_versions", None)
            if versions is None:
                versions = {}
                self._project_doc_versions = versions
            if tkey in versions:
                return versions[tkey]

            doc_map = getattr(self, "doc_chunk_map", None) or {}
            entries = []
            for k, info in doc_map.items():
                if not isinstance(info, dict):
                    continue
                if self._normalize_tender_key(info.get("tender_id")) == tkey:
                    entries.append((str(k), str(info.get("doc_version") or "")))
            if not entries:
                return "v0"
            entries.sort()
            fp = hashlib.sha256(json.dumps(entries, ensure_ascii=False).encode("utf-8")).hexdigest()[:8]
            return f"v0-{fp}"

        if lock is not None:
            with lock:
                return _lookup()
        return _lookup()

    def _bump_project_doc_version(self, tender_id: int) -> str:
        """原子递增并刷新项目文档版本号，使基于旧 doc_version 的问答缓存自动失效。"""
        if tender_id is None:
            return "v0"
        tkey = self._normalize_tender_key(tender_id)
        lock = getattr(self, "_lock", None)

        def _bump() -> str:
            versions = getattr(self, "_project_doc_versions", None)
            if versions is None:
                versions = {}
                self._project_doc_versions = versions
            seqs = getattr(self, "_project_doc_version_seq", None)
            if seqs is None:
                seqs = {}
                self._project_doc_version_seq = seqs
            next_seq = int(seqs.get(tkey, 0)) + 1
            seqs[tkey] = next_seq
            new_ver = f"v{next_seq}-{uuid.uuid4().hex[:8]}"
            versions[tkey] = new_ver
            return new_ver

        if lock is not None:
            with lock:
                return _bump()
        return _bump()

    def delete_document(self, doc_key, tender_id: Optional[int] = None):
        with self._lock:
            key = str(doc_key)
            if self.store_backend == "qdrant" and self.qdrant_store is not None:
                doc_info = self.doc_chunk_map.get(key) or {}
                resolved_tid = tender_id if tender_id is not None else doc_info.get("tender_id")
                if resolved_tid is None:
                    try:
                        for d in self.qdrant_store.list_documents():
                            if str(d.get("doc_id")) == key or d.get("name") == key:
                                resolved_tid = d.get("tender_id")
                                break
                    except Exception:
                        pass
                try:
                    self.qdrant_store.delete_by_doc_id(int(key))
                except (ValueError, TypeError):
                    if doc_info.get("ids"):
                        self.qdrant_store.delete_ids(doc_info["ids"])
                self.doc_chunk_map.pop(key, None)
                self._clear_cache()
                if resolved_tid is not None:
                    self._bump_project_doc_version(resolved_tid)
                logger.info("Qdrant 文档已删除: %s", key)
                return

            if key not in self.doc_chunk_map and doc_key not in self.doc_chunk_map:
                return
            if key not in self.doc_chunk_map:
                key = doc_key

            doc_info = self.doc_chunk_map.get(key, {})
            resolved_tid = tender_id if tender_id is not None else doc_info.get("tender_id")
            ids = doc_info.get("ids", [])
            if ids:
                self.vector_db.delete(ids=ids)
            del self.doc_chunk_map[key]
            self._save_map()
            logger.info("文档已删除: %s", doc_info.get("name", key))
            self._rebuild_bm25()
            if resolved_tid is not None:
                self._bump_project_doc_version(resolved_tid)

    def get_document_chunks(self, tender_id: int, doc_id: int):
        """按 (tender_id, doc_id) 拉取指定文档的全部已入库文本块，供串标比对等跨文档模块使用。"""
        if self.store_backend == "qdrant" and self.qdrant_store is not None:
            return self.qdrant_store.get_document_chunks(tender_id=tender_id, doc_id=doc_id)

        chunks = []
        with self._lock:
            texts = list(self.bm25_text.get(tender_id) or [])
            metas = list(self.bm25_meta.get(tender_id) or [])
        for text, meta in zip(texts, metas):
            m = meta or {}
            chunk_doc_id = m.get("doc_id")
            if chunk_doc_id is None or str(chunk_doc_id) != str(doc_id):
                continue
            chunks.append({
                "content": text,
                "page": m.get("page_start") or m.get("page") or 1,
                "chunk_index": m.get("chunk_index") if m.get("chunk_index") is not None else len(chunks),
                "metadata": m,
            })
        chunks.sort(key=lambda x: int(x.get("chunk_index") or 0))
        return chunks

    @staticmethod
    def _parse_chunk_index(chunk_id: str, doc_id: int) -> Optional[int]:
        """从 chunk_id 解析 chunk_index（兼容 '<doc_id>_<idx>'、'<doc_id>#<idx>' 与纯数字字符串）。"""
        if chunk_id is None:
            return None
        s = str(chunk_id).strip()
        if not s:
            return None
        if s.isdigit():
            return int(s)
        m = re.match(rf"^{re.escape(str(doc_id))}[_#](\d+)$", s)
        if m:
            return int(m.group(1))
        m_any = re.match(r"^\d+[_#](\d+)$", s)
        if m_any:
            return int(m_any.group(1))
        return None

    def get_neighbors(self, tender_id: int, doc_id: int, chunk_id: str, window: int = 1) -> List[dict]:
        """双后端通用邻块检索：校验 tender_id/doc_id 并按 [idx - window .. idx + window] 返回有序邻块列表。"""
        if tender_id is None or doc_id is None:
            raise ValueError("tender_id 和 doc_id 不能为空")

        tid = int(tender_id)
        did = int(doc_id)
        win = max(0, int(window))
        target_idx = self._parse_chunk_index(chunk_id, did)

        qstore = getattr(self, "_qdrant_store", None) or getattr(self, "qdrant_store", None)
        if self.store_backend == "qdrant" and qstore is not None and target_idx is not None:
            wanted = list(range(max(0, target_idx - win), target_idx + win + 1))
            raw_map = qstore.get_neighbors(tid, did, wanted)
            out = []
            for idx in sorted(raw_map.keys()):
                pl = dict(raw_map[idx] or {})
                content = pl.get("content") or ""
                meta = {k: v for k, v in pl.items() if k != "content"}
                cid = meta.get("chunk_id") or f"{did}_{idx}"
                out.append({
                    "chunk_id": cid,
                    "chunk_index": int(idx),
                    "page": meta.get("page_start") or meta.get("page") or 1,
                    "content": content,
                    "metadata": meta,
                })
            return out

        all_chunks = self.get_document_chunks(tid, did)
        if not all_chunks:
            return []

        if target_idx is None:
            cid_str = str(chunk_id or "").strip()
            for c in all_chunks:
                md = c.get("metadata") or {}
                c_cid = c.get("chunk_id") or md.get("chunk_id")
                if c_cid is not None and str(c_cid) == cid_str:
                    target_idx = int(c.get("chunk_index") if c.get("chunk_index") is not None else md.get("chunk_index", 0))
                    break
        if target_idx is None:
            return []

        lo = max(0, target_idx - win)
        hi = target_idx + win
        neighbors = []
        for c in all_chunks:
            md = c.get("metadata") or {}
            cidx = c.get("chunk_index")
            if cidx is None:
                cidx = md.get("chunk_index")
            if cidx is None:
                continue
            cidx_int = int(cidx)
            if lo <= cidx_int <= hi:
                cid = c.get("chunk_id") or md.get("chunk_id") or f"{did}_{cidx_int}"
                neighbors.append({
                    "chunk_id": cid,
                    "chunk_index": cidx_int,
                    "page": c.get("page") or md.get("page_start") or md.get("page") or 1,
                    "content": c.get("content") or "",
                    "metadata": md,
                })
        neighbors.sort(key=lambda x: x["chunk_index"])
        return neighbors

    def get_all_documents(self, tender_id=None):
        if self.store_backend == "qdrant" and self.qdrant_store is not None:
            return self.qdrant_store.list_documents(tender_id=tender_id)
        with self._lock:
            out = []
            for key, info in self.doc_chunk_map.items():
                if tender_id is not None and info.get("tender_id") != tender_id:
                    continue
                out.append({
                    "doc_id": info.get("doc_id"),
                    "name": info.get("name") or key,
                    "size": info.get("size", 0),
                    "chunks": len(info.get("ids", [])),
                    "page_count": info.get("page_count"),
                    "tender_id": info.get("tender_id"),
                })
            return out
