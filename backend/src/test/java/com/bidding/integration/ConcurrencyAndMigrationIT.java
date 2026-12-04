package com.bidding.integration;

import com.bidding.common.BusinessException;
import com.bidding.common.ResultCode;
import com.bidding.dto.ComplianceItemDecisionRequest;
import com.bidding.entity.AsyncTask;
import com.bidding.entity.BidComplianceReport;
import com.bidding.mapper.BidComplianceReportMapper;
import com.bidding.service.AsyncTaskService;
import com.bidding.service.BidComplianceService;
import com.fasterxml.jackson.databind.ObjectMapper;
import io.micrometer.core.instrument.MeterRegistry;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.Assumptions;
import org.junit.jupiter.api.MethodOrderer;
import org.junit.jupiter.api.Order;
import org.junit.jupiter.api.Tag;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestMethodOrder;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.test.context.DynamicPropertyRegistry;
import org.springframework.test.context.DynamicPropertySource;
import org.testcontainers.DockerClientFactory;
import org.testcontainers.containers.MySQLContainer;

import java.sql.Connection;
import java.sql.DriverManager;
import java.sql.Statement;
import java.time.LocalDateTime;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.Callable;
import java.util.concurrent.CyclicBarrier;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.stream.Collectors;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotEquals;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

/**
 * 真实 MySQL 并发一致性与 Flyway 迁移集成测试：
 * - 本地若提供 IT_MYSQL_PASSWORD / DB_PASSWORD，则使用完全隔离库 bidding_system_it（绝不触碰 bidding_system）；
 * - 否则使用 Testcontainers MySQL 8.4 容器（Docker 不可用时通过 Assumptions 跳过）。
 */
@Tag("integration")
@TestMethodOrder(MethodOrderer.OrderAnnotation.class)
@SpringBootTest(webEnvironment = SpringBootTest.WebEnvironment.NONE)
class ConcurrencyAndMigrationIT {

    private static final String ISOLATED_IT_DB = "bidding_system_it";

    private static boolean useLocalIsolatedMysql = false;
    private static String localHost = "127.0.0.1";
    private static String localPort = "3306";
    private static String localUser = "root";
    private static String localPassword = null;
    private static MySQLContainer<?> mysqlContainer;

    @Autowired
    private JdbcTemplate jdbcTemplate;

    @Autowired
    private AsyncTaskService asyncTaskService;

    @Autowired
    private BidComplianceService bidComplianceService;

    @Autowired
    private BidComplianceReportMapper bidComplianceReportMapper;

    @Autowired
    private ObjectMapper objectMapper;

    @Autowired
    private MeterRegistry meterRegistry;

    @DynamicPropertySource
    static void configureDatasource(DynamicPropertyRegistry registry) {
        String envPwd = System.getenv("IT_MYSQL_PASSWORD");
        if (envPwd == null || envPwd.isBlank()) {
            envPwd = System.getenv("DB_PASSWORD");
        }
        String envUser = System.getenv("IT_MYSQL_USER");
        if (envUser != null && !envUser.isBlank()) {
            localUser = envUser.trim();
        }
        String envHost = System.getenv("IT_MYSQL_HOST");
        if (envHost != null && !envHost.isBlank()) {
            localHost = envHost.trim();
        }
        String envPort = System.getenv("IT_MYSQL_PORT");
        if (envPort != null && !envPort.isBlank()) {
            localPort = envPort.trim();
        }

        String jdbcUrl;
        String username;
        String password;

        if (envPwd != null && !envPwd.isBlank()) {
            useLocalIsolatedMysql = true;
            localPassword = envPwd;
            recreateIsolatedDatabase();
            jdbcUrl = "jdbc:mysql://" + localHost + ":" + localPort + "/" + ISOLATED_IT_DB
                    + "?useUnicode=true&characterEncoding=utf8&serverTimezone=Asia/Shanghai"
                    + "&useSSL=false&allowPublicKeyRetrieval=true";
            username = localUser;
            password = localPassword;
        } else {
            boolean dockerAvailable = false;
            try {
                dockerAvailable = DockerClientFactory.instance().isDockerAvailable();
            } catch (Throwable ignored) {
                dockerAvailable = false;
            }
            Assumptions.assumeTrue(dockerAvailable,
                    "未设置 IT_MYSQL_PASSWORD/DB_PASSWORD 且 Docker 不可用，跳过真实 MySQL 集成测试");
            mysqlContainer = new MySQLContainer<>("mysql:8.4")
                    .withDatabaseName(ISOLATED_IT_DB)
                    .withUsername("test")
                    .withPassword("test");
            mysqlContainer.start();
            jdbcUrl = mysqlContainer.getJdbcUrl();
            username = mysqlContainer.getUsername();
            password = mysqlContainer.getPassword();
        }

        registry.add("spring.datasource.url", () -> jdbcUrl);
        registry.add("spring.datasource.username", () -> username);
        registry.add("spring.datasource.password", () -> password);
        registry.add("spring.flyway.enabled", () -> "true");
        registry.add("spring.flyway.clean-disabled", () -> "true");
        registry.add("app.redis.enabled", () -> "false");
        registry.add("management.health.redis.enabled", () -> "false");
        registry.add("rag.internal-token", () -> "it-test-only-rag-internal-token-2026");
        registry.add("jwt.secret", () -> "it-test-only-jwt-secret-key-must-be-at-least-32-bytes-long");
        registry.add("bidding.async.reap-interval-ms", () -> "3600000");
        registry.add("bidding.async.batch-reap-interval-ms", () -> "3600000");
    }

