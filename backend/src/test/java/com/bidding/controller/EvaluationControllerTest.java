package com.bidding.controller;

import com.bidding.common.GlobalExceptionHandler;
import com.bidding.common.ResultCode;
import com.bidding.common.Roles;
import com.bidding.config.RagClientConfig;
import com.bidding.entity.AsyncTask;
import com.bidding.entity.ExpertEvaluation;
import com.bidding.entity.TenderEvaluationReport;
import com.bidding.entity.TenderProject;
import com.bidding.entity.User;
import com.bidding.mapper.AsyncTaskMapper;
import com.bidding.mapper.BidComplianceReportMapper;
import com.bidding.mapper.BidMapper;
import com.bidding.mapper.ExpertEvaluationMapper;
import com.bidding.mapper.TenderEvaluationReportMapper;
import com.bidding.mapper.TenderExpertMapper;
import com.bidding.mapper.TenderProjectMapper;
import com.bidding.mapper.UserMapper;
import com.bidding.security.LoginUser;
import com.bidding.service.AsyncTaskService;
import com.bidding.service.EvaluationService;
import com.bidding.service.ExpertEvaluationService;
import com.bidding.service.RagPermissionService;
import com.bidding.service.TenderUnitResolver;
import com.bidding.vo.BidVO;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.PropertyNamingStrategies;
import com.fasterxml.jackson.datatype.jsr310.JavaTimeModule;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.mockito.ArgumentCaptor;
import org.mockito.Mock;
import org.mockito.junit.jupiter.MockitoExtension;
import org.springframework.http.HttpHeaders;
import org.springframework.http.MediaType;
import org.springframework.http.converter.ByteArrayHttpMessageConverter;
import org.springframework.http.converter.json.MappingJackson2HttpMessageConverter;
import org.springframework.scheduling.concurrent.ThreadPoolTaskExecutor;
import org.springframework.security.authentication.UsernamePasswordAuthenticationToken;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.setup.MockMvcBuilders;

import java.math.BigDecimal;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.time.LocalDate;
import java.time.LocalDateTime;
import java.util.List;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.lenient;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.times;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.content;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.header;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

@ExtendWith(MockitoExtension.class)
class EvaluationControllerTest {

    @Mock
    private TenderProjectMapper tenderProjectMapper;

    @Mock
    private BidMapper bidMapper;

    @Mock
    private BidComplianceReportMapper bidComplianceReportMapper;

    @Mock
    private TenderEvaluationReportMapper tenderEvaluationReportMapper;

    @Mock
    private AsyncTaskMapper asyncTaskMapper;

    @Mock
    private TenderUnitResolver tenderUnitResolver;

    @Mock
    private RagClientConfig ragClientConfig;

    @Mock
    private HttpClient httpClient;

    @Mock
    private ExpertEvaluationMapper expertEvaluationMapper;

    @Mock
    private UserMapper userMapper;

    @Mock
    private TenderExpertMapper tenderExpertMapper;

    private ObjectMapper objectMapper;
    private MockMvc mockMvc;
    private ThreadPoolTaskExecutor taskExecutor;

    private TenderProject sampleProject;

