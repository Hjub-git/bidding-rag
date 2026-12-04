package com.bidding.service;

import com.baomidou.mybatisplus.core.conditions.query.LambdaQueryWrapper;
import com.bidding.common.BusinessException;
import com.bidding.common.ResultCode;
import com.bidding.config.RagClientConfig;
import com.bidding.dto.TenderDocDraftUpdateRequest;
import com.bidding.dto.TenderDocGenRequest;
import com.bidding.entity.TenderDocDraft;
import com.bidding.entity.TenderDocument;
import com.bidding.entity.TenderProject;
import com.bidding.entity.TenderUnit;
import com.bidding.mapper.TenderDocDraftMapper;
import com.bidding.mapper.TenderProjectMapper;
import com.bidding.mapper.TenderUnitMapper;
import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import lombok.extern.slf4j.Slf4j;
import org.springframework.stereotype.Service;
import org.springframework.util.StringUtils;
import org.springframework.web.multipart.MultipartFile;

import java.io.ByteArrayInputStream;
import java.io.File;
import java.io.IOException;
import java.io.InputStream;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;
import java.time.format.DateTimeFormatter;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * 招标文件智能生成、合规自查、人工编辑、Word 导出与一键入库闭环服务。
 */
@Slf4j
@Service
public class TenderDocGenService {

    public static final String DOCX_CONTENT_TYPE =
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document";
    private static final String DEFAULT_TEMPLATE_ID = "public_tender";
    private static final DateTimeFormatter DATETIME_FMT = DateTimeFormatter.ofPattern("yyyy-MM-dd HH:mm:ss");

    private final TenderProjectMapper tenderProjectMapper;
    private final TenderUnitMapper tenderUnitMapper;
    private final TenderDocDraftMapper tenderDocDraftMapper;
    private final RagUploadService ragUploadService;
    private final RagClientConfig ragClientConfig;
    private final HttpClient httpClient;
    private final ObjectMapper objectMapper;

    public TenderDocGenService(TenderProjectMapper tenderProjectMapper,
                               TenderUnitMapper tenderUnitMapper,
                               TenderDocDraftMapper tenderDocDraftMapper,
                               RagUploadService ragUploadService,
                               RagClientConfig ragClientConfig,
                               HttpClient ragHttpClient,
                               ObjectMapper objectMapper) {
        this.tenderProjectMapper = tenderProjectMapper;
        this.tenderUnitMapper = tenderUnitMapper;
        this.tenderDocDraftMapper = tenderDocDraftMapper;
        this.ragUploadService = ragUploadService;
        this.ragClientConfig = ragClientConfig;
        this.httpClient = ragHttpClient;
        this.objectMapper = objectMapper;
    }

    /** 代理 Python 侧可用招标模板列表。 */
    public Object listTemplates() {
        try {
            HttpRequest req = HttpRequest.newBuilder(
                            URI.create(ragClientConfig.getPythonBaseUrl() + "/api/tender/templates"))
                    .timeout(Duration.ofSeconds(30))
                    .header("X-Internal-Token", ragClientConfig.getInternalToken())
                    .GET()
                    .build();

            HttpResponse<String> resp = httpClient.send(req, HttpResponse.BodyHandlers.ofString());
            if (resp.statusCode() != 200) {
                log.warn("获取招标模板列表失败 status={} body={}", resp.statusCode(), truncate(resp.body()));
                throw mapUpstreamError(resp.statusCode(), resp.body(), "获取招标模板列表失败");
            }
            return objectMapper.readValue(resp.body(), Object.class);
        } catch (BusinessException e) {
            throw e;
        } catch (Exception e) {
            log.warn("调用招标模板服务异常: {}", e.toString());
            throw new BusinessException(ResultCode.INTERNAL_ERROR, "调用招标模板服务失败");
        }
    }

