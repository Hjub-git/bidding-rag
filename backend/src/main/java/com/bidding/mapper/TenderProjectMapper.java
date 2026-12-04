package com.bidding.mapper;

import com.baomidou.mybatisplus.core.mapper.BaseMapper;
import com.baomidou.mybatisplus.core.metadata.IPage;
import com.bidding.entity.TenderProject;
import com.bidding.vo.TenderVO;
import org.apache.ibatis.annotations.Mapper;
import org.apache.ibatis.annotations.Param;
import org.apache.ibatis.annotations.Select;

import java.util.List;

/**
 * 招标项目 Mapper。复杂联表 + 动态条件用自定义 SQL（@Select + <script>），
 * 分页由 MyBatis-Plus 分页插件自动完成（方法第一个参数传 Page）。
 */
@Mapper
public interface TenderProjectMapper extends BaseMapper<TenderProject> {

    /**
     * 分页查询招标项目（含招标单位名称，支持按招标单位或指派专家过滤）。
     */
    @Select("<script>" +
            "SELECT tp.*, tu.company_name AS tender_unit_name, " +
            "(SELECT COUNT(*) FROM bids b WHERE b.tender_project_id = tp.id AND b.deleted = 0) AS bid_count " +
            "FROM tender_projects tp JOIN tender_units tu ON tp.tender_unit_id = tu.id " +
            "<where>" +
            "tp.deleted = 0" +
            "<if test='status != null'> AND tp.status = #{status}</if> " +
            "<if test='tenderUnitId != null'> AND tp.tender_unit_id = #{tenderUnitId}</if> " +
            "<if test='expertUserId != null'> AND EXISTS (SELECT 1 FROM tender_experts te WHERE te.tender_id = tp.id AND te.expert_user_id = #{expertUserId})</if> " +
            "<if test='keyword != null'> AND (" +
            "tp.project_number LIKE CONCAT('%',#{keyword},'%') OR " +
            "tp.equipment_name LIKE CONCAT('%',#{keyword},'%') OR " +
            "tp.model LIKE CONCAT('%',#{keyword},'%') OR " +
            "tp.description LIKE CONCAT('%',#{keyword},'%') OR " +
            "tp.packaging_requirements LIKE CONCAT('%',#{keyword},'%') OR " +
            "tu.company_name LIKE CONCAT('%',#{keyword},'%'))</if> " +
            "</where>" +
            "ORDER BY tp.created_at DESC" +
            "</script>")
    IPage<TenderVO> selectScopedTenderPage(IPage<TenderVO> page,
                                           @Param("status") String status,
                                           @Param("keyword") String keyword,
                                           @Param("tenderUnitId") Long tenderUnitId,
                                           @Param("expertUserId") Long expertUserId);

    default IPage<TenderVO> selectTenderPage(IPage<TenderVO> page, String status, String keyword) {
        return selectScopedTenderPage(page, status, keyword, null, null);
    }

    @Select("SELECT tp.*, tu.company_name AS tender_unit_name, " +
            "(SELECT COUNT(*) FROM bids b WHERE b.tender_project_id = tp.id AND b.deleted = 0) AS bid_count " +
            "FROM tender_projects tp JOIN tender_units tu ON tp.tender_unit_id = tu.id " +
            "WHERE tp.id = #{id} AND tp.deleted = 0")
    TenderVO selectTenderVOById(@Param("id") Long id);

    /** 当前招标单位的全部项目 */
    @Select("SELECT tp.*, tu.company_name AS tender_unit_name, " +
            "(SELECT COUNT(*) FROM bids b WHERE b.tender_project_id = tp.id AND b.deleted = 0) AS bid_count " +
            "FROM tender_projects tp JOIN tender_units tu ON tp.tender_unit_id = tu.id " +
            "WHERE tp.tender_unit_id = #{tenderUnitId} AND tp.deleted = 0 " +
            "ORDER BY tp.created_at DESC")
    List<TenderVO> selectMyTenderVOList(@Param("tenderUnitId") Long tenderUnitId);

    /** 当前评标专家被指派的全部项目 */
    @Select("SELECT tp.*, tu.company_name AS tender_unit_name, " +
            "(SELECT COUNT(*) FROM bids b WHERE b.tender_project_id = tp.id AND b.deleted = 0) AS bid_count " +
            "FROM tender_projects tp " +
            "JOIN tender_units tu ON tp.tender_unit_id = tu.id " +
            "JOIN tender_experts te ON tp.id = te.tender_id " +
            "WHERE te.expert_user_id = #{expertUserId} AND tp.deleted = 0 " +
            "ORDER BY tp.created_at DESC")
    List<TenderVO> selectExpertTenderVOList(@Param("expertUserId") Long expertUserId);
}
