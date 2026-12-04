package com.bidding.controller;

import com.bidding.common.GlobalExceptionHandler;
import com.bidding.common.ResultCode;
import com.bidding.common.Roles;
import com.bidding.dto.ExpertBatchScoreDTO;
import com.bidding.dto.ExpertScoreItemDTO;
import com.bidding.entity.Bid;
import com.bidding.entity.BidComplianceReport;
import com.bidding.entity.ExpertEvaluation;
import com.bidding.entity.TenderExpert;
import com.bidding.entity.TenderProject;
import com.bidding.entity.User;
import com.bidding.mapper.BidComplianceReportMapper;
import com.bidding.mapper.BidMapper;
import com.bidding.mapper.ExpertEvaluationMapper;
import com.bidding.mapper.TenderExpertMapper;
import com.bidding.mapper.TenderProjectMapper;
import com.bidding.mapper.UserMapper;
import com.bidding.security.LoginUser;
import com.bidding.service.ExpertEvaluationService;
import com.bidding.service.TenderUnitResolver;
import com.bidding.vo.BidVO;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.PropertyNamingStrategies;
import com.fasterxml.jackson.datatype.jsr310.JavaTimeModule;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.mockito.Mock;
import org.mockito.junit.jupiter.MockitoExtension;
import org.springframework.http.MediaType;
import org.springframework.http.converter.json.MappingJackson2HttpMessageConverter;
import org.springframework.security.authentication.UsernamePasswordAuthenticationToken;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.setup.MockMvcBuilders;

import java.math.BigDecimal;
import java.time.LocalDate;
import java.time.LocalDateTime;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;

import static org.hamcrest.Matchers.hasSize;
import static org.hamcrest.Matchers.is;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.Mockito.lenient;
import static org.mockito.Mockito.times;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

@ExtendWith(MockitoExtension.class)
class ExpertEvaluationControllerTest {

    @Mock
    private ExpertEvaluationMapper expertEvaluationMapper;

    @Mock
    private TenderProjectMapper tenderProjectMapper;

    @Mock
    private BidMapper bidMapper;

    @Mock
    private UserMapper userMapper;

    @Mock
    private TenderUnitResolver tenderUnitResolver;

    @Mock
    private TenderExpertMapper tenderExpertMapper;

    @Mock
    private BidComplianceReportMapper bidComplianceReportMapper;

    private ObjectMapper objectMapper;
    private MockMvc mockMvc;
    private TenderProject sampleProject;
    private Bid sampleBid1;
    private Bid sampleBid2;

    @BeforeEach
    void setUp() {
        this.objectMapper = new ObjectMapper();
        this.objectMapper.registerModule(new JavaTimeModule());
        this.objectMapper.setPropertyNamingStrategy(PropertyNamingStrategies.SNAKE_CASE);

        ExpertEvaluationService service = new ExpertEvaluationService(
                expertEvaluationMapper,
                tenderProjectMapper,
                bidMapper,
                userMapper,
                tenderUnitResolver,
                this.objectMapper,
                tenderExpertMapper,
                bidComplianceReportMapper
        );

        ExpertEvaluationController controller = new ExpertEvaluationController(service);

        MappingJackson2HttpMessageConverter converter =
                new MappingJackson2HttpMessageConverter(this.objectMapper);

        this.mockMvc = MockMvcBuilders.standaloneSetup(controller)
                .setControllerAdvice(new GlobalExceptionHandler())
                .setMessageConverters(converter)
                .build();

        sampleProject = new TenderProject();
        sampleProject.setId(100L);
        sampleProject.setTenderUnitId(200L);
        sampleProject.setEquipmentName("高精度数控机床采购项目");
        sampleProject.setProjectNumber("ZB-2026-TEST-001");
        sampleProject.setStatus("open");
        sampleProject.setDeadline(LocalDate.now().plusDays(15));
        sampleProject.setDeposit(new BigDecimal("50000.00"));

        sampleBid1 = new Bid();
        sampleBid1.setId(1001L);
        sampleBid1.setTenderProjectId(100L);
        sampleBid1.setTotalAmount(new BigDecimal("980000.00"));

        sampleBid2 = new Bid();
        sampleBid2.setId(1002L);
        sampleBid2.setTenderProjectId(100L);
        sampleBid2.setTotalAmount(new BigDecimal("1050000.00"));

        lenient().when(tenderProjectMapper.selectById(100L)).thenReturn(sampleProject);
        lenient().when(bidMapper.selectById(1001L)).thenReturn(sampleBid1);
        lenient().when(bidMapper.selectById(1002L)).thenReturn(sampleBid2);
    }

