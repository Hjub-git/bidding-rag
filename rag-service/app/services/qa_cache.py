# -*- coding: utf-8 -*-
"""doc_version 一致性问答缓存（Redis 优先 + 本地线程安全有界 LRU/TTL 自动降级）。

缓存键规范：
    qa:v1:{tender_id}:{doc_version}:{sha256(normalized_question)[:24]}

设计要点：
1. 若配置环境变量 REDIS_URL 且可选安装的 redis 客户端连通，优先将序列化 JSON 写入 Redis（默认 TTL 1800s）；
2. 未安装 redis、未配置 REDIS_URL 或 Redis 运行期异常时，无缝降级为进程内线程安全有界 OrderedDict（max_size=500, ttl=1800s）；
3. 每次缓存命中根据存储记录的 prompt_tokens + completion_tokens（或兜底估算值）累计节省 tokens 与成本估算（RMB）。
"""

from collections import OrderedDict
import hashlib
import json
import logging
import os
import re
import threading
import time
from typing import Any, Dict, Optional

logger = logging.getLogger("rag_qa")

# 默认单次命中无 usage 元数据时的保守 token 估算与参考单价（DeepSeek 约 ¥0.002 / 1K tokens）
_DEFAULT_FALLBACK_TOKENS_PER_HIT = 1000
_ESTIMATED_RMB_PER_1K_TOKENS = 0.002


