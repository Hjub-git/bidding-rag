package com.bidding.service;

import com.baomidou.mybatisplus.core.conditions.query.LambdaQueryWrapper;
import com.bidding.common.BusinessException;
import com.bidding.common.ResultCode;
import com.bidding.config.RagClientConfig;
import com.bidding.entity.RagQaLog;
import com.bidding.entity.TenderAnalysis;
import com.bidding.mapper.RagQaLogMapper;
import com.bidding.mapper.TenderAnalysisMapper;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import lombok.extern.slf4j.Slf4j;
import org.springframework.beans.factory.annotation.Qualifier;
import org.springframework.scheduling.concurrent.ThreadPoolTaskExecutor;
import org.springframework.stereotype.Service;
import org.springframework.web.servlet.mvc.method.annotation.SseEmitter;

import java.io.BufferedReader;
import java.io.IOException;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.math.BigDecimal;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicReference;

/**
 * 代理 Java 侧问答、标书智能体检与投标合规预检至 Python 检索服务。
 */
@Slf4j
@Service
public class RagProxyService {

    private final ObjectMapper objectMapper;
    private final RagQaLogMapper ragQaLogMapper;
    private final TenderAnalysisMapper tenderAnalysisMapper;
    private final RagClientConfig ragClientConfig;
    private final HttpClient httpClient;
    private final ThreadPoolTaskExecutor proxyExecutor;

    public RagProxyService(ObjectMapper objectMapper,
                           RagQaLogMapper ragQaLogMapper,
                           TenderAnalysisMapper tenderAnalysisMapper,
                           RagClientConfig ragClientConfig,
                           HttpClient ragHttpClient,
                           @Qualifier("ragProxyExecutor") ThreadPoolTaskExecutor ragProxyExecutor) {
        this.objectMapper = objectMapper;
        this.ragQaLogMapper = ragQaLogMapper;
        this.tenderAnalysisMapper = tenderAnalysisMapper;
        this.ragClientConfig = ragClientConfig;
        this.httpClient = ragHttpClient;
        this.proxyExecutor = ragProxyExecutor;
    }

