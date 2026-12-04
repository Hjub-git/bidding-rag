package com.bidding.controller;

import com.bidding.common.Result;
import com.bidding.dto.ExpertBatchScoreDTO;
import com.bidding.service.ExpertEvaluationService;
import com.bidding.vo.ExpertScoreMatrixSummaryVO;
import com.bidding.vo.MyExpertEvaluationVO;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RestController;

/**
 * P1: 评标委员会多专家独立打分室与评分汇总矩阵控制器。
 *
 * <p>安全隔离铁律：
 * 1. 专家独立性：各专家仅能访问 /my 查看/修改本人的评分草稿，横向专家间严格保密；
 * 2. 汇总受控：仅招标方与组长可访问 /summary 查看最终汇总矩阵，投标方与非归属招标方坚决 403 拦截。
 */
@Slf4j
@RestController
@RequiredArgsConstructor
public class ExpertEvaluationController {

    private final ExpertEvaluationService expertEvaluationService;

    /**
     * 1. 专家提交/保存个人打分（草稿或正式提交）。
     */
    @PostMapping("/api/tenders/{tenderId}/experts/scores")
    public Result<String> submitScores(
            @PathVariable Long tenderId,
            @RequestBody ExpertBatchScoreDTO dto) {
        expertEvaluationService.submitExpertScores(tenderId, dto);
        return Result.ok("评分已成功保存");
    }

    /**
     * 2. 专家查看本人的打分草稿及所有投标单位评审状态。
     */
    @GetMapping("/api/tenders/{tenderId}/experts/scores/my")
    public Result<MyExpertEvaluationVO> getMyScores(
            @PathVariable Long tenderId) {
        MyExpertEvaluationVO myEvaluations = expertEvaluationService.getMyEvaluations(tenderId);
        return Result.ok(myEvaluations);
    }

    /**
     * 3. 招标方与评委组长查看多专家打分对比与极值剔除汇总矩阵。
     */
    @GetMapping("/api/tenders/{tenderId}/experts/scores/summary")
    public Result<ExpertScoreMatrixSummaryVO> getScoreSummary(
            @PathVariable Long tenderId) {
        ExpertScoreMatrixSummaryVO summary = expertEvaluationService.getScoreSummary(tenderId);
        return Result.ok(summary);
    }
}