    private static void recreateIsolatedDatabase() {
        String adminUrl = "jdbc:mysql://" + localHost + ":" + localPort + "/"
                + "?useUnicode=true&characterEncoding=utf8&serverTimezone=Asia/Shanghai"
                + "&useSSL=false&allowPublicKeyRetrieval=true";
        try (Connection conn = DriverManager.getConnection(adminUrl, localUser, localPassword);
             Statement stmt = conn.createStatement()) {
            stmt.execute("DROP DATABASE IF EXISTS " + ISOLATED_IT_DB);
            stmt.execute("CREATE DATABASE " + ISOLATED_IT_DB
                    + " DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci");
        } catch (Exception e) {
            throw new IllegalStateException("初始化隔离测试库 " + ISOLATED_IT_DB + " 失败: " + e.getMessage(), e);
        }
    }

    @AfterAll
    static void cleanupIsolatedDatabase() {
        if (useLocalIsolatedMysql && localPassword != null) {
            String adminUrl = "jdbc:mysql://" + localHost + ":" + localPort + "/"
                    + "?useUnicode=true&characterEncoding=utf8&serverTimezone=Asia/Shanghai"
                    + "&useSSL=false&allowPublicKeyRetrieval=true";
            try (Connection conn = DriverManager.getConnection(adminUrl, localUser, localPassword);
                 Statement stmt = conn.createStatement()) {
                stmt.execute("DROP DATABASE IF EXISTS " + ISOLATED_IT_DB);
            } catch (Exception ignored) {
                // 清理失败不影响已结束测试的真实结果
            }
        } else if (mysqlContainer != null) {
            mysqlContainer.stop();
        }
    }

    @Test
    @Order(1)
    void flywayMigration_createsGeneratedColumnAndAuditTables() {
        Integer historyCount = jdbcTemplate.queryForObject(
                "SELECT COUNT(*) FROM flyway_schema_history WHERE success = 1", Integer.class);
        assertEquals(2, historyCount);

        String extra = jdbcTemplate.queryForObject(
                "SELECT EXTRA FROM information_schema.COLUMNS " +
                        "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'async_tasks' " +
                        "AND COLUMN_NAME = 'active_idempotency_key'",
                String.class);
        assertNotNull(extra);
        assertTrue(extra.toUpperCase().contains("GENERATED"),
                "async_tasks.active_idempotency_key 必须为 MySQL 生成列, 实际=" + extra);

        Integer uniqueIdx = jdbcTemplate.queryForObject(
                "SELECT COUNT(*) FROM information_schema.STATISTICS " +
                        "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'async_tasks' " +
                        "AND INDEX_NAME = 'uk_async_tasks_active_idem' AND NON_UNIQUE = 0",
                Integer.class);
        assertEquals(1, uniqueIdx);

        Integer auditTableExists = jdbcTemplate.queryForObject(
                "SELECT COUNT(*) FROM information_schema.TABLES " +
                        "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'bid_compliance_review_audits'",
                Integer.class);
        assertEquals(1, auditTableExists);

        Integer versionColExists = jdbcTemplate.queryForObject(
                "SELECT COUNT(*) FROM information_schema.COLUMNS " +
                        "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'bid_compliance_reports' " +
                        "AND COLUMN_NAME = 'version'",
                Integer.class);
        assertEquals(1, versionColExists);
    }

