package com.bidding.service;

import com.baomidou.mybatisplus.core.conditions.query.LambdaQueryWrapper;
import com.bidding.common.BusinessException;
import com.bidding.common.ResultCode;
import com.bidding.common.Roles;
import com.bidding.dto.ExpertBatchScoreDTO;
import com.bidding.dto.ExpertScoreItemDTO;
import com.bidding.entity.Bid;
import com.bidding.entity.BidComplianceReport;
import com.bidding.entity.ExpertEvaluation;
import com.bidding.entity.TenderExpert;
import com.bidding.entity.TenderProject;
import com.bidding.entity.User;
import com.bidding.mapper.BidComplianceReportMapper;
import com.bidding.mapper.BidMapper;
import com.bidding.mapper.ExpertEvaluationMapper;
import com.bidding.mapper.TenderExpertMapper;
import com.bidding.mapper.TenderProjectMapper;
import com.bidding.mapper.UserMapper;
import com.bidding.security.SecurityUtil;
import com.bidding.vo.BidVO;
import com.bidding.vo.ExpertScoreMatrixSummaryVO;
import com.bidding.vo.MyExpertEvaluationVO;
import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;
import lombok.extern.slf4j.Slf4j;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.math.BigDecimal;
import java.math.RoundingMode;
import java.time.LocalDateTime;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.HashMap;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.stream.Collectors;

/**
 * P1: 评标委员会多专家协同独立评标与打分汇总服务。
 *
 * <p>核心业务与法律法规实现：
 * 1. 独立打分与隐私隔离：专家只能查阅与修改本人的打分草稿，提交前严禁跨专家横向串通查看；
 * 2. 电子签名锁定：专家提交 SUBMITTED 状态并签名后不可擅自修改，确保评标严肃性与不可篡改性；
 * 3. 极值剔除与加权算术平均汇总算法：当正式提交的专家数量 >= 5 时，依法执行去掉一个最高分、
 *    去掉一个最低分，对剩余专家得分进行算术平均（保留 2 位小数，四舍五入），输出矩阵与候选人排名；
 * 4. 初审废标自动剔除：关联 {@code bid_compliance_reports} 跳过 {@code overall_status='FAIL'} 或 {@code bids.status='rejected'} 的投标；
 * 5. 权限严格校验（fail-closed）：支持 {@code ADMIN}、归属 {@code TENDER} 以及通过 {@code tender_experts} 指派的 {@code EXPERT}；
 *    汇总矩阵仅限 {@code ADMIN}、归属 {@code TENDER} 或 {@code expert_role='leader'} 组长查阅。
 */
@Slf4j
@Service
public class ExpertEvaluationService {

    private static final BigDecimal MAX_SCORE = new BigDecimal("100");

    private final ExpertEvaluationMapper expertEvaluationMapper;
    private final TenderProjectMapper tenderProjectMapper;
    private final BidMapper bidMapper;
    private final UserMapper userMapper;
    private final TenderUnitResolver tenderUnitResolver;
    private final ObjectMapper objectMapper;
    private final TenderExpertMapper tenderExpertMapper;
    private final BidComplianceReportMapper bidComplianceReportMapper;

    public ExpertEvaluationService(
            ExpertEvaluationMapper expertEvaluationMapper,
            TenderProjectMapper tenderProjectMapper,
            BidMapper bidMapper,
            UserMapper userMapper,
            TenderUnitResolver tenderUnitResolver,
            ObjectMapper objectMapper) {
        this(expertEvaluationMapper, tenderProjectMapper, bidMapper, userMapper,
                tenderUnitResolver, objectMapper, null, null);
    }

    @Autowired
    public ExpertEvaluationService(
            ExpertEvaluationMapper expertEvaluationMapper,
            TenderProjectMapper tenderProjectMapper,
            BidMapper bidMapper,
            UserMapper userMapper,
            TenderUnitResolver tenderUnitResolver,
            ObjectMapper objectMapper,
            TenderExpertMapper tenderExpertMapper,
            BidComplianceReportMapper bidComplianceReportMapper) {
        this.expertEvaluationMapper = expertEvaluationMapper;
        this.tenderProjectMapper = tenderProjectMapper;
        this.bidMapper = bidMapper;
        this.userMapper = userMapper;
        this.tenderUnitResolver = tenderUnitResolver;
        this.objectMapper = objectMapper;
        this.tenderExpertMapper = tenderExpertMapper;
        this.bidComplianceReportMapper = bidComplianceReportMapper;
    }

