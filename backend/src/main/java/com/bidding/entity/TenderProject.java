package com.bidding.entity;

import com.baomidou.mybatisplus.annotation.FieldFill;
import com.baomidou.mybatisplus.annotation.IdType;
import com.baomidou.mybatisplus.annotation.TableField;
import com.baomidou.mybatisplus.annotation.TableId;
import com.baomidou.mybatisplus.annotation.TableLogic;
import com.baomidou.mybatisplus.annotation.TableName;
import lombok.Data;

import java.math.BigDecimal;
import java.time.LocalDate;
import java.time.LocalDateTime;

/**
 * 招标项目表。
 */
@Data
@TableName("tender_projects")
public class TenderProject {

    @TableId(type = IdType.AUTO)
    private Long id;

    private String projectNumber;
    private Long tenderUnitId;
    private String equipmentName;
    private String model;
    private String packagingRequirements;
    private Integer quantity;
    private LocalDate deadline;

    /** 金额用 BigDecimal，避免 double 的精度丢失 */
    private BigDecimal deposit;

    private String description;

    /** 最高投标限价/预算控制价（元），可选扩展字段 */
    private BigDecimal budgetLimit;

    /** 交货期要求，可选扩展字段 */
    private String deliveryPeriod;

    /** 质保期要求，可选扩展字段 */
    private String warrantyPeriod;

    /** 付款方式与节点约定，可选扩展字段 */
    private String paymentTerms;

    /** 招标方式：public / invited 等，可选扩展字段 */
    private String tenderMethod;

    /** open / closed / cancelled */
    private String status;

    /** 逻辑删除标记：1=已删除，0=正常 */
    @TableLogic
    private Integer deleted;

    @TableField(fill = FieldFill.INSERT)
    private LocalDateTime createdAt;

    @TableField(fill = FieldFill.INSERT_UPDATE)
    private LocalDateTime updatedAt;
}
