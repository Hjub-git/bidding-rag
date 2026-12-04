"""Qdrant 生产级向量存储适配器（Dense + Jieba Sparse 原生混合检索，支持多副本水平扩展）。

相比嵌入式 ChromaDB + 进程内内存 BM25 的优势：
1. 独立网络服务，无单进程 SQLite/HNSW 锁，支持多 worker / 多副本部署；
2. 无非原子 HNSW 写盘损毁风险；
3. 原生 Payload Index（``tender_id`` / ``doc_id``），毫秒级硬隔离过滤；
4. 稀疏向量（Jieba TF 哈希编码）直接存入 Qdrant，无需每次增删文档全库重建内存 BM25。
"""
import hashlib
import logging
import math
import uuid
from collections import Counter
from typing import Dict, List, Optional, Tuple

import jieba

logger = logging.getLogger("rag_qa")

# 稀疏向量哈希空间大小（2^18 = 262,144，碰撞率极低且 Qdrant 原生高效索引）
_SPARSE_VOCAB_SIZE = 262144


def _text_to_sparse_vector(text: str) -> Tuple[List[int], List[float]]:
    """将中文/英文文本经 jieba 分词后编码为 Qdrant SparseVector (indices, values)。"""
    tokens = [t.strip().lower() for t in jieba.cut(text or "") if t and t.strip()]
    if not tokens:
        return [], []
    counts = Counter(tokens)
    bucket: Dict[int, float] = {}
    for tok, tf in counts.items():
        # 稳定跨进程哈希（不用内置 hash()，因为 PYTHONHASHSEED 跨进程随机）
        h = int.from_bytes(hashlib.blake2b(tok.encode("utf-8"), digest_size=4).digest(), "little")
        idx = h % _SPARSE_VOCAB_SIZE
        # sublinear TF: 1 + log(tf)
        bucket[idx] = bucket.get(idx, 0.0) + (1.0 + math.log(tf))
    items = sorted(bucket.items())
    return [i for i, _ in items], [float(v) for _, v in items]


