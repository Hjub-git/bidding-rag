package com.bidding.service;

import com.bidding.entity.BatchReviewItem;
import com.bidding.entity.BatchReviewJob;
import com.bidding.entity.Bid;
import com.bidding.entity.BidComplianceReport;
import com.bidding.entity.TenderProject;
import com.bidding.mapper.BatchReviewItemMapper;
import com.bidding.mapper.BatchReviewJobMapper;
import com.bidding.mapper.BidMapper;
import com.bidding.mapper.TenderProjectMapper;
import com.bidding.vo.BidVO;
import io.micrometer.core.instrument.MeterRegistry;
import io.micrometer.core.instrument.simple.SimpleMeterRegistry;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.mockito.Mock;
import org.mockito.junit.jupiter.MockitoExtension;
import org.springframework.beans.factory.ObjectProvider;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.scheduling.concurrent.ThreadPoolTaskExecutor;
import org.springframework.test.util.ReflectionTestUtils;

import java.time.LocalDateTime;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.List;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicLong;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyInt;
import static org.mockito.ArgumentMatchers.anyLong;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.ArgumentMatchers.isNull;
import static org.mockito.Mockito.lenient;
import static org.mockito.Mockito.times;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

/**
 * 批量审查扇出 / 汇合编排单元测试：
 * 1. 10 条投标子任务并发扇出执行，验证并行耗时显著低于串行且全完成后仅触发 1 次串标排查；
 * 2. 重复消息投递幂等跳过（已 COMPLETED 子项不再重复调用合规审查）；
 * 3. 心跳超时卡死在 RUNNING 的子项由 recoverStaleItems() 自动接管恢复并最终完成汇合；
 * 4. 超过最大重试次数进入 DEAD_LETTER 并写入死信队列，支持手动 retry 恢复并完成汇合。
 */
@ExtendWith(MockitoExtension.class)
class BatchReviewOrchestratorTest {

    @Mock
    private ObjectProvider<StringRedisTemplate> redisProvider;

    @Mock
    private BatchReviewJobMapper jobMapper;

    @Mock
    private BatchReviewItemMapper itemMapper;

    @Mock
    private TenderProjectMapper tenderProjectMapper;

    @Mock
    private BidMapper bidMapper;

    @Mock
    private BidComplianceService bidComplianceService;

    @Mock
    private CollusionService collusionService;

    private ThreadPoolTaskExecutor taskExecutor;
    private BatchReviewStreamDispatcher streamDispatcher;
    private BatchReviewOrchestratorService orchestratorService;

    private final Map<String, BatchReviewJob> jobStore = new ConcurrentHashMap<>();
    private final Map<Long, BatchReviewItem> itemStore = new ConcurrentHashMap<>();
    private final AtomicLong itemSeq = new AtomicLong(100L);
    private SimpleMeterRegistry meterRegistry;

    @BeforeEach
    void setUp() {
        when(redisProvider.getIfAvailable()).thenReturn(null);
        meterRegistry = new SimpleMeterRegistry();

        taskExecutor = new ThreadPoolTaskExecutor();
        taskExecutor.setCorePoolSize(6);
        taskExecutor.setMaxPoolSize(12);
        taskExecutor.setQueueCapacity(128);
        taskExecutor.initialize();

        streamDispatcher = new BatchReviewStreamDispatcher(redisProvider, taskExecutor, false, 5);
        wireStatefulMappers();

        @SuppressWarnings("unchecked")
        ObjectProvider<MeterRegistry> meterProvider = org.mockito.Mockito.mock(ObjectProvider.class);
        lenient().when(meterProvider.getIfAvailable()).thenReturn(meterRegistry);

        orchestratorService = new BatchReviewOrchestratorService(
                jobMapper,
                itemMapper,
                tenderProjectMapper,
                bidMapper,
                bidComplianceService,
                collusionService,
                streamDispatcher,
                meterProvider
        );
        ReflectionTestUtils.setField(orchestratorService, "staleItemSeconds", 60L);
        ReflectionTestUtils.setField(orchestratorService, "defaultMaxAttempts", 3);

        TenderProject project = new TenderProject();
        project.setId(100L);
        project.setTenderUnitId(200L);
        project.setProjectNumber("TP-BATCH-001");
        lenient().when(tenderProjectMapper.selectById(100L)).thenReturn(project);
    }