    @BeforeEach
    void setUp() {
        lenient().when(ragClientConfig.getPythonBaseUrl()).thenReturn("http://127.0.0.1:8000");
        lenient().when(ragClientConfig.getInternalToken()).thenReturn("unit-test-internal-token-2026");

        this.objectMapper = new ObjectMapper();
        this.objectMapper.registerModule(new JavaTimeModule());
        this.objectMapper.setPropertyNamingStrategy(PropertyNamingStrategies.SNAKE_CASE);

        this.taskExecutor = new ThreadPoolTaskExecutor();
        this.taskExecutor.initialize();

        RagPermissionService ragPermissionService =
                new RagPermissionService(tenderProjectMapper, tenderUnitResolver);

        AsyncTaskService asyncTaskService = new AsyncTaskService(asyncTaskMapper, this.objectMapper);

        ExpertEvaluationService expertEvaluationService = new ExpertEvaluationService(
                expertEvaluationMapper,
                tenderProjectMapper,
                bidMapper,
                userMapper,
                tenderUnitResolver,
                this.objectMapper,
                tenderExpertMapper,
                bidComplianceReportMapper
        );

        EvaluationService evaluationService = new EvaluationService(
                tenderProjectMapper,
                bidMapper,
                bidComplianceReportMapper,
                tenderEvaluationReportMapper,
                asyncTaskService,
                ragClientConfig,
                httpClient,
                this.objectMapper,
                taskExecutor,
                expertEvaluationService
        );

        EvaluationController controller = new EvaluationController(
                ragPermissionService,
                evaluationService,
                asyncTaskService
        );

        ByteArrayHttpMessageConverter byteArrayConverter = new ByteArrayHttpMessageConverter();
        MappingJackson2HttpMessageConverter jacksonConverter =
                new MappingJackson2HttpMessageConverter(this.objectMapper);

        this.mockMvc = MockMvcBuilders.standaloneSetup(controller)
                .setControllerAdvice(new GlobalExceptionHandler())
                .setMessageConverters(byteArrayConverter, jacksonConverter)
                .build();

        sampleProject = new TenderProject();
        sampleProject.setId(100L);
        sampleProject.setTenderUnitId(200L);
        sampleProject.setEquipmentName("大型自动化装配流水线");
        sampleProject.setProjectNumber("ZB-2026-TEST");
        sampleProject.setStatus("open");
        sampleProject.setDeadline(LocalDate.now().plusDays(30));
        sampleProject.setDeposit(new BigDecimal("100000.00"));
    }

    @AfterEach
    void tearDown() {
        SecurityContextHolder.clearContext();
        if (taskExecutor != null) {
            taskExecutor.shutdown();
        }
    }

    private void authenticateAs(Long userId, String role) {
        User user = new User();
        user.setId(userId);
        user.setUsername("user_" + userId);
        user.setPassword("hashed");
        user.setRole(role);
        LoginUser loginUser = new LoginUser(user);
        SecurityContextHolder.getContext().setAuthentication(
                new UsernamePasswordAuthenticationToken(loginUser, null, List.of()));
    }

