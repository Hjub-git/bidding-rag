package com.bidding.entity;

import com.baomidou.mybatisplus.annotation.IdType;
import com.baomidou.mybatisplus.annotation.TableId;
import com.baomidou.mybatisplus.annotation.TableName;
import lombok.Data;

import java.time.LocalDateTime;

/**
 * 批量审查子任务明细实体（单条投标记录的合规比对任务）。
 */
@Data
@TableName("batch_review_items")
public class BatchReviewItem {

    @TableId(type = IdType.AUTO)
    private Long id;

    private String jobId;

    private Long tenderId;

    private Long bidId;

    private String bidderName;

    /** PENDING / RUNNING / COMPLETED / FAILED / DEAD_LETTER */
    private String status;

    private Integer attemptCount;

    private Integer maxAttempts;

    private String streamMessageId;

    private String errorMessage;

    private LocalDateTime lastHeartbeatAt;

    private LocalDateTime createdAt;

    private LocalDateTime updatedAt;
}
