"""FastAPI 生产级检索与智能分析服务：SSE v2 问答、HTTP/路径入库、标书体检、合规预检与优雅停机。"""
import asyncio
from contextlib import asynccontextmanager
import hmac
import json
import logging
import os
import sys
import threading
import time
from typing import Any, Dict, List, Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse, Response, StreamingResponse
from langchain_core.messages import AIMessage, HumanMessage
from pydantic import BaseModel, Field
from prometheus_fastapi_instrumentator import Instrumentator

from app.core.circuit_breaker import deepseek_circuit_breaker
from app.core.config import Config
from app.core.llm_utils import aclose_shared_http_clients
from app.core.logging_config import current_trace_id, patch_all
from app.core.metrics import RAG_INGEST_TOTAL
from app.parsers.document_parser import parse_quotation_excel
from app.services.bidding_analyzer import BiddingAnalyzer
from app.services.collusion_agent import CollusionAgent
from app.services.compliance_agent import ComplianceAgent
from app.services.evaluation_agent import EvaluationAgent
from app.services.qa_cache import qa_cache
from app.services.qa_service import QAService
from app.services.rag_service import RAGService
from app.services.tender_docgen import TenderDocGenService

# 启动即校验（Fail-Fast）
Config.assert_retrieval_source_allowed()
Config.assert_internal_token_configured()

# 生产日志格式：补齐完整日期，force=True 避免被 uvicorn 默认配置吞掉
logging.basicConfig(
    level=getattr(logging, Config.LOG_LEVEL, logging.INFO),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
    force=True,
)
logger = logging.getLogger("rag_qa")

# 单例与可重入初始化锁（防并发冷启动双实例初始化，同时避免嵌套 getter 同线程自死锁）
_init_lock = threading.RLock()
_rag_service: Optional[RAGService] = None
_qa_service: Optional[QAService] = None
_analyzer: Optional[BiddingAnalyzer] = None
_docgen_service: Optional[TenderDocGenService] = None
_compliance_agent: Optional[ComplianceAgent] = None
_evaluation_agent: Optional[EvaluationAgent] = None
_collusion_agent: Optional[CollusionAgent] = None
_ready = False


def get_rag_service() -> RAGService:
    global _rag_service, _ready
    if _rag_service is None:
        with _init_lock:
            if _rag_service is None:
                _rag_service = RAGService()
                _ready = True
    return _rag_service


def get_qa_service() -> QAService:
    global _qa_service
    if _qa_service is None:
        with _init_lock:
            if _qa_service is None:
                rs = get_rag_service()
                qs = QAService(rs)
                patch_all(rs, qs)
                _qa_service = qs
    return _qa_service


def get_analyzer() -> BiddingAnalyzer:
    global _analyzer
    if _analyzer is None:
        with _init_lock:
            if _analyzer is None:
                _analyzer = BiddingAnalyzer(get_rag_service())
    return _analyzer


def get_docgen_service() -> TenderDocGenService:
    global _docgen_service
    if _docgen_service is None:
        with _init_lock:
            if _docgen_service is None:
                _docgen_service = TenderDocGenService()
    return _docgen_service


def get_compliance_agent() -> ComplianceAgent:
    global _compliance_agent
    if _compliance_agent is None:
        with _init_lock:
            if _compliance_agent is None:
                _compliance_agent = ComplianceAgent(get_rag_service())
    return _compliance_agent


def get_evaluation_agent() -> EvaluationAgent:
    global _evaluation_agent
    if _evaluation_agent is None:
        with _init_lock:
            if _evaluation_agent is None:
                _evaluation_agent = EvaluationAgent()
    return _evaluation_agent


