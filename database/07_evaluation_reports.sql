-- =====================================================================
-- 07_evaluation_reports.sql
-- Phase 4: 专家评标打分、综合评审报告生成与异步长任务进度管理数据库定义（MySQL 8 兼容）
-- =====================================================================

USE bidding_system;

-- 1. tender_evaluation_reports: 评标委员会综合评审报告
CREATE TABLE IF NOT EXISTS tender_evaluation_reports (
  id                      BIGINT       NOT NULL AUTO_INCREMENT,
  tender_id               BIGINT       NOT NULL COMMENT '所属招标项目 ID',
  report_title            VARCHAR(255) NOT NULL COMMENT '评审报告标题',
  scoring_summary         JSON         NULL     COMMENT '各投标方得分明细与排名 [{bid_id, bidder_name, technical_score, business_score, total_score, rank}]',
  ranking_list            JSON         NULL     COMMENT '推荐中标候选人名单 [{rank, bidder_name, bid_price, total_score}]',
  disqualification_summary JSON        NULL     COMMENT '废标单位及原因汇总 [{bidder_name, reason, clause}]',
  created_at              DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at              DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY idx_tender_id (tender_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='评标委员会综合评审报告';

-- 2. async_tasks: 统一异步长任务进度管理表
CREATE TABLE IF NOT EXISTS async_tasks (
  task_id                 VARCHAR(64)  NOT NULL COMMENT '长任务全局唯一标识符（UUID/Snowflake）',
  task_type               VARCHAR(32)  NOT NULL COMMENT '任务类型（TENDER_DOCGEN, COMPLIANCE_CHECK, EVALUATION_REPORT 等）',
  status                  VARCHAR(32)  NOT NULL COMMENT '任务状态（PENDING, RUNNING, COMPLETED, FAILED）',
  progress                INT          NOT NULL DEFAULT 0 COMMENT '执行进度百分比（0-100）',
  message                 VARCHAR(255) NULL     COMMENT '当前进度阶段提示信息',
  result_json             JSON         NULL     COMMENT '任务成功执行结果数据',
  error_message           TEXT         NULL     COMMENT '执行失败堆栈或错误描述',
  created_at              DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at              DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (task_id),
  KEY idx_status (status),
  KEY idx_task_type (task_type)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='异步长任务进度跟踪表';
