package com.bidding.service;

import com.baomidou.mybatisplus.core.conditions.query.LambdaQueryWrapper;
import com.bidding.common.BidDocumentRef;
import com.bidding.common.BusinessException;
import com.bidding.common.ResultCode;
import com.bidding.dto.ComplianceItemDecisionRequest;
import com.bidding.entity.Bid;
import com.bidding.entity.BidComplianceReport;
import com.bidding.entity.BidComplianceReviewAudit;
import com.bidding.entity.TenderDocument;
import com.bidding.entity.TenderProject;
import com.bidding.mapper.BidComplianceReportMapper;
import com.bidding.mapper.BidComplianceReviewAuditMapper;
import com.bidding.mapper.BidMapper;
import com.bidding.mapper.TenderDocumentMapper;
import com.bidding.mapper.TenderProjectMapper;
import com.bidding.vo.BidVO;
import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;
import lombok.extern.slf4j.Slf4j;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.time.LocalDateTime;
import java.time.format.DateTimeFormatter;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * Phase 3: 投标文件跨文档合规比对与偏离表业务服务。
 */
@Slf4j
@Service
public class BidComplianceService {

    private static final String STATUS_NEEDS_REVIEW = "NEEDS_REVIEW";
    private static final String STATUS_COMPLIANT = "COMPLIANT";
    private static final String STATUS_POSITIVE_DEVIATION = "POSITIVE_DEVIATION";
    private static final String STATUS_NEGATIVE_DEVIATION = "NEGATIVE_DEVIATION";
    private static final String STATUS_MISSING = "MISSING";

    private final BidMapper bidMapper;
    private final TenderProjectMapper tenderProjectMapper;
    private final TenderDocumentMapper tenderDocumentMapper;
    private final BidComplianceReportMapper bidComplianceReportMapper;
    private final RagProxyService ragProxyService;
    private final ObjectMapper objectMapper;
    private final BidComplianceReviewAuditMapper bidComplianceReviewAuditMapper;

    public BidComplianceService(
            BidMapper bidMapper,
            TenderProjectMapper tenderProjectMapper,
            TenderDocumentMapper tenderDocumentMapper,
            BidComplianceReportMapper bidComplianceReportMapper,
            RagProxyService ragProxyService,
            ObjectMapper objectMapper) {
        this(bidMapper, tenderProjectMapper, tenderDocumentMapper, bidComplianceReportMapper,
                ragProxyService, objectMapper, null);
    }

    @Autowired
    public BidComplianceService(
            BidMapper bidMapper,
            TenderProjectMapper tenderProjectMapper,
            TenderDocumentMapper tenderDocumentMapper,
            BidComplianceReportMapper bidComplianceReportMapper,
            RagProxyService ragProxyService,
            ObjectMapper objectMapper,
            BidComplianceReviewAuditMapper bidComplianceReviewAuditMapper) {
        this.bidMapper = bidMapper;
        this.tenderProjectMapper = tenderProjectMapper;
        this.tenderDocumentMapper = tenderDocumentMapper;
        this.bidComplianceReportMapper = bidComplianceReportMapper;
        this.ragProxyService = ragProxyService;
        this.objectMapper = objectMapper;
        this.bidComplianceReviewAuditMapper = bidComplianceReviewAuditMapper;
    }

    /**
     * 触发针对指定投标记录的跨文档合规比对与偏离表生成（默认文档自动解析）。
     */
    public BidComplianceReport runComplianceCheck(Long bidId, Long tenderDocId) {
        return runComplianceCheck(bidId, tenderDocId, null, null);
    }

    /**
     * 触发针对指定投标记录的跨文档合规比对与偏离表生成。
     */
    public BidComplianceReport runComplianceCheck(Long bidId, Long tenderDocId, Long bidDocId) {
        return runComplianceCheck(bidId, tenderDocId, bidDocId, null);
    }

