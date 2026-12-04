package com.bidding.service;

import com.bidding.common.BusinessException;
import com.bidding.common.ResultCode;
import com.bidding.config.RagClientConfig;
import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;
import lombok.extern.slf4j.Slf4j;
import org.springframework.beans.factory.ObjectProvider;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.core.io.ClassPathResource;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.data.redis.core.script.DefaultRedisScript;
import org.springframework.scripting.support.ResourceScriptSource;
import org.springframework.stereotype.Service;

import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.time.Duration;
import java.util.Iterator;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.atomic.AtomicLong;

/**
 * AI 治理与限流配额服务：
 * 1. 基于 Redis + Lua 令牌桶（token_bucket.lua）实现用户/项目双维度分布式原子限流；
 *    未启用 Redis 或 Redis 异常时无缝降级为线程安全内存令牌桶；
 * 2. 聚合本地限流器状态与 Python RAG 侧 /api/governance/metrics（熔断器与 QA 缓存指标），异常时优雅降级。
 */
@Slf4j
@Service
public class AiGovernanceService {

    private static final String USER_RATE_PREFIX = "bidding:ratelimit:user:";
    private static final String TENDER_RATE_PREFIX = "bidding:ratelimit:tender:";
    private static final int MAX_LOCAL_BUCKETS = 2048;

    private record TokenCheckResult(boolean allowed, long remaining, long retryAfterSeconds) {
    }

    private static final class LocalBucket {
        double tokens;
        long lastRefillMs;

        LocalBucket(double tokens, long lastRefillMs) {
            this.tokens = tokens;
            this.lastRefillMs = lastRefillMs;
        }
    }

    private final StringRedisTemplate redisTemplate;
    private final boolean redisEnabled;
    private final RagClientConfig ragClientConfig;
    private final HttpClient httpClient;
    private final ObjectMapper objectMapper;
    private final DefaultRedisScript<List> tokenBucketScript;

    private final ConcurrentHashMap<String, LocalBucket> localBuckets = new ConcurrentHashMap<>();
    private final AtomicLong lastCleanupAt = new AtomicLong(System.currentTimeMillis());

    @Value("${bidding.governance.rate-limit.user-capacity:30}")
    private long userCapacity = 30L;

    @Value("${bidding.governance.rate-limit.tender-capacity:60}")
    private long tenderCapacity = 60L;

    @Value("${bidding.governance.rate-limit.ttl-seconds:120}")
    private long ttlSeconds = 120L;

    public AiGovernanceService(
            ObjectProvider<StringRedisTemplate> redisProvider,
            @Value("${app.redis.enabled:false}") boolean redisEnabled,
            RagClientConfig ragClientConfig,
            HttpClient ragHttpClient,
            ObjectMapper objectMapper) {
        this.redisTemplate = redisProvider.getIfAvailable();
        this.redisEnabled = redisEnabled && this.redisTemplate != null;
        this.ragClientConfig = ragClientConfig;
        this.httpClient = ragHttpClient;
        this.objectMapper = objectMapper;
        this.tokenBucketScript = loadTokenBucketScript();
        log.info("AiGovernanceService 初始化完成 rateLimiterMode={}",
                this.redisEnabled ? "REDIS_LUA" : "IN_MEMORY");
    }

    private static DefaultRedisScript<List> loadTokenBucketScript() {
        DefaultRedisScript<List> script = new DefaultRedisScript<>();
        script.setScriptSource(new ResourceScriptSource(new ClassPathResource("lua/token_bucket.lua")));
        script.setResultType(List.class);
        return script;
    }

    /**
     * 双维度校验并扣减 AI 调用令牌配额（默认每用户 30 次/分钟、每项目 60 次/分钟）。
     * 超限时抛出 HTTP 429 {@link BusinessException}。
     */
    public void checkAndConsumeQuota(Long userId, Long tenderId, String action) {
        long uCap = effectiveUserCapacity();
        long tCap = effectiveTenderCapacity();
        double uRate = uCap / 60.0;
        double tRate = tCap / 60.0;

        if (userId != null) {
            TokenCheckResult userCheck = consumeToken(USER_RATE_PREFIX + userId, uCap, uRate);
            if (!userCheck.allowed()) {
                log.warn("AI 限流拦截(用户维度) action={} userId={} tenderId={} retryAfter={}s",
                        action, userId, tenderId, userCheck.retryAfterSeconds());
                throw new BusinessException(ResultCode.TOO_MANY_REQUESTS,
                        "个人 AI 调用过于频繁，请 " + userCheck.retryAfterSeconds() + " 秒后再试");
            }
        }

        if (tenderId != null) {
            TokenCheckResult tenderCheck = consumeToken(TENDER_RATE_PREFIX + tenderId, tCap, tRate);
            if (!tenderCheck.allowed()) {
                log.warn("AI 限流拦截(项目维度) action={} userId={} tenderId={} retryAfter={}s",
                        action, userId, tenderId, tenderCheck.retryAfterSeconds());
                throw new BusinessException(ResultCode.TOO_MANY_REQUESTS,
                        "当前项目 AI 调用过于频繁，请 " + tenderCheck.retryAfterSeconds() + " 秒后再试");
            }
        }
    }