    @AfterEach
    void tearDown() {
        if (taskExecutor != null) {
            taskExecutor.shutdown();
        }
    }

    private void wireStatefulMappers() {
        lenient().when(jobMapper.insert(any(BatchReviewJob.class))).thenAnswer(inv -> {
            BatchReviewJob job = inv.getArgument(0);
            jobStore.put(job.getJobId(), copyJob(job));
            return 1;
        });
        lenient().when(jobMapper.selectById(anyString())).thenAnswer(inv -> {
            BatchReviewJob job = jobStore.get(inv.getArgument(0));
            return job != null ? copyJob(job) : null;
        });
        lenient().when(jobMapper.findLatestByTenderId(anyLong())).thenAnswer(inv -> {
            Long tenderId = inv.getArgument(0);
            return jobStore.values().stream()
                    .filter(j -> tenderId.equals(j.getTenderId()))
                    .max(Comparator.comparing(BatchReviewJob::getCreatedAt))
                    .map(this::copyJob)
                    .orElse(null);
        });
        lenient().when(jobMapper.markRunningConditionally(anyString(), any(LocalDateTime.class))).thenAnswer(inv -> {
            String jobId = inv.getArgument(0);
            LocalDateTime now = inv.getArgument(1);
            BatchReviewJob job = jobStore.get(jobId);
            if (job != null && "PENDING".equals(job.getStatus())) {
                synchronized (job) {
                    if ("PENDING".equals(job.getStatus())) {
                        job.setStatus("RUNNING");
                        job.setUpdatedAt(now);
                        return 1;
                    }
                }
            }
            return 0;
        });
        lenient().when(jobMapper.refreshCounts(anyString(), anyInt(), anyInt(), any(LocalDateTime.class)))
                .thenAnswer(inv -> {
                    String jobId = inv.getArgument(0);
                    int completed = inv.getArgument(1);
                    int failed = inv.getArgument(2);
                    LocalDateTime now = inv.getArgument(3);
                    BatchReviewJob job = jobStore.get(jobId);
                    if (job != null) {
                        synchronized (job) {
                            job.setCompletedItems(completed);
                            job.setFailedItems(failed);
                            job.setUpdatedAt(now);
                            return 1;
                        }
                    }
                    return 0;
                });
        lenient().when(jobMapper.markConvergingConditionally(anyString(), any(LocalDateTime.class)))
                .thenAnswer(inv -> {
                    String jobId = inv.getArgument(0);
                    LocalDateTime now = inv.getArgument(1);
                    BatchReviewJob job = jobStore.get(jobId);
                    if (job != null) {
                        synchronized (job) {
                            if ("PENDING".equals(job.getStatus()) || "RUNNING".equals(job.getStatus())) {
                                job.setStatus("CONVERGING");
                                job.setUpdatedAt(now);
                                return 1;
                            }
                        }
                    }
                    return 0;
                });
        lenient().when(jobMapper.reopenJobForRetry(anyString(), any(LocalDateTime.class))).thenAnswer(inv -> {
            String jobId = inv.getArgument(0);
            LocalDateTime now = inv.getArgument(1);
            BatchReviewJob job = jobStore.get(jobId);
            if (job != null) {
                synchronized (job) {
                    job.setStatus("RUNNING");
                    job.setErrorMessage(null);
                    job.setUpdatedAt(now);
                    return 1;
                }
            }
            return 0;
        });
        lenient().when(jobMapper.completeJob(anyString(), anyString(), any(), any(), any(), any(LocalDateTime.class)))
                .thenAnswer(inv -> {
                    String jobId = inv.getArgument(0);
                    String status = inv.getArgument(1);
                    String collusionTaskId = inv.getArgument(2);
                    String collusionStatus = inv.getArgument(3);
                    String errorMsg = inv.getArgument(4);
                    LocalDateTime now = inv.getArgument(5);
                    BatchReviewJob job = jobStore.get(jobId);
                    if (job != null) {
                        synchronized (job) {
                            job.setStatus(status);
                            if (collusionTaskId != null) {
                                job.setCollusionTaskId(collusionTaskId);
                            }
                            job.setCollusionStatus(collusionStatus);
                            job.setErrorMessage(errorMsg);
                            job.setUpdatedAt(now);
                            return 1;
                        }
                    }
                    return 0;
                });

        lenient().when(itemMapper.insert(any(BatchReviewItem.class))).thenAnswer(inv -> {
            BatchReviewItem item = inv.getArgument(0);
            if (item.getId() == null) {
                item.setId(itemSeq.incrementAndGet());
            }
            itemStore.put(item.getId(), copyItem(item));
            return 1;
        });
        lenient().when(itemMapper.selectById(anyLong())).thenAnswer(inv -> {
            BatchReviewItem it = itemStore.get(inv.getArgument(0));
            return it != null ? copyItem(it) : null;
        });
        lenient().when(itemMapper.findByJobId(anyString())).thenAnswer(inv -> {
            String jobId = inv.getArgument(0);
            return itemStore.values().stream()
                    .filter(it -> jobId.equals(it.getJobId()))
                    .sorted(Comparator.comparing(BatchReviewItem::getId))
                    .map(this::copyItem)
                    .toList();
        });
        lenient().when(itemMapper.claimItemConditionally(anyLong(), any(LocalDateTime.class))).thenAnswer(inv -> {
            Long id = inv.getArgument(0);
            LocalDateTime now = inv.getArgument(1);
            BatchReviewItem item = itemStore.get(id);
            if (item != null) {
                synchronized (item) {
                    if ("PENDING".equals(item.getStatus()) || "FAILED".equals(item.getStatus())) {
                        item.setStatus("RUNNING");
                        item.setAttemptCount((item.getAttemptCount() == null ? 0 : item.getAttemptCount()) + 1);
                        item.setLastHeartbeatAt(now);
                        item.setUpdatedAt(now);
                        return 1;
                    }
                }
            }
            return 0;
        });
        lenient().when(itemMapper.reclaimRunningItemConditionally(anyLong(), any(LocalDateTime.class)))
                .thenAnswer(inv -> {
                    Long id = inv.getArgument(0);
                    LocalDateTime now = inv.getArgument(1);
                    BatchReviewItem item = itemStore.get(id);
                    if (item != null) {
                        synchronized (item) {
                            int attempts = item.getAttemptCount() == null ? 0 : item.getAttemptCount();
                            int max = item.getMaxAttempts() == null ? 3 : item.getMaxAttempts();
                            if ("RUNNING".equals(item.getStatus()) && attempts < max) {
                                item.setAttemptCount(attempts + 1);
                                item.setLastHeartbeatAt(now);
                                item.setUpdatedAt(now);
                                return 1;
                            }
                        }
                    }
                    return 0;
                });
        lenient().when(itemMapper.completeItemConditionally(anyLong(), any(LocalDateTime.class))).thenAnswer(inv -> {
            Long id = inv.getArgument(0);
            LocalDateTime now = inv.getArgument(1);
            BatchReviewItem item = itemStore.get(id);
            if (item != null) {
                synchronized (item) {
                    if ("RUNNING".equals(item.getStatus())) {
                        item.setStatus("COMPLETED");
                        item.setErrorMessage(null);
                        item.setLastHeartbeatAt(now);
                        item.setUpdatedAt(now);
                        return 1;
                    }
                }
            }
            return 0;
        });
        lenient().when(itemMapper.failOrDeadLetterItemConditionally(
                        anyLong(), anyString(), any(), any(LocalDateTime.class)))
                .thenAnswer(inv -> {
                    Long id = inv.getArgument(0);
                    String status = inv.getArgument(1);
                    String errorMsg = inv.getArgument(2);
                    LocalDateTime now = inv.getArgument(3);
                    BatchReviewItem item = itemStore.get(id);
                    if (item != null) {
                        synchronized (item) {
                            if ("RUNNING".equals(item.getStatus())) {
                                item.setStatus(status);
                                item.setErrorMessage(errorMsg);
                                item.setLastHeartbeatAt(now);
                                item.setUpdatedAt(now);
                                return 1;
                            }
                        }
                    }
                    return 0;
                });
        lenient().when(itemMapper.resetDeadLetterForRetry(anyLong(), anyString(), any(LocalDateTime.class)))
                .thenAnswer(inv -> {
                    Long id = inv.getArgument(0);
                    String jobId = inv.getArgument(1);
                    LocalDateTime now = inv.getArgument(2);
                    BatchReviewItem item = itemStore.get(id);
                    if (item != null) {
                        synchronized (item) {
                            if (jobId.equals(item.getJobId())
                                    && ("DEAD_LETTER".equals(item.getStatus()) || "FAILED".equals(item.getStatus()))) {
                                item.setStatus("PENDING");
                                item.setAttemptCount(0);
                                item.setErrorMessage(null);
                                item.setLastHeartbeatAt(null);
                                item.setUpdatedAt(now);
                                return 1;
                            }
                        }
                    }
                    return 0;
                });
        lenient().when(itemMapper.findStaleRunningItems(any(LocalDateTime.class))).thenAnswer(inv -> {
            LocalDateTime cutoff = inv.getArgument(0);
            return itemStore.values().stream()
                    .filter(it -> "RUNNING".equals(it.getStatus())
                            && it.getLastHeartbeatAt() != null
                            && it.getLastHeartbeatAt().isBefore(cutoff))
                    .map(this::copyItem)
                    .toList();
        });
        lenient().when(itemMapper.updateStreamMessageId(anyLong(), anyString(), any(LocalDateTime.class)))
                .thenAnswer(inv -> {
                    Long id = inv.getArgument(0);
                    String msgId = inv.getArgument(1);
                    LocalDateTime now = inv.getArgument(2);
                    BatchReviewItem item = itemStore.get(id);
                    if (item != null) {
                        synchronized (item) {
                            item.setStreamMessageId(msgId);
                            item.setUpdatedAt(now);
                            return 1;
                        }
                    }
                    return 0;
                });
        lenient().when(itemMapper.countDeadLetterItems()).thenAnswer(inv ->
                itemStore.values().stream()
                        .filter(it -> "DEAD_LETTER".equals(it.getStatus()))
                        .count());
    }

