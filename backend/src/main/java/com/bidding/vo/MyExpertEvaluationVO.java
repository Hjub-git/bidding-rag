package com.bidding.vo;

import lombok.Data;

import java.math.BigDecimal;
import java.time.LocalDateTime;
import java.util.List;

/**
 * 当前专家查看本人的打分草稿或已提交记录 VO。
 * 专家打分独立隔离：严格只展示本人针对各投标单位的评分与签名。
 */
@Data
public class MyExpertEvaluationVO {

    private Long tenderId;
    private String projectNumber;
    private String equipmentName;
    private Long expertId;
    private String expertName;
    private boolean allSubmitted;
    private Integer disqualifiedCount;
    private List<Item> items;

    @Data
    public static class Item {
        private Long bidId;
        private String bidderName;
        private BigDecimal bidPrice;
        private BigDecimal technicalScore;
        private BigDecimal businessScore;
        private BigDecimal totalScore;
        private Object scoreModifications;
        private String status; // NOT_STARTED, DRAFT, SUBMITTED
        private String signature;
        private LocalDateTime updatedAt;
    }
}
