package com.bidding.security;

import com.bidding.common.BusinessException;
import com.bidding.common.ResultCode;
import lombok.extern.slf4j.Slf4j;
import org.springframework.beans.factory.ObjectProvider;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.stereotype.Service;

import java.time.Duration;
import java.util.Iterator;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.atomic.AtomicLong;

/**
 * 登录防爆破 / 三维度限流（账号|IP、IP、全局）。
 * 生产启用 Redis 时走分布式原子计数 + 锁定键；未启用或 Redis 异常时透明降级本机内存。
 */
@Slf4j
@Service
public class LoginAttemptService {

    private static final int MAX_ATTEMPTS = 5;
    private static final int MAX_IP_ATTEMPTS = 20;
    private static final int MAX_GLOBAL_ATTEMPTS = 100;

    private static final long WINDOW_MS = 15 * 60 * 1000L;
    private static final long ENTRY_TTL_MS = 30 * 60 * 1000L;
    private static final long CLEANUP_INTERVAL_MS = 60 * 1000L;
    private static final int CLEANUP_SIZE_TRIGGER = 500;

    private static final String GLOBAL_KEY = "g:#global";
    private static final String USER_PREFIX = "u:";
    private static final String IP_PREFIX = "ip:";
    private static final String REDIS_CNT_PREFIX = "bidding:login:cnt:";
    private static final String REDIS_BLK_PREFIX = "bidding:login:blk:";

    private final StringRedisTemplate redisTemplate;
    private final boolean redisEnabled;

    private final Map<String, Attempt> attempts = new ConcurrentHashMap<>();
    private final AtomicLong lastCleanupAt = new AtomicLong(System.currentTimeMillis());

    public LoginAttemptService(ObjectProvider<StringRedisTemplate> redisProvider,
                               @Value("${app.redis.enabled:false}") boolean redisEnabled) {
        this.redisTemplate = redisProvider.getIfAvailable();
        this.redisEnabled = redisEnabled && this.redisTemplate != null;
        if (this.redisEnabled) {
            log.info("LoginAttemptService 已启用 Redis 分布式防爆破模式");
        }
    }

    public void checkBlocked(String key) {
        String ip = ipOf(key);
        if (redisEnabled) {
            try {
                if (Boolean.TRUE.equals(redisTemplate.hasKey(REDIS_BLK_PREFIX + GLOBAL_KEY))) {
                    throw new BusinessException(ResultCode.TOO_MANY_REQUESTS, "登录尝试过于频繁，请稍后再试");
                }
                if (!isLoopback(ip) && Boolean.TRUE.equals(redisTemplate.hasKey(REDIS_BLK_PREFIX + IP_PREFIX + ip))) {
                    throw new BusinessException(ResultCode.TOO_MANY_REQUESTS, "该网络地址登录失败次数过多，请稍后再试");
                }
                if (Boolean.TRUE.equals(redisTemplate.hasKey(REDIS_BLK_PREFIX + USER_PREFIX + key))) {
                    throw new BusinessException(ResultCode.TOO_MANY_REQUESTS, "尝试次数过多，请稍后再试");
                }
                return;
            } catch (BusinessException e) {
                throw e;
            } catch (Exception e) {
                log.warn("Redis 检查登录锁定失败，降级本地内存: {}", e.getMessage());
            }
        }

        long now = System.currentTimeMillis();
        Attempt global = attempts.get(GLOBAL_KEY);
        if (global != null && global.isBlocked(now)) {
            throw new BusinessException(ResultCode.TOO_MANY_REQUESTS, "登录尝试过于频繁，请稍后再试");
        }
        if (!isLoopback(ip)) {
            Attempt ipAttempt = attempts.get(IP_PREFIX + ip);
            if (ipAttempt != null && ipAttempt.isBlocked(now)) {
                throw new BusinessException(ResultCode.TOO_MANY_REQUESTS, "该网络地址登录失败次数过多，请稍后再试");
            }
        }
        Attempt attempt = attempts.get(USER_PREFIX + key);
        if (attempt != null && attempt.isBlocked(now)) {
            throw new BusinessException(ResultCode.TOO_MANY_REQUESTS, "尝试次数过多，请稍后再试");
        }
    }

