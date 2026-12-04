-- =====================================================================
-- 08_async_tasks.sql
-- 为 async_tasks 增补归属与权限域字段（owner_user_id / tender_id / task_scope），
-- 用于封堵 GET /api/tasks/{taskId}/progress 的 IDOR 越权访问漏洞。
--
-- 说明：
--   1. 所有新增列均允许 NULL，完全兼容存量记录（查询侧对存量无归属记录采取 fail-closed，
--      仅 admin 可访问）。
--   2. MySQL 8 不支持 ADD COLUMN IF NOT EXISTS，采用 information_schema 探测 + PREPARE
--      实现幂等可重复执行。
-- =====================================================================

USE bidding_system;

-- 1. owner_user_id: 任务发起人用户 ID
SET @col_owner_exists := (
  SELECT COUNT(*) FROM information_schema.COLUMNS
  WHERE TABLE_SCHEMA = DATABASE()
    AND TABLE_NAME = 'async_tasks'
    AND COLUMN_NAME = 'owner_user_id'
);
SET @ddl_owner := IF(
  @col_owner_exists = 0,
  'ALTER TABLE async_tasks
     ADD COLUMN owner_user_id BIGINT NULL
     COMMENT ''任务发起人用户 ID（users.id，用于 IDOR 权限校验）''',
  'SELECT ''[skip] async_tasks.owner_user_id 已存在'' AS msg'
);
PREPARE stmt_owner FROM @ddl_owner;
EXECUTE stmt_owner;
DEALLOCATE PREPARE stmt_owner;

-- 2. tender_id: 任务所属招标项目 ID
SET @col_tender_exists := (
  SELECT COUNT(*) FROM information_schema.COLUMNS
  WHERE TABLE_SCHEMA = DATABASE()
    AND TABLE_NAME = 'async_tasks'
    AND COLUMN_NAME = 'tender_id'
);
SET @ddl_tender := IF(
  @col_tender_exists = 0,
  'ALTER TABLE async_tasks
     ADD COLUMN tender_id BIGINT NULL
     COMMENT ''任务所属招标项目 ID（tender_projects.id，用于按招标单位归属校验）''',
  'SELECT ''[skip] async_tasks.tender_id 已存在'' AS msg'
);
PREPARE stmt_tender FROM @ddl_tender;
EXECUTE stmt_tender;
DEALLOCATE PREPARE stmt_tender;

-- 3. task_scope: 任务访问权限域
SET @col_scope_exists := (
  SELECT COUNT(*) FROM information_schema.COLUMNS
  WHERE TABLE_SCHEMA = DATABASE()
    AND TABLE_NAME = 'async_tasks'
    AND COLUMN_NAME = 'task_scope'
);
SET @ddl_scope := IF(
  @col_scope_exists = 0,
  'ALTER TABLE async_tasks
     ADD COLUMN task_scope VARCHAR(32) NULL
     COMMENT ''任务权限域（TENDER_ONLY / OWNER_ONLY / ADMIN_ONLY）''',
  'SELECT ''[skip] async_tasks.task_scope 已存在'' AS msg'
);
PREPARE stmt_scope FROM @ddl_scope;
EXECUTE stmt_scope;
DEALLOCATE PREPARE stmt_scope;

-- 4. 组合索引：加速按发起人或项目检索任务
SET @idx_owner_tender_exists := (
  SELECT COUNT(*) FROM information_schema.STATISTICS
  WHERE TABLE_SCHEMA = DATABASE()
    AND TABLE_NAME = 'async_tasks'
    AND INDEX_NAME = 'idx_async_tasks_owner_tender'
);
SET @ddl_idx := IF(
  @idx_owner_tender_exists = 0,
  'ALTER TABLE async_tasks ADD KEY idx_async_tasks_owner_tender (owner_user_id, tender_id)',
  'SELECT ''[skip] idx_async_tasks_owner_tender 已存在'' AS msg'
);
PREPARE stmt_idx FROM @ddl_idx;
EXECUTE stmt_idx;
DEALLOCATE PREPARE stmt_idx;

-- =====================================================================
-- 状态机加固：心跳租约、尝试次数、活跃态幂等互斥锁与僵尸任务扫描索引
-- =====================================================================

-- 5. lease_until: 心跳租约过期时间
SET @col_lease_until_exists := (
  SELECT COUNT(*) FROM information_schema.COLUMNS
  WHERE TABLE_SCHEMA = DATABASE()
    AND TABLE_NAME = 'async_tasks'
    AND COLUMN_NAME = 'lease_until'
);
SET @ddl_lease_until := IF(
  @col_lease_until_exists = 0,
  'ALTER TABLE async_tasks
     ADD COLUMN lease_until DATETIME NULL
     COMMENT ''心跳租约过期时间（超时后由后台调度器回收为 FAILED）''',
  'SELECT ''[skip] async_tasks.lease_until 已存在'' AS msg'
);
PREPARE stmt_lease_until FROM @ddl_lease_until;
EXECUTE stmt_lease_until;
DEALLOCATE PREPARE stmt_lease_until;