    /**
     * 1. 专家保存个人打分草稿或正式提交评分。
     */
    @Transactional(rollbackFor = Exception.class)
    public void submitExpertScores(Long tenderId, ExpertBatchScoreDTO dto) {
        if (tenderId == null) {
            throw new BusinessException(ResultCode.BAD_REQUEST, "tenderId 不能为空");
        }
        if (dto == null) {
            throw new BusinessException(ResultCode.BAD_REQUEST, "打分入参不能为空");
        }

        assertCanScore(tenderId);
        Long currentUserId = SecurityUtil.getCurrentUserId();

        // 解析专家姓名
        String expertName = dto.getExpertName();
        if (expertName == null || expertName.trim().isEmpty()) {
            User user = userMapper.selectById(currentUserId);
            expertName = (user != null && user.getUsername() != null) ? user.getUsername() : ("专家_" + currentUserId);
        }

        // 提取打分项列表（兼顾批量数组与单条入参）
        List<ExpertScoreItemDTO> items = new ArrayList<>();
        if (dto.getScores() != null && !dto.getScores().isEmpty()) {
            items.addAll(dto.getScores());
        } else if (dto.getBidId() != null) {
            ExpertScoreItemDTO singleItem = new ExpertScoreItemDTO();
            singleItem.setBidId(dto.getBidId());
            singleItem.setTechnicalScore(dto.getTechnicalScore());
            singleItem.setBusinessScore(dto.getBusinessScore());
            singleItem.setTotalScore(dto.getTotalScore());
            singleItem.setScoreModifications(dto.getScoreModifications());
            singleItem.setStatus(dto.getStatus());
            singleItem.setSignature(dto.getSignature());
            items.add(singleItem);
        }

        if (items.isEmpty()) {
            throw new BusinessException(ResultCode.BAD_REQUEST, "打分列表不能为空");
        }

        String batchStatus = "DRAFT".equalsIgnoreCase(dto.getStatus()) ? "DRAFT" : "SUBMITTED";

        for (ExpertScoreItemDTO item : items) {
            Long bidId = item.getBidId();
            if (bidId == null) {
                throw new BusinessException(ResultCode.BAD_REQUEST, "投标记录 bidId 不能为空");
            }

            Bid bid = bidMapper.selectById(bidId);
            if (bid == null) {
                throw new BusinessException(ResultCode.NOT_FOUND, "投标记录不存在 bidId=" + bidId);
            }
            if (!tenderId.equals(bid.getTenderProjectId())) {
                throw new BusinessException(ResultCode.BAD_REQUEST, "投标记录不属于当前标段");
            }

            // 检查历史评分记录
            LambdaQueryWrapper<ExpertEvaluation> query = new LambdaQueryWrapper<ExpertEvaluation>()
                    .eq(ExpertEvaluation::getTenderId, tenderId)
                    .eq(ExpertEvaluation::getExpertId, currentUserId)
                    .eq(ExpertEvaluation::getBidId, bidId);
            ExpertEvaluation existing = expertEvaluationMapper.selectOne(query);

            // 若已正式提交且不是系统管理员，严禁再次修改打分（法律合规防篡改）
            if (existing != null && "SUBMITTED".equalsIgnoreCase(existing.getStatus())
                    && !Roles.ADMIN.equalsIgnoreCase(SecurityUtil.getCurrentRole())) {
                throw new BusinessException(ResultCode.BAD_REQUEST, "专家评分已正式签署提交锁定，不可擅自修改");
            }

            // 分数计算与严格合法性校验（非负、合理区间 [0, 100]、总分不超过 100 且与分项之和一致）
            BigDecimal tech = item.getTechnicalScore();
            BigDecimal biz = item.getBusinessScore();
            if (tech == null || biz == null) {
                throw new BusinessException(ResultCode.BAD_REQUEST, "技术标得分与商务标得分均不能为空");
            }
            if (tech.compareTo(BigDecimal.ZERO) < 0 || tech.compareTo(MAX_SCORE) > 0) {
                throw new BusinessException(ResultCode.BAD_REQUEST, "技术标得分必须在 0 ~ 100 之间");
            }
            if (biz.compareTo(BigDecimal.ZERO) < 0 || biz.compareTo(MAX_SCORE) > 0) {
                throw new BusinessException(ResultCode.BAD_REQUEST, "商务标得分必须在 0 ~ 100 之间");
            }
            BigDecimal expectedTotal = tech.add(biz);
            if (expectedTotal.compareTo(MAX_SCORE) > 0) {
                throw new BusinessException(ResultCode.BAD_REQUEST, "综合总分（技术分 + 商务分）不能超过 100 分");
            }
            BigDecimal total = item.getTotalScore();
            if (total == null) {
                total = expectedTotal;
            } else if (total.compareTo(expectedTotal) != 0) {
                throw new BusinessException(ResultCode.BAD_REQUEST, "总分与技术标得分、商务标得分之和不一致");
            }

            // 修改记录转 JSON 串
            String modificationsJson = null;
            if (item.getScoreModifications() != null) {
                try {
                    modificationsJson = objectMapper.writeValueAsString(item.getScoreModifications());
                } catch (JsonProcessingException e) {
                    log.warn("序列化修改原因异常: {}", e.getMessage());
                }
            }

            String itemStatus = item.getStatus() != null ? item.getStatus().toUpperCase() : batchStatus;
            if (!"DRAFT".equals(itemStatus) && !"SUBMITTED".equals(itemStatus)) {
                throw new BusinessException(ResultCode.BAD_REQUEST, "评分状态仅支持 DRAFT 或 SUBMITTED");
            }
            String signature = item.getSignature() != null ? item.getSignature() : dto.getSignature();

            if (existing == null) {
                ExpertEvaluation newEval = new ExpertEvaluation();
                newEval.setTenderId(tenderId);
                newEval.setExpertId(currentUserId);
                newEval.setExpertName(expertName);
                newEval.setBidId(bidId);
                newEval.setTechnicalScore(tech);
                newEval.setBusinessScore(biz);
                newEval.setTotalScore(total);
                newEval.setScoreModifications(modificationsJson);
                newEval.setStatus(itemStatus);
                newEval.setSignature(signature);
                newEval.setCreatedAt(LocalDateTime.now());
                newEval.setUpdatedAt(LocalDateTime.now());
                expertEvaluationMapper.insert(newEval);
            } else {
                existing.setExpertName(expertName);
                existing.setTechnicalScore(tech);
                existing.setBusinessScore(biz);
                existing.setTotalScore(total);
                existing.setScoreModifications(modificationsJson);
                existing.setStatus(itemStatus);
                if (signature != null && !signature.isBlank()) {
                    existing.setSignature(signature);
                }
                existing.setUpdatedAt(LocalDateTime.now());
                expertEvaluationMapper.updateById(existing);
            }
        }
    }

