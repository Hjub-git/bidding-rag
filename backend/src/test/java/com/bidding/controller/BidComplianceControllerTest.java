package com.bidding.controller;

import com.bidding.common.BusinessException;
import com.bidding.common.GlobalExceptionHandler;
import com.bidding.common.ResultCode;
import com.bidding.common.Roles;
import com.bidding.dto.BidComplianceCheckRequest;
import com.bidding.entity.Bid;
import com.bidding.entity.BidComplianceReport;
import com.bidding.entity.BidComplianceReviewAudit;
import com.bidding.entity.TenderDocument;
import com.bidding.entity.TenderProject;
import com.bidding.entity.User;
import com.bidding.mapper.BidComplianceReportMapper;
import com.bidding.mapper.BidComplianceReviewAuditMapper;
import com.bidding.mapper.BidMapper;
import com.bidding.mapper.TenderDocumentMapper;
import com.bidding.mapper.TenderProjectMapper;
import com.bidding.security.LoginUser;
import com.bidding.service.AiGovernanceService;
import com.bidding.service.BidComplianceService;
import com.bidding.service.RagProxyService;
import com.bidding.service.TenderUnitResolver;
import com.bidding.vo.BidVO;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.PropertyNamingStrategies;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.mockito.ArgumentCaptor;
import org.mockito.Mock;
import org.mockito.junit.jupiter.MockitoExtension;
import org.springframework.http.MediaType;
import org.springframework.http.converter.json.MappingJackson2HttpMessageConverter;
import org.springframework.security.authentication.UsernamePasswordAuthenticationToken;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.setup.MockMvcBuilders;

import java.math.BigDecimal;
import java.time.LocalDate;
import java.time.LocalDateTime;
import java.util.List;
import java.util.Map;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyInt;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.doThrow;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.patch;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

@ExtendWith(MockitoExtension.class)
class BidComplianceControllerTest {

    @Mock
    private BidMapper bidMapper;

    @Mock
    private TenderProjectMapper tenderProjectMapper;

    @Mock
    private TenderDocumentMapper tenderDocumentMapper;

    @Mock
    private BidComplianceReportMapper bidComplianceReportMapper;

    @Mock
    private BidComplianceReviewAuditMapper bidComplianceReviewAuditMapper;

    @Mock
    private TenderUnitResolver tenderUnitResolver;

    @Mock
    private RagProxyService ragProxyService;

    @Mock
    private AiGovernanceService aiGovernanceService;

    private ObjectMapper objectMapper;
    private MockMvc mockMvc;

    private TenderProject sampleProject;
    private Bid sampleBid;

    @BeforeEach
    void setUp() {
        this.objectMapper = new ObjectMapper();
        this.objectMapper.registerModule(new com.fasterxml.jackson.datatype.jsr310.JavaTimeModule());
        this.objectMapper.setPropertyNamingStrategy(PropertyNamingStrategies.SNAKE_CASE);

        BidComplianceService bidComplianceService = new BidComplianceService(
                bidMapper,
                tenderProjectMapper,
                tenderDocumentMapper,
                bidComplianceReportMapper,
                ragProxyService,
                this.objectMapper,
                bidComplianceReviewAuditMapper
        );

        BidComplianceController controller = new BidComplianceController(
                bidMapper,
                tenderProjectMapper,
                tenderUnitResolver,
                bidComplianceService,
                aiGovernanceService
        );

        this.mockMvc = MockMvcBuilders.standaloneSetup(controller)
                .setControllerAdvice(new GlobalExceptionHandler())
                .setMessageConverters(new MappingJackson2HttpMessageConverter(this.objectMapper))
                .build();

        sampleProject = new TenderProject();
        sampleProject.setId(100L);
        sampleProject.setTenderUnitId(200L);
        sampleProject.setProjectNumber("TP-2026-001");
        sampleProject.setEquipmentName("医用DSA血管造影系统");
        sampleProject.setStatus("open");

        sampleBid = new Bid();
        sampleBid.setId(10L);
        sampleBid.setTenderProjectId(100L);
        sampleBid.setManufacturerId(500L);
        sampleBid.setTotalAmount(new BigDecimal("6180000.00"));
        sampleBid.setWarrantyPeriod("36个月");
        sampleBid.setStatus("submitted");
    }

