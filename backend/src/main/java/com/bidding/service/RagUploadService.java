package com.bidding.service;

import com.baomidou.mybatisplus.core.conditions.query.LambdaQueryWrapper;
import com.baomidou.mybatisplus.core.toolkit.IdWorker;
import com.bidding.common.BusinessException;
import com.bidding.common.ResultCode;
import com.bidding.common.Roles;
import com.bidding.config.RagClientConfig;
import com.bidding.entity.TenderDocument;
import com.bidding.mapper.TenderAnalysisMapper;
import com.bidding.mapper.TenderDocumentMapper;
import com.bidding.entity.TenderAnalysis;
import com.bidding.security.SecurityUtil;
import com.fasterxml.jackson.databind.ObjectMapper;
import lombok.extern.slf4j.Slf4j;
import org.springframework.beans.factory.annotation.Qualifier;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.boot.context.event.ApplicationReadyEvent;
import org.springframework.context.event.EventListener;
import org.springframework.scheduling.concurrent.ThreadPoolTaskExecutor;
import org.springframework.stereotype.Service;
import org.springframework.web.multipart.MultipartFile;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.net.URI;
import java.net.URLEncoder;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.time.Duration;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.UUID;

/**
 * 招标文件上传、异步/同步入库、文档列表管理、删除与鉴权原文下载。
 *
 * <p>容器化关键改进：
 * 1. 默认通过 HTTP Multipart（{@code POST /api/ingest/upload}）直接将文件字节流发给 Python，
 *    彻底解除 backend 与 rag-service 必须共享同一宿主机目录的强耦合；
 * 2. 数据库 {@code stored_path} 改存相对路径（{@code {tenderId}/{docId}_{safeName}}），兼容容器迁移；
 * 3. 支持 {@code async=true} 异步后台入库，前端实时轮询 {@code status: ingesting → ready / failed}。
 */
@Slf4j
@Service
public class RagUploadService {

    private static final Set<String> ALLOWED_EXT = Set.of("pdf", "docx", "pptx", "xlsx", "txt");
    private static final long MAX_BYTES = 50L * 1024 * 1024;

    private final TenderDocumentMapper tenderDocumentMapper;
    private final TenderAnalysisMapper tenderAnalysisMapper;
    private final ObjectMapper objectMapper;
    private final RagClientConfig ragClientConfig;
    private final HttpClient httpClient;
    private final ThreadPoolTaskExecutor ingestExecutor;

    @Value("${rag.upload.data-root:../rag-service/data}")
    private String dataRoot;

    @Value("${rag.upload.transport:multipart}")
    private String transportMode;

    public RagUploadService(TenderDocumentMapper tenderDocumentMapper,
                            TenderAnalysisMapper tenderAnalysisMapper,
                            ObjectMapper objectMapper,
                            RagClientConfig ragClientConfig,
                            HttpClient ragHttpClient,
                            @Qualifier("ragIngestExecutor") ThreadPoolTaskExecutor ragIngestExecutor) {
        this.tenderDocumentMapper = tenderDocumentMapper;
        this.tenderAnalysisMapper = tenderAnalysisMapper;
        this.objectMapper = objectMapper;
        this.ragClientConfig = ragClientConfig;
        this.httpClient = ragHttpClient;
        this.ingestExecutor = ragIngestExecutor;
    }

    public TenderDocument upload(Long tenderId, MultipartFile file) {
        return upload(tenderId, file, false);
    }

    public TenderDocument upload(Long tenderId, MultipartFile file, boolean asyncMode) {
        String original = validateUploadFile(file);

        TenderDocument doc = tenderDocumentMapper.selectOne(
                new LambdaQueryWrapper<TenderDocument>()
                        .eq(TenderDocument::getTenderId, tenderId)
                        .eq(TenderDocument::getFileName, original)
                        .eq(TenderDocument::getDocType, "TENDER"));
        if (doc == null) {
            doc = new TenderDocument();
            doc.setTenderId(tenderId);
            doc.setDocId(IdWorker.getId());
            doc.setFileName(original);
            doc.setStoredPath("");
            doc.setStatus("queued");
            doc.setDocType("TENDER");
            doc.setBidId(null);
            tenderDocumentMapper.insert(doc);
        }
        Long docId = doc.getDocId();
        String safeName = docId + "_" + safeFileName(original);
        return persistAndIngest(doc, tenderId, original, safeName, file, asyncMode, true);
    }