    /**
     * 2. 查询当前登录专家对某标段所有有效投标单位的打分状态与草稿（自动过滤初审废标单位）。
     * 权限铁律：严格过滤 expert_id = currentUserId，防止专家间横向泄露。
     */
    public MyExpertEvaluationVO getMyEvaluations(Long tenderId) {
        if (tenderId == null) {
            throw new BusinessException(ResultCode.BAD_REQUEST, "tenderId 不能为空");
        }
        TenderProject project = assertCanScore(tenderId);
        Long currentUserId = SecurityUtil.getCurrentUserId();

        // 获取本项目所有投标单位并过滤初审废标单位
        List<BidVO> allBids = bidMapper.selectBidVOList(tenderId);
        FilteredBids filtered = filterValidBids(tenderId, allBids, null);
        List<BidVO> bidList = filtered.validBids();

        // 仅查询本人打分
        LambdaQueryWrapper<ExpertEvaluation> query = new LambdaQueryWrapper<ExpertEvaluation>()
                .eq(ExpertEvaluation::getTenderId, tenderId)
                .eq(ExpertEvaluation::getExpertId, currentUserId);
        List<ExpertEvaluation> myEvals = expertEvaluationMapper.selectList(query);
        Map<Long, ExpertEvaluation> myEvalMap = myEvals.stream()
                .collect(Collectors.toMap(ExpertEvaluation::getBidId, e -> e, (a, b) -> a));

        User user = userMapper.selectById(currentUserId);
        String expertName = (user != null && user.getUsername() != null) ? user.getUsername() : ("专家_" + currentUserId);

        List<MyExpertEvaluationVO.Item> items = new ArrayList<>();
        boolean allSubmitted = !bidList.isEmpty();

        for (BidVO bid : bidList) {
            MyExpertEvaluationVO.Item item = new MyExpertEvaluationVO.Item();
            item.setBidId(bid.getId());
            item.setBidderName(bid.getManufacturerName());
            item.setBidPrice(bid.getTotalAmount());

            ExpertEvaluation eval = myEvalMap.get(bid.getId());
            if (eval != null) {
                item.setTechnicalScore(eval.getTechnicalScore());
                item.setBusinessScore(eval.getBusinessScore());
                item.setTotalScore(eval.getTotalScore());
                item.setStatus(eval.getStatus());
                item.setSignature(eval.getSignature());
                item.setUpdatedAt(eval.getUpdatedAt());

                if (eval.getScoreModifications() != null && !eval.getScoreModifications().isBlank()) {
                    try {
                        Object mods = objectMapper.readValue(eval.getScoreModifications(),
                                new TypeReference<List<Map<String, Object>>>() {});
                        item.setScoreModifications(mods);
                    } catch (Exception e) {
                        item.setScoreModifications(eval.getScoreModifications());
                    }
                }
                if (!"SUBMITTED".equalsIgnoreCase(eval.getStatus())) {
                    allSubmitted = false;
                }
            } else {
                item.setStatus("NOT_STARTED");
                allSubmitted = false;
            }
            items.add(item);
        }

        MyExpertEvaluationVO vo = new MyExpertEvaluationVO();
        vo.setTenderId(tenderId);
        vo.setProjectNumber(project.getProjectNumber());
        vo.setEquipmentName(project.getEquipmentName());
        vo.setExpertId(currentUserId);
        vo.setExpertName(expertName);
        vo.setAllSubmitted(allSubmitted);
        vo.setDisqualifiedCount(filtered.disqualifiedCount());
        vo.setItems(items);
        return vo;
    }

