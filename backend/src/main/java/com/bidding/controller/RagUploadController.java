package com.bidding.controller;

import com.bidding.common.Result;
import com.bidding.entity.TenderDocument;
import com.bidding.service.RagPermissionService;
import com.bidding.service.RagUploadService;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.core.io.FileSystemResource;
import org.springframework.core.io.Resource;
import org.springframework.http.ContentDisposition;
import org.springframework.http.HttpHeaders;
import org.springframework.http.MediaType;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.DeleteMapping;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;
import org.springframework.web.multipart.MultipartFile;

import java.nio.charset.StandardCharsets;
import java.util.List;

/**
 * 招标文件上传、列表查询、删除与原文预览流接口。
 */
@Slf4j
@RestController
@RequiredArgsConstructor
public class RagUploadController {

    private final RagPermissionService ragPermissionService;
    private final RagUploadService ragUploadService;

    @PostMapping(value = "/api/rag/upload", consumes = MediaType.MULTIPART_FORM_DATA_VALUE)
    public Result<TenderDocument> upload(@RequestParam("tender_id") Long tenderId,
                                         @RequestParam("file") MultipartFile file,
                                         @RequestParam(value = "async", defaultValue = "false") boolean asyncMode) {
        ragPermissionService.assertCanUpload(tenderId);
        log.info("上传请求 tender_id={} file={} size={} async={}",
                tenderId, file.getOriginalFilename(), file.getSize(), asyncMode);
        return Result.ok(ragUploadService.upload(tenderId, file, asyncMode));
    }

    @GetMapping("/api/tenders/{tenderId}/documents")
    public Result<List<TenderDocument>> listDocuments(@PathVariable Long tenderId) {
        ragPermissionService.assertCanAsk(tenderId);
        return Result.ok(ragUploadService.listDocuments(tenderId));
    }

    @DeleteMapping("/api/tenders/{tenderId}/documents/{docId}")
    public Result<Void> deleteDocument(@PathVariable Long tenderId, @PathVariable Long docId) {
        ragPermissionService.assertCanUpload(tenderId);
        ragUploadService.deleteDocument(tenderId, docId);
        return Result.ok();
    }

    /** 鉴权原文预览接口（供前端 PDF 内嵌预览跳页使用）。 */
    @GetMapping("/api/tenders/{tenderId}/documents/{docId}/file")
    public ResponseEntity<Resource> previewFile(@PathVariable Long tenderId, @PathVariable Long docId) {
        ragPermissionService.assertCanAsk(tenderId);
        RagUploadService.ResolvedFile rf = ragUploadService.resolveDocumentFile(tenderId, docId);
        MediaType mediaType = rf.fileName().toLowerCase().endsWith(".pdf")
                ? MediaType.APPLICATION_PDF
                : MediaType.APPLICATION_OCTET_STREAM;
        ContentDisposition disp = ContentDisposition.inline()
                .filename(rf.fileName(), StandardCharsets.UTF_8)
                .build();
        return ResponseEntity.ok()
                .contentType(mediaType)
                .header(HttpHeaders.CONTENT_DISPOSITION, disp.toString())
                .body(new FileSystemResource(rf.path()));
    }
}
