package com.bidding.service;

import com.baomidou.mybatisplus.core.conditions.query.LambdaQueryWrapper;
import com.bidding.common.BusinessException;
import com.bidding.common.ResultCode;
import com.bidding.entity.BatchReviewItem;
import com.bidding.entity.BatchReviewJob;
import com.bidding.entity.Bid;
import com.bidding.entity.TenderProject;
import com.bidding.mapper.BatchReviewItemMapper;
import com.bidding.mapper.BatchReviewJobMapper;
import com.bidding.mapper.BidMapper;
import com.bidding.mapper.TenderProjectMapper;
import com.bidding.security.SecurityUtil;
import com.bidding.vo.BidVO;
import io.micrometer.core.instrument.Counter;
import io.micrometer.core.instrument.Gauge;
import io.micrometer.core.instrument.MeterRegistry;
import lombok.extern.slf4j.Slf4j;
import org.springframework.beans.factory.ObjectProvider;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Service;

import java.time.LocalDateTime;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import java.util.concurrent.ConcurrentHashMap;

/**
 * 批量审查扇出 / 汇合编排服务：
 * 1. 创建主任务与子任务（DB 单一事实源），通过 Redis Stream 或本地有界线程池并发扇出执行；
 * 2. 子任务执行前调用原子条件抢占 SQL，保证重复消息绝对幂等跳过；
 * 3. 子任务失败自动按 max_attempts 重试，超限转入 DEAD_LETTER 并写入死信队列；
 * 4. 全部子任务落终态后原子抢占 CONVERGING，仅触发 1 次全标段围标串标排查；
 * 5. 定时扫描超时未心跳子任务（及 XAUTOCLAIM 挂起消息），自动接管重投或转死信。
 */
@Slf4j
@Service
public class BatchReviewOrchestratorService {

    public static final String JOB_PENDING = "PENDING";
    public static final String JOB_RUNNING = "RUNNING";
    public static final String JOB_CONVERGING = "CONVERGING";
    public static final String JOB_COMPLETED = "COMPLETED";
    public static final String JOB_PARTIAL_FAILED = "PARTIAL_FAILED";
    public static final String JOB_FAILED = "FAILED";

    public static final String ITEM_PENDING = "PENDING";
    public static final String ITEM_RUNNING = "RUNNING";
    public static final String ITEM_COMPLETED = "COMPLETED";
    public static final String ITEM_FAILED = "FAILED";
    public static final String ITEM_DEAD_LETTER = "DEAD_LETTER";

    private static final int DEFAULT_MAX_ATTEMPTS = 3;
    private static final long DEFAULT_STALE_SECONDS = 120L;

    private final BatchReviewJobMapper jobMapper;
    private final BatchReviewItemMapper itemMapper;
    private final TenderProjectMapper tenderProjectMapper;
    private final BidMapper bidMapper;
    private final BidComplianceService bidComplianceService;
    private final CollusionService collusionService;
    private final BatchReviewStreamDispatcher streamDispatcher;
    private final Counter deadLetterCounter;

    private final ConcurrentHashMap<String, Object> jobConvergenceLocks = new ConcurrentHashMap<>();

    @Value("${bidding.async.batch-item-stale-seconds:120}")
    private long staleItemSeconds = DEFAULT_STALE_SECONDS;

    @Value("${bidding.async.batch-item-max-attempts:3}")
    private int defaultMaxAttempts = DEFAULT_MAX_ATTEMPTS;

    public BatchReviewOrchestratorService(
            BatchReviewJobMapper jobMapper,
            BatchReviewItemMapper itemMapper,
            TenderProjectMapper tenderProjectMapper,
            BidMapper bidMapper,
            BidComplianceService bidComplianceService,
            CollusionService collusionService,
            BatchReviewStreamDispatcher streamDispatcher) {
        this(jobMapper, itemMapper, tenderProjectMapper, bidMapper,
                bidComplianceService, collusionService, streamDispatcher, null);
    }

