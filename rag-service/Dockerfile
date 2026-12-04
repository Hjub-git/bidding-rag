# Python 3.11 Debian slim（修复 Python 3.9 EOL 及 pymupdf CVE-2026-3029/120752；勿用 Alpine）
FROM python:3.11-slim-bookworm

ARG HF_ENDPOINT=https://hf-mirror.com
ARG PRELOAD_MODELS=true
ARG PRELOAD_RERANKER=false
ARG EMBEDDING_MODEL=BAAI/bge-small-zh-v1.5
ARG RERANK_MODEL=BAAI/bge-reranker-base

ENV TZ=Asia/Shanghai \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    HF_HOME=/models/hf_cache \
    HF_ENDPOINT=${HF_ENDPOINT} \
    HF_HUB_DISABLE_XET=1 \
    TOKENIZERS_PARALLELISM=false \
    ANONYMIZED_TELEMETRY=False \
    OMP_NUM_THREADS=4 \
    MKL_NUM_THREADS=4 \
    RAG_HOST=0.0.0.0 \
    RAG_PORT=8000 \
    RAG_PRELOAD=true

RUN apt-get update \
    && apt-get install -y --no-install-recommends tzdata curl \
    && ln -snf /usr/share/zoneinfo/$TZ /etc/localtime \
    && echo $TZ > /etc/timezone \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --system appgroup \
    && useradd --system --gid appgroup --create-home appuser

WORKDIR /app

# 先显式安装 CPU-only PyTorch，避免 Linux 默认拉取 3GB+ CUDA/cuDNN 依赖导致镜像膨胀
RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir torch --index-url https://download.pytorch.org/whl/cpu

COPY rag-service/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

# 可选在构建期预置 Embedding（默认仅预置 ~95MB bge-small-zh-v1.5）；仅在 PRELOAD_RERANKER=true 时预下载 1.1GB Reranker
RUN mkdir -p /models/hf_cache /data/vector_data /data/uploads \
    && if [ "$PRELOAD_MODELS" = "true" ]; then \
         python -c "from sentence_transformers import SentenceTransformer; \
                    SentenceTransformer('${EMBEDDING_MODEL}')" ; \
       fi \
    && if [ "$PRELOAD_RERANKER" = "true" ]; then \
         python -c "from sentence_transformers import CrossEncoder; \
                    CrossEncoder('${RERANK_MODEL}', max_length=512)" ; \
       fi \
    && chown -R appuser:appgroup /models /data /app

COPY --chown=appuser:appgroup rag-service/app ./app
COPY --chown=appuser:appgroup rag-service/prompts ./prompts
COPY --chown=appuser:appgroup rag-service/templates ./templates

USER appuser
EXPOSE 8000

# 使用 /api/health/ready 真实校验模型、API Key 与向量库可读性
HEALTHCHECK --interval=20s --timeout=5s --start-period=90s --retries=5 \
    CMD curl -fsS http://127.0.0.1:8000/api/health/ready || exit 1

# 使用 exec 让 uvicorn 成为 PID 1 正确接收 SIGTERM 触发 FastAPI lifespan 优雅关闭；
# 使用 Qdrant 时可安全调大 --workers（默认 1 兼顾低内存与 Chroma 兼容）。
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers ${RAG_WORKERS:-1} --timeout-graceful-shutdown 25"]
