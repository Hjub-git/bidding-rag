"""Pytest 全局前置环境准备：确保在任何模块导入 huggingface_hub 之前启用全离线缓存与测试令牌。"""
import os

os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")
os.environ.setdefault("VECTOR_STORE", "chroma")
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
os.environ.setdefault("ANONYMIZED_TELEMETRY", "False")
os.environ.setdefault("DEEPSEEK_API_KEY", "sk-pytest-offline-dummy")
os.environ.setdefault("RAG_INTERNAL_TOKEN", "pytest-secure-internal-token-2026")

for _proxy_key in (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "http_proxy",
    "https_proxy",
    "ALL_PROXY",
    "all_proxy",
):
    os.environ.pop(_proxy_key, None)
