package com.bidding.entity;

import com.baomidou.mybatisplus.annotation.FieldFill;
import com.baomidou.mybatisplus.annotation.IdType;
import com.baomidou.mybatisplus.annotation.TableField;
import com.baomidou.mybatisplus.annotation.TableId;
import com.baomidou.mybatisplus.annotation.TableName;
import lombok.Data;

import java.time.LocalDateTime;

/**
 * 招标文件智能生成草稿与版本管理实体。
 */
@Data
@TableName("tender_doc_drafts")
public class TenderDocDraft {

    @TableId(type = IdType.AUTO)
    private Long id;

    private Long tenderId;
    private String templateId;
    private Integer version;

    /** 结构化章节内容 JSON 字符串 */
    private String sectionsJson;

    /** 合规自查报告 JSON 字符串 */
    private String auditJson;

    /** 是否通过合规自查（映射 TINYINT(1)） */
    private Boolean auditPassed;

    /** draft / audited / confirmed */
    private String status;

    private Integer promptTokens;
    private Integer completionTokens;
    private Long createdBy;

    @TableField(fill = FieldFill.INSERT)
    private LocalDateTime createdAt;

    @TableField(fill = FieldFill.INSERT_UPDATE)
    private LocalDateTime updatedAt;
}
