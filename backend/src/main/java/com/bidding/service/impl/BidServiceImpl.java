package com.bidding.service.impl;

import com.baomidou.mybatisplus.core.conditions.query.LambdaQueryWrapper;
import com.bidding.common.BidDocumentRef;
import com.bidding.common.BusinessException;
import com.bidding.common.ResultCode;
import com.bidding.common.Roles;
import com.bidding.config.RagClientConfig;
import com.bidding.dto.BidRequest;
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
import com.bidding.mapper.UserMapper;
import com.bidding.security.SecurityUtil;
import com.bidding.service.BidService;
import com.bidding.service.RagUploadService;
import com.bidding.vo.BidVO;
import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import lombok.extern.slf4j.Slf4j;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.dao.DuplicateKeyException;
import org.springframework.stereotype.Service;
import org.springframework.web.multipart.MultipartFile;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.math.BigDecimal;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.time.LocalDate;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.UUID;

@Slf4j
@Service
public class BidServiceImpl implements BidService {

    private static final String SUBMITTED = "submitted";
    private static final String ACCEPTED = "accepted";
    private static final Set<String> QUOTATION_ALLOWED_EXT = Set.of("xlsx", "xlsm");
    private static final long MAX_QUOTATION_BYTES = 50L * 1024 * 1024;

    private final BidMapper bidMapper;
    private final ManufacturerMapper manufacturerMapper;
    private final TenderProjectMapper tenderProjectMapper;
    private final TenderUnitMapper tenderUnitMapper;
    private final RagUploadService ragUploadService;
    private final RagClientConfig ragClientConfig;
    private final HttpClient httpClient;
    private final ObjectMapper objectMapper;
    private final UserMapper userMapper;

    public BidServiceImpl(
            BidMapper bidMapper,
            ManufacturerMapper manufacturerMapper,
            TenderProjectMapper tenderProjectMapper,
            TenderUnitMapper tenderUnitMapper,
            RagUploadService ragUploadService,
            RagClientConfig ragClientConfig,
            HttpClient httpClient,
            ObjectMapper objectMapper) {
        this(bidMapper, manufacturerMapper, tenderProjectMapper, tenderUnitMapper,
                ragUploadService, ragClientConfig, httpClient, objectMapper, null);
    }

    @Autowired
    public BidServiceImpl(
            BidMapper bidMapper,
            ManufacturerMapper manufacturerMapper,
            TenderProjectMapper tenderProjectMapper,
            TenderUnitMapper tenderUnitMapper,
            RagUploadService ragUploadService,
            RagClientConfig ragClientConfig,
            HttpClient httpClient,
            ObjectMapper objectMapper,
            UserMapper userMapper) {
        this.bidMapper = bidMapper;
        this.manufacturerMapper = manufacturerMapper;
        this.tenderProjectMapper = tenderProjectMapper;
        this.tenderUnitMapper = tenderUnitMapper;
        this.ragUploadService = ragUploadService;
        this.ragClientConfig = ragClientConfig;
        this.httpClient = httpClient;
        this.objectMapper = objectMapper;
        this.userMapper = userMapper;
    }