def get_collusion_agent() -> CollusionAgent:
    global _collusion_agent
    if _collusion_agent is None:
        with _init_lock:
            if _collusion_agent is None:
                _collusion_agent = CollusionAgent(rag_service_provider=get_rag_service)
    return _collusion_agent


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """FastAPI 生命周期：启动时可选预加载与校验，收到 SIGTERM 时优雅关闭向量库与共享 HTTP 客户端。"""
    global _ready
    if Config.PRELOAD_ON_STARTUP:
        logger.info("[STARTUP] 正在预加载模型、向量库与问答引擎...")
        Config.validate()

        def _preload_sync():
            rs_local = get_rag_service()
            if Config.RERANK_ENABLED and rs_local.reranker is not None:
                rs_local.reranker.preload()
            get_qa_service()
            get_analyzer()
            return rs_local

        rs = await asyncio.to_thread(_preload_sync)
        _ready = True
        logger.info("[STARTUP] 预加载完成，backend=%s rerank=%s",
                    rs.store_backend, bool(rs.reranker and rs.reranker.is_available))
    try:
        yield
    finally:
        logger.info("[LIFESPAN] 收到退出信号，开始优雅关闭向量存储与共享 HTTP 客户端...")
        if _rag_service is not None:
            _rag_service.close()
        await aclose_shared_http_clients()
        if _qa_service is not None and _qa_service.langfuse is not None:
            try:
                _qa_service.langfuse.flush()
            except Exception:
                pass
        _ready = False
        logger.info("[LIFESPAN] 优雅关闭完成")


app = FastAPI(title="招投标 RAG 智能问答与合规分析服务", version="2.0.0", lifespan=lifespan)

# Prometheus 指标导出（QPS、各路由耗时直方图、活跃并发与状态码分布）
Instrumentator(
    should_group_status_codes=False,
    should_ignore_untemplated=True,
    should_instrument_requests_inprogress=True,
    inprogress_name="rag_http_requests_inprogress",
).instrument(app).expose(app, endpoint="/metrics", include_in_schema=False)


@app.middleware("http")
async def exception_middleware(request: Request, call_next):
    try:
        return await call_next(request)
    except HTTPException:
        raise
    except ValueError as e:
        return JSONResponse(status_code=400, content={"detail": str(e)})
    except Exception as e:
        logger.exception("未捕获异常: %s", e)
        return JSONResponse(status_code=500, content={"detail": "服务器内部错误"})


def require_internal_token(request: Request) -> None:
    """校验 X-Internal-Token；缺失或不匹配 → 401。"""
    got = request.headers.get("X-Internal-Token", "")
    if not got or not hmac.compare_digest(got, Config.INTERNAL_TOKEN):
        logger.warning("拒绝未授权请求：%s %s（X-Internal-Token 缺失或错误）",
                       request.method, request.url.path)
        raise HTTPException(status_code=401, detail="缺少或错误的内部服务令牌（X-Internal-Token）")


api = APIRouter(dependencies=[Depends(require_internal_token)])


class FileWrapper:
    def __init__(self, filename: str, content: bytes):
        self.name = filename
        self._content = content

    def getvalue(self) -> bytes:
        return self._content


class ChatRequest(BaseModel):
    query: str
    tender_id: Optional[int] = None
    chat_history: Optional[List[dict]] = []


class IngestRequest(BaseModel):
    doc_id: Optional[int] = None
    tender_id: Optional[int] = None
    file_path: str


class AnalyzeRequest(BaseModel):
    tender_id: Optional[int] = None


class ComplianceCheckRequest(BaseModel):
    tender_id: Optional[int] = None
    bid_content: str = ""


class ComplianceAnalyzeRequest(BaseModel):
    tender_id: int
    tender_doc_id: Optional[int] = None
    bid_id: int
    bid_doc_id: Optional[int] = None
    bid_content: Optional[str] = None


class TenderGenerateRequest(BaseModel):
    tender_id: Optional[int] = None
    template_id: str = "public_tender"
    params: Dict[str, Any] = Field(default_factory=dict)
    scoring_weights: Optional[Any] = None
    qualifications: Optional[Any] = None
    run_audit: bool = True
    run_soft_rules: bool = True


