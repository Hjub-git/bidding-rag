package com.bidding.controller;

import com.bidding.common.GlobalExceptionHandler;
import com.bidding.common.Roles;
import com.bidding.config.RagClientConfig;
import com.bidding.entity.Bid;
import com.bidding.entity.TenderCollusionReport;
import com.bidding.entity.TenderProject;
import com.bidding.entity.User;
import com.bidding.mapper.AsyncTaskMapper;
import com.bidding.mapper.BidMapper;
import com.bidding.mapper.TenderCollusionReportMapper;
import com.bidding.mapper.TenderDocumentMapper;
import com.bidding.mapper.TenderProjectMapper;
import com.bidding.security.LoginUser;
import com.bidding.service.AsyncTaskService;
import com.bidding.service.CollusionService;
import com.bidding.service.RagPermissionService;
import com.bidding.service.TenderUnitResolver;
import com.bidding.vo.BidVO;
import com.fasterxml.jackson.databind.JsonNode;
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
import org.springframework.http.MediaType;
import org.springframework.http.converter.json.MappingJackson2HttpMessageConverter;
import org.springframework.scheduling.concurrent.ThreadPoolTaskExecutor;
import org.springframework.security.authentication.UsernamePasswordAuthenticationToken;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.setup.MockMvcBuilders;

import java.io.ByteArrayOutputStream;
import java.math.BigDecimal;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.ByteBuffer;
import java.nio.charset.StandardCharsets;
import java.time.LocalDateTime;
import java.util.List;
import java.util.concurrent.Flow;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.lenient;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

/**
 * 围标串标与雷同性智能排查控制器单元测试。
 * 验证核心业务与严格权限拦截：
 * 1. 招标方与系统管理员放行；
 * 2. 投标厂家（manufacturer）访问一律 403 Forbidden；
 * 3. 别家招标单位访问一律 403 Forbidden；
 * 4. 未登录用户一律 401 Unauthorized。
 */
@ExtendWith(MockitoExtension.class)
class CollusionControllerTest {

    @Mock
    private TenderProjectMapper tenderProjectMapper;

    @Mock
    private BidMapper bidMapper;

    @Mock
    private TenderDocumentMapper tenderDocumentMapper;

    @Mock
    private TenderCollusionReportMapper collusionReportMapper;

    @Mock
    private AsyncTaskMapper asyncTaskMapper;

    @Mock
    private TenderUnitResolver tenderUnitResolver;

    @Mock
    private RagClientConfig ragClientConfig;

    @Mock
    private HttpClient httpClient;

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

        CollusionService collusionService = new CollusionService(
                tenderProjectMapper,
                bidMapper,
                tenderDocumentMapper,
                collusionReportMapper,
                asyncTaskService,
                ragClientConfig,
                httpClient,
                this.objectMapper,
                this.taskExecutor
        );

        CollusionController controller = new CollusionController(ragPermissionService, collusionService);

        this.mockMvc = MockMvcBuilders.standaloneSetup(controller)
                .setControllerAdvice(new GlobalExceptionHandler())
                .setMessageConverters(new MappingJackson2HttpMessageConverter(this.objectMapper))
                .build();

