package com.bidding.dto;

import jakarta.validation.constraints.DecimalMin;
import jakarta.validation.constraints.NotNull;
import lombok.Data;

import java.math.BigDecimal;
import java.time.LocalDate;

/**
 * 提交投标入参。
 * 厂家提交时自动绑定当前登录厂家；招标方/管理员在清标工作台录入时可通过 manufacturerId 或 companyName 指定投标单位。
 */
@Data
public class BidRequest {

    @NotNull(message = "招标项目不能为空")
    private Long tenderProjectId;

    /** 工作台代录投标时指定的厂家 ID（可选，tender/admin 使用） */
    private Long manufacturerId;

    /** 工作台代录投标时指定的厂家名称（可选，未传 manufacturerId 时按名称匹配或自动建档） */
    private String companyName;

    /** 统一社会信用代码（可选，自动建档时写入） */
    private String unifiedSocialCreditCode;

    /** 投标日期，缺省为当天 */
    private LocalDate bidDate;

    /** 生产日期（可选） */
    private LocalDate productionDate;

    /** 质保期，工作台快速录入缺省为 24个月 */
    private String warrantyPeriod;

    /** 交货期（可选） */
    private String deliveryPeriod;

    @NotNull(message = "投标总金额不能为空")
    @DecimalMin(value = "0", message = "总金额不能为负")
    private BigDecimal totalAmount;

    /** 保证金缴纳日期，工作台快速录入缺省为当天 */
    private LocalDate depositPaymentDate;

    private String bidDocument;
}