    /**
     * 触发针对指定投标记录的跨文档合规比对与偏离表生成（支持 bidContent 文本回退）。
     */
    public BidComplianceReport runComplianceCheck(Long bidId, Long tenderDocId, Long bidDocId, String bidContent) {
        Bid bid = bidMapper.selectById(bidId);
        if (bid == null) {
            throw new BusinessException(ResultCode.NOT_FOUND, "投标记录不存在");
        }
        TenderProject project = tenderProjectMapper.selectById(bid.getTenderProjectId());
        if (project == null) {
            throw new BusinessException(ResultCode.NOT_FOUND, "关联的招标项目不存在");
        }

        // 1. 优先解析 bidDocId：支持显式传入、bids.bid_document 中的 doc:<id>:<name> / 纯数字、
        //    bids.bid_doc_id 关联的 tender_documents.doc_id，或按 (tender_id, file_name) 反查
        Long resolvedBidDocId = bidDocId;
        if (resolvedBidDocId == null && bid.getBidDocument() != null && !bid.getBidDocument().isBlank()) {
            resolvedBidDocId = BidDocumentRef.extractDocId(bid.getBidDocument());
            if (resolvedBidDocId == null && bid.getBidDocId() != null) {
                TenderDocument boundDoc = tenderDocumentMapper.selectById(bid.getBidDocId());
                if (boundDoc != null && project.getId().equals(boundDoc.getTenderId())) {
                    resolvedBidDocId = boundDoc.getDocId();
                }
            }
            if (resolvedBidDocId == null) {
                String fileName = BidDocumentRef.extractFileName(bid.getBidDocument());
                if (fileName != null && !fileName.isBlank()) {
                    TenderDocument bd = tenderDocumentMapper.selectOne(
                            new LambdaQueryWrapper<TenderDocument>()
                                    .eq(TenderDocument::getTenderId, project.getId())
                                    .eq(TenderDocument::getFileName, fileName)
                                    .orderByDesc(TenderDocument::getId)
                                    .last("LIMIT 1"));
                    if (bd != null) {
                        resolvedBidDocId = bd.getDocId();
                    }
                }
            }
        } else if (resolvedBidDocId == null && bid.getBidDocId() != null) {
            TenderDocument boundDoc = tenderDocumentMapper.selectById(bid.getBidDocId());
            if (boundDoc != null && project.getId().equals(boundDoc.getTenderId())) {
                resolvedBidDocId = boundDoc.getDocId();
            }
        }

        // 2. 自动解析 tenderDocId：按 doc_type = 'TENDER' 精确隔离招标文件（防自比对）
        Long resolvedTenderDocId = tenderDocId;
        if (resolvedTenderDocId == null) {
            LambdaQueryWrapper<TenderDocument> tenderDocQuery = new LambdaQueryWrapper<TenderDocument>()
                    .eq(TenderDocument::getTenderId, project.getId())
                    .eq(TenderDocument::getStatus, "ready")
                    .eq(TenderDocument::getDocType, "TENDER");
            if (resolvedBidDocId != null) {
                tenderDocQuery.ne(TenderDocument::getDocId, resolvedBidDocId);
            }
            tenderDocQuery.orderByDesc(TenderDocument::getId).last("LIMIT 1");
            TenderDocument td = tenderDocumentMapper.selectOne(tenderDocQuery);
            if (td != null) {
                resolvedTenderDocId = td.getDocId();
            }
        }

        // 3. 调用 Python RAG 跨文档合规比对 Agent（若提供 bidContent 一并转发作为文本回退）
        Map<String, Object> result = (bidContent != null && !bidContent.isBlank())
                ? ragProxyService.analyzeCompliance(project.getId(), resolvedTenderDocId, bidId, resolvedBidDocId, bidContent)
                : ragProxyService.analyzeCompliance(project.getId(), resolvedTenderDocId, bidId, resolvedBidDocId);

        Object rawStatus = result.get("overall_status");
        String overallStatus = (rawStatus != null && !String.valueOf(rawStatus).isBlank())
                ? String.valueOf(rawStatus).trim()
                : "RISK";
        Object rawSummary = result.get("summary");
        String summary = rawSummary != null ? String.valueOf(rawSummary) : "";
        int passCount = result.get("pass_count") instanceof Number n ? n.intValue() : 0;
        int failCount = result.get("fail_count") instanceof Number n ? n.intValue() : 0;
        int riskCount = result.get("risk_count") instanceof Number n ? n.intValue() : 0;
        int reviewCount = result.get("review_count") instanceof Number n ? n.intValue() : 0;
        Object reviewRequiredItems = result.get("review_required_items");
        Object agentStats = result.get("agent_stats");

        String disqJson;
        String techJson;
        String busJson;
        String agentStatsJson = null;
        try {
            Object disqRaw = result.get("disqualification_items");
            Object techRaw = result.get("technical_deviation_table");
            Object busRaw = result.get("business_deviation_table");
            disqJson = objectMapper.writeValueAsString(disqRaw != null ? disqRaw : List.of());
            techJson = objectMapper.writeValueAsString(techRaw != null ? techRaw : List.of());
            busJson = objectMapper.writeValueAsString(busRaw != null ? busRaw : List.of());
            if (agentStats != null) {
                agentStatsJson = objectMapper.writeValueAsString(agentStats);
            }
        } catch (Exception e) {
            log.error("偏离表明细序列化为 JSON 失败: {}", e.getMessage());
            throw new BusinessException(ResultCode.INTERNAL_ERROR, "偏离表数据解析失败");
        }

        // 幂等保存或更新合规报告
        BidComplianceReport existing = bidComplianceReportMapper.selectOne(
                new LambdaQueryWrapper<BidComplianceReport>()
                        .eq(BidComplianceReport::getBidId, bidId)
                        .orderByDesc(BidComplianceReport::getId)
                        .last("LIMIT 1"));

        if (existing == null) {
            BidComplianceReport report = new BidComplianceReport();
            report.setTenderId(project.getId());
            report.setBidId(bidId);
            report.setOverallStatus(overallStatus);
            report.setSummary(summary);
            report.setDisqualificationItems(disqJson);
            report.setTechnicalDeviationTable(techJson);
            report.setBusinessDeviationTable(busJson);
            report.setPassCount(passCount);
            report.setFailCount(failCount);
            report.setRiskCount(riskCount);
            report.setReviewCount(reviewCount);
            report.setAgentStatsJson(agentStatsJson);
            report.setVersion(0);
            bidComplianceReportMapper.insert(report);
            report.setReviewRequiredItems(reviewRequiredItems);
            report.setAgentStats(agentStats);
            return report;
        } else {
            existing.setOverallStatus(overallStatus);
            existing.setSummary(summary);
            existing.setDisqualificationItems(disqJson);
            existing.setTechnicalDeviationTable(techJson);
            existing.setBusinessDeviationTable(busJson);
            existing.setPassCount(passCount);
            existing.setFailCount(failCount);
            existing.setRiskCount(riskCount);
            existing.setReviewCount(reviewCount);
            existing.setAgentStatsJson(agentStatsJson);
            bidComplianceReportMapper.updateById(existing);
            existing.setReviewRequiredItems(reviewRequiredItems);
            existing.setAgentStats(agentStats);
            return existing;
        }
    }

