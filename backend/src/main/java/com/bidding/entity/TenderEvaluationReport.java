package com.bidding.entity;

import com.baomidou.mybatisplus.annotation.IdType;
import com.baomidou.mybatisplus.annotation.TableField;
import com.baomidou.mybatisplus.annotation.TableId;
import com.baomidou.mybatisplus.annotation.TableName;
import com.fasterxml.jackson.annotation.JsonInclude;
import lombok.Data;

import java.math.BigDecimal;
import java.time.LocalDateTime;

/**
 * Phase 4: 评标委员会综合评审报告实体。
 */
@Data
@TableName("tender_evaluation_reports")
public class TenderEvaluationReport {

    @TableId(type = IdType.AUTO)
    private Long id;

    /** 所属招标项目 ID */
    private Long tenderId;

    /** 评审报告标题 */
    private String reportTitle;

    /** 各投标方得分明细与排名 JSON 字符串 */
    private String scoringSummary;

    /** 推荐中标候选人名单 JSON 字符串 */
    private String rankingList;

    /** 废标单位及原因汇总 JSON 字符串 */
    private String disqualificationSummary;

    /** 评分来源：AI_DRAFT / EXPERT_CONSENSUS */
    private String scoreSource;

    /** 评标基准价 */
    private BigDecimal basePrice;

    /** 待人工复核存疑条款警示列表（上游 Python Agent 透传或从合规报告派生，非持久化列） */
    @TableField(exist = false)
    @JsonInclude(JsonInclude.Include.NON_NULL)
    private Object manualReviewWarnings;

    /** 创建时间 */
    private LocalDateTime createdAt;

    /** 更新时间 */
    private LocalDateTime updatedAt;
}
