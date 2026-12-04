package com.bidding.service;

import com.bidding.common.BusinessException;
import com.bidding.common.ResultCode;
import com.bidding.entity.BatchReviewItem;
import lombok.extern.slf4j.Slf4j;
import org.springframework.beans.factory.ObjectProvider;
import org.springframework.beans.factory.annotation.Qualifier;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.context.SmartLifecycle;
import org.springframework.data.redis.connection.stream.Consumer;
import org.springframework.data.redis.connection.stream.MapRecord;
import org.springframework.data.redis.connection.stream.ReadOffset;
import org.springframework.data.redis.connection.stream.RecordId;
import org.springframework.data.redis.connection.stream.StreamOffset;
import org.springframework.data.redis.connection.stream.StreamReadOptions;
import org.springframework.data.redis.connection.stream.StreamRecords;
import org.springframework.data.redis.core.RedisCallback;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.scheduling.concurrent.ThreadPoolTaskExecutor;
import org.springframework.stereotype.Component;

import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.time.LocalDateTime;
import java.util.ArrayList;
import java.util.Collections;
import java.util.Deque;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import java.util.concurrent.BlockingQueue;
import java.util.concurrent.ConcurrentLinkedDeque;
import java.util.concurrent.LinkedBlockingQueue;
import java.util.concurrent.Semaphore;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicReference;

/**
 * 批量审查流投递器：
 * 1. 当 {@code app.redis.enabled=true} 且 Redis 可用时，基于 Redis Stream（XADD / XREADGROUP / XACK / XAUTOCLAIM / DLQ）实现分布式扇出与故障接管；
 * 2. 当 {@code app.redis.enabled=false}（本地默认或单测环境）时，无缝降级为有界内存队列 + {@code biddingTaskExecutor} 并行消费。
 */
@Slf4j
@Component
public class BatchReviewStreamDispatcher implements SmartLifecycle {

    public static final String STREAM_KEY = "bidding:stream:batch_review";
    public static final String DLQ_KEY = "bidding:stream:batch_review:dlq";
    public static final String GROUP_NAME = "batch-review-workers";

    private static final int LOCAL_QUEUE_CAPACITY = 1024;
    private static final int MAX_LOCAL_DLQ_SIZE = 500;
    private static final int MAX_CONCURRENCY = 16;

    public record WorkMessage(
            Long itemId,
            String jobId,
            Long tenderId,
            Long bidId,
            boolean reclaimed,
            String streamMessageId
    ) {
        public WorkMessage(Long itemId, String jobId, Long tenderId, Long bidId, boolean reclaimed) {
            this(itemId, jobId, tenderId, bidId, reclaimed, null);
        }
    }

    private final StringRedisTemplate redisTemplate;
    private final ThreadPoolTaskExecutor taskExecutor;
    private final boolean redisEnabled;
    private final String consumerName;

    private final BlockingQueue<WorkMessage> localQueue = new LinkedBlockingQueue<>(LOCAL_QUEUE_CAPACITY);
    private final Deque<Map<String, String>> localDlq = new ConcurrentLinkedDeque<>();
    private final AtomicInteger localDlqSize = new AtomicInteger(0);
    private final AtomicInteger activeLocalWorkers = new AtomicInteger(0);
    private final AtomicInteger targetConcurrency = new AtomicInteger(4);
    private final AtomicBoolean groupInitialized = new AtomicBoolean(false);
    private final AtomicBoolean running = new AtomicBoolean(false);
    private final AtomicReference<java.util.function.Consumer<WorkMessage>> handlerRef = new AtomicReference<>();

    private volatile Thread redisConsumerThread;

    public BatchReviewStreamDispatcher(
            ObjectProvider<StringRedisTemplate> redisProvider,
            @Qualifier("biddingTaskExecutor") ThreadPoolTaskExecutor taskExecutor,
            @Value("${app.redis.enabled:false}") boolean redisEnabled,
            @Value("${bidding.async.batch-concurrency:4}") int defaultConcurrency) {
        this.redisTemplate = redisProvider.getIfAvailable();
        this.taskExecutor = taskExecutor;
        this.redisEnabled = redisEnabled && this.redisTemplate != null;
        this.consumerName = "worker-" + UUID.randomUUID().toString().substring(0, 8);
        this.targetConcurrency.set(clampConcurrency(defaultConcurrency));
        log.info("BatchReviewStreamDispatcher 初始化完成 mode={} concurrency={}",
                this.redisEnabled ? "REDIS_STREAM" : "IN_MEMORY_EXECUTOR", this.targetConcurrency.get());
    }

