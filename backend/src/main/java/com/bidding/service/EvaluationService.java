package com.bidding.service;

import com.baomidou.mybatisplus.core.conditions.query.LambdaQueryWrapper;
import com.bidding.common.BusinessException;
import com.bidding.common.ResultCode;
import com.bidding.config.RagClientConfig;
import com.bidding.entity.BidComplianceReport;
import com.bidding.entity.TenderEvaluationReport;
import com.bidding.entity.TenderProject;
import com.bidding.mapper.BidComplianceReportMapper;
import com.bidding.mapper.BidMapper;
import com.bidding.mapper.TenderEvaluationReportMapper;
import com.bidding.mapper.TenderProjectMapper;
import com.bidding.security.SecurityUtil;
import com.bidding.vo.BidVO;
import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import lombok.extern.slf4j.Slf4j;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.beans.factory.annotation.Qualifier;
import org.springframework.scheduling.concurrent.ThreadPoolTaskExecutor;
import org.springframework.stereotype.Service;

import java.math.BigDecimal;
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
import java.util.concurrent.CompletableFuture;

/**
 * Phase 4: 专家评标打分、综合评审报告生成与长任务编排服务。
 */
@Slf4j
@Service
public class EvaluationService {

    public static final String TASK_TYPE_EVALUATION = "EVALUATION_REPORT";
    public static final String DOCX_CONTENT_TYPE =
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document";

    private final TenderProjectMapper tenderProjectMapper;
    private final BidMapper bidMapper;
    private final BidComplianceReportMapper bidComplianceReportMapper;
    private final TenderEvaluationReportMapper tenderEvaluationReportMapper;
    private final AsyncTaskService asyncTaskService;
    private final RagClientConfig ragClientConfig;
    private final HttpClient httpClient;
    private final ObjectMapper objectMapper;
    private final ThreadPoolTaskExecutor taskExecutor;
    private final ExpertEvaluationService expertEvaluationService;

    public EvaluationService(
            TenderProjectMapper tenderProjectMapper,
            BidMapper bidMapper,
            BidComplianceReportMapper bidComplianceReportMapper,
            TenderEvaluationReportMapper tenderEvaluationReportMapper,
            AsyncTaskService asyncTaskService,
            RagClientConfig ragClientConfig,
            HttpClient httpClient,
            ObjectMapper objectMapper,
            @Qualifier("biddingTaskExecutor") ThreadPoolTaskExecutor taskExecutor) {
        this(tenderProjectMapper, bidMapper, bidComplianceReportMapper, tenderEvaluationReportMapper,
                asyncTaskService, ragClientConfig, httpClient, objectMapper, taskExecutor, null);
    }

    @Autowired
    public EvaluationService(
            TenderProjectMapper tenderProjectMapper,
            BidMapper bidMapper,
            BidComplianceReportMapper bidComplianceReportMapper,
            TenderEvaluationReportMapper tenderEvaluationReportMapper,
            AsyncTaskService asyncTaskService,
            RagClientConfig ragClientConfig,
            HttpClient httpClient,
            ObjectMapper objectMapper,
            @Qualifier("biddingTaskExecutor") ThreadPoolTaskExecutor taskExecutor,
            ExpertEvaluationService expertEvaluationService) {
        this.tenderProjectMapper = tenderProjectMapper;
        this.bidMapper = bidMapper;
        this.bidComplianceReportMapper = bidComplianceReportMapper;
        this.tenderEvaluationReportMapper = tenderEvaluationReportMapper;
        this.asyncTaskService = asyncTaskService;
        this.ragClientConfig = ragClientConfig;
        this.httpClient = httpClient;
        this.objectMapper = objectMapper;
        this.taskExecutor = taskExecutor;
        this.expertEvaluationService = expertEvaluationService;
    }

    public record ExportedDocx(String fileName, byte[] bytes) {}

    @FunctionalInterface
    private interface ProgressCallback {
        void report(int progress, String message);
    }

    /**
     * 同步触发评标打分计算并持久化综合评审报告。
     */
    public TenderEvaluationReport calculateAndSaveReport(Long tenderId, Map<String, Object> scoringRules) {
        return executeCalculateAndSave(tenderId, scoringRules, (p, m) -> {});
    }