    /**
     * 3. 评委会多专家打分汇总算法与打分矩阵（自动过滤初审废标单位）。
     * 当专家数 >= 5 时执行去掉一个最高分、一个最低分计算算术平均分，输出综合矩阵与排名。
     */
    public ExpertScoreMatrixSummaryVO getScoreSummary(Long tenderId) {
        if (tenderId == null) {
            throw new BusinessException(ResultCode.BAD_REQUEST, "tenderId 不能为空");
        }
        assertCanViewSummary(tenderId);

        TenderProject project = tenderProjectMapper.selectById(tenderId);
        if (project == null) {
            throw new BusinessException(ResultCode.NOT_FOUND, "招标项目不存在");
        }

        List<BidVO> allBids = bidMapper.selectBidVOList(tenderId);
        FilteredBids filtered = filterValidBids(tenderId, allBids, null);
        List<BidVO> bidList = filtered.validBids();

        // 查询所有打分记录
        LambdaQueryWrapper<ExpertEvaluation> query = new LambdaQueryWrapper<ExpertEvaluation>()
                .eq(ExpertEvaluation::getTenderId, tenderId);
        List<ExpertEvaluation> allEvals = expertEvaluationMapper.selectList(query);

        // 仅正式提交 (SUBMITTED) 的专家评分参与极值剔除与综合得分汇总
        List<ExpertEvaluation> submittedEvals = allEvals.stream()
                .filter(e -> "SUBMITTED".equalsIgnoreCase(e.getStatus()))
                .collect(Collectors.toList());

        // 统计专家清单（按 expertId 排序去重）
        Map<Long, String> expertNameMap = new LinkedHashMap<>();
        allEvals.forEach(e -> expertNameMap.putIfAbsent(e.getExpertId(), e.getExpertName()));

        Map<Long, List<ExpertEvaluation>> submittedByExpert = submittedEvals.stream()
                .collect(Collectors.groupingBy(ExpertEvaluation::getExpertId));

        List<ExpertScoreMatrixSummaryVO.ExpertHeader> headers = new ArrayList<>();
        expertNameMap.forEach((expId, expName) -> {
            ExpertScoreMatrixSummaryVO.ExpertHeader h = new ExpertScoreMatrixSummaryVO.ExpertHeader();
            h.setExpertId(expId);
            h.setExpertName(expName);
            boolean submitted = submittedByExpert.containsKey(expId);
            h.setStatus(submitted ? "SUBMITTED" : "DRAFT");
            headers.add(h);
        });

        int totalExpertsCount = expertNameMap.size();
        int submittedExpertsCount = submittedByExpert.size();
        boolean isTrimmed = submittedExpertsCount >= 5;

        // 按投标单位分组 submittedEvals
        Map<Long, List<ExpertEvaluation>> evalsByBid = submittedEvals.stream()
                .collect(Collectors.groupingBy(ExpertEvaluation::getBidId));

        List<ExpertScoreMatrixSummaryVO.Row> rows = new ArrayList<>();

        for (BidVO bid : bidList) {
            ExpertScoreMatrixSummaryVO.Row row = new ExpertScoreMatrixSummaryVO.Row();
            row.setBidId(bid.getId());
            row.setBidderName(bid.getManufacturerName());
            row.setBidPrice(bid.getTotalAmount());

            List<ExpertEvaluation> evals = evalsByBid.getOrDefault(bid.getId(), List.of());
            Map<String, ExpertScoreMatrixSummaryVO.Cell> cellMap = new HashMap<>();

            for (ExpertEvaluation e : evals) {
                ExpertScoreMatrixSummaryVO.Cell cell = new ExpertScoreMatrixSummaryVO.Cell();
                cell.setExpertId(e.getExpertId());
                cell.setExpertName(e.getExpertName());
                cell.setTechnicalScore(e.getTechnicalScore());
                cell.setBusinessScore(e.getBusinessScore());
                cell.setTotalScore(e.getTotalScore());
                cell.setStatus(e.getStatus());
                cell.setSignature(e.getSignature());
                cellMap.put(String.valueOf(e.getExpertId()), cell);
            }

            ScoreAggregate agg = computeScoreAggregate(evals, isTrimmed);
            if (agg.highestIdx() >= 0) {
                ExpertEvaluation highEval = evals.get(agg.highestIdx());
                ExpertScoreMatrixSummaryVO.Cell c = cellMap.get(String.valueOf(highEval.getExpertId()));
                if (c != null) {
                    c.setIsHighest(true);
                }
            }
            if (agg.lowestIdx() >= 0) {
                ExpertEvaluation lowEval = evals.get(agg.lowestIdx());
                ExpertScoreMatrixSummaryVO.Cell c = cellMap.get(String.valueOf(lowEval.getExpertId()));
                if (c != null) {
                    c.setIsLowest(true);
                }
            }

            row.setAvgTechnicalScore(agg.avgTech());
            row.setAvgBusinessScore(agg.avgBiz());
            row.setFinalScore(agg.avgTotal());
            row.setExpertScores(cellMap);
            rows.add(row);
        }

        // 最终综合排名：先按 finalScore 降序，再按 avgTechnicalScore 降序，最后按 bidPrice 升序
        rows.sort(Comparator
                .comparing(ExpertScoreMatrixSummaryVO.Row::getFinalScore, Comparator.reverseOrder())
                .thenComparing(ExpertScoreMatrixSummaryVO.Row::getAvgTechnicalScore, Comparator.reverseOrder())
                .thenComparing(ExpertScoreMatrixSummaryVO.Row::getBidPrice, Comparator.nullsLast(Comparator.naturalOrder())));

        for (int i = 0; i < rows.size(); i++) {
            rows.get(i).setRank(i + 1);
        }

        ExpertScoreMatrixSummaryVO summary = new ExpertScoreMatrixSummaryVO();
        summary.setTenderId(tenderId);
        summary.setProjectNumber(project.getProjectNumber());
        summary.setEquipmentName(project.getEquipmentName());
        summary.setTotalExpertsCount(totalExpertsCount);
        summary.setSubmittedExpertsCount(submittedExpertsCount);
        summary.setDisqualifiedCount(filtered.disqualifiedCount());
        summary.setIsTrimmed(isTrimmed);
        if (isTrimmed) {
            summary.setRuleNotice("依据《中华人民共和国招标投标法》第40条，评委会专家达 " + submittedExpertsCount
                    + " 人（>=5人），已依法剔除每个投标单位的 1 个最高分与 1 个最低分后计算加权算术平均分。");
        } else {
            summary.setRuleNotice("当前正式提交打分的专家人数为 " + submittedExpertsCount
                    + " 人（不足5人），未达到法定极值剔除门槛（需>=5人），按全量已提交专家的算术平均分汇总。");
        }
        summary.setExperts(headers);
        summary.setRows(rows);
        return summary;
    }