    /** 查询指定项目的全部草稿（按 version DESC）。 */
    public List<Map<String, Object>> listDrafts(Long tenderId) {
        List<TenderDocDraft> drafts = tenderDocDraftMapper.selectList(
                new LambdaQueryWrapper<TenderDocDraft>()
                        .eq(TenderDocDraft::getTenderId, tenderId)
                        .orderByDesc(TenderDocDraft::getVersion));
        return drafts.stream().map(this::toDraftResponse).toList();
    }

    /** 查询单条草稿详情（强制校验归属 tenderId）。 */
    public Map<String, Object> getDraft(Long tenderId, Long draftId) {
        TenderDocDraft draft = loadOwnedDraft(tenderId, draftId);
        return toDraftResponse(draft);
    }

    /**
     * 生成招标文件草稿：
     * 1. 若请求携带新扩展参数则回写更新 tender_projects；
     * 2. 加载关联 TenderUnit.companyName 作 tender_unit_name，组装精确 payload 调 Python /api/tender/generate（3 分钟超时）；
     * 3. 以 maxVersion + 1 插入 tender_doc_drafts 并返回结构化结果。
     */
    @SuppressWarnings("unchecked")
    public Map<String, Object> generateDraft(TenderProject project,
                                             TenderDocGenRequest request,
                                             Long operatorUserId) {
        TenderDocGenRequest req = request != null ? request : new TenderDocGenRequest();
        String templateId = StringUtils.hasText(req.getTemplateId())
                ? req.getTemplateId().trim()
                : DEFAULT_TEMPLATE_ID;

        applyExtensionOverrides(project, req);
        Map<String, Object> params = buildProjectParams(project, req);

        Map<String, Object> payload = new LinkedHashMap<>();
        payload.put("tender_id", project.getId());
        payload.put("template_id", templateId);
        payload.put("params", params);
        if (req.getScoringWeights() != null) {
            payload.put("scoring_weights", req.getScoringWeights());
        }
        if (req.getQualifications() != null) {
            payload.put("qualifications", req.getQualifications());
        }
        payload.put("run_audit", req.getRunAudit() != null ? req.getRunAudit() : Boolean.TRUE);
        payload.put("run_soft_rules", req.getRunSoftRules() != null ? req.getRunSoftRules() : Boolean.TRUE);

        Map<String, Object> pyResp = postJsonToPython(
                "/api/tender/generate", payload, Duration.ofMinutes(3), "招标文件智能生成服务异常");

        Object sectionsObj = pyResp.get("sections");
        if (sectionsObj == null) {
            throw new BusinessException(ResultCode.INTERNAL_ERROR, "招标文件生成服务未返回有效章节内容");
        }
        Object auditObj = pyResp.get("audit");
        boolean auditPassed = extractAuditPassed(pyResp, auditObj);
        String resolvedTemplateId = pyResp.get("template_id") instanceof String s && !s.isBlank()
                ? s.trim()
                : templateId;
        int promptTokens = extractTokenCount(pyResp, "prompt_tokens");
        int completionTokens = extractTokenCount(pyResp, "completion_tokens");

        Integer maxVersion = tenderDocDraftMapper.selectMaxVersion(project.getId());
        int nextVersion = (maxVersion == null ? 0 : maxVersion) + 1;

        TenderDocDraft draft = new TenderDocDraft();
        draft.setTenderId(project.getId());
        draft.setTemplateId(resolvedTemplateId);
        draft.setVersion(nextVersion);
        draft.setSectionsJson(writeJson(sectionsObj));
        draft.setAuditJson(auditObj != null ? writeJson(auditObj) : null);
        draft.setAuditPassed(auditPassed);
        draft.setStatus(auditObj != null ? "audited" : "draft");
        draft.setPromptTokens(promptTokens);
        draft.setCompletionTokens(completionTokens);
        draft.setCreatedBy(operatorUserId);

        tenderDocDraftMapper.insert(draft);
        log.info("招标文件草稿已生成 tender_id={} draft_id={} version={} template={} audit_passed={}",
                project.getId(), draft.getId(), draft.getVersion(), resolvedTemplateId, auditPassed);

        return toDraftResponse(draft);
    }

