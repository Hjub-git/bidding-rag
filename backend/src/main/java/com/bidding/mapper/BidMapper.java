package com.bidding.mapper;

import com.baomidou.mybatisplus.core.mapper.BaseMapper;
import com.bidding.entity.Bid;
import com.bidding.vo.BidVO;
import org.apache.ibatis.annotations.Mapper;
import org.apache.ibatis.annotations.Param;
import org.apache.ibatis.annotations.Select;

import java.util.List;

@Mapper
public interface BidMapper extends BaseMapper<Bid> {

    /** 招标单位/管理员视角：某项目的投标列表（含厂家名称与报价清单摘要） */
    @Select("<script>" +
            "SELECT b.id, b.tender_project_id, b.manufacturer_id, b.bid_date, b.production_date, b.warranty_period, " +
            "b.delivery_period, b.total_amount, b.deposit_payment_date, b.bid_document, b.bid_doc_id, b.quotation_file_name, " +
            "COALESCE(JSON_LENGTH(b.quotation_items_json), 0) AS quotation_item_count, " +
            "b.status, m.company_name AS manufacturer_name, m.unified_social_credit_code " +
            "FROM bids b LEFT JOIN manufacturers m ON b.manufacturer_id = m.id " +
            "<where>" +
            "b.deleted = 0" +
            "<if test='tenderProjectId != null'> AND b.tender_project_id = #{tenderProjectId}</if> " +
            "</where>" +
            "ORDER BY b.created_at DESC" +
            "</script>")
    List<BidVO> selectBidVOList(@Param("tenderProjectId") Long tenderProjectId);
}