    @Override
    public Long createBid(BidRequest request) {
        String role = SecurityUtil.getCurrentRole();
        if (role == null) {
            throw new BusinessException(ResultCode.UNAUTHORIZED);
        }

        TenderProject project = tenderProjectMapper.selectById(request.getTenderProjectId());
        if (project == null) {
            throw new BusinessException(ResultCode.NOT_FOUND, "招标项目不存在");
        }

        Long manufacturerId = resolveManufacturerIdForCreate(request, project, role);

        if (!"open".equals(project.getStatus())) {
            throw new BusinessException(ResultCode.BAD_REQUEST, "该招标项目当前不可录入投标");
        }
        // 已定标防护：一个项目只允许定标一次
        Long accepted = bidMapper.selectCount(new LambdaQueryWrapper<Bid>()
                .eq(Bid::getTenderProjectId, request.getTenderProjectId())
                .eq(Bid::getStatus, ACCEPTED));
        if (accepted != null && accepted > 0) {
            throw new BusinessException(ResultCode.BAD_REQUEST, "该项目已定标，不能再次录入投标");
        }

        // 重复投标防护：同一厂家对同一项目只允许一条投标
        Long exists = bidMapper.selectCount(new LambdaQueryWrapper<Bid>()
                .eq(Bid::getManufacturerId, manufacturerId)
                .eq(Bid::getTenderProjectId, request.getTenderProjectId()));
        if (exists != null && exists > 0) {
            throw new BusinessException(ResultCode.BAD_REQUEST, "该厂家已对该项目投过标，请勿重复录入");
        }

        LocalDate today = LocalDate.now();
        String warranty = (request.getWarrantyPeriod() != null && !request.getWarrantyPeriod().isBlank())
                ? request.getWarrantyPeriod().trim()
                : "24个月";
        String delivery = (request.getDeliveryPeriod() != null && !request.getDeliveryPeriod().isBlank())
                ? request.getDeliveryPeriod().trim()
                : null;

        Bid bid = new Bid();
        bid.setTenderProjectId(request.getTenderProjectId());
        bid.setManufacturerId(manufacturerId);
        bid.setBidDate(request.getBidDate() != null ? request.getBidDate() : today);
        bid.setProductionDate(request.getProductionDate());
        bid.setWarrantyPeriod(warranty);
        bid.setDeliveryPeriod(delivery);
        bid.setTotalAmount(request.getTotalAmount());
        bid.setDepositPaymentDate(request.getDepositPaymentDate());
        bid.setBidDocument(request.getBidDocument());
        bid.setStatus(SUBMITTED);
        try {
            bidMapper.insert(bid);
        } catch (DuplicateKeyException e) {
            // 数据库唯一约束兜底，防并发下重复投标
            throw new BusinessException(ResultCode.BAD_REQUEST, "该厂家已对该项目投过标，请勿重复录入");
        }
        return bid.getId();
    }

    @Override
    public List<BidVO> listBids(Long tenderProjectId) {
        assertTenderOrAdminRole();
        TenderProject project = tenderProjectMapper.selectById(tenderProjectId);
        if (project == null) {
            throw new BusinessException(ResultCode.NOT_FOUND, "招标项目不存在");
        }
        assertTenderOwnership(project);
        return bidMapper.selectBidVOList(tenderProjectId);
    }

    @Override
    public List<Map<String, Object>> listActiveManufacturers() {
        assertTenderOrAdminRole();
        List<Manufacturer> list = manufacturerMapper.selectList(
                new LambdaQueryWrapper<Manufacturer>()
                        .eq(Manufacturer::getStatus, "active")
                        .orderByAsc(Manufacturer::getId));
        List<Map<String, Object>> result = new ArrayList<>();
        if (list == null) {
            return result;
        }
        for (Manufacturer m : list) {
            Map<String, Object> item = new LinkedHashMap<>();
            item.put("id", m.getId());
            item.put("companyName", m.getCompanyName());
            item.put("company_name", m.getCompanyName());
            result.add(item);
        }
        return result;
    }

    @Override
    public Map<String, Object> uploadBidDocument(Long bidId, MultipartFile file, boolean asyncMode) {
        String role = SecurityUtil.getCurrentRole();
        if (role == null) {
            throw new BusinessException(ResultCode.UNAUTHORIZED);
        }
        Bid bid = bidMapper.selectById(bidId);
        if (bid == null) {
            throw new BusinessException(ResultCode.NOT_FOUND, "投标不存在");
        }
        TenderProject project = assertCanOperateBidFiles(bid, role, "投标文件");
        if (project == null) {
            project = tenderProjectMapper.selectById(bid.getTenderProjectId());
            if (project == null) {
                throw new BusinessException(ResultCode.NOT_FOUND, "招标项目不存在");
            }
        }

        TenderDocument doc = ragUploadService.uploadBidDocument(
                bid.getTenderProjectId(), bid.getId(), file, asyncMode);

        // 将生成的 docId 以可解析且保留文件名的格式回写绑定到 bids.bid_document，并同步写入 bids.bid_doc_id
        String boundRef = BidDocumentRef.format(doc.getDocId(), doc.getFileName());
        Bid update = new Bid();
        update.setId(bid.getId());
        update.setBidDocument(boundRef);
        update.setBidDocId(doc.getId());
        bidMapper.updateById(update);

        Map<String, Object> result = new LinkedHashMap<>();
        result.put("bidId", bid.getId());
        result.put("docId", doc.getDocId());
        result.put("bidDocId", doc.getId());
        result.put("fileName", doc.getFileName());
        result.put("status", doc.getStatus());
        result.put("chunkCount", doc.getChunkCount());
        // 同时提供 snake_case 别名，兼容不同前端读取习惯
        result.put("bid_id", bid.getId());
        result.put("doc_id", doc.getDocId());
        result.put("bid_doc_id", doc.getId());
        result.put("file_name", doc.getFileName());
        result.put("tender_id", bid.getTenderProjectId());
        result.put("bid_document", boundRef);
        result.put("chunk_count", doc.getChunkCount());
        return result;
    }

