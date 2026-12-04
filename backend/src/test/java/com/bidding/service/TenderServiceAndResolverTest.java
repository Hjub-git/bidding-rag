package com.bidding.service;

import com.bidding.common.BusinessException;
import com.bidding.common.ResultCode;
import com.bidding.common.Roles;
import com.bidding.dto.TenderRequest;
import com.bidding.dto.TenderUpdateRequest;
import com.bidding.entity.TenderProject;
import com.bidding.entity.TenderUnit;
import com.bidding.entity.User;
import com.bidding.mapper.TenderExpertMapper;
import com.bidding.mapper.TenderProjectMapper;
import com.bidding.mapper.TenderUnitMapper;
import com.bidding.mapper.UserMapper;
import com.bidding.security.LoginUser;
import com.bidding.service.impl.TenderServiceImpl;
import com.bidding.vo.TenderVO;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.mockito.ArgumentCaptor;
import org.mockito.Mock;
import org.mockito.junit.jupiter.MockitoExtension;
import org.springframework.security.authentication.UsernamePasswordAuthenticationToken;
import org.springframework.security.core.context.SecurityContextHolder;

import java.math.BigDecimal;
import java.time.LocalDate;
import java.util.List;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

@ExtendWith(MockitoExtension.class)
class TenderServiceAndResolverTest {

    @Mock
    private TenderProjectMapper tenderProjectMapper;

    @Mock
    private TenderUnitMapper tenderUnitMapper;

    @Mock
    private TenderExpertMapper tenderExpertMapper;

    @Mock
    private UserMapper userMapper;

    private TenderUnitResolver tenderUnitResolver;
    private TenderServiceImpl tenderService;

    @BeforeEach
    void setUp() {
        tenderUnitResolver = new TenderUnitResolver(tenderUnitMapper, userMapper);
        tenderService = new TenderServiceImpl(tenderProjectMapper, tenderUnitMapper, tenderExpertMapper, userMapper);
    }