    @AfterEach
    void tearDown() {
        SecurityContextHolder.clearContext();
    }

    private void authenticateAs(Long userId, String role, String username) {
        User user = new User();
        user.setId(userId);
        user.setUsername(username != null ? username : "user_" + userId);
        user.setPassword("hashed");
        user.setRole(role);
        LoginUser loginUser = new LoginUser(user);
        SecurityContextHolder.getContext().setAuthentication(
                new UsernamePasswordAuthenticationToken(loginUser, null, List.of()));
    }

    @Test
    @DisplayName("归属招标方专家提交打分草稿：成功保存草稿")
    void submitScores_asExpert_draftSuccess() throws Exception {
        authenticateAs(501L, Roles.TENDER, "张专家");
        when(tenderUnitResolver.currentTenderUnitId()).thenReturn(200L);

        ExpertBatchScoreDTO dto = new ExpertBatchScoreDTO();
        dto.setExpertName("张专家");
        dto.setStatus("DRAFT");
        dto.setSignature("zhang-draft-token");

        ExpertScoreItemDTO item = new ExpertScoreItemDTO();
        item.setBidId(1001L);
        item.setTechnicalScore(new BigDecimal("48.50"));
        item.setBusinessScore(new BigDecimal("38.00"));
        item.setScoreModifications(List.of(
                Map.of("criterion", "技术方案", "ai_score", 45.0, "expert_score", 48.5, "reason", "方案配置更贴合生产实际")
        ));
        dto.setScores(List.of(item));

        mockMvc.perform(post("/api/tenders/100/experts/scores")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content(objectMapper.writeValueAsString(dto)))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.code", is(200)))
                .andExpect(jsonPath("$.data", is("评分已成功保存")));

        verify(expertEvaluationMapper, times(1)).insert(any(ExpertEvaluation.class));
    }

    @Test
    @DisplayName("归属招标方专家正式提交评分：状态为 SUBMITTED 并带有电子签名")
    void submitScores_asExpert_submittedSuccess() throws Exception {
        authenticateAs(502L, Roles.TENDER, "李专家");
        when(tenderUnitResolver.currentTenderUnitId()).thenReturn(200L);

        ExpertBatchScoreDTO dto = new ExpertBatchScoreDTO();
        dto.setExpertName("李专家");
        dto.setStatus("SUBMITTED");
        dto.setSignature("LI_EXPERT_E_SIGNATURE_2026");

        ExpertScoreItemDTO item = new ExpertScoreItemDTO();
        item.setBidId(1001L);
        item.setTechnicalScore(new BigDecimal("47.00"));
        item.setBusinessScore(new BigDecimal("39.00"));
        dto.setScores(List.of(item));

        mockMvc.perform(post("/api/tenders/100/experts/scores")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content(objectMapper.writeValueAsString(dto)))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.code", is(200)));

        verify(expertEvaluationMapper, times(1)).insert(any(ExpertEvaluation.class));
    }

    @Test
    @DisplayName("投标厂家严禁打分：拦截 403 FORBIDDEN")
    void submitScores_asManufacturer_forbidden() throws Exception {
        authenticateAs(301L, Roles.MANUFACTURER, "投标厂家代表");

        ExpertBatchScoreDTO dto = new ExpertBatchScoreDTO();
        dto.setBidId(1001L);
        dto.setTechnicalScore(new BigDecimal("50.00"));
        dto.setBusinessScore(new BigDecimal("40.00"));

        mockMvc.perform(post("/api/tenders/100/experts/scores")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content(objectMapper.writeValueAsString(dto)))
                .andExpect(status().isForbidden())
                .andExpect(jsonPath("$.code", is(ResultCode.FORBIDDEN.getCode())));
    }