    /** 注册实际执行子任务的处理器（由 Orchestrator 在初始化时注入，避免循环依赖）。 */
    public void registerHandler(java.util.function.Consumer<WorkMessage> handler) {
        this.handlerRef.set(handler);
    }

    public boolean isRedisMode() {
        return redisEnabled;
    }

    /** 批量扇出投递所有子任务。 */
    public Map<Long, String> dispatchAll(List<BatchReviewItem> items, Integer concurrency) {
        if (concurrency != null && concurrency > 0) {
            targetConcurrency.set(clampConcurrency(concurrency));
        }
        Map<Long, String> messageIds = new LinkedHashMap<>();
        if (items == null || items.isEmpty()) {
            return messageIds;
        }
        for (BatchReviewItem item : items) {
            String msgId = dispatchInternal(item, false);
            if (item.getId() != null && msgId != null) {
                messageIds.put(item.getId(), msgId);
            }
        }
        return messageIds;
    }

    /** 投递单条待执行/待重试子任务。 */
    public String dispatch(BatchReviewItem item) {
        return dispatchInternal(item, false);
    }

    /** 投递已被超时接管（reclaimRunningItemConditionally）的运行中子任务。 */
    public String dispatchReclaimed(BatchReviewItem item) {
        return dispatchInternal(item, true);
    }

    private String dispatchInternal(BatchReviewItem item, boolean reclaimed) {
        if (item == null || item.getId() == null) {
            return null;
        }
        if (redisEnabled) {
            try {
                ensureConsumerGroup();
                Map<String, String> body = new LinkedHashMap<>();
                body.put("item_id", String.valueOf(item.getId()));
                body.put("job_id", item.getJobId() != null ? item.getJobId() : "");
                body.put("tender_id", item.getTenderId() != null ? String.valueOf(item.getTenderId()) : "");
                body.put("bid_id", item.getBidId() != null ? String.valueOf(item.getBidId()) : "");
                body.put("reclaimed", String.valueOf(reclaimed));
                RecordId recordId = redisTemplate.opsForStream()
                        .add(StreamRecords.string(body).withStreamKey(STREAM_KEY));
                return recordId != null ? recordId.getValue() : null;
            } catch (Exception e) {
                log.warn("Redis Stream XADD 失败，降级本地有界队列 itemId={}: {}", item.getId(), e.getMessage());
            }
        }

        String localMsgId = "local-" + UUID.randomUUID().toString().replace("-", "").substring(0, 16);
        WorkMessage msg = new WorkMessage(
                item.getId(), item.getJobId(), item.getTenderId(), item.getBidId(), reclaimed, localMsgId);
        if (!localQueue.offer(msg)) {
            throw new BusinessException(ResultCode.TOO_MANY_REQUESTS, "批量审查任务队列已满，请稍后再试");
        }
        ensureLocalWorkers(targetConcurrency.get());
        return localMsgId;
    }

    /** 写入死信队列（Redis Stream DLQ + 有界内存镜像）。 */
    public String sendToDeadLetter(BatchReviewItem item, String reason) {
        Map<String, String> dlqPayload = new LinkedHashMap<>();
        dlqPayload.put("item_id", item != null && item.getId() != null ? String.valueOf(item.getId()) : "");
        dlqPayload.put("job_id", item != null && item.getJobId() != null ? item.getJobId() : "");
        dlqPayload.put("tender_id", item != null && item.getTenderId() != null ? String.valueOf(item.getTenderId()) : "");
        dlqPayload.put("bid_id", item != null && item.getBidId() != null ? String.valueOf(item.getBidId()) : "");
        dlqPayload.put("reason", reason != null ? reason : "exceeded max attempts");
        dlqPayload.put("dead_letter_at", LocalDateTime.now().toString());

        localDlq.addLast(dlqPayload);
        if (localDlqSize.incrementAndGet() > MAX_LOCAL_DLQ_SIZE) {
            if (localDlq.pollFirst() != null) {
                localDlqSize.decrementAndGet();
            }
        }

        if (redisEnabled) {
            try {
                RecordId recordId = redisTemplate.opsForStream()
                        .add(StreamRecords.string(dlqPayload).withStreamKey(DLQ_KEY));
                return recordId != null ? recordId.getValue() : null;
            } catch (Exception e) {
                log.warn("写入 Redis Stream DLQ 失败 itemId={}: {}",
                        item != null ? item.getId() : null, e.getMessage());
            }
        }
        return "local-dlq-" + dlqPayload.get("item_id");
    }

    public List<Map<String, String>> getLocalDeadLetters() {
        return List.copyOf(localDlq);
    }

