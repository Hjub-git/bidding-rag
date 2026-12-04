package com.bidding.controller;

import com.bidding.common.Result;
import com.bidding.entity.TenderCollusionReport;
import com.bidding.service.CollusionService;
import com.bidding.service.RagPermissionService;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;

import java.util.Map;

/**
 * P0: 标段围标串标与雷同性智能排查控制器。
 *
 * <p>安全权限铁律：仅当前招标单位和系统管理员可触发排查或查看排查结果；
 * 投标厂家（manufacturer）一律拦截返回 403 Forbidden；未登录一律 401 Unauthorized。
 */
@Slf4j
@RestController
@RequiredArgsConstructor
public class CollusionController {

    private final RagPermissionService ragPermissionService;
    private final CollusionService collusionService;

    /**
     * 1. 触发标段围标串标智能穿透排查（支持同步或异步长任务模式）。
     */
    @PostMapping("/api/tenders/{tenderId}/collusion/analyze")
    public Result<Object> triggerCollusionAnalyze(
            @PathVariable Long tenderId,
            @RequestParam(value = "async", defaultValue = "false") boolean async,
            @RequestBody(required = false) Map<String, Object> requestBody) {
        ragPermissionService.assertCanUpload(tenderId);

        if (async) {
            String taskId = collusionService.startAsyncCollusion(tenderId, requestBody);
            return Result.ok(Map.of("task_id", taskId, "status", "RUNNING"));
        } else {
            TenderCollusionReport report = collusionService.analyzeAndSaveReport(tenderId, requestBody);
            return Result.ok(report);
        }
    }

    /**
     * 2. 查询指定标段的围标串标与雷同性排查报告。
     */
    @GetMapping("/api/tenders/{tenderId}/collusion/report")
    public Result<TenderCollusionReport> getCollusionReport(@PathVariable Long tenderId) {
        ragPermissionService.assertCanUpload(tenderId);
        TenderCollusionReport report = collusionService.getReportByTenderId(tenderId);
        return Result.ok(report);
    }
}