    /**
     * 获取指定投标的最新偏离表合规报告（还原 agentStats 返回前端）。
     */
    public BidComplianceReport getComplianceReport(Long bidId) {
        BidComplianceReport report = bidComplianceReportMapper.selectOne(
                new LambdaQueryWrapper<BidComplianceReport>()
                        .eq(BidComplianceReport::getBidId, bidId)
                        .orderByDesc(BidComplianceReport::getId)
                        .last("LIMIT 1"));
        if (report != null && report.getAgentStats() == null
                && report.getAgentStatsJson() != null && !report.getAgentStatsJson().isBlank()) {
            try {
                report.setAgentStats(objectMapper.readValue(report.getAgentStatsJson(), Object.class));
            } catch (Exception e) {
                log.warn("反序列化 agent_stats_json 失败 bidId={}: {}", bidId, e.getMessage());
            }
        }
        return report;
    }

    /**
     * 招标方横向对比某项目下所有投标人的合规情况汇总。
     */
    public List<Map<String, Object>> getTenderComplianceSummary(Long tenderId) {
        TenderProject project = tenderProjectMapper.selectById(tenderId);
        if (project == null) {
            throw new BusinessException(ResultCode.NOT_FOUND, "招标项目不存在");
        }

        List<BidVO> bidVOList = bidMapper.selectBidVOList(tenderId);
        List<Map<String, Object>> summaryList = new ArrayList<>();

        for (BidVO bidVO : bidVOList) {
            Map<String, Object> item = new LinkedHashMap<>();
            item.put("bidId", bidVO.getId());
            item.put("manufacturerName", bidVO.getManufacturerName());
            item.put("totalAmount", bidVO.getTotalAmount());
            item.put("warrantyPeriod", bidVO.getWarrantyPeriod());
            item.put("bidDate", bidVO.getBidDate() != null ? bidVO.getBidDate().toString() : null);
            item.put("bidStatus", bidVO.getStatus());

            BidComplianceReport report = bidComplianceReportMapper.selectOne(
                    new LambdaQueryWrapper<BidComplianceReport>()
                            .eq(BidComplianceReport::getBidId, bidVO.getId())
                            .orderByDesc(BidComplianceReport::getId)
                            .last("LIMIT 1"));

            if (report != null) {
                item.put("hasReport", true);
                item.put("reportId", report.getId());
                item.put("overallStatus", report.getOverallStatus());
                item.put("summary", report.getSummary());
                item.put("passCount", report.getPassCount());
                item.put("failCount", report.getFailCount());
                item.put("riskCount", report.getRiskCount());
                item.put("reviewCount", report.getReviewCount() != null ? report.getReviewCount() : 0);
                item.put("updatedAt", report.getUpdatedAt() != null ? report.getUpdatedAt().toString() : null);
            } else {
                item.put("hasReport", false);
                item.put("reportId", null);
                item.put("overallStatus", "NOT_CHECKED");
                item.put("summary", "尚未执行合规比对自查");
                item.put("passCount", 0);
                item.put("failCount", 0);
                item.put("riskCount", 0);
                item.put("reviewCount", 0);
                item.put("updatedAt", null);
            }
            summaryList.add(item);
        }
        return summaryList;
    }

