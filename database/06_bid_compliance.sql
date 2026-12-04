-- =====================================================================
-- 06_bid_compliance.sql
-- Phase 3（场景 1：跨文档合规比对与偏离表生成）数据库扩展（全部幂等，MySQL 8 兼容）：
--   创建 bid_compliance_reports 表：存储针对投标文件的双向合规审查报告与结构化偏离表
-- =====================================================================

USE bidding_system;

CREATE TABLE IF NOT EXISTS bid_compliance_reports (
  id                        BIGINT       NOT NULL AUTO_INCREMENT,
  tender_id                 BIGINT       NOT NULL COMMENT '所属招标项目 ID',
  bid_id                    BIGINT       NOT NULL COMMENT '所属投标记录 ID',
  overall_status            VARCHAR(32)  NOT NULL COMMENT 'PASS, FAIL, RISK',
  summary                   TEXT         NULL COMMENT '合规比对总结评价',
  disqualification_items    JSON         NULL COMMENT '废标项检查明细',
  technical_deviation_table JSON         NULL COMMENT '技术偏离表明细',
  business_deviation_table  JSON         NULL COMMENT '商务偏离表明细',
  pass_count                INT          NOT NULL DEFAULT 0 COMMENT '合规通过项计数',
  fail_count                INT          NOT NULL DEFAULT 0 COMMENT '不合规/负偏离项计数',
  risk_count                INT          NOT NULL DEFAULT 0 COMMENT '风险/待核查项计数',
  created_at                DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at                DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY idx_tender_bid (tender_id, bid_id),
  KEY idx_bid_id (bid_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='投标文件合规比对与偏离表报告';