class TenderAuditRequest(BaseModel):
    tender_id: Optional[int] = None
    template_id: Optional[str] = None
    params: Dict[str, Any] = Field(default_factory=dict)
    scoring_weights: Optional[Any] = None
    sections: List[Dict[str, Any]] = Field(default_factory=list)
    run_soft_rules: bool = True


class TenderExportDocxRequest(BaseModel):
    title: str = "招标文件"
    project_number: str = ""
    sections: List[Dict[str, Any]] = Field(default_factory=list)


class EvaluationCalculateRequest(BaseModel):
    tender_id: int
    bids_data: List[Dict[str, Any]] = Field(default_factory=list)
    compliance_reports: Optional[Any] = None
    scoring_rules: Optional[Dict[str, Any]] = None
    tender_info: Optional[Dict[str, Any]] = None
    expert_consensus_scores: Optional[List[Dict[str, Any]]] = None


class EvaluationExportDocxRequest(BaseModel):
    report_data: Dict[str, Any]


class CollusionAnalyzeRequest(BaseModel):
    tender_id: int
    bids_data: List[Dict[str, Any]] = Field(default_factory=list)
    tender_doc_id: Optional[int] = None
    template_texts: Optional[List[str]] = None


class LocalFile:
    def __init__(self, path: str):
        self.name = os.path.basename(path)
        max_bytes = Config.MAX_FILE_SIZE_MB * 1024 * 1024
        size = os.path.getsize(path)
        if size > max_bytes:
            raise ValueError(f"文件过大，最大支持{Config.MAX_FILE_SIZE_MB}MB")
        with open(path, "rb") as f:
            self._content = f.read()

    def getvalue(self) -> bytes:
        return self._content


# ── 健康探针（区分存活 liveness 与就绪 readiness，同时保留 /api/health 向后兼容）──

@app.get("/api/health")
def health_check():
    return {
        "status": "ok",
        "ready": _ready,
        "store": _rag_service.store_backend if _rag_service else Config.VECTOR_STORE,
        "rerank_enabled": Config.RERANK_ENABLED,
    }


@app.get("/api/health/live")
def liveness_check():
    return {"status": "alive"}


@app.get("/api/health/ready")
def readiness_check():
    if not Config.DEEPSEEK_API_KEY:
        return JSONResponse(status_code=503, content={"status": "not_ready", "reason": "missing_api_key"})
    if _rag_service is None:
        if Config.PRELOAD_ON_STARTUP:
            return JSONResponse(status_code=503, content={"status": "not_ready", "reason": "initializing"})
        return {"status": "ready", "mode": "lazy"}
    ok, detail = _rag_service.health_check()
    if not ok:
        return JSONResponse(status_code=503, content={"status": "not_ready", "reason": detail})
    return {
        "status": "ready",
        "store": _rag_service.store_backend,
        "rerank_ready": bool(_rag_service.reranker and _rag_service.reranker.is_available),
    }


def _sse(obj) -> str:
    return f"data: {json.dumps(obj, ensure_ascii=False)}\n\n"


@api.post("/api/chat")
async def chat(request: ChatRequest, req: Request):
    query = (request.query or "").strip()
    if not query:
        raise HTTPException(status_code=400, detail="问题不能为空")
    if len(query) > 2000:
        raise HTTPException(status_code=400, detail="问题长度不能超过 2000 字符")
    if request.tender_id is None:
        raise HTTPException(status_code=400, detail="tender_id 不能为空")

    trace_id = req.headers.get("X-Trace-Id", "") or "-"
    current_trace_id.set(trace_id)
    logger.info("trace_id=%s tender_id=%s event=chat_start", trace_id, request.tender_id)

    # 限制历史条数与单条长度，防止恶意超长上下文打爆 Token
    history_messages = []
    raw_history = request.chat_history or []
    for msg_dict in raw_history[-(Config.MAX_CHAT_HISTORY_TURNS * 2) :]:
        if not isinstance(msg_dict, dict):
            continue
        role = msg_dict.get("role")
        content = msg_dict.get("content")
        if not isinstance(content, str) or not content.strip():
            continue
        trimmed = content[:2000]
        if role == "user":
            history_messages.append(HumanMessage(content=trimmed))
        elif role == "assistant":
            history_messages.append(AIMessage(content=trimmed))

    async def generate():
        yield _sse({"type": "meta", "trace_id": trace_id, "tender_id": request.tender_id})
        try:
            qa_service = await asyncio.to_thread(get_qa_service)
            async for ev in qa_service.execute_stream_async(
                query, chat_history=history_messages, tender_id=request.tender_id
            ):
                yield _sse(ev)
        except Exception as e:
            logger.exception("trace_id=%s 问答失败", trace_id)
            yield _sse({"type": "error", "code": "INTERNAL", "message": "问答服务暂时不可用，请稍后重试"})

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={"X-Accel-Buffering": "no", "Cache-Control": "no-cache, no-transform"},
    )


