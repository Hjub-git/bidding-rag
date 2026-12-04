package com.bidding.dto;

import com.fasterxml.jackson.annotation.JsonAlias;
import lombok.Data;

/**
 * Phase 3: 触发合规比对与偏离表生成入参 DTO。
 */
@Data
public class BidComplianceCheckRequest {
    /** 可选显式指定的招标文件 doc_id（不传则自动查找项目最新 ready 标书） */
    @JsonAlias("tenderDocId")
    private Long tenderDocId;

    /** 可选显式指定的投标文件 doc_id（不传则从投标记录中提取） */
    @JsonAlias("bidDocId")
    private Long bidDocId;

    /** 可选投标文本回退内容（当投标文件未向量化入库时作为文本比对依据） */
    @JsonAlias("bidContent")
    private String bidContent;
}