    /**
     * 投标文件专用上传与向量入库：
     * 1. 沿用统一格式白名单、大小上限与路径穿越校验；
     * 2. 生成全局唯一 {@code docId} 并在 {@code stored_path} 中标记 {@code {tenderId}/bid_{bidId}_{docId}_{safeName}}，
     *    同时写入 {@code doc_type='BID'} 与 {@code bid_id} 精确隔离；
     * 3. 同步或异步调用 Python RAG 入库，返回已入库或入库中的 {@link TenderDocument}。
     */
    public TenderDocument uploadBidDocument(Long tenderId, Long bidId, MultipartFile file, boolean asyncMode) {
        String original = validateUploadFile(file);

        TenderDocument doc = new TenderDocument();
        doc.setTenderId(tenderId);
        doc.setDocId(IdWorker.getId());
        doc.setFileName(original);
        doc.setStoredPath("");
        doc.setStatus("queued");
        doc.setDocType("BID");
        doc.setBidId(bidId);
        tenderDocumentMapper.insert(doc);

        Long docId = doc.getDocId();
        String safeName = "bid_" + bidId + "_" + docId + "_" + safeFileName(original);
        return persistAndIngest(doc, tenderId, original, safeName, file, asyncMode, false);
    }

    /**
     * 启动期僵尸文档恢复：将上次进程异常退出遗留的 {@code ingesting} 状态文档标记为 {@code failed}，
     * 避免前端文档列表永久停留在“解析中”。异常全捕获以确保不影响单测与容器启动。
     */
    @EventListener(ApplicationReadyEvent.class)
    public void recoverStaleIngestingDocuments() {
        try {
            List<TenderDocument> staleDocs = tenderDocumentMapper.selectList(
                    new LambdaQueryWrapper<TenderDocument>()
                            .eq(TenderDocument::getStatus, "ingesting"));
            if (staleDocs == null || staleDocs.isEmpty()) {
                return;
            }
            for (TenderDocument doc : staleDocs) {
                doc.setStatus("failed");
                tenderDocumentMapper.updateById(doc);
                log.warn("启动僵尸恢复：检测到上次服务异常中断遗留的 ingesting 文档，已标记为 failed（请重新上传）tender_id={} doc_id={} file={}",
                        doc.getTenderId(), doc.getDocId(), doc.getFileName());
            }
            log.info("启动僵尸文档恢复完成，共重置 {} 条遗留 ingesting 记录为 failed", staleDocs.size());
        } catch (Exception e) {
            log.warn("启动恢复僵尸 ingesting 文档失败（已忽略，不阻断启动）: {}", e.getMessage());
        }
    }

    private String validateUploadFile(MultipartFile file) {
        if (file == null) {
            throw new BusinessException(ResultCode.BAD_REQUEST, "上传文件不能为空");
        }
        String original = file.getOriginalFilename();
        if (original == null || original.isBlank()) {
            throw new BusinessException(ResultCode.BAD_REQUEST, "文件名不能为空");
        }
        if (file.isEmpty()) {
            throw new BusinessException(ResultCode.BAD_REQUEST, "文件为空");
        }
        String ext = extensionOf(original);
        if (!ALLOWED_EXT.contains(ext)) {
            throw new BusinessException(ResultCode.BAD_REQUEST, "不支持格式：" + ext);
        }
        if (file.getSize() > MAX_BYTES) {
            throw new BusinessException(ResultCode.BAD_REQUEST, "文件过大，最大 50MB");
        }
        return original;
    }

