package com.bidding.controller;

import com.bidding.common.GlobalExceptionHandler;
import com.bidding.common.ResultCode;
import com.bidding.common.Roles;
import com.bidding.config.RagClientConfig;
import com.bidding.entity.TenderDocDraft;
import com.bidding.entity.TenderDocument;
import com.bidding.entity.TenderProject;
import com.bidding.entity.TenderUnit;
import com.bidding.entity.User;
import com.bidding.mapper.TenderDocDraftMapper;
import com.bidding.mapper.TenderProjectMapper;
import com.bidding.mapper.TenderUnitMapper;
import com.bidding.security.LoginUser;
import com.bidding.service.RagPermissionService;
import com.bidding.service.RagUploadService;
import com.bidding.service.TenderDocGenService;
import com.bidding.service.TenderUnitResolver;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.PropertyNamingStrategies;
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
import org.springframework.security.authentication.UsernamePasswordAuthenticationToken;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.setup.MockMvcBuilders;
import org.springframework.web.multipart.MultipartFile;

import java.io.ByteArrayOutputStream;
import java.math.BigDecimal;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.ByteBuffer;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.time.LocalDate;
import java.util.List;
import java.util.Map;
import java.util.concurrent.Flow;

import static org.junit.jupiter.api.Assertions.assertArrayEquals;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.doAnswer;
import static org.mockito.Mockito.lenient;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.put;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.content;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.header;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

@ExtendWith(MockitoExtension.class)
class TenderDocGenControllerTest {

    @Mock
    private TenderProjectMapper tenderProjectMapper;

    @Mock
    private TenderUnitMapper tenderUnitMapper;

    @Mock
    private TenderDocDraftMapper tenderDocDraftMapper;

    @Mock
    private TenderUnitResolver tenderUnitResolver;

    @Mock
    private RagUploadService ragUploadService;

    @Mock
    private RagClientConfig ragClientConfig;

    @Mock
    private HttpClient httpClient;

    private ObjectMapper objectMapper;
    private MockMvc mockMvc;

    @BeforeEach
    void setUp() {
        lenient().when(ragClientConfig.getPythonBaseUrl()).thenReturn("http://127.0.0.1:8000");
        lenient().when(ragClientConfig.getInternalToken()).thenReturn("unit-test-internal-token-2026");

        this.objectMapper = new ObjectMapper();
        this.objectMapper.setPropertyNamingStrategy(PropertyNamingStrategies.SNAKE_CASE);

        RagPermissionService ragPermissionService =
                new RagPermissionService(tenderProjectMapper, tenderUnitResolver);
        TenderDocGenService tenderDocGenService = new TenderDocGenService(
                tenderProjectMapper,
                tenderUnitMapper,
                tenderDocDraftMapper,
                ragUploadService,
                ragClientConfig,
                httpClient,
                this.objectMapper
        );
        TenderDocGenController controller =
                new TenderDocGenController(ragPermissionService, tenderDocGenService);

        this.mockMvc = MockMvcBuilders.standaloneSetup(controller)
                .setControllerAdvice(new GlobalExceptionHandler())
                .setMessageConverters(
                        new ByteArrayHttpMessageConverter(),
                        new MappingJackson2HttpMessageConverter(this.objectMapper)
                )
                .build();
    }

    @AfterEach
    void tearDown() {
        SecurityContextHolder.clearContext();
    }

    private void authenticate(Long userId, String role) {
        User user = new User();
        user.setId(userId);
        user.setUsername("user_" + userId);
        user.setPassword("hashed");
        user.setRole(role);
        LoginUser loginUser = new LoginUser(user);
        SecurityContextHolder.getContext().setAuthentication(
                new UsernamePasswordAuthenticationToken(loginUser, null, List.of()));
    }