    /**
     * 供综合评审报告服务调用：汇总标段有效投标的专家正式提交评分，输出 Python {@code expert_consensus_scores} 契约列表。
     * 若尚无任何专家正式提交针对有效投标的评分，返回空列表（Python 侧回退 AI_DRAFT）。
     */
    public List<Map<String, Object>> buildConsensusScoresForEvaluation(
            Long tenderId,
            List<BidVO> allBids,
            List<BidComplianceReport> compReports) {
        if (tenderId == null || allBids == null || allBids.isEmpty()) {
            return List.of();
        }
        FilteredBids filtered = filterValidBids(tenderId, allBids, compReports);
        List<BidVO> validBids = filtered.validBids();
        if (validBids.isEmpty()) {
            return List.of();
        }

        Set<Long> validBidIds = new HashSet<>();
        for (BidVO b : validBids) {
            if (b.getId() != null) {
                validBidIds.add(b.getId());
            }
        }

        List<ExpertEvaluation> submittedEvals = expertEvaluationMapper.selectList(
                new LambdaQueryWrapper<ExpertEvaluation>()
                        .eq(ExpertEvaluation::getTenderId, tenderId)
                        .eq(ExpertEvaluation::getStatus, "SUBMITTED"));
        if (submittedEvals == null || submittedEvals.isEmpty()) {
            return List.of();
        }

        List<ExpertEvaluation> validSubmitted = submittedEvals.stream()
                .filter(e -> e.getBidId() != null && validBidIds.contains(e.getBidId())
                        && "SUBMITTED".equalsIgnoreCase(e.getStatus()))
                .collect(Collectors.toList());
        if (validSubmitted.isEmpty()) {
            return List.of();
        }

        long distinctExpertCount = validSubmitted.stream()
                .map(ExpertEvaluation::getExpertId)
                .filter(id -> id != null)
                .distinct()
                .count();
        boolean isTrimmed = distinctExpertCount >= 5;

        Map<Long, List<ExpertEvaluation>> evalsByBid = validSubmitted.stream()
                .collect(Collectors.groupingBy(ExpertEvaluation::getBidId));

        List<Map<String, Object>> consensusList = new ArrayList<>();
        for (BidVO bid : validBids) {
            List<ExpertEvaluation> bidEvals = evalsByBid.get(bid.getId());
            if (bidEvals == null || bidEvals.isEmpty()) {
                continue;
            }
            ScoreAggregate agg = computeScoreAggregate(bidEvals, isTrimmed);
            Map<String, Object> entry = new LinkedHashMap<>();
            entry.put("bid_id", bid.getId());
            entry.put("avg_technical_score", agg.avgTech().doubleValue());
            entry.put("avg_business_score", agg.avgBiz().doubleValue());
            entry.put("avg_total_score", agg.avgTotal().doubleValue());
            entry.put("submitted_expert_count", bidEvals.size());
            entry.put("extreme_trimmed", agg.trimmedApplied());
            consensusList.add(entry);
        }
        return consensusList;
    }