    /**
     * 聚合返回本地限流器状态与 Python 侧熔断器 / QA 缓存治理指标（Python 异常时降级返回不可达状态）。
     */
    public Map<String, Object> getGovernanceStatus(Long userId, Long tenderId) {
        long uCap = effectiveUserCapacity();
        long tCap = effectiveTenderCapacity();
        long userRemaining = userId != null
                ? peekRemainingTokens(USER_RATE_PREFIX + userId, uCap, uCap / 60.0)
                : uCap;
        long tenderRemaining = tenderId != null
                ? peekRemainingTokens(TENDER_RATE_PREFIX + tenderId, tCap, tCap / 60.0)
                : tCap;

        Map<String, Object> rateLimiter = new LinkedHashMap<>();
        rateLimiter.put("mode", redisEnabled ? "REDIS_LUA" : "IN_MEMORY");
        rateLimiter.put("user_capacity", uCap);
        rateLimiter.put("tender_capacity", tCap);
        rateLimiter.put("user_remaining", userRemaining);
        rateLimiter.put("tender_remaining", tenderRemaining);

        Map<String, Object> pythonMetrics = fetchPythonGovernanceMetrics();

        Map<String, Object> result = new LinkedHashMap<>();
        result.put("rate_limiter", rateLimiter);
        result.put("circuit_breaker", pythonMetrics.get("circuit_breaker"));
        result.put("qa_cache", pythonMetrics.get("qa_cache"));
        result.put("python_reachable", pythonMetrics.get("python_reachable"));
        return result;
    }

    private TokenCheckResult consumeToken(String key, long capacity, double refillRatePerSec) {
        long nowMs = System.currentTimeMillis();
        if (redisEnabled) {
            try {
                List<?> res = redisTemplate.execute(
                        tokenBucketScript,
                        List.of(key),
                        String.valueOf(capacity),
                        String.valueOf(refillRatePerSec),
                        String.valueOf(nowMs),
                        "1",
                        String.valueOf(effectiveTtlSeconds())
                );
                if (res != null && !res.isEmpty()) {
                    long allowed = parseLong(res.get(0), 1L);
                    long remaining = res.size() > 1 ? parseLong(res.get(1), 0L) : 0L;
                    long retryAfter = res.size() > 2 ? parseLong(res.get(2), 1L) : 1L;
                    return new TokenCheckResult(allowed == 1L, remaining, retryAfter);
                }
            } catch (Exception e) {
                log.warn("Redis Lua 令牌桶执行失败，降级本地内存限流 key={}: {}", key, e.getMessage());
            }
        }
        return consumeLocalToken(key, capacity, refillRatePerSec, nowMs);
    }

    private TokenCheckResult consumeLocalToken(String key, long capacity, double refillRatePerSec, long nowMs) {
        if (localBuckets.size() > MAX_LOCAL_BUCKETS) {
            cleanupStaleBuckets(nowMs);
        }
        LocalBucket bucket = localBuckets.computeIfAbsent(key, k -> new LocalBucket(capacity, nowMs));
        synchronized (bucket) {
            double elapsedSec = Math.max(0L, nowMs - bucket.lastRefillMs) / 1000.0;
            bucket.tokens = Math.min(capacity, bucket.tokens + elapsedSec * refillRatePerSec);
            bucket.lastRefillMs = nowMs;
            if (bucket.tokens >= 1.0) {
                bucket.tokens -= 1.0;
                return new TokenCheckResult(true, (long) Math.floor(bucket.tokens), 0L);
            }
            double deficit = 1.0 - bucket.tokens;
            long retryAfter = refillRatePerSec > 0
                    ? Math.max(1L, (long) Math.ceil(deficit / refillRatePerSec))
                    : 1L;
            return new TokenCheckResult(false, (long) Math.floor(bucket.tokens), retryAfter);
        }
    }

