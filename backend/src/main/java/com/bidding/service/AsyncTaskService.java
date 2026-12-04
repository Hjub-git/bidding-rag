package com.bidding.service;

import com.baomidou.mybatisplus.core.conditions.query.LambdaQueryWrapper;
import com.bidding.common.BusinessException;
import com.bidding.common.ResultCode;
import com.bidding.entity.AsyncTask;
import com.bidding.entity.Bid;
import com.bidding.mapper.AsyncTaskMapper;
import com.bidding.mapper.BidMapper;
import com.bidding.vo.BidVO;
import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.ObjectMapper;
import io.micrometer.core.instrument.Counter;
import io.micrometer.core.instrument.MeterRegistry;
import lombok.extern.slf4j.Slf4j;
import org.springframework.beans.factory.ObjectProvider;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.dao.DuplicateKeyException;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Service;

import java.math.BigDecimal;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.time.LocalDateTime;
import java.util.Comparator;
import java.util.HexFormat;
import java.util.List;
import java.util.UUID;
import java.util.stream.Collectors;

/**
 * Phase 4: 统一异步长任务进度与状态管理服务。
 *
 * <p>生产级一致性与内存安全设计：
 * 1. 以 MySQL {@code async_tasks} 作为唯一事实源，彻底移除无界进程内 {@code ConcurrentHashMap} 缓存；
 * 2. 通过活跃态幂等键（{@code active_idempotency_key} 唯一索引）与原子条件 SQL 杜绝重复计算、终态倒退与进度回退；
 * 3. 引入心跳租约 {@code lease_until} 与定时僵尸任务回收器，防止实例宕机后任务永久卡死在 {@code RUNNING}。
 */
@Slf4j
@Service
public class AsyncTaskService {

    /** 仅限项目归属招标单位与管理员访问（评标打分、围标串标排查、标书生成等敏感任务）。 */
    public static final String SCOPE_TENDER_ONLY = "TENDER_ONLY";

    /** 仅限任务发起人本人与管理员访问（如厂家本人的非敏感异步任务）。 */
    public static final String SCOPE_OWNER_ONLY = "OWNER_ONLY";

    /** 仅限系统管理员访问。 */
    public static final String SCOPE_ADMIN_ONLY = "ADMIN_ONLY";

    private static final long DEFAULT_LEASE_SECONDS = 300L;
    private static final String STALE_TASK_REASON = "任务心跳租约已过期，可能因服务异常中断，已被系统自动回收";

    private final AsyncTaskMapper asyncTaskMapper;
    private final ObjectMapper objectMapper;
    private final Counter reclaimedTasksCounter;

    @Value("${bidding.async.lease-seconds:300}")
    private long leaseSeconds = DEFAULT_LEASE_SECONDS;

    public AsyncTaskService(AsyncTaskMapper asyncTaskMapper, ObjectMapper objectMapper) {
        this(asyncTaskMapper, objectMapper, null);
    }

    @Autowired
    public AsyncTaskService(AsyncTaskMapper asyncTaskMapper,
                            ObjectMapper objectMapper,
                            ObjectProvider<MeterRegistry> meterRegistryProvider) {
        this.asyncTaskMapper = asyncTaskMapper;
        this.objectMapper = objectMapper;
        MeterRegistry registry = meterRegistryProvider != null ? meterRegistryProvider.getIfAvailable() : null;
        this.reclaimedTasksCounter = registry != null
                ? Counter.builder("bidding_async_tasks_reclaimed_total")
                .description("Total number of stale async tasks reclaimed by lease reaper")
                .register(registry)
                : null;
    }

    /**
     * 创建并初始化一个新的长任务（兼容旧签名，默认不绑定归属，仅管理员可查）。
     *
     * @param taskType 任务类型（EVALUATION_REPORT, COLLUSION_DETECTION 等）
     * @param message  初始描述信息
     * @return 创建的长任务实体
     */
    public AsyncTask createTask(String taskType, String message) {
        return createTask(taskType, message, null, null, SCOPE_ADMIN_ONLY);
    }

    /**
     * 创建并初始化一个携带归属信息的异步长任务，用于后续 IDOR 权限校验。
     *
     * @param taskType    任务类型
     * @param message     初始描述信息
     * @param ownerUserId 发起人用户 ID
     * @param tenderId    关联招标项目 ID（可空）
     * @param taskScope   访问权限域（{@link #SCOPE_TENDER_ONLY} / {@link #SCOPE_OWNER_ONLY} / {@link #SCOPE_ADMIN_ONLY}）
     * @return 创建的长任务实体
     */
    public AsyncTask createTask(String taskType, String message, Long ownerUserId, Long tenderId, String taskScope) {
        return createOrReuseIdempotentTask(taskType, message, ownerUserId, tenderId, taskScope, null);
    }