    private record FilteredBids(List<BidVO> validBids, int disqualifiedCount) {}

    private record ScoreAggregate(
            BigDecimal avgTech,
            BigDecimal avgBiz,
            BigDecimal avgTotal,
            int highestIdx,
            int lowestIdx,
            boolean trimmedApplied) {}

    private FilteredBids filterValidBids(Long tenderId,
                                         List<BidVO> allBids,
                                         List<BidComplianceReport> preloadedReports) {
        if (allBids == null || allBids.isEmpty()) {
            return new FilteredBids(List.of(), 0);
        }
        List<BidComplianceReport> reports = preloadedReports;
        if (reports == null && bidComplianceReportMapper != null) {
            reports = bidComplianceReportMapper.selectList(
                    new LambdaQueryWrapper<BidComplianceReport>()
                            .eq(BidComplianceReport::getTenderId, tenderId));
        }
        Map<Long, String> latestComplianceStatus = new HashMap<>();
        Map<Long, Long> latestReportId = new HashMap<>();
        if (reports != null) {
            for (BidComplianceReport cr : reports) {
                if (cr.getBidId() == null) {
                    continue;
                }
                long currentId = cr.getId() != null ? cr.getId() : 0L;
                Long prevId = latestReportId.get(cr.getBidId());
                if (prevId == null || currentId >= prevId) {
                    latestReportId.put(cr.getBidId(), currentId);
                    latestComplianceStatus.put(cr.getBidId(), cr.getOverallStatus());
                }
            }
        }

        List<BidVO> validBids = new ArrayList<>();
        int disqualifiedCount = 0;
        for (BidVO bid : allBids) {
            boolean rejectedBid = "rejected".equalsIgnoreCase(bid.getStatus());
            boolean failedCompliance = "FAIL".equalsIgnoreCase(latestComplianceStatus.get(bid.getId()));
            if (rejectedBid || failedCompliance) {
                disqualifiedCount++;
            } else {
                validBids.add(bid);
            }
        }
        return new FilteredBids(validBids, disqualifiedCount);
    }