    public void onFailure(String key) {
        String ip = ipOf(key);
        if (redisEnabled) {
            try {
                if (redisHit(USER_PREFIX + key, MAX_ATTEMPTS)) {
                    log.warn("[登录锁定-Redis] 账号维度触发：username={} ip={}", usernameOf(key), ip);
                }
                if (!isLoopback(ip) && redisHit(IP_PREFIX + ip, MAX_IP_ATTEMPTS)) {
                    log.warn("[登录锁定-Redis] IP 维度触发：ip={}", ip);
                }
                if (redisHit(GLOBAL_KEY, MAX_GLOBAL_ATTEMPTS)) {
                    log.warn("[登录锁定-Redis] 全局维度熔断触发");
                }
                return;
            } catch (Exception e) {
                log.warn("Redis 记录登录失败异常，降级本地内存: {}", e.getMessage());
            }
        }

        long now = System.currentTimeMillis();
        maybeCleanup(now);
        if (hit(USER_PREFIX + key, MAX_ATTEMPTS, now)) {
            log.warn("[登录锁定] 账号维度触发：username={} ip={} 锁定 {} 分钟",
                    usernameOf(key), ip, WINDOW_MS / 60000);
        }
        if (!isLoopback(ip) && hit(IP_PREFIX + ip, MAX_IP_ATTEMPTS, now)) {
            log.warn("[登录锁定] IP 维度触发：ip={} 锁定 {} 分钟", ip, WINDOW_MS / 60000);
        }
        if (hit(GLOBAL_KEY, MAX_GLOBAL_ATTEMPTS, now)) {
            log.warn("[登录锁定] 全局维度触发：熔断 {} 分钟", WINDOW_MS / 60000);
        }
    }

    public void onSuccess(String key) {
        if (redisEnabled) {
            try {
                redisTemplate.delete(REDIS_CNT_PREFIX + USER_PREFIX + key);
                redisTemplate.delete(REDIS_BLK_PREFIX + USER_PREFIX + key);
            } catch (Exception e) {
                log.warn("Redis 清理登录计数失败: {}", e.getMessage());
            }
        }
        attempts.remove(USER_PREFIX + key);
    }

    private boolean redisHit(String dimKey, int threshold) {
        String cntKey = REDIS_CNT_PREFIX + dimKey;
        Long count = redisTemplate.opsForValue().increment(cntKey);
        if (count != null && count == 1L) {
            redisTemplate.expire(cntKey, Duration.ofMillis(WINDOW_MS));
        }
        if (count != null && count >= threshold) {
            redisTemplate.opsForValue().set(REDIS_BLK_PREFIX + dimKey, "1", Duration.ofMillis(WINDOW_MS));
            redisTemplate.delete(cntKey);
            return true;
        }
        return false;
    }

    private boolean hit(String mapKey, int threshold, long now) {
        Attempt attempt = attempts.computeIfAbsent(mapKey, k -> new Attempt());
        return attempt.fail(now, WINDOW_MS, threshold);
    }

    private static String ipOf(String key) {
        if (key == null) return "unknown";
        int i = key.lastIndexOf('|');
        return (i < 0 || i == key.length() - 1) ? "unknown" : key.substring(i + 1);
    }

    private static boolean isLoopback(String ip) {
        if (ip == null) return false;
        String v = ip.trim();
        return "127.0.0.1".equals(v) || "::1".equals(v) || "0:0:0:0:0:0:0:1".equals(v)
                || "[::1]".equals(v) || v.startsWith("127.") || v.startsWith("::ffff:127.")
                || "localhost".equalsIgnoreCase(v);
    }

    private static String usernameOf(String key) {
        if (key == null) return "unknown";
        int i = key.lastIndexOf('|');
        return i <= 0 ? key : key.substring(0, i);
    }

    private void maybeCleanup(long now) {
        long last = lastCleanupAt.get();
        boolean bySize = attempts.size() > CLEANUP_SIZE_TRIGGER;
        if (!bySize && now - last < CLEANUP_INTERVAL_MS) return;
        if (!lastCleanupAt.compareAndSet(last, now)) return;
        for (Iterator<Map.Entry<String, Attempt>> it = attempts.entrySet().iterator(); it.hasNext(); ) {
            if (it.next().getValue().isStale(now, ENTRY_TTL_MS)) {
                it.remove();
            }
        }
    }

    private static class Attempt {
        private int failures;
        private long windowStart;
        private long lastFailureAt;
        private long blockedUntil;

        synchronized boolean isBlocked(long now) {
            return blockedUntil > now;
        }

        synchronized boolean fail(long now, long windowMs, int threshold) {
            if (now - windowStart > windowMs) {
                windowStart = now;
                failures = 0;
            }
            failures++;
            lastFailureAt = now;
            if (failures >= threshold) {
                blockedUntil = now + windowMs;
                failures = 0;
                windowStart = now;
                return true;
            }
            return false;
        }

        synchronized boolean isStale(long now, long ttlMs) {
            return blockedUntil <= now && now - lastFailureAt > ttlMs;
        }
    }
}
