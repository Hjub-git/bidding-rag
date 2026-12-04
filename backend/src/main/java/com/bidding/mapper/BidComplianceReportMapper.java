package com.bidding.mapper;

import com.baomidou.mybatisplus.core.mapper.BaseMapper;
import com.bidding.entity.BidComplianceReport;
import org.apache.ibatis.annotations.Mapper;
import org.apache.ibatis.annotations.Param;
import org.apache.ibatis.annotations.Update;

/**
 * Phase 3: 投标文件合规比对与偏离表报告 Mapper。
 */
@Mapper
public interface BidComplianceReportMapper extends BaseMapper<BidComplianceReport> {

    /**
     * 基于乐观锁版本号原子更新合规比对报告（人工复核裁决防并发覆盖）。
     */
    @Update("UPDATE bid_compliance_reports " +
            "SET overall_status = #{report.overallStatus}, " +
            "    summary = #{report.summary}, " +
            "    disqualification_items = #{report.disqualificationItems}, " +
            "    technical_deviation_table = #{report.technicalDeviationTable}, " +
            "    business_deviation_table = #{report.businessDeviationTable}, " +
            "    pass_count = #{report.passCount}, " +
            "    fail_count = #{report.failCount}, " +
            "    risk_count = #{report.riskCount}, " +
            "    review_count = #{report.reviewCount}, " +
            "    agent_stats_json = #{report.agentStatsJson}, " +
            "    version = version + 1 " +
            "WHERE id = #{report.id} AND version = #{expectedVersion}")
    int updateWithOptimisticLock(@Param("report") BidComplianceReport report,
                                 @Param("expectedVersion") int expectedVersion);
}
