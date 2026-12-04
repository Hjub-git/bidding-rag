package com.bidding.dto;

import com.fasterxml.jackson.annotation.JsonAlias;
import com.fasterxml.jackson.annotation.JsonProperty;
import lombok.Data;

import java.math.BigDecimal;
import java.util.List;
import java.util.Map;

/**
 * 单家投标单位专家打分项 DTO。
 */
@Data
public class ExpertScoreItemDTO {

    /** 投标记录 ID */
    @JsonProperty("bid_id")
    @JsonAlias({"bidId", "bid_id"})
    private Long bidId;

    /** 技术部分得分 */
    @JsonProperty("technical_score")
    @JsonAlias({"technicalScore", "technical_score"})
    private BigDecimal technicalScore;

    /** 商务部分得分 */
    @JsonProperty("business_score")
    @JsonAlias({"businessScore", "business_score"})
    private BigDecimal businessScore;

    /** 综合总分（可不传，后端自动按技术+商务或加权计算） */
    @JsonProperty("total_score")
    @JsonAlias({"totalScore", "total_score"})
    private BigDecimal totalScore;

    /** 专家修改AI建议分的明细 [{criterion, ai_score, expert_score, reason}] */
    @JsonProperty("score_modifications")
    @JsonAlias({"scoreModifications", "score_modifications"})
    private List<Map<String, Object>> scoreModifications;

    /** 打分状态：DRAFT, SUBMITTED */
    private String status;

    /** 电子签名 */
    private String signature;
}
