package com.bidding.controller;

import com.bidding.common.BusinessException;
import com.bidding.common.Result;
import com.bidding.common.ResultCode;
import com.bidding.dto.RagChatRequest;
import com.bidding.security.SecurityUtil;
import com.bidding.service.AiGovernanceService;
import com.bidding.service.RagPermissionService;
import com.bidding.service.RagProxyService;
import jakarta.servlet.http.HttpServletResponse;
import lombok.extern.slf4j.Slf4j;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.util.StringUtils;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;
import org.springframework.web.servlet.mvc.method.annotation.SseEmitter;

import java.util.Map;
import java.util.UUID;

/**
 * 招标文件智能问答、标书智能体检与投标合规预检统一入口。
 */
@Slf4j
@RestController
@RequestMapping("/api/rag")
public class RagController {

    private final RagPermissionService ragPermissionService;
    private final RagProxyService ragProxyService;
    private final AiGovernanceService aiGovernanceService;

    public RagController(RagPermissionService ragPermissionService, RagProxyService ragProxyService) {
        this(ragPermissionService, ragProxyService, null);
    }

    @Autowired
    public RagController(RagPermissionService ragPermissionService,
                         RagProxyService ragProxyService,
                         AiGovernanceService aiGovernanceService) {
        this.ragPermissionService = ragPermissionService;
        this.ragProxyService = ragProxyService;
        this.aiGovernanceService = aiGovernanceService;
    }

    @PostMapping("/chat")
    public SseEmitter chat(@RequestBody(required = false) RagChatRequest request,
                           HttpServletResponse response) {
        // 强制关闭反向代理（Nginx）缓冲，保证 SSE 逐 token 实时推送
        response.setCharacterEncoding("UTF-8");
        response.setHeader("X-Accel-Buffering", "no");
        response.setHeader("Cache-Control", "no-cache, no-transform");
        try {
            return doChat(request, response);
        } catch (BusinessException e) {
            return sseError(e.getCode(), e.getMessage());
        }
    }

    @GetMapping("/analysis")
    public Result<Map<String, Object>> getAnalysis(@RequestParam("tender_id") Long tenderId) {
        ragPermissionService.assertCanAsk(tenderId);
        return Result.ok(ragProxyService.getCachedAnalysis(tenderId));
    }

    @PostMapping("/analyze")
    public Result<Map<String, Object>> analyze(@RequestBody Map<String, Object> body) {
        Long tenderId = parseLong(body != null ? body.get("tender_id") : null);
        if (tenderId == null) {
            throw new BusinessException(ResultCode.BAD_REQUEST, "tender_id 不能为空");
        }
        boolean force = Boolean.TRUE.equals(body.get("force"));
        ragPermissionService.assertCanAsk(tenderId);
        return Result.ok(ragProxyService.getOrAnalyzeTender(tenderId, force));
    }

    @PostMapping("/compliance-check")
    public Result<Map<String, Object>> complianceCheck(@RequestBody Map<String, Object> body) {
        Long tenderId = parseLong(body != null ? body.get("tender_id") : null);
        String bidContent = body != null && body.get("bid_content") != null
                ? String.valueOf(body.get("bid_content")) : "";
        if (tenderId == null) {
            throw new BusinessException(ResultCode.BAD_REQUEST, "tender_id 不能为空");
        }
        if (!StringUtils.hasText(bidContent)) {
            throw new BusinessException(ResultCode.BAD_REQUEST, "投标响应内容不能为空");
        }
        ragPermissionService.assertCanAsk(tenderId);
        return Result.ok(ragProxyService.checkCompliance(tenderId, bidContent));
    }

    private SseEmitter doChat(RagChatRequest request, HttpServletResponse response) {
        if (request == null || request.getTenderId() == null) {
            throw new BusinessException(ResultCode.BAD_REQUEST, "tender_id 不能为空");
        }
        if (!StringUtils.hasText(request.getQuery())) {
            throw new BusinessException(ResultCode.BAD_REQUEST, "问题不能为空");
        }

        ragPermissionService.assertCanAsk(request.getTenderId());

        Long userId = currentUserIdOrNull();
        if (aiGovernanceService != null) {
            aiGovernanceService.checkAndConsumeQuota(userId, request.getTenderId(), "rag_chat");
        }

        String traceId = UUID.randomUUID().toString().replace("-", "");
        response.setHeader("X-Trace-Id", traceId);

        log.info("trace_id={} tender_id={} user_id={} role={} event=ask",
                traceId, request.getTenderId(), userId, SecurityUtil.getCurrentRole());

        return ragProxyService.streamChat(
                request.getTenderId(), request.getQuery(), request.getChatHistory(), traceId, userId);
    }

    private static Long currentUserIdOrNull() {
        try {
            return SecurityUtil.getCurrentUserId();
        } catch (BusinessException ignored) {
            return null;
        }
    }

    private static Long parseLong(Object val) {
        if (val instanceof Number n) return n.longValue();
        if (val instanceof String s && !s.isBlank()) {
            try {
                return Long.parseLong(s.trim());
            } catch (NumberFormatException ignored) {
                return null;
            }
        }
        return null;
    }

    private SseEmitter sseError(int code, String message) {
        SseEmitter emitter = new SseEmitter(10_000L);
        try {
            java.util.Map<String, Object> payload = new java.util.LinkedHashMap<>();
            payload.put("type", "error");
            // 前端严格校验 typeof payload.code === 'string'，统一输出字符串类型错误码
            payload.put("code", toSseErrorCode(code));
            payload.put("message", message);
            emitter.send(SseEmitter.event().data(payload));
        } catch (Exception ignored) {
        }
        emitter.complete();
        return emitter;
    }

    private static String toSseErrorCode(int code) {
        return switch (code) {
            case 400 -> "BAD_REQUEST";
            case 401 -> "UNAUTHORIZED";
            case 403 -> "FORBIDDEN";
            case 404 -> "NOT_FOUND";
            case 429 -> "TOO_MANY_REQUESTS";
            case 500 -> "INTERNAL_ERROR";
            default -> String.valueOf(code);
        };
    }
}