    @Test
    void fanOut10Items_runsInParallelAndConvergesCollusionOnce() throws Exception {
        List<Bid> bids = new ArrayList<>();
        List<BidVO> vos = new ArrayList<>();
        for (long i = 1; i <= 10; i++) {
            Bid b = new Bid();
            b.setId(i);
            b.setTenderProjectId(100L);
            bids.add(b);
            BidVO vo = new BidVO();
            vo.setId(i);
            vo.setManufacturerName("厂家-" + i);
            vos.add(vo);
        }
        when(bidMapper.selectList(any())).thenReturn(bids);
        when(bidMapper.selectBidVOList(100L)).thenReturn(vos);

        when(bidComplianceService.runComplianceCheck(anyLong(), isNull())).thenAnswer(inv -> {
            Thread.sleep(90L);
            BidComplianceReport report = new BidComplianceReport();
            report.setBidId(inv.getArgument(0));
            report.setOverallStatus("PASS");
            return report;
        });
        when(collusionService.startAsyncCollusion(eq(100L), isNull())).thenReturn("collusion-task-001");

        long startMs = System.currentTimeMillis();
        Map<String, Object> created = orchestratorService.startBatchReview(100L, 5);
        String jobId = (String) created.get("job_id");

        BatchReviewJob finished = waitForJobStatus(jobId, "COMPLETED", 4000L);
        long elapsedMs = System.currentTimeMillis() - startMs;

        assertEquals("COMPLETED", finished.getStatus());
        assertEquals(10, finished.getTotalItems());
        assertEquals(10, finished.getCompletedItems());
        assertEquals(0, finished.getFailedItems());
        assertEquals("collusion-task-001", finished.getCollusionTaskId());
        assertTrue(elapsedMs < 650L, "10 条子任务(每条90ms, 并发5)应明显低于串行900ms, 实际耗时=" + elapsedMs + "ms");
        verify(collusionService, times(1)).startAsyncCollusion(100L, null);
    }

