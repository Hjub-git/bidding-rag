package com.bidding.mapper;

import com.baomidou.mybatisplus.core.mapper.BaseMapper;
import com.bidding.entity.User;
import org.apache.ibatis.annotations.Mapper;

/**
 * 继承 BaseMapper 后自动获得增删改查、条件查询等通用方法，无需写 SQL。
 */
@Mapper
public interface UserMapper extends BaseMapper<User> {
}
