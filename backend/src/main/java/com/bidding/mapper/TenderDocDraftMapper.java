package com.bidding.mapper;

import com.baomidou.mybatisplus.core.mapper.BaseMapper;
import com.bidding.entity.TenderDocDraft;
import org.apache.ibatis.annotations.Mapper;
import org.apache.ibatis.annotations.Param;
import org.apache.ibatis.annotations.Select;

/**
 * 招标文件智能生成草稿 Mapper。
 */
@Mapper
public interface TenderDocDraftMapper extends BaseMapper<TenderDocDraft> {

    @Select("SELECT COALESCE(MAX(version), 0) FROM tender_doc_drafts WHERE tender_id = #{tenderId}")
    Integer selectMaxVersion(@Param("tenderId") Long tenderId);
}
