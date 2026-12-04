-- =====================================================================
-- 12_business_alignment.sql
-- 跨层业务契约统一与封闭评审端结构对齐迁移脚本（全部幂等，MySQL 8.4 兼容）
-- 说明：同时兼容从全新 schema.sql + 02~11 顺序执行，以及老库增量升级执行。
-- =====================================================================

USE bidding_system;

-- ---------------------------------------------------------------------
-- 1. users：增加 tender_unit_id，并更新 role 注释为 tender/expert/admin
-- ---------------------------------------------------------------------
SET @c_users_tu := (
  SELECT COUNT(*) FROM information_schema.COLUMNS
  WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'users' AND COLUMN_NAME = 'tender_unit_id'
);
SET @ddl_users_tu := IF(
  @c_users_tu = 0,
  'ALTER TABLE users ADD COLUMN tender_unit_id BIGINT NULL COMMENT ''所属招标代理/清标单位 id（支持同机构多员工）''',
  'SELECT 1'
);
PREPARE s_users_tu FROM @ddl_users_tu; EXECUTE s_users_tu; DEALLOCATE PREPARE s_users_tu;

SET @i_users_tu := (
  SELECT COUNT(*) FROM information_schema.STATISTICS
  WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'users' AND INDEX_NAME = 'idx_users_tender_unit'
);
SET @ddl_i_users_tu := IF(
  @i_users_tu = 0,
  'ALTER TABLE users ADD KEY idx_users_tender_unit (tender_unit_id)',
  'SELECT 1'
);
PREPARE s_i_users_tu FROM @ddl_i_users_tu; EXECUTE s_i_users_tu; DEALLOCATE PREPARE s_i_users_tu;

ALTER TABLE users MODIFY COLUMN role VARCHAR(20) NOT NULL COMMENT 'tender/expert/admin';

-- ---------------------------------------------------------------------
-- 2. tender_units：移除 uk_tender_unit_user（若存在），确保 user_id BIGINT NULL
--    （先保障存在普通索引 idx_tender_unit_user 以支撑 fk_tender_unit_user 外键）
-- ---------------------------------------------------------------------
SET @i_tu_user := (
  SELECT COUNT(*) FROM information_schema.STATISTICS
  WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'tender_units' AND INDEX_NAME = 'idx_tender_unit_user'
);
SET @ddl_i_tu_user := IF(
  @i_tu_user = 0,
  'ALTER TABLE tender_units ADD KEY idx_tender_unit_user (user_id)',
  'SELECT 1'
);
PREPARE s_i_tu_user FROM @ddl_i_tu_user; EXECUTE s_i_tu_user; DEALLOCATE PREPARE s_i_tu_user;

SET @uk_tu_user := (
  SELECT COUNT(*) FROM information_schema.STATISTICS
  WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'tender_units' AND INDEX_NAME = 'uk_tender_unit_user'
);
SET @ddl_uk_tu_user := IF(
  @uk_tu_user > 0,
  'ALTER TABLE tender_units DROP INDEX uk_tender_unit_user',
  'SELECT 1'
);
PREPARE s_uk_tu_user FROM @ddl_uk_tu_user; EXECUTE s_uk_tu_user; DEALLOCATE PREPARE s_uk_tu_user;

ALTER TABLE tender_units
  MODIFY COLUMN user_id BIGINT NULL COMMENT '初始关联 users.id（兼容历史单账号）';