    /**
     * 对处于 NEEDS_REVIEW 的偏离表条款执行人工裁决，并基于乐观锁原子更新报告与落盘审计日志。
     */
    @Transactional
    public BidComplianceReport decideComplianceItem(
            Long bidId,
            ComplianceItemDecisionRequest req,
            Long reviewerUserId,
            String reviewerUsername) {
        if (req == null) {
            throw new BusinessException(ResultCode.BAD_REQUEST, "请求体不能为空");
        }
        BidComplianceReport report = bidComplianceReportMapper.selectOne(
                new LambdaQueryWrapper<BidComplianceReport>()
                        .eq(BidComplianceReport::getBidId, bidId)
                        .orderByDesc(BidComplianceReport::getId)
                        .last("LIMIT 1"));
        if (report == null) {
            throw new BusinessException(ResultCode.NOT_FOUND, "该投标尚未生成合规审查报告");
        }

        String tableType = req.getTableType() != null ? req.getTableType().trim().toLowerCase() : "";
        if (!"technical".equals(tableType) && !"business".equals(tableType)) {
            throw new BusinessException(ResultCode.BAD_REQUEST, "table_type 仅支持 technical 或 business");
        }
        String decision = req.getDecision() != null ? req.getDecision().trim().toUpperCase() : "";
        if (!STATUS_COMPLIANT.equals(decision) && !STATUS_NEGATIVE_DEVIATION.equals(decision)) {
            throw new BusinessException(ResultCode.BAD_REQUEST, "decision 仅支持 COMPLIANT 或 NEGATIVE_DEVIATION");
        }
        String reason = req.getReason() != null ? req.getReason().trim() : "";
        if (reason.isBlank()) {
            throw new BusinessException(ResultCode.BAD_REQUEST, "裁决理由 reason 不能为空");
        }

        List<Map<String, Object>> techTable = parseTableRows(report.getTechnicalDeviationTable());
        List<Map<String, Object>> busTable = parseTableRows(report.getBusinessDeviationTable());
        List<Map<String, Object>> disqTable = parseTableRows(report.getDisqualificationItems());

        List<Map<String, Object>> targetTable = "technical".equals(tableType) ? techTable : busTable;
        Integer itemIndex = req.getItemIndex();
        if (itemIndex == null || itemIndex < 0 || itemIndex >= targetTable.size()) {
            throw new BusinessException(ResultCode.BAD_REQUEST, "目标条款索引越界: " + itemIndex);
        }

        Map<String, Object> targetRow = targetTable.get(itemIndex);
        String previousStatus = stringVal(targetRow.get("status"));
        if (!STATUS_NEEDS_REVIEW.equalsIgnoreCase(previousStatus)) {
            throw new BusinessException(
                    ResultCode.BAD_REQUEST,
                    "仅允许对 NEEDS_REVIEW 状态的条款执行人工裁决，当前状态为: " + previousStatus);
        }

        LocalDateTime now = LocalDateTime.now();
        String effectiveUsername = (reviewerUsername != null && !reviewerUsername.isBlank())
                ? reviewerUsername.trim()
                : "unknown";
        String decidedAtIso = now.format(DateTimeFormatter.ISO_LOCAL_DATE_TIME);

        targetRow.put("status", decision);
        targetRow.put("manual_decision", decision);
        targetRow.put("manual_reason", reason);
        targetRow.put("decided_by", effectiveUsername);
        targetRow.put("decided_at", decidedAtIso);
        targetRow.put("confidence", "HIGH");

        String origDesc = stringVal(targetRow.get("deviation_desc"));
        String manualNote = "[人工复核-" + effectiveUsername + "] " + reason;
        targetRow.put("deviation_desc", origDesc.isBlank() ? manualNote : origDesc + "；" + manualNote);

        String clauseName = resolveClauseName(targetRow, tableType, itemIndex);
        if (STATUS_NEGATIVE_DEVIATION.equals(decision) && isStarredOrRedline(targetRow, clauseName)) {
            syncRowIntoDisqualificationTable(disqTable, targetRow);
        }

        CountSummary counts = recomputeCounts(disqTable, techTable, busTable);
        String newOverallStatus;
        if (!disqTable.isEmpty()) {
            newOverallStatus = "FAIL";
        } else if (counts.failCount > 0 || counts.riskCount > 0 || counts.reviewCount > 0) {
            newOverallStatus = "RISK";
        } else {
            newOverallStatus = "PASS";
        }

        try {
            report.setDisqualificationItems(objectMapper.writeValueAsString(disqTable));
            report.setTechnicalDeviationTable(objectMapper.writeValueAsString(techTable));
            report.setBusinessDeviationTable(objectMapper.writeValueAsString(busTable));
        } catch (Exception e) {
            throw new BusinessException(ResultCode.INTERNAL_ERROR, "序列化偏离表失败");
        }
        report.setPassCount(counts.passCount);
        report.setFailCount(counts.failCount);
        report.setRiskCount(counts.riskCount);
        report.setReviewCount(counts.reviewCount);
        report.setOverallStatus(newOverallStatus);

        int expectedVersion = req.getExpectedVersion() != null
                ? req.getExpectedVersion()
                : (report.getVersion() != null ? report.getVersion() : 0);

        int updated = bidComplianceReportMapper.updateWithOptimisticLock(report, expectedVersion);
        if (updated == 0) {
            throw new BusinessException(ResultCode.CONFLICT, "该合规报告已被其他审查员同时更新，请刷新后重试");
        }
        report.setVersion(expectedVersion + 1);
        restoreTransientFields(report);

        if (bidComplianceReviewAuditMapper != null) {
            BidComplianceReviewAudit audit = new BidComplianceReviewAudit();
            audit.setReportId(report.getId());
            audit.setBidId(report.getBidId());
            audit.setTenderId(report.getTenderId());
            audit.setTableType(tableType);
            audit.setClauseIndex(itemIndex);
            audit.setClauseName(truncate(clauseName, 255));
            audit.setPreviousStatus(STATUS_NEEDS_REVIEW);
            audit.setNewStatus(decision);
            audit.setDecisionReason(truncate(reason, 500));
            audit.setReviewerUserId(reviewerUserId != null ? reviewerUserId : 0L);
            audit.setReviewerUsername(truncate(effectiveUsername, 64));
            audit.setDecidedAt(now);
            bidComplianceReviewAuditMapper.insert(audit);
        }

        log.info("人工合规裁决完成 bidId={} reportId={} table={} index={} {}->{} version={}->{} reviewer={}",
                bidId, report.getId(), tableType, itemIndex, previousStatus, decision,
                expectedVersion, expectedVersion + 1, effectiveUsername);
        return report;
    }