    public SseEmitter streamChat(Long tenderId, String query,
                                 List<Map<String, Object>> chatHistory, String traceId, Long userId) {
        // 5 分钟总超时，防止异常僵尸连接永久悬挂
        SseEmitter emitter = new SseEmitter(300_000L);

        AtomicReference<CompletableFuture<HttpResponse<InputStream>>> upstreamRef = new AtomicReference<>();
        AtomicReference<InputStream> upstreamBodyRef = new AtomicReference<>();
        AtomicBoolean aborted = new AtomicBoolean(false);
        AtomicBoolean sawDone = new AtomicBoolean(false);
        AtomicBoolean audited = new AtomicBoolean(false);
        AtomicReference<String> sourcesJson = new AtomicReference<>(null);

        Runnable abortUpstream = () -> {
            aborted.set(true);
            CompletableFuture<HttpResponse<InputStream>> future = upstreamRef.getAndSet(null);
            if (future != null) {
                future.cancel(true);
            }
            InputStream body = upstreamBodyRef.getAndSet(null);
            if (body != null) {
                try {
                    body.close();
                } catch (IOException ignored) {
                }
            }
        };

        Runnable onClientGone = () -> {
            abortUpstream.run();
            if (!sawDone.get() && audited.compareAndSet(false, true)) {
                recordAborted(tenderId, query, traceId, userId, sourcesJson.get());
            }
        };
        emitter.onCompletion(onClientGone);
        emitter.onTimeout(onClientGone);
        emitter.onError(t -> onClientGone.run());

        proxyExecutor.execute(() -> {
            try {
                Map<String, Object> payload = new LinkedHashMap<>();
                payload.put("tender_id", tenderId);
                payload.put("query", query);
                payload.put("chat_history", chatHistory == null ? List.of() : chatHistory);

                HttpRequest request = HttpRequest.newBuilder(
                                URI.create(ragClientConfig.getPythonBaseUrl() + "/api/chat"))
                        .timeout(Duration.ofMinutes(5))
                        .header("Content-Type", "application/json")
                        .header("X-Trace-Id", traceId)
                        .header("X-Internal-Token", ragClientConfig.getInternalToken())
                        .POST(HttpRequest.BodyPublishers.ofString(
                                objectMapper.writeValueAsString(payload), StandardCharsets.UTF_8))
                        .build();

                CompletableFuture<HttpResponse<InputStream>> upstream =
                        httpClient.sendAsync(request, HttpResponse.BodyHandlers.ofInputStream());
                upstreamRef.set(upstream);
                HttpResponse<InputStream> response = upstream.get();
                InputStream upstreamBody = response.body();
                upstreamBodyRef.set(upstreamBody);

                if (response.statusCode() != 200) {
                    log.warn("trace_id={} 上游返回 {}，转成 error 帧", traceId, response.statusCode());
                    if (audited.compareAndSet(false, true)) {
                        recordError(tenderId, query, traceId, userId, sourcesJson.get());
                    }
                    sendError(emitter, "检索服务暂时不可用");
                    return;
                }

                try (BufferedReader reader = new BufferedReader(
                        new InputStreamReader(upstreamBody, StandardCharsets.UTF_8))) {
                    String line;
                    while ((line = reader.readLine()) != null) {
                        if (!line.startsWith("data:")) {
                            continue;
                        }
                        String data = line.substring(5);
                        if (data.startsWith(" ")) {
                            data = data.substring(1);
                        }
                        if ("[DONE]".equals(data.trim())) {
                            sawDone.set(true);
                        } else if (data.startsWith("{")) {
                            try {
                                JsonNode node = objectMapper.readTree(data);
                                String type = node.has("type") ? node.get("type").asText() : "";
                                if ("done".equals(type)) {
                                    sawDone.set(true);
                                    if (audited.compareAndSet(false, true)) {
                                        recordQa(node, tenderId, query, traceId, userId, sourcesJson.get());
                                    }
                                } else if ("sources".equals(type) && node.has("items")) {
                                    sourcesJson.set(node.get("items").toString());
                                }
                            } catch (Exception ignore) {
                            }
                        }
                        emitter.send(SseEmitter.event().data(data));
                    }
                }

                if (sawDone.get()) {
                    emitter.complete();
                } else if (!aborted.get()) {
                    log.warn("trace_id={} 上游未发送 done/[DONE]，按断流处理", traceId);
                    if (audited.compareAndSet(false, true)) {
                        recordError(tenderId, query, traceId, userId, sourcesJson.get());
                    }
                    sendError(emitter, "检索服务中断，回答可能不完整");
                }

            } catch (Exception e) {
                if (aborted.get()) {
                    log.debug("trace_id={} 客户端已断开，转发中止: {}", traceId, e.toString());
                } else {
                    log.warn("trace_id={} 转发失败: {}", traceId, e.toString());
                    if (audited.compareAndSet(false, true)) {
                        recordError(tenderId, query, traceId, userId, sourcesJson.get());
                    }
                    sendError(emitter, "检索服务连接失败");
                }
            }
        });

        return emitter;
    }