@api.get("/api/documents")
def list_documents(tender_id: Optional[int] = None):
    if tender_id is None:
        raise HTTPException(status_code=400, detail="tender_id 不能为空")
    return get_rag_service().get_all_documents(tender_id=tender_id)


def _read_upload_limited(upload_file: UploadFile, max_mb: int) -> bytes:
    """流式读取上传文件，超过上限立即中断，杜绝先全量读内存再校验导致的 OOM。"""
    max_bytes = max_mb * 1024 * 1024
    chunks = []
    total = 0
    while True:
        buf = upload_file.file.read(1024 * 1024)
        if not buf:
            break
        total += len(buf)
        if total > max_bytes:
            raise HTTPException(status_code=400, detail=f"文件过大，最大支持{max_mb}MB")
        chunks.append(buf)
    return b"".join(chunks)


@api.post("/api/ingest/upload")
def ingest_upload(
    doc_id: Optional[int] = Form(None),
    tender_id: Optional[int] = Form(None),
    file: UploadFile = File(...),
):
    """跨容器解耦入库端点：直接接收 HTTP Multipart 文件流，原子版本切换（写入成功后再清理旧版本）。"""
    if tender_id is None or doc_id is None:
        raise HTTPException(status_code=400, detail="doc_id / tender_id 不能为空")
    filename = file.filename or ""
    if not filename or "." not in filename:
        raise HTTPException(status_code=400, detail="文件名无效")
    ext = filename.rsplit(".", 1)[-1].lower()
    if ext not in Config.ALLOWED_EXTENSIONS:
        raise HTTPException(status_code=400, detail=f"不支持格式：{ext}")

    file_content = _read_upload_limited(file, Config.MAX_FILE_SIZE_MB)
    if not file_content:
        raise HTTPException(status_code=400, detail="文件为空")

    rs = get_rag_service()
    try:
        meta = rs.process_document(
            FileWrapper(filename, file_content),
            doc_id=doc_id,
            tender_id=tender_id,
            replace_existing=True,
        )
        RAG_INGEST_TOTAL.labels(status="success", file_type=ext).inc()
    except ValueError as e:
        RAG_INGEST_TOTAL.labels(status="rejected", file_type=ext).inc()
        raise HTTPException(status_code=400, detail=str(e))
    except Exception:
        RAG_INGEST_TOTAL.labels(status="error", file_type=ext).inc()
        logger.exception("ingest_upload 失败 doc_id=%s", doc_id)
        raise HTTPException(status_code=500, detail="文档解析入库失败")

    return {
        "status": "ready",
        "doc_id": doc_id,
        "tender_id": tender_id,
        "chunks": meta.get("chunks", 0),
        "page_count": meta.get("page_count"),
    }


