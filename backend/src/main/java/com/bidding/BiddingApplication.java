package com.bidding;

import org.mybatis.spring.annotation.MapperScan;
import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.SpringBootApplication;

/**
 * 启动类。
 * @MapperScan 告诉 MyBatis-Plus 去哪里扫描 Mapper 接口并生成代理实现。
 */
import java.util.TimeZone;

@SpringBootApplication
@MapperScan("com.bidding.mapper")
public class BiddingApplication {

    public static void main(String[] args) {
        // 容器镜像默认 UTC，统一对齐 Asia/Shanghai，防止保密期/截止日期偏移 8 小时
        TimeZone.setDefault(TimeZone.getTimeZone("Asia/Shanghai"));
        SpringApplication.run(BiddingApplication.class, args);
    }
}