    @Test
    void triggerEvaluation_asAdmin_syncSuccess() throws Exception {
        authenticateAs(1L, Roles.ADMIN);
        when(tenderProjectMapper.selectById(100L)).thenReturn(sampleProject);

        BidVO b1 = new BidVO();
        b1.setId(10L);
        b1.setManufacturerName("江苏工业制造");
        b1.setTotalAmount(new BigDecimal("4500000.00"));
        when(bidMapper.selectBidVOList(100L)).thenReturn(List.of(b1));
        when(bidComplianceReportMapper.selectList(any())).thenReturn(List.of());

        String pythonResponseJson = """
        {
            "tender_id": 100,
            "report_title": "大型自动化装配流水线 评标委员会综合评审报告",
            "base_price": 4500000.0,
            "scoring_summary": [{"bid_id": 10, "bidder_name": "江苏工业制造", "total_score": 98.0, "rank": 1}],
            "ranking_list": [{"rank": 1, "bidder_name": "江苏工业制造", "total_score": 98.0, "bid_price": 4500000.0}],
            "disqualification_summary": [],
            "manual_review_warnings": [
                {
                    "bid_id": 10,
                    "bidder_name": "江苏工业制造",
                    "clause": "主轴冷却方案",
                    "parameter_name": "主轴冷却方案",
                    "status": "NEEDS_REVIEW",
                    "reason": "需人工核对闭环液冷说明",
                    "is_starred": true
                }
            ]
        }
        """;

        @SuppressWarnings("unchecked")
        HttpResponse<String> mockResponse = (HttpResponse<String>) mock(HttpResponse.class);
        when(mockResponse.statusCode()).thenReturn(200);
        when(mockResponse.body()).thenReturn(pythonResponseJson);
        when(httpClient.send(any(HttpRequest.class), eq(HttpResponse.BodyHandlers.ofString())))
                .thenReturn(mockResponse);

        mockMvc.perform(post("/api/tenders/100/evaluation/calculate")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{}"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.code").value(200))
                .andExpect(jsonPath("$.data.tender_id").value(100))
                .andExpect(jsonPath("$.data.report_title").value("大型自动化装配流水线 评标委员会综合评审报告"))
                .andExpect(jsonPath("$.data.manual_review_warnings[0].status").value("NEEDS_REVIEW"))
                .andExpect(jsonPath("$.data.manual_review_warnings[0].clause").value("主轴冷却方案"));
    }

    @Test
    void triggerEvaluation_asTenderUnit_asyncSuccess() throws Exception {
        authenticateAs(21L, Roles.TENDER);
        lenient().when(tenderUnitResolver.currentTenderUnitId()).thenReturn(200L);
        when(tenderProjectMapper.selectById(100L)).thenReturn(sampleProject);

        mockMvc.perform(post("/api/tenders/100/evaluation/calculate?async=true")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{}"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.code").value(200))
                .andExpect(jsonPath("$.data.task_id").exists())
                .andExpect(jsonPath("$.data.status").value("RUNNING"));
    }

    @Test
    void triggerEvaluation_asManufacturer_forbidden() throws Exception {
        authenticateAs(30L, Roles.MANUFACTURER);
        when(tenderProjectMapper.selectById(100L)).thenReturn(sampleProject);

        mockMvc.perform(post("/api/tenders/100/evaluation/calculate")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{}"))
                .andExpect(status().isForbidden())
                .andExpect(jsonPath("$.code").value(ResultCode.FORBIDDEN.getCode()));
    }

    @Test
    void getEvaluationReport_asAdmin_success() throws Exception {
        authenticateAs(1L, Roles.ADMIN);
        when(tenderProjectMapper.selectById(100L)).thenReturn(sampleProject);

        TenderEvaluationReport report = new TenderEvaluationReport();
        report.setId(5L);
        report.setTenderId(100L);
        report.setReportTitle("综合评审报告样本");
        report.setScoringSummary("[{\"bid_id\":10,\"total_score\":95.0}]");
        report.setRankingList("[{\"rank\":1,\"bidder_name\":\"甲公司\"}]");
        report.setDisqualificationSummary("[]");
        report.setCreatedAt(LocalDateTime.now());
        when(tenderEvaluationReportMapper.selectOne(any())).thenReturn(report);

        mockMvc.perform(get("/api/tenders/100/evaluation/report"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.code").value(200))
                .andExpect(jsonPath("$.data.report_title").value("综合评审报告样本"))
                .andExpect(jsonPath("$.data.id").value(5));
    }

    @Test
    void getEvaluationReport_asManufacturer_forbidden() throws Exception {
        authenticateAs(30L, Roles.MANUFACTURER);
        when(tenderProjectMapper.selectById(100L)).thenReturn(sampleProject);

        mockMvc.perform(get("/api/tenders/100/evaluation/report"))
                .andExpect(status().isForbidden())
                .andExpect(jsonPath("$.code").value(ResultCode.FORBIDDEN.getCode()));
    }

    @Test
    void exportEvaluationDocx_asAdmin_success() throws Exception {
        authenticateAs(1L, Roles.ADMIN);
        when(tenderProjectMapper.selectById(100L)).thenReturn(sampleProject);

        TenderEvaluationReport report = new TenderEvaluationReport();
        report.setId(5L);
        report.setTenderId(100L);
        report.setReportTitle("综合评审报告样本");
        report.setScoringSummary("[]");
        report.setRankingList("[]");
        report.setDisqualificationSummary("[]");
        when(tenderEvaluationReportMapper.selectOne(any())).thenReturn(report);

        byte[] fakeDocx = new byte[]{'P', 'K', 3, 4, 0, 0};
        @SuppressWarnings("unchecked")
        HttpResponse<byte[]> mockResponse = (HttpResponse<byte[]>) mock(HttpResponse.class);
        when(mockResponse.statusCode()).thenReturn(200);
        when(mockResponse.body()).thenReturn(fakeDocx);
        when(httpClient.send(any(HttpRequest.class), eq(HttpResponse.BodyHandlers.ofByteArray())))
                .thenReturn(mockResponse);

        mockMvc.perform(get("/api/tenders/100/evaluation/export-docx"))
                .andExpect(status().isOk())
                .andExpect(header().string(HttpHeaders.CONTENT_DISPOSITION, org.hamcrest.Matchers.containsString("ZB-2026-TEST")))
                .andExpect(content().contentType(EvaluationService.DOCX_CONTENT_TYPE))
                .andExpect(content().bytes(fakeDocx));
    }

    @Test
    void exportEvaluationDocx_asManufacturer_forbidden() throws Exception {
        authenticateAs(30L, Roles.MANUFACTURER);
        when(tenderProjectMapper.selectById(100L)).thenReturn(sampleProject);

        mockMvc.perform(get("/api/tenders/100/evaluation/export-docx"))
                .andExpect(status().isForbidden())
                .andExpect(jsonPath("$.code").value(ResultCode.FORBIDDEN.getCode()));
    }

    @Test
    void getTaskProgress_authenticated_success() throws Exception {
        authenticateAs(1L, Roles.ADMIN);

        AsyncTask task = new AsyncTask();
        task.setTaskId("task123456");
        task.setTaskType("EVALUATION_REPORT");
        task.setStatus("RUNNING");
        task.setProgress(65);
        task.setMessage("正在计算基准价...");
        when(asyncTaskMapper.selectById("task123456")).thenReturn(task);

        mockMvc.perform(get("/api/tasks/task123456/progress"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.code").value(200))
                .andExpect(jsonPath("$.data.progress").value(65))
                .andExpect(jsonPath("$.data.message").value("正在计算基准价..."));
    }

    @Test
    void getTaskProgress_unauthenticated_unauthorized() throws Exception {
        mockMvc.perform(get("/api/tasks/task123456/progress"))
                .andExpect(status().isUnauthorized())
                .andExpect(jsonPath("$.code").value(ResultCode.UNAUTHORIZED.getCode()));
    }

    @Test
    void getTaskProgress_asManufacturer_onEvaluationTask_forbidden() throws Exception {
        authenticateAs(30L, Roles.MANUFACTURER);

        AsyncTask task = new AsyncTask();
        task.setTaskId("eval-task-1");
        task.setTaskType("EVALUATION_REPORT");
        task.setOwnerUserId(21L);
        task.setTenderId(100L);
        task.setTaskScope(AsyncTaskService.SCOPE_TENDER_ONLY);
        task.setStatus("RUNNING");
        task.setProgress(50);
        when(asyncTaskMapper.selectById("eval-task-1")).thenReturn(task);

        mockMvc.perform(get("/api/tasks/eval-task-1/progress"))
                .andExpect(status().isForbidden())
                .andExpect(jsonPath("$.code").value(ResultCode.FORBIDDEN.getCode()));
    }

    @Test
    void getTaskProgress_asOtherTenderUnit_forbidden() throws Exception {
        authenticateAs(22L, Roles.TENDER);
        when(tenderProjectMapper.selectById(100L)).thenReturn(sampleProject); // tenderUnitId = 200L
        when(tenderUnitResolver.currentTenderUnitId()).thenReturn(999L);

        AsyncTask task = new AsyncTask();
        task.setTaskId("eval-task-2");
        task.setTaskType("EVALUATION_REPORT");
        task.setOwnerUserId(21L);
        task.setTenderId(100L);
        task.setTaskScope(AsyncTaskService.SCOPE_TENDER_ONLY);
        task.setStatus("RUNNING");
        task.setProgress(50);
        when(asyncTaskMapper.selectById("eval-task-2")).thenReturn(task);

        mockMvc.perform(get("/api/tasks/eval-task-2/progress"))
                .andExpect(status().isForbidden())
                .andExpect(jsonPath("$.code").value(ResultCode.FORBIDDEN.getCode()));
    }

    @Test
    void getTaskProgress_asOwnerTenderUnit_allowed() throws Exception {
        authenticateAs(21L, Roles.TENDER);
        when(tenderProjectMapper.selectById(100L)).thenReturn(sampleProject); // tenderUnitId = 200L
        when(tenderUnitResolver.currentTenderUnitId()).thenReturn(200L);

        AsyncTask task = new AsyncTask();
        task.setTaskId("eval-task-3");
        task.setTaskType("EVALUATION_REPORT");
        task.setOwnerUserId(21L);
        task.setTenderId(100L);
        task.setTaskScope(AsyncTaskService.SCOPE_TENDER_ONLY);
        task.setStatus("RUNNING");
        task.setProgress(50);
        task.setMessage("正在调用评标打分引擎...");
        when(asyncTaskMapper.selectById("eval-task-3")).thenReturn(task);

        mockMvc.perform(get("/api/tasks/eval-task-3/progress"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.code").value(200))
                .andExpect(jsonPath("$.data.progress").value(50))
                .andExpect(jsonPath("$.data.tender_id").value(100));

        // 连续两次查询均直接回源 DB，确认无进程内无界缓存
        mockMvc.perform(get("/api/tasks/eval-task-3/progress"))
                .andExpect(status().isOk());
        verify(asyncTaskMapper, times(2)).selectById("eval-task-3");
    }

    @Test
    void triggerEvaluation_asyncRecordsOwnerAndTenderScope() throws Exception {
        authenticateAs(21L, Roles.TENDER);
        lenient().when(tenderUnitResolver.currentTenderUnitId()).thenReturn(200L);
        when(tenderProjectMapper.selectById(100L)).thenReturn(sampleProject);

        mockMvc.perform(post("/api/tenders/100/evaluation/calculate?async=true")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{}"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.task_id").exists());

        ArgumentCaptor<AsyncTask> captor = ArgumentCaptor.forClass(AsyncTask.class);
        verify(asyncTaskMapper).insert(captor.capture());
        AsyncTask created = captor.getValue();
        assertEquals(21L, created.getOwnerUserId());
        assertEquals(100L, created.getTenderId());
        assertEquals(AsyncTaskService.SCOPE_TENDER_ONLY, created.getTaskScope());
    }

    @Test
    void triggerEvaluation_forwardsBudgetLimitDeliveryPeriodAndExpertConsensusScores() throws Exception {
        authenticateAs(1L, Roles.ADMIN);
        sampleProject.setBudgetLimit(new BigDecimal("5000000.00"));
        when(tenderProjectMapper.selectById(100L)).thenReturn(sampleProject);

        BidVO b1 = new BidVO();
        b1.setId(10L);
        b1.setManufacturerName("江苏工业制造");
        b1.setTotalAmount(new BigDecimal("4500000.00"));
        b1.setDeliveryPeriod("45天内到货");
        b1.setStatus("submitted");
        when(bidMapper.selectBidVOList(100L)).thenReturn(List.of(b1));
        when(bidComplianceReportMapper.selectList(any())).thenReturn(List.of());

        ExpertEvaluation e1 = new ExpertEvaluation();
        e1.setTenderId(100L);
        e1.setExpertId(501L);
        e1.setBidId(10L);
        e1.setTechnicalScore(new BigDecimal("45.00"));
        e1.setBusinessScore(new BigDecimal("38.00"));
        e1.setTotalScore(new BigDecimal("83.00"));
        e1.setStatus("SUBMITTED");

        ExpertEvaluation e2 = new ExpertEvaluation();
        e2.setTenderId(100L);
        e2.setExpertId(502L);
        e2.setBidId(10L);
        e2.setTechnicalScore(new BigDecimal("47.00"));
        e2.setBusinessScore(new BigDecimal("40.00"));
        e2.setTotalScore(new BigDecimal("87.00"));
        e2.setStatus("SUBMITTED");
        when(expertEvaluationMapper.selectList(any())).thenReturn(List.of(e1, e2));

        String pythonResponseJson = """
        {
            "tender_id": 100,
            "report_title": "综合评审报告",
            "score_source": "EXPERT_CONSENSUS",
            "base_price": 4500000.0,
            "scoring_summary": [{"bid_id": 10, "total_score": 85.0, "rank": 1}],
            "ranking_list": [{"rank": 1, "bid_id": 10, "total_score": 85.0}],
            "disqualification_summary": []
        }
        """;

        @SuppressWarnings("unchecked")
        HttpResponse<String> mockResponse = (HttpResponse<String>) mock(HttpResponse.class);
        when(mockResponse.statusCode()).thenReturn(200);
        when(mockResponse.body()).thenReturn(pythonResponseJson);
        when(httpClient.send(any(HttpRequest.class), eq(HttpResponse.BodyHandlers.ofString())))
                .thenReturn(mockResponse);

        mockMvc.perform(post("/api/tenders/100/evaluation/calculate")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{}"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.score_source").value("EXPERT_CONSENSUS"))
                .andExpect(jsonPath("$.data.base_price").value(4500000.0));

        // 校验发往 Python 的请求体包含 budget_limit、delivery_period 和 expert_consensus_scores
        ArgumentCaptor<HttpRequest> reqCaptor = ArgumentCaptor.forClass(HttpRequest.class);
        verify(httpClient).send(reqCaptor.capture(), eq(HttpResponse.BodyHandlers.ofString()));
        String sentBody = readRequestBody(reqCaptor.getValue());
        com.fasterxml.jackson.databind.JsonNode sentNode = objectMapper.readTree(sentBody);
        assertEquals(5000000.0, sentNode.path("tender_info").path("budget_limit").asDouble());
        assertEquals("45天内到货", sentNode.path("bids_data").get(0).path("delivery_period").asText());
        assertEquals(10L, sentNode.path("expert_consensus_scores").get(0).path("bid_id").asLong());
        assertEquals(85.0, sentNode.path("expert_consensus_scores").get(0).path("avg_total_score").asDouble());
        assertEquals(2, sentNode.path("expert_consensus_scores").get(0).path("submitted_expert_count").asInt());

        // 同时校验落库报告写入了 scoreSource 与 basePrice
        ArgumentCaptor<TenderEvaluationReport> reportCaptor = ArgumentCaptor.forClass(TenderEvaluationReport.class);
        verify(tenderEvaluationReportMapper).insert(reportCaptor.capture());
        assertEquals("EXPERT_CONSENSUS", reportCaptor.getValue().getScoreSource());
        assertEquals(new BigDecimal("4500000.0"), reportCaptor.getValue().getBasePrice());
        assertEquals(
                "http://127.0.0.1:8000/api/evaluation/calculate",
                reqCaptor.getValue().uri().toString()
        );
    }

    private String readRequestBody(HttpRequest req) {
        java.io.ByteArrayOutputStream out = new java.io.ByteArrayOutputStream();
        req.bodyPublisher().orElseThrow().subscribe(new java.util.concurrent.Flow.Subscriber<>() {
            @Override public void onSubscribe(java.util.concurrent.Flow.Subscription s) { s.request(Long.MAX_VALUE); }
            @Override public void onNext(java.nio.ByteBuffer item) {
                byte[] b = new byte[item.remaining()];
                item.get(b);
                out.writeBytes(b);
            }
            @Override public void onError(Throwable t) { throw new RuntimeException(t); }
            @Override public void onComplete() {}
        });
        return out.toString(java.nio.charset.StandardCharsets.UTF_8);
    }
}
