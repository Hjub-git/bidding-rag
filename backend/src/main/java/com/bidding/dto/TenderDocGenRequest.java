package com.bidding.dto;

import com.fasterxml.jackson.annotation.JsonIgnoreProperties;
import com.fasterxml.jackson.databind.PropertyNamingStrategies;
import com.fasterxml.jackson.databind.annotation.JsonNaming;
import lombok.Data;

import java.math.BigDecimal;
import java.util.List;
import java.util.Map;

/**
 * 招标文件智能生成请求参数（所有字段均可选，缺省时复用项目主表数据）。
 */
@Data
@JsonIgnoreProperties(ignoreUnknown = true)
@JsonNaming(PropertyNamingStrategies.SnakeCaseStrategy.class)
public class TenderDocGenRequest {

    /** 模板 ID，缺省使用 public_tender（对齐 Python 白名单） */
    private String templateId;

    /** 最高投标限价/预算控制价（元），传入时回写 tender_projects */
    private BigDecimal budgetLimit;

    /** 交货期要求，传入时回写 tender_projects */
    private String deliveryPeriod;

    /** 质保期要求，传入时回写 tender_projects */
    private String warrantyPeriod;

    /** 付款方式，传入时回写 tender_projects */
    private String paymentTerms;

    /** 招标方式（如 public / invited），传入时回写 tender_projects */
    private String tenderMethod;

    /** 评分权重覆盖项（如 {"price": 30, "technical": 50, "commercial": 20}） */
    private Map<String, Object> scoringWeights;

    /** 投标人资质要求列表 */
    private List<String> qualifications;

    /** 额外补充说明（可选透传） */
    private String extraRequirements;

    /** 生成后是否执行合规自查（默认 true） */
    private Boolean runAudit;

    /** 合规自查是否执行 AI 软规则（默认 true） */
    private Boolean runSoftRules;
}