    @Autowired
    public BatchReviewOrchestratorService(
            BatchReviewJobMapper jobMapper,
            BatchReviewItemMapper itemMapper,
            TenderProjectMapper tenderProjectMapper,
            BidMapper bidMapper,
            BidComplianceService bidComplianceService,
            CollusionService collusionService,
            BatchReviewStreamDispatcher streamDispatcher,
            ObjectProvider<MeterRegistry> meterRegistryProvider) {
        this.jobMapper = jobMapper;
        this.itemMapper = itemMapper;
        this.tenderProjectMapper = tenderProjectMapper;
        this.bidMapper = bidMapper;
        this.bidComplianceService = bidComplianceService;
        this.collusionService = collusionService;
        this.streamDispatcher = streamDispatcher;
        MeterRegistry registry = meterRegistryProvider != null ? meterRegistryProvider.getIfAvailable() : null;
        if (registry != null) {
            this.deadLetterCounter = Counter.builder("bidding_batch_review_dead_letter_total")
                    .description("Total number of batch review items moved to DEAD_LETTER")
                    .register(registry);
            Gauge.builder("bidding_batch_review_dead_letter_current", itemMapper,
                            BatchReviewOrchestratorService::safeCountDeadLetters)
                    .description("Current number of batch review items in DEAD_LETTER status")
                    .register(registry);
        } else {
            this.deadLetterCounter = null;
        }
        this.streamDispatcher.registerHandler(this::handleWorkMessage);
    }

    /**
     * 发起标段批量审查（扇出所有有效投标记录的合规审查）。
     */
    public Map<String, Object> startBatchReview(Long tenderId, Integer concurrency) {
        TenderProject project = tenderProjectMapper.selectById(tenderId);
        if (project == null) {
            throw new BusinessException(ResultCode.NOT_FOUND, "招标项目不存在");
        }

        List<BidVO> bidVOs = bidMapper.selectBidVOList(tenderId);
        Map<Long, String> bidderNameMap = new LinkedHashMap<>();
        if (bidVOs != null) {
            for (BidVO vo : bidVOs) {
                if (vo.getId() != null) {
                    bidderNameMap.put(vo.getId(), vo.getManufacturerName());
                }
            }
        }

        List<Bid> bids = bidMapper.selectList(
                new LambdaQueryWrapper<Bid>()
                        .eq(Bid::getTenderProjectId, tenderId)
                        .orderByAsc(Bid::getId));
        if ((bids == null || bids.isEmpty()) && bidVOs != null && !bidVOs.isEmpty()) {
            bids = new ArrayList<>();
            for (BidVO vo : bidVOs) {
                Bid b = new Bid();
                b.setId(vo.getId());
                b.setTenderProjectId(tenderId);
                bids.add(b);
            }
        }
        if (bids == null || bids.isEmpty()) {
            throw new BusinessException(ResultCode.BAD_REQUEST, "该项目暂无有效投标记录，无法发起批量审查");
        }

        LocalDateTime now = LocalDateTime.now();
        String jobId = UUID.randomUUID().toString().replace("-", "");
        Long ownerUserId = currentUserIdOrNull();

        BatchReviewJob job = new BatchReviewJob();
        job.setJobId(jobId);
        job.setTenderId(tenderId);
        job.setOwnerUserId(ownerUserId);
        job.setStatus(JOB_PENDING);
        job.setTotalItems(bids.size());
        job.setCompletedItems(0);
        job.setFailedItems(0);
        job.setCreatedAt(now);
        job.setUpdatedAt(now);
        jobMapper.insert(job);

        int maxAttempts = defaultMaxAttempts > 0 ? defaultMaxAttempts : DEFAULT_MAX_ATTEMPTS;
        List<BatchReviewItem> items = new ArrayList<>(bids.size());
        for (Bid bid : bids) {
            BatchReviewItem item = new BatchReviewItem();
            item.setJobId(jobId);
            item.setTenderId(tenderId);
            item.setBidId(bid.getId());
            String bidderName = bidderNameMap.getOrDefault(bid.getId(), "投标人-" + bid.getId());
            item.setBidderName(bidderName);
            item.setStatus(ITEM_PENDING);
            item.setAttemptCount(0);
            item.setMaxAttempts(maxAttempts);
            item.setCreatedAt(now);
            item.setUpdatedAt(now);
            itemMapper.insert(item);
            items.add(item);
        }

        jobMapper.markRunningConditionally(jobId, now);

        Map<Long, String> msgIds = streamDispatcher.dispatchAll(items, concurrency);
        for (BatchReviewItem item : items) {
            String msgId = msgIds.get(item.getId());
            if (msgId != null) {
                item.setStreamMessageId(msgId);
                itemMapper.updateStreamMessageId(item.getId(), msgId, LocalDateTime.now());
            }
        }

        log.info("批量审查扇出启动 jobId={} tenderId={} totalItems={} concurrency={}",
                jobId, tenderId, items.size(), concurrency);
        return getJobDetail(jobId);
    }