    @Test
    @DisplayName("非归属招标单位越权给他人项目打分：拦截 403 FORBIDDEN")
    void submitScores_asOtherTenderUnit_forbidden() throws Exception {
        authenticateAs(299L, Roles.TENDER, "别家招标单位");
        when(tenderUnitResolver.currentTenderUnitId()).thenReturn(999L);

        ExpertBatchScoreDTO dto = new ExpertBatchScoreDTO();
        dto.setBidId(1001L);
        dto.setTechnicalScore(new BigDecimal("50.00"));
        dto.setBusinessScore(new BigDecimal("40.00"));

        mockMvc.perform(post("/api/tenders/100/experts/scores")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content(objectMapper.writeValueAsString(dto)))
                .andExpect(status().isForbidden())
                .andExpect(jsonPath("$.code", is(ResultCode.FORBIDDEN.getCode())))
                .andExpect(jsonPath("$.message", is("非本单位招标项目，无权参与评标打分")));
    }

    @Test
    @DisplayName("不存在的遗留角色（leader / expert_leader）打分或查汇总：一律 403 拦截")
    void legacyNonExistentRoles_forbiddenOnScoreAndSummary() throws Exception {
        authenticateAs(601L, "leader", "遗留组长");

        ExpertBatchScoreDTO dto = new ExpertBatchScoreDTO();
        dto.setBidId(1001L);
        dto.setTechnicalScore(new BigDecimal("50.00"));
        dto.setBusinessScore(new BigDecimal("40.00"));

        mockMvc.perform(post("/api/tenders/100/experts/scores")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content(objectMapper.writeValueAsString(dto)))
                .andExpect(status().isForbidden())
                .andExpect(jsonPath("$.code", is(ResultCode.FORBIDDEN.getCode())));

        mockMvc.perform(get("/api/tenders/100/experts/scores/summary"))
                .andExpect(status().isForbidden())
                .andExpect(jsonPath("$.code", is(ResultCode.FORBIDDEN.getCode())));

        authenticateAs(602L, "expert_leader", "遗留专家组长");
        mockMvc.perform(get("/api/tenders/100/experts/scores/summary"))
                .andExpect(status().isForbidden())
                .andExpect(jsonPath("$.code", is(ResultCode.FORBIDDEN.getCode())));
    }

    @Test
    @DisplayName("专家打分分值非法校验：负数、超满分 100 及总分不一致均返回 400")
    void submitScores_invalidScoreRangesOrMismatch_badRequest() throws Exception {
        authenticateAs(501L, Roles.TENDER, "张专家");
        when(tenderUnitResolver.currentTenderUnitId()).thenReturn(200L);

        // 1. 技术分为负
        ExpertBatchScoreDTO negativeDto = new ExpertBatchScoreDTO();
        negativeDto.setBidId(1001L);
        negativeDto.setTechnicalScore(new BigDecimal("-1.00"));
        negativeDto.setBusinessScore(new BigDecimal("30.00"));
        mockMvc.perform(post("/api/tenders/100/experts/scores")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content(objectMapper.writeValueAsString(negativeDto)))
                .andExpect(status().isBadRequest())
                .andExpect(jsonPath("$.code", is(ResultCode.BAD_REQUEST.getCode())));

        // 2. 技术分 + 商务分 > 100
        ExpertBatchScoreDTO overflowDto = new ExpertBatchScoreDTO();
        overflowDto.setBidId(1001L);
        overflowDto.setTechnicalScore(new BigDecimal("70.00"));
        overflowDto.setBusinessScore(new BigDecimal("40.00"));
        mockMvc.perform(post("/api/tenders/100/experts/scores")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content(objectMapper.writeValueAsString(overflowDto)))
                .andExpect(status().isBadRequest())
                .andExpect(jsonPath("$.code", is(ResultCode.BAD_REQUEST.getCode())));

        // 3. 显式传入 totalScore 与 tech + biz 不一致
        ExpertBatchScoreDTO mismatchDto = new ExpertBatchScoreDTO();
        mismatchDto.setBidId(1001L);
        mismatchDto.setTechnicalScore(new BigDecimal("45.00"));
        mismatchDto.setBusinessScore(new BigDecimal("35.00"));
        mismatchDto.setTotalScore(new BigDecimal("95.00"));
        mockMvc.perform(post("/api/tenders/100/experts/scores")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content(objectMapper.writeValueAsString(mismatchDto)))
                .andExpect(status().isBadRequest())
                .andExpect(jsonPath("$.code", is(ResultCode.BAD_REQUEST.getCode())))
                .andExpect(jsonPath("$.message", is("总分与技术标得分、商务标得分之和不一致")));
    }