    /** 获取或触发标书结构化智能体检报告（支持 MySQL 缓存避免重复消耗 Token）。 */
    @SuppressWarnings("unchecked")
    public Map<String, Object> getOrAnalyzeTender(Long tenderId, boolean forceRefresh) {
        if (!forceRefresh) {
            TenderAnalysis cached = tenderAnalysisMapper.selectOne(
                    new LambdaQueryWrapper<TenderAnalysis>().eq(TenderAnalysis::getTenderId, tenderId));
            if (cached != null && cached.getReportJson() != null) {
                try {
                    Map<String, Object> parsed = objectMapper.readValue(cached.getReportJson(), Map.class);
                    parsed.put("cached", true);
                    parsed.put("updated_at", cached.getUpdatedAt() != null ? cached.getUpdatedAt().toString() : null);
                    return parsed;
                } catch (Exception e) {
                    log.warn("解析缓存标书体检报告失败，重新生成 tender_id={}: {}", tenderId, e.getMessage());
                }
            }
        }

        try {
            Map<String, Object> payload = Map.of("tender_id", tenderId);
            HttpRequest request = HttpRequest.newBuilder(
                            URI.create(ragClientConfig.getPythonBaseUrl() + "/api/analyze"))
                    .timeout(Duration.ofMinutes(3))
                    .header("Content-Type", "application/json")
                    .header("X-Internal-Token", ragClientConfig.getInternalToken())
                    .POST(HttpRequest.BodyPublishers.ofString(
                            objectMapper.writeValueAsString(payload), StandardCharsets.UTF_8))
                    .build();

            HttpResponse<String> resp = httpClient.send(request, HttpResponse.BodyHandlers.ofString());
            if (resp.statusCode() != 200) {
                log.warn("标书体检上游失败 tender_id={} status={} body={}", tenderId, resp.statusCode(), resp.body());
                throw new BusinessException(ResultCode.INTERNAL_ERROR, "标书智能体检服务返回异常");
            }

            Map<String, Object> report = objectMapper.readValue(resp.body(), Map.class);
            if ("ready".equals(report.get("status"))) {
                upsertAnalysisCache(tenderId, resp.body(), report);
            }
            report.put("cached", false);
            return report;
        } catch (BusinessException e) {
            throw e;
        } catch (Exception e) {
            log.warn("标书体检调用异常 tender_id={}: {}", tenderId, e.toString());
            throw new BusinessException(ResultCode.INTERNAL_ERROR, "调用标书体检服务失败");
        }
    }

    /** 仅查询已缓存的标书体检报告（不消耗 LLM Token）。 */
    @SuppressWarnings("unchecked")
    public Map<String, Object> getCachedAnalysis(Long tenderId) {
        TenderAnalysis cached = tenderAnalysisMapper.selectOne(
                new LambdaQueryWrapper<TenderAnalysis>().eq(TenderAnalysis::getTenderId, tenderId));
        if (cached == null || cached.getReportJson() == null) {
            Map<String, Object> empty = new LinkedHashMap<>();
            empty.put("tender_id", tenderId);
            empty.put("status", "not_analyzed");
            empty.put("cached", false);
            return empty;
        }
        try {
            Map<String, Object> parsed = objectMapper.readValue(cached.getReportJson(), Map.class);
            parsed.put("cached", true);
            parsed.put("updated_at", cached.getUpdatedAt() != null ? cached.getUpdatedAt().toString() : null);
            return parsed;
        } catch (Exception e) {
            throw new BusinessException(ResultCode.INTERNAL_ERROR, "缓存报告解析失败");
        }
    }

    /** 投标合规预检（对照招标废标项与技术要求核查投标响应）。 */
    @SuppressWarnings("unchecked")
    public Map<String, Object> checkCompliance(Long tenderId, String bidContent) {
        try {
            Map<String, Object> payload = new LinkedHashMap<>();
            payload.put("tender_id", tenderId);
            payload.put("bid_content", bidContent);
            HttpRequest request = HttpRequest.newBuilder(
                            URI.create(ragClientConfig.getPythonBaseUrl() + "/api/compliance-check"))
                    .timeout(Duration.ofMinutes(3))
                    .header("Content-Type", "application/json")
                    .header("X-Internal-Token", ragClientConfig.getInternalToken())
                    .POST(HttpRequest.BodyPublishers.ofString(
                            objectMapper.writeValueAsString(payload), StandardCharsets.UTF_8))
                    .build();

            HttpResponse<String> resp = httpClient.send(request, HttpResponse.BodyHandlers.ofString());
            if (resp.statusCode() != 200) {
                log.warn("合规预检上游失败 tender_id={} status={}", tenderId, resp.statusCode());
                throw new BusinessException(ResultCode.INTERNAL_ERROR, "合规预检服务返回异常");
            }
            return objectMapper.readValue(resp.body(), Map.class);
        } catch (BusinessException e) {
            throw e;
        } catch (Exception e) {
            log.warn("合规预检调用异常 tender_id={}: {}", tenderId, e.toString());
            throw new BusinessException(ResultCode.INTERNAL_ERROR, "调用合规预检服务失败");
        }
    }

