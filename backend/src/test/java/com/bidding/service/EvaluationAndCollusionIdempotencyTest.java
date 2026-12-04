package com.bidding.service;

import com.bidding.config.RagClientConfig;
import com.bidding.entity.AsyncTask;
import com.bidding.entity.Bid;
import com.bidding.entity.TenderProject;
import com.bidding.mapper.AsyncTaskMapper;
import com.bidding.mapper.BidComplianceReportMapper;
import com.bidding.mapper.BidMapper;
import com.bidding.mapper.TenderCollusionReportMapper;
import com.bidding.mapper.TenderDocumentMapper;
import com.bidding.mapper.TenderEvaluationReportMapper;
import com.bidding.mapper.TenderProjectMapper;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.PropertyNamingStrategies;
import com.fasterxml.jackson.datatype.jsr310.JavaTimeModule;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.mockito.ArgumentCaptor;
import org.mockito.Mock;
import org.mockito.junit.jupiter.MockitoExtension;
import org.springframework.scheduling.concurrent.ThreadPoolTaskExecutor;

import java.math.BigDecimal;
import java.net.http.HttpClient;
import java.util.List;
import java.util.Map;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.Mockito.lenient;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.times;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

@ExtendWith(MockitoExtension.class)
class EvaluationAndCollusionIdempotencyTest {

    @Mock
    private TenderProjectMapper tenderProjectMapper;

    @Mock
    private BidMapper bidMapper;

    @Mock
    private BidComplianceReportMapper bidComplianceReportMapper;

    @Mock
    private TenderEvaluationReportMapper tenderEvaluationReportMapper;

    @Mock
    private TenderDocumentMapper tenderDocumentMapper;

    @Mock
    private TenderCollusionReportMapper collusionReportMapper;

    @Mock
    private AsyncTaskMapper asyncTaskMapper;

    @Mock
    private RagClientConfig ragClientConfig;

    @Mock
    private HttpClient httpClient;

    private ThreadPoolTaskExecutor taskExecutor;
    private AsyncTaskService asyncTaskService;
    private EvaluationService evaluationService;
    private CollusionService collusionService;

    private TenderProject sampleProject;
    private List<Bid> sampleBids;

    @BeforeEach
    void setUp() {
        ObjectMapper objectMapper = new ObjectMapper();
        objectMapper.registerModule(new JavaTimeModule());
        objectMapper.setPropertyNamingStrategy(PropertyNamingStrategies.SNAKE_CASE);

        // Mock ThreadPoolTaskExecutor 直接验证是否提交异步计算，避免后台线程与 Mockito 桩交错
        taskExecutor = mock(ThreadPoolTaskExecutor.class);
        asyncTaskService = new AsyncTaskService(asyncTaskMapper, objectMapper);

        evaluationService = new EvaluationService(
                tenderProjectMapper,
                bidMapper,
                bidComplianceReportMapper,
                tenderEvaluationReportMapper,
                asyncTaskService,
                ragClientConfig,
                httpClient,
                objectMapper,
                taskExecutor
        );

        collusionService = new CollusionService(
                tenderProjectMapper,
                bidMapper,
                tenderDocumentMapper,
                collusionReportMapper,
                asyncTaskService,
                ragClientConfig,
                httpClient,
                objectMapper,
                taskExecutor
        );

        sampleProject = new TenderProject();
        sampleProject.setId(100L);
        sampleProject.setTenderUnitId(200L);
        sampleProject.setEquipmentName("自动化检测线");
        when(tenderProjectMapper.selectById(100L)).thenReturn(sampleProject);

        Bid b1 = new Bid();
        b1.setId(10L);
        b1.setTenderProjectId(100L);
        b1.setBidDocument("doc:701:bid1.pdf");
        b1.setTotalAmount(new BigDecimal("1500000.00"));

        Bid b2 = new Bid();
        b2.setId(20L);
        b2.setTenderProjectId(100L);
        b2.setBidDocument("doc:702:bid2.pdf");
        b2.setTotalAmount(new BigDecimal("1600000.00"));

        sampleBids = List.of(b1, b2);
        lenient().when(bidMapper.selectList(any())).thenReturn(sampleBids);
    }

    @Test
    void evaluation_concurrentDuplicateClicks_reuseActiveTaskIdWithoutStartingDuplicateExecution() {
        String expectedKey = AsyncTaskService.buildBidsIdempotencyKey(
                EvaluationService.TASK_TYPE_EVALUATION, 100L, sampleBids, null);

        AsyncTask created = new AsyncTask();
        created.setTaskId("eval-active-1");
        created.setStatus("PENDING");
        created.setIdempotencyKey(expectedKey);

        // 第 1 次查无活跃任务（创建并提交执行）；第 2 次命中活跃任务（直接复用，不提交执行）
        when(asyncTaskMapper.findActiveByIdempotencyKey(expectedKey))
                .thenReturn(null)
                .thenReturn(created);

        String firstTaskId = evaluationService.startAsyncEvaluation(100L, Map.of());

        ArgumentCaptor<AsyncTask> insertCaptor = ArgumentCaptor.forClass(AsyncTask.class);
        verify(asyncTaskMapper, times(1)).insert(insertCaptor.capture());
        assertEquals(expectedKey, insertCaptor.getValue().getIdempotencyKey());
        assertEquals(firstTaskId, insertCaptor.getValue().getTaskId());

        // 模拟创建完成后处于 RUNNING 状态，第 2 次并发点击
        created.setTaskId(firstTaskId);
        created.setStatus("RUNNING");
        String secondTaskId = evaluationService.startAsyncEvaluation(100L, Map.of());

        assertEquals(firstTaskId, secondTaskId);
        // 关键断言：仅插入 1 条任务，且线程池仅执行 1 次（不再启动重复 Python 计算）
        verify(asyncTaskMapper, times(1)).insert(any(AsyncTask.class));
        verify(taskExecutor, times(1)).execute(any(Runnable.class));
    }

    @Test
    void collusion_concurrentDuplicateClicks_reuseActiveTaskIdWithoutStartingDuplicateExecution() {
        String expectedKey = AsyncTaskService.buildBidsIdempotencyKey(
                CollusionService.TASK_TYPE_COLLUSION, 100L, sampleBids, null);

        AsyncTask activeTask = new AsyncTask();
        activeTask.setTaskId("collusion-active-99");
        activeTask.setStatus("PENDING");
        activeTask.setIdempotencyKey(expectedKey);

        when(asyncTaskMapper.findActiveByIdempotencyKey(expectedKey))
                .thenReturn(null)
                .thenReturn(activeTask);

        String firstTaskId = collusionService.startAsyncCollusion(100L, Map.of());
        assertNotNull(firstTaskId);

        activeTask.setTaskId(firstTaskId);
        String secondTaskId = collusionService.startAsyncCollusion(100L, Map.of());

        assertEquals(firstTaskId, secondTaskId);
        verify(asyncTaskMapper, times(1)).insert(any(AsyncTask.class));
        verify(taskExecutor, times(1)).execute(any(Runnable.class));
    }
}