    private TenderDocument persistAndIngest(TenderDocument doc, Long tenderId, String original,
                                            String safeName, MultipartFile file,
                                            boolean asyncMode, boolean invalidateTenderAnalysis) {
        Long docId = doc.getDocId();
        String relativePath = tenderId + "/" + safeName;
        Path rootAbs = Paths.get(dataRoot).toAbsolutePath().normalize();
        Path target;
        byte[] fileBytes;
        try {
            Path dir = rootAbs.resolve(String.valueOf(tenderId));
            Files.createDirectories(dir);
            target = dir.resolve(safeName).normalize();
            if (!target.startsWith(rootAbs)) {
                throw new BusinessException(ResultCode.BAD_REQUEST, "非法文件路径");
            }
            fileBytes = file.getBytes();
            Files.write(target, fileBytes);
        } catch (BusinessException e) {
            markFailed(doc, e.getMessage());
            throw e;
        } catch (IOException e) {
            markFailed(doc, "落盘失败：" + e.getMessage());
            throw new BusinessException(ResultCode.INTERNAL_ERROR, "文件保存失败");
        }

        doc.setStoredPath(relativePath);
        doc.setStatus("ingesting");
        tenderDocumentMapper.updateById(doc);

        if (asyncMode) {
            final TenderDocument asyncDoc = doc;
            final Path finalTarget = target;
            ingestExecutor.execute(() -> {
                try {
                    IngestResult res = sendToPython(docId, tenderId, original, fileBytes, finalTarget.toString());
                    finishReady(asyncDoc, res, invalidateTenderAnalysis);
                } catch (Exception e) {
                    markFailed(asyncDoc, e.getMessage());
                }
            });
            return doc;
        }

        IngestResult res;
        try {
            res = sendToPython(docId, tenderId, original, fileBytes, target.toString());
        } catch (BusinessException e) {
            markFailed(doc, e.getMessage());
            throw e;
        }
        finishReady(doc, res, invalidateTenderAnalysis);
        return doc;
    }

    public List<TenderDocument> listDocuments(Long tenderId) {
        // 仅返回招标文件列表，按 doc_type='TENDER' 精确隔离投标文件
        return tenderDocumentMapper.selectList(
                new LambdaQueryWrapper<TenderDocument>()
                        .eq(TenderDocument::getTenderId, tenderId)
                        .eq(TenderDocument::getDocType, "TENDER")
                        .orderByDesc(TenderDocument::getUpdatedAt));
    }

    public void deleteDocument(Long tenderId, Long docId) {
        TenderDocument doc = tenderDocumentMapper.selectOne(
                new LambdaQueryWrapper<TenderDocument>()
                        .eq(TenderDocument::getTenderId, tenderId)
                        .eq(TenderDocument::getDocId, docId));
        if (doc == null) {
            throw new BusinessException(ResultCode.NOT_FOUND, "文档不存在");
        }

        // 先删除 Python 向量索引（404 视为已不存在，继续清理 DB 与磁盘）
        try {
            String url = ragClientConfig.getPythonBaseUrl() + "/api/documents/"
                    + URLEncoder.encode(String.valueOf(docId), StandardCharsets.UTF_8)
                    + "?tender_id=" + tenderId;
            HttpRequest req = HttpRequest.newBuilder(URI.create(url))
                    .timeout(Duration.ofSeconds(30))
                    .header("X-Internal-Token", ragClientConfig.getInternalToken())
                    .DELETE()
                    .build();
            HttpResponse<String> resp = httpClient.send(req, HttpResponse.BodyHandlers.ofString());
            if (resp.statusCode() != 200 && resp.statusCode() != 404) {
                throw new BusinessException(ResultCode.INTERNAL_ERROR, "删除向量索引失败：" + resp.statusCode());
            }
        } catch (BusinessException e) {
            throw e;
        } catch (Exception e) {
            throw new BusinessException(ResultCode.INTERNAL_ERROR, "调用向量删除服务失败");
        }

        // 删除本地物理文件（兼容相对路径与历史绝对路径）
        try {
            Path p = resolveStoredPath(doc.getStoredPath());
            if (p != null) {
                Files.deleteIfExists(p);
            }
        } catch (Exception e) {
            log.warn("删除物理文件失败 doc_id={}: {}", docId, e.getMessage());
        }

        tenderDocumentMapper.deleteById(doc.getId());
        // 文档变更后失效该项目缓存的标书体检报告
        invalidateAnalysisCache(tenderId);
        log.info("文档已删除 tender_id={} doc_id={}", tenderId, docId);
    }

