package com.bidding.service;

import com.baomidou.mybatisplus.core.conditions.query.LambdaQueryWrapper;
import com.bidding.common.BidDocumentRef;
import com.bidding.common.BusinessException;
import com.bidding.common.ResultCode;
import com.bidding.config.RagClientConfig;
import com.bidding.entity.Bid;
import com.bidding.entity.TenderCollusionReport;
import com.bidding.entity.TenderDocument;
import com.bidding.entity.TenderProject;
import com.bidding.mapper.BidMapper;
import com.bidding.mapper.TenderCollusionReportMapper;
import com.bidding.mapper.TenderDocumentMapper;
import com.bidding.mapper.TenderProjectMapper;
import com.bidding.security.SecurityUtil;
import com.bidding.vo.BidVO;
import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import lombok.extern.slf4j.Slf4j;
import org.springframework.beans.factory.annotation.Qualifier;
import org.springframework.scheduling.concurrent.ThreadPoolTaskExecutor;
import org.springframework.stereotype.Service;

import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.time.LocalDateTime;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.CompletableFuture;

/**
 * P0: 围标串标与雷同性智能排查业务服务层。
 *
 * <p>安全与架构要点：
 * 1. 严禁将前端可控的 {@code file_path} 原样转发给 Python，杜绝任意本地文件读取漏洞；
 * 2. 优先从数据库读取本标段真实 {@code Bid} 记录，解析并透传已入库的 {@code bid_doc_id}，
 *    让 Python 侧通过向量库跨容器安全拉取文本切片；
 * 3. 异步长任务运行于独立重计算线程池 {@code biddingTaskExecutor}，按真实执行阶段推进进度。
 */
@Slf4j
@Service
public class CollusionService {

    public static final String TASK_TYPE_COLLUSION = "COLLUSION_DETECTION";

    /**
     * 显式传入 bids_data（仅在数据库尚无投标记录的离线/单测场景启用）允许保留的字段白名单；
     * 明确排除 file_path / stored_path / local_path 等任何宿主机路径字段。
     */
    private static final Set<String> SAFE_CUSTOM_BID_FIELDS = Set.of(
            "bid_id", "bidder_name", "company_name",
            "bid_price", "total_price", "total_amount",
            "bid_doc_id", "bid_document",
            "content", "chunks", "items", "quotation_items", "metadata"
    );

    private final TenderProjectMapper tenderProjectMapper;
    private final BidMapper bidMapper;
    private final TenderDocumentMapper tenderDocumentMapper;
    private final TenderCollusionReportMapper collusionReportMapper;
    private final AsyncTaskService asyncTaskService;
    private final RagClientConfig ragClientConfig;
    private final HttpClient httpClient;
    private final ObjectMapper objectMapper;
    private final ThreadPoolTaskExecutor taskExecutor;

    public CollusionService(
            TenderProjectMapper tenderProjectMapper,
            BidMapper bidMapper,
            TenderDocumentMapper tenderDocumentMapper,
            TenderCollusionReportMapper collusionReportMapper,
            AsyncTaskService asyncTaskService,
            RagClientConfig ragClientConfig,
            HttpClient httpClient,
            ObjectMapper objectMapper,
            @Qualifier("biddingTaskExecutor") ThreadPoolTaskExecutor taskExecutor) {
        this.tenderProjectMapper = tenderProjectMapper;
        this.bidMapper = bidMapper;
        this.tenderDocumentMapper = tenderDocumentMapper;
        this.collusionReportMapper = collusionReportMapper;
        this.asyncTaskService = asyncTaskService;
        this.ragClientConfig = ragClientConfig;
        this.httpClient = httpClient;
        this.objectMapper = objectMapper;
        this.taskExecutor = taskExecutor;
    }

    @FunctionalInterface
    private interface ProgressCallback {
        void report(int progress, String message);
    }

    /**
     * 同步触发标段围标串标排查分析并持久化报告。
     *
     * @param tenderId      招标项目 ID
     * @param customPayload 自定义请求数据（可选，仅保留安全白名单字段并严格剥离 file_path）
     * @return 围标串标分析报告
     */
    public TenderCollusionReport analyzeAndSaveReport(Long tenderId, Map<String, Object> customPayload) {
        return executeAnalyze(tenderId, customPayload, (p, m) -> {});
    }

