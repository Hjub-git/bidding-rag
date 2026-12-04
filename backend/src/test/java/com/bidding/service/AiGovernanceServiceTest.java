package com.bidding.service;

import com.bidding.common.BusinessException;
import com.bidding.common.GlobalExceptionHandler;
import com.bidding.common.Roles;
import com.bidding.config.RagClientConfig;
import com.bidding.controller.AiGovernanceController;
import com.bidding.entity.User;
import com.bidding.security.LoginUser;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.PropertyNamingStrategies;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.mockito.Mock;
import org.mockito.junit.jupiter.MockitoExtension;
import org.springframework.beans.factory.ObjectProvider;
import org.springframework.data.redis.core.HashOperations;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.data.redis.core.script.RedisScript;
import org.springframework.http.converter.json.MappingJackson2HttpMessageConverter;
import org.springframework.security.authentication.UsernamePasswordAuthenticationToken;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.test.util.ReflectionTestUtils;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.setup.MockMvcBuilders;

import java.io.IOException;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.util.List;
import java.util.Map;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyList;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.lenient;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.when;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

/**
 * AI 治理服务与令牌桶限流单元测试：
 * 1. 内存令牌桶双维度（用户/项目）限流触发 429 BusinessException；
 * 2. Redis + Lua 令牌桶脚本执行返回 0 时精确拦截 429；
 * 3. /api/governance/status 聚合 Python 侧指标及 Python 异常降级响应。
 */
@ExtendWith(MockitoExtension.class)
class AiGovernanceServiceTest {

    @Mock
    private ObjectProvider<StringRedisTemplate> redisProvider;

    @Mock
    private StringRedisTemplate redisTemplate;

    @Mock
    private HashOperations<String, Object, Object> hashOperations;

    @Mock
    private RagClientConfig ragClientConfig;

    @Mock
    private HttpClient httpClient;

    private ObjectMapper objectMapper;

    @BeforeEach
    void setUp() {
        objectMapper = new ObjectMapper();
        objectMapper.setPropertyNamingStrategy(PropertyNamingStrategies.SNAKE_CASE);
        lenient().when(ragClientConfig.getPythonBaseUrl()).thenReturn("http://127.0.0.1:8000");
        lenient().when(ragClientConfig.getInternalToken()).thenReturn("unit-test-internal-token-2026");
    }

    @AfterEach
    void tearDown() {
        SecurityContextHolder.clearContext();
    }

    @Test
    void inMemoryTokenBucket_enforcesUserAndTenderQuotaAndThrows429() {
        when(redisProvider.getIfAvailable()).thenReturn(null);
        AiGovernanceService service = new AiGovernanceService(
                redisProvider, false, ragClientConfig, httpClient, objectMapper);
        ReflectionTestUtils.setField(service, "userCapacity", 3L);
        ReflectionTestUtils.setField(service, "tenderCapacity", 10L);

        service.checkAndConsumeQuota(101L, 500L, "rag_chat");
        service.checkAndConsumeQuota(101L, 500L, "rag_chat");
        service.checkAndConsumeQuota(101L, 500L, "rag_chat");

        BusinessException ex = assertThrows(BusinessException.class,
                () -> service.checkAndConsumeQuota(101L, 500L, "rag_chat"));
        assertEquals(429, ex.getCode());

        // 切换新项目配额上限为 2，不同用户共享同一项目触发项目维度 429
        ReflectionTestUtils.setField(service, "tenderCapacity", 2L);
        service.checkAndConsumeQuota(102L, 501L, "rag_chat");
        service.checkAndConsumeQuota(103L, 501L, "rag_chat");
        BusinessException tenderEx = assertThrows(BusinessException.class,
                () -> service.checkAndConsumeQuota(104L, 501L, "rag_chat"));
        assertEquals(429, tenderEx.getCode());
    }

    @Test
    @SuppressWarnings("unchecked")
    void redisLuaTokenBucket_parsesAllowedAndBlockedResults() {
        when(redisProvider.getIfAvailable()).thenReturn(redisTemplate);
        AiGovernanceService service = new AiGovernanceService(
                redisProvider, true, ragClientConfig, httpClient, objectMapper);

        when(redisTemplate.execute(any(RedisScript.class), eq(List.of("bidding:ratelimit:user:88")),
                any(), any(), any(), any(), any()))
                .thenReturn(List.of(1L, 29L, 0L))
                .thenReturn(List.of(0L, 0L, 2L));
        when(redisTemplate.execute(any(RedisScript.class), eq(List.of("bidding:ratelimit:tender:200")),
                any(), any(), any(), any(), any()))
                .thenReturn(List.of(1L, 59L, 0L));

        service.checkAndConsumeQuota(88L, 200L, "compliance_check");

        BusinessException ex = assertThrows(BusinessException.class,
                () -> service.checkAndConsumeQuota(88L, 200L, "compliance_check"));
        assertEquals(429, ex.getCode());
    }