    private TenderProject sampleProject(Long id, Long unitId) {
        TenderProject p = new TenderProject();
        p.setId(id);
        p.setProjectNumber("ZB-2026-088");
        p.setTenderUnitId(unitId);
        p.setEquipmentName("五轴数控加工中心");
        p.setModel("CNC-5X850");
        p.setPackagingRequirements("防潮木箱出口标准包装");
        p.setQuantity(2);
        p.setDeadline(LocalDate.of(2026, 12, 31));
        p.setDeposit(new BigDecimal("50000.00"));
        p.setDescription("用于精密航空零件加工");
        p.setStatus("open");
        p.setTenderMethod("public");
        return p;
    }

    private TenderUnit sampleUnit(Long id, String companyName) {
        TenderUnit u = new TenderUnit();
        u.setId(id);
        u.setCompanyName(companyName);
        u.setStatus("active");
        return u;
    }

    private TenderDocDraft sampleDraft(Long id, Long tenderId, int version) {
        TenderDocDraft d = new TenderDocDraft();
        d.setId(id);
        d.setTenderId(tenderId);
        d.setTemplateId("public_tender");
        d.setVersion(version);
        d.setSectionsJson("[{\"key\":\"notice\",\"title\":\"第一章 招标公告\",\"content\":\"公告正文\"}]");
        d.setAuditJson("{\"passed\":true,\"issues\":[]}");
        d.setAuditPassed(true);
        d.setStatus("audited");
        d.setPromptTokens(500);
        d.setCompletionTokens(1200);
        d.setCreatedBy(10L);
        return d;
    }

    // ────────────────────────── 1. 权限硬隔离 ──────────────────────────