    /**
     * 人工编辑草稿章节；校验 draft 归属 tenderId，保存 sections_json，
     * 若 run_audit == true 则顺带触发合规自查并更新 audit_json / audit_passed / status。
     */
    public Map<String, Object> updateDraft(TenderProject project,
                                           Long draftId,
                                           TenderDocDraftUpdateRequest request) {
        TenderDocDraft draft = loadOwnedDraft(project.getId(), draftId);
        if (request == null || request.getSections() == null) {
            throw new BusinessException(ResultCode.BAD_REQUEST, "章节内容不能为空");
        }

        draft.setSectionsJson(writeJson(request.getSections()));

        if (Boolean.TRUE.equals(request.getRunAudit())) {
            Map<String, Object> auditResp = callPythonAudit(project, draft.getTemplateId(), request.getSections(), null);
            boolean auditPassed = extractAuditPassed(auditResp, auditResp);
            draft.setAuditJson(writeJson(auditResp));
            draft.setAuditPassed(auditPassed);
            draft.setStatus("audited");
            accumulateTokens(draft, auditResp);
        } else {
            draft.setStatus("draft");
        }

        tenderDocDraftMapper.updateById(draft);
        return toDraftResponse(draft);
    }

    /**
     * 对指定草稿触发合规自查：校验归属 → 调 Python POST /api/tender/audit →
     * 更新 audit_json、audit_passed、status="audited" 并返回最新自查报告。
     */
    public Map<String, Object> auditDraft(TenderProject project, Long draftId) {
        return auditDraft(project, draftId, null);
    }

    public Map<String, Object> auditDraft(TenderProject project, Long draftId, Map<String, Object> options) {
        TenderDocDraft draft = loadOwnedDraft(project.getId(), draftId);
        Object sectionsObj = parseJsonRequired(draft.getSectionsJson());

        Map<String, Object> auditResp = callPythonAudit(project, draft.getTemplateId(), sectionsObj, options);
        boolean auditPassed = extractAuditPassed(auditResp, auditResp);

        draft.setAuditJson(writeJson(auditResp));
        draft.setAuditPassed(auditPassed);
        draft.setStatus("audited");
        accumulateTokens(draft, auditResp);
        tenderDocDraftMapper.updateById(draft);

        Map<String, Object> result = new LinkedHashMap<>();
        result.put("id", draft.getId());
        result.put("draft_id", draft.getId());
        result.put("tender_id", project.getId());
        result.put("version", draft.getVersion());
        result.put("status", "audited");
        result.put("audit_passed", auditPassed);
        result.put("audit", auditResp);
        for (Map.Entry<String, Object> entry : auditResp.entrySet()) {
            result.putIfAbsent(entry.getKey(), entry.getValue());
        }
        return result;
    }

    /** 导出草稿为正式 .docx 字节流（校验归属）。 */
    public ExportedDocx exportDraftDocx(TenderProject project, Long draftId) {
        TenderDocDraft draft = loadOwnedDraft(project.getId(), draftId);
        byte[] docxBytes = callPythonExportDocx(project, draft);
        String fileName = buildDocxFileName(project, draft);
        return new ExportedDocx(fileName, docxBytes);
    }

    /**
     * 全流程闭环：校验归属 → 导出正式 .docx → 用内存 MultipartFile 喂给 RagUploadService.upload(tenderId, file, false)
     * 落盘至 tender_documents 并同步向量化入库 → 更新草稿状态为 confirmed。
     */
    public Map<String, Object> publishDraftToRag(TenderProject project, Long draftId) {
        TenderDocDraft draft = loadOwnedDraft(project.getId(), draftId);
        byte[] docxBytes = callPythonExportDocx(project, draft);
        String fileName = buildDocxFileName(project, draft);

        MultipartFile docxFile = new InMemoryMultipartFile("file", fileName, DOCX_CONTENT_TYPE, docxBytes);
        TenderDocument document = ragUploadService.upload(project.getId(), docxFile, false);

        draft.setStatus("confirmed");
        tenderDocDraftMapper.updateById(draft);
        log.info("招标文件草稿已定稿入库 tender_id={} draft_id={} doc_id={} file={}",
                project.getId(), draft.getId(), document != null ? document.getDocId() : null, fileName);

        Map<String, Object> result = new LinkedHashMap<>();
        result.put("draft_id", draft.getId());
        result.put("status", "confirmed");
        result.put("document", document);
        return result;
    }

