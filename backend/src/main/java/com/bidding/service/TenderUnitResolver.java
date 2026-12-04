package com.bidding.service;

import com.baomidou.mybatisplus.core.conditions.query.LambdaQueryWrapper;
import com.bidding.entity.TenderUnit;
import com.bidding.entity.User;
import com.bidding.mapper.TenderUnitMapper;
import com.bidding.mapper.UserMapper;
import com.bidding.security.SecurityUtil;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.stereotype.Service;

/**
 * 把「当前登录用户」解析成「所属招标单位 id」。
 *
 * <p>优先读取 {@code users.tender_unit_id}（支持同机构多员工账号），
 * 若为空再回退查询 {@code tender_units.user_id = currentUserId} 兼容老数据。
 */
@Service
public class TenderUnitResolver {

    private final TenderUnitMapper tenderUnitMapper;
    private final UserMapper userMapper;

    @Autowired
    public TenderUnitResolver(TenderUnitMapper tenderUnitMapper, UserMapper userMapper) {
        this.tenderUnitMapper = tenderUnitMapper;
        this.userMapper = userMapper;
    }

    public TenderUnitResolver(TenderUnitMapper tenderUnitMapper) {
        this(tenderUnitMapper, null);
    }

    /**
     * @return 当前用户对应的 {@code tender_units.id}；没有档案或角色不符时返回 {@code null}
     */
    public Long currentTenderUnitId() {
        Long userId = SecurityUtil.getCurrentUserId();
        if (userMapper != null) {
            User user = userMapper.selectById(userId);
            if (user != null && user.getTenderUnitId() != null) {
                return user.getTenderUnitId();
            }
        }
        TenderUnit unit = tenderUnitMapper.selectOne(
                new LambdaQueryWrapper<TenderUnit>().eq(TenderUnit::getUserId, userId));
        return unit == null ? null : unit.getId();
    }
}