    @Test
    void duplicateMessage_isIdempotentlySkipped() {
        BatchReviewJob job = new BatchReviewJob();
        job.setJobId("job-dup-1");
        job.setTenderId(100L);
        job.setStatus("COMPLETED");
        job.setTotalItems(1);
        job.setCompletedItems(1);
        job.setFailedItems(0);
        job.setCreatedAt(LocalDateTime.now());
        job.setUpdatedAt(LocalDateTime.now());
        jobStore.put(job.getJobId(), job);

        BatchReviewItem item = new BatchReviewItem();
        item.setId(501L);
        item.setJobId("job-dup-1");
        item.setTenderId(100L);
        item.setBidId(11L);
        item.setStatus("COMPLETED");
        item.setAttemptCount(1);
        item.setMaxAttempts(3);
        itemStore.put(item.getId(), item);

        orchestratorService.processItem(501L);
        orchestratorService.processItem(501L);

        verify(bidComplianceService, times(0)).runComplianceCheck(anyLong(), any());
        assertEquals("COMPLETED", itemStore.get(501L).getStatus());
        assertEquals(1, itemStore.get(501L).getAttemptCount());
    }

    @Test
    void staleRunningItem_isRecoveredAndConverged() throws Exception {
        BatchReviewJob job = new BatchReviewJob();
        job.setJobId("job-stale-1");
        job.setTenderId(100L);
        job.setStatus("RUNNING");
        job.setTotalItems(1);
        job.setCompletedItems(0);
        job.setFailedItems(0);
        job.setCreatedAt(LocalDateTime.now().minusMinutes(10));
        job.setUpdatedAt(LocalDateTime.now().minusMinutes(10));
        jobStore.put(job.getJobId(), job);

        BatchReviewItem staleItem = new BatchReviewItem();
        staleItem.setId(601L);
        staleItem.setJobId("job-stale-1");
        staleItem.setTenderId(100L);
        staleItem.setBidId(21L);
        staleItem.setStatus("RUNNING");
        staleItem.setAttemptCount(1);
        staleItem.setMaxAttempts(3);
        staleItem.setLastHeartbeatAt(LocalDateTime.now().minusMinutes(5));
        itemStore.put(staleItem.getId(), staleItem);

        when(bidComplianceService.runComplianceCheck(21L, null)).thenReturn(new BidComplianceReport());
        when(collusionService.startAsyncCollusion(100L, null)).thenReturn("collusion-recovered-01");

        int recovered = orchestratorService.recoverStaleItems();
        assertEquals(1, recovered);

        BatchReviewJob finished = waitForJobStatus("job-stale-1", "COMPLETED", 3000L);
        assertEquals("COMPLETED", finished.getStatus());
        assertEquals("collusion-recovered-01", finished.getCollusionTaskId());
        assertEquals("COMPLETED", itemStore.get(601L).getStatus());
        assertEquals(2, itemStore.get(601L).getAttemptCount());
        verify(collusionService, times(1)).startAsyncCollusion(100L, null);
    }

