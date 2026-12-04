package com.bidding.service;

import com.bidding.common.BusinessException;
import com.bidding.common.ResultCode;
import com.bidding.common.Roles;
import com.bidding.entity.TenderProject;
import com.bidding.entity.User;
import com.bidding.mapper.TenderExpertMapper;
import com.bidding.mapper.TenderProjectMapper;
import com.bidding.security.LoginUser;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.mockito.Mock;
import org.mockito.junit.jupiter.MockitoExtension;
import org.springframework.security.authentication.UsernamePasswordAuthenticationToken;
import org.springframework.security.core.context.SecurityContextHolder;

import java.util.List;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertSame;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.Mockito.when;

@ExtendWith(MockitoExtension.class)
class RagPermissionServiceTest {

    @Mock
    private TenderProjectMapper tenderProjectMapper;

    @Mock
    private TenderUnitResolver tenderUnitResolver;

    @Mock
    private TenderExpertMapper tenderExpertMapper;

    private RagPermissionService permissionService;

    @BeforeEach
    void setUp() {
        permissionService = new RagPermissionService(tenderProjectMapper, tenderUnitResolver, tenderExpertMapper);
    }

    @AfterEach
    void tearDown() {
        SecurityContextHolder.clearContext();
    }

    private void authenticate(Long userId, String role) {
        User user = new User();
        user.setId(userId);
        user.setUsername("user_" + userId);
        user.setPassword("hashed");
        user.setRole(role);
        LoginUser loginUser = new LoginUser(user);
        SecurityContextHolder.getContext().setAuthentication(
                new UsernamePasswordAuthenticationToken(loginUser, null, List.of()));
    }

    private TenderProject project(Long id, Long tenderUnitId, String status) {
        TenderProject p = new TenderProject();
        p.setId(id);
        p.setTenderUnitId(tenderUnitId);
        p.setStatus(status);
        return p;
    }

    @Test
    void adminCanAskAndUpload() {
        TenderProject p = project(1L, 100L, "open");
        when(tenderProjectMapper.selectById(1L)).thenReturn(p);
        authenticate(1L, Roles.ADMIN);

        assertSame(p, permissionService.assertCanAsk(1L));
        assertSame(p, permissionService.assertCanUpload(1L));
    }

    @Test
    void ownerTenderCanAskAndUpload() {
        TenderProject p = project(2L, 200L, "open");
        when(tenderProjectMapper.selectById(2L)).thenReturn(p);
        when(tenderUnitResolver.currentTenderUnitId()).thenReturn(200L);
        authenticate(20L, Roles.TENDER);

        assertSame(p, permissionService.assertCanAsk(2L));
        assertSame(p, permissionService.assertCanUpload(2L));
    }

    @Test
    void nonOwnerTenderForbiddenForAskAndUpload() {
        TenderProject p = project(3L, 200L, "open");
        when(tenderProjectMapper.selectById(3L)).thenReturn(p);
        when(tenderUnitResolver.currentTenderUnitId()).thenReturn(999L);
        authenticate(21L, Roles.TENDER);

        BusinessException askEx = assertThrows(BusinessException.class, () -> permissionService.assertCanAsk(3L));
        assertEquals(ResultCode.FORBIDDEN.getCode(), askEx.getCode());

        BusinessException uploadEx = assertThrows(BusinessException.class, () -> permissionService.assertCanUpload(3L));
        assertEquals(ResultCode.FORBIDDEN.getCode(), uploadEx.getCode());
    }

    @Test
    void manufacturerForbiddenForAskAndUpload() {
        TenderProject p = project(4L, 200L, "open");
        when(tenderProjectMapper.selectById(4L)).thenReturn(p);
        authenticate(30L, Roles.MANUFACTURER);

        BusinessException askEx = assertThrows(BusinessException.class, () -> permissionService.assertCanAsk(4L));
        assertEquals(ResultCode.FORBIDDEN.getCode(), askEx.getCode());

        BusinessException uploadEx = assertThrows(BusinessException.class, () -> permissionService.assertCanUpload(4L));
        assertEquals(ResultCode.FORBIDDEN.getCode(), uploadEx.getCode());
    }

    @Test
    void assignedExpertCanAskButCannotUpload() {
        TenderProject p = project(5L, 200L, "open");
        when(tenderProjectMapper.selectById(5L)).thenReturn(p);
        when(tenderExpertMapper.selectCount(any())).thenReturn(1L);
        authenticate(41L, Roles.EXPERT);

        assertSame(p, permissionService.assertCanAsk(5L));

        BusinessException uploadEx = assertThrows(BusinessException.class, () -> permissionService.assertCanUpload(5L));
        assertEquals(ResultCode.FORBIDDEN.getCode(), uploadEx.getCode());
    }

    @Test
    void unassignedExpertForbiddenForAsk() {
        TenderProject p = project(6L, 200L, "open");
        when(tenderProjectMapper.selectById(6L)).thenReturn(p);
        when(tenderExpertMapper.selectCount(any())).thenReturn(0L);
        authenticate(42L, Roles.EXPERT);

        BusinessException askEx = assertThrows(BusinessException.class, () -> permissionService.assertCanAsk(6L));
        assertEquals(ResultCode.FORBIDDEN.getCode(), askEx.getCode());
    }

    @Test
    void unknownRoleFailClosed403() {
        TenderProject p = project(8L, 200L, "open");
        when(tenderProjectMapper.selectById(8L)).thenReturn(p);
        authenticate(40L, "auditor");

        BusinessException askEx = assertThrows(BusinessException.class, () -> permissionService.assertCanAsk(8L));
        assertEquals(ResultCode.FORBIDDEN.getCode(), askEx.getCode());

        BusinessException uploadEx = assertThrows(BusinessException.class, () -> permissionService.assertCanUpload(8L));
        assertEquals(ResultCode.FORBIDDEN.getCode(), uploadEx.getCode());
    }

    @Test
    void missingProjectReturns404() {
        when(tenderProjectMapper.selectById(404L)).thenReturn(null);
        authenticate(1L, Roles.ADMIN);

        BusinessException ex = assertThrows(BusinessException.class, () -> permissionService.assertCanAsk(404L));
        assertEquals(ResultCode.NOT_FOUND.getCode(), ex.getCode());
    }
}
