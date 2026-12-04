package com.bidding.dto;

import com.fasterxml.jackson.annotation.JsonAlias;
import jakarta.validation.constraints.Min;
import jakarta.validation.constraints.NotBlank;
import jakarta.validation.constraints.NotNull;
import jakarta.validation.constraints.Pattern;
import jakarta.validation.constraints.Size;
import lombok.Data;

/**
 * 合规审查 NEEDS_REVIEW 条款人工裁决请求 DTO。
 */
@Data
public class ComplianceItemDecisionRequest {

    @NotBlank(message = "table_type 不能为空")
    @Pattern(regexp = "technical|business", message = "table_type 仅支持 technical 或 business")
    @JsonAlias("tableType")
    private String tableType;

    @NotNull(message = "item_index 不能为空")
    @Min(value = 0, message = "item_index 不能小于 0")
    @JsonAlias("itemIndex")
    private Integer itemIndex;

    @NotBlank(message = "decision 不能为空")
    @Pattern(regexp = "COMPLIANT|NEGATIVE_DEVIATION", message = "decision 仅支持 COMPLIANT 或 NEGATIVE_DEVIATION")
    private String decision;

    @NotBlank(message = "裁决理由 reason 不能为空")
    @Size(max = 500, message = "裁决理由不能超过 500 字符")
    private String reason;

    @JsonAlias("expectedVersion")
    private Integer expectedVersion;
}