    /** 确保 Redis Stream Consumer Group 存在（幂等忽略 BUSYGROUP）。 */
    public void ensureConsumerGroup() {
        if (!redisEnabled || groupInitialized.get()) {
            return;
        }
        try {
            redisTemplate.execute((RedisCallback<Object>) connection -> connection.execute(
                    "XGROUP",
                    "CREATE".getBytes(StandardCharsets.UTF_8),
                    STREAM_KEY.getBytes(StandardCharsets.UTF_8),
                    GROUP_NAME.getBytes(StandardCharsets.UTF_8),
                    "0-0".getBytes(StandardCharsets.UTF_8),
                    "MKSTREAM".getBytes(StandardCharsets.UTF_8)
            ));
            groupInitialized.set(true);
        } catch (Exception e) {
            String msg = e.getMessage() != null ? e.getMessage() : "";
            if (msg.contains("BUSYGROUP")) {
                groupInitialized.set(true);
            } else {
                log.warn("创建 Redis Stream Consumer Group 异常: {}", msg);
            }
        }
    }

    /**
     * 使用原生 Redis XAUTOCLAIM 认领挂起超时的 Pending 消息并重新投递消费。
     */
    @SuppressWarnings("unchecked")
    public int reclaimPendingMessages(long minIdleMillis, int count) {
        if (!redisEnabled) {
            return 0;
        }
        ensureConsumerGroup();
        try {
            List<Object> raw = redisTemplate.execute((RedisCallback<List<Object>>) connection -> {
                Object res = connection.execute(
                        "XAUTOCLAIM",
                        STREAM_KEY.getBytes(StandardCharsets.UTF_8),
                        GROUP_NAME.getBytes(StandardCharsets.UTF_8),
                        consumerName.getBytes(StandardCharsets.UTF_8),
                        String.valueOf(Math.max(1000L, minIdleMillis)).getBytes(StandardCharsets.UTF_8),
                        "0-0".getBytes(StandardCharsets.UTF_8),
                        "COUNT".getBytes(StandardCharsets.UTF_8),
                        String.valueOf(Math.max(1, count)).getBytes(StandardCharsets.UTF_8)
                );
                return res instanceof List<?> list ? (List<Object>) list : Collections.emptyList();
            });
            if (raw == null || raw.size() < 2 || !(raw.get(1) instanceof List<?> entries)) {
                return 0;
            }
            int reclaimedCount = 0;
            for (Object entryObj : entries) {
                if (!(entryObj instanceof List<?> entry) || entry.size() < 2) {
                    continue;
                }
                String recordId = decodeRedisStr(entry.get(0));
                Map<String, String> fields = decodeFieldList(entry.get(1));
                Long itemId = parseLong(fields.get("item_id"));
                if (itemId == null) {
                    ackRecord(recordId);
                    continue;
                }
                WorkMessage msg = new WorkMessage(
                        itemId,
                        fields.get("job_id"),
                        parseLong(fields.get("tender_id")),
                        parseLong(fields.get("bid_id")),
                        true,
                        recordId
                );
                reclaimedCount++;
                submitRedisRecord(recordId, msg);
            }
            if (reclaimedCount > 0) {
                log.info("XAUTOCLAIM 认领挂起消息 count={}", reclaimedCount);
            }
            return reclaimedCount;
        } catch (Exception e) {
            log.warn("Redis XAUTOCLAIM 执行失败: {}", e.getMessage());
            return 0;
        }
    }

    private void ensureLocalWorkers(int concurrency) {
        int desired = clampConcurrency(concurrency);
        while (true) {
            int current = activeLocalWorkers.get();
            if (current >= desired || localQueue.isEmpty()) {
                return;
            }
            if (activeLocalWorkers.compareAndSet(current, current + 1)) {
                taskExecutor.execute(this::runLocalWorkerLoop);
            }
        }
    }

    private void runLocalWorkerLoop() {
        try {
            while (true) {
                WorkMessage msg = localQueue.poll(50, TimeUnit.MILLISECONDS);
                if (msg == null) {
                    break;
                }
                invokeHandler(msg);
            }
        } catch (InterruptedException ie) {
            Thread.currentThread().interrupt();
        } finally {
            activeLocalWorkers.decrementAndGet();
            if (!localQueue.isEmpty()) {
                ensureLocalWorkers(targetConcurrency.get());
            }
        }
    }

    private void invokeHandler(WorkMessage msg) {
        java.util.function.Consumer<WorkMessage> handler = handlerRef.get();
        if (handler == null) {
            log.warn("未注册 BatchReviewStreamDispatcher 处理器，忽略消息 itemId={}", msg.itemId());
            return;
        }
        try {
            handler.accept(msg);
        } catch (Exception e) {
            log.error("处理批量审查子任务异常 itemId={}", msg.itemId(), e);
        }
    }

