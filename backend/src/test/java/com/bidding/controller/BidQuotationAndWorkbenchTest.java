package com.bidding.controller;

import com.bidding.common.GlobalExceptionHandler;
import com.bidding.common.ResultCode;
import com.bidding.common.Roles;
import com.bidding.config.RagClientConfig;
import com.bidding.entity.Bid;
import com.bidding.entity.Manufacturer;
import com.bidding.entity.TenderProject;
import com.bidding.entity.TenderUnit;
import com.bidding.entity.User;
import com.bidding.mapper.BidMapper;
import com.bidding.mapper.ManufacturerMapper;
import com.bidding.mapper.TenderProjectMapper;
import com.bidding.mapper.TenderUnitMapper;
import com.bidding.security.LoginUser;
import com.bidding.service.RagUploadService;
import com.bidding.service.impl.BidServiceImpl;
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
import org.springframework.mock.web.MockMultipartFile;
import org.springframework.security.authentication.UsernamePasswordAuthenticationToken;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.setup.MockMvcBuilders;

import java.math.BigDecimal;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.time.LocalDate;
import java.util.List;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.lenient;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.multipart;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

/**
 * 分项报价清单上传解析 & 纯清标工作台权限闭环单元测试：
 * 1. POST /api/bids/{bidId}/quotation：正常解析落库返回 items、非法格式 400、跨单位 tender/其他 manufacturer 403、未登录 401；
 * 2. POST /api/bids：工作台 tender 录入投标档案（按 manufacturerId 或 companyName）、跨单位 tender 403；
 * 3. GET /api/tenders/{tenderId}/bids：返回 quotation_file_name 与 quotation_item_count；
 * 4. GET /api/bids/manufacturers：仅限 tender/admin 返回脱敏厂家列表，manufacturer 返回 403。
 */
@ExtendWith(MockitoExtension.class)
class BidQuotationAndWorkbenchTest {

    @Mock
    private BidMapper bidMapper;

    @Mock
    private ManufacturerMapper manufacturerMapper;

    @Mock
    private TenderProjectMapper tenderProjectMapper;

    @Mock
    private TenderUnitMapper tenderUnitMapper;

    @Mock
    private RagUploadService ragUploadService;

    @Mock
    private RagClientConfig ragClientConfig;

    @Mock
    private HttpClient httpClient;

    private ObjectMapper objectMapper;
    private MockMvc mockMvc;
    private TenderProject sampleProject;
    private Bid sampleBid;
    private TenderUnit owningUnit;
    private TenderUnit otherUnit;
    private Manufacturer ownerMfg;

    @BeforeEach
    void setUp() {
        lenient().when(ragClientConfig.getPythonBaseUrl()).thenReturn("http://127.0.0.1:8000");
        lenient().when(ragClientConfig.getInternalToken()).thenReturn("unit-test-internal-token-2026");

        this.objectMapper = new ObjectMapper();
        this.objectMapper.registerModule(new JavaTimeModule());
        this.objectMapper.setPropertyNamingStrategy(PropertyNamingStrategies.SNAKE_CASE);

        BidServiceImpl bidService = new BidServiceImpl(
                bidMapper,
                manufacturerMapper,
                tenderProjectMapper,
                tenderUnitMapper,
                ragUploadService,
                ragClientConfig,
                httpClient,
                objectMapper);
        BidController controller = new BidController(bidService);

        this.mockMvc = MockMvcBuilders.standaloneSetup(controller)
                .setControllerAdvice(new GlobalExceptionHandler())
                .setMessageConverters(new MappingJackson2HttpMessageConverter(objectMapper))
                .build();

        sampleProject = new TenderProject();
        sampleProject.setId(100L);
        sampleProject.setTenderUnitId(200L);
        sampleProject.setStatus("open");
        sampleProject.setDeadline(LocalDate.now().plusDays(30));

        sampleBid = new Bid();
        sampleBid.setId(10L);
        sampleBid.setTenderProjectId(100L);
        sampleBid.setManufacturerId(500L);
        sampleBid.setStatus("submitted");

        owningUnit = new TenderUnit();
        owningUnit.setId(200L);
        owningUnit.setUserId(20L);
        owningUnit.setStatus("active");

        otherUnit = new TenderUnit();
        otherUnit.setId(999L);
        otherUnit.setUserId(21L);
        otherUnit.setStatus("active");

        ownerMfg = new Manufacturer();
        ownerMfg.setId(500L);
        ownerMfg.setUserId(50L);
        ownerMfg.setCompanyName("华东机电有限公司");
        ownerMfg.setBusinessLicense("SECRET-LIC-001");
        ownerMfg.setStatus("active");
    }