-- ---------------------------------------------------------------------
-- 3. manufacturers：移除 fk_manufacturer_user / uk_manufacturer_user，
--    确保 user_id BIGINT NULL，新增 unified_social_credit_code VARCHAR(64) NULL
-- ---------------------------------------------------------------------
SET @fk_mfg_user := (
  SELECT COUNT(*) FROM information_schema.TABLE_CONSTRAINTS
  WHERE TABLE_SCHEMA = DATABASE()
    AND TABLE_NAME = 'manufacturers'
    AND CONSTRAINT_NAME = 'fk_manufacturer_user'
    AND CONSTRAINT_TYPE = 'FOREIGN KEY'
);
SET @ddl_fk_mfg_user := IF(
  @fk_mfg_user > 0,
  'ALTER TABLE manufacturers DROP FOREIGN KEY fk_manufacturer_user',
  'SELECT 1'
);
PREPARE s_fk_mfg_user FROM @ddl_fk_mfg_user; EXECUTE s_fk_mfg_user; DEALLOCATE PREPARE s_fk_mfg_user;

SET @uk_mfg_user := (
  SELECT COUNT(*) FROM information_schema.STATISTICS
  WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'manufacturers' AND INDEX_NAME = 'uk_manufacturer_user'
);
SET @ddl_uk_mfg_user := IF(
  @uk_mfg_user > 0,
  'ALTER TABLE manufacturers DROP INDEX uk_manufacturer_user',
  'SELECT 1'
);
PREPARE s_uk_mfg_user FROM @ddl_uk_mfg_user; EXECUTE s_uk_mfg_user; DEALLOCATE PREPARE s_uk_mfg_user;

ALTER TABLE manufacturers
  MODIFY COLUMN user_id BIGINT NULL COMMENT '历史兼容字段，封闭清标端不再绑定登录账号';

SET @c_mfg_uscc := (
  SELECT COUNT(*) FROM information_schema.COLUMNS
  WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'manufacturers' AND COLUMN_NAME = 'unified_social_credit_code'
);
SET @ddl_mfg_uscc := IF(
  @c_mfg_uscc = 0,
  'ALTER TABLE manufacturers ADD COLUMN unified_social_credit_code VARCHAR(64) NULL COMMENT ''统一社会信用代码（架空企业识别码）''',
  'SELECT 1'
);
PREPARE s_mfg_uscc FROM @ddl_mfg_uscc; EXECUTE s_mfg_uscc; DEALLOCATE PREPARE s_mfg_uscc;

-- ---------------------------------------------------------------------
-- 4. tender_projects：删除 confidential_until（若存在），
--    确保 model、quantity、packaging_requirements 允许 NULL
-- ---------------------------------------------------------------------
SET @c_tp_conf := (
  SELECT COUNT(*) FROM information_schema.COLUMNS
  WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'tender_projects' AND COLUMN_NAME = 'confidential_until'
);
SET @ddl_tp_conf := IF(
  @c_tp_conf > 0,
  'ALTER TABLE tender_projects DROP COLUMN confidential_until',
  'SELECT 1'
);
PREPARE s_tp_conf FROM @ddl_tp_conf; EXECUTE s_tp_conf; DEALLOCATE PREPARE s_tp_conf;

ALTER TABLE tender_projects
  MODIFY COLUMN model VARCHAR(100) NULL,
  MODIFY COLUMN packaging_requirements TEXT NULL,
  MODIFY COLUMN quantity INT NULL DEFAULT 1;

-- ---------------------------------------------------------------------
-- 5. bids：确保 production_date、deposit_payment_date 允许 NULL，
--    新增 delivery_period VARCHAR(64) NULL、bid_doc_id BIGINT NULL
-- ---------------------------------------------------------------------
ALTER TABLE bids
  MODIFY COLUMN production_date DATE NULL,
  MODIFY COLUMN deposit_payment_date DATE NULL;

SET @c_bid_deliv := (
  SELECT COUNT(*) FROM information_schema.COLUMNS
  WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'bids' AND COLUMN_NAME = 'delivery_period'
);
SET @ddl_bid_deliv := IF(
  @c_bid_deliv = 0,
  'ALTER TABLE bids ADD COLUMN delivery_period VARCHAR(64) NULL COMMENT ''投标承诺交货期/工期''',
  'SELECT 1'
);
PREPARE s_bid_deliv FROM @ddl_bid_deliv; EXECUTE s_bid_deliv; DEALLOCATE PREPARE s_bid_deliv;

