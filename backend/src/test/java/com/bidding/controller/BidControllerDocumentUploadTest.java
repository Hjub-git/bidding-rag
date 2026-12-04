package com.bidding.controller;

import com.bidding.common.BidDocumentRef;
import com.bidding.common.GlobalExceptionHandler;
import com.bidding.common.ResultCode;
import com.bidding.common.Roles;
import com.bidding.config.RagClientConfig;
import com.bidding.entity.Bid;
import com.bidding.entity.Manufacturer;
import com.bidding.entity.TenderDocument;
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
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.PropertyNamingStrategies;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.mockito.ArgumentCaptor;
import org.mockito.Mock;
import org.mockito.junit.jupiter.MockitoExtension;
import org.springframework.http.converter.json.MappingJackson2HttpMessageConverter;
import org.springframework.mock.web.MockMultipartFile;
import org.springframework.security.authentication.UsernamePasswordAuthenticationToken;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.setup.MockMvcBuilders;

import java.net.http.HttpClient;
import java.nio.charset.StandardCharsets;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.multipart;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

/**
 * 投标文件上传端到端契约与权限单元测试：
 * 1. 本投标所属厂家上传成功并回写 doc:<docId>:<fileName> 到 bids.bid_document；
 * 2. 本标段所属招标单位在清标工作台上传成功；
 * 3. 管理员上传放行；
 * 4. 跨单位招标单位上传返回 403；
 * 5. 其他投标厂家上传返回 403；
 * 6. 未登录返回 401。
 */
@ExtendWith(MockitoExtension.class)
class BidControllerDocumentUploadTest {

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

    private MockMvc mockMvc;
    private Bid sampleBid;
    private TenderProject sampleProject;
    private Manufacturer ownerManufacturer;

