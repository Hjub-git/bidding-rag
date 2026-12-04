package com.bidding.entity;

import com.baomidou.mybatisplus.annotation.FieldFill;
import com.baomidou.mybatisplus.annotation.IdType;
import com.baomidou.mybatisplus.annotation.TableField;
import com.baomidou.mybatisplus.annotation.TableId;
import com.baomidou.mybatisplus.annotation.TableName;
import com.fasterxml.jackson.annotation.JsonInclude;
import lombok.Data;

import java.time.LocalDateTime;

/**
 * Phase 3: 投标文件跨文档合规比对与偏离表生成报告实体。
 */
@Data
@TableName("bid_compliance_reports")
public class BidComplianceReport {

    @TableId(type = IdType.AUTO)
    private Long id;

    /** 所属招标项目 ID */
    private Long tenderId;

    /** 所属投标记录 ID */
    private Long bidId;

    /** PASS, FAIL, RISK, NEEDS_REVIEW */
    private String overallStatus;

    /** 合规比对总结评价 */
    private String summary;

    /** 废标项检查明细 JSON 字符串 */
    private String disqualificationItems;

    /** 技术偏离表明细 JSON 字符串 */
    private String technicalDeviationTable;

    /** 商务偏离表明细 JSON 字符串 */
    private String businessDeviationTable;

    /** 合规通过项计数 */
    private Integer passCount;

    /** 不合规/负偏离项计数 */
    private Integer failCount;

    /** 风险/待核查项计数 */
    private Integer riskCount;

    /** 待人工复核条款计数（持久化列） */
    @JsonInclude(JsonInclude.Include.NON_NULL)
    private Integer reviewCount;

    /** Agent 执行统计摘要 JSON 字符串（持久化列） */
    private String agentStatsJson;

    /** 乐观锁版本号 */
    private Integer version;

    /** 待人工复核条款明细（上游 Python Agent 透传字段，非持久化列） */
    @TableField(exist = false)
    @JsonInclude(JsonInclude.Include.NON_NULL)
    private Object reviewRequiredItems;

    /** Agent 执行统计摘要（上游 Python Agent 透传或从 agentStatsJson 还原，非持久化列） */
    @TableField(exist = false)
    @JsonInclude(JsonInclude.Include.NON_NULL)
    private Object agentStats;

    @TableField(fill = FieldFill.INSERT)
    private LocalDateTime createdAt;

    @TableField(fill = FieldFill.INSERT_UPDATE)
    private LocalDateTime updatedAt;
}
