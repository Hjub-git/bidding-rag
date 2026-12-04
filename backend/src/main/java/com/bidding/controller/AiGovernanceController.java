package com.bidding.controller;

import com.bidding.common.BusinessException;
import com.bidding.common.Result;
import com.bidding.common.ResultCode;
import com.bidding.common.Roles;
import com.bidding.security.SecurityUtil;
import com.bidding.service.AiGovernanceService;
import lombok.RequiredArgsConstructor;
import org.springframework.security.access.prepost.PreAuthorize;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;

import java.util.Map;

/**
 * AI 治理状态聚合控制器（限流器、熔断器与 QA 缓存）。
 */
@RestController
@RequiredArgsConstructor
public class AiGovernanceController {

    private final AiGovernanceService aiGovernanceService;

    @GetMapping("/api/governance/status")
    @PreAuthorize("hasRole('ADMIN')")
    public Result<Map<String, Object>> getGovernanceStatus(
            @RequestParam(value = "tender_id", required = false) Long tenderId) {
        assertAdmin();
        Long userId = SecurityUtil.getCurrentUserId();
        return Result.ok(aiGovernanceService.getGovernanceStatus(userId, tenderId));
    }

    private static void assertAdmin() {
        String role = SecurityUtil.getCurrentRole();
        if (role == null) {
            throw new BusinessException(ResultCode.UNAUTHORIZED);
        }
        if (!Roles.ADMIN.equalsIgnoreCase(role)) {
            throw new BusinessException(ResultCode.FORBIDDEN, "仅系统管理员可查看系统治理监控状态");
        }
    }
}