    @AfterEach
    void tearDown() {
        SecurityContextHolder.clearContext();
    }

    private void authenticate(Long userId, String role) {
        User u = new User();
        u.setId(userId);
        u.setUsername("user_" + userId);
        u.setRole(role);
        LoginUser loginUser = new LoginUser(u);
        SecurityContextHolder.getContext().setAuthentication(
                new UsernamePasswordAuthenticationToken(loginUser, null, loginUser.getAuthorities()));
    }

    private MockMultipartFile sampleXlsx() {
        return new MockMultipartFile(
                "file",
                "政务云分项报价表.xlsx",
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                new byte[]{0x50, 0x4B, 0x03, 0x04, 0x14, 0x00}
        );
    }

    @Test
    void uploadQuotation_asOwningTender_parsesPersistsAndReturnsItems() throws Exception {
        authenticate(20L, Roles.TENDER);
        when(bidMapper.selectById(10L)).thenReturn(sampleBid);
        when(tenderProjectMapper.selectById(100L)).thenReturn(sampleProject);
        when(tenderUnitMapper.selectOne(any())).thenReturn(owningUnit);

        String pythonRespJson = """
                {
                  "items": [
                    {"item_name": "超融合节点", "unit": "台", "quantity": 4, "unit_price": 250000.0, "total_price": 1000000.0},
                    {"item_name": "云管平台", "unit": "套", "quantity": 1, "unit_price": 320000.0, "total_price": 320000.0}
                  ],
                  "item_count": 2,
                  "total_amount": 1320000.0
                }
                """;
        @SuppressWarnings("unchecked")
        HttpResponse<String> mockResp = (HttpResponse<String>) mock(HttpResponse.class);
        when(mockResp.statusCode()).thenReturn(200);
        when(mockResp.body()).thenReturn(pythonRespJson);
        when(httpClient.send(any(HttpRequest.class), eq(HttpResponse.BodyHandlers.ofString())))
                .thenReturn(mockResp);

        mockMvc.perform(multipart("/api/bids/10/quotation").file(sampleXlsx()))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.code").value(200))
                .andExpect(jsonPath("$.data.bidId").value(10))
                .andExpect(jsonPath("$.data.bid_id").value(10))
                .andExpect(jsonPath("$.data.fileName").value("政务云分项报价表.xlsx"))
                .andExpect(jsonPath("$.data.file_name").value("政务云分项报价表.xlsx"))
                .andExpect(jsonPath("$.data.itemCount").value(2))
                .andExpect(jsonPath("$.data.item_count").value(2))
                .andExpect(jsonPath("$.data.totalAmount").value(1320000.0))
                .andExpect(jsonPath("$.data.total_amount").value(1320000.0))
                .andExpect(jsonPath("$.data.items.length()").value(2))
                .andExpect(jsonPath("$.data.items[0].item_name").value("超融合节点"));

        // 校验发往 Python 的请求地址与内部令牌头
        ArgumentCaptor<HttpRequest> reqCaptor = ArgumentCaptor.forClass(HttpRequest.class);
        verify(httpClient).send(reqCaptor.capture(), eq(HttpResponse.BodyHandlers.ofString()));
        assertEquals("http://127.0.0.1:8000/api/quotation/parse", reqCaptor.getValue().uri().toString());
        assertEquals("unit-test-internal-token-2026",
                reqCaptor.getValue().headers().firstValue("X-Internal-Token").orElse(""));

        // 校验落库 bids.quotation_items_json 与 bids.quotation_file_name
        ArgumentCaptor<Bid> bidCaptor = ArgumentCaptor.forClass(Bid.class);
        verify(bidMapper).updateById(bidCaptor.capture());
        Bid updated = bidCaptor.getValue();
        assertEquals(10L, updated.getId());
        assertEquals("政务云分项报价表.xlsx", updated.getQuotationFileName());
        JsonNode persistedItems = objectMapper.readTree(updated.getQuotationItemsJson());
        assertEquals(2, persistedItems.size());
        assertEquals("超融合节点", persistedItems.get(0).path("item_name").asText());
    }