class QACache:
    """支持 doc_version 强一致性的双模问答缓存（Redis + 本地 LRU/TTL）。"""

    KEY_PREFIX = "qa:v1"

    def __init__(
        self,
        max_size: int = 500,
        ttl: float = 1800.0,
        redis_url: Optional[str] = None,
        time_fn: Optional[Any] = None,
    ) -> None:
        self.max_size = max(1, int(max_size))
        self.ttl = max(1.0, float(ttl))
        self._time_fn = time_fn
        self._lock = threading.RLock()

        # 进程内本地 LRU/TTL 兜底存储：key -> (expires_at, payload_dict)
        self._local_store: "OrderedDict[str, tuple[float, Dict[str, Any]]]" = OrderedDict()

        # 统计指标
        self._hits: int = 0
        self._misses: int = 0
        self._estimated_tokens_saved: int = 0

        # Redis 可选客户端初始化
        env_url = os.getenv("REDIS_URL", "") if redis_url is None else redis_url
        self._redis_url = (env_url or "").strip()
        self._redis_client = None
        self._backend = "memory"
        if self._redis_url:
            self._init_redis(self._redis_url)

    def _now(self) -> float:
        if self._time_fn is not None:
            return float(self._time_fn())
        return time.monotonic()

    def _init_redis(self, redis_url: str) -> None:
        try:
            import redis as redis_lib  # type: ignore

            client = redis_lib.Redis.from_url(
                redis_url,
                decode_responses=True,
                socket_connect_timeout=1.5,
                socket_timeout=1.5,
            )
            client.ping()
            self._redis_client = client
            self._backend = "redis"
            logger.info("QACache 已连接 Redis 后端")
        except Exception as exc:
            self._redis_client = None
            self._backend = "memory"
            logger.warning("QACache Redis 不可用（%s: %s），自动降级为本地 LRU/TTL 缓存", type(exc).__name__, exc)

    @staticmethod
    def normalize_question(question: str) -> str:
        """归一化问句：去除首尾空白、折叠多余空格并统一小写。"""
        return re.sub(r"\s+", " ", (question or "").strip()).lower()

    @classmethod
    def make_cache_key(cls, tender_id: Any, doc_version: str, question: str) -> str:
        """构造确定性缓存键：qa:v1:{tender_id}:{doc_version}:{sha256(normalized_question)[:24]}。"""
        norm_q = cls.normalize_question(question)
        digest = hashlib.sha256(norm_q.encode("utf-8")).hexdigest()[:24]
        ver = str(doc_version or "v0")
        return f"{cls.KEY_PREFIX}:{tender_id}:{ver}:{digest}"

    @staticmethod
    def _estimate_saved_tokens(payload: Dict[str, Any]) -> int:
        p_tok = int(payload.get("prompt_tokens") or 0)
        c_tok = int(payload.get("completion_tokens") or 0)
        total = p_tok + c_tok
        if total > 0:
            return total
        answer_len = len(str(payload.get("answer") or ""))
        return max(answer_len + 500, _DEFAULT_FALLBACK_TOKENS_PER_HIT)

    def _purge_expired_local(self, now: Optional[float] = None) -> None:
        cur = self._now() if now is None else now
        expired_keys = [k for k, (exp, _) in self._local_store.items() if cur >= exp]
        for k in expired_keys:
            self._local_store.pop(k, None)

    def get(self, tender_id: Any, doc_version: str, question: str) -> Optional[Dict[str, Any]]:
        """按 (tender_id, doc_version, question) 读取缓存；未命中或过期返回 None。"""
        if tender_id is None:
            return None
        key = self.make_cache_key(tender_id, doc_version, question)
        payload: Optional[Dict[str, Any]] = None

        if self._redis_client is not None:
            try:
                raw = self._redis_client.get(key)
                if raw:
                    loaded = json.loads(raw)
                    if isinstance(loaded, dict):
                        payload = loaded
            except Exception as exc:
                logger.warning("QACache Redis 读取失败（%s），回退本地 LRU 缓存", type(exc).__name__)

        if payload is None:
            with self._lock:
                now = self._now()
                entry = self._local_store.get(key)
                if entry is not None:
                    expires_at, stored = entry
                    if now >= expires_at:
                        self._local_store.pop(key, None)
                    else:
                        self._local_store.move_to_end(key)
                        payload = dict(stored)

        with self._lock:
            if payload is None:
                self._misses += 1
                return None
            saved = self._estimate_saved_tokens(payload)
            self._hits += 1
            self._estimated_tokens_saved += saved
            out = dict(payload)
            out["_tokens_saved"] = saved
            return out

    def set(self, tender_id: Any, doc_version: str, question: str, value: Dict[str, Any]) -> None:
        """写入问答缓存条目，同时支持 Redis TTL 与本地有界 LRU/TTL。"""
        if tender_id is None or not isinstance(value, dict):
            return
        key = self.make_cache_key(tender_id, doc_version, question)
        entry_payload = dict(value)
        entry_payload.setdefault("doc_version", str(doc_version or "v0"))

        wrote_redis = False
        if self._redis_client is not None:
            try:
                serialized = json.dumps(entry_payload, ensure_ascii=False)
                self._redis_client.setex(key, int(self.ttl), serialized)
                wrote_redis = True
            except Exception as exc:
                logger.warning("QACache Redis 写入失败（%s），降级写入本地 LRU 缓存", type(exc).__name__)

        if not wrote_redis:
            with self._lock:
                now = self._now()
                self._purge_expired_local(now)
                if key in self._local_store:
                    self._local_store.move_to_end(key)
                self._local_store[key] = (now + self.ttl, entry_payload)
                while len(self._local_store) > self.max_size:
                    self._local_store.popitem(last=False)

    def clear(self) -> None:
        """清空本地缓存与统计信息（主要用于单元测试隔离）。"""
        with self._lock:
            self._local_store.clear()
            self._hits = 0
            self._misses = 0
            self._estimated_tokens_saved = 0

    def reset_stats(self) -> None:
        """仅重置命中统计计数器。"""
        with self._lock:
            self._hits = 0
            self._misses = 0
            self._estimated_tokens_saved = 0

    def get_stats(self) -> Dict[str, Any]:
        """返回缓存运行统计：{ backend, hits, misses, hit_rate, estimated_tokens_saved, estimated_cost_saved_rmb, size }。"""
        with self._lock:
            self._purge_expired_local()
            total = self._hits + self._misses
            hit_rate = round(self._hits / total, 4) if total > 0 else 0.0
            cost_rmb = round((self._estimated_tokens_saved / 1000.0) * _ESTIMATED_RMB_PER_1K_TOKENS, 6)
            size = len(self._local_store)
            backend = self._backend

        if self._redis_client is not None and backend == "redis":
            try:
                size = sum(1 for _ in self._redis_client.scan_iter(match=f"{self.KEY_PREFIX}:*", count=200))
            except Exception:
                pass

        return {
            "backend": backend,
            "hits": self._hits,
            "misses": self._misses,
            "hit_rate": hit_rate,
            "estimated_tokens_saved": self._estimated_tokens_saved,
            "estimated_cost_saved_rmb": cost_rmb,
            "size": size,
        }


# 全局问答缓存单例
qa_cache = QACache()
