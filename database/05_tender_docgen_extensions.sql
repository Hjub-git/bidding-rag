-- =====================================================================
-- 05_tender_docgen_extensions.sql
-- Phase 2（场景 6：招标文件智能生成）数据库扩展（全部幂等，MySQL 8 兼容）：
--   1. tender_projects 幂等扩展 5 列：
--      budget_limit / delivery_period / warranty_period / payment_terms / tender_method
--      （严格使用 information_schema.COLUMNS + PREPARE/EXECUTE，禁止 MariaDB 专用语法）
--   2. 新增 tender_doc_drafts 表：存储招标文件智能生成草稿、版本与合规自查报告
-- =====================================================================

USE bidding_system;

-- 1. budget_limit
SET @c_budget := (
  SELECT COUNT(*) FROM information_schema.COLUMNS
  WHERE TABLE_SCHEMA = DATABASE()
    AND TABLE_NAME = 'tender_projects'
    AND COLUMN_NAME = 'budget_limit'
);
SET @ddl_budget := IF(
  @c_budget = 0,
  'ALTER TABLE tender_projects ADD COLUMN budget_limit DECIMAL(15,2) NULL COMMENT ''最高投标限价/预算控制价（元）''',
  'SELECT 1'
);
PREPARE s_budget FROM @ddl_budget;
EXECUTE s_budget;
DEALLOCATE PREPARE s_budget;

-- 2. delivery_period
SET @c_delivery := (
  SELECT COUNT(*) FROM information_schema.COLUMNS
  WHERE TABLE_SCHEMA = DATABASE()
    AND TABLE_NAME = 'tender_projects'
    AND COLUMN_NAME = 'delivery_period'
);
SET @ddl_delivery := IF(
  @c_delivery = 0,
  'ALTER TABLE tender_projects ADD COLUMN delivery_period VARCHAR(50) NULL COMMENT ''交货期要求（如：合同签订后60日历天）''',
  'SELECT 1'
);
PREPARE s_delivery FROM @ddl_delivery;
EXECUTE s_delivery;
DEALLOCATE PREPARE s_delivery;

-- 3. warranty_period
SET @c_warranty := (
  SELECT COUNT(*) FROM information_schema.COLUMNS
  WHERE TABLE_SCHEMA = DATABASE()
    AND TABLE_NAME = 'tender_projects'
    AND COLUMN_NAME = 'warranty_period'
);
SET @ddl_warranty := IF(
  @c_warranty = 0,
  'ALTER TABLE tender_projects ADD COLUMN warranty_period VARCHAR(50) NULL COMMENT ''质保期要求（如：验收合格后24个月）''',
  'SELECT 1'
);
PREPARE s_warranty FROM @ddl_warranty;
EXECUTE s_warranty;
DEALLOCATE PREPARE s_warranty;

-- 4. payment_terms
SET @c_payment := (
  SELECT COUNT(*) FROM information_schema.COLUMNS
  WHERE TABLE_SCHEMA = DATABASE()
    AND TABLE_NAME = 'tender_projects'
    AND COLUMN_NAME = 'payment_terms'
);
SET @ddl_payment := IF(
  @c_payment = 0,
  'ALTER TABLE tender_projects ADD COLUMN payment_terms VARCHAR(255) NULL COMMENT ''付款方式与节点约定''',
  'SELECT 1'
);
PREPARE s_payment FROM @ddl_payment;
EXECUTE s_payment;
DEALLOCATE PREPARE s_payment;

-- 5. tender_method
SET @c_method := (
  SELECT COUNT(*) FROM information_schema.COLUMNS
  WHERE TABLE_SCHEMA = DATABASE()
    AND TABLE_NAME = 'tender_projects'
    AND COLUMN_NAME = 'tender_method'
);
SET @ddl_method := IF(
  @c_method = 0,
  'ALTER TABLE tender_projects ADD COLUMN tender_method VARCHAR(30) NULL DEFAULT ''public'' COMMENT ''招标方式：public(公开招标)/invited(邀请招标)等''',
  'SELECT 1'
);
PREPARE s_method FROM @ddl_method;
EXECUTE s_method;
DEALLOCATE PREPARE s_method;

-- 6. 招标文件智能生成草稿与版本管理表
CREATE TABLE IF NOT EXISTS tender_doc_drafts (
  id                BIGINT       NOT NULL AUTO_INCREMENT,
  tender_id         BIGINT       NOT NULL COMMENT '所属招标项目 ID',
  template_id       VARCHAR(64)  NOT NULL COMMENT '选用的招标模板 ID',
  version           INT          NOT NULL DEFAULT 1 COMMENT '草稿版本号（同项目递增）',
  sections_json     JSON         NOT NULL COMMENT '结构化章节内容 JSON',
  audit_json        JSON         NULL COMMENT '合规自查报告 JSON',
  audit_passed      TINYINT(1)   NOT NULL DEFAULT 0 COMMENT '是否通过合规自查（1=通过，0=未通过/待检）',
  status            VARCHAR(32)  NOT NULL DEFAULT 'draft' COMMENT 'draft / audited / confirmed',
  prompt_tokens     INT          NOT NULL DEFAULT 0 COMMENT '累计消耗输入 Token',
  completion_tokens INT          NOT NULL DEFAULT 0 COMMENT '累计消耗输出 Token',
  created_by        BIGINT       NULL COMMENT '创建人用户 ID',
  created_at        DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at        DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY idx_draft_tender (tender_id),
  KEY idx_draft_status (status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='招标文件智能生成草稿表';
