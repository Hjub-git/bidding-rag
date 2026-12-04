"""二阶段 Cross-Encoder 精排服务（线程安全、精确单次 Sigmoid 校准、远程 Rerank API 与离线优雅降级）。"""
import inspect
import logging
import math
import os
import threading

import httpx

from app.core.config import Config

logger = logging.getLogger("rag_qa")


def _sigmoid(x: float) -> float:
    if x >= 0:
        z = math.exp(-x)
        return 1.0 / (1.0 + z)
    z = math.exp(x)
    return z / (1.0 + z)


class CrossEncoderReranker:
    """封装 BGE-Reranker 等 Cross-Encoder 精排模型与标准远程 ``/rerank`` API。

    关键工程细节：
    - 远程模式：当 ``Config.RERANK_API_URL`` 非空时优先走标准 ``POST /rerank``
      ``{model, query, documents, top_n}``，使用 ``httpx.Client(trust_env=False)``，
      超时或异常优雅降级为原顺序，绝不崩溃服务；
    - 本地模式：优先传入 ``activation_fn=Identity``（旧版 ``sentence-transformers`` 自动回退
      ``default_activation_function=Identity``），确保输出 raw logit 再经单次 ``_sigmoid``
      校准到 ``[0, 1]``，杜绝双重 sigmoid；
    - 默认 512 token 窗口配 1200 字文本上限，避免长招投标条款在 512 token 内被提前截断；
    - 离线无模型缓存时优雅降级为 passthrough，绝不阻塞服务启动。
    """

    def __init__(
        self,
        model_name: str = None,
        max_length: int = None,
        enabled: bool = None,
        api_url: str = None,
        api_key: str = None,
        api_timeout: float = None,
    ):
        self.model_name = model_name or Config.RERANK_MODEL
        self.max_length = max_length or Config.RERANK_MAX_LENGTH
        self.enabled = Config.RERANK_ENABLED if enabled is None else bool(enabled)
        self._api_url = api_url
        self._api_key = api_key
        self._api_timeout = api_timeout
        self._model = None
        self._load_failed = False
        self._lock = threading.Lock()

    @property
    def api_url(self) -> str:
        raw = self._api_url if self._api_url is not None else Config.RERANK_API_URL
        return (raw or "").strip()

    @property
    def api_key(self) -> str:
        raw = self._api_key if self._api_key is not None else Config.RERANK_API_KEY
        return (raw or "").strip()

    @property
    def api_timeout(self) -> float:
        return self._api_timeout if self._api_timeout is not None else Config.RERANK_API_TIMEOUT

    @property
    def is_available(self) -> bool:
        if not self.enabled:
            return False
        if self.api_url:
            return True
        if self._load_failed:
            return False
        if self._model is not None:
            return True
        return self._ensure_loaded()

    def preload(self) -> bool:
        if not self.enabled:
            return False
        if self.api_url:
            return True
        return self._ensure_loaded()

    def _ensure_loaded(self) -> bool:
        if self._model is not None:
            return True
        if self._load_failed or not self.enabled:
            return False
        with self._lock:
            if self._model is not None:
                return True
            if self._load_failed:
                return False
            try:
                import torch

                os.environ.setdefault("HF_ENDPOINT", Config.HF_ENDPOINT)
                from sentence_transformers import CrossEncoder

                logger.info(
                    "正在加载精排模型 %s (max_length=%d) ...",
                    self.model_name, self.max_length,
                )
                # 强制使用 Identity 输出 raw logit，再由 _sigmoid 统一校准到 [0, 1]，杜绝双重 sigmoid
                init_kwargs = {"max_length": self.max_length}
                try:
                    sig_params = inspect.signature(CrossEncoder.__init__).parameters
                except (TypeError, ValueError):
                    sig_params = {}
                if "activation_fn" in sig_params:
                    init_kwargs["activation_fn"] = torch.nn.Identity()
                else:
                    init_kwargs["default_activation_function"] = torch.nn.Identity()
                try:
                    self._model = CrossEncoder(self.model_name, **init_kwargs)
                except TypeError:
                    init_kwargs.pop("activation_fn", None)
                    init_kwargs["default_activation_function"] = torch.nn.Identity()
                    self._model = CrossEncoder(self.model_name, **init_kwargs)

                logger.info("精排模型加载完成：%s", self.model_name)
                return True
            except Exception as exc:
                self._load_failed = True
                logger.warning(
                    "精排模型 %s 加载失败，将优雅降级为仅一阶段混合检索：%s: %s",
                    self.model_name, type(exc).__name__, exc,
                )
                return False

    @staticmethod
    def _format_doc_text(item: dict) -> str:
        meta = item.get("metadata") or {}
        sec = meta.get("section_no")
        prefix = f"[{sec}] " if sec else ""
        # 放宽至 1200 字，避免在 512 token 窗口内提前截断中文招投标条款
        content = (item.get("content") or "")[:1200]
        return prefix + content

    def _rerank_remote(self, query: str, pool: list, top_k: int) -> list:
        base = self.api_url.rstrip("/")
        endpoint = base if base.endswith("/rerank") else f"{base}/rerank"
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        payload = {
            "model": self.model_name,
            "query": query,
            "documents": [self._format_doc_text(item) for item in pool],
            "top_n": min(top_k, len(pool)),
        }

        try:
            with httpx.Client(trust_env=False, timeout=self.api_timeout) as client:
                resp = client.post(endpoint, json=payload, headers=headers)
                resp.raise_for_status()
                data = resp.json()
        except Exception as exc:
            logger.warning(
                "远程精排 API (%s) 调用失败，降级为原顺序：%s: %s",
                endpoint, type(exc).__name__, exc,
            )
            return pool[:top_k]

        raw_results = (
            data
            if isinstance(data, list)
            else (data.get("results") or data.get("data") or [])
        )
        if not isinstance(raw_results, list) or not raw_results:
            logger.warning("远程精排 API (%s) 返回空结果，降级为原顺序", endpoint)
            return pool[:top_k]

        scored = []
        seen = set()
        for row in raw_results:
            if not isinstance(row, dict) or "index" not in row:
                continue
            idx = int(row["index"])
            if idx < 0 or idx >= len(pool) or idx in seen:
                continue
            seen.add(idx)
            raw_score = float(row.get("relevance_score", row.get("score", 0.0)))
            prob = raw_score if 0.0 <= raw_score <= 1.0 else _sigmoid(raw_score)
            enriched = dict(pool[idx])
            enriched["rerank_score"] = round(prob, 4)
            scored.append(enriched)

        if not scored:
            logger.warning("远程精排 API (%s) 结果索引无效，降级为原顺序", endpoint)
            return pool[:top_k]

        scored.sort(key=lambda x: x["rerank_score"], reverse=True)
        return scored[:top_k]

    def rerank(self, query: str, candidates: list, top_k: int) -> list:
        """对候选片段重排并返回 top_k，每项写入校准后的 ``rerank_score``（0~1）与 ``rerank_logit``。"""
        if not candidates or not self.enabled:
            return candidates[:top_k]

        pool = candidates[: max(top_k, Config.RERANK_CANDIDATES)]

        if self.api_url:
            return self._rerank_remote(query, pool, top_k)

        if not self._ensure_loaded():
            return candidates[:top_k]

        pairs = [(query, self._format_doc_text(item)) for item in pool]

        try:
            with self._lock:
                raw_logits = self._model.predict(
                    pairs, batch_size=len(pairs), show_progress_bar=False
                )
        except Exception as exc:
            logger.warning("精排推理异常，降级为原顺序：%s: %s", type(exc).__name__, exc)
            return candidates[:top_k]

        scored = []
        for item, logit in zip(pool, raw_logits):
            logit_f = float(logit)
            prob = _sigmoid(logit_f)
            enriched = dict(item)
            enriched["rerank_logit"] = round(logit_f, 4)
            enriched["rerank_score"] = round(prob, 4)
            scored.append(enriched)

        scored.sort(key=lambda x: x["rerank_score"], reverse=True)
        return scored[:top_k]
