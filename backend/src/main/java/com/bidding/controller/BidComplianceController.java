package com.bidding.controller;

import com.bidding.common.BusinessException;
import com.bidding.common.Result;
import com.bidding.common.ResultCode;
import com.bidding.common.Roles;
import com.bidding.dto.BidComplianceCheckRequest;
import com.bidding.dto.ComplianceItemDecisionRequest;
import com.bidding.entity.Bid;
import com.bidding.entity.BidComplianceReport;
import com.bidding.entity.BidComplianceReviewAudit;
import com.bidding.entity.TenderProject;
import com.bidding.mapper.BidMapper;
import com.bidding.mapper.TenderProjectMapper;
import com.bidding.security.SecurityUtil;
import com.bidding.service.AiGovernanceService;
import com.bidding.service.BidComplianceService;
import com.bidding.service.TenderUnitResolver;
import jakarta.validation.Valid;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.security.access.prepost.PreAuthorize;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PatchMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RestController;

import java.util.List;
import java.util.Map;

/**
 * Phase 3: 投标文件跨文档合规比对与偏离表生成控制器。
 *
 * <p>安全铁律：仅当前项目归属招标单位或系统管理员可触发和查看合规报告及横向汇总；
 * 投标厂家及非归属角色一律 403 拦截。
 */
@RestController
public class BidComplianceController {

    private final BidMapper bidMapper;
    private final TenderProjectMapper tenderProjectMapper;
    private final TenderUnitResolver tenderUnitResolver;
    private final BidComplianceService bidComplianceService;
    private final AiGovernanceService aiGovernanceService;

    public BidComplianceController(
            BidMapper bidMapper,
            TenderProjectMapper tenderProjectMapper,
            TenderUnitResolver tenderUnitResolver,
            BidComplianceService bidComplianceService) {
        this(bidMapper, tenderProjectMapper, tenderUnitResolver, bidComplianceService, null);
    }

    @Autowired
    public BidComplianceController(
            BidMapper bidMapper,
            TenderProjectMapper tenderProjectMapper,
            TenderUnitResolver tenderUnitResolver,
            BidComplianceService bidComplianceService,
            AiGovernanceService aiGovernanceService) {
        this.bidMapper = bidMapper;
        this.tenderProjectMapper = tenderProjectMapper;
        this.tenderUnitResolver = tenderUnitResolver;
        this.bidComplianceService = bidComplianceService;
        this.aiGovernanceService = aiGovernanceService;
    }

    /**
     * 1. 触发指定投标的跨文档合规比对与偏离表生成。
     */
    @PostMapping("/api/bids/{bidId}/compliance-check")
    public Result<BidComplianceReport> triggerComplianceCheck(
            @PathVariable Long bidId,
            @RequestBody(required = false) BidComplianceCheckRequest request) {
        assertAuthenticated();
        Bid bid = bidMapper.selectById(bidId);
        if (bid == null) {
            throw new BusinessException(ResultCode.NOT_FOUND, "投标记录不存在");
        }
        TenderProject project = tenderProjectMapper.selectById(bid.getTenderProjectId());
        if (project == null) {
            throw new BusinessException(ResultCode.NOT_FOUND, "招标项目不存在");
        }

        assertCanAccessBidCompliance(bid, project);
        if (aiGovernanceService != null) {
            aiGovernanceService.checkAndConsumeQuota(
                    currentUserIdOrNull(), project.getId(), "compliance_check");
        }

        Long tenderDocId = request != null ? request.getTenderDocId() : null;
        Long bidDocId = request != null ? request.getBidDocId() : null;
        String bidContent = request != null ? request.getBidContent() : null;
        BidComplianceReport report = bidComplianceService.runComplianceCheck(bidId, tenderDocId, bidDocId, bidContent);
        return Result.ok(report);
    }

    /**
     * 2. 查询指定投标的最新偏离表合规报告。
     */
    @GetMapping("/api/bids/{bidId}/compliance-report")
    public Result<BidComplianceReport> getComplianceReport(@PathVariable Long bidId) {
        assertAuthenticated();
        Bid bid = bidMapper.selectById(bidId);
        if (bid == null) {
            throw new BusinessException(ResultCode.NOT_FOUND, "投标记录不存在");
        }
        TenderProject project = tenderProjectMapper.selectById(bid.getTenderProjectId());
        if (project == null) {
            throw new BusinessException(ResultCode.NOT_FOUND, "招标项目不存在");
        }

        assertCanAccessBidCompliance(bid, project);

        BidComplianceReport report = bidComplianceService.getComplianceReport(bidId);
        return Result.ok(report);
    }