    @Override
    public Map<String, Object> uploadBidQuotation(Long bidId, MultipartFile file) {
        String role = SecurityUtil.getCurrentRole();
        if (role == null) {
            throw new BusinessException(ResultCode.UNAUTHORIZED);
        }
        Bid bid = bidMapper.selectById(bidId);
        if (bid == null) {
            throw new BusinessException(ResultCode.NOT_FOUND, "投标不存在");
        }
        assertCanOperateBidFiles(bid, role, "报价清单");

        String originalFileName = validateQuotationFile(file);
        byte[] fileBytes;
        try {
            fileBytes = file.getBytes();
        } catch (IOException e) {
            throw new BusinessException(ResultCode.BAD_REQUEST, "读取报价清单文件失败");
        }

        JsonNode parsed = callPythonQuotationParse(originalFileName, fileBytes);

        List<Map<String, Object>> items;
        JsonNode itemsNode = parsed.path("items");
        if (itemsNode.isArray()) {
            items = objectMapper.convertValue(itemsNode, new TypeReference<>() {});
        } else {
            items = List.of();
        }

        int itemCount = parsed.has("item_count") && parsed.get("item_count").isNumber()
                ? parsed.get("item_count").asInt()
                : (parsed.has("itemCount") && parsed.get("itemCount").isNumber()
                        ? parsed.get("itemCount").asInt()
                        : items.size());

        BigDecimal totalAmount = BigDecimal.ZERO;
        if (parsed.has("total_amount") && parsed.get("total_amount").isNumber()) {
            totalAmount = parsed.get("total_amount").decimalValue();
        } else if (parsed.has("totalAmount") && parsed.get("totalAmount").isNumber()) {
            totalAmount = parsed.get("totalAmount").decimalValue();
        }

        String itemsJson;
        try {
            itemsJson = objectMapper.writeValueAsString(items);
        } catch (Exception e) {
            throw new BusinessException(ResultCode.INTERNAL_ERROR, "序列化分项报价清单失败");
        }

        Bid update = new Bid();
        update.setId(bid.getId());
        update.setQuotationItemsJson(itemsJson);
        update.setQuotationFileName(originalFileName);
        bidMapper.updateById(update);

        Map<String, Object> result = new LinkedHashMap<>();
        result.put("bidId", bid.getId());
        result.put("bid_id", bid.getId());
        result.put("fileName", originalFileName);
        result.put("file_name", originalFileName);
        result.put("itemCount", itemCount);
        result.put("item_count", itemCount);
        result.put("totalAmount", totalAmount);
        result.put("total_amount", totalAmount);
        result.put("items", items);
        return result;
    }

