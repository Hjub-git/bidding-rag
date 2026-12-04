package com.bidding.mapper;

import com.baomidou.mybatisplus.core.mapper.BaseMapper;
import com.bidding.entity.AsyncTask;
import org.apache.ibatis.annotations.Mapper;
import org.apache.ibatis.annotations.Param;
import org.apache.ibatis.annotations.Select;
import org.apache.ibatis.annotations.Update;

import java.time.LocalDateTime;

/**
 * Phase 4: 统一异步长任务进度管理 Mapper。
 */
@Mapper
public interface AsyncTaskMapper extends BaseMapper<AsyncTask> {

    /**
     * 按业务幂等键查询最新活跃任务（PENDING / RUNNING）。
     */
    @Select("SELECT task_id, task_type, owner_user_id, tender_id, task_scope, status, progress, " +
            "message, result_json, error_message, lease_until, attempt_count, idempotency_key, " +
            "created_at, updated_at " +
            "FROM async_tasks " +
            "WHERE idempotency_key = #{idempotencyKey} AND status IN ('PENDING', 'RUNNING') " +
            "ORDER BY created_at DESC LIMIT 1")
    AsyncTask findActiveByIdempotencyKey(@Param("idempotencyKey") String idempotencyKey);

    /**
     * 按业务幂等键查询最新任务记录（含刚流转为终态的任务，用于并发冲突回查）。
     */
    @Select("SELECT task_id, task_type, owner_user_id, tender_id, task_scope, status, progress, " +
            "message, result_json, error_message, lease_until, attempt_count, idempotency_key, " +
            "created_at, updated_at " +
            "FROM async_tasks " +
            "WHERE idempotency_key = #{idempotencyKey} " +
            "ORDER BY created_at DESC LIMIT 1")
    AsyncTask findLatestByIdempotencyKey(@Param("idempotencyKey") String idempotencyKey);

    /**
     * 原子推进非终态任务进度并续期心跳租约（禁止终态覆盖与进度倒退）。
     */
    @Update("UPDATE async_tasks " +
            "SET status = 'RUNNING', " +
            "    progress = #{progress}, " +
            "    message = COALESCE(#{message}, message), " +
            "    lease_until = #{leaseUntil}, " +
            "    updated_at = #{updatedAt} " +
            "WHERE task_id = #{taskId} AND status IN ('PENDING', 'RUNNING') AND progress <= #{progress}")
    int updateProgressConditionally(@Param("taskId") String taskId,
                                    @Param("progress") int progress,
                                    @Param("message") String message,
                                    @Param("leaseUntil") LocalDateTime leaseUntil,
                                    @Param("updatedAt") LocalDateTime updatedAt);

    /**
     * 原子流转任务至 COMPLETED 终态并清空租约。
     */
    @Update("UPDATE async_tasks " +
            "SET status = 'COMPLETED', " +
            "    progress = 100, " +
            "    message = '任务执行成功完成', " +
            "    result_json = #{resultJson}, " +
            "    lease_until = NULL, " +
            "    updated_at = #{updatedAt} " +
            "WHERE task_id = #{taskId} AND status IN ('PENDING', 'RUNNING')")
    int completeTaskConditionally(@Param("taskId") String taskId,
                                  @Param("resultJson") String resultJson,
                                  @Param("updatedAt") LocalDateTime updatedAt);

    /**
     * 原子流转任务至 FAILED 终态并清空租约。
     */
    @Update("UPDATE async_tasks " +
            "SET status = 'FAILED', " +
            "    message = '任务执行异常中断', " +
            "    error_message = #{errorMessage}, " +
            "    lease_until = NULL, " +
            "    updated_at = #{updatedAt} " +
            "WHERE task_id = #{taskId} AND status IN ('PENDING', 'RUNNING')")
    int failTaskConditionally(@Param("taskId") String taskId,
                              @Param("errorMessage") String errorMessage,
                              @Param("updatedAt") LocalDateTime updatedAt);

    /**
     * 批量回收租约已过期的僵尸异步任务，原子置为 FAILED 并清空租约。
     */
    @Update("UPDATE async_tasks " +
            "SET status = 'FAILED', " +
            "    message = '任务执行超时，已被系统自动回收', " +
            "    error_message = #{reason}, " +
            "    lease_until = NULL, " +
            "    updated_at = #{now} " +
            "WHERE status IN ('PENDING', 'RUNNING') " +
            "  AND lease_until IS NOT NULL " +
            "  AND lease_until < #{now}")
    int reapExpiredTasks(@Param("now") LocalDateTime now, @Param("reason") String reason);
}
