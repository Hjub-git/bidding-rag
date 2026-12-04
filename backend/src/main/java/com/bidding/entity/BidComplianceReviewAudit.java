package com.bidding.entity;

import com.baomidou.mybatisplus.annotation.IdType;
import com.baomidou.mybatisplus.annotation.TableId;
import com.baomidou.mybatisplus.annotation.TableName;
import lombok.Data;

import java.time.LocalDateTime;

/**
 * 合规复核人工裁决审计日志实体。
 */
@Data
@TableName("bid_compliance_review_audits")
public class BidComplianceReviewAudit {

    @TableId(type = IdType.AUTO)
    private Long id;

    private Long reportId;

    private Long bidId;

    private Long tenderId;

    private String tableType;

    private Integer clauseIndex;

    private String clauseName;

    private String previousStatus;

    private String newStatus;

    private String decisionReason;

    private Long reviewerUserId;

    private String reviewerUsername;

    private LocalDateTime decidedAt;
}
