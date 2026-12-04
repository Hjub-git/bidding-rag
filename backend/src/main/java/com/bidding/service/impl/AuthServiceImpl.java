package com.bidding.service.impl;

import com.baomidou.mybatisplus.core.conditions.query.LambdaQueryWrapper;
import com.bidding.common.BusinessException;
import com.bidding.common.ResultCode;
import com.bidding.common.Roles;
import com.bidding.dto.LoginRequest;
import com.bidding.entity.User;
import com.bidding.mapper.UserMapper;
import com.bidding.security.JwtUtil;
import com.bidding.security.LoginAttemptService;
import com.bidding.service.AuthService;
import com.bidding.vo.LoginVO;
import lombok.RequiredArgsConstructor;
import org.springframework.security.crypto.password.PasswordEncoder;
import org.springframework.stereotype.Service;
import org.springframework.web.context.request.RequestContextHolder;
import org.springframework.web.context.request.ServletRequestAttributes;

@Service
@RequiredArgsConstructor
public class AuthServiceImpl implements AuthService {

    private final UserMapper userMapper;
    private final PasswordEncoder passwordEncoder;
    private final JwtUtil jwtUtil;
    private final LoginAttemptService loginAttemptService;

    @Override
    public LoginVO login(LoginRequest request) {
        String key = request.getUsername() + "|" + clientIp();
        // 防爆破：锁定中直接拒绝
        loginAttemptService.checkBlocked(key);

        User user = userMapper.selectOne(new LambdaQueryWrapper<User>()
                .eq(User::getUsername, request.getUsername()));
        // 统一提示“用户名或密码错误”，不暴露到底哪个错（防用户名枚举）
        if (user == null || !passwordEncoder.matches(request.getPassword(), user.getPassword())) {
            loginAttemptService.onFailure(key);
            throw new BusinessException(ResultCode.UNAUTHORIZED, "用户名或密码错误");
        }
        if (Roles.MANUFACTURER.equalsIgnoreCase(user.getRole())) {
            loginAttemptService.onFailure(key);
            throw new BusinessException(ResultCode.FORBIDDEN, "封闭清标平台禁止投标人登录");
        }
        if (!Roles.ADMIN.equalsIgnoreCase(user.getRole())
                && !Roles.TENDER.equalsIgnoreCase(user.getRole())
                && !Roles.EXPERT.equalsIgnoreCase(user.getRole())) {
            loginAttemptService.onFailure(key);
            throw new BusinessException(ResultCode.FORBIDDEN, "当前角色无权登录本系统");
        }
        loginAttemptService.onSuccess(key);
        return buildLoginVO(user);
    }

    /** 获取当前请求的客户端 IP，用于登录防爆破的 key 维度 */
    private String clientIp() {
        if (RequestContextHolder.getRequestAttributes() instanceof ServletRequestAttributes attrs) {
            return attrs.getRequest().getRemoteAddr();
        }
        return "unknown";
    }

    private LoginVO buildLoginVO(User user) {
        String token = jwtUtil.generateToken(user.getId(), user.getUsername(), user.getRole());
        return new LoginVO(user.getId(), user.getUsername(), user.getEmail(), user.getRole(), token);
    }
}
