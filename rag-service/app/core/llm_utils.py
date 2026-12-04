"""共享 LLM 客户端与 JSON 提取工具：统一 DeepSeek URL 规范化、可关闭 httpx 池化客户端与安全 JSON 解析。"""
import asyncio
import logging
import os
import threading
import weakref
from typing import Optional

import httpx
from langchain_deepseek import ChatDeepSeek

from app.core.config import Config

logger = logging.getLogger("rag_qa")

_sync_client_lock = threading.Lock()
_shared_sync_client: Optional[httpx.Client] = None
_async_clients: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, httpx.AsyncClient]" = (
    weakref.WeakKeyDictionary()
)


def deepseek_trust_env() -> bool:
    """默认禁用宿主机代理环境变量，避免无效本地代理拦截直连 DeepSeek；设 DEEPSEEK_TRUST_ENV=1 可显式开启。"""
    return os.getenv("DEEPSEEK_TRUST_ENV") == "1"


def resolve_deepseek_endpoint(base_url: Optional[str] = None) -> str:
    """规范化 DeepSeek Chat Completions 接口地址，兼容带或不带 /v1 与完整端点路径。"""
    raw = base_url if base_url is not None else (Config.DEEPSEEK_BASE_URL or "https://api.deepseek.com")
    base = (raw or "https://api.deepseek.com").strip().rstrip("/")
    if not base:
        return "https://api.deepseek.com/v1/chat/completions"
    if base.endswith("/chat/completions"):
        return base
    if base.endswith("/v1"):
        return f"{base}/chat/completions"
    return f"{base}/v1/chat/completions"


def is_usable_deepseek_key(api_key: Optional[str] = None) -> bool:
    """判断 API Key 是否可用于线上 LLM 调用（排除空值与测试离线占位符）。"""
    key = (api_key if api_key is not None else (Config.DEEPSEEK_API_KEY or "")).strip()
    if not key:
        return False
    low = key.lower()
    if "dummy" in low or "offline" in low or key == "sk-x":
        return False
    return True


def get_shared_sync_http_client(timeout: Optional[float] = None) -> httpx.Client:
    """获取进程级共享同步 httpx.Client，避免重复实例化导致连接/FD 泄漏。"""
    global _shared_sync_client
    req_timeout = float(timeout if timeout is not None else Config.DEEPSEEK_TIMEOUT)
    with _sync_client_lock:
        if _shared_sync_client is None or _shared_sync_client.is_closed:
            _shared_sync_client = httpx.Client(
                trust_env=deepseek_trust_env(),
                timeout=req_timeout,
            )
        return _shared_sync_client


def get_shared_async_http_client(timeout: Optional[float] = None) -> Optional[httpx.AsyncClient]:
    """获取绑定当前事件循环的共享 httpx.AsyncClient；无运行中事件循环时返回 None。"""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return None
    req_timeout = float(timeout if timeout is not None else Config.DEEPSEEK_TIMEOUT)
    client = _async_clients.get(loop)
    if client is None or client.is_closed:
        client = httpx.AsyncClient(
            trust_env=deepseek_trust_env(),
            timeout=req_timeout,
        )
        _async_clients[loop] = client
    return client


async def aclose_shared_http_clients() -> None:
    """优雅关闭所有共享的同步/异步 httpx 客户端（用于 FastAPI lifespan shutdown）。"""
    global _shared_sync_client
    with _sync_client_lock:
        if _shared_sync_client is not None and not _shared_sync_client.is_closed:
            try:
                _shared_sync_client.close()
            except Exception as exc:
                logger.debug("关闭共享 sync httpx.Client 异常（忽略）: %s", exc)
        _shared_sync_client = None

    clients = list(_async_clients.values())
    _async_clients.clear()
    for client in clients:
        if not client.is_closed:
            try:
                await client.aclose()
            except Exception as exc:
                logger.debug("关闭共享 async httpx.AsyncClient 异常（忽略）: %s", exc)


def close_shared_sync_http_client() -> None:
    """同步关闭共享的 httpx.Client。"""
    global _shared_sync_client
    with _sync_client_lock:
        if _shared_sync_client is not None and not _shared_sync_client.is_closed:
            try:
                _shared_sync_client.close()
            except Exception as exc:
                logger.debug("关闭共享 sync httpx.Client 异常（忽略）: %s", exc)
        _shared_sync_client = None


def create_deepseek_llm(temperature: float = 0.0, streaming: bool = False) -> ChatDeepSeek:
    """构造复用共享连接池的 ChatDeepSeek 实例，消除按请求/按循环泄漏 httpx 客户端。"""
    kwargs = {
        "model": Config.DEEPSEEK_MODEL,
        "temperature": temperature,
        "api_key": Config.DEEPSEEK_API_KEY,
        "streaming": streaming,
        "timeout": Config.DEEPSEEK_TIMEOUT,
        "max_retries": Config.DEEPSEEK_MAX_RETRIES,
        "http_client": get_shared_sync_http_client(),
    }
    async_client = get_shared_async_http_client()
    if async_client is not None:
        kwargs["http_async_client"] = async_client
    else:
        # 在同步初始化阶段（尚未进入 event loop）延迟到真正 async 调用时由 _ensure_* 或内部重建，
        # 这里仍传入可复用配置的 AsyncClient 以便首次直接 astream/ainvoke 可用
        kwargs["http_async_client"] = httpx.AsyncClient(
            trust_env=deepseek_trust_env(),
            timeout=Config.DEEPSEEK_TIMEOUT,
        )
    if Config.DEEPSEEK_BASE_URL:
        kwargs["api_base"] = Config.DEEPSEEK_BASE_URL
    return ChatDeepSeek(**kwargs)


def extract_first_json_object(text: Optional[str]) -> Optional[str]:
    """从模型输出中提取首个括号平衡的 JSON 对象，兼容 Markdown 代码块包裹与转义字符串。"""
    if not text:
        return None
    s = str(text)
    start = s.find("{")
    while start != -1:
        depth = 0
        in_str = False
        escaped = False
        for idx in range(start, len(s)):
            ch = s[idx]
            if in_str:
                if escaped:
                    escaped = False
                elif ch == "\\":
                    escaped = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    return s[start : idx + 1]
        start = s.find("{", start + 1)
    return None