    @Test
    void manufacturerForbiddenOnAllTenderScopedEndpoints() throws Exception {
        when(tenderProjectMapper.selectById(100L)).thenReturn(sampleProject(100L, 200L));
        authenticate(30L, Roles.MANUFACTURER);

        mockMvc.perform(get("/api/tenders/100/drafts"))
                .andExpect(status().isForbidden())
                .andExpect(jsonPath("$.code").value(ResultCode.FORBIDDEN.getCode()));

        mockMvc.perform(post("/api/tenders/100/drafts/generate")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{}"))
                .andExpect(status().isForbidden());

        mockMvc.perform(put("/api/tenders/100/drafts/1")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{\"sections\":[]}"))
                .andExpect(status().isForbidden());

        mockMvc.perform(post("/api/tenders/100/drafts/1/audit"))
                .andExpect(status().isForbidden());

        mockMvc.perform(get("/api/tenders/100/drafts/1/export"))
                .andExpect(status().isForbidden());

        mockMvc.perform(post("/api/tenders/100/drafts/1/publish-to-rag"))
                .andExpect(status().isForbidden());

        verify(httpClient, never()).send(any(), any());
        verify(ragUploadService, never()).upload(any(), any(), eq(false));
    }

    @Test
    void nonOwnerTenderUnitForbiddenReturns403() throws Exception {
        when(tenderProjectMapper.selectById(100L)).thenReturn(sampleProject(100L, 200L));
        when(tenderUnitResolver.currentTenderUnitId()).thenReturn(999L);
        authenticate(21L, Roles.TENDER);

        mockMvc.perform(get("/api/tenders/100/drafts"))
                .andExpect(status().isForbidden())
                .andExpect(jsonPath("$.code").value(ResultCode.FORBIDDEN.getCode()));

        mockMvc.perform(post("/api/tenders/100/drafts/generate")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{}"))
                .andExpect(status().isForbidden());

        mockMvc.perform(post("/api/tenders/100/drafts/1/publish-to-rag"))
                .andExpect(status().isForbidden());

        verify(httpClient, never()).send(any(), any());
        verify(ragUploadService, never()).upload(any(), any(), eq(false));
    }

    @Test
    void ownerTenderUnitAndAdminCanListDrafts() throws Exception {
        when(tenderProjectMapper.selectById(100L)).thenReturn(sampleProject(100L, 200L));
        when(tenderDocDraftMapper.selectList(any())).thenReturn(List.of(sampleDraft(2L, 100L, 2), sampleDraft(1L, 100L, 1)));

        // 归属招标单位放行
        when(tenderUnitResolver.currentTenderUnitId()).thenReturn(200L);
        authenticate(22L, Roles.TENDER);
        mockMvc.perform(get("/api/tenders/100/drafts"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.code").value(ResultCode.SUCCESS.getCode()))
                .andExpect(jsonPath("$.data[0].version").value(2))
                .andExpect(jsonPath("$.data[0].sections[0].title").value("第一章 招标公告"))
                .andExpect(jsonPath("$.data[0].audit.passed").value(true));

        // 管理员放行
        authenticate(1L, Roles.ADMIN);
        mockMvc.perform(get("/api/tenders/100/drafts"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.code").value(ResultCode.SUCCESS.getCode()))
                .andExpect(jsonPath("$.data[1].version").value(1));
    }

    // ────────────────────────── 2. 跨项目草稿越权防护 ──────────────────────────

    @Test
    void crossTenderDraftAccessBlockedWith404() throws Exception {
        // 项目 A = 100，归属单位 200；但 draft 500 实际属于项目 B = 200
        when(tenderProjectMapper.selectById(100L)).thenReturn(sampleProject(100L, 200L));
        when(tenderUnitResolver.currentTenderUnitId()).thenReturn(200L);
        when(tenderDocDraftMapper.selectById(500L)).thenReturn(sampleDraft(500L, 200L, 1));
        authenticate(22L, Roles.TENDER);

        mockMvc.perform(put("/api/tenders/100/drafts/500")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{\"sections\":[{\"key\":\"notice\",\"content\":\"篡改内容\"}]}"))
                .andExpect(status().isNotFound())
                .andExpect(jsonPath("$.code").value(ResultCode.NOT_FOUND.getCode()));

        mockMvc.perform(post("/api/tenders/100/drafts/500/audit"))
                .andExpect(status().isNotFound());

        mockMvc.perform(get("/api/tenders/100/drafts/500/export"))
                .andExpect(status().isNotFound());

        mockMvc.perform(post("/api/tenders/100/drafts/500/publish-to-rag"))
                .andExpect(status().isNotFound());

        verify(tenderDocDraftMapper, never()).updateById(any(TenderDocDraft.class));
        verify(httpClient, never()).send(any(), any());
        verify(ragUploadService, never()).upload(any(), any(), eq(false));
    }

    // ────────────────────────── 3. Generate 参数拼装与版本递增 ──────────────────────────

    @Test
    @SuppressWarnings("unchecked")
    void generateBuildsParamsUpdatesProjectAndIncrementsVersion() throws Exception {
        TenderProject project = sampleProject(100L, 200L);
        when(tenderProjectMapper.selectById(100L)).thenReturn(project);
        when(tenderUnitResolver.currentTenderUnitId()).thenReturn(200L);
        when(tenderUnitMapper.selectById(200L)).thenReturn(sampleUnit(200L, "华东精密装备制造有限公司"));
        when(tenderDocDraftMapper.selectMaxVersion(100L)).thenReturn(2);
        doAnswer(inv -> {
            TenderDocDraft inserted = inv.getArgument(0);
            inserted.setId(88L);
            return 1;
        }).when(tenderDocDraftMapper).insert(any(TenderDocDraft.class));

        HttpResponse<String> pyResp = mock(HttpResponse.class);
        when(pyResp.statusCode()).thenReturn(200);
        when(pyResp.body()).thenReturn("""
                {
                  "template_id": "public_tender",
                  "sections": [{"key": "notice", "title": "第一章 招标公告", "content": "招标公告正文"}],
                  "audit": {"passed": true, "issues": []},
                  "usage": {"prompt_tokens": 900, "completion_tokens": 2100}
                }
                """);
        when(httpClient.send(any(HttpRequest.class), eq(HttpResponse.BodyHandlers.ofString())))
                .thenReturn(pyResp);

        authenticate(22L, Roles.TENDER);

        String reqBody = """
                {
                  "template_id": "public_tender",
                  "budget_limit": 2800000.00,
                  "delivery_period": "合同签订后60日历天",
                  "warranty_period": "验收合格后24个月",
                  "payment_terms": "30%预付款，60%到货款，10%质保金",
                  "tender_method": "public",
                  "scoring_weights": {"price": 30, "technical": 50, "commercial": 20},
                  "qualifications": ["独立法人资格", "ISO9001质量体系认证"]
                }
                """;

        mockMvc.perform(post("/api/tenders/100/drafts/generate")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content(reqBody))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.code").value(ResultCode.SUCCESS.getCode()))
                .andExpect(jsonPath("$.data.id").value(88))
                .andExpect(jsonPath("$.data.version").value(3))
                .andExpect(jsonPath("$.data.template_id").value("public_tender"))
                .andExpect(jsonPath("$.data.status").value("audited"))
                .andExpect(jsonPath("$.data.audit_passed").value(true))
                .andExpect(jsonPath("$.data.sections[0].key").value("notice"))
                .andExpect(jsonPath("$.data.audit.passed").value(true));

        // 1. 校验新扩展参数回写 tender_projects
        ArgumentCaptor<TenderProject> projectUpdateCaptor = ArgumentCaptor.forClass(TenderProject.class);
        verify(tenderProjectMapper).updateById(projectUpdateCaptor.capture());
        TenderProject updatedProj = projectUpdateCaptor.getValue();
        assertEquals(100L, updatedProj.getId());
        assertEquals(0, new BigDecimal("2800000.00").compareTo(updatedProj.getBudgetLimit()));
        assertEquals("合同签订后60日历天", updatedProj.getDeliveryPeriod());
        assertEquals("验收合格后24个月", updatedProj.getWarrantyPeriod());
        assertEquals("30%预付款，60%到货款，10%质保金", updatedProj.getPaymentTerms());
        assertEquals("public", updatedProj.getTenderMethod());

        // 2. 校验发往 Python 的精确 payload、Token 与 3 分钟超时
        ArgumentCaptor<HttpRequest> reqCaptor = ArgumentCaptor.forClass(HttpRequest.class);
        verify(httpClient).send(reqCaptor.capture(), eq(HttpResponse.BodyHandlers.ofString()));
        HttpRequest sent = reqCaptor.getValue();
        assertEquals(URI.create("http://127.0.0.1:8000/api/tender/generate"), sent.uri());
        assertEquals("POST", sent.method());
        assertEquals("unit-test-internal-token-2026", sent.headers().firstValue("X-Internal-Token").orElse(""));
        assertTrue(sent.timeout().isPresent());
        assertEquals(Duration.ofMinutes(3), sent.timeout().get());

        String sentJson = readBody(sent.bodyPublisher().orElseThrow());
        Map<String, Object> sentPayload = objectMapper.readValue(sentJson, Map.class);
        assertEquals(100, ((Number) sentPayload.get("tender_id")).intValue());
        assertEquals("public_tender", sentPayload.get("template_id"));
        assertEquals(List.of("独立法人资格", "ISO9001质量体系认证"), sentPayload.get("qualifications"));
        assertEquals(30, ((Number) ((Map<String, Object>) sentPayload.get("scoring_weights")).get("price")).intValue());
        Map<String, Object> params = (Map<String, Object>) sentPayload.get("params");
        assertEquals("ZB-2026-088", params.get("project_number"));
        assertEquals("华东精密装备制造有限公司", params.get("tender_unit_name"));
        assertEquals("五轴数控加工中心", params.get("equipment_name"));
        assertEquals("CNC-5X850", params.get("model"));
        assertEquals(2, ((Number) params.get("quantity")).intValue());
        assertEquals("2026-12-31", params.get("deadline"));
        assertEquals("合同签订后60日历天", params.get("delivery_period"));
        assertEquals("验收合格后24个月", params.get("warranty_period"));
        assertEquals(List.of("独立法人资格", "ISO9001质量体系认证"), params.get("qualifications"));
        assertEquals(30, ((Number) ((Map<String, Object>) params.get("scoring_weights")).get("price")).intValue());

        // 3. 校验版本号 maxVersion + 1 = 3 落库
        ArgumentCaptor<TenderDocDraft> draftCaptor = ArgumentCaptor.forClass(TenderDocDraft.class);
        verify(tenderDocDraftMapper).insert(draftCaptor.capture());
        TenderDocDraft saved = draftCaptor.getValue();
        assertEquals(100L, saved.getTenderId());
        assertEquals(3, saved.getVersion());
        assertEquals(Boolean.TRUE, saved.getAuditPassed());
        assertEquals(900, saved.getPromptTokens());
        assertEquals(2100, saved.getCompletionTokens());
        assertEquals(22L, saved.getCreatedBy());
    }

    // ────────────────────────── 4. 编辑草稿 & 顺带触发自查 ──────────────────────────

    @Test
    @SuppressWarnings("unchecked")
    void updateDraftWithRunAuditTruePersistsSectionsAndAuditReport() throws Exception {
        when(tenderProjectMapper.selectById(100L)).thenReturn(sampleProject(100L, 200L));
        when(tenderDocDraftMapper.selectById(10L)).thenReturn(sampleDraft(10L, 100L, 1));
        when(tenderUnitMapper.selectById(200L)).thenReturn(sampleUnit(200L, "华东精密装备制造有限公司"));

        HttpResponse<String> pyResp = mock(HttpResponse.class);
        when(pyResp.statusCode()).thenReturn(200);
        when(pyResp.body()).thenReturn("""
                {"passed": false, "issues": [{"severity": "high", "message": "保证金超过2%法定上限"}]}
                """);
        when(httpClient.send(any(HttpRequest.class), eq(HttpResponse.BodyHandlers.ofString())))
                .thenReturn(pyResp);

        authenticate(1L, Roles.ADMIN);

        mockMvc.perform(put("/api/tenders/100/drafts/10")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("""
                                {
                                  "sections": [{"key": "notice", "title": "第一章", "content": "人工修订正文"}],
                                  "run_audit": true
                                }
                                """))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.status").value("audited"))
                .andExpect(jsonPath("$.data.audit_passed").value(false))
                .andExpect(jsonPath("$.data.audit.issues[0].severity").value("high"));

        ArgumentCaptor<TenderDocDraft> updateCaptor = ArgumentCaptor.forClass(TenderDocDraft.class);
        verify(tenderDocDraftMapper).updateById(updateCaptor.capture());
        assertEquals("audited", updateCaptor.getValue().getStatus());
        assertFalse(updateCaptor.getValue().getAuditPassed());
        assertTrue(updateCaptor.getValue().getSectionsJson().contains("人工修订正文"));
    }

    @Test
    @SuppressWarnings("unchecked")
    void auditEndpointCallsPythonAuditAndUpdatesDraftStatusToAudited() throws Exception {
        TenderDocDraft existing = sampleDraft(11L, 100L, 1);
        existing.setStatus("draft");
        existing.setAuditPassed(false);
        when(tenderProjectMapper.selectById(100L)).thenReturn(sampleProject(100L, 200L));
        when(tenderUnitResolver.currentTenderUnitId()).thenReturn(200L);
        when(tenderUnitMapper.selectById(200L)).thenReturn(sampleUnit(200L, "华东精密装备制造有限公司"));
        when(tenderDocDraftMapper.selectById(11L)).thenReturn(existing);

        HttpResponse<String> pyResp = mock(HttpResponse.class);
        when(pyResp.statusCode()).thenReturn(200);
        when(pyResp.body()).thenReturn("""
                {"passed": true, "issues": [], "summary": "全部合规规则检查通过"}
                """);
        when(httpClient.send(any(HttpRequest.class), eq(HttpResponse.BodyHandlers.ofString())))
                .thenReturn(pyResp);

        authenticate(22L, Roles.TENDER);

        mockMvc.perform(post("/api/tenders/100/drafts/11/audit"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.code").value(ResultCode.SUCCESS.getCode()))
                .andExpect(jsonPath("$.data.draft_id").value(11))
                .andExpect(jsonPath("$.data.status").value("audited"))
                .andExpect(jsonPath("$.data.audit_passed").value(true))
                .andExpect(jsonPath("$.data.audit.passed").value(true))
                .andExpect(jsonPath("$.data.summary").value("全部合规规则检查通过"));

        ArgumentCaptor<HttpRequest> reqCaptor = ArgumentCaptor.forClass(HttpRequest.class);
        verify(httpClient).send(reqCaptor.capture(), eq(HttpResponse.BodyHandlers.ofString()));
        assertEquals(URI.create("http://127.0.0.1:8000/api/tender/audit"), reqCaptor.getValue().uri());

        ArgumentCaptor<TenderDocDraft> updateCaptor = ArgumentCaptor.forClass(TenderDocDraft.class);
        verify(tenderDocDraftMapper).updateById(updateCaptor.capture());
        assertEquals("audited", updateCaptor.getValue().getStatus());
        assertEquals(Boolean.TRUE, updateCaptor.getValue().getAuditPassed());
    }

    // ────────────────────────── 5. 导出 Word & 模板代理 ──────────────────────────

    @Test
    @SuppressWarnings("unchecked")
    void templatesProxyAndExportDocxReturnExpectedResponses() throws Exception {
        HttpResponse<String> tplResp = mock(HttpResponse.class);
        when(tplResp.statusCode()).thenReturn(200);
        when(tplResp.body()).thenReturn("{\"templates\":[{\"id\":\"public_tender\",\"name\":\"公开招标文件标准模板\"}]}");
        when(httpClient.send(any(HttpRequest.class), eq(HttpResponse.BodyHandlers.ofString())))
                .thenReturn(tplResp);

        authenticate(1L, Roles.ADMIN);
        mockMvc.perform(get("/api/tenders/docgen/templates"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.templates[0].id").value("public_tender"));

        // export-docx
        byte[] fakeDocx = new byte[]{0x50, 0x4B, 0x03, 0x04, 0x14, 0x00};
        when(tenderProjectMapper.selectById(100L)).thenReturn(sampleProject(100L, 200L));
        when(tenderDocDraftMapper.selectById(10L)).thenReturn(sampleDraft(10L, 100L, 1));

        HttpResponse<byte[]> exportResp = mock(HttpResponse.class);
        when(exportResp.statusCode()).thenReturn(200);
        when(exportResp.body()).thenReturn(fakeDocx);
        when(httpClient.send(any(HttpRequest.class), eq(HttpResponse.BodyHandlers.ofByteArray())))
                .thenReturn(exportResp);

        mockMvc.perform(get("/api/tenders/100/drafts/10/export"))
                .andExpect(status().isOk())
                .andExpect(content().contentType(TenderDocGenService.DOCX_CONTENT_TYPE))
                .andExpect(header().string(HttpHeaders.CONTENT_DISPOSITION, org.hamcrest.Matchers.containsString("attachment")))
                .andExpect(content().bytes(fakeDocx));
    }

    // ────────────────────────── 6. Publish-to-RAG 闭环 ──────────────────────────

    @Test
    @SuppressWarnings("unchecked")
    void publishToRagExportsDocxIngestsSyncAndMarksDraftConfirmed() throws Exception {
        byte[] fakeDocx = "PK\u0003\u0004fake-docx-binary-content".getBytes(StandardCharsets.UTF_8);

        when(tenderProjectMapper.selectById(100L)).thenReturn(sampleProject(100L, 200L));
        when(tenderUnitResolver.currentTenderUnitId()).thenReturn(200L);
        when(tenderDocDraftMapper.selectById(10L)).thenReturn(sampleDraft(10L, 100L, 2));

        HttpResponse<byte[]> exportResp = mock(HttpResponse.class);
        when(exportResp.statusCode()).thenReturn(200);
        when(exportResp.body()).thenReturn(fakeDocx);
        when(httpClient.send(any(HttpRequest.class), eq(HttpResponse.BodyHandlers.ofByteArray())))
                .thenReturn(exportResp);

        TenderDocument ingestedDoc = new TenderDocument();
        ingestedDoc.setId(77L);
        ingestedDoc.setTenderId(100L);
        ingestedDoc.setDocId(99001122L);
        ingestedDoc.setFileName("ZB-2026-088_五轴数控加工中心_招标文件_v2.docx");
        ingestedDoc.setChunkCount(42);
        ingestedDoc.setStatus("ready");
        when(ragUploadService.upload(eq(100L), any(MultipartFile.class), eq(false)))
                .thenReturn(ingestedDoc);

        authenticate(22L, Roles.TENDER);

        mockMvc.perform(post("/api/tenders/100/drafts/10/publish-to-rag"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.code").value(ResultCode.SUCCESS.getCode()))
                .andExpect(jsonPath("$.data.draft_id").value(10))
                .andExpect(jsonPath("$.data.status").value("confirmed"))
                .andExpect(jsonPath("$.data.document.doc_id").value(99001122L))
                .andExpect(jsonPath("$.data.document.status").value("ready"))
                .andExpect(jsonPath("$.data.document.chunk_count").value(42));

        // 1. 校验调 Python /api/tender/export-docx 及精确 payload (title / project_number / sections)
        ArgumentCaptor<HttpRequest> reqCaptor = ArgumentCaptor.forClass(HttpRequest.class);
        verify(httpClient).send(reqCaptor.capture(), eq(HttpResponse.BodyHandlers.ofByteArray()));
        assertEquals(URI.create("http://127.0.0.1:8000/api/tender/export-docx"), reqCaptor.getValue().uri());
        assertEquals("unit-test-internal-token-2026",
                reqCaptor.getValue().headers().firstValue("X-Internal-Token").orElse(""));
        Map<String, Object> exportPayload = objectMapper.readValue(
                readBody(reqCaptor.getValue().bodyPublisher().orElseThrow()), Map.class);
        assertEquals("五轴数控加工中心招标文件", exportPayload.get("title"));
        assertEquals("ZB-2026-088", exportPayload.get("project_number"));
        assertTrue(exportPayload.get("sections") instanceof List<?>);

        // 2. 校验传给 RagUploadService 的自定义内存 MultipartFile（绝非 spring-test MockMultipartFile）
        ArgumentCaptor<MultipartFile> fileCaptor = ArgumentCaptor.forClass(MultipartFile.class);
        verify(ragUploadService).upload(eq(100L), fileCaptor.capture(), eq(false));
        MultipartFile uploaded = fileCaptor.getValue();
        assertNotEquals("org.springframework.mock.web.MockMultipartFile", uploaded.getClass().getName());
        assertTrue(uploaded.getOriginalFilename() != null && uploaded.getOriginalFilename().endsWith(".docx"));
        assertEquals(TenderDocGenService.DOCX_CONTENT_TYPE, uploaded.getContentType());
        assertArrayEquals(fakeDocx, uploaded.getBytes());

        // 3. 校验草稿状态更新为 confirmed
        ArgumentCaptor<TenderDocDraft> draftCaptor = ArgumentCaptor.forClass(TenderDocDraft.class);
        verify(tenderDocDraftMapper).updateById(draftCaptor.capture());
        assertEquals(10L, draftCaptor.getValue().getId());
        assertEquals("confirmed", draftCaptor.getValue().getStatus());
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