    @Test
    void uploadQuotation_invalidFormat_returns400() throws Exception {
        authenticate(20L, Roles.TENDER);
        when(bidMapper.selectById(10L)).thenReturn(sampleBid);
        when(tenderProjectMapper.selectById(100L)).thenReturn(sampleProject);
        when(tenderUnitMapper.selectOne(any())).thenReturn(owningUnit);

        MockMultipartFile invalidFile = new MockMultipartFile(
                "file",
                "bad.pdf",
                "application/pdf",
                "%PDF-1.4 invalid".getBytes(StandardCharsets.UTF_8));

        mockMvc.perform(multipart("/api/bids/10/quotation").file(invalidFile))
                .andExpect(status().isBadRequest())
                .andExpect(jsonPath("$.code").value(ResultCode.BAD_REQUEST.getCode()));

        verify(httpClient, never()).send(any(), any());
        verify(bidMapper, never()).updateById(any(Bid.class));
    }

    @Test
    void uploadQuotation_asOtherTenderUnit_returns403() throws Exception {
        authenticate(21L, Roles.TENDER);
        when(bidMapper.selectById(10L)).thenReturn(sampleBid);
        when(tenderProjectMapper.selectById(100L)).thenReturn(sampleProject);
        when(tenderUnitMapper.selectOne(any())).thenReturn(otherUnit);

        mockMvc.perform(multipart("/api/bids/10/quotation").file(sampleXlsx()))
                .andExpect(status().isForbidden())
                .andExpect(jsonPath("$.code").value(ResultCode.FORBIDDEN.getCode()));

        verify(httpClient, never()).send(any(), any());
    }

    @Test
    void uploadQuotation_asManufacturer_returns403() throws Exception {
        authenticate(50L, Roles.MANUFACTURER);
        when(bidMapper.selectById(10L)).thenReturn(sampleBid);

        mockMvc.perform(multipart("/api/bids/10/quotation").file(sampleXlsx()))
                .andExpect(status().isForbidden())
                .andExpect(jsonPath("$.code").value(ResultCode.FORBIDDEN.getCode()));

        verify(httpClient, never()).send(any(), any());
    }

    @Test
    void uploadQuotation_unauthenticated_returns401() throws Exception {
        mockMvc.perform(multipart("/api/bids/10/quotation").file(sampleXlsx()))
                .andExpect(status().isUnauthorized())
                .andExpect(jsonPath("$.code").value(ResultCode.UNAUTHORIZED.getCode()));
    }

    @Test
    void createBid_asOwningTenderWithManufacturerId_succeeds() throws Exception {
        authenticate(20L, Roles.TENDER);
        when(tenderProjectMapper.selectById(100L)).thenReturn(sampleProject);
        when(tenderUnitMapper.selectOne(any())).thenReturn(owningUnit);
        when(manufacturerMapper.selectById(500L)).thenReturn(ownerMfg);
        when(bidMapper.selectCount(any())).thenReturn(0L);
        when(bidMapper.insert(any(Bid.class))).thenAnswer(inv -> {
            Bid b = inv.getArgument(0);
            b.setId(88L);
            return 1;
        });

        String payload = """
                {
                  "tender_project_id": 100,
                  "manufacturer_id": 500,
                  "total_amount": 4850000.00
                }
                """;

        mockMvc.perform(post("/api/bids")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content(payload))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.code").value(200))
                .andExpect(jsonPath("$.data").value(88));

        ArgumentCaptor<Bid> captor = ArgumentCaptor.forClass(Bid.class);
        verify(bidMapper).insert(captor.capture());
        assertEquals(100L, captor.getValue().getTenderProjectId());
        assertEquals(500L, captor.getValue().getManufacturerId());
        assertEquals(new BigDecimal("4850000.00"), captor.getValue().getTotalAmount());
    }

    @Test
    void createBid_asOtherTenderUnit_returns403() throws Exception {
        authenticate(21L, Roles.TENDER);
        when(tenderProjectMapper.selectById(100L)).thenReturn(sampleProject);
        when(tenderUnitMapper.selectOne(any())).thenReturn(otherUnit);

        String payload = """
                {
                  "tender_project_id": 100,
                  "manufacturer_id": 500,
                  "total_amount": 4850000.00
                }
                """;

        mockMvc.perform(post("/api/bids")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content(payload))
                .andExpect(status().isForbidden())
                .andExpect(jsonPath("$.code").value(ResultCode.FORBIDDEN.getCode()));

        verify(bidMapper, never()).insert(any(Bid.class));
    }