    /**
     * 处理单条批量审查子任务（带原子条件抢占防重消费）。
     */
    public void processItem(Long itemId) {
        if (itemId == null) {
            return;
        }
        handleWorkMessage(new BatchReviewStreamDispatcher.WorkMessage(itemId, null, null, null, false));
    }

    private void handleWorkMessage(BatchReviewStreamDispatcher.WorkMessage message) {
        if (message == null || message.itemId() == null) {
            return;
        }
        Long itemId = message.itemId();
        LocalDateTime now = LocalDateTime.now();

        if (!message.reclaimed()) {
            int claimed = itemMapper.claimItemConditionally(itemId, now);
            if (claimed == 0) {
                log.debug("幂等拦截重复或已处理子任务 itemId={}", itemId);
                return;
            }
        }

        BatchReviewItem item = itemMapper.selectById(itemId);
        if (item == null) {
            log.warn("批量审查子任务不存在，跳过 itemId={}", itemId);
            return;
        }
        if (message.reclaimed() && !ITEM_RUNNING.equals(item.getStatus())) {
            log.debug("超时接管消息状态已变更，跳过 itemId={} status={}", itemId, item.getStatus());
            return;
        }

        jobMapper.markRunningConditionally(item.getJobId(), now);

        try {
            bidComplianceService.runComplianceCheck(item.getBidId(), null);
            LocalDateTime doneTime = LocalDateTime.now();
            int completed = itemMapper.completeItemConditionally(item.getId(), doneTime);
            if (completed > 0) {
                tryConvergeJob(item.getJobId());
            }
        } catch (Exception ex) {
            handleItemFailure(item, ex);
        }
    }

    private void handleItemFailure(BatchReviewItem item, Exception ex) {
        BatchReviewItem latest = itemMapper.selectById(item.getId());
        BatchReviewItem effective = latest != null ? latest : item;
        int attempts = effective.getAttemptCount() != null ? effective.getAttemptCount() : 1;
        int maxAttempts = effective.getMaxAttempts() != null ? effective.getMaxAttempts() : DEFAULT_MAX_ATTEMPTS;
        String errMsg = truncateError(ex != null ? ex.getMessage() : "合规检查执行失败");
        LocalDateTime now = LocalDateTime.now();

        if (attempts >= maxAttempts) {
            int updated = itemMapper.failOrDeadLetterItemConditionally(
                    effective.getId(), ITEM_DEAD_LETTER, errMsg, now);
            if (updated > 0) {
                if (deadLetterCounter != null) {
                    deadLetterCounter.increment();
                }
                streamDispatcher.sendToDeadLetter(effective, errMsg);
                log.error("子任务达到最大重试次数进入死信队列 jobId={} itemId={} bidId={} attempts={}/{}",
                        effective.getJobId(), effective.getId(), effective.getBidId(), attempts, maxAttempts);
                tryConvergeJob(effective.getJobId());
            }
        } else {
            int updated = itemMapper.failOrDeadLetterItemConditionally(
                    effective.getId(), ITEM_FAILED, errMsg, now);
            if (updated > 0) {
                log.warn("子任务执行失败准备重投重试 jobId={} itemId={} bidId={} attempts={}/{} err={}",
                        effective.getJobId(), effective.getId(), effective.getBidId(), attempts, maxAttempts, errMsg);
                try {
                    String msgId = streamDispatcher.dispatch(effective);
                    if (msgId != null) {
                        itemMapper.updateStreamMessageId(effective.getId(), msgId, LocalDateTime.now());
                    }
                } catch (Exception dispatchEx) {
                    log.warn("子任务失败重投异常（将由定时恢复扫描兜底）itemId={}: {}",
                            effective.getId(), dispatchEx.getMessage());
                }
            }
        }
    }