class QdrantHybridStore:
    """Qdrant 原生 Dense + Sparse 混合检索引擎。"""

    DENSE_NAME = "dense"
    SPARSE_NAME = "sparse"

    def __init__(self, url: str, collection_name: str, embeddings, api_key: Optional[str] = None):
        from qdrant_client import QdrantClient
        from qdrant_client.models import (
            Distance,
            Modifier,
            PayloadSchemaType,
            SparseVectorParams,
            VectorParams,
        )

        self.url = url
        self.collection_name = collection_name
        self.embeddings = embeddings
        self.client = QdrantClient(url=url, api_key=api_key, timeout=30.0)
        self._ensure_collection(Distance, Modifier, PayloadSchemaType, SparseVectorParams, VectorParams)

    def _ensure_collection(self, Distance, Modifier, PayloadSchemaType, SparseVectorParams, VectorParams):
        collections = [c.name for c in self.client.get_collections().collections]
        if self.collection_name not in collections:
            probe_vec = self.embeddings.embed_query("dimension_probe")
            dim = len(probe_vec)
            self.client.create_collection(
                collection_name=self.collection_name,
                vectors_config={
                    self.DENSE_NAME: VectorParams(size=dim, distance=Distance.COSINE),
                },
                sparse_vectors_config={
                    self.SPARSE_NAME: SparseVectorParams(modifier=Modifier.IDF),
                },
            )
            self.client.create_payload_index(
                collection_name=self.collection_name,
                field_name="tender_id",
                field_schema=PayloadSchemaType.INTEGER,
            )
            self.client.create_payload_index(
                collection_name=self.collection_name,
                field_name="doc_id",
                field_schema=PayloadSchemaType.INTEGER,
            )
            logger.info("已初始化 Qdrant 集合 %s (dim=%d, Dense+Sparse IDF)", self.collection_name, dim)

    def health_check(self) -> Tuple[bool, str]:
        try:
            info = self.client.get_collection(self.collection_name)
            return True, f"points={info.points_count}"
        except Exception as exc:
            return False, f"{type(exc).__name__}: {exc}"

    def add_chunks(self, texts: List[str], metadatas: List[dict], batch_size: int = 100) -> List[str]:
        from qdrant_client.models import PointStruct, SparseVector

        all_ids: List[str] = []
        for start in range(0, len(texts), batch_size):
            batch_texts = texts[start : start + batch_size]
            batch_metas = metadatas[start : start + batch_size]
            dense_vecs = self.embeddings.embed_documents(batch_texts)
            points = []
            for text, meta, dvec in zip(batch_texts, batch_metas, dense_vecs):
                pid = str(uuid.uuid4())
                sec = (meta or {}).get("section_no") or ""
                sparse_text = f"{sec} {text}" if sec else text
                s_idx, s_val = _text_to_sparse_vector(sparse_text)
                payload = dict(meta or {})
                payload["content"] = text
                points.append(
                    PointStruct(
                        id=pid,
                        vector={
                            self.DENSE_NAME: dvec,
                            self.SPARSE_NAME: SparseVector(indices=s_idx, values=s_val),
                        },
                        payload=payload,
                    )
                )
                all_ids.append(pid)
            self.client.upsert(collection_name=self.collection_name, points=points, wait=True)
        return all_ids

    def delete_by_doc_id(self, doc_id: int):
        from qdrant_client.models import FieldCondition, Filter, MatchValue

        self.client.delete(
            collection_name=self.collection_name,
            points_selector=Filter(
                must=[FieldCondition(key="doc_id", match=MatchValue(value=int(doc_id)))]
            ),
            wait=True,
        )

    def delete_by_doc_id_except_version(self, doc_id: int, keep_version: str):
        """原子更新后清理旧版本 chunks：仅删除同 doc_id 且 doc_version != keep_version 的旧点位。"""
        from qdrant_client.models import FieldCondition, Filter, MatchValue

        self.client.delete(
            collection_name=self.collection_name,
            points_selector=Filter(
                must=[FieldCondition(key="doc_id", match=MatchValue(value=int(doc_id)))],
                must_not=[FieldCondition(key="doc_version", match=MatchValue(value=str(keep_version)))],
            ),
            wait=True,
        )

    def get_document_chunks(self, tender_id: int, doc_id: int) -> List[dict]:
        """按 (tender_id, doc_id) 拉取指定文档的全部已入库片段（供跨容器串标比对等服务复用）。"""
        from qdrant_client.models import FieldCondition, Filter, MatchValue

        flt = Filter(
            must=[
                FieldCondition(key="tender_id", match=MatchValue(value=int(tender_id))),
                FieldCondition(key="doc_id", match=MatchValue(value=int(doc_id))),
            ]
        )
        chunks: List[dict] = []
        offset = None
        while True:
            points, offset = self.client.scroll(
                collection_name=self.collection_name,
                scroll_filter=flt,
                limit=500,
                offset=offset,
                with_payload=True,
                with_vectors=False,
            )
            for pt in points:
                pl = dict(pt.payload or {})
                content = pl.get("content") or ""
                if not content.strip():
                    continue
                chunks.append({
                    "content": content,
                    "page": pl.get("page_start") or pl.get("page") or 1,
                    "chunk_index": pl.get("chunk_index") if pl.get("chunk_index") is not None else len(chunks),
                    "metadata": pl,
                })
            if offset is None:
                break
        chunks.sort(key=lambda x: int(x.get("chunk_index") or 0))
        return chunks

    def delete_ids(self, ids: List[str]):
        if not ids:
            return
        self.client.delete(collection_name=self.collection_name, points_selector=ids, wait=True)

    def search_hybrid(
        self, query: str, tender_id: int, limit: int = 30, doc_id: Optional[int] = None
    ) -> Tuple[List[dict], List[dict]]:
        """分别执行 Dense 与 Sparse 检索（带 tender_id 与可选 doc_id 硬过滤），供上层 RSF 融合与精排。"""
        from qdrant_client.models import FieldCondition, Filter, MatchValue, SparseVector

        must_conds = [FieldCondition(key="tender_id", match=MatchValue(value=int(tender_id)))]
        if doc_id is not None:
            must_conds.append(FieldCondition(key="doc_id", match=MatchValue(value=int(doc_id))))
        flt = Filter(must=must_conds)
        q_dense = self.embeddings.embed_query(query)
        s_idx, s_val = _text_to_sparse_vector(query)

        dense_res = self.client.query_points(
            collection_name=self.collection_name,
            query=q_dense,
            using=self.DENSE_NAME,
            query_filter=flt,
            limit=limit,
            with_payload=True,
        )
        vector_scored = []
        for pt in dense_res.points:
            pl = dict(pt.payload or {})
            content = pl.pop("content", "")
            vector_scored.append({
                "content": content,
                "source": pl.get("source", "未知文档"),
                "metadata": pl,
                "vector_sim": float(pt.score),
            })

        bm25_scored = []
        if s_idx:
            sparse_res = self.client.query_points(
                collection_name=self.collection_name,
                query=SparseVector(indices=s_idx, values=s_val),
                using=self.SPARSE_NAME,
                query_filter=flt,
                limit=limit,
                with_payload=True,
            )
            for pt in sparse_res.points:
                pl = dict(pt.payload or {})
                content = pl.pop("content", "")
                bm25_scored.append({
                    "content": content,
                    "source": pl.get("source", "未知文档"),
                    "metadata": pl,
                    "bm25_score": float(pt.score),
                })

        return vector_scored, bm25_scored

    def get_neighbors(self, tender_id: int, doc_id: int, chunk_indices: List[int]) -> Dict[int, dict]:
        """按 (tender_id, doc_id, chunk_index) 精准拉取相邻父/邻块，供上下文窗口扩展。"""
        if not chunk_indices:
            return {}
        from qdrant_client.models import FieldCondition, Filter, MatchAny, MatchValue

        flt = Filter(
            must=[
                FieldCondition(key="tender_id", match=MatchValue(value=int(tender_id))),
                FieldCondition(key="doc_id", match=MatchValue(value=int(doc_id))),
                FieldCondition(key="chunk_index", match=MatchAny(any=[int(i) for i in chunk_indices])),
            ]
        )
        points, _ = self.client.scroll(
            collection_name=self.collection_name,
            scroll_filter=flt,
            limit=len(chunk_indices) + 4,
            with_payload=True,
            with_vectors=False,
        )
        out: Dict[int, dict] = {}
        for pt in points:
            pl = dict(pt.payload or {})
            idx = pl.get("chunk_index")
            if idx is not None:
                out[int(idx)] = pl
        return out

    def list_documents(self, tender_id: Optional[int] = None) -> List[dict]:
        """从 Qdrant payload 聚合项目文档列表（无本地 doc_chunk_map.json 单点依赖）。"""
        from qdrant_client.models import FieldCondition, Filter, MatchValue

        flt = None
        if tender_id is not None:
            flt = Filter(must=[FieldCondition(key="tender_id", match=MatchValue(value=int(tender_id)))])

        docs: Dict[str, dict] = {}
        offset = None
        while True:
            points, offset = self.client.scroll(
                collection_name=self.collection_name,
                scroll_filter=flt,
                limit=500,
                offset=offset,
                with_payload=["doc_id", "tender_id", "source", "page_count"],
                with_vectors=False,
            )
            for pt in points:
                pl = pt.payload or {}
                did = pl.get("doc_id")
                key = str(did) if did is not None else str(pl.get("source") or pt.id)
                entry = docs.setdefault(key, {
                    "doc_id": did,
                    "name": pl.get("source") or key,
                    "size": 0,
                    "chunks": 0,
                    "page_count": pl.get("page_count"),
                    "tender_id": pl.get("tender_id"),
                })
                entry["chunks"] += 1
            if offset is None:
                break
        return list(docs.values())

    def close(self):
        try:
            self.client.close()
        except Exception:
            pass