    public ResolvedFile resolveDocumentFile(Long tenderId, Long docId) {
        TenderDocument doc = tenderDocumentMapper.selectOne(
                new LambdaQueryWrapper<TenderDocument>()
                        .eq(TenderDocument::getTenderId, tenderId)
                        .eq(TenderDocument::getDocId, docId));
        if (doc == null) {
            throw new BusinessException(ResultCode.NOT_FOUND, "文档不存在");
        }
        // 投标私有文件严禁被投标厂家通过招标文档预览端点横向读取
        if ("BID".equalsIgnoreCase(doc.getDocType())
                || (doc.getStoredPath() != null && doc.getStoredPath().contains("/bid_"))) {
            String role = null;
            try {
                role = SecurityUtil.getCurrentRole();
            } catch (BusinessException ignored) {
            }
            if (Roles.MANUFACTURER.equalsIgnoreCase(role)) {
                throw new BusinessException(ResultCode.FORBIDDEN, "无权访问投标私有文件");
            }
        }
        Path path = resolveStoredPath(doc.getStoredPath());
        if (path == null || !Files.isRegularFile(path)) {
            throw new BusinessException(ResultCode.NOT_FOUND, "原始文档文件不存在");
        }
        return new ResolvedFile(doc.getFileName(), path);
    }

    private Path resolveStoredPath(String storedPath) {
        if (storedPath == null || storedPath.isBlank()) {
            return null;
        }
        Path rootAbs = Paths.get(dataRoot).toAbsolutePath().normalize();
        Path p = Paths.get(storedPath);
        Path resolved = p.isAbsolute() ? p.normalize() : rootAbs.resolve(p).normalize();
        if (!resolved.startsWith(rootAbs)) {
            throw new BusinessException(ResultCode.BAD_REQUEST, "非法文档路径");
        }
        return resolved;
    }

    private void finishReady(TenderDocument doc, IngestResult res, boolean invalidateTenderAnalysis) {
        doc.setChunkCount(res.chunks);
        doc.setPageCount(res.pageCount);
        doc.setStatus("ready");
        tenderDocumentMapper.updateById(doc);
        if (invalidateTenderAnalysis) {
            invalidateAnalysisCache(doc.getTenderId());
        }
        log.info("上传入库完成 tender_id={} doc_id={} file={} chunks={} pages={}",
                doc.getTenderId(), doc.getDocId(), doc.getFileName(), res.chunks, res.pageCount);
    }

    private void invalidateAnalysisCache(Long tenderId) {
        try {
            tenderAnalysisMapper.delete(
                    new LambdaQueryWrapper<TenderAnalysis>().eq(TenderAnalysis::getTenderId, tenderId));
        } catch (Exception ignored) {
        }
    }

    private IngestResult sendToPython(Long docId, Long tenderId, String fileName,
                                      byte[] fileBytes, String absolutePath) {
        if ("local_path".equalsIgnoreCase(transportMode)) {
            return callIngestByPath(docId, tenderId, absolutePath);
        }
        return callIngestMultipart(docId, tenderId, fileName, fileBytes);
    }

    private IngestResult callIngestMultipart(Long docId, Long tenderId, String fileName, byte[] fileBytes) {
        try {
            String boundary = "----BiddingRagBoundary" + UUID.randomUUID().toString().replace("-", "");
            byte[] body = buildMultipartBody(boundary, docId, tenderId, fileName, fileBytes);

            HttpRequest request = HttpRequest.newBuilder(
                            URI.create(ragClientConfig.getPythonBaseUrl() + "/api/ingest/upload"))
                    .timeout(Duration.ofMinutes(5))
                    .header("Content-Type", "multipart/form-data; boundary=" + boundary)
                    .header("X-Internal-Token", ragClientConfig.getInternalToken())
                    .POST(HttpRequest.BodyPublishers.ofByteArray(body))
                    .build();

            HttpResponse<String> response = httpClient.send(request, HttpResponse.BodyHandlers.ofString());
            if (response.statusCode() != 200) {
                log.warn("multipart ingest 失败 doc_id={} status={} body={}",
                        docId, response.statusCode(), response.body());
                throw new BusinessException(ResultCode.INTERNAL_ERROR, "入库服务返回 " + response.statusCode());
            }
            return parseIngestResponse(response.body());
        } catch (BusinessException e) {
            throw e;
        } catch (Exception e) {
            log.warn("multipart ingest 异常 doc_id={}: {}", docId, e.toString());
            throw new BusinessException(ResultCode.INTERNAL_ERROR, "调用入库服务失败");
        }
    }