    private TenderEvaluationReport executeCalculateAndSave(Long tenderId,
                                                           Map<String, Object> scoringRules,
                                                           ProgressCallback progress) {
        progress.report(15, "正在加载标段投标报价与合规偏离表数据...");
        TenderProject project = tenderProjectMapper.selectById(tenderId);
        if (project == null) {
            throw new BusinessException(ResultCode.NOT_FOUND, "招标项目不存在");
        }

        // 1. 获取各投标方数据
        List<BidVO> bidList = bidMapper.selectBidVOList(tenderId);
        List<Map<String, Object>> bidsData = new ArrayList<>();
        if (bidList != null) {
            for (BidVO b : bidList) {
                Map<String, Object> item = new LinkedHashMap<>();
                item.put("bid_id", b.getId());
                item.put("bidder_name", b.getManufacturerName() != null ? b.getManufacturerName() : "投标人-" + b.getId());
                item.put("bid_price", b.getTotalAmount() != null ? b.getTotalAmount().doubleValue() : 0.0);
                item.put("warranty_period", b.getWarrantyPeriod() != null ? b.getWarrantyPeriod() : "按招标文件要求");
                item.put("delivery_period", (b.getDeliveryPeriod() != null && !b.getDeliveryPeriod().isBlank())
                        ? b.getDeliveryPeriod()
                        : "按招标文件要求");
                bidsData.add(item);
            }
        }

        // 2. 获取 Phase 3 合规比对报告
        List<BidComplianceReport> compReports = bidComplianceReportMapper.selectList(
                new LambdaQueryWrapper<BidComplianceReport>().eq(BidComplianceReport::getTenderId, tenderId));
        List<Map<String, Object>> compList = new ArrayList<>();
        if (compReports != null) {
            for (BidComplianceReport cr : compReports) {
                Map<String, Object> m = new LinkedHashMap<>();
                m.put("bid_id", cr.getBidId());
                m.put("overall_status", cr.getOverallStatus());
                m.put("summary", cr.getSummary());
                m.put("pass_count", cr.getPassCount());
                m.put("fail_count", cr.getFailCount());
                m.put("risk_count", cr.getRiskCount());

                try {
                    if (cr.getDisqualificationItems() != null && !cr.getDisqualificationItems().isBlank()) {
                        m.put("disqualification_items", objectMapper.readValue(cr.getDisqualificationItems(), new TypeReference<List<Object>>() {}));
                    }
                    if (cr.getTechnicalDeviationTable() != null && !cr.getTechnicalDeviationTable().isBlank()) {
                        m.put("technical_deviation_table", objectMapper.readValue(cr.getTechnicalDeviationTable(), new TypeReference<List<Object>>() {}));
                    }
                    if (cr.getBusinessDeviationTable() != null && !cr.getBusinessDeviationTable().isBlank()) {
                        m.put("business_deviation_table", objectMapper.readValue(cr.getBusinessDeviationTable(), new TypeReference<List<Object>>() {}));
                    }
                } catch (Exception e) {
                    log.warn("反序列化合规偏离表异常 bidId={}", cr.getBidId(), e);
                }
                compList.add(m);
            }
        }

        // 3. 构造请求 Payload（透传最高限价 budget_limit 与已提交的专家汇总评分 expert_consensus_scores）
        Map<String, Object> payload = new LinkedHashMap<>();
        payload.put("tender_id", tenderId);
        payload.put("bids_data", bidsData);
        payload.put("compliance_reports", compList);
        payload.put("scoring_rules", scoringRules != null ? scoringRules : Map.of());

        Map<String, Object> tenderInfo = new LinkedHashMap<>();
        tenderInfo.put("project_name", project.getEquipmentName() != null ? project.getEquipmentName() : "");
        tenderInfo.put("project_number", project.getProjectNumber() != null ? project.getProjectNumber() : "");
        tenderInfo.put("budget_limit", project.getBudgetLimit());
        payload.put("tender_info", tenderInfo);

        if (expertEvaluationService != null) {
            List<Map<String, Object>> consensusScores =
                    expertEvaluationService.buildConsensusScoresForEvaluation(tenderId, bidList, compReports);
            if (consensusScores != null && !consensusScores.isEmpty()) {
                payload.put("expert_consensus_scores", consensusScores);
            }
        }

        // 4. 调用 Python RAG 评标微服务
        progress.report(50, "正在调用评标打分引擎执行基准价测算与综合评分...");
        String url = ragClientConfig.getPythonBaseUrl() + "/api/evaluation/calculate";
        JsonNode respNode;
        try {
            String reqJson = objectMapper.writeValueAsString(payload);
            HttpRequest req = HttpRequest.newBuilder()
                    .uri(URI.create(url))
                    .timeout(Duration.ofSeconds(60))
                    .header("Content-Type", "application/json")
                    .header("X-Internal-Token", ragClientConfig.getInternalToken())
                    .POST(HttpRequest.BodyPublishers.ofString(reqJson, StandardCharsets.UTF_8))
                    .build();

            HttpResponse<String> resp = httpClient.send(req, HttpResponse.BodyHandlers.ofString());
            if (resp.statusCode() != 200) {
                log.error("调用 Python 评标打分服务失败 code={} body={}", resp.statusCode(), resp.body());
                throw new BusinessException(ResultCode.INTERNAL_ERROR, "调用评标打分服务失败 status=" + resp.statusCode());
            }
            respNode = objectMapper.readTree(resp.body());
        } catch (BusinessException e) {
            throw e;
        } catch (Exception e) {
            log.error("调用 Python 评标服务网络或解析异常 tenderId={}", tenderId, e);
            throw new BusinessException(ResultCode.INTERNAL_ERROR, "评标打分服务异常: " + e.getMessage());
        }

        // 5. 存储或更新综合评审报告
        progress.report(90, "正在归档评标委员会综合评审报告...");
        String reportTitle = respNode.path("report_title").asText(project.getEquipmentName() + " 评标委员会综合评审报告");
        String scoringSummaryStr = respNode.path("scoring_summary").toString();
        String rankingListStr = respNode.path("ranking_list").toString();
        String disqualificationSummaryStr = respNode.path("disqualification_summary").toString();
        String scoreSource = respNode.path("score_source").asText("AI_DRAFT");
        BigDecimal basePrice = (respNode.has("base_price") && respNode.get("base_price").isNumber())
                ? respNode.get("base_price").decimalValue()
                : null;
        List<Object> manualReviewWarnings = extractManualReviewWarnings(respNode);

        TenderEvaluationReport existing = tenderEvaluationReportMapper.selectOne(
                new LambdaQueryWrapper<TenderEvaluationReport>()
                        .eq(TenderEvaluationReport::getTenderId, tenderId)
                        .orderByDesc(TenderEvaluationReport::getId)
                        .last("LIMIT 1"));

        LocalDateTime now = LocalDateTime.now();
        if (existing != null) {
            existing.setReportTitle(reportTitle);
            existing.setScoringSummary(scoringSummaryStr);
            existing.setRankingList(rankingListStr);
            existing.setDisqualificationSummary(disqualificationSummaryStr);
            existing.setScoreSource(scoreSource);
            existing.setBasePrice(basePrice);
            existing.setUpdatedAt(now);
            tenderEvaluationReportMapper.updateById(existing);
            existing.setManualReviewWarnings(manualReviewWarnings);
            log.info("更新标段评审报告成功 tenderId={} reportId={}", tenderId, existing.getId());
            return existing;
        } else {
            TenderEvaluationReport newReport = new TenderEvaluationReport();
            newReport.setTenderId(tenderId);
            newReport.setReportTitle(reportTitle);
            newReport.setScoringSummary(scoringSummaryStr);
            newReport.setRankingList(rankingListStr);
            newReport.setDisqualificationSummary(disqualificationSummaryStr);
            newReport.setScoreSource(scoreSource);
            newReport.setBasePrice(basePrice);
            newReport.setCreatedAt(now);
            newReport.setUpdatedAt(now);
            tenderEvaluationReportMapper.insert(newReport);
            newReport.setManualReviewWarnings(manualReviewWarnings);
            log.info("新增标段评审报告成功 tenderId={} reportId={}", tenderId, newReport.getId());
            return newReport;
        }
    }