    private ScoreAggregate computeScoreAggregate(List<ExpertEvaluation> evals, boolean isTrimmed) {
        int n = evals.size();
        BigDecimal zero = BigDecimal.ZERO.setScale(2, RoundingMode.HALF_UP);
        if (n == 0) {
            return new ScoreAggregate(zero, zero, zero, -1, -1, false);
        }

        if (isTrimmed && n >= 5) {
            int highestIdx = -1;
            BigDecimal maxVal = null;
            int lowestIdx = -1;
            BigDecimal minVal = null;

            for (int i = 0; i < n; i++) {
                BigDecimal total = evals.get(i).getTotalScore();
                if (maxVal == null || total.compareTo(maxVal) > 0) {
                    maxVal = total;
                    highestIdx = i;
                }
                if (minVal == null || total.compareTo(minVal) < 0) {
                    minVal = total;
                    lowestIdx = i;
                }
            }

            if (highestIdx == lowestIdx) {
                lowestIdx = (highestIdx == 0) ? 1 : 0;
            }

            BigDecimal sumTech = BigDecimal.ZERO;
            BigDecimal sumBiz = BigDecimal.ZERO;
            BigDecimal sumTotal = BigDecimal.ZERO;
            int retainedCount = 0;

            for (int i = 0; i < n; i++) {
                if (i == highestIdx || i == lowestIdx) {
                    continue;
                }
                ExpertEvaluation e = evals.get(i);
                sumTech = sumTech.add(e.getTechnicalScore());
                sumBiz = sumBiz.add(e.getBusinessScore());
                sumTotal = sumTotal.add(e.getTotalScore());
                retainedCount++;
            }

            if (retainedCount > 0) {
                BigDecimal divisor = BigDecimal.valueOf(retainedCount);
                return new ScoreAggregate(
                        sumTech.divide(divisor, 2, RoundingMode.HALF_UP),
                        sumBiz.divide(divisor, 2, RoundingMode.HALF_UP),
                        sumTotal.divide(divisor, 2, RoundingMode.HALF_UP),
                        highestIdx,
                        lowestIdx,
                        true);
            }
        }

        BigDecimal sumTech = BigDecimal.ZERO;
        BigDecimal sumBiz = BigDecimal.ZERO;
        BigDecimal sumTotal = BigDecimal.ZERO;
        for (ExpertEvaluation e : evals) {
            sumTech = sumTech.add(e.getTechnicalScore());
            sumBiz = sumBiz.add(e.getBusinessScore());
            sumTotal = sumTotal.add(e.getTotalScore());
        }
        BigDecimal divisor = BigDecimal.valueOf(n);
        return new ScoreAggregate(
                sumTech.divide(divisor, 2, RoundingMode.HALF_UP),
                sumBiz.divide(divisor, 2, RoundingMode.HALF_UP),
                sumTotal.divide(divisor, 2, RoundingMode.HALF_UP),
                -1,
                -1,
                false);
    }