    private TenderCollusionReport executeAnalyze(Long tenderId,
                                                 Map<String, Object> customPayload,
                                                 ProgressCallback progress) {
        progress.report(15, "正在加载标段投标记录与已入库投标文档索引...");
        TenderProject project = tenderProjectMapper.selectById(tenderId);
        if (project == null) {
            throw new BusinessException(ResultCode.NOT_FOUND, "招标项目不存在");
        }

        // 1. 优先从数据库构造受控的 bids_data（包含 bid_doc_id，绝不透传本地 file_path）
        List<Map<String, Object>> bidsData = buildControlledBidsDataFromDb(tenderId);

        // 2. 仅当数据库无记录且显式传入 bids_data（用于高级/单测场景）时，经严格白名单过滤后兜底，彻底剥离 file_path
        if (bidsData.isEmpty() && customPayload != null && customPayload.containsKey("bids_data")) {
            bidsData = sanitizeCustomBidsData(tenderId, customPayload.get("bids_data"));
        }

        // 3. 调用 Python RAG 围标串标智能排查引擎（自动附带招标文件 tender_doc_id 以便执行公共模板剔除）
        progress.report(50, "正在调用围标串标排查引擎执行跨标书雷同度与报价协同分析...");
        Map<String, Object> reqBody = new LinkedHashMap<>();
        reqBody.put("tender_id", tenderId);
        reqBody.put("bids_data", bidsData);
        Long tenderDocId = resolvePrimaryTenderDocId(tenderId);
        if (tenderDocId != null) {
            reqBody.put("tender_doc_id", tenderDocId);
        }

        String url = ragClientConfig.getPythonBaseUrl() + "/api/collusion/analyze";
        JsonNode respNode;
        try {
            String reqJson = objectMapper.writeValueAsString(reqBody);
            HttpRequest req = HttpRequest.newBuilder()
                    .uri(URI.create(url))
                    .timeout(Duration.ofSeconds(90))
                    .header("Content-Type", "application/json")
                    .header("X-Internal-Token", ragClientConfig.getInternalToken())
                    .POST(HttpRequest.BodyPublishers.ofString(reqJson, StandardCharsets.UTF_8))
                    .build();

            HttpResponse<String> resp = httpClient.send(req, HttpResponse.BodyHandlers.ofString());
            if (resp.statusCode() != 200) {
                log.error("调用 Python 围标串标排查服务失败 code={} body={}", resp.statusCode(), resp.body());
                throw new BusinessException(ResultCode.INTERNAL_ERROR, "调用围标串标排查服务失败 status=" + resp.statusCode());
            }
            respNode = objectMapper.readTree(resp.body());
        } catch (BusinessException e) {
            throw e;
        } catch (Exception e) {
            log.error("调用 Python 围标串标排查服务网络或解析异常 tenderId={}", tenderId, e);
            throw new BusinessException(ResultCode.INTERNAL_ERROR, "围标串标排查服务异常: " + e.getMessage());
        }

        // 4. 解析并持久化围标串标排查报告
        progress.report(90, "正在归档围标串标审计分析报告...");
        String overallRiskLevel = respNode.path("overall_risk_level").asText("NORMAL");
        String metadataAlertsStr = respNode.path("metadata_alerts").toString();
        String textSimilarityAlertsStr = respNode.path("text_similarity_alerts").toString();
        String quotationAlertsStr = respNode.path("quotation_alerts").toString();
        String summary = respNode.path("summary").asText("");

        TenderCollusionReport existing = collusionReportMapper.selectOne(
                new LambdaQueryWrapper<TenderCollusionReport>()
                        .eq(TenderCollusionReport::getTenderId, tenderId)
                        .orderByDesc(TenderCollusionReport::getId)
                        .last("LIMIT 1"));

        LocalDateTime now = LocalDateTime.now();
        if (existing != null) {
            existing.setOverallRiskLevel(overallRiskLevel);
            existing.setMetadataAlerts(metadataAlertsStr);
            existing.setTextSimilarityAlerts(textSimilarityAlertsStr);
            existing.setQuotationAlerts(quotationAlertsStr);
            existing.setSummary(summary);
            existing.setUpdatedAt(now);
            collusionReportMapper.updateById(existing);
            log.info("更新标段围标串标排查报告成功 tenderId={} reportId={}", tenderId, existing.getId());
            return existing;
        } else {
            TenderCollusionReport newReport = new TenderCollusionReport();
            newReport.setTenderId(tenderId);
            newReport.setOverallRiskLevel(overallRiskLevel);
            newReport.setMetadataAlerts(metadataAlertsStr);
            newReport.setTextSimilarityAlerts(textSimilarityAlertsStr);
            newReport.setQuotationAlerts(quotationAlertsStr);
            newReport.setSummary(summary);
            newReport.setCreatedAt(now);
            newReport.setUpdatedAt(now);
            collusionReportMapper.insert(newReport);
            log.info("新增标段围标串标排查报告成功 tenderId={} reportId={}", tenderId, newReport.getId());
            return newReport;
        }
    }