    @Test
    @Order(2)
    void asyncTask_20ConcurrentThreads_sameIdempotencyKey_createsOnlyOneActiveTask() throws Exception {
        String idemKey = "it-concurrent-idem-" + UUID.randomUUID();
        int threads = 20;
        CyclicBarrier barrier = new CyclicBarrier(threads);
        ExecutorService pool = Executors.newFixedThreadPool(threads);
        try {
            List<Callable<AsyncTask>> tasks = new ArrayList<>();
            for (int i = 0; i < threads; i++) {
                tasks.add(() -> {
                    barrier.await();
                    return asyncTaskService.createOrReuseIdempotentTask(
                            "EVALUATION_REPORT", "20线程并发幂等测试", 10L, 100L,
                            AsyncTaskService.SCOPE_TENDER_ONLY, idemKey);
                });
            }
            List<Future<AsyncTask>> futures = pool.invokeAll(tasks);
            List<AsyncTask> results = new ArrayList<>();
            for (Future<AsyncTask> f : futures) {
                results.add(f.get());
            }

            Set<String> taskIds = results.stream().map(AsyncTask::getTaskId).collect(Collectors.toSet());
            assertEquals(1, taskIds.size(), "20 个并发线程必须收敛为同一 taskId");

            long createdCount = results.stream().filter(t -> !t.isReused()).count();
            long reusedCount = results.stream().filter(AsyncTask::isReused).count();
            assertEquals(1L, createdCount, "reused=false 应恰好出现 1 次");
            assertEquals(19L, reusedCount, "reused=true 应恰好出现 19 次");

            Integer dbRows = jdbcTemplate.queryForObject(
                    "SELECT COUNT(*) FROM async_tasks WHERE idempotency_key = ?",
                    Integer.class, idemKey);
            assertEquals(1, dbRows);
        } finally {
            pool.shutdownNow();
        }
    }

    @Test
    @Order(3)
    void asyncTask_terminalStateAndProgressMonotonicity_andPostTerminalReuse() {
        String idemKey = "it-terminal-idem-" + UUID.randomUUID();
        AsyncTask first = asyncTaskService.createOrReuseIdempotentTask(
                "COLLUSION_DETECTION", "终态单调性测试", 11L, 200L,
                AsyncTaskService.SCOPE_TENDER_ONLY, idemKey);
        assertFalse(first.isReused());

        asyncTaskService.updateProgress(first.getTaskId(), 65, "阶段65%");
        AsyncTask mid = asyncTaskService.getTask(first.getTaskId());
        assertEquals("RUNNING", mid.getStatus());
        assertEquals(65, mid.getProgress());

        // 进度倒退必须被原子 SQL 忽略
        asyncTaskService.updateProgress(first.getTaskId(), 30, "非法回退30%");
        AsyncTask afterRegression = asyncTaskService.getTask(first.getTaskId());
        assertEquals(65, afterRegression.getProgress());

        // 落 COMPLETED 终态后，再调用 failTask 与 updateProgress 均不可逆转
        asyncTaskService.completeTask(first.getTaskId(), Map.of("risk", "LOW"));
        asyncTaskService.failTask(first.getTaskId(), "迟到失败覆盖");
        asyncTaskService.updateProgress(first.getTaskId(), 90, "迟到进度覆盖");

        AsyncTask terminal = asyncTaskService.getTask(first.getTaskId());
        assertEquals("COMPLETED", terminal.getStatus());
        assertEquals(100, terminal.getProgress());
        assertNull(terminal.getErrorMessage());
        assertNull(terminal.getLeaseUntil());

        // 生成列 active_idempotency_key 必须自动转为 NULL，释放互斥锁
        String activeIdem = jdbcTemplate.queryForObject(
                "SELECT active_idempotency_key FROM async_tasks WHERE task_id = ?",
                String.class, first.getTaskId());
        assertNull(activeIdem);

        // 终态后可用同一 idempotencyKey 成功创建第 2 个任务
        AsyncTask second = asyncTaskService.createOrReuseIdempotentTask(
                "COLLUSION_DETECTION", "终态后重跑", 11L, 200L,
                AsyncTaskService.SCOPE_TENDER_ONLY, idemKey);
        assertFalse(second.isReused());
        assertNotEquals(first.getTaskId(), second.getTaskId());

        Integer totalRows = jdbcTemplate.queryForObject(
                "SELECT COUNT(*) FROM async_tasks WHERE idempotency_key = ?",
                Integer.class, idemKey);
        assertEquals(2, totalRows);
    }

