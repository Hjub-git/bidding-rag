package com.bidding.config;

import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.context.annotation.Configuration;
import org.springframework.scheduling.annotation.EnableScheduling;

/**
 * 异步长任务定时调度配置（独立于 @WebMvcTest 切片，避免切片测试因缺少 Mapper Bean 报错）。
 */
@Configuration
@EnableScheduling
@ConditionalOnProperty(
        name = "bidding.async.scheduling-enabled",
        havingValue = "true",
        matchIfMissing = true
)
public class SchedulingConfig {
}