    /** 从数据库构建受控的标段投标数据，严禁输出任何宿主机 file_path。 */
    private List<Map<String, Object>> buildControlledBidsDataFromDb(Long tenderId) {
        List<Map<String, Object>> bidsData = new ArrayList<>();
        List<BidVO> bidList = bidMapper.selectBidVOList(tenderId);
        if (bidList == null || bidList.isEmpty()) {
            return bidsData;
        }

        for (BidVO b : bidList) {
            Map<String, Object> item = new LinkedHashMap<>();
            item.put("bid_id", b.getId());
            item.put("bidder_name", b.getManufacturerName() != null ? b.getManufacturerName() : "投标人-" + b.getId());
            item.put("bid_price", b.getTotalAmount() != null ? b.getTotalAmount().doubleValue() : 0.0);

            String bidDocRef = "";
            Long bidDocId = null;
            List<Map<String, Object>> quotationItems = null;
            try {
                Bid entity = bidMapper.selectById(b.getId());
                if (entity != null) {
                    if (entity.getBidDocument() != null) {
                        bidDocRef = entity.getBidDocument();
                        bidDocId = resolveBidDocId(tenderId, bidDocRef);
                    }
                    String qJson = entity.getQuotationItemsJson();
                    if (qJson != null && !qJson.isBlank()) {
                        try {
                            quotationItems = objectMapper.readValue(
                                    qJson, new TypeReference<List<Map<String, Object>>>() {});
                        } catch (Exception parseEx) {
                            log.warn("反序列化分项报价清单 JSON 失败（已忽略）tenderId={} bidId={}: {}",
                                    tenderId, b.getId(), parseEx.getMessage());
                        }
                    }
                }
            } catch (Exception e) {
                log.warn("读取投标文档绑定信息失败 tenderId={} bidId={}: {}", tenderId, b.getId(), e.getMessage());
            }

            item.put("bid_document", bidDocRef);
            if (bidDocId != null) {
                item.put("bid_doc_id", bidDocId);
            }
            if (quotationItems != null && !quotationItems.isEmpty()) {
                item.put("items", quotationItems);
            }
            bidsData.add(item);
        }
        return bidsData;
    }

    /** 严格白名单过滤外部传入的 bids_data，彻底剔除 file_path 等路径字段，防范任意文件读取。 */
    private List<Map<String, Object>> sanitizeCustomBidsData(Long tenderId, Object rawBids) {
        List<Map<String, Object>> sanitized = new ArrayList<>();
        if (!(rawBids instanceof List<?> list)) {
            return sanitized;
        }
        for (Object elem : list) {
            if (!(elem instanceof Map<?, ?> m)) {
                continue;
            }
            Map<String, Object> clean = new LinkedHashMap<>();
            for (Map.Entry<?, ?> entry : m.entrySet()) {
                if (entry.getKey() == null) {
                    continue;
                }
                String key = String.valueOf(entry.getKey());
                if (SAFE_CUSTOM_BID_FIELDS.contains(key)) {
                    clean.put(key, entry.getValue());
                } else if ("file_path".equalsIgnoreCase(key) || key.toLowerCase().contains("path")) {
                    log.warn("围标排查安全拦截：已剥离外部请求中的敏感路径字段 key={} tenderId={}", key, tenderId);
                }
            }
            if (!clean.isEmpty()) {
                sanitized.add(clean);
            }
        }
        return sanitized;
    }