    @Test
    @Order(4)
    void zombieLeaseReclaim_andManualDecisionOptimisticLock_underConcurrency() throws Exception {
        // 1. 僵尸任务租约回收 + Micrometer Counter 校验
        String zombieTaskId = "it-zombie-" + UUID.randomUUID().toString().replace("-", "");
        String zombieIdemKey = "it-zombie-idem-" + UUID.randomUUID();
        LocalDateTime expiredAt = LocalDateTime.now().minusMinutes(5);
        jdbcTemplate.update(
                "INSERT INTO async_tasks (task_id, task_type, owner_user_id, tender_id, task_scope, " +
                        "status, progress, message, lease_until, attempt_count, idempotency_key, created_at, updated_at) " +
                        "VALUES (?, 'EVALUATION_REPORT', 1, 300, 'TENDER_ONLY', 'RUNNING', 40, '执行中', ?, 1, ?, NOW(), NOW())",
                zombieTaskId, expiredAt, zombieIdemKey);

        double counterBefore = meterRegistry.counter("bidding_async_tasks_reclaimed_total").count();
        int reaped = asyncTaskService.reapStaleTasks();
        assertEquals(1, reaped);

        AsyncTask reapedTask = asyncTaskService.getTask(zombieTaskId);
        assertEquals("FAILED", reapedTask.getStatus());
        assertNull(reapedTask.getLeaseUntil());
        double counterAfter = meterRegistry.counter("bidding_async_tasks_reclaimed_total").count();
        assertEquals(1.0, counterAfter - counterBefore);

        // 2. 两条线程持相同 expectedVersion=0 并发人工裁决，验证 1 成功 + 1 抛 409 CONFLICT + 1 条审计记录
        long bidId = 88001L;
        String techJson = objectMapper.writeValueAsString(List.of(
                Map.of("item_no", "T-01", "parameter_name", "主轴转速精度", "category", "技术参数",
                        "status", "NEEDS_REVIEW", "is_starred", false, "deviation_desc", "待人工复核")
        ));
        BidComplianceReport report = new BidComplianceReport();
        report.setTenderId(300L);
        report.setBidId(bidId);
        report.setOverallStatus("RISK");
        report.setSummary("待人工复核 1 项");
        report.setDisqualificationItems("[]");
        report.setTechnicalDeviationTable(techJson);
        report.setBusinessDeviationTable("[]");
        report.setPassCount(0);
        report.setFailCount(0);
        report.setRiskCount(0);
        report.setReviewCount(1);
        report.setVersion(0);
        bidComplianceReportMapper.insert(report);

        CyclicBarrier barrier = new CyclicBarrier(2);
        ExecutorService pool = Executors.newFixedThreadPool(2);
        try {
            Callable<Object> taskApprove = () -> {
                ComplianceItemDecisionRequest req = new ComplianceItemDecisionRequest();
                req.setTableType("technical");
                req.setItemIndex(0);
                req.setDecision("COMPLIANT");
                req.setReason("线程A复核通过");
                req.setExpectedVersion(0);
                barrier.await();
                try {
                    return bidComplianceService.decideComplianceItem(bidId, req, 101L, "reviewer_a");
                } catch (BusinessException ex) {
                    return ex;
                }
            };
            Callable<Object> taskReject = () -> {
                ComplianceItemDecisionRequest req = new ComplianceItemDecisionRequest();
                req.setTableType("technical");
                req.setItemIndex(0);
                req.setDecision("NEGATIVE_DEVIATION");
                req.setReason("线程B复核不通过");
                req.setExpectedVersion(0);
                barrier.await();
                try {
                    return bidComplianceService.decideComplianceItem(bidId, req, 102L, "reviewer_b");
                } catch (BusinessException ex) {
                    return ex;
                }
            };

            List<Future<Object>> futures = pool.invokeAll(List.of(taskApprove, taskReject));
            int successCount = 0;
            int conflictCount = 0;
            for (Future<Object> f : futures) {
                Object res = f.get();
                if (res instanceof BidComplianceReport) {
                    successCount++;
                } else if (res instanceof BusinessException ex) {
                    assertEquals(ResultCode.CONFLICT.getCode(), ex.getCode());
                    conflictCount++;
                }
            }
            assertEquals(1, successCount, "并发裁决必须恰好 1 个成功");
            assertEquals(1, conflictCount, "并发裁决必须恰好 1 个触发 409 CONFLICT");

            BidComplianceReport latest = bidComplianceService.getComplianceReport(bidId);
            assertEquals(1, latest.getVersion());
            assertEquals(0, latest.getReviewCount());

            Integer auditCount = jdbcTemplate.queryForObject(
                    "SELECT COUNT(*) FROM bid_compliance_review_audits WHERE bid_id = ?",
                    Integer.class, bidId);
            assertEquals(1, auditCount);
        } finally {
            pool.shutdownNow();
        }
    }
}