    /**
     * 创建或复用同幂等键的活跃长任务（PENDING / RUNNING 期间强互斥，终态后允许重跑）。
     *
     * @param taskType       任务类型
     * @param message        初始描述信息
     * @param ownerUserId    发起人用户 ID
     * @param tenderId       关联招标项目 ID（可空）
     * @param taskScope      访问权限域
     * @param idempotencyKey 业务幂等键（可空）
     * @return 新建或复用的活跃长任务实体（复用时 {@link AsyncTask#isReused()} 为 {@code true}）
     */
    public AsyncTask createOrReuseIdempotentTask(String taskType,
                                                 String message,
                                                 Long ownerUserId,
                                                 Long tenderId,
                                                 String taskScope,
                                                 String idempotencyKey) {
        String normalizedKey = (idempotencyKey != null && !idempotencyKey.isBlank())
                ? idempotencyKey.trim()
                : null;

        if (normalizedKey != null) {
            AsyncTask existing = asyncTaskMapper.findActiveByIdempotencyKey(normalizedKey);
            if (existing != null) {
                existing.setReused(true);
                log.info("命中活跃异步长任务幂等复用 taskId={} type={} idempotencyKey={} status={}",
                        existing.getTaskId(), taskType, normalizedKey, existing.getStatus());
                return existing;
            }
        }

        String taskId = UUID.randomUUID().toString().replace("-", "");
        LocalDateTime now = LocalDateTime.now();

        AsyncTask task = new AsyncTask();
        task.setTaskId(taskId);
        task.setTaskType(taskType);
        task.setOwnerUserId(ownerUserId);
        task.setTenderId(tenderId);
        task.setTaskScope(taskScope);
        task.setStatus("PENDING");
        task.setProgress(0);
        task.setMessage(message != null ? message : "任务已创建，等待调度执行...");
        task.setAttemptCount(1);
        task.setLeaseUntil(now.plusSeconds(effectiveLeaseSeconds()));
        task.setIdempotencyKey(normalizedKey);
        task.setReused(false);
        task.setCreatedAt(now);
        task.setUpdatedAt(now);

        try {
            asyncTaskMapper.insert(task);
            log.info("异步长任务创建成功 taskId={} type={} ownerUserId={} tenderId={} scope={} idempotencyKey={}",
                    taskId, taskType, ownerUserId, tenderId, taskScope, normalizedKey);
            return task;
        } catch (DuplicateKeyException ex) {
            if (normalizedKey != null) {
                AsyncTask concurrent = asyncTaskMapper.findActiveByIdempotencyKey(normalizedKey);
                if (concurrent != null) {
                    concurrent.setReused(true);
                    log.info("并发幂等冲突回查复用活跃任务 taskId={} type={} idempotencyKey={}",
                            concurrent.getTaskId(), taskType, normalizedKey);
                    return concurrent;
                }
                AsyncTask justCompleted = asyncTaskMapper.findLatestByIdempotencyKey(normalizedKey);
                if (justCompleted != null) {
                    justCompleted.setReused(true);
                    log.info("并发幂等冲突回查复用刚完结任务 taskId={} type={} status={} idempotencyKey={}",
                            justCompleted.getTaskId(), taskType, justCompleted.getStatus(), normalizedKey);
                    return justCompleted;
                }
            }
            throw ex;
        }
    }

    /**
     * 原子更新长任务执行进度并续期心跳租约（禁止终态覆盖与进度倒退）。
     *
     * @param taskId   任务 ID
     * @param progress 进度百分比 (0-100)
     * @param message  当前阶段描述
     */
    public void updateProgress(String taskId, int progress, String message) {
        int clamped = Math.min(100, Math.max(0, progress));
        LocalDateTime now = LocalDateTime.now();
        LocalDateTime leaseUntil = now.plusSeconds(effectiveLeaseSeconds());
        String normalizedMessage = (message != null && !message.isBlank()) ? message : null;

        int affected = asyncTaskMapper.updateProgressConditionally(
                taskId, clamped, normalizedMessage, leaseUntil, now);
        if (affected == 0) {
            log.warn("忽略长任务进度更新（任务不存在、已终态或进度倒退）taskId={} progress={}%", taskId, clamped);
            return;
        }
        log.debug("异步长任务进度更新 taskId={} progress={}% msg={}", taskId, clamped, message);
    }

    /**
     * 原子标记长任务圆满完成并释放租约（若已处于终态则忽略）。
     *
     * @param taskId 任务 ID
     * @param result 执行结果对象（自动序列化为 JSON）
     */
    public void completeTask(String taskId, Object result) {
        LocalDateTime now = LocalDateTime.now();
        String jsonStr = null;
        if (result != null) {
            if (result instanceof String s) {
                jsonStr = s;
            } else {
                try {
                    jsonStr = objectMapper.writeValueAsString(result);
                } catch (JsonProcessingException e) {
                    log.error("长任务结果序列化异常 taskId={}", taskId, e);
                    jsonStr = "{}";
                }
            }
        }

        int affected = asyncTaskMapper.completeTaskConditionally(taskId, jsonStr, now);
        if (affected == 0) {
            log.warn("忽略长任务完成标记（任务不存在或已处于终态）taskId={}", taskId);
            return;
        }
        log.info("异步长任务已完成 taskId={}", taskId);
    }

