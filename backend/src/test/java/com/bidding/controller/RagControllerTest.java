package com.bidding.controller;

import com.bidding.common.BusinessException;
import com.bidding.common.GlobalExceptionHandler;
import com.bidding.common.ResultCode;
import com.bidding.service.AiGovernanceService;
import com.bidding.service.RagPermissionService;
import com.bidding.service.RagProxyService;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.PropertyNamingStrategies;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.mockito.Mock;
import org.mockito.junit.jupiter.MockitoExtension;
import org.springframework.http.MediaType;
import org.springframework.http.converter.json.MappingJackson2HttpMessageConverter;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.MvcResult;
import org.springframework.test.web.servlet.setup.MockMvcBuilders;

import java.nio.charset.StandardCharsets;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.doThrow;
import static org.mockito.Mockito.when;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.asyncDispatch;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.request;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

/**
 * 验证 RagController SSE 错误帧中 code 字段严格为 String 类型，
 * 避免前端 typeof payload.code === 'string' 将整型错误码静默丢弃。
 */
@ExtendWith(MockitoExtension.class)
class RagControllerTest {

    @Mock
    private RagPermissionService ragPermissionService;

    @Mock
    private RagProxyService ragProxyService;

    @Mock
    private AiGovernanceService aiGovernanceService;

    private ObjectMapper objectMapper;
    private MockMvc mockMvc;

    @BeforeEach
    void setUp() {
        this.objectMapper = new ObjectMapper();
        this.objectMapper.setPropertyNamingStrategy(PropertyNamingStrategies.SNAKE_CASE);

        RagController controller = new RagController(ragPermissionService, ragProxyService, aiGovernanceService);
        this.mockMvc = MockMvcBuilders.standaloneSetup(controller)
                .setControllerAdvice(new GlobalExceptionHandler())
                .setMessageConverters(new MappingJackson2HttpMessageConverter(this.objectMapper))
                .build();
    }

    @Test
    void chat_whenMissingTenderId_emitsStringErrorCode() throws Exception {
        MvcResult asyncResult = mockMvc.perform(post("/api/rag/chat")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{\"query\":\"保证金是多少？\"}"))
                .andExpect(request().asyncStarted())
                .andReturn();

        MvcResult finalResult = mockMvc.perform(asyncDispatch(asyncResult))
                .andExpect(status().isOk())
                .andReturn();

        JsonNode payload = parseFirstSseData(finalResult.getResponse().getContentAsString(StandardCharsets.UTF_8));
        assertEquals("error", payload.path("type").asText());
        assertTrue(payload.get("code").isTextual(), "SSE 错误帧 code 必须为字符串类型");
        assertEquals("BAD_REQUEST", payload.get("code").asText());
    }

    @Test
    void chat_whenForbidden_emitsStringForbiddenCode() throws Exception {
        when(ragPermissionService.assertCanAsk(100L))
                .thenThrow(new BusinessException(ResultCode.FORBIDDEN, "保密期内不可提问"));

        MvcResult asyncResult = mockMvc.perform(post("/api/rag/chat")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{\"tender_id\":100,\"query\":\"技术参数有哪些？\"}"))
                .andExpect(request().asyncStarted())
                .andReturn();

        MvcResult finalResult = mockMvc.perform(asyncDispatch(asyncResult))
                .andExpect(status().isOk())
                .andReturn();

        JsonNode payload = parseFirstSseData(finalResult.getResponse().getContentAsString(StandardCharsets.UTF_8));
        assertEquals("error", payload.path("type").asText());
        assertTrue(payload.get("code").isTextual(), "SSE 错误帧 code 必须为字符串类型");
        assertEquals("FORBIDDEN", payload.get("code").asText());
        assertEquals("保密期内不可提问", payload.get("message").asText());
    }

    @Test
    void chat_whenRateLimited_emitsTooManyRequestsSseCode() throws Exception {
        doThrow(new BusinessException(ResultCode.TOO_MANY_REQUESTS, "请求过于频繁，请稍后再试"))
                .when(aiGovernanceService).checkAndConsumeQuota(any(), eq(100L), eq("rag_chat"));

        MvcResult asyncResult = mockMvc.perform(post("/api/rag/chat")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{\"tender_id\":100,\"query\":\"交货期要求？\"}"))
                .andExpect(request().asyncStarted())
                .andReturn();

        MvcResult finalResult = mockMvc.perform(asyncDispatch(asyncResult))
                .andExpect(status().isOk())
                .andReturn();

        JsonNode payload = parseFirstSseData(finalResult.getResponse().getContentAsString(StandardCharsets.UTF_8));
        assertEquals("error", payload.path("type").asText());
        assertEquals("TOO_MANY_REQUESTS", payload.path("code").asText());
    }

    private JsonNode parseFirstSseData(String sseBody) throws Exception {
        for (String line : sseBody.split("\\r?\\n")) {
            if (line.startsWith("data:")) {
                String json = line.substring(5).trim();
                return objectMapper.readTree(json);
            }
        }
        throw new AssertionError("未在 SSE 响应中找到 data 帧: " + sseBody);
    }
}