    /**
     * 汇合检查与原子触发全标段串标排查（全集群仅触发 1 次）。
     */
    public void tryConvergeJob(String jobId) {
        if (jobId == null || jobId.isBlank()) {
            return;
        }
        Object lock = jobConvergenceLocks.computeIfAbsent(jobId, k -> new Object());
        synchronized (lock) {
            BatchReviewJob job = jobMapper.selectById(jobId);
            if (job == null) {
                return;
            }
            List<BatchReviewItem> items = itemMapper.findByJobId(jobId);
            if (items == null || items.isEmpty()) {
                return;
            }

            int completed = 0;
            int deadLetter = 0;
            for (BatchReviewItem it : items) {
                if (ITEM_COMPLETED.equals(it.getStatus())) {
                    completed++;
                } else if (ITEM_DEAD_LETTER.equals(it.getStatus())) {
                    deadLetter++;
                }
            }

            LocalDateTime now = LocalDateTime.now();
            jobMapper.refreshCounts(jobId, completed, deadLetter, now);

            int total = (job.getTotalItems() != null && job.getTotalItems() > 0) ? job.getTotalItems() : items.size();
            if (completed + deadLetter < total) {
                return;
            }

            int won = jobMapper.markConvergingConditionally(jobId, now);
            if (won == 0) {
                return;
            }

            if (deadLetter == 0) {
                try {
                    String collusionTaskId = collusionService.startAsyncCollusion(job.getTenderId(), null);
                    jobMapper.completeJob(
                            jobId, JOB_COMPLETED, collusionTaskId, "RUNNING", null, LocalDateTime.now());
                    log.info("批量审查全部完成并触发串标排查 jobId={} tenderId={} collusionTaskId={}",
                            jobId, job.getTenderId(), collusionTaskId);
                } catch (Exception e) {
                    log.error("批量审查汇合触发串标排查异常 jobId={} tenderId={}", jobId, job.getTenderId(), e);
                    jobMapper.completeJob(
                            jobId,
                            JOB_PARTIAL_FAILED,
                            null,
                            "FAILED",
                            truncateError("串标排查触发失败: " + e.getMessage()),
                            LocalDateTime.now());
                }
            } else {
                jobMapper.completeJob(
                        jobId,
                        JOB_PARTIAL_FAILED,
                        null,
                        "SKIPPED",
                        "存在 " + deadLetter + " 条投标审查失败进入死信队列",
                        LocalDateTime.now());
                log.warn("批量审查存在死信子项，置为 PARTIAL_FAILED jobId={} completed={} deadLetter={}",
                        jobId, completed, deadLetter);
            }
            jobConvergenceLocks.remove(jobId, lock);
        }
    }

    /**
     * 崩溃恢复定时任务：认领 Redis Stream 挂起消息，并扫描心跳超时的 RUNNING 子项自动重投或转死信。
     */
    @Scheduled(fixedDelayString = "${bidding.async.batch-reap-interval-ms:30000}")
    public int recoverStaleItems() {
        long staleSec = staleItemSeconds > 0 ? staleItemSeconds : DEFAULT_STALE_SECONDS;
        int reclaimedFromStream = streamDispatcher.reclaimPendingMessages(staleSec * 1000L, 50);

        LocalDateTime now = LocalDateTime.now();
        LocalDateTime cutoff = now.minusSeconds(staleSec);
        List<BatchReviewItem> staleItems = itemMapper.findStaleRunningItems(cutoff);
        if (staleItems == null || staleItems.isEmpty()) {
            return reclaimedFromStream;
        }

        int recovered = reclaimedFromStream;
        for (BatchReviewItem item : staleItems) {
            int attempts = item.getAttemptCount() != null ? item.getAttemptCount() : 0;
            int maxAttempts = item.getMaxAttempts() != null ? item.getMaxAttempts() : DEFAULT_MAX_ATTEMPTS;

            if (attempts >= maxAttempts) {
                String msg = "任务心跳超时且超过最大重试次数(" + attempts + "/" + maxAttempts + ")";
                int deadLettered = itemMapper.failOrDeadLetterItemConditionally(
                        item.getId(), ITEM_DEAD_LETTER, msg, now);
                if (deadLettered > 0) {
                    if (deadLetterCounter != null) {
                        deadLetterCounter.increment();
                    }
                    streamDispatcher.sendToDeadLetter(item, msg);
                    tryConvergeJob(item.getJobId());
                    recovered++;
                }
            } else {
                int reclaimed = itemMapper.reclaimRunningItemConditionally(item.getId(), now);
                if (reclaimed > 0) {
                    log.warn("接管心跳超时子任务重新执行 jobId={} itemId={} bidId={} attempts={}/{}",
                            item.getJobId(), item.getId(), item.getBidId(), attempts + 1, maxAttempts);
                    String msgId = streamDispatcher.dispatchReclaimed(item);
                    if (msgId != null) {
                        itemMapper.updateStreamMessageId(item.getId(), msgId, LocalDateTime.now());
                    }
                    recovered++;
                }
            }
        }
        return recovered;
    }

