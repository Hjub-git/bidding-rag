package com.bidding.mapper;

import com.baomidou.mybatisplus.core.mapper.BaseMapper;
import com.bidding.entity.BatchReviewJob;
import org.apache.ibatis.annotations.Mapper;
import org.apache.ibatis.annotations.Param;
import org.apache.ibatis.annotations.Select;
import org.apache.ibatis.annotations.Update;

import java.time.LocalDateTime;

/**
 * 批量审查主任务 Mapper。
 */
@Mapper
public interface BatchReviewJobMapper extends BaseMapper<BatchReviewJob> {

    @Update("UPDATE batch_review_jobs " +
            "SET completed_items = #{completedItems}, " +
            "    failed_items = #{failedItems}, " +
            "    updated_at = #{now} " +
            "WHERE job_id = #{jobId}")
    int refreshCounts(@Param("jobId") String jobId,
                      @Param("completedItems") int completedItems,
                      @Param("failedItems") int failedItems,
                      @Param("now") LocalDateTime now);

    @Update("UPDATE batch_review_jobs " +
            "SET status = 'CONVERGING', " +
            "    updated_at = #{now} " +
            "WHERE job_id = #{jobId} AND status IN ('PENDING', 'RUNNING')")
    int markConvergingConditionally(@Param("jobId") String jobId,
                                    @Param("now") LocalDateTime now);

    @Update("UPDATE batch_review_jobs " +
            "SET status = 'RUNNING', " +
            "    updated_at = #{now} " +
            "WHERE job_id = #{jobId} AND status = 'PENDING'")
    int markRunningConditionally(@Param("jobId") String jobId,
                                 @Param("now") LocalDateTime now);

    @Update("UPDATE batch_review_jobs " +
            "SET status = 'RUNNING', " +
            "    error_message = NULL, " +
            "    updated_at = #{now} " +
            "WHERE job_id = #{jobId} AND status IN ('PARTIAL_FAILED', 'FAILED', 'COMPLETED', 'CONVERGING')")
    int reopenJobForRetry(@Param("jobId") String jobId,
                          @Param("now") LocalDateTime now);

    @Update("UPDATE batch_review_jobs " +
            "SET status = #{status}, " +
            "    collusion_task_id = COALESCE(#{collusionTaskId}, collusion_task_id), " +
            "    collusion_status = #{collusionStatus}, " +
            "    error_message = #{errorMessage}, " +
            "    updated_at = #{now} " +
            "WHERE job_id = #{jobId}")
    int completeJob(@Param("jobId") String jobId,
                    @Param("status") String status,
                    @Param("collusionTaskId") String collusionTaskId,
                    @Param("collusionStatus") String collusionStatus,
                    @Param("errorMessage") String errorMessage,
                    @Param("now") LocalDateTime now);

    @Select("SELECT job_id, tender_id, owner_user_id, status, total_items, completed_items, failed_items, " +
            "collusion_task_id, collusion_status, error_message, created_at, updated_at " +
            "FROM batch_review_jobs " +
            "WHERE tender_id = #{tenderId} " +
            "ORDER BY created_at DESC LIMIT 1")
    BatchReviewJob findLatestByTenderId(@Param("tenderId") Long tenderId);
}