    /**
     * 查询指定标段的最新综合评审报告。
     */
    public TenderEvaluationReport getReportByTenderId(Long tenderId) {
        TenderEvaluationReport report = tenderEvaluationReportMapper.selectOne(
                new LambdaQueryWrapper<TenderEvaluationReport>()
                        .eq(TenderEvaluationReport::getTenderId, tenderId)
                        .orderByDesc(TenderEvaluationReport::getId)
                        .last("LIMIT 1"));
        if (report == null) {
            throw new BusinessException(ResultCode.NOT_FOUND, "该标段暂未生成评标评审报告");
        }
        report.setManualReviewWarnings(deriveManualReviewWarningsFromCompliance(tenderId));
        return report;
    }

    private List<Object> extractManualReviewWarnings(JsonNode respNode) {
        JsonNode warningsNode = respNode.path("manual_review_warnings");
        if (warningsNode.isArray()) {
            try {
                return objectMapper.convertValue(warningsNode, new TypeReference<List<Object>>() {});
            } catch (Exception e) {
                log.warn("解析 manual_review_warnings 异常: {}", e.getMessage());
            }
        }
        return List.of();
    }

    private List<Object> deriveManualReviewWarningsFromCompliance(Long tenderId) {
        List<BidComplianceReport> compReports = bidComplianceReportMapper.selectList(
                new LambdaQueryWrapper<BidComplianceReport>().eq(BidComplianceReport::getTenderId, tenderId));
        if (compReports == null || compReports.isEmpty()) {
            return List.of();
        }
        Map<Long, String> bidderNames = new LinkedHashMap<>();
        List<BidVO> bids = bidMapper.selectBidVOList(tenderId);
        if (bids != null) {
            for (BidVO b : bids) {
                if (b.getId() != null) {
                    bidderNames.put(b.getId(), b.getManufacturerName() != null ? b.getManufacturerName() : "投标人-" + b.getId());
                }
            }
        }
        List<Object> warnings = new ArrayList<>();
        for (BidComplianceReport cr : compReports) {
            String bidderName = bidderNames.getOrDefault(cr.getBidId(), "投标人-" + cr.getBidId());
            collectNeedsReviewWarnings(cr.getBidId(), bidderName, cr.getTechnicalDeviationTable(), warnings);
            collectNeedsReviewWarnings(cr.getBidId(), bidderName, cr.getBusinessDeviationTable(), warnings);
        }
        return warnings;
    }