    @Test
    @SuppressWarnings("unchecked")
    void governanceStatus_aggregatesPythonMetricsAndDegradesGracefullyWhenUnreachable() throws Exception {
        when(redisProvider.getIfAvailable()).thenReturn(null);
        AiGovernanceService service = new AiGovernanceService(
                redisProvider, false, ragClientConfig, httpClient, objectMapper);

        HttpResponse<String> okResp = (HttpResponse<String>) mock(HttpResponse.class);
        when(okResp.statusCode()).thenReturn(200);
        when(okResp.body()).thenReturn("""
                {
                  "circuit_breaker": {"state": "CLOSED", "failure_count": 0},
                  "qa_cache": {"hits": 12, "misses": 3, "hit_rate": 0.8}
                }
                """);
        when(httpClient.send(any(HttpRequest.class), eq(HttpResponse.BodyHandlers.ofString())))
                .thenReturn(okResp);

        Map<String, Object> okStatus = service.getGovernanceStatus(1L, 100L);
        assertEquals(Boolean.TRUE, okStatus.get("python_reachable"));
        Map<String, Object> limiter = (Map<String, Object>) okStatus.get("rate_limiter");
        assertEquals("IN_MEMORY", limiter.get("mode"));
        assertEquals(30L, ((Number) limiter.get("user_remaining")).longValue());
        assertEquals("CLOSED", ((Map<String, Object>) okStatus.get("circuit_breaker")).get("state"));
        assertEquals(12, ((Number) ((Map<String, Object>) okStatus.get("qa_cache")).get("hits")).intValue());

        // Python 宕机不可达时应优雅降级而非抛出异常
        when(httpClient.send(any(HttpRequest.class), eq(HttpResponse.BodyHandlers.ofString())))
                .thenThrow(new IOException("Connection refused"));

        Map<String, Object> degraded = service.getGovernanceStatus(1L, 100L);
        assertEquals(Boolean.FALSE, degraded.get("python_reachable"));
        Map<String, Object> cb = (Map<String, Object>) degraded.get("circuit_breaker");
        assertEquals("UNREACHABLE", cb.get("state"));
        assertFalse((Boolean) cb.get("reachable"));
        assertTrue(degraded.containsKey("qa_cache"));
    }

    @Test
    @SuppressWarnings("unchecked")
    void governanceController_enforcesRoleAndReturnsAggregatedStatus() throws Exception {
        when(redisProvider.getIfAvailable()).thenReturn(null);
        AiGovernanceService service = new AiGovernanceService(
                redisProvider, false, ragClientConfig, httpClient, objectMapper);
        when(httpClient.send(any(HttpRequest.class), eq(HttpResponse.BodyHandlers.ofString())))
                .thenThrow(new IOException("down"));

        AiGovernanceController controller = new AiGovernanceController(service);
        MockMvc mockMvc = MockMvcBuilders.standaloneSetup(controller)
                .setControllerAdvice(new GlobalExceptionHandler())
                .setMessageConverters(new MappingJackson2HttpMessageConverter(objectMapper))
                .build();

        // 非管理员角色（招标方/评标专家/厂家）均禁止查看全局系统治理监控状态
        authenticate(20L, Roles.TENDER);
        mockMvc.perform(get("/api/governance/status?tender_id=100"))
                .andExpect(status().isForbidden())
                .andExpect(jsonPath("$.code").value(403));

        authenticate(30L, Roles.EXPERT);
        mockMvc.perform(get("/api/governance/status"))
                .andExpect(status().isForbidden())
                .andExpect(jsonPath("$.code").value(403));

        authenticate(50L, Roles.MANUFACTURER);
        mockMvc.perform(get("/api/governance/status"))
                .andExpect(status().isForbidden())
                .andExpect(jsonPath("$.code").value(403));

        // 仅系统管理员可查看（Python 不可达时仍 200 降级返回）
        authenticate(1L, Roles.ADMIN);
        mockMvc.perform(get("/api/governance/status?tender_id=100"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.code").value(200))
                .andExpect(jsonPath("$.data.rate_limiter.mode").value("IN_MEMORY"))
                .andExpect(jsonPath("$.data.circuit_breaker.state").value("UNREACHABLE"))
                .andExpect(jsonPath("$.data.python_reachable").value(false));
    }

    private void authenticate(Long userId, String role) {
        User u = new User();
        u.setId(userId);
        u.setUsername("u_" + userId);
        u.setRole(role);
        LoginUser lu = new LoginUser(u);
        SecurityContextHolder.getContext().setAuthentication(
                new UsernamePasswordAuthenticationToken(lu, null, lu.getAuthorities()));
    }
}