    @Test
    @DisplayName("专家已正式提交后再次修改：拦截 400 防篡改")
    void submitScores_alreadySubmitted_locked() throws Exception {
        authenticateAs(503L, Roles.TENDER, "王专家");
        when(tenderUnitResolver.currentTenderUnitId()).thenReturn(200L);

        ExpertEvaluation existing = new ExpertEvaluation();
        existing.setId(999L);
        existing.setTenderId(100L);
        existing.setExpertId(503L);
        existing.setBidId(1001L);
        existing.setStatus("SUBMITTED");
        existing.setTechnicalScore(new BigDecimal("45.00"));
        existing.setBusinessScore(new BigDecimal("35.00"));
        existing.setTotalScore(new BigDecimal("80.00"));

        when(expertEvaluationMapper.selectOne(any())).thenReturn(existing);

        ExpertBatchScoreDTO dto = new ExpertBatchScoreDTO();
        dto.setBidId(1001L);
        dto.setTechnicalScore(new BigDecimal("49.00"));
        dto.setBusinessScore(new BigDecimal("39.00"));

        mockMvc.perform(post("/api/tenders/100/experts/scores")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content(objectMapper.writeValueAsString(dto)))
                .andExpect(status().isBadRequest())
                .andExpect(jsonPath("$.code", is(ResultCode.BAD_REQUEST.getCode())))
                .andExpect(jsonPath("$.message", is("专家评分已正式签署提交锁定，不可擅自修改")));
    }