        sampleProject = new TenderProject();
        sampleProject.setId(100L);
        sampleProject.setTenderUnitId(200L);
        sampleProject.setProjectNumber("PROJECT-2026-TEST");
        sampleProject.setEquipmentName("高精度数控机床");
        sampleProject.setStatus("open");
    }

    @AfterEach
    void tearDown() {
        SecurityContextHolder.clearContext();
        if (taskExecutor != null) {
            taskExecutor.shutdown();
        }
    }

    private void mockLoginUser(Long userId, String role) {
        User u = new User();
        u.setId(userId);
        u.setRole(role);
        u.setUsername("user_" + role);
        LoginUser loginUser = new LoginUser(u);
        SecurityContextHolder.getContext().setAuthentication(
                new UsernamePasswordAuthenticationToken(loginUser, null, loginUser.getAuthorities())
        );
    }

    @Test
    void triggerCollusionAnalyze_asAdmin_shouldSucceed() throws Exception {
        mockLoginUser(1L, Roles.ADMIN);

        when(tenderProjectMapper.selectById(100L)).thenReturn(sampleProject);

        BidVO b1 = new BidVO();
        b1.setId(10L);
        b1.setManufacturerName("甲公司");
        b1.setTotalAmount(new BigDecimal("1000000.00"));

        BidVO b2 = new BidVO();
        b2.setId(20L);
        b2.setManufacturerName("乙公司");
        b2.setTotalAmount(new BigDecimal("1050000.00"));

        when(bidMapper.selectBidVOList(100L)).thenReturn(List.of(b1, b2));

        String mockPythonResp = """
                {
                  "tender_id": 100,
                  "overall_risk_level": "HIGH",
                  "metadata_alerts": [{"bidders": ["甲公司", "乙公司"], "field": "Author", "value": "张工", "risk": "HIGH"}],
                  "text_similarity_alerts": [{"bidder_a": "甲公司", "bidder_b": "乙公司", "similarity_rate": 0.88, "risk": "HIGH", "matched_snippets": []}],
                  "quotation_alerts": [{"bidders": ["甲公司", "乙公司"], "pattern": "分项单价规律性上浮5%", "risk": "MEDIUM"}],
                  "summary": "【排查结论】标段存在重大围标串标疑点。"
                }
                """;

        @SuppressWarnings("unchecked")
        HttpResponse<String> mockResp = (HttpResponse<String>) mock(HttpResponse.class);
        when(mockResp.statusCode()).thenReturn(200);
        when(mockResp.body()).thenReturn(mockPythonResp);
        when(httpClient.send(any(HttpRequest.class), eq(HttpResponse.BodyHandlers.ofString())))
                .thenReturn(mockResp);

        mockMvc.perform(post("/api/tenders/100/collusion/analyze")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{}"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.code").value(200))
                .andExpect(jsonPath("$.data.overall_risk_level").value("HIGH"))
                .andExpect(jsonPath("$.data.summary").value("【排查结论】标段存在重大围标串标疑点。"));
    }

    @Test
    void triggerCollusionAnalyze_asManufacturer_shouldReturn403() throws Exception {
        mockLoginUser(30L, Roles.MANUFACTURER);
        when(tenderProjectMapper.selectById(100L)).thenReturn(sampleProject);

        mockMvc.perform(post("/api/tenders/100/collusion/analyze")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{}"))
                .andExpect(status().isForbidden())
                .andExpect(jsonPath("$.code").value(403));
    }

    @Test
    void triggerCollusionAnalyze_asOtherTenderUnit_shouldReturn403() throws Exception {
        mockLoginUser(40L, Roles.TENDER);
        when(tenderProjectMapper.selectById(100L)).thenReturn(sampleProject);
        when(tenderUnitResolver.currentTenderUnitId()).thenReturn(999L); // 属于 999，但项目是 200

        mockMvc.perform(post("/api/tenders/100/collusion/analyze")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{}"))
                .andExpect(status().isForbidden())
                .andExpect(jsonPath("$.code").value(403));
    }

    @Test
    void triggerCollusionAnalyze_unauthenticated_shouldReturn401() throws Exception {
        SecurityContextHolder.clearContext();
        when(tenderProjectMapper.selectById(100L)).thenReturn(sampleProject);

        mockMvc.perform(post("/api/tenders/100/collusion/analyze")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{}"))
                .andExpect(status().isUnauthorized())
                .andExpect(jsonPath("$.code").value(401));
    }

    @Test
    void triggerCollusionAnalyze_asyncMode_shouldReturnRunningTask() throws Exception {
        mockLoginUser(2L, Roles.ADMIN);
        when(tenderProjectMapper.selectById(100L)).thenReturn(sampleProject);

        mockMvc.perform(post("/api/tenders/100/collusion/analyze?async=true")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{}"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.code").value(200))
                .andExpect(jsonPath("$.data.status").value("RUNNING"))
                .andExpect(jsonPath("$.data.task_id").exists());
    }

    @Test
    void getCollusionReport_asMatchingTenderUnit_shouldSucceed() throws Exception {
        mockLoginUser(10L, Roles.TENDER);
        when(tenderProjectMapper.selectById(100L)).thenReturn(sampleProject);
        when(tenderUnitResolver.currentTenderUnitId()).thenReturn(200L); // 匹配招标单位 200

        TenderCollusionReport report = new TenderCollusionReport();
        report.setId(1L);
        report.setTenderId(100L);
        report.setOverallRiskLevel("MEDIUM");
        report.setSummary("存在局部文本雷同");
        report.setCreatedAt(LocalDateTime.now());

        when(collusionReportMapper.selectOne(any())).thenReturn(report);

        mockMvc.perform(get("/api/tenders/100/collusion/report"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.code").value(200))
                .andExpect(jsonPath("$.data.overall_risk_level").value("MEDIUM"))
                .andExpect(jsonPath("$.data.summary").value("存在局部文本雷同"));
    }

    @Test
    void getCollusionReport_asManufacturer_shouldReturn403() throws Exception {
        mockLoginUser(30L, Roles.MANUFACTURER);
        when(tenderProjectMapper.selectById(100L)).thenReturn(sampleProject);

        mockMvc.perform(get("/api/tenders/100/collusion/report"))
                .andExpect(status().isForbidden())
                .andExpect(jsonPath("$.code").value(403));
    }

    @Test
    void getCollusionReport_nonExistentProject_shouldReturn404() throws Exception {
        mockLoginUser(1L, Roles.ADMIN);
        when(tenderProjectMapper.selectById(9999L)).thenReturn(null);

        mockMvc.perform(get("/api/tenders/9999/collusion/report"))
                .andExpect(status().isNotFound())
                .andExpect(jsonPath("$.code").value(404));
    }

    @Test
    void triggerCollusionAnalyze_stripsMaliciousFilePathFromCustomPayload() throws Exception {
        mockLoginUser(1L, Roles.ADMIN);
        when(tenderProjectMapper.selectById(100L)).thenReturn(sampleProject);
        when(bidMapper.selectBidVOList(100L)).thenReturn(List.of());

        String mockPythonResp = """
                {
                  "tender_id": 100,
                  "overall_risk_level": "NORMAL",
                  "metadata_alerts": [],
                  "text_similarity_alerts": [],
                  "quotation_alerts": [],
                  "summary": "正常"
                }
                """;
        @SuppressWarnings("unchecked")
        HttpResponse<String> mockResp = (HttpResponse<String>) mock(HttpResponse.class);
        when(mockResp.statusCode()).thenReturn(200);
        when(mockResp.body()).thenReturn(mockPythonResp);
        when(httpClient.send(any(HttpRequest.class), eq(HttpResponse.BodyHandlers.ofString())))
                .thenReturn(mockResp);

        String maliciousRequest = """
                {
                  "bids_data": [
                    {
                      "bid_id": 10,
                      "bidder_name": "恶意投标方",
                      "bid_price": 1000000,
                      "file_path": "/etc/passwd",
                      "stored_path": "../../etc/shadow",
                      "bid_doc_id": 888001,
                      "content": "合法投标响应正文"
                    }
                  ]
                }
                """;

        mockMvc.perform(post("/api/tenders/100/collusion/analyze")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content(maliciousRequest))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.code").value(200));

        ArgumentCaptor<HttpRequest> reqCaptor = ArgumentCaptor.forClass(HttpRequest.class);
        verify(httpClient).send(reqCaptor.capture(), eq(HttpResponse.BodyHandlers.ofString()));
        String sentJson = readBody(reqCaptor.getValue().bodyPublisher().orElseThrow());
        assertFalse(sentJson.contains("file_path"), "严禁向 Python 转发 file_path");
        assertFalse(sentJson.contains("/etc/passwd"), "严禁向 Python 转发宿主机敏感路径");
        assertFalse(sentJson.contains("stored_path"), "严禁向 Python 转发 stored_path");

        JsonNode sentRoot = objectMapper.readTree(sentJson);
        JsonNode bidNode = sentRoot.path("bids_data").get(0);
        assertEquals(888001L, bidNode.path("bid_doc_id").asLong());
        assertEquals("合法投标响应正文", bidNode.path("content").asText());
    }

    @Test
    void triggerCollusionAnalyze_usesDbBidsWithResolvedBidDocIdAndNeverSendsFilePath() throws Exception {
        mockLoginUser(1L, Roles.ADMIN);
        when(tenderProjectMapper.selectById(100L)).thenReturn(sampleProject);

        BidVO b1 = new BidVO();
        b1.setId(10L);
        b1.setManufacturerName("甲公司");
        b1.setTotalAmount(new BigDecimal("1000000.00"));
        when(bidMapper.selectBidVOList(100L)).thenReturn(List.of(b1));

        Bid entity1 = new Bid();
        entity1.setId(10L);
        entity1.setTenderProjectId(100L);
        entity1.setBidDocument("doc:777001:甲公司投标书.pdf");
        when(bidMapper.selectById(10L)).thenReturn(entity1);

        @SuppressWarnings("unchecked")
        HttpResponse<String> mockResp = (HttpResponse<String>) mock(HttpResponse.class);
        when(mockResp.statusCode()).thenReturn(200);
        when(mockResp.body()).thenReturn("""
                {"tender_id":100,"overall_risk_level":"NORMAL","metadata_alerts":[],"text_similarity_alerts":[],"quotation_alerts":[],"summary":"ok"}
                """);
        when(httpClient.send(any(HttpRequest.class), eq(HttpResponse.BodyHandlers.ofString())))
                .thenReturn(mockResp);

        // 即便前端同时试图注入恶意 bids_data，也优先采用数据库受控记录且不发 file_path
        mockMvc.perform(post("/api/tenders/100/collusion/analyze")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{\"bids_data\":[{\"bid_id\":999,\"file_path\":\"/etc/passwd\"}]}"))
                .andExpect(status().isOk());

        ArgumentCaptor<HttpRequest> reqCaptor = ArgumentCaptor.forClass(HttpRequest.class);
        verify(httpClient).send(reqCaptor.capture(), eq(HttpResponse.BodyHandlers.ofString()));
        String sentJson = readBody(reqCaptor.getValue().bodyPublisher().orElseThrow());
        assertFalse(sentJson.contains("file_path"));
        assertFalse(sentJson.contains("/etc/passwd"));

        JsonNode bidNode = objectMapper.readTree(sentJson).path("bids_data").get(0);
        assertEquals(10L, bidNode.path("bid_id").asLong());
        assertEquals(777001L, bidNode.path("bid_doc_id").asLong());
    }

    @Test
    void triggerCollusionAnalyze_deserializesQuotationItemsJsonIntoBidsDataItems() throws Exception {
        mockLoginUser(1L, Roles.ADMIN);
        when(tenderProjectMapper.selectById(100L)).thenReturn(sampleProject);

        BidVO b1 = new BidVO();
        b1.setId(10L);
        b1.setManufacturerName("甲公司");
        b1.setTotalAmount(new BigDecimal("100000.00"));

        BidVO b2 = new BidVO();
        b2.setId(20L);
        b2.setManufacturerName("乙公司");
        b2.setTotalAmount(new BigDecimal("105000.00"));
        when(bidMapper.selectBidVOList(100L)).thenReturn(List.of(b1, b2));

        Bid entity1 = new Bid();
        entity1.setId(10L);
        entity1.setTenderProjectId(100L);
        entity1.setQuotationItemsJson("[{\"item_name\":\"超融合节点\",\"unit_price\":50000,\"quantity\":2}]");
        when(bidMapper.selectById(10L)).thenReturn(entity1);

        // 故意给第2条放非法 JSON，验证记日志忽略而不中断整体串标排查
        Bid entity2 = new Bid();
        entity2.setId(20L);
        entity2.setTenderProjectId(100L);
        entity2.setQuotationItemsJson("{broken-json");
        when(bidMapper.selectById(20L)).thenReturn(entity2);

        @SuppressWarnings("unchecked")
        HttpResponse<String> mockResp = (HttpResponse<String>) mock(HttpResponse.class);
        when(mockResp.statusCode()).thenReturn(200);
        when(mockResp.body()).thenReturn("""
                {"tender_id":100,"overall_risk_level":"MEDIUM","metadata_alerts":[],"text_similarity_alerts":[],"quotation_alerts":[],"summary":"ok"}
                """);
        when(httpClient.send(any(HttpRequest.class), eq(HttpResponse.BodyHandlers.ofString())))
                .thenReturn(mockResp);

        mockMvc.perform(post("/api/tenders/100/collusion/analyze")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{}"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.code").value(200));

        ArgumentCaptor<HttpRequest> reqCaptor = ArgumentCaptor.forClass(HttpRequest.class);
        verify(httpClient).send(reqCaptor.capture(), eq(HttpResponse.BodyHandlers.ofString()));
        String sentJson = readBody(reqCaptor.getValue().bodyPublisher().orElseThrow());

        JsonNode bidsDataNode = objectMapper.readTree(sentJson).path("bids_data");
        assertEquals(2, bidsDataNode.size());
        JsonNode firstItems = bidsDataNode.get(0).path("items");
        assertEquals(1, firstItems.size());
        assertEquals("超融合节点", firstItems.get(0).path("item_name").asText());
        assertEquals(50000, firstItems.get(0).path("unit_price").asInt());
        assertFalse(bidsDataNode.get(1).has("items"));
    }

    private static String readBody(HttpRequest.BodyPublisher publisher) {
        ByteArrayOutputStream baos = new ByteArrayOutputStream();
        publisher.subscribe(new Flow.Subscriber<>() {
            @Override
            public void onSubscribe(Flow.Subscription subscription) {
                subscription.request(Long.MAX_VALUE);
            }

            @Override
            public void onNext(ByteBuffer item) {
                byte[] bytes = new byte[item.remaining()];
                item.get(bytes);
                baos.writeBytes(bytes);
            }

            @Override
            public void onError(Throwable throwable) {
                throw new RuntimeException(throwable);
            }

            @Override
            public void onComplete() {
            }
        });
        return baos.toString(StandardCharsets.UTF_8);
    }
}
