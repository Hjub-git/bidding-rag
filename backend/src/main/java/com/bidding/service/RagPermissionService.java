package com.bidding.service;

import com.baomidou.mybatisplus.core.conditions.query.LambdaQueryWrapper;
import com.bidding.common.BusinessException;
import com.bidding.common.ResultCode;
import com.bidding.common.Roles;
import com.bidding.entity.TenderExpert;
import com.bidding.entity.TenderProject;
import com.bidding.mapper.TenderExpertMapper;
import com.bidding.mapper.TenderProjectMapper;
import com.bidding.security.SecurityUtil;
import lombok.extern.slf4j.Slf4j;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.stereotype.Service;

/**
 * RAG 权限判定的唯一入口，但「能不能问」与「能不能传」是两道独立的闸。
 *
 * <p>封闭清标平台权限矩阵：
 * <ul>
 *   <li>{@link #assertCanAsk(Long)}：admin 放行；tender 仅限本单位项目；expert 仅限被指派项目；manufacturer 与未知角色一律 403。</li>
 *   <li>{@link #assertCanUpload(Long)}：admin 放行；tender 仅限本单位项目；expert / manufacturer / 未知角色一律 403。</li>
 * </ul>
 */
@Slf4j
@Service
public class RagPermissionService {

    /** 上传被拒时的统一文案：不区分「别家项目 / 无权限角色」，避免侧信道泄漏归属关系。 */
    private static final String UPLOAD_FORBIDDEN_MSG = "没有权限上传该项目的招标文件";

    private final TenderProjectMapper tenderProjectMapper;
    private final TenderUnitResolver tenderUnitResolver;
    private final TenderExpertMapper tenderExpertMapper;

    @Autowired
    public RagPermissionService(TenderProjectMapper tenderProjectMapper,
                                TenderUnitResolver tenderUnitResolver,
                                TenderExpertMapper tenderExpertMapper) {
        this.tenderProjectMapper = tenderProjectMapper;
        this.tenderUnitResolver = tenderUnitResolver;
        this.tenderExpertMapper = tenderExpertMapper;
    }

    public RagPermissionService(TenderProjectMapper tenderProjectMapper,
                                TenderUnitResolver tenderUnitResolver) {
        this(tenderProjectMapper, tenderUnitResolver, null);
    }

    /**
     * 校验当前用户能否对该项目提问或读取该项目招标文档。
     *
     * @throws BusinessException 404 项目不存在 / 403 越权 / 401 未登录
     */
    public TenderProject assertCanAsk(Long tenderId) {
        TenderProject project = tenderProjectMapper.selectById(tenderId);
        if (project == null) {
            throw new BusinessException(ResultCode.NOT_FOUND, "招标项目不存在");
        }

        String role = SecurityUtil.getCurrentRole();
        if (role == null) {
            throw new BusinessException(ResultCode.UNAUTHORIZED);
        }

        if (Roles.ADMIN.equalsIgnoreCase(role)) {
            return project;
        }

        if (Roles.TENDER.equalsIgnoreCase(role)) {
            Long myUnitId = tenderUnitResolver.currentTenderUnitId();
            if (myUnitId == null || !myUnitId.equals(project.getTenderUnitId())) {
                throw new BusinessException(ResultCode.FORBIDDEN, "非本单位项目");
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
            log.warn("专家访问拒绝（未被指派该项目）userId={} tenderId={}", userId, tenderId);
            throw new BusinessException(ResultCode.FORBIDDEN, "未被指派该项目");
        }

        log.warn("角色拒绝访问 role={} userId={} tenderId={}", role, SecurityUtil.getCurrentUserId(), tenderId);
        throw new BusinessException(ResultCode.FORBIDDEN, "无权访问该项目");
    }

    /**
     * 校验当前用户能否向该项目上传招标文件或执行写/评审管理操作。
     *
     * @return 命中的项目
     * @throws BusinessException 404 项目不存在 / 403 无权上传 / 401 未登录
     */
    public TenderProject assertCanUpload(Long tenderId) {
        if (tenderId == null) {
            throw new BusinessException(ResultCode.BAD_REQUEST, "tender_id 不能为空");
        }
        TenderProject project = tenderProjectMapper.selectById(tenderId);
        if (project == null) {
            throw new BusinessException(ResultCode.NOT_FOUND, "招标项目不存在");
        }
        String role = SecurityUtil.getCurrentRole();
        String userId = String.valueOf(SecurityUtil.getCurrentUserId());
        return checkUpload(role, userId, project);
    }

    /**
     * 契约签名（设计约定）：由调用方显式传入身份，不读当前线程的 SecurityContext。
     */
    public TenderProject assertCanUpload(String userId, String role, String tenderId) {
        if (tenderId == null || tenderId.isBlank()) {
            throw new BusinessException(ResultCode.BAD_REQUEST, "tender_id 不能为空");
        }
        long parsed;
        try {
            parsed = Long.parseLong(tenderId.trim());
        } catch (NumberFormatException e) {
            throw new BusinessException(ResultCode.BAD_REQUEST, "tender_id 必须是数字");
        }
        TenderProject project = tenderProjectMapper.selectById(parsed);
        if (project == null) {
            throw new BusinessException(ResultCode.NOT_FOUND, "招标项目不存在");
        }
        return checkUpload(role, userId, project);
    }

    private TenderProject checkUpload(String role, String userId, TenderProject project) {
        if (role == null) {
            throw new BusinessException(ResultCode.UNAUTHORIZED);
        }

        if (Roles.ADMIN.equalsIgnoreCase(role)) {
            return project;
        }

        if (Roles.TENDER.equalsIgnoreCase(role)) {
            Long myUnitId = tenderUnitResolver.currentTenderUnitId();
            if (myUnitId == null || !myUnitId.equals(project.getTenderUnitId())) {
                log.warn("上传拒绝（非本单位项目）role={} userId={} tenderId={} myUnitId={} ownerUnitId={}",
                        role, userId, project.getId(), myUnitId, project.getTenderUnitId());
                throw new BusinessException(ResultCode.FORBIDDEN, UPLOAD_FORBIDDEN_MSG);
            }
            return project;
        }

        log.warn("上传拒绝（无权角色）role={} userId={} tenderId={}", role, userId, project.getId());
        throw new BusinessException(ResultCode.FORBIDDEN, UPLOAD_FORBIDDEN_MSG);
    }
}