    /**
     * 查询某项目最新一次批量审查任务明细。
     */
    public Map<String, Object> getLatestJobByTenderId(Long tenderId) {
        BatchReviewJob job = jobMapper.findLatestByTenderId(tenderId);
        if (job == null) {
            return null;
        }
        return buildJobDetailMap(job, itemMapper.findByJobId(job.getJobId()));
    }

    /**
     * 查询指定批量审查主任务及全部子项明细。
     */
    public Map<String, Object> getJobDetail(String jobId) {
        BatchReviewJob job = jobMapper.selectById(jobId);
        if (job == null) {
            throw new BusinessException(ResultCode.NOT_FOUND, "批量审查任务不存在");
        }
        return buildJobDetailMap(job, itemMapper.findByJobId(jobId));
    }

    /**
     * 仅获取主任务头信息（用于控制器归属校验）。
     */
    public BatchReviewJob getJobHeader(String jobId) {
        BatchReviewJob job = jobMapper.selectById(jobId);
        if (job == null) {
            throw new BusinessException(ResultCode.NOT_FOUND, "批量审查任务不存在");
        }
        return job;
    }

    /**
     * 手动重试死信或失败子任务，并重新推进主任务至 RUNNING。
     */
    public Map<String, Object> retryItem(String jobId, Long itemId) {
        BatchReviewJob job = getJobHeader(jobId);
        LocalDateTime now = LocalDateTime.now();

        int reset = itemMapper.resetDeadLetterForRetry(itemId, jobId, now);
        if (reset == 0) {
            throw new BusinessException(ResultCode.BAD_REQUEST, "子任务不存在或当前状态不支持重试");
        }

        jobMapper.reopenJobForRetry(jobId, now);
        refreshCountsSnapshot(jobId, now);

        BatchReviewItem item = itemMapper.selectById(itemId);
        if (item == null) {
            throw new BusinessException(ResultCode.NOT_FOUND, "子任务记录不存在");
        }
        String msgId = streamDispatcher.dispatch(item);
        if (msgId != null) {
            itemMapper.updateStreamMessageId(item.getId(), msgId, LocalDateTime.now());
        }
        log.info("手动重试批量审查死信/失败子项 jobId={} tenderId={} itemId={} bidId={}",
                jobId, job.getTenderId(), itemId, item.getBidId());
        return getJobDetail(jobId);
    }

    private void refreshCountsSnapshot(String jobId, LocalDateTime now) {
        List<BatchReviewItem> items = itemMapper.findByJobId(jobId);
        if (items == null) {
            return;
        }
        int completed = 0;
        int deadLetter = 0;
        for (BatchReviewItem it : items) {
            if (ITEM_COMPLETED.equals(it.getStatus())) {
                completed++;
            } else if (ITEM_DEAD_LETTER.equals(it.getStatus())) {
                deadLetter++;
            }
        }
        jobMapper.refreshCounts(jobId, completed, deadLetter, now);
    }

    private Map<String, Object> buildJobDetailMap(BatchReviewJob job, List<BatchReviewItem> items) {
        Map<String, Object> map = new LinkedHashMap<>();
        map.put("job_id", job.getJobId());
        map.put("tender_id", job.getTenderId());
        map.put("owner_user_id", job.getOwnerUserId());
        map.put("status", job.getStatus());
        map.put("total_items", job.getTotalItems());
        map.put("completed_items", job.getCompletedItems());
        map.put("failed_items", job.getFailedItems());
        map.put("collusion_task_id", job.getCollusionTaskId());
        map.put("collusion_status", job.getCollusionStatus());
        map.put("error_message", job.getErrorMessage());
        map.put("created_at", job.getCreatedAt());
        map.put("updated_at", job.getUpdatedAt());
        map.put("items", items != null ? items : List.of());
        return map;
    }

    private static Long currentUserIdOrNull() {
        try {
            return SecurityUtil.getCurrentUserId();
        } catch (BusinessException ignored) {
            return null;
        }
    }

    private static String truncateError(String msg) {
        if (msg == null) {
            return null;
        }
        return msg.length() <= 1000 ? msg : msg.substring(0, 1000);
    }

    private static double safeCountDeadLetters(BatchReviewItemMapper mapper) {
        try {
            return mapper.countDeadLetterItems();
        } catch (Exception e) {
            return 0.0;
        }
    }
}
