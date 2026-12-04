package com.bidding.service;

import com.bidding.common.BusinessException;
import com.bidding.common.ResultCode;
import com.bidding.common.Roles;
import com.bidding.dto.LoginRequest;
import com.bidding.entity.User;
import com.bidding.mapper.UserMapper;
import com.bidding.security.JwtUtil;
import com.bidding.security.LoginAttemptService;
import com.bidding.service.impl.AuthServiceImpl;
import com.bidding.vo.LoginVO;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.mockito.Mock;
import org.mockito.junit.jupiter.MockitoExtension;
import org.springframework.security.crypto.bcrypt.BCryptPasswordEncoder;
import org.springframework.security.crypto.password.PasswordEncoder;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

@ExtendWith(MockitoExtension.class)
class AuthServiceImplTest {

    @Mock
    private UserMapper userMapper;

    @Mock
    private JwtUtil jwtUtil;

    @Mock
    private LoginAttemptService loginAttemptService;

    private PasswordEncoder passwordEncoder;
    private AuthServiceImpl authService;

    @BeforeEach
    void setUp() {
        passwordEncoder = new BCryptPasswordEncoder();
        authService = new AuthServiceImpl(userMapper, passwordEncoder, jwtUtil, loginAttemptService);
    }

    @Test
    void login_asManufacturer_throwsForbidden403AndRecordsFailure() {
        User mfg = new User();
        mfg.setId(30L);
        mfg.setUsername("mfg_user");
        mfg.setPassword(passwordEncoder.encode("Secret123"));
        mfg.setRole(Roles.MANUFACTURER);
        when(userMapper.selectOne(any())).thenReturn(mfg);

        LoginRequest req = new LoginRequest();
        req.setUsername("mfg_user");
        req.setPassword("Secret123");

        BusinessException ex = assertThrows(BusinessException.class, () -> authService.login(req));
        assertEquals(ResultCode.FORBIDDEN.getCode(), ex.getCode());
        assertEquals("封闭清标平台禁止投标人登录", ex.getMessage());
        verify(loginAttemptService).onFailure(anyString());
    }

    @Test
    void login_asAdminTenderOrExpert_succeeds() {
        for (String role : new String[]{Roles.ADMIN, Roles.TENDER, Roles.EXPERT}) {
            User user = new User();
            user.setId(10L);
            user.setUsername("user_" + role);
            user.setEmail(role + "@bidding.local");
            user.setPassword(passwordEncoder.encode("Secret123"));
            user.setRole(role);
            when(userMapper.selectOne(any())).thenReturn(user);
            when(jwtUtil.generateToken(10L, "user_" + role, role)).thenReturn("jwt-" + role);

            LoginRequest req = new LoginRequest();
            req.setUsername("user_" + role);
            req.setPassword("Secret123");

            LoginVO vo = authService.login(req);
            assertEquals(role, vo.getRole());
            assertEquals("jwt-" + role, vo.getToken());
        }
    }
}
