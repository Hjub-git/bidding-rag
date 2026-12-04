package com.bidding.config;

import com.bidding.common.Result;
import com.bidding.common.ResultCode;
import com.bidding.security.JwtAuthenticationFilter;
import com.fasterxml.jackson.databind.ObjectMapper;
import jakarta.servlet.DispatcherType;
import jakarta.servlet.http.HttpServletResponse;
import lombok.RequiredArgsConstructor;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.http.HttpMethod;
import org.springframework.security.config.Customizer;
import org.springframework.security.config.annotation.method.configuration.EnableMethodSecurity;
import org.springframework.security.config.annotation.web.builders.HttpSecurity;
import org.springframework.security.config.annotation.web.configuration.EnableWebSecurity;
import org.springframework.security.config.http.SessionCreationPolicy;
import org.springframework.security.crypto.bcrypt.BCryptPasswordEncoder;
import org.springframework.security.crypto.password.PasswordEncoder;
import org.springframework.security.web.SecurityFilterChain;
import org.springframework.security.web.authentication.UsernamePasswordAuthenticationFilter;

import java.io.IOException;

/**
 * Spring Security 核心配置。
 * 思路：CSRF 关闭（无状态 JWT）+ 无会话 + 放行登录注册与公开读 + 其余需认证；
 * 具体“哪些角色能调哪个接口”用 @PreAuthorize 写在 Controller 方法上（见 @EnableMethodSecurity）。
 * 设计要点：SecurityFilterChain、过滤器链顺序、认证入口/拒绝处理器如何返回统一格式。
 */
@Configuration
@EnableWebSecurity
@EnableMethodSecurity
@RequiredArgsConstructor
public class SecurityConfig {

    private final JwtAuthenticationFilter jwtAuthenticationFilter;
    private final ObjectMapper objectMapper;

    @Bean
    public PasswordEncoder passwordEncoder() {
        return new BCryptPasswordEncoder();
    }

    @Bean
    public SecurityFilterChain filterChain(HttpSecurity http) throws Exception {
        http
            .csrf(csrf -> csrf.disable())
            .cors(Customizer.withDefaults())
            .sessionManagement(sm -> sm.sessionCreationPolicy(SessionCreationPolicy.STATELESS))
            .authorizeHttpRequests(auth -> auth
                // ① SSE 的 ASYNC dispatch 必须显式放行。
                //    JwtAuthenticationFilter 是 OncePerRequestFilter，默认跳过 async dispatch，
                //    于是 async 续传时 SecurityContext 为空；若不在这里放行，AuthorizationFilter
                //    会把同一请求判定为"未认证"→ 403，且此时响应已提交，异常处理器也救不回来
                //    （日志：Unable to handle the Spring Security Exception because the response is already committed）。
                .dispatcherTypeMatchers(DispatcherType.ASYNC, DispatcherType.ERROR).permitAll()
                // Actuator 健康探针与内部监控指标（Nginx 侧不对外网转发 /actuator，仅供内部 Prometheus / 探针抓取）
                .requestMatchers(HttpMethod.GET, "/actuator/health", "/actuator/health/**", "/actuator/info", "/actuator/prometheus").permitAll()
                // ② 封闭清标平台：仅放行登录与登出（登出内部自行校验 Bearer Token），其余全部需要认证
                .requestMatchers(HttpMethod.POST, "/api/auth/login", "/api/auth/logout").permitAll()
                .anyRequest().authenticated())
            .exceptionHandling(e -> e
                .authenticationEntryPoint((req, res, ex) -> writeJson(res, ResultCode.UNAUTHORIZED))
                .accessDeniedHandler((req, res, ex) -> writeJson(res, ResultCode.FORBIDDEN)))
            .addFilterBefore(jwtAuthenticationFilter, UsernamePasswordAuthenticationFilter.class);

        return http.build();
    }

    private void writeJson(HttpServletResponse response, ResultCode code) throws IOException {
        response.setStatus(code.getCode());
        response.setContentType("application/json;charset=UTF-8");
        response.getWriter().write(objectMapper.writeValueAsString(
                Result.error(code.getCode(), code.getMessage())));
    }
}