    /** 跨项目草稿越权防护：draft 不存在或 tender_id 不匹配一律 404。 */
    private TenderDocDraft loadOwnedDraft(Long tenderId, Long draftId) {
        TenderDocDraft draft = tenderDocDraftMapper.selectById(draftId);
        if (draft == null || !tenderId.equals(draft.getTenderId())) {
            throw new BusinessException(ResultCode.NOT_FOUND, "招标文件草稿不存在");
        }
        return draft;
    }

    /** 若请求携带了扩展参数，回写更新 tender_projects 并同步刷新内存对象。 */
    private void applyExtensionOverrides(TenderProject project, TenderDocGenRequest req) {
        TenderProject update = new TenderProject();
        update.setId(project.getId());
        boolean changed = false;

        if (req.getBudgetLimit() != null) {
            update.setBudgetLimit(req.getBudgetLimit());
            project.setBudgetLimit(req.getBudgetLimit());
            changed = true;
        }
        if (StringUtils.hasText(req.getDeliveryPeriod())) {
            String v = req.getDeliveryPeriod().trim();
            update.setDeliveryPeriod(v);
            project.setDeliveryPeriod(v);
            changed = true;
        }
        if (StringUtils.hasText(req.getWarrantyPeriod())) {
            String v = req.getWarrantyPeriod().trim();
            update.setWarrantyPeriod(v);
            project.setWarrantyPeriod(v);
            changed = true;
        }
        if (StringUtils.hasText(req.getPaymentTerms())) {
            String v = req.getPaymentTerms().trim();
            update.setPaymentTerms(v);
            project.setPaymentTerms(v);
            changed = true;
        }
        if (StringUtils.hasText(req.getTenderMethod())) {
            String v = req.getTenderMethod().trim();
            update.setTenderMethod(v);
            project.setTenderMethod(v);
            changed = true;
        }

        if (changed) {
            tenderProjectMapper.updateById(update);
        }
    }

    /** 组装传给 Python 生成/自查/导出接口的项目结构化参数。 */
    private Map<String, Object> buildProjectParams(TenderProject project, TenderDocGenRequest req) {
        String tenderUnitName = "";
        if (project.getTenderUnitId() != null) {
            TenderUnit unit = tenderUnitMapper.selectById(project.getTenderUnitId());
            if (unit != null && unit.getCompanyName() != null) {
                tenderUnitName = unit.getCompanyName();
            }
        }

        Map<String, Object> params = new LinkedHashMap<>();
        params.put("tender_id", project.getId());
        params.put("project_number", project.getProjectNumber());
        params.put("tender_unit_name", tenderUnitName);
        params.put("equipment_name", project.getEquipmentName());
        params.put("model", project.getModel());
        params.put("packaging_requirements", project.getPackagingRequirements());
        params.put("quantity", project.getQuantity());
        params.put("deadline", project.getDeadline() != null ? project.getDeadline().toString() : null);
        params.put("deposit", project.getDeposit());
        params.put("description", project.getDescription());
        params.put("budget_limit", project.getBudgetLimit());
        params.put("delivery_period", project.getDeliveryPeriod());
        params.put("warranty_period", project.getWarrantyPeriod());
        params.put("payment_terms", project.getPaymentTerms());
        params.put("tender_method", StringUtils.hasText(project.getTenderMethod())
                ? project.getTenderMethod()
                : "public");

        if (req != null) {
            if (req.getScoringWeights() != null) {
                params.put("scoring_weights", req.getScoringWeights());
            }
            if (req.getQualifications() != null) {
                params.put("qualifications", req.getQualifications());
            }
            if (StringUtils.hasText(req.getExtraRequirements())) {
                params.put("extra_requirements", req.getExtraRequirements().trim());
            }
        }
        return params;
    }

