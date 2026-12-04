package com.bidding.controller;

import com.bidding.common.Result;
import com.bidding.dto.TenderDocDraftUpdateRequest;
import com.bidding.dto.TenderDocGenRequest;
import com.bidding.entity.TenderProject;
import com.bidding.security.SecurityUtil;
import com.bidding.service.RagPermissionService;
import com.bidding.service.TenderDocGenService;
import lombok.RequiredArgsConstructor;
import org.springframework.http.ContentDisposition;
import org.springframework.http.HttpHeaders;
import org.springframework.http.MediaType;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.PutMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RestController;

import java.nio.charset.StandardCharsets;
import java.util.List;
import java.util.Map;

/**
 * Phase 2（场景 6：招标文件智能生成）REST 控制器。
 *
 * <p>归属权限铁律：所有带 {@code tenderId} 的读/写接口全部先经
 * {@link RagPermissionService#assertCanUpload(Long)} 校验——仅允许 ADMIN 或该项目归属的招标单位访问，
 * 厂家及非归属招标单位一律 403。
 */
@RestController
@RequiredArgsConstructor
public class TenderDocGenController {

    private static final MediaType DOCX_MEDIA_TYPE =
            MediaType.parseMediaType(TenderDocGenService.DOCX_CONTENT_TYPE);

    private final RagPermissionService ragPermissionService;
    private final TenderDocGenService tenderDocGenService;

    /** 1. 获取可用招标文件模板列表（已通过 SecurityConfig 要求登录）。 */
    @GetMapping("/api/tenders/docgen/templates")
    public Result<Object> listTemplates() {
        return Result.ok(tenderDocGenService.listTemplates());
    }

    /** 2. 查询某项目的招标文件草稿列表（按 version DESC）。 */
    @GetMapping("/api/tenders/{tenderId}/drafts")
    public Result<List<Map<String, Object>>> listDrafts(@PathVariable Long tenderId) {
        ragPermissionService.assertCanUpload(tenderId);
        return Result.ok(tenderDocGenService.listDrafts(tenderId));
    }

    /** 查询单条草稿详情（便于前端按需刷新）。 */
    @GetMapping("/api/tenders/{tenderId}/drafts/{draftId}")
    public Result<Map<String, Object>> getDraft(@PathVariable Long tenderId,
                                                @PathVariable Long draftId) {
        ragPermissionService.assertCanUpload(tenderId);
        return Result.ok(tenderDocGenService.getDraft(tenderId, draftId));
    }

    /** 3. 智能生成新版本招标文件草稿。 */
    @PostMapping("/api/tenders/{tenderId}/drafts/generate")
    public Result<Map<String, Object>> generateDraft(@PathVariable Long tenderId,
                                                     @RequestBody(required = false) TenderDocGenRequest request) {
        TenderProject project = ragPermissionService.assertCanUpload(tenderId);
        Long operatorId = SecurityUtil.getCurrentUserId();
        return Result.ok(tenderDocGenService.generateDraft(project, request, operatorId));
    }

    /** 4. 保存人工编辑后的草稿章节，可选同步触发合规自查。 */
    @PutMapping("/api/tenders/{tenderId}/drafts/{draftId}")
    public Result<Map<String, Object>> updateDraft(@PathVariable Long tenderId,
                                                   @PathVariable Long draftId,
                                                   @RequestBody TenderDocDraftUpdateRequest request) {
        TenderProject project = ragPermissionService.assertCanUpload(tenderId);
        return Result.ok(tenderDocGenService.updateDraft(project, draftId, request));
    }

    /** 5. 触发草稿合规自查并持久化最新自查报告。 */
    @PostMapping("/api/tenders/{tenderId}/drafts/{draftId}/audit")
    public Result<Map<String, Object>> auditDraft(@PathVariable Long tenderId,
                                                  @PathVariable Long draftId,
                                                  @RequestBody(required = false) Map<String, Object> options) {
        TenderProject project = ragPermissionService.assertCanUpload(tenderId);
        return Result.ok(tenderDocGenService.auditDraft(project, draftId, options));
    }

    /** 6. 导出草稿为正式 .docx Word 文档。 */
    @GetMapping("/api/tenders/{tenderId}/drafts/{draftId}/export")
    public ResponseEntity<byte[]> exportDraft(@PathVariable Long tenderId,
                                              @PathVariable Long draftId) {
        TenderProject project = ragPermissionService.assertCanUpload(tenderId);
        TenderDocGenService.ExportedDocx exported = tenderDocGenService.exportDraftDocx(project, draftId);
        ContentDisposition disp = ContentDisposition.attachment()
                .filename(exported.fileName(), StandardCharsets.UTF_8)
                .build();
        return ResponseEntity.ok()
                .contentType(DOCX_MEDIA_TYPE)
                .header(HttpHeaders.CONTENT_DISPOSITION, disp.toString())
                .body(exported.bytes());
    }

    /** 7. 定稿并一键发布至 RAG 知识库（导出 .docx → 落盘并向量入库 → 草稿置为 confirmed）。 */
    @PostMapping("/api/tenders/{tenderId}/drafts/{draftId}/publish-to-rag")
    public Result<Map<String, Object>> publishToRag(@PathVariable Long tenderId,
                                                    @PathVariable Long draftId) {
        TenderProject project = ragPermissionService.assertCanUpload(tenderId);
        return Result.ok(tenderDocGenService.publishDraftToRag(project, draftId));
    }
}