@api.post("/api/ingest")
def ingest(request: IngestRequest):
    """按落盘路径入库（向后兼容旧版共享卷/单机模式，补强 realpath 防穿越与原子版本切换）。"""
    if request.tender_id is None or request.doc_id is None:
        raise HTTPException(status_code=400, detail="doc_id / tender_id 不能为空")

    root = os.path.realpath(Config.DATA_ROOT)
    path = os.path.realpath(request.file_path)
    if not (path == root or path.startswith(root + os.sep)):
        raise HTTPException(status_code=400, detail="文件路径不在数据根目录内")
    if not os.path.isfile(path):
        raise HTTPException(status_code=404, detail="文件不存在")

    rel = os.path.relpath(path, root)
    first_seg = rel.split(os.sep)[0]
    if first_seg != str(request.tender_id):
        raise HTTPException(status_code=400, detail="文件路径与 tender_id 不匹配")

    ext = os.path.splitext(path)[1].lstrip(".").lower() or "unknown"
    rs = get_rag_service()
    try:
        meta = rs.process_document(
            LocalFile(path),
            doc_id=request.doc_id,
            tender_id=request.tender_id,
            replace_existing=True,
        )
        RAG_INGEST_TOTAL.labels(status="success", file_type=ext).inc()
    except ValueError as e:
        RAG_INGEST_TOTAL.labels(status="rejected", file_type=ext).inc()
        raise HTTPException(status_code=400, detail=str(e))
    except Exception:
        RAG_INGEST_TOTAL.labels(status="error", file_type=ext).inc()
        logger.exception("ingest 失败 doc_id=%s", request.doc_id)
        raise HTTPException(status_code=500, detail="文档解析入库失败")

    return {
        "status": "ready",
        "doc_id": request.doc_id,
        "tender_id": request.tender_id,
        "chunks": meta.get("chunks", 0),
        "page_count": meta.get("page_count"),
    }


@api.delete("/api/documents/{doc_name}")
def delete_document(doc_name: str, tender_id: Optional[int] = None):
    if tender_id is None:
        raise HTTPException(status_code=400, detail="tender_id 不能为空")

    rs = get_rag_service()
    if rs.store_backend == "qdrant":
        docs = rs.get_all_documents(tender_id=tender_id)
        matched = any(str(d.get("doc_id")) == doc_name or d.get("name") == doc_name for d in docs)
        if not matched:
            raise HTTPException(status_code=404, detail=f"文档不存在或不属于该项目：{doc_name}")
        rs.delete_document(doc_name, tender_id=tender_id)
        return {"message": "删除成功", "filename": doc_name, "tender_id": tender_id}

    info = rs.doc_chunk_map.get(doc_name)
    if info is None:
        raise HTTPException(status_code=404, detail=f"文档不存在：{doc_name}")
    owner = info.get("tender_id")
    if owner != tender_id:
        logger.warning("拒绝跨项目删除：doc=%s 归属 tender=%s，请求 tender=%s", doc_name, owner, tender_id)
        raise HTTPException(status_code=400, detail="文档不属于该项目")

    rs.delete_document(doc_name, tender_id=tender_id)
    return {"message": "删除成功", "filename": doc_name, "tender_id": tender_id}


# ── 招投标垂直智能分析端点（标书体检 & 投标合规预检）──

