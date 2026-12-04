-- =====================================================================
-- 09_expert_evaluations.sql
-- 多专家独立评标室体系与打分汇总数据库定义（MySQL 8.4 兼容）
-- =====================================================================

USE bidding_system;

CREATE TABLE IF NOT EXISTS expert_evaluations (
  id                  BIGINT        NOT NULL AUTO_INCREMENT,
  tender_id           BIGINT        NOT NULL COMMENT '所属招标项目 ID',
  expert_id           BIGINT        NOT NULL COMMENT '专家用户 ID (users.id)',
  expert_name         VARCHAR(64)   NOT NULL COMMENT '专家姓名',
  bid_id              BIGINT        NOT NULL COMMENT '投标记录 ID (bids.id)',
  technical_score     DECIMAL(5,2)  NOT NULL COMMENT '技术评分',
  business_score      DECIMAL(5,2)  NOT NULL COMMENT '商务评分',
  total_score         DECIMAL(5,2)  NOT NULL COMMENT '综合总分',
  score_modifications JSON          NULL     COMMENT '专家修改AI建议分的明细 [{criterion, ai_score, expert_score, reason}]',
  status              VARCHAR(32)   NOT NULL DEFAULT 'DRAFT' COMMENT '打分状态：DRAFT-草稿, SUBMITTED-已提交',
  signature           VARCHAR(255)  NULL     COMMENT '签字状态或签名标识',
  created_at          DATETIME      NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at          DATETIME      NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uk_tender_expert_bid (tender_id, expert_id, bid_id),
  KEY idx_tender_expert (tender_id, expert_id),
  KEY idx_tender_bid (tender_id, bid_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='评标专家独立打分明细与签名表';