    private Long resolvePrimaryTenderDocId(Long tenderId) {
        if (tenderDocumentMapper == null) {
            return null;
        }
        try {
            TenderDocument td = tenderDocumentMapper.selectOne(
                    new LambdaQueryWrapper<TenderDocument>()
                            .eq(TenderDocument::getTenderId, tenderId)
                            .eq(TenderDocument::getStatus, "ready")
                            .eq(TenderDocument::getDocType, "TENDER")
                            .orderByDesc(TenderDocument::getId)
                            .last("LIMIT 1"));
            return td != null ? td.getDocId() : null;
        } catch (Exception e) {
            log.warn("解析招标主文档 doc_id 失败（跳过模板剔除）tenderId={}: {}", tenderId, e.getMessage());
            return null;
        }
    }

    private Long resolveBidDocId(Long tenderId, String bidDocument) {
        if (bidDocument == null || bidDocument.isBlank()) {
            return null;
        }
        Long parsed = BidDocumentRef.extractDocId(bidDocument);
        if (parsed != null) {
            return parsed;
        }
        String fileName = BidDocumentRef.extractFileName(bidDocument);
        if (fileName == null || fileName.isBlank() || tenderDocumentMapper == null) {
            return null;
        }
        TenderDocument td = tenderDocumentMapper.selectOne(
                new LambdaQueryWrapper<TenderDocument>()
                        .eq(TenderDocument::getTenderId, tenderId)
                        .eq(TenderDocument::getFileName, fileName)
                        .orderByDesc(TenderDocument::getId)
                        .last("LIMIT 1"));
        return td != null ? td.getDocId() : null;
    }

    /**
     * 查询指定标段的围标串标智能排查报告。
     */
    public TenderCollusionReport getReportByTenderId(Long tenderId) {
        return collusionReportMapper.selectOne(
                new LambdaQueryWrapper<TenderCollusionReport>()
                        .eq(TenderCollusionReport::getTenderId, tenderId)
                        .orderByDesc(TenderCollusionReport::getId)
                        .last("LIMIT 1"));
    }

    /**
     * 启动异步长任务执行围标串标排查（真实执行阶段更新进度，彻底消除 Thread.sleep 伪进度）。
     */
    public String startAsyncCollusion(Long tenderId, Map<String, Object> payload) {
        TenderProject project = tenderProjectMapper.selectById(tenderId);
        if (project == null) {
            throw new BusinessException(ResultCode.NOT_FOUND, "招标项目不存在");
        }

        Long ownerUserId = currentUserIdOrNull();
        String idempotencyKey = AsyncTaskService.resolveTenderBidsIdempotencyKey(
                TASK_TYPE_COLLUSION, tenderId, bidMapper);
        var task = asyncTaskService.createOrReuseIdempotentTask(
                TASK_TYPE_COLLUSION,
                "正在初始化围标串标智能排查任务...",
                ownerUserId,
                tenderId,
                AsyncTaskService.SCOPE_TENDER_ONLY,
                idempotencyKey);
        String taskId = task.getTaskId();
        if (task.isReused() || "RUNNING".equalsIgnoreCase(task.getStatus())) {
            return taskId;
        }

        CompletableFuture.runAsync(() -> {
            try {
                TenderCollusionReport report = executeAnalyze(
                        tenderId,
                        payload,
                        (p, msg) -> asyncTaskService.updateProgress(taskId, p, msg));
                asyncTaskService.completeTask(taskId, report);
            } catch (Exception e) {
                log.error("异步执行围标串标长任务失败 taskId={} tenderId={}", taskId, tenderId, e);
                asyncTaskService.failTask(taskId, e.getMessage());
            }
        }, taskExecutor);

        return taskId;
    }

    private Long currentUserIdOrNull() {
        try {
            return SecurityUtil.getCurrentUserId();
        } catch (BusinessException ignored) {
            return null;
        }
    }
}