    private void collectNeedsReviewWarnings(Long bidId, String bidderName, String jsonTable, List<Object> out) {
        if (jsonTable == null || jsonTable.isBlank()) {
            return;
        }
        try {
            List<Map<String, Object>> rows = objectMapper.readValue(
                    jsonTable, new TypeReference<List<Map<String, Object>>>() {});
            for (Map<String, Object> row : rows) {
                Object st = row.get("status");
                if (st != null && "NEEDS_REVIEW".equalsIgnoreCase(String.valueOf(st).trim())) {
                    Map<String, Object> warn = new LinkedHashMap<>();
                    Object clause = row.get("clause") != null ? row.get("clause") : row.get("parameter_name");
                    warn.put("bid_id", bidId);
                    warn.put("bidder_name", bidderName);
                    warn.put("clause", clause != null ? clause : "未命名条款");
                    warn.put("parameter_name", row.get("parameter_name") != null ? row.get("parameter_name") : clause);
                    warn.put("status", "NEEDS_REVIEW");
                    Object reason = row.get("reason") != null ? row.get("reason") : row.get("deviation_desc");
                    warn.put("reason", reason != null ? reason : "合规审查置信度不足，需人工复核");
                    warn.put("is_starred", Boolean.TRUE.equals(row.get("is_starred")));
                    out.add(warn);
                }
            }
        } catch (Exception e) {
            log.warn("从合规偏离表提取待复核条款失败 bidId={}: {}", bidId, e.getMessage());
        }
    }

