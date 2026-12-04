package com.bidding.dto;

import com.fasterxml.jackson.annotation.JsonIgnoreProperties;
import com.fasterxml.jackson.databind.PropertyNamingStrategies;
import com.fasterxml.jackson.databind.annotation.JsonNaming;
import lombok.Data;

/**
 * 人工编辑招标文件草稿章节请求参数。
 */
@Data
@JsonIgnoreProperties(ignoreUnknown = true)
@JsonNaming(PropertyNamingStrategies.SnakeCaseStrategy.class)
public class TenderDocDraftUpdateRequest {

    /** 编辑后的结构化章节内容（JSON 对象或数组） */
    private Object sections;

    /** 保存后是否同步触发合规自查 */
    private Boolean runAudit;
}
