package com.bidding.entity;

import com.baomidou.mybatisplus.annotation.IdType;
import com.baomidou.mybatisplus.annotation.TableId;
import com.baomidou.mybatisplus.annotation.TableName;
import lombok.Data;

import java.time.LocalDateTime;

/**
 * 标段评标专家指派关系表（tender_experts）。
 */
@Data
@TableName("tender_experts")
public class TenderExpert {

    @TableId(type = IdType.AUTO)
    private Long id;

    private Long tenderId;

    private Long expertUserId;

    /** member / leader */
    private String expertRole;

    private String specialty;

    private LocalDateTime assignedAt;
}
