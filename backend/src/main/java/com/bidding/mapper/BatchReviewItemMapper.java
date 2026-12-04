package com.bidding.mapper;

import com.baomidou.mybatisplus.core.mapper.BaseMapper;
import com.bidding.entity.BatchReviewItem;
import org.apache.ibatis.annotations.Mapper;
import org.apache.ibatis.annotations.Param;
import org.apache.ibatis.annotations.Select;
import org.apache.ibatis.annotations.Update;

import java.time.LocalDateTime;
import java.util.List;

/**
 * 批量审查子任务明细 Mapper：提供原子抢占、心跳续约、终态流转、死信重置与超时扫描 SQL。
 */
@Mapper
public interface BatchReviewItemMapper extends BaseMapper<BatchReviewItem> {

    @Update("UPDATE batch_review_items " +
            "SET status = 'RUNNING', " +
            "    attempt_count = attempt_count + 1, " +
            "    last_heartbeat_at = #{now}, " +
            "    updated_at = #{now} " +
            "WHERE id = #{id} AND status IN ('PENDING', 'FAILED')")
    int claimItemConditionally(@Param("id") Long id,
                               @Param("now") LocalDateTime now);

    @Update("UPDATE batch_review_items " +
            "SET status = 'RUNNING', " +
            "    attempt_count = attempt_count + 1, " +
            "    last_heartbeat_at = #{now}, " +
            "    updated_at = #{now} " +
            "WHERE id = #{id} AND status = 'RUNNING' AND attempt_count < max_attempts")
    int reclaimRunningItemConditionally(@Param("id") Long id,
                                        @Param("now") LocalDateTime now);

    @Update("UPDATE batch_review_items " +
            "SET status = 'COMPLETED', " +
            "    error_message = NULL, " +
            "    last_heartbeat_at = #{now}, " +
            "    updated_at = #{now} " +
            "WHERE id = #{id} AND status = 'RUNNING'")
    int completeItemConditionally(@Param("id") Long id,
                                  @Param("now") LocalDateTime now);

    @Update("UPDATE batch_review_items " +
            "SET status = #{status}, " +
            "    error_message = #{errorMsg}, " +
            "    last_heartbeat_at = #{now}, " +
            "    updated_at = #{now} " +
            "WHERE id = #{id} AND status = 'RUNNING'")
    int failOrDeadLetterItemConditionally(@Param("id") Long id,
                                          @Param("status") String status,
                                          @Param("errorMsg") String errorMsg,
                                          @Param("now") LocalDateTime now);

    @Update("UPDATE batch_review_items " +
            "SET status = 'PENDING', " +
            "    attempt_count = 0, " +
            "    error_message = NULL, " +
            "    last_heartbeat_at = NULL, " +
            "    updated_at = #{now} " +
            "WHERE id = #{id} AND job_id = #{jobId} AND status IN ('DEAD_LETTER', 'FAILED')")
    int resetDeadLetterForRetry(@Param("id") Long id,
                                @Param("jobId") String jobId,
                                @Param("now") LocalDateTime now);

    @Select("SELECT id, job_id, tender_id, bid_id, bidder_name, status, attempt_count, max_attempts, " +
            "stream_message_id, error_message, last_heartbeat_at, created_at, updated_at " +
            "FROM batch_review_items " +
            "WHERE status = 'RUNNING' AND last_heartbeat_at < #{cutoff}")
    List<BatchReviewItem> findStaleRunningItems(@Param("cutoff") LocalDateTime cutoff);

    @Select("SELECT id, job_id, tender_id, bid_id, bidder_name, status, attempt_count, max_attempts, " +
            "stream_message_id, error_message, last_heartbeat_at, created_at, updated_at " +
            "FROM batch_review_items " +
            "WHERE job_id = #{jobId} " +
            "ORDER BY id ASC")
    List<BatchReviewItem> findByJobId(@Param("jobId") String jobId);

    @Update("UPDATE batch_review_items " +
            "SET stream_message_id = #{streamMessageId}, " +
            "    updated_at = #{now} " +
            "WHERE id = #{id}")
    int updateStreamMessageId(@Param("id") Long id,
                              @Param("streamMessageId") String streamMessageId,
                              @Param("now") LocalDateTime now);

    @Select("SELECT COUNT(*) FROM batch_review_items WHERE status = 'DEAD_LETTER'")
    long countDeadLetterItems();
}