    @BeforeEach
    void setUp() {
        ObjectMapper objectMapper = new ObjectMapper();
        objectMapper.setPropertyNamingStrategy(PropertyNamingStrategies.SNAKE_CASE);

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

        sampleBid = new Bid();
        sampleBid.setId(10L);
        sampleBid.setTenderProjectId(100L);
        sampleBid.setManufacturerId(500L);
        sampleBid.setStatus("submitted");

        ownerManufacturer = new Manufacturer();
        ownerManufacturer.setId(500L);
        ownerManufacturer.setUserId(50L);
        ownerManufacturer.setStatus("active");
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

    private MockMultipartFile samplePdf() {
        return new MockMultipartFile(
                "file",
                "华东制造_投标文件.pdf",
                "application/pdf",
                "%PDF-1.4 mock bid content".getBytes(StandardCharsets.UTF_8)
        );
    }

    @Test
    void uploadDocument_asManufacturer_returns403() throws Exception {
        authenticate(50L, Roles.MANUFACTURER);
        when(bidMapper.selectById(10L)).thenReturn(sampleBid);

        mockMvc.perform(multipart("/api/bids/10/document").file(samplePdf()))
                .andExpect(status().isForbidden())
                .andExpect(jsonPath("$.code").value(ResultCode.FORBIDDEN.getCode()));

        verify(ragUploadService, never()).uploadBidDocument(any(), any(), any(), eq(false));
        verify(bidMapper, never()).updateById(any(Bid.class));
    }

    @Test
    void uploadDocument_asOwningTenderUnit_succeedsAndBindsBidDocId() throws Exception {
        authenticate(20L, Roles.TENDER);
        when(bidMapper.selectById(10L)).thenReturn(sampleBid);
        when(tenderProjectMapper.selectById(100L)).thenReturn(sampleProject);

        TenderUnit unit = new TenderUnit();
        unit.setId(200L);
        unit.setUserId(20L);
        unit.setStatus("active");
        when(tenderUnitMapper.selectOne(any())).thenReturn(unit);

        TenderDocument doc = new TenderDocument();
        doc.setId(2L);
        doc.setTenderId(100L);
        doc.setDocId(99000789L);
        doc.setFileName("华东制造_投标文件.pdf");
        doc.setChunkCount(28);
        doc.setStatus("ready");
        when(ragUploadService.uploadBidDocument(eq(100L), eq(10L), any(), eq(false))).thenReturn(doc);

        mockMvc.perform(multipart("/api/bids/10/document").file(samplePdf()))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.code").value(200))
                .andExpect(jsonPath("$.data.bidId").value(10))
                .andExpect(jsonPath("$.data.docId").value(99000789L))
                .andExpect(jsonPath("$.data.bidDocId").value(2L))
                .andExpect(jsonPath("$.data.status").value("ready"));

        ArgumentCaptor<Bid> bidCaptor = ArgumentCaptor.forClass(Bid.class);
        verify(bidMapper).updateById(bidCaptor.capture());
        String storedRef = bidCaptor.getValue().getBidDocument();
        assertEquals(99000789L, BidDocumentRef.extractDocId(storedRef));
        assertEquals("华东制造_投标文件.pdf", BidDocumentRef.extractFileName(storedRef));
        assertEquals(2L, bidCaptor.getValue().getBidDocId());
    }

    @Test
    void uploadDocument_asOtherTenderUnit_returns403() throws Exception {
        authenticate(21L, Roles.TENDER);
        when(bidMapper.selectById(10L)).thenReturn(sampleBid);
        when(tenderProjectMapper.selectById(100L)).thenReturn(sampleProject);

        TenderUnit otherUnit = new TenderUnit();
        otherUnit.setId(999L);
        otherUnit.setUserId(21L);
        otherUnit.setStatus("active");
        when(tenderUnitMapper.selectOne(any())).thenReturn(otherUnit);

        mockMvc.perform(multipart("/api/bids/10/document").file(samplePdf()))
                .andExpect(status().isForbidden())
                .andExpect(jsonPath("$.code").value(ResultCode.FORBIDDEN.getCode()));

        verify(ragUploadService, never()).uploadBidDocument(any(), any(), any(), eq(false));
        verify(bidMapper, never()).updateById(any(Bid.class));
    }

    @Test
    void uploadDocument_asAdmin_succeeds() throws Exception {
        authenticate(1L, Roles.ADMIN);
        when(bidMapper.selectById(10L)).thenReturn(sampleBid);
        when(tenderProjectMapper.selectById(100L)).thenReturn(sampleProject);

        TenderDocument doc = new TenderDocument();
        doc.setTenderId(100L);
        doc.setDocId(99000456L);
        doc.setFileName("华东制造_投标文件.pdf");
        doc.setStatus("ingesting");
        when(ragUploadService.uploadBidDocument(eq(100L), eq(10L), any(), eq(true))).thenReturn(doc);

        mockMvc.perform(multipart("/api/bids/10/document")
                        .file(samplePdf())
                        .param("async", "true"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.code").value(200))
                .andExpect(jsonPath("$.data.docId").value(99000456L))
                .andExpect(jsonPath("$.data.status").value("ingesting"));
    }

    @Test
    void uploadDocument_asOtherManufacturer_returns403() throws Exception {
        authenticate(51L, Roles.MANUFACTURER);
        when(bidMapper.selectById(10L)).thenReturn(sampleBid);

        mockMvc.perform(multipart("/api/bids/10/document").file(samplePdf()))
                .andExpect(status().isForbidden())
                .andExpect(jsonPath("$.code").value(ResultCode.FORBIDDEN.getCode()));

        verify(ragUploadService, never()).uploadBidDocument(any(), any(), any(), eq(false));
        verify(bidMapper, never()).updateById(any(Bid.class));
    }

    @Test
    void uploadDocument_unauthenticated_returns401() throws Exception {
        mockMvc.perform(multipart("/api/bids/10/document").file(samplePdf()))
                .andExpect(status().isUnauthorized())
                .andExpect(jsonPath("$.code").value(ResultCode.UNAUTHORIZED.getCode()));
    }
}
