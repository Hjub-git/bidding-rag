package com.bidding.vo;

import com.fasterxml.jackson.annotation.JsonProperty;
import lombok.Data;

import java.math.BigDecimal;
import java.util.List;
import java.util.Map;

/**
 * 评委会多专家打分汇总矩阵 VO。
 *
 * 《中华人民共和国招标投标法》第40条规范：
 * 5人以上单数专家独立打分，当专家数 >= 5 时剔除一个最高分和一个最低分后计算算术平均。
 */
@Data
public class ExpertScoreMatrixSummaryVO {

    /** 所属标段 ID */
    private Long tenderId;

    /** 项目编号 */
    private String projectNumber;

    /** 设备名称 */
    private String equipmentName;

    /** 参评专家总人数 */
    private int totalExpertsCount;

    /** 已正式提交的专家人数 */
    private int submittedExpertsCount;

    /** 已剔除的初审废标单位数量 */
    private Integer disqualifiedCount;

    /** 是否已执行极值剔除（去掉一个最高分、一个最低分） */
    @JsonProperty("is_trimmed")
    private Boolean isTrimmed;

    /** 汇总法规规则说明 */
    private String ruleNotice;

    /** 参评专家表头信息列表（按提交顺序排序） */
    private List<ExpertHeader> experts;

    /** 各投标单位汇总得分与排名列表 */
    private List<Row> rows;

    @Data
    public static class ExpertHeader {
        private Long expertId;
        private String expertName;
        private String status;
    }

    @Data
    public static class Row {
        /** 最终综合名次 */
        private int rank;

        /** 投标 ID */
        private Long bidId;

        /** 投标单位名称 */
        private String bidderName;

        /** 投标报价 */
        private BigDecimal bidPrice;

        /** 技术平均分（极值剔除后） */
        private BigDecimal avgTechnicalScore;

        /** 商务平均分（极值剔除后） */
        private BigDecimal avgBusinessScore;

        /** 最终综合得分 */
        private BigDecimal finalScore;

        /** 各专家给出的分项打分映射表（key: expertId 字符串） */
        private Map<String, Cell> expertScores;
    }

    @Data
    public static class Cell {
        private Long expertId;
        private String expertName;
        private BigDecimal technicalScore;
        private BigDecimal businessScore;
        private BigDecimal totalScore;
        private String status;
        /** 是否为剔除的最高分 */
        @JsonProperty("is_highest")
        private Boolean isHighest = false;
        /** 是否为剔除的最低分 */
        @JsonProperty("is_lowest")
        private Boolean isLowest = false;
        /** 专家签名 */
        private String signature;
    }
}
