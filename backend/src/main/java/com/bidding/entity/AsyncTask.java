package com.bidding.entity;

import com.baomidou.mybatisplus.annotation.IdType;
import com.baomidou.mybatisplus.annotation.TableField;
import com.baomidou.mybatisplus.annotation.TableId;
import com.baomidou.mybatisplus.annotation.TableName;
import com.fasterxml.jackson.annotation.JsonIgnore;
import lombok.Data;

import java.time.LocalDateTime;

/**
 * Phase 4: 统一异步长任务实体。
 */
@Data
@TableName("async_tasks")
public class AsyncTask {

    @TableId(type = IdType.INPUT)
    private String taskId;

    /** 任务类型（EVALUATION_REPORT, COLLUSION_DETECTION, TENDER_DOCGEN, COMPLIANCE_CHECK 等） */
    private String taskType;

    /** 发起人用户 ID（用于 IDOR 权限归属校验） */
    private Long ownerUserId;

    /** 关联招标项目 ID（用于按招标单位归属校验） */
    private Long tenderId;

    /** 任务权限域（TENDER_ONLY / OWNER_ONLY / ADMIN_ONLY） */
    private String taskScope;

    /** 状态：PENDING, RUNNING, COMPLETED, FAILED */
    private String status;

    /** 执行进度百分比（0-100） */
    private Integer progress;

    /** 当前进度描述消息 */
    private String message;

    /** 任务结果 JSON 字符串 */
    private String resultJson;

    /** 失败异常描述或堆栈 */
    private String errorMessage;

    /** 心跳租约过期时间 */
    private LocalDateTime leaseUntil;

    /** 执行尝试次数 */
    private Integer attemptCount;

    /** 业务幂等键 */
    private String idempotencyKey;

    /** 本次请求是否复用了活跃任务（仅内存态标识，不落库不序列化） */
    @TableField(exist = false)
    @JsonIgnore
    private boolean reused;

    /** 创建时间 */
    private LocalDateTime createdAt;

    /** 更新时间 */
    private LocalDateTime updatedAt;
}