    /**
     * 权限校验（fail-closed）：仅系统管理员（admin）、归属招标单位（tender）以及在 tender_experts 中指派的专家（expert）可参与打分；
     * 其余一律 403 拦截。
     */
    private TenderProject assertCanScore(Long tenderId) {
        String role = SecurityUtil.getCurrentRole();
        if (role == null) {
            throw new BusinessException(ResultCode.UNAUTHORIZED);
        }
        if (Roles.MANUFACTURER.equalsIgnoreCase(role)) {
            throw new BusinessException(ResultCode.FORBIDDEN, "投标厂家严禁参与专家评标打分");
        }

        TenderProject project = tenderProjectMapper.selectById(tenderId);
        if (project == null) {
            throw new BusinessException(ResultCode.NOT_FOUND, "招标项目不存在");
        }

        if (Roles.ADMIN.equalsIgnoreCase(role)) {
            return project;
        }

        if (Roles.TENDER.equalsIgnoreCase(role)) {
            Long myUnitId = tenderUnitResolver.currentTenderUnitId();
            if (myUnitId == null || !myUnitId.equals(project.getTenderUnitId())) {
                log.warn("专家打分拒绝（非本单位项目）role={} userId={} tenderId={} myUnitId={} ownerUnitId={}",
                        role, SecurityUtil.getCurrentUserId(), project.getId(), myUnitId, project.getTenderUnitId());
                throw new BusinessException(ResultCode.FORBIDDEN, "非本单位招标项目，无权参与评标打分");
            }
            return project;
        }

        if (Roles.EXPERT.equalsIgnoreCase(role)) {
            Long userId = SecurityUtil.getCurrentUserId();
            if (tenderExpertMapper != null) {
                Long assigned = tenderExpertMapper.selectCount(
                        new LambdaQueryWrapper<TenderExpert>()
                                .eq(TenderExpert::getTenderId, tenderId)
                                .eq(TenderExpert::getExpertUserId, userId));
                if (assigned != null && assigned > 0) {
                    return project;
                }
            }
            log.warn("专家打分拒绝（未被指派该标段）userId={} tenderId={}", userId, tenderId);
            throw new BusinessException(ResultCode.FORBIDDEN, "未被指派该标段评标任务，无权参与打分");
        }

        log.warn("专家打分拒绝（非法角色）role={} userId={} tenderId={}", role, SecurityUtil.getCurrentUserId(), tenderId);
        throw new BusinessException(ResultCode.FORBIDDEN, "无权参与专家评标打分");
    }

    /**
     * 权限校验（fail-closed）：仅系统管理员（admin）、归属招标单位（tender）或指派且 expert_role=='leader' 的专家组长可查看汇总打分矩阵。
     */
    public void assertCanViewSummary(Long tenderId) {
        String role = SecurityUtil.getCurrentRole();
        if (role == null) {
            throw new BusinessException(ResultCode.UNAUTHORIZED);
        }
        if (Roles.MANUFACTURER.equalsIgnoreCase(role)) {
            throw new BusinessException(ResultCode.FORBIDDEN, "投标厂家严禁查看专家打分汇总矩阵");
        }
        TenderProject project = tenderProjectMapper.selectById(tenderId);
        if (project == null) {
            throw new BusinessException(ResultCode.NOT_FOUND, "招标项目不存在");
        }

        if (Roles.ADMIN.equalsIgnoreCase(role)) {
            return;
        }

        if (Roles.TENDER.equalsIgnoreCase(role)) {
            Long myUnitId = tenderUnitResolver.currentTenderUnitId();
            if (myUnitId == null || !myUnitId.equals(project.getTenderUnitId())) {
                log.warn("查看打分汇总拒绝（非本单位项目）role={} userId={} tenderId={} myUnitId={} ownerUnitId={}",
                        role, SecurityUtil.getCurrentUserId(), project.getId(), myUnitId, project.getTenderUnitId());
                throw new BusinessException(ResultCode.FORBIDDEN, "非本单位招标项目，无权查看专家打分汇总");
            }
            return;
        }

        if (Roles.EXPERT.equalsIgnoreCase(role)) {
            Long userId = SecurityUtil.getCurrentUserId();
            TenderExpert assignment = tenderExpertMapper != null
                    ? tenderExpertMapper.selectOne(new LambdaQueryWrapper<TenderExpert>()
                            .eq(TenderExpert::getTenderId, tenderId)
                            .eq(TenderExpert::getExpertUserId, userId)
                            .last("LIMIT 1"))
                    : null;
            if (assignment == null) {
                throw new BusinessException(ResultCode.FORBIDDEN, "未被指派该标段评标任务，无权查看专家打分汇总");
            }
            if (!"leader".equalsIgnoreCase(assignment.getExpertRole())) {
                throw new BusinessException(ResultCode.FORBIDDEN, "仅评委组长可查看汇总打分矩阵");
            }
            return;
        }

        throw new BusinessException(ResultCode.FORBIDDEN, "无权查看专家打分汇总矩阵");
    }
}
