package com.bidding.service;

import com.bidding.entity.AsyncTask;
import com.bidding.entity.Bid;
import com.bidding.mapper.AsyncTaskMapper;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.PropertyNamingStrategies;
import com.fasterxml.jackson.datatype.jsr310.JavaTimeModule;
import io.micrometer.core.instrument.MeterRegistry;
import io.micrometer.core.instrument.simple.SimpleMeterRegistry;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.mockito.ArgumentCaptor;
import org.mockito.Mock;
import org.mockito.junit.jupiter.MockitoExtension;
import org.springframework.beans.factory.ObjectProvider;
import org.springframework.dao.DuplicateKeyException;
import org.springframework.test.util.ReflectionTestUtils;

import java.math.BigDecimal;
import java.time.LocalDateTime;
import java.util.List;
import java.util.Map;

import static org.junit.jupiter.api.Assertions.assertDoesNotThrow;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotEquals;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertSame;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyInt;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.ArgumentMatchers.isNull;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

@ExtendWith(MockitoExtension.class)
class AsyncTaskServiceTest {

    @Mock
    private AsyncTaskMapper asyncTaskMapper;

    private ObjectMapper objectMapper;
    private AsyncTaskService asyncTaskService;

    @BeforeEach
    void setUp() {
        objectMapper = new ObjectMapper();
        objectMapper.registerModule(new JavaTimeModule());
        objectMapper.setPropertyNamingStrategy(PropertyNamingStrategies.SNAKE_CASE);
        asyncTaskService = new AsyncTaskService(asyncTaskMapper, objectMapper);
        ReflectionTestUtils.setField(asyncTaskService, "leaseSeconds", 300L);
    }

    @Test
    void createTask_setsDefaultLeaseAndAttemptCount() {
        LocalDateTime before = LocalDateTime.now();
        AsyncTask task = asyncTaskService.createTask(
                "EVALUATION_REPORT", "初始化评标任务", 21L, 100L, AsyncTaskService.SCOPE_TENDER_ONLY);

        ArgumentCaptor<AsyncTask> captor = ArgumentCaptor.forClass(AsyncTask.class);
        verify(asyncTaskMapper).insert(captor.capture());
        AsyncTask inserted = captor.getValue();

        assertEquals("PENDING", inserted.getStatus());
        assertEquals(0, inserted.getProgress());
        assertEquals(1, inserted.getAttemptCount());
        assertNotNull(inserted.getLeaseUntil());
        assertTrue(inserted.getLeaseUntil().isAfter(before.plusSeconds(290)));
        assertNull(inserted.getIdempotencyKey());
        assertFalse(task.isReused());
    }

    @Test
    void createOrReuseIdempotentTask_reusesActiveTaskWhenFound() {
        AsyncTask active = new AsyncTask();
        active.setTaskId("active-task-001");
        active.setStatus("RUNNING");
        active.setIdempotencyKey("idem-key-1");

        when(asyncTaskMapper.findActiveByIdempotencyKey("idem-key-1")).thenReturn(active);

        AsyncTask result = asyncTaskService.createOrReuseIdempotentTask(
                "EVALUATION_REPORT", "init", 21L, 100L, AsyncTaskService.SCOPE_TENDER_ONLY, "idem-key-1");

        assertSame(active, result);
        assertTrue(result.isReused());
        verify(asyncTaskMapper, never()).insert(any(AsyncTask.class));
    }

    @Test
    void createOrReuseIdempotentTask_recoversFromConcurrentDuplicateKeyException() {
        AsyncTask concurrent = new AsyncTask();
        concurrent.setTaskId("concurrent-task-002");
        concurrent.setStatus("PENDING");
        concurrent.setIdempotencyKey("idem-key-race");

        when(asyncTaskMapper.findActiveByIdempotencyKey("idem-key-race"))
                .thenReturn(null)
                .thenReturn(concurrent);
        when(asyncTaskMapper.insert(any(AsyncTask.class)))
                .thenThrow(new DuplicateKeyException("Duplicate entry for key uk_async_tasks_active_idem"));

        AsyncTask result = asyncTaskService.createOrReuseIdempotentTask(
                "COLLUSION_DETECTION", "init", 21L, 100L, AsyncTaskService.SCOPE_TENDER_ONLY, "idem-key-race");

        assertSame(concurrent, result);
        assertTrue(result.isReused());
        assertEquals("concurrent-task-002", result.getTaskId());
    }