    private Map<String, Object> callPythonAudit(TenderProject project,
                                                String templateId,
                                                Object sectionsObj,
                                                Map<String, Object> options) {
        Map<String, Object> payload = new LinkedHashMap<>();
        payload.put("tender_id", project.getId());
        payload.put("template_id", StringUtils.hasText(templateId) ? templateId : DEFAULT_TEMPLATE_ID);
        payload.put("params", buildProjectParams(project, null));
        payload.put("sections", sectionsObj);
        if (options != null) {
            if (options.get("scoring_weights") != null) {
                payload.put("scoring_weights", options.get("scoring_weights"));
            }
            if (options.get("run_soft_rules") instanceof Boolean b) {
                payload.put("run_soft_rules", b);
            }
        }
        return postJsonToPython("/api/tender/audit", payload, Duration.ofMinutes(2), "招标文件合规自查服务异常");
    }

    private byte[] callPythonExportDocx(TenderProject project, TenderDocDraft draft) {
        Object sectionsObj = parseJsonRequired(draft.getSectionsJson());
        String docTitle = StringUtils.hasText(project.getEquipmentName())
                ? project.getEquipmentName().trim() + "招标文件"
                : "招标文件";
        Map<String, Object> payload = new LinkedHashMap<>();
        payload.put("title", docTitle);
        payload.put("project_number", project.getProjectNumber() != null ? project.getProjectNumber() : "");
        payload.put("sections", sectionsObj);

        try {
            HttpRequest request = HttpRequest.newBuilder(
                            URI.create(ragClientConfig.getPythonBaseUrl() + "/api/tender/export-docx"))
                    .timeout(Duration.ofMinutes(2))
                    .header("Content-Type", "application/json")
                    .header("X-Internal-Token", ragClientConfig.getInternalToken())
                    .POST(HttpRequest.BodyPublishers.ofString(writeJson(payload), StandardCharsets.UTF_8))
                    .build();

            HttpResponse<byte[]> resp = httpClient.send(request, HttpResponse.BodyHandlers.ofByteArray());
            if (resp.statusCode() != 200) {
                String bodyStr = resp.body() != null ? new String(resp.body(), StandardCharsets.UTF_8) : "";
                log.warn("Word 导出上游失败 tender_id={} draft_id={} status={} body={}",
                        project.getId(), draft.getId(), resp.statusCode(), truncate(bodyStr));
                throw mapUpstreamError(resp.statusCode(), bodyStr, "导出 Word 招标文件失败");
            }
            byte[] bytes = resp.body();
            if (bytes == null || bytes.length == 0) {
                throw new BusinessException(ResultCode.INTERNAL_ERROR, "导出 Word 招标文件为空");
            }
            return bytes;
        } catch (BusinessException e) {
            throw e;
        } catch (Exception e) {
            log.warn("Word 导出调用异常 tender_id={} draft_id={}: {}", project.getId(), draft.getId(), e.toString());
            throw new BusinessException(ResultCode.INTERNAL_ERROR, "调用 Word 导出服务失败");
        }
    }

