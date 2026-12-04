package com.bidding.security;

import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.mockito.Mock;
import org.mockito.junit.jupiter.MockitoExtension;
import org.springframework.beans.factory.ObjectProvider;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.data.redis.core.ValueOperations;

import java.time.Duration;

import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.ArgumentMatchers.argThat;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.doThrow;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

@ExtendWith(MockitoExtension.class)
class TokenBlacklistServiceTest {

    @Mock
    private ObjectProvider<StringRedisTemplate> redisProvider;

    @Mock
    private StringRedisTemplate redisTemplate;

    @Mock
    private ValueOperations<String, String> valueOperations;

    @Test
    void localBlacklistAndExpiration() throws InterruptedException {
        when(redisProvider.getIfAvailable()).thenReturn(null);
        TokenBlacklistService service = new TokenBlacklistService(redisProvider, false);

        assertFalse(service.isBlacklisted(null));
        assertFalse(service.isBlacklisted("   "));
        assertFalse(service.isBlacklisted("unknown-token"));

        String activeToken = "jwt-active-revoked";
        service.blacklist(activeToken, System.currentTimeMillis() + 60_000L);
        assertTrue(service.isBlacklisted(activeToken));

        String shortLivedToken = "jwt-expiring-soon";
        service.blacklist(shortLivedToken, System.currentTimeMillis() + 40L);
        assertTrue(service.isBlacklisted(shortLivedToken));
        Thread.sleep(70L);
        assertFalse(service.isBlacklisted(shortLivedToken));
    }

    @Test
    void redisWriteAndQueryUsesHashedPrefixKey() {
        when(redisProvider.getIfAvailable()).thenReturn(redisTemplate);
        when(redisTemplate.opsForValue()).thenReturn(valueOperations);
        when(redisTemplate.hasKey(argThat(k -> k != null && k.startsWith("bidding:jwt:revoked:"))))
                .thenReturn(Boolean.TRUE);

        TokenBlacklistService service = new TokenBlacklistService(redisProvider, true);
        String token = "eyJhbGciOiJIUzI1NiJ9.payload.sig";

        service.blacklist(token, System.currentTimeMillis() + 30_000L);
        verify(valueOperations).set(
                argThat(k -> k != null && k.startsWith("bidding:jwt:revoked:") && !k.contains(token)),
                eq("1"),
                any(Duration.class));

        assertTrue(service.isBlacklisted(token));
    }

    @Test
    void redisFailureFallsBackToLocalMemory() {
        when(redisProvider.getIfAvailable()).thenReturn(redisTemplate);
        when(redisTemplate.opsForValue()).thenReturn(valueOperations);
        doThrow(new RuntimeException("Redis write timeout"))
                .when(valueOperations).set(anyString(), eq("1"), any(Duration.class));
        when(redisTemplate.hasKey(anyString()))
                .thenThrow(new RuntimeException("Redis read timeout"));

        TokenBlacklistService service = new TokenBlacklistService(redisProvider, true);
        String token = "jwt-fallback-token";

        service.blacklist(token, System.currentTimeMillis() + 60_000L);
        assertTrue(service.isBlacklisted(token));
    }
}