    @Test
    void createOrReuseIdempotentTask_recoversWhenConcurrentWinnerAlreadyCompleted() {
        AsyncTask completed = new AsyncTask();
        completed.setTaskId("concurrent-done-003");
        completed.setStatus("COMPLETED");
        completed.setIdempotencyKey("idem-key-fast-done");

        when(asyncTaskMapper.findActiveByIdempotencyKey("idem-key-fast-done"))
                .thenReturn(null)
                .thenReturn(null);
        when(asyncTaskMapper.insert(any(AsyncTask.class)))
                .thenThrow(new DuplicateKeyException("Duplicate entry for key uk_async_tasks_active_idem"));
        when(asyncTaskMapper.findLatestByIdempotencyKey("idem-key-fast-done"))
                .thenReturn(completed);

        AsyncTask result = asyncTaskService.createOrReuseIdempotentTask(
                "EVALUATION_REPORT", "init", 21L, 100L, AsyncTaskService.SCOPE_TENDER_ONLY, "idem-key-fast-done");

        assertSame(completed, result);
        assertTrue(result.isReused());
        assertEquals("concurrent-done-003", result.getTaskId());
    }

    @Test
    void createOrReuseIdempotentTask_allowsRerunAfterTerminalTask() {
        // 终态任务不会被 findActiveByIdempotencyKey 返回（仅查 PENDING/RUNNING）
        when(asyncTaskMapper.findActiveByIdempotencyKey("idem-key-rerun")).thenReturn(null);

        AsyncTask result = asyncTaskService.createOrReuseIdempotentTask(
                "EVALUATION_REPORT", "re-run", 21L, 100L, AsyncTaskService.SCOPE_TENDER_ONLY, "idem-key-rerun");

        verify(asyncTaskMapper).insert(any(AsyncTask.class));
        assertFalse(result.isReused());
        assertEquals("idem-key-rerun", result.getIdempotencyKey());
        assertEquals("PENDING", result.getStatus());
        assertEquals(1, result.getAttemptCount());
    }

    @Test
    void updateProgress_ignoresZeroAffectedRowsWithoutThrowing_andClampsProgress() {
        when(asyncTaskMapper.updateProgressConditionally(
                eq("t-terminal"), eq(40), isNull(), any(LocalDateTime.class), any(LocalDateTime.class)))
                .thenReturn(0);

        // 模拟进度倒退或任务已进入 COMPLETED/FAILED（SQL 条件拦截返回 0 行）
        assertDoesNotThrow(() -> asyncTaskService.updateProgress("t-terminal", 40, "   "));

        verify(asyncTaskMapper).updateProgressConditionally(
                eq("t-terminal"), eq(40), isNull(), any(LocalDateTime.class), any(LocalDateTime.class));
        verify(asyncTaskMapper, never()).updateById(any(AsyncTask.class));

        // 验证边界钳制（150 -> 100, -5 -> 0）
        when(asyncTaskMapper.updateProgressConditionally(
                eq("t-clamp"), anyInt(), any(), any(LocalDateTime.class), any(LocalDateTime.class)))
                .thenReturn(1);
        asyncTaskService.updateProgress("t-clamp", 150, "完成中");
        verify(asyncTaskMapper).updateProgressConditionally(
                eq("t-clamp"), eq(100), eq("完成中"), any(LocalDateTime.class), any(LocalDateTime.class));
    }