    @AfterEach
    void tearDown() {
        SecurityContextHolder.clearContext();
    }

    private void authenticate(Long userId, String role) {
        User user = new User();
        user.setId(userId);
        user.setUsername("user_" + userId);
        user.setRole(role);
        LoginUser loginUser = new LoginUser(user);
        UsernamePasswordAuthenticationToken auth =
                new UsernamePasswordAuthenticationToken(loginUser, null, loginUser.getAuthorities());
        SecurityContextHolder.getContext().setAuthentication(auth);
    }

    // ── 1. 权限拦截测试 ────────────────────────────────────────────────────────

    @Test
    void triggerComplianceCheck_unauthorized_returns401() throws Exception {
        // 未登录直接请求
        mockMvc.perform(post("/api/bids/10/compliance-check")
                        .contentType(MediaType.APPLICATION_JSON))
                .andExpect(status().isUnauthorized());
    }

    @Test
    void triggerComplianceCheck_bidNotFound_returns404() throws Exception {
        authenticate(1L, Roles.ADMIN);
        when(bidMapper.selectById(999L)).thenReturn(null);

        mockMvc.perform(post("/api/bids/999/compliance-check")
                        .contentType(MediaType.APPLICATION_JSON))
                .andExpect(status().isNotFound());
    }

    @Test
    void triggerComplianceCheck_forbiddenForManufacturer() throws Exception {
        authenticate(50L, Roles.MANUFACTURER);
        when(bidMapper.selectById(10L)).thenReturn(sampleBid);
        when(tenderProjectMapper.selectById(100L)).thenReturn(sampleProject);

        mockMvc.perform(post("/api/bids/10/compliance-check")
                        .contentType(MediaType.APPLICATION_JSON))
                .andExpect(status().isForbidden())
                .andExpect(jsonPath("$.code").value(403));
    }

    @Test
    void triggerComplianceCheck_forbiddenForOtherTenderUnit() throws Exception {
        // 招标单位 201L 试图查看招标单位 200L 项目名下的投标
        authenticate(21L, Roles.TENDER);
        when(bidMapper.selectById(10L)).thenReturn(sampleBid);
        when(tenderProjectMapper.selectById(100L)).thenReturn(sampleProject);
        when(tenderUnitResolver.currentTenderUnitId()).thenReturn(201L);

        mockMvc.perform(post("/api/bids/10/compliance-check")
                        .contentType(MediaType.APPLICATION_JSON))
                .andExpect(status().isForbidden())
                .andExpect(jsonPath("$.message").value("无权访问非本单位项目的合规报告"));
    }

    // ── 2. 正常触发自查与偏离表生成 ──────────────────────────────────────────────