    /**
     * Phase 3: 跨文档合规比对与偏离表生成转发。
     */
    public Map<String, Object> analyzeCompliance(Long tenderId, Long tenderDocId, Long bidId, Long bidDocId) {
        return analyzeCompliance(tenderId, tenderDocId, bidId, bidDocId, null);
    }

    /**
     * Phase 3: 跨文档合规比对与偏离表生成转发（支持携带 bid_content 作为文本回退）。
     */
    @SuppressWarnings("unchecked")
    public Map<String, Object> analyzeCompliance(Long tenderId, Long tenderDocId, Long bidId,
                                                 Long bidDocId, String bidContent) {
        try {
            Map<String, Object> payload = new LinkedHashMap<>();
            payload.put("tender_id", tenderId);
            if (tenderDocId != null) {
                payload.put("tender_doc_id", tenderDocId);
            }
            payload.put("bid_id", bidId);
            if (bidDocId != null) {
                payload.put("bid_doc_id", bidDocId);
            }
            if (bidContent != null && !bidContent.isBlank()) {
                payload.put("bid_content", bidContent);
            }
            HttpRequest request = HttpRequest.newBuilder(
                            URI.create(ragClientConfig.getPythonBaseUrl() + "/api/compliance/analyze"))
                    .timeout(Duration.ofMinutes(3))
                    .header("Content-Type", "application/json")
                    .header("X-Internal-Token", ragClientConfig.getInternalToken())
                    .POST(HttpRequest.BodyPublishers.ofString(
                            objectMapper.writeValueAsString(payload), StandardCharsets.UTF_8))
                    .build();

            HttpResponse<String> resp = httpClient.send(request, HttpResponse.BodyHandlers.ofString());
            if (resp.statusCode() != 200) {
                log.warn("跨文档合规比对上游失败 tender_id={} bid_id={} status={} body={}",
                        tenderId, bidId, resp.statusCode(), resp.body());
                throw new BusinessException(ResultCode.INTERNAL_ERROR, "跨文档合规比对分析服务返回异常");
            }
            return objectMapper.readValue(resp.body(), Map.class);
        } catch (BusinessException e) {
            throw e;
        } catch (Exception e) {
            log.warn("跨文档合规比对调用异常 tender_id={} bid_id={}: {}", tenderId, bidId, e.toString());
            throw new BusinessException(ResultCode.INTERNAL_ERROR, "调用跨文档合规比对服务失败");
        }
    }

    @SuppressWarnings("unchecked")
    private void upsertAnalysisCache(Long tenderId, String rawJson, Map<String, Object> report) {
        try {
            int redlines = report.get("disqualification_redlines") instanceof List<?> l ? l.size() : 0;
            int promptTok = 0;
            int compTok = 0;
            if (report.get("usage") instanceof Map<?, ?> u) {
                Object pt = u.get("prompt_tokens");
                Object ct = u.get("completion_tokens");
                if (pt instanceof Number n) promptTok = n.intValue();
                if (ct instanceof Number n) compTok = n.intValue();
            }
            TenderAnalysis existing = tenderAnalysisMapper.selectOne(
                    new LambdaQueryWrapper<TenderAnalysis>().eq(TenderAnalysis::getTenderId, tenderId));
            if (existing == null) {
                TenderAnalysis row = new TenderAnalysis();
                row.setTenderId(tenderId);
                row.setReportJson(rawJson);
                row.setRedlineCount(redlines);
                row.setPromptTokens(promptTok);
                row.setCompletionTokens(compTok);
                tenderAnalysisMapper.insert(row);
            } else {
                existing.setReportJson(rawJson);
                existing.setRedlineCount(redlines);
                existing.setPromptTokens(promptTok);
                existing.setCompletionTokens(compTok);
                tenderAnalysisMapper.updateById(existing);
            }
        } catch (Exception e) {
            log.warn("保存标书体检缓存失败 tender_id={}: {}", tenderId, e.getMessage());
        }
    }