    @SuppressWarnings("unchecked")
    private Map<String, Object> postJsonToPython(String path,
                                                 Map<String, Object> payload,
                                                 Duration timeout,
                                                 String defaultErrMsg) {
        try {
            HttpRequest request = HttpRequest.newBuilder(
                            URI.create(ragClientConfig.getPythonBaseUrl() + path))
                    .timeout(timeout)
                    .header("Content-Type", "application/json")
                    .header("X-Internal-Token", ragClientConfig.getInternalToken())
                    .POST(HttpRequest.BodyPublishers.ofString(writeJson(payload), StandardCharsets.UTF_8))
                    .build();

            HttpResponse<String> resp = httpClient.send(request, HttpResponse.BodyHandlers.ofString());
            if (resp.statusCode() != 200) {
                log.warn("上游接口失败 path={} status={} body={}", path, resp.statusCode(), truncate(resp.body()));
                throw mapUpstreamError(resp.statusCode(), resp.body(), defaultErrMsg);
            }
            return objectMapper.readValue(resp.body(), Map.class);
        } catch (BusinessException e) {
            throw e;
        } catch (Exception e) {
            log.warn("调用上游接口异常 path={}: {}", path, e.toString());
            throw new BusinessException(ResultCode.INTERNAL_ERROR, defaultErrMsg);
        }
    }

    private BusinessException mapUpstreamError(int statusCode, String body, String fallbackMsg) {
        String detail = extractErrorDetail(body);
        if (statusCode == 400 || statusCode == 422) {
            return new BusinessException(ResultCode.BAD_REQUEST,
                    StringUtils.hasText(detail) ? detail : fallbackMsg);
        }
        return new BusinessException(ResultCode.INTERNAL_ERROR,
                StringUtils.hasText(detail) ? fallbackMsg + "：" + detail : fallbackMsg);
    }

    private String extractErrorDetail(String body) {
        if (!StringUtils.hasText(body)) {
            return null;
        }
        try {
            JsonNode node = objectMapper.readTree(body);
            if (node.has("detail") && node.get("detail").isTextual()) {
                return node.get("detail").asText();
            }
            if (node.has("message") && node.get("message").isTextual()) {
                return node.get("message").asText();
            }
        } catch (Exception ignored) {
        }
        return null;
    }

    private Map<String, Object> toDraftResponse(TenderDocDraft draft) {
        Map<String, Object> map = new LinkedHashMap<>();
        map.put("id", draft.getId());
        map.put("tender_id", draft.getTenderId());
        map.put("template_id", draft.getTemplateId());
        map.put("version", draft.getVersion());
        map.put("status", draft.getStatus());
        map.put("audit_passed", Boolean.TRUE.equals(draft.getAuditPassed()));
        map.put("sections", parseJsonQuietly(draft.getSectionsJson()));
        map.put("audit", parseJsonQuietly(draft.getAuditJson()));
        map.put("prompt_tokens", draft.getPromptTokens() != null ? draft.getPromptTokens() : 0);
        map.put("completion_tokens", draft.getCompletionTokens() != null ? draft.getCompletionTokens() : 0);
        map.put("created_by", draft.getCreatedBy());
        map.put("created_at", draft.getCreatedAt() != null ? draft.getCreatedAt().format(DATETIME_FMT) : null);
        map.put("updated_at", draft.getUpdatedAt() != null ? draft.getUpdatedAt().format(DATETIME_FMT) : null);
        return map;
    }

    private boolean extractAuditPassed(Map<String, Object> container, Object auditObj) {
        if (container != null) {
            Object direct = container.get("audit_passed");
            if (direct instanceof Boolean b) {
                return b;
            }
            Object passed = container.get("passed");
            if (passed instanceof Boolean b) {
                return b;
            }
        }
        if (auditObj instanceof Map<?, ?> auditMap) {
            Object passed = auditMap.get("passed");
            if (passed instanceof Boolean b) {
                return b;
            }
            Object auditPassed = auditMap.get("audit_passed");
            if (auditPassed instanceof Boolean b) {
                return b;
            }
        }
        return false;
    }

    private int extractTokenCount(Map<String, Object> resp, String field) {
        if (resp == null) {
            return 0;
        }
        if (resp.get("usage") instanceof Map<?, ?> usage && usage.get(field) instanceof Number n) {
            return n.intValue();
        }
        if (resp.get(field) instanceof Number n) {
            return n.intValue();
        }
        return 0;
    }