SET @c_bid_docid := (
  SELECT COUNT(*) FROM information_schema.COLUMNS
  WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'bids' AND COLUMN_NAME = 'bid_doc_id'
);
SET @ddl_bid_docid := IF(
  @c_bid_docid = 0,
  'ALTER TABLE bids ADD COLUMN bid_doc_id BIGINT NULL COMMENT ''关联 tender_documents.id''',
  'SELECT 1'
);
PREPARE s_bid_docid FROM @ddl_bid_docid; EXECUTE s_bid_docid; DEALLOCATE PREPARE s_bid_docid;

-- ---------------------------------------------------------------------
-- 6. tender_documents：新增 doc_type、bid_id 与 idx_td_tender_doctype，并回填历史数据
-- ---------------------------------------------------------------------
SET @c_td_doctype := (
  SELECT COUNT(*) FROM information_schema.COLUMNS
  WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'tender_documents' AND COLUMN_NAME = 'doc_type'
);
SET @ddl_td_doctype := IF(
  @c_td_doctype = 0,
  'ALTER TABLE tender_documents ADD COLUMN doc_type VARCHAR(16) NOT NULL DEFAULT ''TENDER'' COMMENT ''文档类型：TENDER/BID''',
  'SELECT 1'
);
PREPARE s_td_doctype FROM @ddl_td_doctype; EXECUTE s_td_doctype; DEALLOCATE PREPARE s_td_doctype;

SET @c_td_bidid := (
  SELECT COUNT(*) FROM information_schema.COLUMNS
  WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'tender_documents' AND COLUMN_NAME = 'bid_id'
);
SET @ddl_td_bidid := IF(
  @c_td_bidid = 0,
  'ALTER TABLE tender_documents ADD COLUMN bid_id BIGINT NULL COMMENT ''关联投标记录 bids.id''',
  'SELECT 1'
);
PREPARE s_td_bidid FROM @ddl_td_bidid; EXECUTE s_td_bidid; DEALLOCATE PREPARE s_td_bidid;

SET @i_td_type := (
  SELECT COUNT(*) FROM information_schema.STATISTICS
  WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'tender_documents' AND INDEX_NAME = 'idx_td_tender_doctype'
);
SET @ddl_i_td_type := IF(
  @i_td_type = 0,
  'ALTER TABLE tender_documents ADD KEY idx_td_tender_doctype (tender_id, doc_type)',
  'SELECT 1'
);
PREPARE s_i_td_type FROM @ddl_i_td_type; EXECUTE s_i_td_type; DEALLOCATE PREPARE s_i_td_type;

UPDATE tender_documents
SET doc_type = 'BID'
WHERE doc_type = 'TENDER'
  AND (stored_path LIKE '%/bid_%' OR LOCATE('\\bid_', stored_path) > 0);

-- ---------------------------------------------------------------------
-- 7. bid_compliance_reports：新增 review_count、agent_stats_json；
--    清理重复 bid_id（保留最大 id）并添加唯一索引 uk_bid_compliance_bid
-- ---------------------------------------------------------------------
SET @c_bcr_rc := (
  SELECT COUNT(*) FROM information_schema.COLUMNS
  WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'bid_compliance_reports' AND COLUMN_NAME = 'review_count'
);
SET @ddl_bcr_rc := IF(
  @c_bcr_rc = 0,
  'ALTER TABLE bid_compliance_reports ADD COLUMN review_count INT NOT NULL DEFAULT 0 COMMENT ''需人工复核条款数''',
  'SELECT 1'
);
PREPARE s_bcr_rc FROM @ddl_bcr_rc; EXECUTE s_bcr_rc; DEALLOCATE PREPARE s_bcr_rc;