    private String validateQuotationFile(MultipartFile file) {
        if (file == null || file.isEmpty()) {
            throw new BusinessException(ResultCode.BAD_REQUEST, "报价清单文件不能为空");
        }
        String original = file.getOriginalFilename();
        if (original == null || original.isBlank()) {
            throw new BusinessException(ResultCode.BAD_REQUEST, "文件名不能为空");
        }
        int dot = original.lastIndexOf('.');
        String ext = (dot >= 0 && dot < original.length() - 1)
                ? original.substring(dot + 1).toLowerCase(Locale.ROOT)
                : "";
        if (!QUOTATION_ALLOWED_EXT.contains(ext)) {
            throw new BusinessException(ResultCode.BAD_REQUEST, "仅支持 .xlsx 或 .xlsm 格式的报价清单");
        }
        if (file.getSize() > MAX_QUOTATION_BYTES) {
            throw new BusinessException(ResultCode.BAD_REQUEST, "文件过大，最大 50MB");
        }
        return original;
    }

    private JsonNode callPythonQuotationParse(String fileName, byte[] fileBytes) {
        String url = ragClientConfig.getPythonBaseUrl() + "/api/quotation/parse";
        try {
            String boundary = "----BiddingQuotationBoundary" + UUID.randomUUID().toString().replace("-", "");
            byte[] body = buildQuotationMultipartBody(boundary, fileName, fileBytes);

            HttpRequest request = HttpRequest.newBuilder(URI.create(url))
                    .timeout(Duration.ofSeconds(60))
                    .header("Content-Type", "multipart/form-data; boundary=" + boundary)
                    .header("X-Internal-Token", ragClientConfig.getInternalToken())
                    .POST(HttpRequest.BodyPublishers.ofByteArray(body))
                    .build();

            HttpResponse<String> response = httpClient.send(request, HttpResponse.BodyHandlers.ofString());
            if (response.statusCode() == 400 || response.statusCode() == 422) {
                String msg = extractDetailMessage(response.body(), "报价清单 Excel 解析失败，请检查表格格式");
                throw new BusinessException(ResultCode.BAD_REQUEST, msg);
            }
            if (response.statusCode() != 200) {
                log.warn("报价清单解析服务失败 status={} body={}", response.statusCode(), response.body());
                throw new BusinessException(ResultCode.INTERNAL_ERROR,
                        "报价清单解析服务返回 " + response.statusCode());
            }
            return objectMapper.readTree(response.body());
        } catch (BusinessException e) {
            throw e;
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            throw new BusinessException(ResultCode.INTERNAL_ERROR, "报价清单解析被中断");
        } catch (Exception e) {
            log.warn("调用报价清单解析服务异常: {}", e.toString());
            throw new BusinessException(ResultCode.INTERNAL_ERROR, "调用报价清单解析服务失败");
        }
    }

    private String extractDetailMessage(String body, String fallback) {
        if (body == null || body.isBlank()) {
            return fallback;
        }
        try {
            JsonNode node = objectMapper.readTree(body);
            if (node.has("detail") && node.get("detail").isTextual()) {
                return node.get("detail").asText(fallback);
            }
        } catch (Exception ignored) {
        }
        return fallback;
    }

    private static byte[] buildQuotationMultipartBody(String boundary, String fileName, byte[] fileBytes)
            throws IOException {
        ByteArrayOutputStream out = new ByteArrayOutputStream(fileBytes.length + 512);
        String crlf = "\r\n";
        String escapedName = fileName.replace("\"", "_");
        out.write(("--" + boundary + crlf).getBytes(StandardCharsets.UTF_8));
        out.write(("Content-Disposition: form-data; name=\"file\"; filename=\"" + escapedName + "\"" + crlf)
                .getBytes(StandardCharsets.UTF_8));
        out.write(("Content-Type: application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
                + crlf + crlf).getBytes(StandardCharsets.UTF_8));
        out.write(fileBytes);
        out.write(crlf.getBytes(StandardCharsets.UTF_8));
        out.write(("--" + boundary + "--" + crlf).getBytes(StandardCharsets.UTF_8));
        return out.toByteArray();
    }

    /**
     * 校验上传投标文件/报价清单权限：仅允许本标段所属招标单位或管理员；
     * 投标厂家、跨单位招标方及其他角色一律 403。
     */
    private TenderProject assertCanOperateBidFiles(Bid bid, String role, String fileLabel) {
        if (Roles.ADMIN.equalsIgnoreCase(role)) {
            return null;
        }
        if (Roles.TENDER.equalsIgnoreCase(role)) {
            TenderProject project = tenderProjectMapper.selectById(bid.getTenderProjectId());
            if (project == null) {
                throw new BusinessException(ResultCode.NOT_FOUND, "招标项目不存在");
            }
            assertTenderOwnership(project);
            return project;
        }
        throw new BusinessException(ResultCode.FORBIDDEN, "无权上传" + fileLabel);
    }

