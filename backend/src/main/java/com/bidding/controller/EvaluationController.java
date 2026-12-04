package com.bidding.controller;

import com.bidding.common.BusinessException;
import com.bidding.common.Result;
import com.bidding.common.ResultCode;
import com.bidding.common.Roles;
import com.bidding.entity.AsyncTask;
import com.bidding.entity.TenderEvaluationReport;
import com.bidding.security.SecurityUtil;
import com.bidding.service.AsyncTaskService;
import com.bidding.service.EvaluationService;
import com.bidding.service.RagPermissionService;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.http.ContentDisposition;
import org.springframework.http.HttpHeaders;
import org.springframework.http.MediaType;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;

import java.nio.charset.StandardCharsets;
import java.util.Map;
import java.util.Set;

/**
 * Phase 4: 专家评标打分、综合评审报告生成与长任务管理控制器。
 *
 * <p>安全权限铁律：仅招标方（项目归属招标单位）与系统管理员有权触发打分、查看全量横向评分排名、
 * 导出评审报告 Word 及查询评标/串标等敏感长任务进度；投标厂家及越权招标单位一律 403，未登录一律 401。
 */
@Slf4j
@RestController
@RequiredArgsConstructor
public class EvaluationController {

    private static final MediaType DOCX_MEDIA_TYPE =
            MediaType.parseMediaType(EvaluationService.DOCX_CONTENT_TYPE);

    /** 投标厂家严禁访问的敏感异步任务类型 */
    private static final Set<String> TENDER_SENSITIVE_TASK_TYPES = Set.of(
            "EVALUATION_REPORT",
            "COLLUSION_DETECTION",
            "TENDER_DOCGEN"
    );

    private final RagPermissionService ragPermissionService;
    private final EvaluationService evaluationService;
    private final AsyncTaskService asyncTaskService;

    /**
     * 1. 触发专家评标打分并生成/更新综合评审报告（支持同步或异步长任务模式）。
     */
    @PostMapping("/api/tenders/{tenderId}/evaluation/calculate")
    public Result<Object> triggerEvaluation(
            @PathVariable Long tenderId,
            @RequestParam(value = "async", defaultValue = "false") boolean async,
            @RequestBody(required = false) Map<String, Object> scoringRules) {
        ragPermissionService.assertCanUpload(tenderId);

        if (async) {
            String taskId = evaluationService.startAsyncEvaluation(tenderId, scoringRules);
            return Result.ok(Map.of("task_id", taskId, "status", "RUNNING"));
        } else {
            TenderEvaluationReport report = evaluationService.calculateAndSaveReport(tenderId, scoringRules);
            return Result.ok(report);
        }
    }

    /**
     * 2. 查询指定招标项目的评标委员会综合评审报告。
     */
    @GetMapping("/api/tenders/{tenderId}/evaluation/report")
    public Result<TenderEvaluationReport> getEvaluationReport(@PathVariable Long tenderId) {
        ragPermissionService.assertCanUpload(tenderId);
        TenderEvaluationReport report = evaluationService.getReportByTenderId(tenderId);
        return Result.ok(report);
    }

    /**
     * 3. 导出正式法律效力的《评标委员会综合评审报告》Word 文档。
     */
    @GetMapping("/api/tenders/{tenderId}/evaluation/export-docx")
    public ResponseEntity<byte[]> exportEvaluationDocx(@PathVariable Long tenderId) {
        ragPermissionService.assertCanUpload(tenderId);
        EvaluationService.ExportedDocx exported = evaluationService.exportEvaluationDocx(tenderId);

        ContentDisposition disp = ContentDisposition.attachment()
                .filename(exported.fileName(), StandardCharsets.UTF_8)
                .build();

        return ResponseEntity.ok()
                .contentType(DOCX_MEDIA_TYPE)
                .header(HttpHeaders.CONTENT_DISPOSITION, disp.toString())
                .body(exported.bytes());
    }

    /**
     * 4. 查询统一异步长任务进度与状态（0%~100%），严格校验归属防止 IDOR 越权。
     */
    @GetMapping("/api/tasks/{taskId}/progress")
    public Result<AsyncTask> getTaskProgress(@PathVariable String taskId) {
        String role = assertAuthenticated();
        AsyncTask task = asyncTaskService.getTask(taskId);
        assertCanViewTask(task, role);
        return Result.ok(task);
    }

    private String assertAuthenticated() {
        String role = SecurityUtil.getCurrentRole();
        if (role == null) {
            throw new BusinessException(ResultCode.UNAUTHORIZED);
        }
        return role;
    }

    /**
     * 长任务进度查询权限校验（fail-closed）：
     * - admin：放行；
     * - tender：仅允许查询本单位所属 tenderId 或本人发起的非管理员专属任务；
     * - manufacturer：严禁访问评标/串标/标书生成等敏感任务，仅允许本人发起的 OWNER_ONLY 非敏感任务；
     * - 其他角色或无归属存量任务：一律 403。
     */
    private void assertCanViewTask(AsyncTask task, String role) {
        if (Roles.ADMIN.equalsIgnoreCase(role)) {
            return;
        }

        Long currentUserId = SecurityUtil.getCurrentUserId();

        if (Roles.TENDER.equalsIgnoreCase(role)) {
            if (AsyncTaskService.SCOPE_ADMIN_ONLY.equalsIgnoreCase(task.getTaskScope())) {
                throw new BusinessException(ResultCode.FORBIDDEN, "无权访问该异步任务进度");
            }
            if (task.getTenderId() != null) {
                ragPermissionService.assertCanUpload(task.getTenderId());
                return;
            }
            if (task.getOwnerUserId() != null && task.getOwnerUserId().equals(currentUserId)) {
                return;
            }
            throw new BusinessException(ResultCode.FORBIDDEN, "无权查看其他单位或他人的异步任务进度");
        }

        log.warn("拒绝非授权角色查询长任务进度 role={} userId={} taskId={}", role, currentUserId, task.getTaskId());
        throw new BusinessException(ResultCode.FORBIDDEN, "无权查看异步任务进度");
    }
}