    @Test
    void completeAndFailTask_ignoreZeroAffectedRowsOnAlreadyTerminalTask() {
        when(asyncTaskMapper.completeTaskConditionally(eq("t-done"), any(), any(LocalDateTime.class)))
                .thenReturn(0);
        when(asyncTaskMapper.failTaskConditionally(eq("t-done"), eq("late timeout"), any(LocalDateTime.class)))
                .thenReturn(0);

        assertDoesNotThrow(() -> asyncTaskService.completeTask("t-done", Map.of("ok", true)));
        assertDoesNotThrow(() -> asyncTaskService.failTask("t-done", "late timeout"));

        verify(asyncTaskMapper).completeTaskConditionally(eq("t-done"), any(), any(LocalDateTime.class));
        verify(asyncTaskMapper).failTaskConditionally(eq("t-done"), eq("late timeout"), any(LocalDateTime.class));
        verify(asyncTaskMapper, never()).updateById(any(AsyncTask.class));
    }

    @Test
    void reapStaleTasks_invokesMapperAndReturnsReapedCount() {
        when(asyncTaskMapper.reapExpiredTasks(any(LocalDateTime.class), any())).thenReturn(3);

        int count = asyncTaskService.reapStaleTasks();

        assertEquals(3, count);
        ArgumentCaptor<LocalDateTime> timeCaptor = ArgumentCaptor.forClass(LocalDateTime.class);
        ArgumentCaptor<String> reasonCaptor = ArgumentCaptor.forClass(String.class);
        verify(asyncTaskMapper).reapExpiredTasks(timeCaptor.capture(), reasonCaptor.capture());
        assertNotNull(timeCaptor.getValue());
        assertTrue(reasonCaptor.getValue().contains("租约"));
    }

    @Test
    void buildBidsIdempotencyKey_isOrderIndependentAndChangesWhenBidsChange() {
        Bid b1 = new Bid();
        b1.setId(10L);
        b1.setBidDocument("doc:101:a.pdf");
        b1.setTotalAmount(new BigDecimal("100000.00"));

        Bid b2 = new Bid();
        b2.setId(20L);
        b2.setBidDocument("doc:202:b.pdf");
        b2.setTotalAmount(new BigDecimal("200000"));

        String keyA = AsyncTaskService.buildBidsIdempotencyKey("EVALUATION_REPORT", 99L, List.of(b1, b2), null);
        String keyB = AsyncTaskService.buildBidsIdempotencyKey("EVALUATION_REPORT", 99L, List.of(b2, b1), null);
        assertEquals(64, keyA.length());
        assertEquals(keyA, keyB);

        // 更改投标报价或文档引用后幂等键必须变化
        b2.setTotalAmount(new BigDecimal("205000.00"));
        String keyChanged = AsyncTaskService.buildBidsIdempotencyKey("EVALUATION_REPORT", 99L, List.of(b1, b2), null);
        assertNotEquals(keyA, keyChanged);

        // 不同任务类型幂等键不同
        String collusionKey = AsyncTaskService.buildBidsIdempotencyKey("COLLUSION_DETECTION", 99L, List.of(b1, b2), null);
        assertNotEquals(keyChanged, collusionKey);
    }

    @Test
    void reapStaleTasks_incrementsMicrometerCounterWhenRegistryProvided() {
        SimpleMeterRegistry registry = new SimpleMeterRegistry();
        @SuppressWarnings("unchecked")
        ObjectProvider<MeterRegistry> provider = org.mockito.Mockito.mock(ObjectProvider.class);
        when(provider.getIfAvailable()).thenReturn(registry);

        AsyncTaskService meteredService = new AsyncTaskService(asyncTaskMapper, objectMapper, provider);
        when(asyncTaskMapper.reapExpiredTasks(any(LocalDateTime.class), any())).thenReturn(2);

        int count = meteredService.reapStaleTasks();
        assertEquals(2, count);
        assertEquals(2.0, registry.counter("bidding_async_tasks_reclaimed_total").count());
    }
}
