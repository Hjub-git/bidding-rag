"""项目全局配置，包含 API Key、向量库路径、模型参数、精排与可观测配置。"""
import logging
import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

# config.py 在 app/core/ 下，往上回退三层到 rag-service 根目录
BASE_DIR = Path(__file__).resolve().parent.parent.parent


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw.strip())
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return float(raw.strip())
    except ValueError:
        return default


class Config:
    # 服务监听（Docker 容器内默认 0.0.0.0，本地脚本可显式覆写为 127.0.0.1）
    HOST = os.getenv("RAG_HOST", "0.0.0.0")
    PORT = _env_int("RAG_PORT", 8000)
    PRELOAD_ON_STARTUP = _env_bool("RAG_PRELOAD", False)

    # API 设置
    DEEPSEEK_API_KEY = os.getenv("DEEPSEEK_API_KEY")
    DEEPSEEK_BASE_URL = os.getenv("DEEPSEEK_BASE_URL", "").strip() or None
    DEEPSEEK_MODEL = os.getenv("DEEPSEEK_MODEL", "deepseek-chat")
    DEEPSEEK_TIMEOUT = _env_float("DEEPSEEK_TIMEOUT", 60.0)
    DEEPSEEK_MAX_RETRIES = _env_int("DEEPSEEK_MAX_RETRIES", 2)

    # 内部服务令牌（无默认值，缺失或过短启动即 fail-fast）
    INTERNAL_TOKEN = os.getenv("RAG_INTERNAL_TOKEN", "")

    # HuggingFace 镜像端点与模型配置
    HF_ENDPOINT = os.getenv("HF_ENDPOINT", "https://hf-mirror.com")
    EMBEDDING_MODEL = os.getenv("RAG_EMBEDDING_MODEL", "BAAI/bge-small-zh-v1.5")

    # 向量存储引擎：qdrant（默认/Docker 生产推荐，支持多副本与原生混合检索）或 chroma（本地/离线兼容）
    VECTOR_STORE = os.getenv("VECTOR_STORE", "qdrant").strip().lower()
    QDRANT_URL = os.getenv("QDRANT_URL", "").strip()
    QDRANT_API_KEY = os.getenv("QDRANT_API_KEY", "").strip() or None
    QDRANT_COLLECTION = os.getenv("QDRANT_COLLECTION", "bidding_chunks")

    # 本地向量库与文档目录（优先读环境变量，方便 Docker Volume 挂载）
    VECTOR_DB_PATH = (
        os.getenv("RAG_VECTOR_DB_PATH")
        or os.getenv("VECTOR_DB_PATH")
        or str(BASE_DIR / "vector_data")
    )
    DATA_ROOT = os.getenv("RAG_DATA_ROOT") or str(BASE_DIR / "data")
    UPLOAD_ROOT = os.getenv("UPLOAD_ROOT") or os.getenv("RAG_UPLOAD_ROOT") or DATA_ROOT

    CHUNK_SIZE = _env_int("RAG_CHUNK_SIZE", 800)
    CHUNK_OVERLAP = _env_int("RAG_CHUNK_OVERLAP", 200)
    MIN_CHUNK_MERGE_CHARS = _env_int("RAG_MIN_CHUNK_MERGE_CHARS", 260)
    TOP_K = _env_int("RAG_TOP_K", 10)
    MAX_FILE_SIZE_MB = _env_int("RAG_MAX_FILE_SIZE_MB", 50)
    ALLOWED_EXTENSIONS = {"pdf", "docx", "pptx", "xlsx", "txt"}

    # 文档解析安全上限（防 Zip Bomb 与超大 PDF 耗尽资源）
    MAX_DECOMPRESSED_MB = _env_int("RAG_MAX_DECOMPRESSED_MB", 200)
    MAX_PDF_PAGES = _env_int("RAG_MAX_PDF_PAGES", 1000)
    MAX_ZIP_RATIO = _env_int("RAG_MAX_ZIP_RATIO", 100)

    BATCH_SIZE = 100
    RETRIEVE_CACHE_ENABLED = _env_bool("RAG_CACHE_ENABLED", True)
    RETRIEVE_CACHE_MAX_SIZE = _env_int("RAG_CACHE_MAX_SIZE", 200)

    # 检索深度契约：候选 30 → 融合/精排取 10 → 入 prompt 6
    RETRIEVE_CANDIDATES = _env_int("RAG_RETRIEVE_CANDIDATES", 30)
    FUSED_K = _env_int("RAG_FUSED_K", 10)
    PROMPT_K = _env_int("RAG_PROMPT_K", 6)

    # 二阶段 Cross-Encoder 精排配置：
    # CPU 环境默认关闭（RSF 融合已达 88.6%/91.4% @ 18.7ms，纯 CPU Reranker 需 6.8s 且 McNemar p=0.508 不显著）；
    # 接入 GPU 或配置 RAG_RERANK_API_URL 远程高速 Rerank API 时开启。
    RERANK_ENABLED = _env_bool("RAG_RERANK_ENABLED", False)
    RERANK_MODEL = os.getenv("RAG_RERANK_MODEL", "BAAI/bge-reranker-base")
    RERANK_CANDIDATES = _env_int("RAG_RERANK_CANDIDATES", 20)
    RERANK_MAX_LENGTH = _env_int("RAG_RERANK_MAX_LENGTH", 512)
    # 可选远程精排 API（非空时优先走标准 /rerank HTTP 接口，超时/异常优雅降级）
    RERANK_API_URL = os.getenv("RAG_RERANK_API_URL", "").strip()
    RERANK_API_KEY = os.getenv("RAG_RERANK_API_KEY", "").strip()
    RERANK_API_TIMEOUT = _env_float("RAG_RERANK_API_TIMEOUT", 10.0)
    # 精排分数硬拒答阈值（默认 0.0 关闭；仅在 > 0 且 rerank 生效时启用）
    RERANK_REFUSAL_THRESHOLD = _env_float("RAG_RERANK_REFUSAL_THRESHOLD", 0.0)
    # 上下文相邻块扩展窗口（默认 0 不扩展，待真文件单变量实测确认不退步后再开启）
    NEIGHBOR_WINDOW = _env_int("RAG_NEIGHBOR_WINDOW", 0)

    # 检索模式：v2（强制 tender_id 隔离）| v1（离线复现基线，需 RAG_ALLOW_V1=1）
    RETRIEVAL_SOURCE = os.getenv("RAG_RETRIEVAL_SOURCE", "v2").strip().lower()

    # 混合检索配置
    RRF_K = _env_int("RAG_RRF_K", 60)
    FUSION_ALPHA = _env_float("RAG_FUSION_ALPHA", 0.3)

    # 低置信 UI 提示阈值
    LOW_CONFIDENCE_THRESHOLD = _env_float("RAG_LOW_CONFIDENCE_THRESHOLD", 0.55)

    # 合规审查检索置信门槛与慢路径 Agent 开关
    COMPLIANCE_RETRIEVAL_MIN_SCORE = _env_float("COMPLIANCE_RETRIEVAL_MIN_SCORE", 0.15)
    COMPLIANCE_AGENT_ENABLED = _env_bool("COMPLIANCE_AGENT_ENABLED", True)

    # LLM 参数
    STREAM_TEMPERATURE = _env_float("RAG_STREAM_TEMPERATURE", 0.3)
    MAX_CHAT_HISTORY_TURNS = _env_int("RAG_MAX_CHAT_HISTORY_TURNS", 10)
    REWRITE_HISTORY_TURNS = _env_int("RAG_REWRITE_HISTORY_TURNS", 3)

    # 可选 Langfuse LLMOps 观测（配置了 KEY 自动启用，未配置零开销）
    LANGFUSE_PUBLIC_KEY = os.getenv("LANGFUSE_PUBLIC_KEY", "").strip()
    LANGFUSE_SECRET_KEY = os.getenv("LANGFUSE_SECRET_KEY", "").strip()
    LANGFUSE_HOST = os.getenv("LANGFUSE_HOST", "http://langfuse:3000").strip()

    # 日志
    LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()

    @classmethod
    def validate(cls):
        missing = []
        if not cls.DEEPSEEK_API_KEY:
            missing.append("DEEPSEEK_API_KEY")
        if missing:
            raise EnvironmentError(f"缺少环境变量：{', '.join(missing)}，请在 .env 文件中配置")

    V1_DISABLED_MSG = (
        "v1 模式已禁用：会关闭项目隔离。评测复现请用独立脚本"
        "（确实需要 v1，请显式设 RAG_ALLOW_V1=1，且只用于离线评测）"
    )

    @classmethod
    def assert_retrieval_source_allowed(cls):
        if cls.RETRIEVAL_SOURCE != "v1":
            return
        if os.getenv("RAG_ALLOW_V1", "").strip() == "1":
            log = logging.getLogger("rag_qa")
            log.warning("=" * 78)
            log.warning("!! RAG_ALLOW_V1=1：v1 基线模式已放行 —— 项目隔离不生效，仅限评测复现")
            log.warning("!! 生产/演示环境请立刻去掉 RAG_ALLOW_V1，改回 RAG_RETRIEVAL_SOURCE=v2")
            log.warning("=" * 78)
            return
        raise RuntimeError(cls.V1_DISABLED_MSG)

    @classmethod
    def assert_internal_token_configured(cls):
        bad_defaults = {"rag-internal-dev-token-2026"}
        if not cls.INTERNAL_TOKEN or len(cls.INTERNAL_TOKEN) < 16 or cls.INTERNAL_TOKEN in bad_defaults:
            raise RuntimeError(
                "RAG_INTERNAL_TOKEN 未配置、过短（<16 字符）或使用了公开默认串："
                "内部服务令牌必须由环境变量注入且与 Java 侧一致"
            )
