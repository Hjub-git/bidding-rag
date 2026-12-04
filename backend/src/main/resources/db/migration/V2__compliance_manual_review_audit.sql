-- =====================================================================
-- V2__compliance_manual_review_audit.sql
-- 1. 为 bid_compliance_reports 新增乐观锁版本号 version（幂等兼容老库）
-- 2. 新建 bid_compliance_review_audits 人工复核裁决审计日志表
-- =====================================================================

SET @c_bcr_version := (
  SELECT COUNT(*) FROM information_schema.COLUMNS
  WHERE TABLE_SCHEMA = DATABASE()
    AND TABLE_NAME = 'bid_compliance_reports'
    AND COLUMN_NAME = 'version'
);
SET @ddl_bcr_version := IF(
  @c_bcr_version = 0,
  'ALTER TABLE bid_compliance_reports ADD COLUMN version INT NOT NULL DEFAULT 0 COMMENT ''乐观锁版本号''',
  'SELECT 1'
);
PREPARE s_bcr_version FROM @ddl_bcr_version;
EXECUTE s_bcr_version;
DEALLOCATE PREPARE s_bcr_version;

CREATE TABLE IF NOT EXISTS bid_compliance_review_audits (
  id                BIGINT       NOT NULL AUTO_INCREMENT,
  report_id         BIGINT       NOT NULL,
  bid_id            BIGINT       NOT NULL,
  tender_id         BIGINT       NOT NULL,
  table_type        VARCHAR(24)  NOT NULL,
  clause_index      INT          NOT NULL,
  clause_name       VARCHAR(255) NOT NULL,
  previous_status   VARCHAR(32)  NOT NULL,
  new_status        VARCHAR(32)  NOT NULL,
  decision_reason   VARCHAR(500) NOT NULL,
  reviewer_user_id  BIGINT       NOT NULL,
  reviewer_username VARCHAR(64)  NOT NULL,
  decided_at        DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY idx_bcra_bid (bid_id, decided_at),
  KEY idx_bcra_report (report_id)
) ENGINE = InnoDB DEFAULT CHARSET = utf8mb4 COMMENT ='合规复核人工裁决审计日志';