    /**
     * 3. 招标方/评委横向对比某项目下所有投标人的合规情况汇总。
     */
    @GetMapping("/api/tenders/{tenderId}/bids-compliance-summary")
    public Result<List<Map<String, Object>>> getTenderComplianceSummary(@PathVariable Long tenderId) {
        assertAuthenticated();
        TenderProject project = tenderProjectMapper.selectById(tenderId);
        if (project == null) {
            throw new BusinessException(ResultCode.NOT_FOUND, "招标项目不存在");
        }

        assertCanAccessTenderComplianceSummary(project);

        List<Map<String, Object>> summaryList = bidComplianceService.getTenderComplianceSummary(tenderId);
        return Result.ok(summaryList);
    }

    /**
     * 4. 对 NEEDS_REVIEW 合规条款执行人工裁决（带乐观锁防并发覆盖与审计日志）。
     */
    @PreAuthorize("hasAnyRole('TENDER','ADMIN')")
    @PatchMapping("/api/bids/{bidId}/compliance-items/decision")
    public Result<BidComplianceReport> decideComplianceItem(
            @PathVariable Long bidId,
            @Valid @RequestBody ComplianceItemDecisionRequest request) {
        assertAuthenticated();
        Bid bid = bidMapper.selectById(bidId);
        if (bid == null) {
            throw new BusinessException(ResultCode.NOT_FOUND, "投标记录不存在");
        }
        TenderProject project = tenderProjectMapper.selectById(bid.getTenderProjectId());
        if (project == null) {
            throw new BusinessException(ResultCode.NOT_FOUND, "招标项目不存在");
        }

        assertCanAccessBidCompliance(bid, project);
        Long reviewerUserId = SecurityUtil.getCurrentUserId();
        String reviewerUsername = SecurityUtil.getCurrentUsername();

        BidComplianceReport updated = bidComplianceService.decideComplianceItem(
                bidId, request, reviewerUserId, reviewerUsername);
        return Result.ok(updated);
    }

    /**
     * 5. 查询指定投标的人工复核裁决审计日志。
     */
    @PreAuthorize("hasAnyRole('TENDER','ADMIN')")
    @GetMapping("/api/bids/{bidId}/compliance-audits")
    public Result<List<BidComplianceReviewAudit>> listComplianceAudits(@PathVariable Long bidId) {
        assertAuthenticated();
        Bid bid = bidMapper.selectById(bidId);
        if (bid == null) {
            throw new BusinessException(ResultCode.NOT_FOUND, "投标记录不存在");
        }
        TenderProject project = tenderProjectMapper.selectById(bid.getTenderProjectId());
        if (project == null) {
            throw new BusinessException(ResultCode.NOT_FOUND, "招标项目不存在");
        }

        assertCanAccessBidCompliance(bid, project);
        return Result.ok(bidComplianceService.listComplianceAudits(bidId));
    }

    private static Long currentUserIdOrNull() {
        try {
            return SecurityUtil.getCurrentUserId();
        } catch (BusinessException ignored) {
            return null;
        }
    }

    private void assertAuthenticated() {
        String role = SecurityUtil.getCurrentRole();
        if (role == null) {
            throw new BusinessException(ResultCode.UNAUTHORIZED);
        }
    }

    /**
     * 校验当前登录用户是否有权限访问该投标的合规比对报告（仅限所属招标单位或管理员）。
     */
    private void assertCanAccessBidCompliance(Bid bid, TenderProject project) {
        String role = SecurityUtil.getCurrentRole();
        if (role == null) {
            throw new BusinessException(ResultCode.UNAUTHORIZED);
        }
        if (Roles.ADMIN.equalsIgnoreCase(role)) {
            return;
        }
        if (Roles.TENDER.equalsIgnoreCase(role)) {
            Long unitId = tenderUnitResolver.currentTenderUnitId();
            if (unitId == null || !unitId.equals(project.getTenderUnitId())) {
                throw new BusinessException(ResultCode.FORBIDDEN, "无权访问非本单位项目的合规报告");
            }
            return;
        }
        throw new BusinessException(ResultCode.FORBIDDEN, "角色权限不足");
    }

    /**
     * 校验当前登录用户是否有权查看横向对比矩阵（仅限所属招标单位与管理员，厂家严禁查看）。
     */
    private void assertCanAccessTenderComplianceSummary(TenderProject project) {
        String role = SecurityUtil.getCurrentRole();
        if (role == null) {
            throw new BusinessException(ResultCode.UNAUTHORIZED);
        }
        if (Roles.ADMIN.equalsIgnoreCase(role)) {
            return;
        }
        if (Roles.TENDER.equalsIgnoreCase(role)) {
            Long unitId = tenderUnitResolver.currentTenderUnitId();
            if (unitId == null || !unitId.equals(project.getTenderUnitId())) {
                throw new BusinessException(ResultCode.FORBIDDEN, "无权查看非本单位项目的合规汇总");
            }
            return;
        }
        // 厂家及其他角色严禁横向对比他人投标合规报告
        throw new BusinessException(ResultCode.FORBIDDEN, "只有项目招标方与评委有权查看横向合规比对");
    }
}
