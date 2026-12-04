package com.bidding.entity;

import com.baomidou.mybatisplus.annotation.IdType;
import com.baomidou.mybatisplus.annotation.TableId;
import com.baomidou.mybatisplus.annotation.TableName;
import lombok.Data;

import java.time.LocalDateTime;

/**
 * 标书结构化智能体检缓存实体（废标红线 / 评分表 / 资格要求 / 核心指标）。
 */
@Data
@TableName("tender_analysis")
public class TenderAnalysis {

    @TableId(type = IdType.AUTO)
    private Long id;

    private Long tenderId;
    private String reportJson;
    private Integer redlineCount;
    private Integer promptTokens;
    private Integer completionTokens;
    private LocalDateTime createdAt;
    private LocalDateTime updatedAt;
}
