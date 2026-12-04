package com.bidding.entity;

import com.baomidou.mybatisplus.annotation.IdType;
import com.baomidou.mybatisplus.annotation.TableId;
import com.baomidou.mybatisplus.annotation.TableName;
import lombok.Data;

import java.time.LocalDateTime;

/**
 * 批量审查扇出/汇合主任务实体。
 */
@Data
@TableName("batch_review_jobs")
public class BatchReviewJob {

    @TableId(type = IdType.INPUT)
    private String jobId;

    private Long tenderId;

    private Long ownerUserId;

    /** PENDING / RUNNING / CONVERGING / COMPLETED / PARTIAL_FAILED / FAILED */
    private String status;

    private Integer totalItems;

    private Integer completedItems;

    private Integer failedItems;

    private String collusionTaskId;

    private String collusionStatus;

    private String errorMessage;

    private LocalDateTime createdAt;

    private LocalDateTime updatedAt;
}
