package com.bidding.entity;

import com.baomidou.mybatisplus.annotation.IdType;
import com.baomidou.mybatisplus.annotation.TableId;
import com.baomidou.mybatisplus.annotation.TableName;
import lombok.Data;

import java.time.LocalDateTime;

/**
 * 标段围标串标与雷同性智能排查报告实体。
 */
@Data
@TableName("tender_collusion_reports")
public class TenderCollusionReport {

    @TableId(type = IdType.AUTO)
    private Long id;

    /** 所属招标项目 ID */
    private Long tenderId;

    /** 总体风险等级（HIGH, MEDIUM, LOW, NORMAL） */
    private String overallRiskLevel;

    /** 元数据同源预警明细 JSON 字符串 */
    private String metadataAlerts;

    /** 正文雷同切片明细 JSON 字符串 */
    private String textSimilarityAlerts;

    /** 报价规律性分析明细 JSON 字符串 */
    private String quotationAlerts;

    /** 排查结论与审计建议 */
    private String summary;

    /** 创建时间 */
    private LocalDateTime createdAt;

    /** 更新时间 */
    private LocalDateTime updatedAt;
}
