package com.bidding.entity;

import com.baomidou.mybatisplus.annotation.IdType;
import com.baomidou.mybatisplus.annotation.TableId;
import com.baomidou.mybatisplus.annotation.TableName;
import lombok.Data;

import java.math.BigDecimal;
import java.time.LocalDateTime;

/**
 * 问答审计表（含 Token 用量与 Top1 精排分）。
 */
@Data
@TableName("rag_qa_log")
public class RagQaLog {

    @TableId(type = IdType.AUTO)
    private Long id;

    private String traceId;
    private Long tenderId;
    private Long userId;
    private String queryText;
    private Integer hitCount;
    private String sources;
    private Integer answerLen;
    private Integer latencyMs;
    private Integer refused;
    private Integer aborted;
    private String status;
    private Integer promptTokens;
    private Integer completionTokens;
    private BigDecimal topRerankScore;
    private LocalDateTime createdAt;
}