    private Long resolveManufacturerIdForCreate(BidRequest request, TenderProject project, String role) {
        if (Roles.TENDER.equalsIgnoreCase(role) || Roles.ADMIN.equalsIgnoreCase(role)) {
            if (Roles.TENDER.equalsIgnoreCase(role)) {
                assertTenderOwnership(project);
            }
            if (request.getManufacturerId() != null) {
                Manufacturer m = manufacturerMapper.selectById(request.getManufacturerId());
                if (m == null) {
                    throw new BusinessException(ResultCode.NOT_FOUND, "指定的投标厂家不存在");
                }
                return m.getId();
            }
            if (request.getCompanyName() != null && !request.getCompanyName().isBlank()) {
                String name = request.getCompanyName().trim();
                Manufacturer m = manufacturerMapper.selectOne(
                        new LambdaQueryWrapper<Manufacturer>()
                                .eq(Manufacturer::getCompanyName, name)
                                .last("LIMIT 1"));
                if (m != null) {
                    return m.getId();
                }
                // 自动建档：解耦独立账号绑定，直接创建无账号投标企业档案
                String creditCode = (request.getUnifiedSocialCreditCode() != null
                        && !request.getUnifiedSocialCreditCode().isBlank())
                        ? request.getUnifiedSocialCreditCode().trim()
                        : null;
                Manufacturer created = new Manufacturer();
                created.setUserId(null);
                created.setCompanyName(name);
                created.setUnifiedSocialCreditCode(creditCode);
                created.setLegalPerson("待补充");
                created.setContactPhone("待补充");
                created.setAddress("待补充");
                created.setBusinessLicense(creditCode != null ? creditCode : "待补充");
                created.setStatus("active");
                manufacturerMapper.insert(created);
                return created.getId();
            }
            throw new BusinessException(ResultCode.BAD_REQUEST, "请指定投标厂家ID或单位名称");
        }
        throw new BusinessException(ResultCode.FORBIDDEN, "无权创建投标记录");
    }

    private void assertTenderOrAdminRole() {
        String role = SecurityUtil.getCurrentRole();
        if (role == null) {
            throw new BusinessException(ResultCode.UNAUTHORIZED);
        }
        if (!Roles.TENDER.equalsIgnoreCase(role) && !Roles.ADMIN.equalsIgnoreCase(role)) {
            throw new BusinessException(ResultCode.FORBIDDEN, "仅招标单位或管理员可访问");
        }
    }

    /** 越权防护：招标单位只能操作本单位项目的资源（admin 可操作任意） */
    private void assertTenderOwnership(TenderProject project) {
        if (Roles.TENDER.equalsIgnoreCase(SecurityUtil.getCurrentRole())
                && !getCurrentTenderUnitId().equals(project.getTenderUnitId())) {
            throw new BusinessException(ResultCode.FORBIDDEN, "只能操作本单位招标项目");
        }
    }

    private Long getCurrentTenderUnitId() {
        Long userId = SecurityUtil.getCurrentUserId();
        TenderUnit t = null;
        if (userMapper != null) {
            User user = userMapper.selectById(userId);
            if (user != null && user.getTenderUnitId() != null) {
                t = tenderUnitMapper.selectById(user.getTenderUnitId());
            }
        }
        if (t == null) {
            t = tenderUnitMapper.selectOne(
                    new LambdaQueryWrapper<TenderUnit>().eq(TenderUnit::getUserId, userId));
        }
        if (t == null) {
            throw new BusinessException(ResultCode.FORBIDDEN, "招标单位档案不存在，无权操作");
        }
        if (!"active".equals(t.getStatus())) {
            throw new BusinessException(ResultCode.FORBIDDEN, "招标单位账号尚未通过审核");
        }
        return t.getId();
    }
}
