-- =====================================================================
-- 11_batch_review_orchestration.sql
-- 批量审查扇出 / 汇合编排表结构（幂等建表，MySQL 8 兼容）：
--   1. batch_review_jobs  : 批量审查主任务（扇出规模、进度计数、汇合串标任务关联）
--   2. batch_review_items : 批量审查子项明细（单投标合规检查状态、重试计数、心跳租约与流消息追踪）
-- =====================================================================

USE bidding_system;

-- 1. batch_review_jobs: 批量审查主任务表
CREATE TABLE IF NOT EXISTS batch_review_jobs (
  job_id            VARCHAR(64) NOT NULL PRIMARY KEY COMMENT '批量审查任务全局唯一 ID',
  tender_id         BIGINT      NOT NULL             COMMENT '所属招标项目 ID',
  owner_user_id     BIGINT      NULL                 COMMENT '发起人用户 ID',
  status            VARCHAR(32) NOT NULL             COMMENT '状态（PENDING/RUNNING/CONVERGING/COMPLETED/PARTIAL_FAILED/FAILED）',
  total_items       INT         NOT NULL DEFAULT 0   COMMENT '子任务总数',
  completed_items   INT         NOT NULL DEFAULT 0   COMMENT '已成功完成子任务数',
  failed_items      INT         NOT NULL DEFAULT 0   COMMENT '失败/死信子任务数',
  collusion_task_id VARCHAR(64) NULL                 COMMENT '汇合后触发的串标查重异步任务 ID',
  collusion_status  VARCHAR(32) NULL                 COMMENT '串标查重触发状态',
  error_message     TEXT        NULL                 COMMENT '错误描述信息',
  created_at        DATETIME    NOT NULL             COMMENT '创建时间',
  updated_at        DATETIME    NOT NULL             COMMENT '更新时间',
  KEY idx_batch_jobs_tender (tender_id, created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='批量审查主任务编排表';

-- 2. batch_review_items: 批量审查子任务明细表
CREATE TABLE IF NOT EXISTS batch_review_items (
  id                BIGINT       NOT NULL AUTO_INCREMENT PRIMARY KEY COMMENT '子任务主键 ID',
  job_id            VARCHAR(64)  NOT NULL             COMMENT '所属主任务 ID',
  tender_id         BIGINT       NOT NULL             COMMENT '所属招标项目 ID',
  bid_id            BIGINT       NOT NULL             COMMENT '对应投标记录 ID',
  bidder_name       VARCHAR(128) NULL                 COMMENT '投标人名称快照',
  status            VARCHAR(32)  NOT NULL             COMMENT '子任务状态（PENDING/RUNNING/COMPLETED/FAILED/DEAD_LETTER）',
  attempt_count     INT          NOT NULL DEFAULT 0   COMMENT '已尝试执行次数',
  max_attempts      INT          NOT NULL DEFAULT 3   COMMENT '最大允许尝试次数',
  stream_message_id VARCHAR(64)  NULL                 COMMENT 'Redis Stream 消息 ID',
  error_message     TEXT         NULL                 COMMENT '最近一次失败错误信息',
  last_heartbeat_at DATETIME     NULL                 COMMENT '最近一次执行心跳时间',
  created_at        DATETIME     NOT NULL             COMMENT '创建时间',
  updated_at        DATETIME     NOT NULL             COMMENT '更新时间',
  UNIQUE KEY uk_batch_job_bid (job_id, bid_id),
  KEY idx_batch_items_status_hb (status, last_heartbeat_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci COMMENT='批量审查子任务明细表';