    private IngestResult callIngestByPath(Long docId, Long tenderId, String filePath) {
        try {
            Map<String, Object> payload = new LinkedHashMap<>();
            payload.put("doc_id", docId);
            payload.put("tender_id", tenderId);
            payload.put("file_path", filePath);

            HttpRequest request = HttpRequest.newBuilder(
                            URI.create(ragClientConfig.getPythonBaseUrl() + "/api/ingest"))
                    .timeout(Duration.ofMinutes(5))
                    .header("Content-Type", "application/json")
                    .header("X-Internal-Token", ragClientConfig.getInternalToken())
                    .POST(HttpRequest.BodyPublishers.ofString(
                            objectMapper.writeValueAsString(payload), StandardCharsets.UTF_8))
                    .build();

            HttpResponse<String> response = httpClient.send(request, HttpResponse.BodyHandlers.ofString());
            if (response.statusCode() != 200) {
                throw new BusinessException(ResultCode.INTERNAL_ERROR, "入库服务返回 " + response.statusCode());
            }
            return parseIngestResponse(response.body());
        } catch (BusinessException e) {
            throw e;
        } catch (Exception e) {
            throw new BusinessException(ResultCode.INTERNAL_ERROR, "调用入库服务失败");
        }
    }

    @SuppressWarnings("unchecked")
    private IngestResult parseIngestResponse(String json) throws IOException {
        Map<String, Object> body = objectMapper.readValue(json, Map.class);
        int chunks = body.get("chunks") instanceof Number n ? n.intValue() : 0;
        Integer pageCount = body.get("page_count") instanceof Number n ? n.intValue() : null;
        return new IngestResult(chunks, pageCount);
    }

    private static byte[] buildMultipartBody(String boundary, Long docId, Long tenderId,
                                             String fileName, byte[] fileBytes) throws IOException {
        ByteArrayOutputStream out = new ByteArrayOutputStream(fileBytes.length + 1024);
        String crlf = "\r\n";
        out.write(("--" + boundary + crlf).getBytes(StandardCharsets.UTF_8));
        out.write(("Content-Disposition: form-data; name=\"doc_id\"" + crlf + crlf
                + docId + crlf).getBytes(StandardCharsets.UTF_8));

        out.write(("--" + boundary + crlf).getBytes(StandardCharsets.UTF_8));
        out.write(("Content-Disposition: form-data; name=\"tender_id\"" + crlf + crlf
                + tenderId + crlf).getBytes(StandardCharsets.UTF_8));

        String escapedName = fileName.replace("\"", "_");
        out.write(("--" + boundary + crlf).getBytes(StandardCharsets.UTF_8));
        out.write(("Content-Disposition: form-data; name=\"file\"; filename=\"" + escapedName + "\"" + crlf)
                .getBytes(StandardCharsets.UTF_8));
        out.write(("Content-Type: application/octet-stream" + crlf + crlf).getBytes(StandardCharsets.UTF_8));
        out.write(fileBytes);
        out.write(crlf.getBytes(StandardCharsets.UTF_8));
        out.write(("--" + boundary + "--" + crlf).getBytes(StandardCharsets.UTF_8));
        return out.toByteArray();
    }

    private void markFailed(TenderDocument doc, String reason) {
        try {
            doc.setStatus("failed");
            tenderDocumentMapper.updateById(doc);
        } catch (Exception e) {
            log.warn("标记 failed 失败: {}", e.toString());
        }
        log.warn("上传入库失败 tender_id={} file={} reason={}", doc.getTenderId(), doc.getFileName(), reason);
    }

    private static String extensionOf(String name) {
        int i = name.lastIndexOf('.');
        return i < 0 ? "" : name.substring(i + 1).toLowerCase();
    }

    private static String safeFileName(String name) {
        String base = name.replaceAll("[/\\\\]", "_").replace("..", "_");
        if (base.length() > 120) {
            String ext = base.substring(base.lastIndexOf('.'));
            base = base.substring(0, 100) + ext;
        }
        return base;
    }

    private record IngestResult(int chunks, Integer pageCount) {}

    public record ResolvedFile(String fileName, Path path) {}
}