    private void recordQa(JsonNode doneNode, Long tenderId, String query,
                          String traceId, Long userId, String sourcesJson) {
        try {
            JsonNode stats = doneNode.path("stats");
            RagQaLog row = new RagQaLog();
            row.setTraceId(traceId);
            row.setTenderId(tenderId);
            row.setUserId(userId);
            row.setQueryText(query);
            row.setHitCount(stats.path("hit_count").asInt(0));
            row.setSources(sourcesJson);
            row.setAnswerLen(stats.path("answer_len").asInt(0));
            row.setLatencyMs(stats.path("latency_ms").asInt(0));
            boolean refused = stats.path("refused").asBoolean(false);
            row.setRefused(refused ? 1 : 0);
            row.setAborted(0);
            row.setStatus(refused ? "refused" : "ok");
            row.setPromptTokens(stats.path("prompt_tokens").asInt(0));
            row.setCompletionTokens(stats.path("completion_tokens").asInt(0));
            if (stats.has("top_rerank_score") && !stats.get("top_rerank_score").isNull()) {
                row.setTopRerankScore(BigDecimal.valueOf(stats.get("top_rerank_score").asDouble()));
            }
            ragQaLogMapper.insert(row);
            log.info("trace_id={} 审计落库 status={} hit={} refused={} tokens={}/{}",
                    traceId, row.getStatus(), row.getHitCount(), row.getRefused(),
                    row.getPromptTokens(), row.getCompletionTokens());
        } catch (Exception e) {
            log.warn("trace_id={} 审计写入失败: {}", traceId, e.toString());
        }
    }

    private void recordAborted(Long tenderId, String query, String traceId,
                               Long userId, String sourcesJson) {
        try {
            RagQaLog row = new RagQaLog();
            row.setTraceId(traceId);
            row.setTenderId(tenderId);
            row.setUserId(userId);
            row.setQueryText(query);
            row.setHitCount(0);
            row.setSources(sourcesJson);
            row.setAnswerLen(0);
            row.setLatencyMs(0);
            row.setRefused(0);
            row.setAborted(1);
            row.setStatus("aborted");
            row.setPromptTokens(0);
            row.setCompletionTokens(0);
            ragQaLogMapper.insert(row);
            log.info("trace_id={} 客户端断连，审计落库 status=aborted aborted=1", traceId);
        } catch (Exception e) {
            log.warn("trace_id={} 断连审计写入失败: {}", traceId, e.toString());
        }
    }

    private void recordError(Long tenderId, String query, String traceId,
                             Long userId, String sourcesJson) {
        try {
            RagQaLog row = new RagQaLog();
            row.setTraceId(traceId);
            row.setTenderId(tenderId);
            row.setUserId(userId);
            row.setQueryText(query);
            row.setHitCount(0);
            row.setSources(sourcesJson);
            row.setAnswerLen(0);
            row.setLatencyMs(0);
            row.setRefused(0);
            row.setAborted(0);
            row.setStatus("error");
            row.setPromptTokens(0);
            row.setCompletionTokens(0);
            ragQaLogMapper.insert(row);
            log.info("trace_id={} 上游异常，审计落库 status=error aborted=0", traceId);
        } catch (Exception e) {
            log.warn("trace_id={} 异常审计写入失败: {}", traceId, e.toString());
        }
    }

    private void sendError(SseEmitter emitter, String message) {
        try {
            Map<String, Object> err = new LinkedHashMap<>();
            err.put("type", "error");
            err.put("code", "UPSTREAM_UNAVAILABLE");
            err.put("message", message);
            emitter.send(SseEmitter.event().data(objectMapper.writeValueAsString(err)));
            emitter.complete();
        } catch (Exception ignored) {
            emitter.completeWithError(ignored);
        }
    }
}