    /**
     * 原子标记长任务执行失败并释放租约（若已处于终态则忽略）。
     *
     * @param taskId       任务 ID
     * @param errorMessage 错误描述信息
     */
    public void failTask(String taskId, String errorMessage) {
        LocalDateTime now = LocalDateTime.now();
        int affected = asyncTaskMapper.failTaskConditionally(taskId, errorMessage, now);
        if (affected == 0) {
            log.warn("忽略长任务失败标记（任务不存在或已处于终态）taskId={} err={}", taskId, errorMessage);
            return;
        }
        log.error("异步长任务执行失败 taskId={} err={}", taskId, errorMessage);
    }

    /**
     * 定时回收租约过期的僵尸异步任务，释放数据库层活跃互斥锁以允许重新发起。
     *
     * @return 本次回收的僵尸任务条数
     */
    @Scheduled(fixedDelayString = "${bidding.async.reap-interval-ms:60000}")
    public int reapStaleTasks() {
        LocalDateTime now = LocalDateTime.now();
        int reaped = asyncTaskMapper.reapExpiredTasks(now, STALE_TASK_REASON);
        if (reaped > 0) {
            if (reclaimedTasksCounter != null) {
                reclaimedTasksCounter.increment(reaped);
            }
            log.warn("定时回收超时僵尸异步任务 count={} now={}", reaped, now);
        }
        return reaped;
    }

    /**
     * 查询长任务最新进度状态（以数据库为单一事实源）。
     *
     * @param taskId 任务 ID
     * @return 任务当前快照实体
     */
    public AsyncTask getTask(String taskId) {
        AsyncTask task = asyncTaskMapper.selectById(taskId);
        if (task == null) {
            throw new BusinessException(ResultCode.NOT_FOUND, "指定的长任务记录不存在");
        }
        return task;
    }

    /**
     * 基于标段投标快照生成 SHA-256 业务幂等键。
     */
    public static String resolveTenderBidsIdempotencyKey(String taskType, Long tenderId, BidMapper bidMapper) {
        List<Bid> bids = null;
        List<BidVO> fallbackVos = null;
        if (bidMapper != null && tenderId != null) {
            bids = bidMapper.selectList(
                    new LambdaQueryWrapper<Bid>().eq(Bid::getTenderProjectId, tenderId));
            if (bids == null || bids.isEmpty()) {
                fallbackVos = bidMapper.selectBidVOList(tenderId);
            }
        }
        return buildBidsIdempotencyKey(taskType, tenderId, bids, fallbackVos);
    }

    /**
     * 根据 {@code taskType + ":" + tenderId + ":" + bidsVersionSignature} 计算 SHA-256 幂等键。
     */
    public static String buildBidsIdempotencyKey(String taskType,
                                                 Long tenderId,
                                                 List<Bid> bids,
                                                 List<BidVO> fallbackVos) {
        String signature = "";
        if (bids != null && !bids.isEmpty()) {
            signature = bids.stream()
                    .sorted(Comparator.comparing(Bid::getId, Comparator.nullsLast(Comparator.naturalOrder())))
                    .map(b -> (b.getId() != null ? b.getId() : "")
                            + ":" + (b.getBidDocument() != null ? b.getBidDocument() : "")
                            + ":" + formatAmount(b.getTotalAmount()))
                    .collect(Collectors.joining("|"));
        } else if (fallbackVos != null && !fallbackVos.isEmpty()) {
            signature = fallbackVos.stream()
                    .sorted(Comparator.comparing(BidVO::getId, Comparator.nullsLast(Comparator.naturalOrder())))
                    .map(v -> (v.getId() != null ? v.getId() : "")
                            + "::" + formatAmount(v.getTotalAmount()))
                    .collect(Collectors.joining("|"));
        }
        String raw = (taskType != null ? taskType : "")
                + ":" + (tenderId != null ? tenderId : "")
                + ":" + signature;
        return sha256Hex(raw);
    }

    private static String formatAmount(BigDecimal amount) {
        if (amount == null) {
            return "";
        }
        BigDecimal normalized = amount.stripTrailingZeros();
        return normalized.compareTo(BigDecimal.ZERO) == 0 ? "0" : normalized.toPlainString();
    }

    private static String sha256Hex(String input) {
        try {
            MessageDigest md = MessageDigest.getInstance("SHA-256");
            byte[] digest = md.digest(input.getBytes(StandardCharsets.UTF_8));
            return HexFormat.of().formatHex(digest);
        } catch (NoSuchAlgorithmException e) {
            throw new IllegalStateException("SHA-256 algorithm unavailable", e);
        }
    }

    private long effectiveLeaseSeconds() {
        return leaseSeconds > 0 ? leaseSeconds : DEFAULT_LEASE_SECONDS;
    }
}