SET @c_bcr_stats := (
  SELECT COUNT(*) FROM information_schema.COLUMNS
  WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'bid_compliance_reports' AND COLUMN_NAME = 'agent_stats_json'
);
SET @ddl_bcr_stats := IF(
  @c_bcr_stats = 0,
  'ALTER TABLE bid_compliance_reports ADD COLUMN agent_stats_json TEXT NULL COMMENT ''Agent 审查统计 JSON''',
  'SELECT 1'
);
PREPARE s_bcr_stats FROM @ddl_bcr_stats; EXECUTE s_bcr_stats; DEALLOCATE PREPARE s_bcr_stats;

DELETE r1 FROM bid_compliance_reports r1
INNER JOIN bid_compliance_reports r2
  ON r1.bid_id = r2.bid_id AND r1.id < r2.id;

SET @uk_bcr_bid := (
  SELECT COUNT(*) FROM information_schema.STATISTICS
  WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'bid_compliance_reports' AND INDEX_NAME = 'uk_bid_compliance_bid'
);
SET @ddl_uk_bcr_bid := IF(
  @uk_bcr_bid = 0,
  'ALTER TABLE bid_compliance_reports ADD UNIQUE KEY uk_bid_compliance_bid (bid_id)',
  'SELECT 1'
);
PREPARE s_uk_bcr_bid FROM @ddl_uk_bcr_bid; EXECUTE s_uk_bcr_bid; DEALLOCATE PREPARE s_uk_bcr_bid;

-- ---------------------------------------------------------------------
-- 8. tender_evaluation_reports：新增 score_source、base_price
-- ---------------------------------------------------------------------
SET @c_ter_src := (
  SELECT COUNT(*) FROM information_schema.COLUMNS
  WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'tender_evaluation_reports' AND COLUMN_NAME = 'score_source'
);
SET @ddl_ter_src := IF(
  @c_ter_src = 0,
  'ALTER TABLE tender_evaluation_reports ADD COLUMN score_source VARCHAR(32) NOT NULL DEFAULT ''AI_DRAFT'' COMMENT ''评分来源：AI_DRAFT/EXPERT_CONSENSUS''',
  'SELECT 1'
);
PREPARE s_ter_src FROM @ddl_ter_src; EXECUTE s_ter_src; DEALLOCATE PREPARE s_ter_src;

SET @c_ter_bp := (
  SELECT COUNT(*) FROM information_schema.COLUMNS
  WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'tender_evaluation_reports' AND COLUMN_NAME = 'base_price'
);
SET @ddl_ter_bp := IF(
  @c_ter_bp = 0,
  'ALTER TABLE tender_evaluation_reports ADD COLUMN base_price DECIMAL(15,2) NULL COMMENT ''评标基准价（元）''',
  'SELECT 1'
);
PREPARE s_ter_bp FROM @ddl_ter_bp; EXECUTE s_ter_bp; DEALLOCATE PREPARE s_ter_bp;

-- ---------------------------------------------------------------------
-- 9. 标段评标专家抽签指派表 tender_experts
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS tender_experts (
  id             BIGINT      NOT NULL AUTO_INCREMENT,
  tender_id      BIGINT      NOT NULL COMMENT '标段项目 ID',
  expert_user_id BIGINT      NOT NULL COMMENT '评标专家 users.id',
  expert_role    VARCHAR(32) NOT NULL DEFAULT 'tech' COMMENT 'leader/tech/economic',
  specialty      VARCHAR(64) NULL COMMENT '评审专业领域',
  assigned_at    DATETIME    NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uk_tender_expert (tender_id, expert_user_id),
  KEY idx_te_expert_user (expert_user_id)
) ENGINE = InnoDB DEFAULT CHARSET = utf8mb4 COMMENT ='标段评标专家抽签指派表';

-- ---------------------------------------------------------------------
-- 10. 清理遗留留言/回复表
-- ---------------------------------------------------------------------
DROP TABLE IF EXISTS replies, messages;
