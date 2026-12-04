package com.bidding.controller;

import com.bidding.common.Result;
import com.bidding.dto.BidRequest;
import com.bidding.service.BidService;
import com.bidding.vo.BidVO;
import jakarta.validation.Valid;
import lombok.RequiredArgsConstructor;
import org.springframework.http.MediaType;
import org.springframework.security.access.prepost.PreAuthorize;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;
import org.springframework.web.multipart.MultipartFile;

import java.util.List;
import java.util.Map;

/**
 * 投标档案与文件管理接口（封闭清标平台：仅限招标单位与系统管理员在清标工作台操作）。
 */
@RestController
@RequestMapping("/api")
@RequiredArgsConstructor
public class BidController {

    private final BidService bidService;

    /** 某项目的投标列表（招标单位/管理员视角） */
    @GetMapping("/bids")
    @PreAuthorize("hasAnyRole('TENDER','ADMIN')")
    public Result<List<BidVO>> list(@RequestParam Long tenderProjectId) {
        return Result.ok(bidService.listBids(tenderProjectId));
    }

    /** 某标段的投标列表（RESTful 路径别名，供清标审查工作台直接查询） */
    @GetMapping("/tenders/{tenderId}/bids")
    @PreAuthorize("hasAnyRole('TENDER','ADMIN')")
    public Result<List<BidVO>> listByTender(@PathVariable Long tenderId) {
        return Result.ok(bidService.listBids(tenderId));
    }

    /** 可选投标厂家轻量列表（仅限招标单位/管理员在清标工作台下拉选择，不含敏感执照字段） */
    @GetMapping("/bids/manufacturers")
    @PreAuthorize("hasAnyRole('TENDER','ADMIN')")
    public Result<List<Map<String, Object>>> listManufacturers() {
        return Result.ok(bidService.listActiveManufacturers());
    }

    /** 清标工作台录入投标档案：仅限本标段招标单位或管理员 */
    @PostMapping("/bids")
    @PreAuthorize("hasAnyRole('TENDER','ADMIN')")
    public Result<Long> create(@Valid @RequestBody BidRequest request) {
        return Result.ok(bidService.createBid(request));
    }

    /**
     * 投标文件上传并自动入库 RAG：仅允许本标段招标单位或管理员上传，
     * 跨单位招标方、投标厂家及其他角色一律 403。
     */
    @PostMapping(value = "/bids/{bidId}/document", consumes = MediaType.MULTIPART_FORM_DATA_VALUE)
    @PreAuthorize("hasAnyRole('TENDER','ADMIN')")
    public Result<Map<String, Object>> uploadDocument(
            @PathVariable Long bidId,
            @RequestParam("file") MultipartFile file,
            @RequestParam(value = "async", defaultValue = "false") boolean asyncMode) {
        return Result.ok(bidService.uploadBidDocument(bidId, file, asyncMode));
    }

    /**
     * 上传并解析 Excel 分项报价清单（.xlsx / .xlsm），持久化至 bids.quotation_items_json：
     * 仅允许本标段招标单位或管理员上传，跨单位招标方、投标厂家及其他角色一律 403。
     */
    @PostMapping(value = "/bids/{bidId}/quotation", consumes = MediaType.MULTIPART_FORM_DATA_VALUE)
    @PreAuthorize("hasAnyRole('TENDER','ADMIN')")
    public Result<Map<String, Object>> uploadQuotation(
            @PathVariable Long bidId,
            @RequestParam("file") MultipartFile file) {
        return Result.ok(bidService.uploadBidQuotation(bidId, file));
    }
}