    @AfterEach
    void tearDown() {
        SecurityContextHolder.clearContext();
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

    @Test
    void tenderUnitResolver_prefersUserTenderUnitIdThenFallsBackToTenderUnitsUserId() {
        authenticate(88L, Roles.TENDER);
        User employee = new User();
        employee.setId(88L);
        employee.setTenderUnitId(205L);
        when(userMapper.selectById(88L)).thenReturn(employee);

        assertEquals(205L, tenderUnitResolver.currentTenderUnitId());

        // 回退查 tender_units.user_id
        employee.setTenderUnitId(null);
        TenderUnit legacyUnit = new TenderUnit();
        legacyUnit.setId(301L);
        legacyUnit.setUserId(88L);
        when(tenderUnitMapper.selectOne(any())).thenReturn(legacyUnit);

        assertEquals(301L, tenderUnitResolver.currentTenderUnitId());
    }

    @Test
    void myTenders_asExpert_queriesAssignedTenders() {
        authenticate(701L, Roles.EXPERT);
        TenderVO vo = new TenderVO();
        vo.setId(100L);
        vo.setProjectNumber("ZB-001");
        when(tenderProjectMapper.selectExpertTenderVOList(701L)).thenReturn(List.of(vo));

        List<TenderVO> result = tenderService.listMyTenders();
        assertEquals(1, result.size());
        assertEquals(100L, result.get(0).getId());
        verify(tenderProjectMapper).selectExpertTenderVOList(701L);
    }

    @Test
    void getTender_enforcesRoleIsolationForExpertAndTenderAndAllowsAdmin() {
        TenderVO vo = new TenderVO();
        vo.setId(100L);
        vo.setTenderUnitId(200L);
        when(tenderProjectMapper.selectTenderVOById(100L)).thenReturn(vo);

        authenticate(1L, Roles.ADMIN);
        assertEquals(100L, tenderService.getTender(100L).getId());

        authenticate(701L, Roles.EXPERT);
        when(tenderExpertMapper.selectCount(any())).thenReturn(0L);
        BusinessException expertEx = assertThrows(BusinessException.class, () -> tenderService.getTender(100L));
        assertEquals(ResultCode.FORBIDDEN.getCode(), expertEx.getCode());

        when(tenderExpertMapper.selectCount(any())).thenReturn(1L);
        assertEquals(100L, tenderService.getTender(100L).getId());

        authenticate(21L, Roles.TENDER);
        User otherStaff = new User();
        otherStaff.setId(21L);
        otherStaff.setTenderUnitId(999L);
        when(userMapper.selectById(21L)).thenReturn(otherStaff);
        BusinessException tenderEx = assertThrows(BusinessException.class, () -> tenderService.getTender(100L));
        assertEquals(ResultCode.FORBIDDEN.getCode(), tenderEx.getCode());
    }

    @Test
    void createTender_acceptsRelaxedFieldsAndPersistsBudgetAndDelivery() {
        authenticate(20L, Roles.TENDER);
        User staff = new User();
        staff.setId(20L);
        staff.setTenderUnitId(200L);
        when(userMapper.selectById(20L)).thenReturn(staff);

        TenderUnit unit = new TenderUnit();
        unit.setId(200L);
        unit.setStatus("active");
        when(tenderUnitMapper.selectById(200L)).thenReturn(unit);

        when(tenderProjectMapper.insert(any(TenderProject.class))).thenAnswer(inv -> {
            TenderProject tp = inv.getArgument(0);
            tp.setId(101L);
            return 1;
        });

        TenderVO returned = new TenderVO();
        returned.setId(101L);
        returned.setBudgetLimit(new BigDecimal("5000000.00"));
        when(tenderProjectMapper.selectTenderVOById(101L)).thenReturn(returned);

        TenderRequest req = new TenderRequest();
        req.setProjectNumber("ZB-2026-NEW");
        req.setEquipmentName("高端检测线");
        req.setDeadline(LocalDate.now().plusDays(15));
        req.setDeposit(new BigDecimal("50000.00"));
        req.setBudgetLimit(new BigDecimal("5000000.00"));
        req.setTenderMethod("invited");
        req.setDeliveryPeriod("60日历天");
        req.setWarrantyPeriod("24个月");

        TenderVO vo = tenderService.createTender(req);
        assertEquals(101L, vo.getId());

        ArgumentCaptor<TenderProject> captor = ArgumentCaptor.forClass(TenderProject.class);
        verify(tenderProjectMapper).insert(captor.capture());
        assertEquals(1, captor.getValue().getQuantity());
        assertEquals(new BigDecimal("5000000.00"), captor.getValue().getBudgetLimit());
        assertEquals("invited", captor.getValue().getTenderMethod());
        assertEquals("60日历天", captor.getValue().getDeliveryPeriod());
        assertEquals("24个月", captor.getValue().getWarrantyPeriod());
    }

    @Test
    void createTender_withoutDeposit_defaultsToZero_andCancelUpdateWorks() {
        authenticate(20L, Roles.TENDER);
        User staff = new User();
        staff.setId(20L);
        staff.setTenderUnitId(200L);
        when(userMapper.selectById(20L)).thenReturn(staff);

        TenderUnit unit = new TenderUnit();
        unit.setId(200L);
        unit.setStatus("active");
        when(tenderUnitMapper.selectById(200L)).thenReturn(unit);

        when(tenderProjectMapper.insert(any(TenderProject.class))).thenAnswer(inv -> {
            TenderProject tp = inv.getArgument(0);
            tp.setId(102L);
            return 1;
        });
        TenderVO returned = new TenderVO();
        returned.setId(102L);
        when(tenderProjectMapper.selectTenderVOById(102L)).thenReturn(returned);

        TenderRequest req = new TenderRequest();
        req.setProjectNumber("ZB-2026-NODP");
        req.setEquipmentName("免保证金测试标段");
        req.setDeadline(LocalDate.now().plusDays(10));
        req.setBudgetLimit(new BigDecimal("1000000.00"));

        tenderService.createTender(req);
        ArgumentCaptor<TenderProject> insertCaptor = ArgumentCaptor.forClass(TenderProject.class);
        verify(tenderProjectMapper).insert(insertCaptor.capture());
        assertEquals(BigDecimal.ZERO, insertCaptor.getValue().getDeposit());

        TenderProject existing = new TenderProject();
        existing.setId(102L);
        existing.setTenderUnitId(200L);
        existing.setStatus("open");
        existing.setDeadline(LocalDate.now().plusDays(10));
        when(tenderProjectMapper.selectById(102L)).thenReturn(existing);

        TenderUpdateRequest abortReq = new TenderUpdateRequest();
        abortReq.setStatus("cancelled");
        tenderService.updateTender(102L, abortReq);

        ArgumentCaptor<TenderProject> updateCaptor = ArgumentCaptor.forClass(TenderProject.class);
        verify(tenderProjectMapper).updateById(updateCaptor.capture());
        assertEquals("cancelled", updateCaptor.getValue().getStatus());
    }
}