    /**
     * 查询指定投标的人工复核裁决审计日志列表（按时间倒序）。
     */
    public List<BidComplianceReviewAudit> listComplianceAudits(Long bidId) {
        if (bidComplianceReviewAuditMapper == null) {
            return List.of();
        }
        return bidComplianceReviewAuditMapper.selectList(
                new LambdaQueryWrapper<BidComplianceReviewAudit>()
                        .eq(BidComplianceReviewAudit::getBidId, bidId)
                        .orderByDesc(BidComplianceReviewAudit::getDecidedAt)
                        .orderByDesc(BidComplianceReviewAudit::getId));
    }

    private List<Map<String, Object>> parseTableRows(String json) {
        if (json == null || json.isBlank()) {
            return new ArrayList<>();
        }
        try {
            List<Map<String, Object>> parsed = objectMapper.readValue(
                    json, new TypeReference<List<Map<String, Object>>>() {});
            List<Map<String, Object>> mutable = new ArrayList<>(parsed != null ? parsed.size() : 0);
            if (parsed != null) {
                for (Map<String, Object> row : parsed) {
                    mutable.add(row != null ? new LinkedHashMap<>(row) : new LinkedHashMap<>());
                }
            }
            return mutable;
        } catch (Exception e) {
            throw new BusinessException(ResultCode.INTERNAL_ERROR, "偏离表 JSON 解析失败");
        }
    }

