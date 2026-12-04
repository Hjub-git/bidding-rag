package com.bidding.service;

import com.bidding.config.RagClientConfig;
import com.bidding.entity.TenderDocument;
import com.bidding.mapper.TenderAnalysisMapper;
import com.bidding.mapper.TenderDocumentMapper;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.mockito.ArgumentCaptor;
import org.mockito.Mock;
import org.mockito.junit.jupiter.MockitoExtension;
import org.springframework.mock.web.MockMultipartFile;
import org.springframework.scheduling.concurrent.ThreadPoolTaskExecutor;
import org.springframework.test.util.ReflectionTestUtils;

import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;

import static org.junit.jupiter.api.Assertions.assertDoesNotThrow;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.lenient;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.times;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

/**
 * 验证 RagUploadService 启动期僵尸 ingesting 文档恢复逻辑。
 */
@ExtendWith(MockitoExtension.class)
class RagUploadServiceTest {

    @Mock
    private TenderDocumentMapper tenderDocumentMapper;

    @Mock
    private TenderAnalysisMapper tenderAnalysisMapper;

    @Mock
    private RagClientConfig ragClientConfig;

    @Mock
    private HttpClient httpClient;

    @Mock
    private ThreadPoolTaskExecutor ingestExecutor;

    private RagUploadService ragUploadService;

    @BeforeEach
    void setUp() {
        ragUploadService = new RagUploadService(
                tenderDocumentMapper,
                tenderAnalysisMapper,
                new ObjectMapper(),
                ragClientConfig,
                httpClient,
                ingestExecutor
        );
    }

    @Test
    void recoverStaleIngestingDocuments_marksStaleRowsFailed() {
        TenderDocument d1 = new TenderDocument();
        d1.setId(1L);
        d1.setTenderId(100L);
        d1.setDocId(5001L);
        d1.setFileName("招标文件.pdf");
        d1.setStatus("ingesting");

        TenderDocument d2 = new TenderDocument();
        d2.setId(2L);
        d2.setTenderId(101L);
        d2.setDocId(5002L);
        d2.setFileName("投标文件.pdf");
        d2.setStatus("ingesting");

        when(tenderDocumentMapper.selectList(any())).thenReturn(List.of(d1, d2));

        ragUploadService.recoverStaleIngestingDocuments();

        ArgumentCaptor<TenderDocument> captor = ArgumentCaptor.forClass(TenderDocument.class);
        verify(tenderDocumentMapper, times(2)).updateById(captor.capture());
        List<TenderDocument> updated = captor.getAllValues();
        assertEquals("failed", updated.get(0).getStatus());
        assertEquals("failed", updated.get(1).getStatus());
    }

    @Test
    void recoverStaleIngestingDocuments_swallowsDbExceptionWithoutFailingStartup() {
        when(tenderDocumentMapper.selectList(any())).thenThrow(new RuntimeException("DB not ready"));
        assertDoesNotThrow(() -> ragUploadService.recoverStaleIngestingDocuments());
    }

    @Test
    @SuppressWarnings("unchecked")
    void uploadAndUploadBidDocument_setExactDocTypeAndBidIdIsolation() throws Exception {
        Path tempDir = Files.createTempDirectory("rag-upload-doctype-test");
        try {
            ReflectionTestUtils.setField(ragUploadService, "dataRoot", tempDir.toString());
            lenient().when(ragClientConfig.getPythonBaseUrl()).thenReturn("http://127.0.0.1:8000");
            lenient().when(ragClientConfig.getInternalToken()).thenReturn("token");

            HttpResponse<String> okResp = (HttpResponse<String>) mock(HttpResponse.class);
            when(okResp.statusCode()).thenReturn(200);
            when(okResp.body()).thenReturn("{\"chunks\":12,\"page_count\":5}");
            when(httpClient.send(any(HttpRequest.class), eq(HttpResponse.BodyHandlers.ofString())))
                    .thenReturn(okResp);

            MockMultipartFile tenderFile = new MockMultipartFile(
                    "file", "招标文件.pdf", "application/pdf", "%PDF-1.4".getBytes(StandardCharsets.UTF_8));
            MockMultipartFile bidFile = new MockMultipartFile(
                    "file", "投标文件.pdf", "application/pdf", "%PDF-1.4".getBytes(StandardCharsets.UTF_8));

            ragUploadService.upload(100L, tenderFile, false);
            ragUploadService.uploadBidDocument(100L, 55L, bidFile, false);

            ArgumentCaptor<TenderDocument> captor = ArgumentCaptor.forClass(TenderDocument.class);
            verify(tenderDocumentMapper, times(2)).insert(captor.capture());
            List<TenderDocument> inserted = captor.getAllValues();

            assertEquals("TENDER", inserted.get(0).getDocType());
            assertEquals(null, inserted.get(0).getBidId());
            assertEquals("BID", inserted.get(1).getDocType());
            assertEquals(55L, inserted.get(1).getBidId());
        } finally {
            // cleanup temp files quietly
            try (var stream = Files.walk(tempDir)) {
                stream.sorted((a, b) -> b.compareTo(a)).forEach(p -> {
                    try { Files.deleteIfExists(p); } catch (Exception ignored) {}
                });
            }
        }
    }
}
