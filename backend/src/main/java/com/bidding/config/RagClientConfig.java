package com.bidding.config;

import jakarta.annotation.PostConstruct;
import lombok.Getter;
import lombok.extern.slf4j.Slf4j;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.scheduling.concurrent.ThreadPoolTaskExecutor;

import java.net.http.HttpClient;
import java.time.Duration;
import java.util.Set;
import java.util.concurrent.ThreadPoolExecutor;

/**
 * RAG 下游客户端统一配置：
 * 1. 启动期 Fail-Fast 校验 RAG_INTERNAL_TOKEN（拒绝空串、过短或历史公开默认串）；
 * 2. 统一规范化 Python 服务地址（去尾部斜杠）；
 * 3. 提供共享 HTTP/1.1 HttpClient 与有界可优雅关闭线程池（替代无界 CachedThreadPool）。
 */
@Slf4j
@Getter
@Configuration
public class RagClientConfig {

    private static final Set<String> FORBIDDEN_TOKENS = Set.of("rag-internal-dev-token-2026");

    @Value("${rag.python.base-url:http://127.0.0.1:8000}")
    private String rawPythonBaseUrl;

    @Value("${rag.internal-token:}")
    private String internalToken;

    private String pythonBaseUrl;

    @PostConstruct
    public void validateAndNormalize() {
        if (internalToken == null || internalToken.isBlank()
                || internalToken.length() < 16
                || FORBIDDEN_TOKENS.contains(internalToken)) {
            throw new IllegalStateException(
                    "RAG_INTERNAL_TOKEN 未配置、长度不足 16 字符或使用了已公开的默认令牌，拒绝启动");
        }
        String trimmed = rawPythonBaseUrl == null ? "http://127.0.0.1:8000" : rawPythonBaseUrl.trim();
        while (trimmed.endsWith("/")) {
            trimmed = trimmed.substring(0, trimmed.length() - 1);
        }
        this.pythonBaseUrl = trimmed;
        log.info("RAG 下游配置校验通过：pythonBaseUrl={}", this.pythonBaseUrl);
    }

    @Bean
    public HttpClient ragHttpClient() {
        return HttpClient.newBuilder()
                // uvicorn 仅支持 HTTP/1.1，显式指定避免 h2c upgrade 触发 400
                .version(HttpClient.Version.HTTP_1_1)
                .connectTimeout(Duration.ofSeconds(5))
                .build();
    }

    /**
     * 流式 SSE 问答代理专用线程池（与后台重计算/文档入库隔离，防止长任务打满打挂问答流）。
     */
    @Bean(name = "ragProxyExecutor", destroyMethod = "shutdown")
    public ThreadPoolTaskExecutor ragProxyExecutor() {
        ThreadPoolTaskExecutor exec = new ThreadPoolTaskExecutor();
        exec.setCorePoolSize(8);
        exec.setMaxPoolSize(64);
        exec.setQueueCapacity(128);
        exec.setThreadNamePrefix("rag-proxy-");
        exec.setWaitForTasksToCompleteOnShutdown(true);
        exec.setAwaitTerminationSeconds(25);
        exec.setRejectedExecutionHandler(new ThreadPoolExecutor.AbortPolicy());
        exec.initialize();
        return exec;
    }

    /**
     * 文档上传与向量入库专用线程池。
     */
    @Bean(name = "ragIngestExecutor", destroyMethod = "shutdown")
    public ThreadPoolTaskExecutor ragIngestExecutor() {
        ThreadPoolTaskExecutor exec = new ThreadPoolTaskExecutor();
        exec.setCorePoolSize(2);
        exec.setMaxPoolSize(4);
        exec.setQueueCapacity(64);
        exec.setThreadNamePrefix("rag-ingest-");
        exec.setWaitForTasksToCompleteOnShutdown(true);
        exec.setAwaitTerminationSeconds(30);
        exec.setRejectedExecutionHandler(new ThreadPoolExecutor.CallerRunsPolicy());
        exec.initialize();
        return exec;
    }

    /**
     * 后台重计算异步长任务专用线程池（评标打分、围标串标排查等），与 SSE 流式问答彻底隔离。
     */
    @Bean(name = "biddingTaskExecutor", destroyMethod = "shutdown")
    public ThreadPoolTaskExecutor biddingTaskExecutor() {
        ThreadPoolTaskExecutor exec = new ThreadPoolTaskExecutor();
        exec.setCorePoolSize(4);
        exec.setMaxPoolSize(12);
        exec.setQueueCapacity(64);
        exec.setThreadNamePrefix("bidding-task-");
        exec.setWaitForTasksToCompleteOnShutdown(true);
        exec.setAwaitTerminationSeconds(30);
        exec.setRejectedExecutionHandler(new ThreadPoolExecutor.AbortPolicy());
        exec.initialize();
        return exec;
    }
}