    /**
     * 导出标准《评标委员会综合评审报告》Word 字节流。
     */
    public ExportedDocx exportEvaluationDocx(Long tenderId) {
        TenderProject project = tenderProjectMapper.selectById(tenderId);
        if (project == null) {
            throw new BusinessException(ResultCode.NOT_FOUND, "招标项目不存在");
        }

        TenderEvaluationReport report = getReportByTenderId(tenderId);

        // 构造 Python export-docx 请求
        Map<String, Object> reportData = new LinkedHashMap<>();
        reportData.put("tender_id", tenderId);
        reportData.put("report_title", report.getReportTitle());
        reportData.put("project_name", project.getEquipmentName());
        reportData.put("project_number", project.getProjectNumber());
        if (report.getScoreSource() != null) {
            reportData.put("score_source", report.getScoreSource());
        }
        if (report.getBasePrice() != null) {
            reportData.put("base_price", report.getBasePrice().doubleValue());
        }

        try {
            if (report.getScoringSummary() != null) {
                reportData.put("scoring_summary", objectMapper.readValue(report.getScoringSummary(), new TypeReference<List<Object>>() {}));
            }
            if (report.getRankingList() != null) {
                reportData.put("ranking_list", objectMapper.readValue(report.getRankingList(), new TypeReference<List<Object>>() {}));
            }
            if (report.getDisqualificationSummary() != null) {
                reportData.put("disqualification_summary", objectMapper.readValue(report.getDisqualificationSummary(), new TypeReference<List<Object>>() {}));
            }
        } catch (Exception e) {
            log.warn("解析报告 JSON 准备导出异常", e);
        }

        Map<String, Object> exportReqPayload = Map.of("report_data", reportData);
        String url = ragClientConfig.getPythonBaseUrl() + "/api/evaluation/export-docx";

        try {
            String reqJson = objectMapper.writeValueAsString(exportReqPayload);
            HttpRequest req = HttpRequest.newBuilder()
                    .uri(URI.create(url))
                    .timeout(Duration.ofSeconds(60))
                    .header("Content-Type", "application/json")
                    .header("X-Internal-Token", ragClientConfig.getInternalToken())
                    .POST(HttpRequest.BodyPublishers.ofString(reqJson, StandardCharsets.UTF_8))
                    .build();

            HttpResponse<byte[]> resp = httpClient.send(req, HttpResponse.BodyHandlers.ofByteArray());
            if (resp.statusCode() != 200) {
                log.error("导出 Word 文档失败 status={}", resp.statusCode());
                throw new BusinessException(ResultCode.INTERNAL_ERROR, "导出评审报告 Word 失败");
            }

            String fileName = (project.getProjectNumber() != null ? project.getProjectNumber() : "Tender_" + tenderId)
                    + "_评标委员会综合评审报告.docx";
            return new ExportedDocx(fileName, resp.body());
        } catch (BusinessException e) {
            throw e;
        } catch (Exception e) {
            log.error("导出评审报告 Word 发生异常", e);
            throw new BusinessException(ResultCode.INTERNAL_ERROR, "导出评审报告 Word 异常: " + e.getMessage());
        }
    }

    /**
     * 启动异步长任务执行评标打分与报告生成（按真实执行阶段更新进度，无 Thread.sleep 伪进度）。
     */
    public String startAsyncEvaluation(Long tenderId, Map<String, Object> scoringRules) {
        TenderProject project = tenderProjectMapper.selectById(tenderId);
        if (project == null) {
            throw new BusinessException(ResultCode.NOT_FOUND, "招标项目不存在");
        }

        Long ownerUserId = currentUserIdOrNull();
        String idempotencyKey = AsyncTaskService.resolveTenderBidsIdempotencyKey(
                TASK_TYPE_EVALUATION, tenderId, bidMapper);
        var task = asyncTaskService.createOrReuseIdempotentTask(
                TASK_TYPE_EVALUATION,
                "正在初始化专家评标打分长任务...",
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
                TenderEvaluationReport report = executeCalculateAndSave(
                        tenderId,
                        scoringRules,
                        (p, msg) -> asyncTaskService.updateProgress(taskId, p, msg));
                asyncTaskService.completeTask(taskId, report);
            } catch (Exception e) {
                log.error("异步执行评标打分长任务失败 taskId={} tenderId={}", taskId, tenderId, e);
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