    private void accumulateTokens(TenderDocDraft draft, Map<String, Object> resp) {
        int addPrompt = extractTokenCount(resp, "prompt_tokens");
        int addCompletion = extractTokenCount(resp, "completion_tokens");
        draft.setPromptTokens((draft.getPromptTokens() != null ? draft.getPromptTokens() : 0) + addPrompt);
        draft.setCompletionTokens((draft.getCompletionTokens() != null ? draft.getCompletionTokens() : 0) + addCompletion);
    }

    private String writeJson(Object obj) {
        try {
            return objectMapper.writeValueAsString(obj);
        } catch (JsonProcessingException e) {
            throw new BusinessException(ResultCode.INTERNAL_ERROR, "JSON 序列化失败");
        }
    }

    private Object parseJsonQuietly(String json) {
        if (!StringUtils.hasText(json)) {
            return null;
        }
        try {
            return objectMapper.readValue(json, Object.class);
        } catch (Exception e) {
            log.warn("草稿 JSON 解析失败: {}", e.getMessage());
            return null;
        }
    }

    private Object parseJsonRequired(String json) {
        if (!StringUtils.hasText(json)) {
            throw new BusinessException(ResultCode.BAD_REQUEST, "草稿章节内容为空");
        }
        try {
            return objectMapper.readValue(json, Object.class);
        } catch (Exception e) {
            throw new BusinessException(ResultCode.INTERNAL_ERROR, "草稿章节内容解析失败");
        }
    }

    private static String buildDocxFileName(TenderProject project, TenderDocDraft draft) {
        String num = StringUtils.hasText(project.getProjectNumber())
                ? project.getProjectNumber().trim()
                : "tender_" + project.getId();
        String name = StringUtils.hasText(project.getEquipmentName())
                ? project.getEquipmentName().trim()
                : "招标文件";
        int version = draft.getVersion() != null ? draft.getVersion() : 1;
        String raw = num + "_" + name + "_招标文件_v" + version + ".docx";
        String sanitized = raw.replaceAll("[/\\\\:*?\"<>|\\r\\n]", "_").replace("..", "_");
        if (sanitized.length() > 120) {
            sanitized = sanitized.substring(0, 115) + ".docx";
        }
        return sanitized;
    }

    private static String truncate(String s) {
        if (s == null) {
            return "";
        }
        return s.length() <= 300 ? s : s.substring(0, 300) + "...";
    }

    public record ExportedDocx(String fileName, byte[] bytes) {
    }

    /**
     * 生产可用的内存 MultipartFile 实现（不依赖 spring-test 的 MockMultipartFile），
     * 用于将导出的 .docx 字节流直接喂给 RagUploadService.upload 完成落盘与向量入库闭环。
     */
    static final class InMemoryMultipartFile implements MultipartFile {

        private final String name;
        private final String originalFilename;
        private final String contentType;
        private final byte[] content;

        InMemoryMultipartFile(String name, String originalFilename, String contentType, byte[] content) {
            this.name = name != null ? name : "file";
            this.originalFilename = originalFilename;
            this.contentType = contentType;
            this.content = content != null ? content : new byte[0];
        }

        @Override
        public String getName() {
            return name;
        }

        @Override
        public String getOriginalFilename() {
            return originalFilename;
        }

        @Override
        public String getContentType() {
            return contentType;
        }

        @Override
        public boolean isEmpty() {
            return content.length == 0;
        }

        @Override
        public long getSize() {
            return content.length;
        }

        @Override
        public byte[] getBytes() {
            return content.clone();
        }

        @Override
        public InputStream getInputStream() {
            return new ByteArrayInputStream(content);
        }

        @Override
        public void transferTo(File dest) throws IOException {
            Files.write(dest.toPath(), content);
        }

        @Override
        public void transferTo(Path dest) throws IOException {
            Files.write(dest, content);
        }
    }
}