@api.post("/api/analyze")
async def analyze_tender(request: AnalyzeRequest):
    if request.tender_id is None:
        raise HTTPException(status_code=400, detail="tender_id 不能为空")
    try:
        analyzer = await asyncio.to_thread(get_analyzer)
        return await analyzer.analyze_tender(request.tender_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception:
        logger.exception("标书结构化体检失败 tender_id=%s", request.tender_id)
        raise HTTPException(status_code=500, detail="标书体检分析失败")


@api.post("/api/compliance-check")
async def compliance_check(request: ComplianceCheckRequest):
    if request.tender_id is None:
        raise HTTPException(status_code=400, detail="tender_id 不能为空")
    if not (request.bid_content or "").strip():
        raise HTTPException(status_code=400, detail="投标响应内容不能为空")
    try:
        analyzer = await asyncio.to_thread(get_analyzer)
        return await analyzer.check_compliance(request.tender_id, request.bid_content)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception:
        logger.exception("投标合规预检失败 tender_id=%s", request.tender_id)
        raise HTTPException(status_code=500, detail="投标合规预检失败")


@api.post("/api/compliance/analyze")
async def analyze_compliance_endpoint(request: ComplianceAnalyzeRequest):
    """Phase 3: 跨文档合规比对与结构化偏离表生成 Agent 端点。"""
    if request.tender_id is None:
        raise HTTPException(status_code=400, detail="tender_id 不能为空")
    if request.bid_id is None:
        raise HTTPException(status_code=400, detail="bid_id 不能为空")
    try:
        agent = await asyncio.to_thread(get_compliance_agent)
        return await agent.analyze_compliance(
            tender_id=request.tender_id,
            bid_id=request.bid_id,
            tender_doc_id=request.tender_doc_id,
            bid_doc_id=request.bid_doc_id,
            bid_content=request.bid_content,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception:
        logger.exception("跨文档合规比对失败 tender_id=%s bid_id=%s", request.tender_id, request.bid_id)
        raise HTTPException(status_code=500, detail="跨文档合规比对失败")


# ── Phase 2（场景 6）：招标文件智能生成、合规自审与 Word 导出 ──

@api.get("/api/tender/templates")
def list_tender_templates():
    try:
        return {"templates": get_docgen_service().list_templates()}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception:
        logger.exception("获取招标文件模板列表失败")
        raise HTTPException(status_code=500, detail="获取模板列表失败")


@api.post("/api/tender/generate")
async def generate_tender_document(request: TenderGenerateRequest):
    try:
        docgen_service = await asyncio.to_thread(get_docgen_service)
        return await docgen_service.generate(
            tender_id=request.tender_id,
            template_id=request.template_id,
            params=request.params,
            scoring_weights=request.scoring_weights,
            qualifications=request.qualifications,
            run_audit=request.run_audit,
            run_soft_rules=request.run_soft_rules,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception:
        logger.exception("招标文件智能生成失败 tender_id=%s template_id=%s",
                         request.tender_id, request.template_id)
        raise HTTPException(status_code=500, detail="招标文件智能生成失败")


@api.post("/api/tender/audit")
async def audit_tender_document(request: TenderAuditRequest):
    try:
        docgen_service = await asyncio.to_thread(get_docgen_service)
        return await docgen_service.audit(
            tender_id=request.tender_id,
            params=request.params,
            scoring_weights=request.scoring_weights,
            sections=request.sections,
            run_soft_rules=request.run_soft_rules,
            template_id=request.template_id,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception:
        logger.exception("招标文件合规自审失败 tender_id=%s", request.tender_id)
        raise HTTPException(status_code=500, detail="招标文件合规自审失败")


@api.post("/api/tender/export-docx")
def export_tender_docx(request: TenderExportDocxRequest):
    if not request.sections:
        raise HTTPException(status_code=400, detail="导出章节列表（sections）不能为空")
    try:
        docx_bytes = get_docgen_service().export_docx(
            title=request.title,
            project_number=request.project_number,
            sections=request.sections,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception:
        logger.exception("招标文件 Word 导出失败 title=%s", request.title)
        raise HTTPException(status_code=500, detail="招标文件 Word 导出失败")

    base_name = (request.project_number or request.title or "tender_document").strip()
    safe_name = f"{base_name}.docx".replace("\r", "").replace("\n", "").replace('"', "")
    return Response(
        content=docx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={
            "Content-Disposition": (
                'attachment; filename="tender_document.docx"; '
                f"filename*=UTF-8''{quote(safe_name)}"
            )
        },
    )


# ── Phase 4：专家评标打分、综合评审报告生成与 Word 导出 ──

@api.post("/api/evaluation/calculate")
def calculate_evaluation(request: EvaluationCalculateRequest):
    try:
        agent = get_evaluation_agent()
        return agent.calculate_scores(
            tender_id=request.tender_id,
            bids_data=request.bids_data,
            compliance_reports=request.compliance_reports,
            scoring_rules=request.scoring_rules,
            tender_info=request.tender_info,
            expert_consensus_scores=request.expert_consensus_scores,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception:
        logger.exception("评标打分计算失败 tender_id=%s", request.tender_id)
        raise HTTPException(status_code=500, detail="评标打分计算失败，请稍后重试")


@api.post("/api/evaluation/export-docx")
def export_evaluation_docx(request: EvaluationExportDocxRequest):
    if not request.report_data:
        raise HTTPException(status_code=400, detail="评审报告数据（report_data）不能为空")
    try:
        agent = get_evaluation_agent()
        docx_bytes = agent.generate_evaluation_docx(request.report_data)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception:
        logger.exception("评标报告 Word 导出失败")
        raise HTTPException(status_code=500, detail="评标报告 Word 导出失败，请稍后重试")

    base_name = request.report_data.get("report_title") or "evaluation_report"
    safe_name = f"{base_name}.docx".replace("\r", "").replace("\n", "").replace('"', "")
    return Response(
        content=docx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={
            "Content-Disposition": (
                'attachment; filename="evaluation_report.docx"; '
                f"filename*=UTF-8''{quote(safe_name)}"
            )
        },
    )


# ── P0：围标串标与雷同性排查引擎端点 ──

@api.post("/api/collusion/analyze")
def analyze_collusion(request: CollusionAnalyzeRequest):
    try:
        agent = get_collusion_agent()
        return agent.detect_collusion(
            tender_id=request.tender_id,
            bids_data=request.bids_data,
            tender_doc_id=request.tender_doc_id,
            template_texts=request.template_texts,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception:
        logger.exception("围标串标排查分析失败 tender_id=%s", request.tender_id)
        raise HTTPException(status_code=500, detail="围标串标排查分析失败，请稍后重试")


@api.post("/api/quotation/parse")
def parse_quotation_endpoint(file: UploadFile = File(...)):
    """解析投标报价清单 Excel（.xlsx/.xlsm），提取标准化分项单价与总金额供串标分析使用。"""
    filename = file.filename or ""
    if not filename or "." not in filename:
        raise HTTPException(status_code=400, detail="文件名无效")
    ext = filename.rsplit(".", 1)[-1].lower()
    if ext not in ("xlsx", "xlsm"):
        raise HTTPException(status_code=400, detail="仅支持 .xlsx 或 .xlsm 格式的报价清单文件")

    file_content = _read_upload_limited(file, Config.MAX_FILE_SIZE_MB)
    if not file_content:
        raise HTTPException(status_code=400, detail="文件为空")

    try:
        return parse_quotation_excel(file_content, filename=filename)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception:
        logger.exception("报价清单解析失败 filename=%s", filename)
        raise HTTPException(status_code=500, detail="报价清单解析失败，请稍后重试")


# ── 优雅关闭端点（保留兼容 stop-all.ps1；Docker 中主要由 lifespan 响应 SIGTERM）──

_SHUTDOWN_EXIT_DELAY = 0.30


def _schedule_exit(delay=_SHUTDOWN_EXIT_DELAY, code=0):
    def _run():
        time.sleep(delay)
        logging.shutdown()
        for stream in (sys.stdout, sys.stderr):
            try:
                stream.flush()
            except Exception:
                pass
        os._exit(code)

    threading.Thread(target=_run, name="graceful-shutdown", daemon=True).start()


@api.get("/api/governance/metrics")
def governance_metrics():
    """返回 DeepSeek LLM 熔断器状态与 doc_version 一致性问答缓存统计（受 X-Internal-Token 保护）。"""
    return {
        "circuit_breaker": deepseek_circuit_breaker.get_stats(),
        "qa_cache": qa_cache.get_stats(),
    }


@api.post("/api/shutdown", include_in_schema=False)
def shutdown():
    pid = os.getpid()
    rs = _rag_service
    if rs is not None:
        rs.close()
    _schedule_exit()
    return {"status": "shutting_down", "pid": pid}


app.include_router(api)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host=Config.HOST, port=Config.PORT)