    private static boolean isStarredOrRedline(Map<String, Object> row, String clauseName) {
        Object starred = row.get("is_starred");
        if (starred instanceof Boolean b && b) {
            return true;
        }
        if (starred != null && "true".equalsIgnoreCase(String.valueOf(starred).trim())) {
            return true;
        }
        String category = stringVal(row.get("category"));
        if ("废标红线".equals(category)) {
            return true;
        }
        return (clauseName != null && clauseName.contains("★"))
                || stringVal(row.get("tender_requirement")).contains("★");
    }

    private static void syncRowIntoDisqualificationTable(
            List<Map<String, Object>> disqTable,
            Map<String, Object> targetRow) {
        String key = rowDedupeKey(targetRow);
        for (Map<String, Object> existing : disqTable) {
            if (key.equals(rowDedupeKey(existing))) {
                existing.putAll(targetRow);
                return;
            }
        }
        Map<String, Object> copy = new LinkedHashMap<>(targetRow);
        copy.put("item_no", String.format("D-%02d", disqTable.size() + 1));
        disqTable.add(copy);
    }

    private static CountSummary recomputeCounts(
            List<Map<String, Object>> disqTable,
            List<Map<String, Object>> techTable,
            List<Map<String, Object>> busTable) {
        List<Map<String, Object>> allUnique = new ArrayList<>(
                techTable.size() + busTable.size() + disqTable.size());
        Set<String> seenKeys = new LinkedHashSet<>();

        for (Map<String, Object> row : techTable) {
            seenKeys.add(rowDedupeKey(row));
            allUnique.add(row);
        }
        for (Map<String, Object> row : busTable) {
            seenKeys.add(rowDedupeKey(row));
            allUnique.add(row);
        }
        for (Map<String, Object> row : disqTable) {
            if (seenKeys.add(rowDedupeKey(row))) {
                allUnique.add(row);
            }
        }

        int pass = 0;
        int fail = 0;
        int risk = 0;
        int review = 0;
        for (Map<String, Object> row : allUnique) {
            String st = stringVal(row.get("status")).toUpperCase();
            if (STATUS_COMPLIANT.equals(st) || STATUS_POSITIVE_DEVIATION.equals(st)) {
                pass++;
            } else if (STATUS_NEGATIVE_DEVIATION.equals(st)) {
                fail++;
            } else if (STATUS_MISSING.equals(st) || "RISK".equals(st)) {
                risk++;
            } else if (STATUS_NEEDS_REVIEW.equals(st)) {
                review++;
            }
        }
        return new CountSummary(pass, fail, risk, review);
    }

    private static String rowDedupeKey(Map<String, Object> row) {
        String param = stringVal(row.get("parameter_name"));
        String clause = stringVal(row.get("clause"));
        String req = stringVal(row.get("tender_requirement"));
        if (param.isEmpty() && clause.isEmpty() && req.isEmpty()) {
            return String.valueOf(System.identityHashCode(row));
        }
        return param + "|" + clause + "|" + req;
    }

    private static String resolveClauseName(Map<String, Object> row, String tableType, int itemIndex) {
        for (String key : List.of("parameter_name", "clause_name", "clause", "item_name", "item_no", "tender_requirement")) {
            String val = stringVal(row.get(key));
            if (!val.isBlank()) {
                return val;
            }
        }
        return tableType + "#" + itemIndex;
    }

    private void restoreTransientFields(BidComplianceReport report) {
        if (report != null && report.getAgentStats() == null
                && report.getAgentStatsJson() != null && !report.getAgentStatsJson().isBlank()) {
            try {
                report.setAgentStats(objectMapper.readValue(report.getAgentStatsJson(), Object.class));
            } catch (Exception e) {
                log.warn("反序列化 agent_stats_json 失败 bidId={}: {}", report.getBidId(), e.getMessage());
            }
        }
    }

    private static String stringVal(Object obj) {
        return obj == null ? "" : String.valueOf(obj).trim();
    }

    private static String truncate(String s, int maxLen) {
        if (s == null) {
            return "";
        }
        return s.length() <= maxLen ? s : s.substring(0, maxLen);
    }

    private record CountSummary(int passCount, int failCount, int riskCount, int reviewCount) {
    }
}
