package com.bidding.service;

import com.bidding.dto.BidRequest;
import com.bidding.vo.BidVO;
import org.springframework.web.multipart.MultipartFile;

import java.util.List;
import java.util.Map;

public interface BidService {

    Long createBid(BidRequest request);

    List<BidVO> listBids(Long tenderProjectId);

    Map<String, Object> uploadBidDocument(Long bidId, MultipartFile file, boolean asyncMode);

    Map<String, Object> uploadBidQuotation(Long bidId, MultipartFile file);

    List<Map<String, Object>> listActiveManufacturers();
}
