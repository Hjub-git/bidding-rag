package com.bidding.security;

import com.bidding.common.BusinessException;
import com.bidding.common.ResultCode;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.mockito.Mock;
import org.mockito.junit.jupiter.MockitoExtension;
import org.springframework.beans.factory.ObjectProvider;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.data.redis.core.ValueOperations;

import java.time.Duration;

import static org.junit.jupiter.api.Assertions.assertDoesNotThrow;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

@ExtendWith(MockitoExtension.class)
class LoginAttemptServiceTest {

    @Mock
    private ObjectProvider<StringRedisTemplate> redisProvider;

    @Mock
    private StringRedisTemplate redisTemplate;

    @Mock
    private ValueOperations<String, String> valueOperations;

    private LoginAttemptService createLocalService() {
        when(redisProvider.getIfAvailable()).thenReturn(null);
        return new LoginAttemptService(redisProvider, false);
    }

    @Test
    void accountLockedAfter5Failures() {
        LoginAttemptService service = createLocalService();
        String key = "alice|10.20.30.40";

        for (int i = 0; i < 4; i++) {
            service.onFailure(key);
            assertDoesNotThrow(() -> service.checkBlocked(key));
        }
        service.onFailure(key);

        BusinessException ex = assertThrows(BusinessException.class, () -> service.checkBlocked(key));
        assertEquals(ResultCode.TOO_MANY_REQUESTS.getCode(), ex.getCode());
    }

    @Test
    void ipLockedAfter20FailuresAcrossAccounts() {
        LoginAttemptService service = createLocalService();
        String ip = "192.168.10.88";

        for (int i = 1; i <= 19; i++) {
            service.onFailure("user" + i + "|" + ip);
        }
        assertDoesNotThrow(() -> service.checkBlocked("freshUser|" + ip));

        service.onFailure("user20|" + ip);
        BusinessException ex = assertThrows(BusinessException.class,
                () -> service.checkBlocked("freshUser|" + ip));
        assertEquals(ResultCode.TOO_MANY_REQUESTS.getCode(), ex.getCode());
    }

    @Test
    void loopbackIpExemptFromIpDimensionLock() {
        LoginAttemptService service = createLocalService();

        for (int i = 1; i <= 25; i++) {
            service.onFailure("localUser" + i + "|127.0.0.1");
        }
        // 127.0.0.1 豁免 IP 维度封禁，新账号仍可尝试登录
        assertDoesNotThrow(() -> service.checkBlocked("anotherUser|127.0.0.1"));

        // 但单账号 5 次失败仍应锁定该账号本身
        String target = "bob|127.0.0.1";
        for (int i = 0; i < 5; i++) {
            service.onFailure(target);
        }
        BusinessException ex = assertThrows(BusinessException.class, () -> service.checkBlocked(target));
        assertEquals(ResultCode.TOO_MANY_REQUESTS.getCode(), ex.getCode());
    }

    @Test
    void onSuccessResetsAccountCountAndUnlock() {
        LoginAttemptService service = createLocalService();
        String key = "carol|10.10.10.10";

        for (int i = 0; i < 4; i++) {
            service.onFailure(key);
        }
        service.onSuccess(key);

        // 重置后需要再累计 5 次才锁定，第 4 次不应锁定
        for (int i = 0; i < 4; i++) {
            service.onFailure(key);
            assertDoesNotThrow(() -> service.checkBlocked(key));
        }
        service.onFailure(key);
        assertThrows(BusinessException.class, () -> service.checkBlocked(key));

        // 成功后解除账号维度锁定
        service.onSuccess(key);
        assertDoesNotThrow(() -> service.checkBlocked(key));
    }

    @Test
    void redisBranchTracksCountsLocksAndClearsOnSuccess() {
        when(redisProvider.getIfAvailable()).thenReturn(redisTemplate);
        when(redisTemplate.opsForValue()).thenReturn(valueOperations);

        String key = "dave|172.16.0.5";
        String userCntKey = "bidding:login:cnt:u:" + key;
        String userBlkKey = "bidding:login:blk:u:" + key;
        String ipCntKey = "bidding:login:cnt:ip:172.16.0.5";
        String globalCntKey = "bidding:login:cnt:g:#global";

        when(valueOperations.increment(userCntKey)).thenReturn(1L, 5L);
        when(valueOperations.increment(ipCntKey)).thenReturn(1L, 2L);
        when(valueOperations.increment(globalCntKey)).thenReturn(1L, 2L);

        LoginAttemptService service = new LoginAttemptService(redisProvider, true);

        // 第一次失败设置过期时间
        service.onFailure(key);
        verify(redisTemplate).expire(eq(userCntKey), any(Duration.class));
        verify(redisTemplate).expire(eq(ipCntKey), any(Duration.class));
        verify(redisTemplate).expire(eq(globalCntKey), any(Duration.class));

        // 达到阈值 5 次写入锁定键并删除计数键
        service.onFailure(key);
        verify(valueOperations).set(eq(userBlkKey), eq("1"), any(Duration.class));
        verify(redisTemplate).delete(userCntKey);

        // Redis 存在锁定键时 checkBlocked 抛 429
        when(redisTemplate.hasKey("bidding:login:blk:g:#global")).thenReturn(Boolean.FALSE);
        when(redisTemplate.hasKey("bidding:login:blk:ip:172.16.0.5")).thenReturn(Boolean.FALSE);
        when(redisTemplate.hasKey(userBlkKey)).thenReturn(Boolean.TRUE);

        BusinessException ex = assertThrows(BusinessException.class, () -> service.checkBlocked(key));
        assertEquals(ResultCode.TOO_MANY_REQUESTS.getCode(), ex.getCode());

        // 登录成功清理 Redis 计数键与锁定键
        service.onSuccess(key);
        verify(redisTemplate).delete(userBlkKey);
    }

    @Test
    void redisFailureFallsBackToLocalMemory() {
        when(redisProvider.getIfAvailable()).thenReturn(redisTemplate);
        when(redisTemplate.opsForValue()).thenThrow(new RuntimeException("Redis unavailable"));
        when(redisTemplate.hasKey(anyString())).thenThrow(new RuntimeException("Redis unavailable"));

        LoginAttemptService service = new LoginAttemptService(redisProvider, true);
        String key = "erin|172.16.0.9";

        for (int i = 0; i < 5; i++) {
            service.onFailure(key);
        }
        BusinessException ex = assertThrows(BusinessException.class, () -> service.checkBlocked(key));
        assertEquals(ResultCode.TOO_MANY_REQUESTS.getCode(), ex.getCode());
    }
}