    @Test
    void exceedingMaxAttempts_entersDeadLetterAndCanBeManuallyRetried() throws Exception {
        Bid bid = new Bid();
        bid.setId(31L);
        bid.setTenderProjectId(100L);
        BidVO vo = new BidVO();
        vo.setId(31L);
        vo.setManufacturerName("故障测试厂家");
        when(bidMapper.selectList(any())).thenReturn(List.of(bid));
        when(bidMapper.selectBidVOList(100L)).thenReturn(List.of(vo));

        AtomicInteger callCount = new AtomicInteger(0);
        when(bidComplianceService.runComplianceCheck(31L, null)).thenAnswer(inv -> {
            int n = callCount.incrementAndGet();
            if (n <= 3) {
                throw new RuntimeException("模拟下游超时 #" + n);
            }
            return new BidComplianceReport();
        });
        when(collusionService.startAsyncCollusion(100L, null)).thenReturn("collusion-after-retry");

        Map<String, Object> created = orchestratorService.startBatchReview(100L, 1);
        String jobId = (String) created.get("job_id");

        BatchReviewJob partial = waitForJobStatus(jobId, "PARTIAL_FAILED", 3000L);
        assertEquals("PARTIAL_FAILED", partial.getStatus());
        assertEquals(0, partial.getCompletedItems());
        assertEquals(1, partial.getFailedItems());
        verify(collusionService, times(0)).startAsyncCollusion(anyLong(), any());

        List<BatchReviewItem> items = itemStore.values().stream()
                .filter(it -> jobId.equals(it.getJobId()))
                .toList();
        assertEquals(1, items.size());
        BatchReviewItem dlItem = items.get(0);
        assertEquals("DEAD_LETTER", dlItem.getStatus());
        assertEquals(3, dlItem.getAttemptCount());
        assertFalse(streamDispatcher.getLocalDeadLetters().isEmpty());
        assertEquals(1.0, meterRegistry.counter("bidding_batch_review_dead_letter_total").count());
        assertEquals(1.0, meterRegistry.get("bidding_batch_review_dead_letter_current").gauge().value());

        // 手动重试死信子项并推动整单完成汇合
        orchestratorService.retryItem(jobId, dlItem.getId());
        BatchReviewJob completed = waitForJobStatus(jobId, "COMPLETED", 3000L);
        assertEquals("COMPLETED", completed.getStatus());
        assertEquals(1, completed.getCompletedItems());
        assertEquals(0, completed.getFailedItems());
        assertEquals("collusion-after-retry", completed.getCollusionTaskId());
        assertEquals("COMPLETED", itemStore.get(dlItem.getId()).getStatus());
        assertEquals(0.0, meterRegistry.get("bidding_batch_review_dead_letter_current").gauge().value());
        verify(collusionService, times(1)).startAsyncCollusion(100L, null);
    }