-- 6. attempt_count: 执行尝试次数
SET @col_attempt_count_exists := (
  SELECT COUNT(*) FROM information_schema.COLUMNS
  WHERE TABLE_SCHEMA = DATABASE()
    AND TABLE_NAME = 'async_tasks'
    AND COLUMN_NAME = 'attempt_count'
);
SET @ddl_attempt_count := IF(
  @col_attempt_count_exists = 0,
  'ALTER TABLE async_tasks
     ADD COLUMN attempt_count INT NOT NULL DEFAULT 1
     COMMENT ''执行尝试次数''',
  'SELECT ''[skip] async_tasks.attempt_count 已存在'' AS msg'
);
PREPARE stmt_attempt_count FROM @ddl_attempt_count;
EXECUTE stmt_attempt_count;
DEALLOCATE PREPARE stmt_attempt_count;

-- 7. idempotency_key: 业务幂等键
SET @col_idempotency_key_exists := (
  SELECT COUNT(*) FROM information_schema.COLUMNS
  WHERE TABLE_SCHEMA = DATABASE()
    AND TABLE_NAME = 'async_tasks'
    AND COLUMN_NAME = 'idempotency_key'
);
SET @ddl_idempotency_key := IF(
  @col_idempotency_key_exists = 0,
  'ALTER TABLE async_tasks
     ADD COLUMN idempotency_key VARCHAR(128) NULL
     COMMENT ''业务幂等键（同标段同快照去重）''',
  'SELECT ''[skip] async_tasks.idempotency_key 已存在'' AS msg'
);
PREPARE stmt_idempotency_key FROM @ddl_idempotency_key;
EXECUTE stmt_idempotency_key;
DEALLOCATE PREPARE stmt_idempotency_key;

-- 8. active_idempotency_key: 生成列（仅 PENDING/RUNNING 期间非空，终态自动置 NULL 释放互斥锁）
SET @col_active_idem_exists := (
  SELECT COUNT(*) FROM information_schema.COLUMNS
  WHERE TABLE_SCHEMA = DATABASE()
    AND TABLE_NAME = 'async_tasks'
    AND COLUMN_NAME = 'active_idempotency_key'
);
SET @ddl_active_idem := IF(
  @col_active_idem_exists = 0,
  'ALTER TABLE async_tasks
     ADD COLUMN active_idempotency_key VARCHAR(128)
     GENERATED ALWAYS AS (IF(status IN (''PENDING'',''RUNNING''), idempotency_key, NULL)) STORED
     COMMENT ''活跃态幂等互斥键（PENDING/RUNNING 时等于 idempotency_key，终态为 NULL）''',
  'SELECT ''[skip] async_tasks.active_idempotency_key 已存在'' AS msg'
);
PREPARE stmt_active_idem FROM @ddl_active_idem;
EXECUTE stmt_active_idem;
DEALLOCATE PREPARE stmt_active_idem;

-- 9. 唯一索引：保证同任务在 PENDING/RUNNING 期间数据库层强互斥，终态后允许重跑
SET @idx_active_idem_exists := (
  SELECT COUNT(*) FROM information_schema.STATISTICS
  WHERE TABLE_SCHEMA = DATABASE()
    AND TABLE_NAME = 'async_tasks'
    AND INDEX_NAME = 'uk_async_tasks_active_idem'
);
SET @ddl_idx_active_idem := IF(
  @idx_active_idem_exists = 0,
  'ALTER TABLE async_tasks ADD UNIQUE KEY uk_async_tasks_active_idem (active_idempotency_key)',
  'SELECT ''[skip] uk_async_tasks_active_idem 已存在'' AS msg'
);
PREPARE stmt_idx_active_idem FROM @ddl_idx_active_idem;
EXECUTE stmt_idx_active_idem;
DEALLOCATE PREPARE stmt_idx_active_idem;

-- 10. 普通索引：加速僵尸租约扫描
SET @idx_status_lease_exists := (
  SELECT COUNT(*) FROM information_schema.STATISTICS
  WHERE TABLE_SCHEMA = DATABASE()
    AND TABLE_NAME = 'async_tasks'
    AND INDEX_NAME = 'idx_async_tasks_status_lease'
);
SET @ddl_idx_status_lease := IF(
  @idx_status_lease_exists = 0,
  'ALTER TABLE async_tasks ADD KEY idx_async_tasks_status_lease (status, lease_until)',
  'SELECT ''[skip] idx_async_tasks_status_lease 已存在'' AS msg'
);
PREPARE stmt_idx_status_lease FROM @ddl_idx_status_lease;
EXECUTE stmt_idx_status_lease;
DEALLOCATE PREPARE stmt_idx_status_lease;
