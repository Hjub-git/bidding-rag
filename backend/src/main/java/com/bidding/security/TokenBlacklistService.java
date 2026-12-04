package com.bidding.security;

import lombok.extern.slf4j.Slf4j;
import org.springframework.beans.factory.ObjectProvider;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.stereotype.Service;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.time.Duration;
import java.util.HexFormat;
import java.util.Iterator;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.atomic.AtomicLong;

/**
 * JWT 撤销黑名单：生产启用 Redis（多实例共享、重启不丢失、天然 TTL），未启用或故障时降级本机内存。
 */
@Slf4j
@Service
public class TokenBlacklistService {

    private static final int CLEANUP_SIZE_TRIGGER = 256;
    private static final String REDIS_PREFIX = "bidding:jwt:revoked:";

    private final StringRedisTemplate redisTemplate;
    private final boolean redisEnabled;

    private final Map<String, Long> blacklist = new ConcurrentHashMap<>();
    private final AtomicLong lastCleanupAt = new AtomicLong(System.currentTimeMillis());

    public TokenBlacklistService(ObjectProvider<StringRedisTemplate> redisProvider,
                                 @Value("${app.redis.enabled:false}") boolean redisEnabled) {
        this.redisTemplate = redisProvider.getIfAvailable();
        this.redisEnabled = redisEnabled && this.redisTemplate != null;
        if (this.redisEnabled) {
            log.info("TokenBlacklistService 已启用 Redis 分布式存储模式");
        }
    }

    public void blacklist(String token, long expMillis) {
        if (token == null || token.isBlank()) {
            return;
        }
        long now = System.currentTimeMillis();
        long ttlMs = Math.max(1000L, expMillis - now);

        if (redisEnabled) {
            try {
                redisTemplate.opsForValue().set(REDIS_PREFIX + sha256(token), "1", Duration.ofMillis(ttlMs));
                return;
            } catch (Exception e) {
                log.warn("Redis 写入令牌黑名单失败，降级本地内存: {}", e.getMessage());
            }
        }

        long effectiveExp = Math.max(expMillis, now);
        blacklist.put(token, effectiveExp);
        if (blacklist.size() > CLEANUP_SIZE_TRIGGER) {
            cleanupExpired(now);
        }
    }

    public boolean isBlacklisted(String token) {
        if (token == null || token.isBlank()) {
            return false;
        }
        if (redisEnabled) {
            try {
                Boolean exists = redisTemplate.hasKey(REDIS_PREFIX + sha256(token));
                if (Boolean.TRUE.equals(exists)) {
                    return true;
                }
            } catch (Exception e) {
                log.warn("Redis 查询令牌黑名单失败，回退本地内存检查: {}", e.getMessage());
            }
        }

        Long exp = blacklist.get(token);
        if (exp == null) {
            return false;
        }
        long now = System.currentTimeMillis();
        if (exp <= now) {
            blacklist.remove(token, exp);
            return false;
        }
        return true;
    }

    private static String sha256(String raw) {
        try {
            byte[] digest = MessageDigest.getInstance("SHA-256").digest(raw.getBytes(StandardCharsets.UTF_8));
            return HexFormat.of().formatHex(digest);
        } catch (Exception e) {
            return String.valueOf(raw.hashCode());
        }
    }

    private void cleanupExpired(long now) {
        long last = lastCleanupAt.get();
        if (now - last < 60_000L || !lastCleanupAt.compareAndSet(last, now)) {
            return;
        }
        for (Iterator<Map.Entry<String, Long>> it = blacklist.entrySet().iterator(); it.hasNext(); ) {
            if (it.next().getValue() <= now) {
                it.remove();
            }
        }
    }
}
