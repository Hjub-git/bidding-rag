package com.bidding.dto;

import com.fasterxml.jackson.annotation.JsonAlias;
import com.fasterxml.jackson.annotation.JsonProperty;
import lombok.Data;

import java.math.BigDecimal;
import java.util.List;
import java.util.Map;

/**
 * 专家打分提交/草稿入参 DTO（支持批量提交与单条提交）。
 */
@Data
public class ExpertBatchScoreDTO {

    /** 专家姓名（选填，未填时自动取当前登录专家用户名） */
    @JsonProperty("expert_name")
    @JsonAlias({"expertName", "expert_name"})
    private String expertName;

    /** 打分状态：DRAFT, SUBMITTED（默认 SUBMITTED） */
    private String status;

    /** 电子签名标识 */
    private String signature;

    /** 批量打分列表 */
    private List<ExpertScoreItemDTO> scores;

    // ── 单项提交兼容字段 ──
    @JsonProperty("bid_id")
    @JsonAlias({"bidId", "bid_id"})
    private Long bidId;

    @JsonProperty("technical_score")
    @JsonAlias({"technicalScore", "technical_score"})
    private BigDecimal technicalScore;

    @JsonProperty("business_score")
    @JsonAlias({"businessScore", "business_score"})
    private BigDecimal businessScore;

    @JsonProperty("total_score")
    @JsonAlias({"totalScore", "total_score"})
    private BigDecimal totalScore;

    @JsonProperty("score_modifications")
    @JsonAlias({"scoreModifications", "score_modifications"})
    private List<Map<String, Object>> scoreModifications;
}
