package com.bidding.controller;

import com.bidding.common.Result;
import com.bidding.entity.BatchReviewJob;
import com.bidding.service.BatchReviewOrchestratorService;
import com.bidding.service.RagPermissionService;
import lombok.RequiredArgsConstructor;
import org.springframework.security.access.prepost.PreAuthorize;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RestController;

import java.util.Map;

/**
 * 标段批量智能审查与串标汇合编排控制器。
 *
 * <p>权限铁律：仅当前项目归属招标单位（TENDER）与系统管理员（ADMIN）可触发、查看或重试死信子任务；
 * 投标厂家一律拦截返回 403 Forbidden，未登录返回 401 Unauthorized。
 */
@RestController
@RequiredArgsConstructor
public class BatchReviewController {

    private final RagPermissionService ragPermissionService;
    private final BatchReviewOrchestratorService orchestratorService;

    /**
     * 1. 发起指定招标项目的批量投标合规审查扇出任务。
     */
    @PostMapping("/api/tenders/{tenderId}/batch-review")
    @PreAuthorize("hasAnyRole('TENDER','ADMIN')")
    public Result<Map<String, Object>> startBatchReview(
            @PathVariable Long tenderId,
            @RequestBody(required = false) Map<String, Object> body) {
        ragPermissionService.assertCanUpload(tenderId);
        Integer concurrency = parseInteger(body != null ? body.get("concurrency") : null);
        return Result.ok(orchestratorService.startBatchReview(tenderId, concurrency));
    }

    /**
     * 2. 查询指定招标项目最新一次批量审查任务与子项明细。
     */
    @GetMapping("/api/tenders/{tenderId}/batch-review/latest")
    @PreAuthorize("hasAnyRole('TENDER','ADMIN')")
    public Result<Map<String, Object>> getLatestBatchReview(@PathVariable Long tenderId) {
        ragPermissionService.assertCanUpload(tenderId);
        return Result.ok(orchestratorService.getLatestJobByTenderId(tenderId));
    }

    /**
     * 3. 按 jobId 查询批量审查主任务与全部子项明细（带项目归属校验）。
     */
    @GetMapping("/api/batch-reviews/{jobId}")
    @PreAuthorize("hasAnyRole('TENDER','ADMIN')")
    public Result<Map<String, Object>> getBatchReviewDetail(@PathVariable String jobId) {
        BatchReviewJob job = orchestratorService.getJobHeader(jobId);
        ragPermissionService.assertCanUpload(job.getTenderId());
        return Result.ok(orchestratorService.getJobDetail(jobId));
    }

    /**
     * 4. 手动重试死信或失败子任务，并重新推进主任务。
     */
    @PostMapping("/api/batch-reviews/{jobId}/items/{itemId}/retry")
    @PreAuthorize("hasAnyRole('TENDER','ADMIN')")
    public Result<Map<String, Object>> retryBatchReviewItem(
            @PathVariable String jobId,
            @PathVariable Long itemId) {
        BatchReviewJob job = orchestratorService.getJobHeader(jobId);
        ragPermissionService.assertCanUpload(job.getTenderId());
        return Result.ok(orchestratorService.retryItem(jobId, itemId));
    }

    private static Integer parseInteger(Object val) {
        if (val instanceof Number n) {
            return n.intValue();
        }
        if (val instanceof String s && !s.isBlank()) {
            try {
                return Integer.parseInt(s.trim());
            } catch (NumberFormatException ignored) {
                return null;
            }
        }
        return null;
    }
}