    private long peekRemainingTokens(String key, long capacity, double refillRatePerSec) {
        long nowMs = System.currentTimeMillis();
        if (redisEnabled) {
            try {
                Map<Object, Object> entries = redisTemplate.opsForHash().entries(key);
                if (entries == null || entries.isEmpty()) {
                    return capacity;
                }
                double tokens = parseDouble(entries.get("tokens"), capacity);
                long lastRefillMs = parseLong(entries.get("last_refill_ms"), nowMs);
                double elapsedSec = Math.max(0L, nowMs - lastRefillMs) / 1000.0;
                return (long) Math.floor(Math.min(capacity, tokens + elapsedSec * refillRatePerSec));
            } catch (Exception e) {
                log.warn("读取 Redis 令牌桶余量失败，回退本地估算 key={}: {}", key, e.getMessage());
            }
        }
        LocalBucket bucket = localBuckets.get(key);
        if (bucket == null) {
            return capacity;
        }
        synchronized (bucket) {
            double elapsedSec = Math.max(0L, nowMs - bucket.lastRefillMs) / 1000.0;
            double current = Math.min(capacity, bucket.tokens + elapsedSec * refillRatePerSec);
            return (long) Math.floor(current);
        }
    }

    private Map<String, Object> fetchPythonGovernanceMetrics() {
        try {
            String url = ragClientConfig.getPythonBaseUrl() + "/api/governance/metrics";
            HttpRequest request = HttpRequest.newBuilder()
                    .uri(URI.create(url))
                    .timeout(Duration.ofSeconds(5))
                    .header("X-Internal-Token", ragClientConfig.getInternalToken())
                    .GET()
                    .build();

            HttpResponse<String> response = httpClient.send(request, HttpResponse.BodyHandlers.ofString());
            if (response.statusCode() == 200 && response.body() != null) {
                Map<String, Object> parsed = objectMapper.readValue(
                        response.body(), new TypeReference<Map<String, Object>>() {});
                Map<String, Object> out = new LinkedHashMap<>();
                out.put("python_reachable", true);
                out.put("circuit_breaker", parsed.getOrDefault("circuit_breaker", defaultUnreachable("missing circuit_breaker")));
                out.put("qa_cache", parsed.getOrDefault("qa_cache", defaultUnreachable("missing qa_cache")));
                return out;
            }
            return degradedPythonMetrics("HTTP " + response.statusCode());
        } catch (Exception e) {
            log.warn("拉取 Python AI 治理指标失败（已降级）: {}", e.getMessage());
            return degradedPythonMetrics(e.getMessage());
        }
    }

    private static Map<String, Object> degradedPythonMetrics(String reason) {
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("python_reachable", false);
        out.put("circuit_breaker", defaultUnreachable(reason));
        out.put("qa_cache", defaultUnreachable(reason));
        return out;
    }

    private static Map<String, Object> defaultUnreachable(String reason) {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("state", "UNREACHABLE");
        m.put("reachable", false);
        if (reason != null && !reason.isBlank()) {
            m.put("error", reason);
        }
        return m;
    }

    private void cleanupStaleBuckets(long nowMs) {
        long last = lastCleanupAt.get();
        long staleWindowMs = effectiveTtlSeconds() * 1000L;
        if (nowMs - last < 60_000L || !lastCleanupAt.compareAndSet(last, nowMs)) {
            return;
        }
        for (Iterator<Map.Entry<String, LocalBucket>> it = localBuckets.entrySet().iterator(); it.hasNext(); ) {
            LocalBucket b = it.next().getValue();
            if (nowMs - b.lastRefillMs > staleWindowMs) {
                it.remove();
            }
        }
    }

    private long effectiveUserCapacity() {
        return userCapacity > 0 ? userCapacity : 30L;
    }

    private long effectiveTenderCapacity() {
        return tenderCapacity > 0 ? tenderCapacity : 60L;
    }

    private long effectiveTtlSeconds() {
        return ttlSeconds > 0 ? ttlSeconds : 120L;
    }

    private static long parseLong(Object val, long fallback) {
        if (val instanceof Number n) {
            return n.longValue();
        }
        if (val != null) {
            try {
                return Long.parseLong(String.valueOf(val).trim());
            } catch (NumberFormatException ignored) {
                return fallback;
            }
        }
        return fallback;
    }

    private static double parseDouble(Object val, double fallback) {
        if (val instanceof Number n) {
            return n.doubleValue();
        }
        if (val != null) {
            try {
                return Double.parseDouble(String.valueOf(val).trim());
            } catch (NumberFormatException ignored) {
                return fallback;
            }
        }
        return fallback;
    }
}