    @Test
    void listBidsByTender_returnsQuotationSummaryFields() throws Exception {
        authenticate(20L, Roles.TENDER);
        when(tenderProjectMapper.selectById(100L)).thenReturn(sampleProject);
        when(tenderUnitMapper.selectOne(any())).thenReturn(owningUnit);

        BidVO vo = new BidVO();
        vo.setId(10L);
        vo.setTenderProjectId(100L);
        vo.setManufacturerId(500L);
        vo.setManufacturerName("华东机电有限公司");
        vo.setTotalAmount(new BigDecimal("4850000.00"));
        vo.setQuotationFileName("政务云分项报价表.xlsx");
        vo.setQuotationItemCount(5);
        vo.setStatus("submitted");
        when(bidMapper.selectBidVOList(100L)).thenReturn(List.of(vo));

        mockMvc.perform(get("/api/tenders/100/bids"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.code").value(200))
                .andExpect(jsonPath("$.data[0].id").value(10))
                .andExpect(jsonPath("$.data[0].manufacturer_name").value("华东机电有限公司"))
                .andExpect(jsonPath("$.data[0].quotation_file_name").value("政务云分项报价表.xlsx"))
                .andExpect(jsonPath("$.data[0].quotation_item_count").value(5));
    }

    @Test
    void listManufacturers_allowsTenderAndMasksSensitiveFields_forbidsManufacturer() throws Exception {
        authenticate(20L, Roles.TENDER);
        when(manufacturerMapper.selectList(any())).thenReturn(List.of(ownerMfg));

        String responseBody = mockMvc.perform(get("/api/bids/manufacturers"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.code").value(200))
                .andExpect(jsonPath("$.data[0].id").value(500))
                .andExpect(jsonPath("$.data[0].companyName").value("华东机电有限公司"))
                .andExpect(jsonPath("$.data[0].company_name").value("华东机电有限公司"))
                .andReturn()
                .getResponse()
                .getContentAsString(StandardCharsets.UTF_8);

        assertFalse(responseBody.contains("business_license"));
        assertFalse(responseBody.contains("SECRET-LIC-001"));
        assertTrue(responseBody.contains("华东机电有限公司"));

        // 投标厂家无权读取厂家列表
        authenticate(50L, Roles.MANUFACTURER);
        mockMvc.perform(get("/api/bids/manufacturers"))
                .andExpect(status().isForbidden())
                .andExpect(jsonPath("$.code").value(ResultCode.FORBIDDEN.getCode()));
    }

    @Test
    void createBid_afterDeadlineWithCompanyNameAutoProvisioning_succeeds() throws Exception {
        authenticate(20L, Roles.TENDER);
        sampleProject.setDeadline(LocalDate.now().minusDays(3));
        when(tenderProjectMapper.selectById(100L)).thenReturn(sampleProject);
        when(tenderUnitMapper.selectOne(any())).thenReturn(owningUnit);
        when(manufacturerMapper.selectOne(any())).thenReturn(null);
        when(manufacturerMapper.insert(any(Manufacturer.class))).thenAnswer(inv -> {
            Manufacturer m = inv.getArgument(0);
            m.setId(777L);
            return 1;
        });
        when(bidMapper.selectCount(any())).thenReturn(0L);
        when(bidMapper.insert(any(Bid.class))).thenAnswer(inv -> {
            Bid b = inv.getArgument(0);
            b.setId(99L);
            return 1;
        });

        String payload = """
                {
                  "tender_project_id": 100,
                  "company_name": "新兴精工装备有限公司",
                  "unified_social_credit_code": "91310000MA1FL9999X",
                  "delivery_period": "合同签订后45日历天",
                  "total_amount": 3950000.00
                }
                """;

        mockMvc.perform(post("/api/bids")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content(payload))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.code").value(200))
                .andExpect(jsonPath("$.data").value(99));

        ArgumentCaptor<Manufacturer> mfgCaptor = ArgumentCaptor.forClass(Manufacturer.class);
        verify(manufacturerMapper).insert(mfgCaptor.capture());
        Manufacturer insertedMfg = mfgCaptor.getValue();
        assertEquals(null, insertedMfg.getUserId());
        assertEquals("新兴精工装备有限公司", insertedMfg.getCompanyName());
        assertEquals("91310000MA1FL9999X", insertedMfg.getUnifiedSocialCreditCode());
        assertEquals("待补充", insertedMfg.getLegalPerson());
        assertEquals("active", insertedMfg.getStatus());

        ArgumentCaptor<Bid> bidCaptor = ArgumentCaptor.forClass(Bid.class);
        verify(bidMapper).insert(bidCaptor.capture());
        assertEquals(777L, bidCaptor.getValue().getManufacturerId());
        assertEquals("合同签订后45日历天", bidCaptor.getValue().getDeliveryPeriod());
        assertEquals(null, bidCaptor.getValue().getProductionDate());
        assertEquals(null, bidCaptor.getValue().getDepositPaymentDate());
    }
}
