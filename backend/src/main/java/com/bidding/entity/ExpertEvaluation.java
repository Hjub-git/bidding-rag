package com.bidding.entity;

import com.baomidou.mybatisplus.annotation.IdType;
import com.baomidou.mybatisplus.annotation.TableId;
import com.baomidou.mybatisplus.annotation.TableName;
import lombok.Data;

import java.math.BigDecimal;
import java.time.LocalDateTime;

/**
 * P1: 评标专家独立打分明细与签名实体。
 *
 * 《中华人民共和国招标投标法》规定评标委员会每位评委必须独立打分。
 * status: DRAFT（草稿，仅评委自己可见可改）, SUBMITTED（已正式提交签名，锁定）
 */
@Data
@TableName("expert_evaluations")
public class ExpertEvaluation {

    @TableId(type = IdType.AUTO)
    private Long id;

    /** 所属招标项目 ID */
    private Long tenderId;

    /** 专家用户 ID (users.id) */
    private Long expertId;

    /** 专家真实姓名或专家代号 */
    private String expertName;

    /** 投标记录 ID (bids.id) */
    private Long bidId;

    /** 技术评分 */
    private BigDecimal technicalScore;

    /** 商务评分 */
    private BigDecimal businessScore;

    /** 综合总分 */
    private BigDecimal totalScore;

    /** 专家修改AI建议分的明细 JSON 字符串 [{criterion, ai_score, expert_score, reason}] */
    private String scoreModifications;

    /** 打分状态：DRAFT-草稿, SUBMITTED-已提交 */
    private String status;

    /** 签字状态或签名标识（如专家电子签名/Token/印鉴） */
    private String signature;

    /** 创建时间 */
    private LocalDateTime createdAt;

    /** 更新时间 */
    private LocalDateTime updatedAt;
}