    @Test
    void triggerComplianceCheck_successForAdmin() throws Exception {
        authenticate(1L, Roles.ADMIN);
        when(bidMapper.selectById(10L)).thenReturn(sampleBid);
        when(tenderProjectMapper.selectById(100L)).thenReturn(sampleProject);

        Map<String, Object> pythonResult = Map.of(
                "tender_id", 100,
                "bid_id", 10,
                "overall_status", "PASS",
                "summary", "合规审查全部通过",
                "pass_count", 8,
                "fail_count", 0,
                "risk_count", 0,
                "disqualification_items", List.of(),
                "technical_deviation_table", List.of(),
                "business_deviation_table", List.of()
        );
        when(ragProxyService.analyzeCompliance(eq(100L), any(), eq(10L), any())).thenReturn(pythonResult);

        mockMvc.perform(post("/api/bids/10/compliance-check")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{}"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.code").value(200))
                .andExpect(jsonPath("$.data.overall_status").value("PASS"))
                .andExpect(jsonPath("$.data.pass_count").value(8))
                .andExpect(jsonPath("$.data.summary").value("合规审查全部通过"));
    }

    @Test
    void triggerComplianceCheck_successForOwnerTenderUnit() throws Exception {
        authenticate(20L, Roles.TENDER);
        when(bidMapper.selectById(10L)).thenReturn(sampleBid);
        when(tenderProjectMapper.selectById(100L)).thenReturn(sampleProject);
        when(tenderUnitResolver.currentTenderUnitId()).thenReturn(200L);

        Map<String, Object> pythonResult = Map.of(
                "tender_id", 100,
                "bid_id", 10,
                "overall_status", "RISK",
                "summary", "存在部分偏离风险",
                "pass_count", 6,
                "fail_count", 1,
                "risk_count", 1,
                "disqualification_items", List.of(),
                "technical_deviation_table", List.of(),
                "business_deviation_table", List.of()
        );
        when(ragProxyService.analyzeCompliance(eq(100L), any(), eq(10L), any())).thenReturn(pythonResult);

        mockMvc.perform(post("/api/bids/10/compliance-check")
                        .contentType(MediaType.APPLICATION_JSON))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.code").value(200))
                .andExpect(jsonPath("$.data.overall_status").value("RISK"))
                .andExpect(jsonPath("$.data.fail_count").value(1));
    }

    // ── 3. 查询单条投标合规报告 ──────────────────────────────────────────────────

    @Test
    void getComplianceReport_successAndRestoresAgentStats_forbidsManufacturer() throws Exception {
        authenticate(50L, Roles.MANUFACTURER);
        when(bidMapper.selectById(10L)).thenReturn(sampleBid);
        when(tenderProjectMapper.selectById(100L)).thenReturn(sampleProject);
        mockMvc.perform(get("/api/bids/10/compliance-report"))
                .andExpect(status().isForbidden());

        authenticate(20L, Roles.TENDER);
        when(tenderUnitResolver.currentTenderUnitId()).thenReturn(200L);

        BidComplianceReport report = new BidComplianceReport();
        report.setId(1L);
        report.setTenderId(100L);
        report.setBidId(10L);
        report.setOverallStatus("PASS");
        report.setSummary("合规通过");
        report.setPassCount(10);
        report.setFailCount(0);
        report.setRiskCount(0);
        report.setReviewCount(2);
        report.setAgentStatsJson("{\"llm_calls\":3,\"escalated_items\":2}");
        when(bidComplianceReportMapper.selectOne(any())).thenReturn(report);

        mockMvc.perform(get("/api/bids/10/compliance-report"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.code").value(200))
                .andExpect(jsonPath("$.data.id").value(1))
                .andExpect(jsonPath("$.data.overall_status").value("PASS"))
                .andExpect(jsonPath("$.data.review_count").value(2))
                .andExpect(jsonPath("$.data.agent_stats.llm_calls").value(3));
    }

    // ── 4. 招标方横向对比汇总测试 ──────────────────────────────────────────────

    @Test
    void getTenderComplianceSummary_forbiddenForManufacturer() throws Exception {
        // 厂家严禁查看整个项目的横向对比汇总
        authenticate(50L, Roles.MANUFACTURER);
        when(tenderProjectMapper.selectById(100L)).thenReturn(sampleProject);

        mockMvc.perform(get("/api/tenders/100/bids-compliance-summary"))
                .andExpect(status().isForbidden())
                .andExpect(jsonPath("$.message").value("只有项目招标方与评委有权查看横向合规比对"));
    }

    @Test
    void getTenderComplianceSummary_successForTenderUnit() throws Exception {
        authenticate(20L, Roles.TENDER);
        when(tenderProjectMapper.selectById(100L)).thenReturn(sampleProject);
        when(tenderUnitResolver.currentTenderUnitId()).thenReturn(200L);

        BidVO vo1 = new BidVO();
        vo1.setId(10L);
        vo1.setManufacturerName("领航科技");
        vo1.setTotalAmount(new BigDecimal("6180000.00"));
        vo1.setWarrantyPeriod("36个月");
        vo1.setBidDate(LocalDate.now());
        vo1.setStatus("submitted");

        when(bidMapper.selectBidVOList(100L)).thenReturn(List.of(vo1));

        BidComplianceReport report = new BidComplianceReport();
        report.setId(1L);
        report.setBidId(10L);
        report.setOverallStatus("PASS");
        report.setSummary("自查通过");
        report.setPassCount(10);
        report.setFailCount(0);
        report.setRiskCount(0);
        report.setUpdatedAt(LocalDateTime.now());
        when(bidComplianceReportMapper.selectOne(any())).thenReturn(report);

        mockMvc.perform(get("/api/tenders/100/bids-compliance-summary"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.code").value(200))
                .andExpect(jsonPath("$.data[0].bidId").value(10))
                .andExpect(jsonPath("$.data[0].manufacturerName").value("领航科技"))
                .andExpect(jsonPath("$.data[0].overallStatus").value("PASS"))
                .andExpect(jsonPath("$.data[0].hasReport").value(true));
    }

    @Test
    void triggerComplianceCheck_resolvesBoundBidDocIdAndForwardsBidContent() throws Exception {
        authenticate(20L, Roles.TENDER);
        sampleBid.setBidDocument("doc:998877:投标文件.pdf");
        when(bidMapper.selectById(10L)).thenReturn(sampleBid);
        when(tenderProjectMapper.selectById(100L)).thenReturn(sampleProject);
        when(tenderUnitResolver.currentTenderUnitId()).thenReturn(200L);

        TenderDocument tenderDoc = new TenderDocument();
        tenderDoc.setDocId(112233L);
        tenderDoc.setTenderId(100L);
        tenderDoc.setStatus("ready");
        when(tenderDocumentMapper.selectOne(any())).thenReturn(tenderDoc);

        Map<String, Object> pythonResult = Map.of(
                "tender_id", 100,
                "bid_id", 10,
                "overall_status", "PASS",
                "summary", "已按绑定 bid_doc_id 与 bid_content 完成比对",
                "pass_count", 5,
                "fail_count", 0,
                "risk_count", 0,
                "disqualification_items", List.of(),
                "technical_deviation_table", List.of(),
                "business_deviation_table", List.of()
        );
        when(ragProxyService.analyzeCompliance(
                eq(100L), eq(112233L), eq(10L), eq(998877L), eq("承诺质保期36个月")))
                .thenReturn(pythonResult);

        mockMvc.perform(post("/api/bids/10/compliance-check")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{\"bid_content\":\"承诺质保期36个月\"}"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.code").value(200))
                .andExpect(jsonPath("$.data.overall_status").value("PASS"));

        verify(ragProxyService).analyzeCompliance(100L, 112233L, 10L, 998877L, "承诺质保期36个月");
    }

    @Test
    void triggerComplianceCheck_preservesNeedsReviewAndAgentTraceMetadataWithoutTruncation() throws Exception {
        authenticate(20L, Roles.TENDER);
        when(bidMapper.selectById(10L)).thenReturn(sampleBid);
        when(tenderProjectMapper.selectById(100L)).thenReturn(sampleProject);
        when(tenderUnitResolver.currentTenderUnitId()).thenReturn(200L);

        Map<String, Object> traceItem = Map.of(
                "item_no", "T-01",
                "parameter_name", "主轴转速精度",
                "status", "NEEDS_REVIEW",
                "review_mode", "AGENT_ESCALATED",
                "agent_trace", Map.of(
                        "iterations", 2,
                        "tool_calls", List.of("retrieve_bid_chunks", "verify_numeric_tolerance"),
                        "notes", "需要人工复核单位换算与实测报告附件"
                )
        );
        Map<String, Object> pythonResult = Map.ofEntries(
                Map.entry("tender_id", 100),
                Map.entry("bid_id", 10),
                Map.entry("overall_status", "NEEDS_REVIEW"),
                Map.entry("summary", "存在 1 项条款需人工复核"),
                Map.entry("pass_count", 4),
                Map.entry("fail_count", 0),
                Map.entry("risk_count", 0),
                Map.entry("review_count", 1),
                Map.entry("review_required_items", List.of(traceItem)),
                Map.entry("agent_stats", Map.of("llm_calls", 3, "fallback_count", 0, "escalated_items", 1)),
                Map.entry("disqualification_items", List.of()),
                Map.entry("technical_deviation_table", List.of(traceItem)),
                Map.entry("business_deviation_table", List.of())
        );
        when(ragProxyService.analyzeCompliance(eq(100L), any(), eq(10L), any())).thenReturn(pythonResult);

        mockMvc.perform(post("/api/bids/10/compliance-check")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{}"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.code").value(200))
                .andExpect(jsonPath("$.data.overall_status").value("NEEDS_REVIEW"))
                .andExpect(jsonPath("$.data.review_count").value(1))
                .andExpect(jsonPath("$.data.agent_stats_json").exists())
                .andExpect(jsonPath("$.data.review_required_items[0].review_mode").value("AGENT_ESCALATED"))
                .andExpect(jsonPath("$.data.review_required_items[0].agent_trace.iterations").value(2))
                .andExpect(jsonPath("$.data.agent_stats.llm_calls").value(3))
                .andExpect(jsonPath("$.data.technical_deviation_table").value(
                        org.hamcrest.Matchers.containsString("AGENT_ESCALATED")))
                .andExpect(jsonPath("$.data.technical_deviation_table").value(
                        org.hamcrest.Matchers.containsString("agent_trace")));
    }

    @Test
    void triggerComplianceCheck_whenRateLimited_returns429() throws Exception {
        authenticate(20L, Roles.TENDER);
        when(bidMapper.selectById(10L)).thenReturn(sampleBid);
        when(tenderProjectMapper.selectById(100L)).thenReturn(sampleProject);
        when(tenderUnitResolver.currentTenderUnitId()).thenReturn(200L);

        doThrow(new BusinessException(ResultCode.TOO_MANY_REQUESTS, "个人 AI 调用过于频繁"))
                .when(aiGovernanceService).checkAndConsumeQuota(20L, 100L, "compliance_check");

        mockMvc.perform(post("/api/bids/10/compliance-check")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{}"))
                .andExpect(status().isTooManyRequests())
                .andExpect(jsonPath("$.code").value(429));
    }

    @Test
    void getTenderComplianceSummary_includesReviewCount() throws Exception {
        authenticate(20L, Roles.TENDER);
        when(tenderProjectMapper.selectById(100L)).thenReturn(sampleProject);
        when(tenderUnitResolver.currentTenderUnitId()).thenReturn(200L);

        BidVO bidVO = new BidVO();
        bidVO.setId(10L);
        bidVO.setManufacturerName("青禾云联");
        bidVO.setTotalAmount(new BigDecimal("4850000.00"));
        bidVO.setStatus("submitted");
        when(bidMapper.selectBidVOList(100L)).thenReturn(List.of(bidVO));

        BidComplianceReport report = new BidComplianceReport();
        report.setId(55L);
        report.setTenderId(100L);
        report.setBidId(10L);
        report.setOverallStatus("RISK");
        report.setSummary("1项需人工复核");
        report.setPassCount(4);
        report.setFailCount(0);
        report.setRiskCount(1);
        report.setReviewCount(1);
        when(bidComplianceReportMapper.selectOne(any())).thenReturn(report);

        mockMvc.perform(get("/api/tenders/100/bids-compliance-summary"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.code").value(200))
                .andExpect(jsonPath("$.data[0].reviewCount").value(1));
    }

    // ── 5. NEEDS_REVIEW 人工裁决与乐观锁审计闭环测试 ──────────────────────────────

    @Test
    void decideComplianceItem_needsReviewToCompliant_updatesReportAndWritesAudit() throws Exception {
        authenticate(20L, Roles.TENDER);
        when(bidMapper.selectById(10L)).thenReturn(sampleBid);
        when(tenderProjectMapper.selectById(100L)).thenReturn(sampleProject);
        when(tenderUnitResolver.currentTenderUnitId()).thenReturn(200L);

        String techJson = objectMapper.writeValueAsString(List.of(
                Map.of("item_no", "T-01", "parameter_name", "主轴转速精度", "status", "NEEDS_REVIEW",
                        "is_starred", false, "deviation_desc", "检索置信度不足"),
                Map.of("item_no", "T-02", "parameter_name", "电源电压", "status", "COMPLIANT",
                        "is_starred", false, "deviation_desc", "完全响应")
        ));
        BidComplianceReport report = new BidComplianceReport();
        report.setId(77L);
        report.setTenderId(100L);
        report.setBidId(10L);
        report.setOverallStatus("RISK");
        report.setTechnicalDeviationTable(techJson);
        report.setBusinessDeviationTable("[]");
        report.setDisqualificationItems("[]");
        report.setPassCount(1);
        report.setFailCount(0);
        report.setRiskCount(0);
        report.setReviewCount(1);
        report.setVersion(0);

        when(bidComplianceReportMapper.selectOne(any())).thenReturn(report);
        when(bidComplianceReportMapper.updateWithOptimisticLock(any(BidComplianceReport.class), eq(0))).thenReturn(1);

        String body = "{\"table_type\":\"technical\",\"item_index\":0,"
                + "\"decision\":\"COMPLIANT\",\"reason\":\"已核对投标文件附件实测报告\",\"expected_version\":0}";

        mockMvc.perform(patch("/api/bids/10/compliance-items/decision")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content(body))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.code").value(200))
                .andExpect(jsonPath("$.data.overall_status").value("PASS"))
                .andExpect(jsonPath("$.data.pass_count").value(2))
                .andExpect(jsonPath("$.data.review_count").value(0))
                .andExpect(jsonPath("$.data.version").value(1));

        ArgumentCaptor<BidComplianceReviewAudit> auditCaptor = ArgumentCaptor.forClass(BidComplianceReviewAudit.class);
        verify(bidComplianceReviewAuditMapper).insert(auditCaptor.capture());
        BidComplianceReviewAudit savedAudit = auditCaptor.getValue();
        assertEquals(77L, savedAudit.getReportId());
        assertEquals("technical", savedAudit.getTableType());
        assertEquals(0, savedAudit.getClauseIndex());
        assertEquals("主轴转速精度", savedAudit.getClauseName());
        assertEquals("NEEDS_REVIEW", savedAudit.getPreviousStatus());
        assertEquals("COMPLIANT", savedAudit.getNewStatus());
        assertEquals("user_20", savedAudit.getReviewerUsername());
    }

    @Test
    void decideComplianceItem_starredToNegativeDeviation_updatesDisqualificationAndFail() throws Exception {
        authenticate(1L, Roles.ADMIN);
        when(bidMapper.selectById(10L)).thenReturn(sampleBid);
        when(tenderProjectMapper.selectById(100L)).thenReturn(sampleProject);

        String busJson = objectMapper.writeValueAsString(List.of(
                Map.of("item_no", "B-01", "parameter_name", "★质保期", "category", "商务条款",
                        "status", "NEEDS_REVIEW", "is_starred", true, "deviation_desc", "未明确承诺")
        ));
        BidComplianceReport report = new BidComplianceReport();
        report.setId(88L);
        report.setTenderId(100L);
        report.setBidId(10L);
        report.setOverallStatus("RISK");
        report.setTechnicalDeviationTable("[]");
        report.setBusinessDeviationTable(busJson);
        report.setDisqualificationItems("[]");
        report.setPassCount(0);
        report.setFailCount(0);
        report.setRiskCount(0);
        report.setReviewCount(1);
        report.setVersion(2);

        when(bidComplianceReportMapper.selectOne(any())).thenReturn(report);
        when(bidComplianceReportMapper.updateWithOptimisticLock(any(BidComplianceReport.class), eq(2))).thenReturn(1);

        String body = "{\"table_type\":\"business\",\"item_index\":0,"
                + "\"decision\":\"NEGATIVE_DEVIATION\",\"reason\":\"实际承诺质保期不足24个月\",\"expected_version\":2}";

        mockMvc.perform(patch("/api/bids/10/compliance-items/decision")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content(body))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.code").value(200))
                .andExpect(jsonPath("$.data.overall_status").value("FAIL"))
                .andExpect(jsonPath("$.data.fail_count").value(1))
                .andExpect(jsonPath("$.data.review_count").value(0))
                .andExpect(jsonPath("$.data.version").value(3))
                .andExpect(jsonPath("$.data.disqualification_items").value(
                        org.hamcrest.Matchers.containsString("★质保期")));
    }

    @Test
    void decideComplianceItem_optimisticLockConflict_returns409() throws Exception {
        authenticate(20L, Roles.TENDER);
        when(bidMapper.selectById(10L)).thenReturn(sampleBid);
        when(tenderProjectMapper.selectById(100L)).thenReturn(sampleProject);
        when(tenderUnitResolver.currentTenderUnitId()).thenReturn(200L);

        String techJson = objectMapper.writeValueAsString(List.of(
                Map.of("item_no", "T-01", "parameter_name", "主轴转速", "status", "NEEDS_REVIEW")
        ));
        BidComplianceReport report = new BidComplianceReport();
        report.setId(79L);
        report.setTenderId(100L);
        report.setBidId(10L);
        report.setOverallStatus("RISK");
        report.setTechnicalDeviationTable(techJson);
        report.setBusinessDeviationTable("[]");
        report.setDisqualificationItems("[]");
        report.setReviewCount(1);
        report.setVersion(1);

        when(bidComplianceReportMapper.selectOne(any())).thenReturn(report);
        when(bidComplianceReportMapper.updateWithOptimisticLock(any(BidComplianceReport.class), anyInt())).thenReturn(0);

        String body = "{\"table_type\":\"technical\",\"item_index\":0,"
                + "\"decision\":\"COMPLIANT\",\"reason\":\"并发冲突验证\",\"expected_version\":0}";

        mockMvc.perform(patch("/api/bids/10/compliance-items/decision")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content(body))
                .andExpect(status().isConflict())
                .andExpect(jsonPath("$.code").value(409));

        verify(bidComplianceReviewAuditMapper, never()).insert(any(BidComplianceReviewAudit.class));
    }

    @Test
    void decideComplianceItem_andListAudits_forbiddenForOtherTenderUnit() throws Exception {
        authenticate(21L, Roles.TENDER);
        when(bidMapper.selectById(10L)).thenReturn(sampleBid);
        when(tenderProjectMapper.selectById(100L)).thenReturn(sampleProject);
        when(tenderUnitResolver.currentTenderUnitId()).thenReturn(201L);

        String body = "{\"table_type\":\"technical\",\"item_index\":0,"
                + "\"decision\":\"COMPLIANT\",\"reason\":\"越权尝试\"}";

        mockMvc.perform(patch("/api/bids/10/compliance-items/decision")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content(body))
                .andExpect(status().isForbidden())
                .andExpect(jsonPath("$.code").value(403));

        mockMvc.perform(get("/api/bids/10/compliance-audits"))
                .andExpect(status().isForbidden())
                .andExpect(jsonPath("$.code").value(403));
    }

    @Test
    void listComplianceAudits_successForOwnerTenderUnit() throws Exception {
        authenticate(20L, Roles.TENDER);
        when(bidMapper.selectById(10L)).thenReturn(sampleBid);
        when(tenderProjectMapper.selectById(100L)).thenReturn(sampleProject);
        when(tenderUnitResolver.currentTenderUnitId()).thenReturn(200L);

        BidComplianceReviewAudit audit = new BidComplianceReviewAudit();
        audit.setId(1L);
        audit.setReportId(77L);
        audit.setBidId(10L);
        audit.setTenderId(100L);
        audit.setTableType("technical");
        audit.setClauseIndex(0);
        audit.setClauseName("主轴转速精度");
        audit.setPreviousStatus("NEEDS_REVIEW");
        audit.setNewStatus("COMPLIANT");
        audit.setDecisionReason("核实合格");
        audit.setReviewerUserId(20L);
        audit.setReviewerUsername("user_20");
        audit.setDecidedAt(LocalDateTime.now());
        when(bidComplianceReviewAuditMapper.selectList(any())).thenReturn(List.of(audit));

        mockMvc.perform(get("/api/bids/10/compliance-audits"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.code").value(200))
                .andExpect(jsonPath("$.data[0].clause_name").value("主轴转速精度"))
                .andExpect(jsonPath("$.data[0].new_status").value("COMPLIANT"))
                .andExpect(jsonPath("$.data[0].reviewer_username").value("user_20"));
    }
}