    private BatchReviewJob waitForJobStatus(String jobId, String expectedStatus, long timeoutMs)
            throws InterruptedException {
        long deadline = System.currentTimeMillis() + timeoutMs;
        while (System.currentTimeMillis() < deadline) {
            BatchReviewJob job = jobStore.get(jobId);
            if (job != null && expectedStatus.equals(job.getStatus())) {
                return copyJob(job);
            }
            Thread.sleep(20L);
        }
        BatchReviewJob last = jobStore.get(jobId);
        throw new AssertionError("等待任务状态超时 jobId=" + jobId
                + " expected=" + expectedStatus
                + " actual=" + (last != null ? last.getStatus() : "null"));
    }

    private BatchReviewJob copyJob(BatchReviewJob src) {
        BatchReviewJob c = new BatchReviewJob();
        c.setJobId(src.getJobId());
        c.setTenderId(src.getTenderId());
        c.setOwnerUserId(src.getOwnerUserId());
        c.setStatus(src.getStatus());
        c.setTotalItems(src.getTotalItems());
        c.setCompletedItems(src.getCompletedItems());
        c.setFailedItems(src.getFailedItems());
        c.setCollusionTaskId(src.getCollusionTaskId());
        c.setCollusionStatus(src.getCollusionStatus());
        c.setErrorMessage(src.getErrorMessage());
        c.setCreatedAt(src.getCreatedAt());
        c.setUpdatedAt(src.getUpdatedAt());
        return c;
    }

    private BatchReviewItem copyItem(BatchReviewItem src) {
        BatchReviewItem c = new BatchReviewItem();
        c.setId(src.getId());
        c.setJobId(src.getJobId());
        c.setTenderId(src.getTenderId());
        c.setBidId(src.getBidId());
        c.setBidderName(src.getBidderName());
        c.setStatus(src.getStatus());
        c.setAttemptCount(src.getAttemptCount());
        c.setMaxAttempts(src.getMaxAttempts());
        c.setStreamMessageId(src.getStreamMessageId());
        c.setErrorMessage(src.getErrorMessage());
        c.setLastHeartbeatAt(src.getLastHeartbeatAt());
        c.setCreatedAt(src.getCreatedAt());
        c.setUpdatedAt(src.getUpdatedAt());
        return c;
    }
}