    private void runRedisConsumerLoop() {
        Semaphore permits = new Semaphore(targetConcurrency.get());
        while (running.get() && !Thread.currentThread().isInterrupted()) {
            try {
                if (handlerRef.get() == null) {
                    Thread.sleep(200L);
                    continue;
                }
                ensureConsumerGroup();
                @SuppressWarnings("unchecked")
                List<MapRecord<String, Object, Object>> records = redisTemplate.opsForStream().read(
                        Consumer.from(GROUP_NAME, consumerName),
                        StreamReadOptions.empty().count(targetConcurrency.get()).block(Duration.ofSeconds(1)),
                        StreamOffset.create(STREAM_KEY, ReadOffset.lastConsumed())
                );
                if (records == null || records.isEmpty()) {
                    continue;
                }
                for (MapRecord<String, Object, Object> record : records) {
                    String recordId = record.getId().getValue();
                    Map<Object, Object> raw = record.getValue();
                    Long itemId = parseLong(raw.get("item_id"));
                    if (itemId == null) {
                        ackRecord(recordId);
                        continue;
                    }
                    WorkMessage msg = new WorkMessage(
                            itemId,
                            raw.get("job_id") != null ? String.valueOf(raw.get("job_id")) : null,
                            parseLong(raw.get("tender_id")),
                            parseLong(raw.get("bid_id")),
                            Boolean.parseBoolean(String.valueOf(raw.getOrDefault("reclaimed", "false"))),
                            recordId
                    );
                    permits.acquire();
                    try {
                        taskExecutor.execute(() -> {
                            try {
                                invokeHandler(msg);
                                ackRecord(recordId);
                            } finally {
                                permits.release();
                            }
                        });
                    } catch (Exception submitEx) {
                        permits.release();
                        log.warn("提交 Redis Stream 消息至线程池失败 recordId={}: {}", recordId, submitEx.getMessage());
                    }
                }
            } catch (InterruptedException ie) {
                Thread.currentThread().interrupt();
                break;
            } catch (Exception e) {
                log.warn("Redis Stream 消费循环异常，稍后重试: {}", e.getMessage());
                try {
                    Thread.sleep(1000L);
                } catch (InterruptedException ie) {
                    Thread.currentThread().interrupt();
                    break;
                }
            }
        }
    }

    private void submitRedisRecord(String recordId, WorkMessage msg) {
        taskExecutor.execute(() -> {
            try {
                invokeHandler(msg);
                ackRecord(recordId);
            } catch (Exception e) {
                log.warn("处理认领消息异常 recordId={}: {}", recordId, e.getMessage());
            }
        });
    }

    private void ackRecord(String recordId) {
        if (!redisEnabled || recordId == null || recordId.isBlank()) {
            return;
        }
        try {
            redisTemplate.opsForStream().acknowledge(STREAM_KEY, GROUP_NAME, recordId);
        } catch (Exception e) {
            log.warn("Redis XACK 失败 recordId={}: {}", recordId, e.getMessage());
        }
    }

    @Override
    public void start() {
        if (!running.compareAndSet(false, true)) {
            return;
        }
        if (redisEnabled) {
            Thread t = new Thread(this::runRedisConsumerLoop, "batch-review-redis-consumer");
            t.setDaemon(true);
            t.start();
            this.redisConsumerThread = t;
        }
    }

    @Override
    public void stop() {
        running.set(false);
        Thread t = this.redisConsumerThread;
        if (t != null) {
            t.interrupt();
        }
    }

    @Override
    public boolean isRunning() {
        return running.get();
    }

    @Override
    public boolean isAutoStartup() {
        return redisEnabled;
    }

    private static int clampConcurrency(int concurrency) {
        return Math.min(Math.max(concurrency, 1), MAX_CONCURRENCY);
    }

    private static String decodeRedisStr(Object obj) {
        if (obj == null) {
            return null;
        }
        if (obj instanceof byte[] bytes) {
            return new String(bytes, StandardCharsets.UTF_8);
        }
        return String.valueOf(obj);
    }

    private static Map<String, String> decodeFieldList(Object rawFields) {
        Map<String, String> map = new LinkedHashMap<>();
        if (rawFields instanceof List<?> kv) {
            for (int i = 0; i + 1 < kv.size(); i += 2) {
                String k = decodeRedisStr(kv.get(i));
                String v = decodeRedisStr(kv.get(i + 1));
                if (k != null) {
                    map.put(k, v);
                }
            }
        }
        return map;
    }

    private static Long parseLong(Object val) {
        if (val instanceof Number n) {
            return n.longValue();
        }
        if (val != null) {
            try {
                return Long.parseLong(String.valueOf(val).trim());
            } catch (NumberFormatException ignored) {
                return null;
            }
        }
        return null;
    }
}
