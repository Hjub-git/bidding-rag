"""Prometheus 生产监控自定义指标定义。"""
from prometheus_client import Counter, Gauge, Histogram

# 检索请求耗时直方图（秒）
RAG_RETRIEVAL_DURATION = Histogram(
    "rag_retrieval_duration_seconds",
    "RAG hybrid retrieval latency in seconds",
    ["status"],
    buckets=(0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0),
)

# 检索操作计数器
RAG_RETRIEVAL_TOTAL = Counter(
    "rag_retrieval_total",
    "Total number of RAG retrieval operations",
    ["status"],
)

# 流式问答首字延迟（TTFT，秒）
RAG_TTFT_SECONDS = Histogram(
    "rag_ttft_seconds",
    "Time to first token in streaming RAG QA (seconds)",
    buckets=(0.1, 0.25, 0.5, 1.0, 2.0, 3.5, 5.0, 10.0, 20.0),
)

# 拒答触发次数（按触发原因分类：zero_hits / low_rerank）
RAG_REFUSAL_TOTAL = Counter(
    "rag_refusal_total",
    "Total number of RAG QA refusals",
    ["reason"],
)

# 回答中出现越界引用（如 [S99] 超出有效 sources 范围）次数
RAG_CITATION_OUT_OF_BOUNDS_TOTAL = Counter(
    "rag_citation_out_of_bounds_total",
    "Total number of RAG answers containing out-of-bounds citations",
)

# 文档解析入库计数器（按状态与扩展名）
RAG_INGEST_TOTAL = Counter(
    "rag_ingest_total",
    "Total number of document ingest operations",
    ["status", "file_type"],
)

# 跨文档合规比对耗时直方图（秒）
COMPLIANCE_CHECK_DURATION = Histogram(
    "compliance_check_duration_seconds",
    "Cross-document compliance analysis latency in seconds",
    ["status"],
    buckets=(0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 60.0),
)

# 合规审查慢路径 Agent 调用计数器（按最终结果 outcome 分类）
COMPLIANCE_AGENT_INVOCATIONS_TOTAL = Counter(
    "compliance_agent_invocations_total",
    "Total number of compliance review agent invocations",
    ["outcome"],
)

# 合规审查 Agent 工具调用计数器（按工具名分类）
COMPLIANCE_AGENT_TOOL_CALLS_TOTAL = Counter(
    "compliance_agent_tool_calls_total",
    "Total number of tool calls made by compliance review agent",
    ["tool"],
)

# 合规审查 Agent 推理步数分布直方图
COMPLIANCE_AGENT_STEPS = Histogram(
    "compliance_agent_steps",
    "Number of reasoning steps taken by compliance review agent",
    buckets=(1, 2, 3, 4, 5, 6),
)

# ── AI 治理与缓存指标 ──

# DeepSeek LLM 熔断器状态（0=CLOSED, 1=HALF_OPEN, 2=OPEN）
LLM_CIRCUIT_BREAKER_STATE = Gauge(
    "llm_circuit_breaker_state",
    "LLM circuit breaker state (0=CLOSED, 1=HALF_OPEN, 2=OPEN)",
)
LLM_CIRCUIT_BREAKER_STATE.set(0)

# DeepSeek LLM 熔断降级次数
LLM_CIRCUIT_BREAKER_FALLBACKS_TOTAL = Counter(
    "llm_circuit_breaker_fallbacks_total",
    "Total number of LLM requests skipped due to open circuit breaker",
)

# doc_version 一致性问答缓存命中/未命中与节省 Token 计数
RAG_QA_CACHE_HITS_TOTAL = Counter(
    "rag_qa_cache_hits_total",
    "Total number of RAG QA cache hits",
)

RAG_QA_CACHE_MISSES_TOTAL = Counter(
    "rag_qa_cache_misses_total",
    "Total number of RAG QA cache misses",
)

RAG_QA_CACHE_TOKENS_SAVED_TOTAL = Counter(
    "rag_qa_cache_tokens_saved_total",
    "Estimated total LLM tokens saved by RAG QA cache hits",
)

# 兼容大小写导入别名
llm_circuit_breaker_state = LLM_CIRCUIT_BREAKER_STATE
llm_circuit_breaker_fallbacks_total = LLM_CIRCUIT_BREAKER_FALLBACKS_TOTAL
rag_qa_cache_hits_total = RAG_QA_CACHE_HITS_TOTAL
rag_qa_cache_misses_total = RAG_QA_CACHE_MISSES_TOTAL
rag_qa_cache_tokens_saved_total = RAG_QA_CACHE_TOKENS_SAVED_TOTAL