    @Test
    @DisplayName("归属招标方专家查看自己的打分草稿与评审状态")
    void getMyScores_asExpert_success() throws Exception {
        authenticateAs(501L, Roles.TENDER, "张专家");
        when(tenderUnitResolver.currentTenderUnitId()).thenReturn(200L);

        BidVO b1 = new BidVO();
        b1.setId(1001L);
        b1.setManufacturerName("甲公司");
        b1.setTotalAmount(new BigDecimal("980000.00"));

        BidVO b2 = new BidVO();
        b2.setId(1002L);
        b2.setManufacturerName("乙公司");
        b2.setTotalAmount(new BigDecimal("1050000.00"));

        when(bidMapper.selectBidVOList(100L)).thenReturn(List.of(b1, b2));

        ExpertEvaluation eval1 = new ExpertEvaluation();
        eval1.setTenderId(100L);
        eval1.setExpertId(501L);
        eval1.setBidId(1001L);
        eval1.setTechnicalScore(new BigDecimal("48.50"));
        eval1.setBusinessScore(new BigDecimal("38.00"));
        eval1.setTotalScore(new BigDecimal("86.50"));
        eval1.setStatus("DRAFT");
        eval1.setUpdatedAt(LocalDateTime.now());

        when(expertEvaluationMapper.selectList(any())).thenReturn(List.of(eval1));

        mockMvc.perform(get("/api/tenders/100/experts/scores/my"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.code", is(200)))
                .andExpect(jsonPath("$.data.tender_id", is(100)))
                .andExpect(jsonPath("$.data.expert_id", is(501)))
                .andExpect(jsonPath("$.data.all_submitted", is(false)))
                .andExpect(jsonPath("$.data.items", hasSize(2)))
                .andExpect(jsonPath("$.data.items[0].bidder_name", is("甲公司")))
                .andExpect(jsonPath("$.data.items[0].status", is("DRAFT")))
                .andExpect(jsonPath("$.data.items[0].total_score", is(86.50)))
                .andExpect(jsonPath("$.data.items[1].bidder_name", is("乙公司")))
                .andExpect(jsonPath("$.data.items[1].status", is("NOT_STARTED")));
    }

    @Test
    @DisplayName("厂家查看汇总打分矩阵：拦截 403 FORBIDDEN")
    void getScoreSummary_asManufacturer_forbidden() throws Exception {
        authenticateAs(301L, Roles.MANUFACTURER, "投标厂家代表");

        mockMvc.perform(get("/api/tenders/100/experts/scores/summary"))
                .andExpect(status().isForbidden())
                .andExpect(jsonPath("$.code", is(ResultCode.FORBIDDEN.getCode())));
    }

    @Test
    @DisplayName("非归属招标方查看汇总矩阵：拦截 403 FORBIDDEN")
    void getScoreSummary_asOtherTenderUnit_forbidden() throws Exception {
        authenticateAs(201L, Roles.TENDER, "其它招标单位");
        when(tenderUnitResolver.currentTenderUnitId()).thenReturn(999L); // sampleProject is 200L

        mockMvc.perform(get("/api/tenders/100/experts/scores/summary"))
                .andExpect(status().isForbidden())
                .andExpect(jsonPath("$.code", is(ResultCode.FORBIDDEN.getCode())))
                .andExpect(jsonPath("$.message", is("非本单位招标项目，无权查看专家打分汇总")));
    }

    @Test
    @DisplayName("5名专家法定打分汇总：执行极值剔除（去掉一个最高分、一个最低分）")
    void getScoreSummary_fiveExperts_trimmedAverage() throws Exception {
        authenticateAs(201L, Roles.TENDER, "归属招标单位代表");
        when(tenderUnitResolver.currentTenderUnitId()).thenReturn(200L);

        BidVO b1 = new BidVO();
        b1.setId(1001L);
        b1.setManufacturerName("甲创新重工");
        b1.setTotalAmount(new BigDecimal("980000.00"));
        when(bidMapper.selectBidVOList(100L)).thenReturn(List.of(b1));

        // 构造 5 名专家的打分：
        // 专家1: 95.00（最高分，应剔除）
        // 专家2: 90.00
        // 专家3: 88.00
        // 专家4: 85.00
        // 专家5: 60.00（最低分，应剔除）
        // 剩余评分: 90.00, 88.00, 85.00 -> 和为 263.00, 平均为 87.67
        List<ExpertEvaluation> evals = new ArrayList<>();
        BigDecimal[][] scores = {
                {new BigDecimal("50.00"), new BigDecimal("45.00"), new BigDecimal("95.00")}, // 1
                {new BigDecimal("48.00"), new BigDecimal("42.00"), new BigDecimal("90.00")}, // 2
                {new BigDecimal("46.00"), new BigDecimal("42.00"), new BigDecimal("88.00")}, // 3
                {new BigDecimal("45.00"), new BigDecimal("40.00"), new BigDecimal("85.00")}, // 4
                {new BigDecimal("35.00"), new BigDecimal("25.00"), new BigDecimal("60.00")}, // 5
        };

        for (int i = 0; i < 5; i++) {
            ExpertEvaluation e = new ExpertEvaluation();
            e.setId((long) (i + 1));
            e.setTenderId(100L);
            e.setExpertId(500L + i + 1);
            e.setExpertName("专家_" + (i + 1));
            e.setBidId(1001L);
            e.setTechnicalScore(scores[i][0]);
            e.setBusinessScore(scores[i][1]);
            e.setTotalScore(scores[i][2]);
            e.setStatus("SUBMITTED");
            e.setSignature("sig_" + (i + 1));
            evals.add(e);
        }

        when(expertEvaluationMapper.selectList(any())).thenReturn(evals);

        mockMvc.perform(get("/api/tenders/100/experts/scores/summary"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.code", is(200)))
                .andExpect(jsonPath("$.data.tender_id", is(100)))
                .andExpect(jsonPath("$.data.submitted_experts_count", is(5)))
                .andExpect(jsonPath("$.data.is_trimmed", is(true)))
                .andExpect(jsonPath("$.data.rows", hasSize(1)))
                .andExpect(jsonPath("$.data.rows[0].bidder_name", is("甲创新重工")))
                .andExpect(jsonPath("$.data.rows[0].final_score", is(87.67)))
                .andExpect(jsonPath("$.data.rows[0].avg_technical_score", is(46.33)))
                .andExpect(jsonPath("$.data.rows[0].avg_business_score", is(41.33)))
                .andExpect(jsonPath("$.data.rows[0].rank", is(1)))
                // 验证极值单元格标记
                .andExpect(jsonPath("$.data.rows[0].expert_scores['501'].is_highest", is(true)))
                .andExpect(jsonPath("$.data.rows[0].expert_scores['501'].is_lowest", is(false)))
                .andExpect(jsonPath("$.data.rows[0].expert_scores['505'].is_lowest", is(true)))
                .andExpect(jsonPath("$.data.rows[0].expert_scores['505'].is_highest", is(false)))
                .andExpect(jsonPath("$.data.rows[0].expert_scores['502'].is_highest", is(false)))
                .andExpect(jsonPath("$.data.rows[0].expert_scores['502'].is_lowest", is(false)));
    }

    @Test
    @DisplayName("少于5名专家打分：不剔除极值，全量算术平均")
    void getScoreSummary_threeExperts_simpleAverage() throws Exception {
        authenticateAs(1L, Roles.ADMIN, "超级管理员");

        BidVO b1 = new BidVO();
        b1.setId(1001L);
        b1.setManufacturerName("甲公司");
        b1.setTotalAmount(new BigDecimal("880000.00"));
        when(bidMapper.selectBidVOList(100L)).thenReturn(List.of(b1));

        // 3 名专家打分：90.00, 85.00, 80.00 -> 平均 85.00
        List<ExpertEvaluation> evals = List.of(
                createSubmittedEval(1L, 100L, 501L, "专家1", 1001L, new BigDecimal("45.00"), new BigDecimal("45.00"), new BigDecimal("90.00")),
                createSubmittedEval(2L, 100L, 502L, "专家2", 1001L, new BigDecimal("45.00"), new BigDecimal("40.00"), new BigDecimal("85.00")),
                createSubmittedEval(3L, 100L, 503L, "专家3", 1001L, new BigDecimal("40.00"), new BigDecimal("40.00"), new BigDecimal("80.00"))
        );

        when(expertEvaluationMapper.selectList(any())).thenReturn(evals);

        mockMvc.perform(get("/api/tenders/100/experts/scores/summary"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.code", is(200)))
                .andExpect(jsonPath("$.data.submitted_experts_count", is(3)))
                .andExpect(jsonPath("$.data.is_trimmed", is(false)))
                .andExpect(jsonPath("$.data.rows[0].final_score", is(85.00)));
    }

    private ExpertEvaluation createSubmittedEval(Long id, Long tenderId, Long expertId, String expertName,
                                                 Long bidId, BigDecimal tech, BigDecimal biz, BigDecimal total) {
        ExpertEvaluation e = new ExpertEvaluation();
        e.setId(id);
        e.setTenderId(tenderId);
        e.setExpertId(expertId);
        e.setExpertName(expertName);
        e.setBidId(bidId);
        e.setTechnicalScore(tech);
        e.setBusinessScore(biz);
        e.setTotalScore(total);
        e.setStatus("SUBMITTED");
        e.setSignature("sig-" + expertId);
        return e;
    }

    @Test
    @DisplayName("指派的 EXPERT 角色可打分、普通成员看汇总 403、组长看汇总 200，且自动剔除初审 FAIL 废标单位")
    void expertRoleAssignmentSummaryIsolationAndFailBidFiltering() throws Exception {
        // 1. 指派的 EXPERT 成功打分
        authenticateAs(701L, Roles.EXPERT, "李组员");
        when(tenderExpertMapper.selectCount(any())).thenReturn(1L);

        ExpertBatchScoreDTO dto = new ExpertBatchScoreDTO();
        dto.setBidId(1001L);
        dto.setTechnicalScore(new BigDecimal("46.00"));
        dto.setBusinessScore(new BigDecimal("38.00"));
        mockMvc.perform(post("/api/tenders/100/experts/scores")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content(objectMapper.writeValueAsString(dto)))
                .andExpect(status().isOk());

        // 2. 未指派的 EXPERT 打分 403
        authenticateAs(702L, Roles.EXPERT, "未指派专家");
        when(tenderExpertMapper.selectCount(any())).thenReturn(0L);
        mockMvc.perform(post("/api/tenders/100/experts/scores")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content(objectMapper.writeValueAsString(dto)))
                .andExpect(status().isForbidden());

        // 3. 普通指派专家（member）查看汇总矩阵 403
        authenticateAs(701L, Roles.EXPERT, "李组员");
        TenderExpert memberAssignment = new TenderExpert();
        memberAssignment.setTenderId(100L);
        memberAssignment.setExpertUserId(701L);
        memberAssignment.setExpertRole("member");
        when(tenderExpertMapper.selectOne(any())).thenReturn(memberAssignment);

        mockMvc.perform(get("/api/tenders/100/experts/scores/summary"))
                .andExpect(status().isForbidden());

        // 4. getMyEvaluations 自动过滤 FAIL 废标单位并统计 disqualified_count=1
        when(tenderExpertMapper.selectCount(any())).thenReturn(1L);
        BidVO validBid = new BidVO();
        validBid.setId(1001L);
        validBid.setManufacturerName("甲合规公司");
        validBid.setTotalAmount(new BigDecimal("980000.00"));
        validBid.setStatus("submitted");

        BidVO failBid = new BidVO();
        failBid.setId(1002L);
        failBid.setManufacturerName("乙废标公司");
        failBid.setTotalAmount(new BigDecimal("900000.00"));
        failBid.setStatus("submitted");
        when(bidMapper.selectBidVOList(100L)).thenReturn(List.of(validBid, failBid));

        BidComplianceReport failReport = new BidComplianceReport();
        failReport.setId(11L);
        failReport.setTenderId(100L);
        failReport.setBidId(1002L);
        failReport.setOverallStatus("FAIL");
        when(bidComplianceReportMapper.selectList(any())).thenReturn(List.of(failReport));
        when(expertEvaluationMapper.selectList(any())).thenReturn(List.of());

        mockMvc.perform(get("/api/tenders/100/experts/scores/my"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.disqualified_count", is(1)))
                .andExpect(jsonPath("$.data.items", hasSize(1)))
                .andExpect(jsonPath("$.data.items[0].bid_id", is(1001)));

        // 5. 专家组长（leader）查看汇总矩阵 200，且已剔除 FAIL 废标单位
        authenticateAs(703L, Roles.EXPERT, "王组长");
        TenderExpert leaderAssignment = new TenderExpert();
        leaderAssignment.setTenderId(100L);
        leaderAssignment.setExpertUserId(703L);
        leaderAssignment.setExpertRole("leader");
        when(tenderExpertMapper.selectOne(any())).thenReturn(leaderAssignment);

        mockMvc.perform(get("/api/tenders/100/experts/scores/summary"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.disqualified_count", is(1)))
                .andExpect(jsonPath("$.data.rows", hasSize(1)))
                .andExpect(jsonPath("$.data.rows[0].bid_id", is(1001)));
    }
}
