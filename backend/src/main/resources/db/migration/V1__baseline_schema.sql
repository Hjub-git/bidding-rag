-- =====================================================================
-- V1__baseline_schema.sql
-- Flyway 基线表结构（严格对齐 database/schema.sql + 02~12 最终结构）
-- 包含全部 17 张有效业务表（已移除 messages/replies 与 confidential_until，无 08_ 重复）
-- =====================================================================

-- 1. 用户表：三类角色统一存储（tender / expert / admin）
CREATE TABLE IF NOT EXISTS users (
  id             BIGINT       NOT NULL AUTO_INCREMENT,
  username       VARCHAR(50)  NOT NULL COMMENT '登录名',
  password       VARCHAR(100) NOT NULL COMMENT 'bcrypt 加密后的密码，绝不存明文',
  email          VARCHAR(100) NOT NULL,
  role           VARCHAR(20)  NOT NULL COMMENT 'tender/expert/admin',
  tender_unit_id BIGINT       NULL     COMMENT '所属招标代理/清标单位 id（支持同机构多员工）',
  created_at     DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at     DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uk_username (username),
  UNIQUE KEY uk_email (email),
  KEY idx_users_tender_unit (tender_unit_id)
) ENGINE = InnoDB DEFAULT CHARSET = utf8mb4 COMMENT ='用户表';

-- 2. 投标企业档案表（封闭清标端企业库，不再绑定登录账号）
CREATE TABLE IF NOT EXISTS manufacturers (
  id                         BIGINT       NOT NULL AUTO_INCREMENT,
  user_id                    BIGINT       NULL     COMMENT '历史兼容字段，封闭清标端不再绑定登录账号',
  company_name               VARCHAR(100) NOT NULL,
  legal_person               VARCHAR(50)  NOT NULL,
  contact_phone              VARCHAR(20)  NOT NULL,
  address                    VARCHAR(255) NOT NULL,
  business_license           VARCHAR(100) NOT NULL,
  unified_social_credit_code VARCHAR(64)  NULL     COMMENT '统一社会信用代码（架空企业识别码）',
  company_profile            TEXT         NULL,
  status                     VARCHAR(20)  NOT NULL DEFAULT 'pending' COMMENT 'active/pending/rejected（管理员审核）',
  created_at                 DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at                 DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id)
) ENGINE = InnoDB DEFAULT CHARSET = utf8mb4 COMMENT ='投标企业档案';

-- 3. 招标单位档案表（支持同机构多员工通过 users.tender_unit_id 共享归属）
CREATE TABLE IF NOT EXISTS tender_units (
  id               BIGINT       NOT NULL AUTO_INCREMENT,
  user_id          BIGINT       NULL     COMMENT '初始关联 users.id（兼容历史单账号）',
  company_name     VARCHAR(100) NOT NULL,
  legal_person     VARCHAR(50)  NOT NULL,
  contact_phone    VARCHAR(20)  NOT NULL,
  address          VARCHAR(255) NOT NULL,
  business_license VARCHAR(100) NOT NULL,
  company_profile  TEXT         NULL,
  status           VARCHAR(20)  NOT NULL DEFAULT 'pending' COMMENT 'active/pending/rejected（管理员审核）',
  created_at       DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at       DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY idx_tender_unit_user (user_id),
  CONSTRAINT fk_tender_unit_user FOREIGN KEY (user_id) REFERENCES users (id)
) ENGINE = InnoDB DEFAULT CHARSET = utf8mb4 COMMENT ='招标单位档案';

-- 4. 招标项目表
CREATE TABLE IF NOT EXISTS tender_projects (
  id                     BIGINT        NOT NULL AUTO_INCREMENT,
  project_number         VARCHAR(50)   NOT NULL COMMENT '项目编号（业务唯一）',
  tender_unit_id         BIGINT        NOT NULL COMMENT '发布方招标单位',
  equipment_name         VARCHAR(100)  NOT NULL,
  model                  VARCHAR(100)  NULL,
  packaging_requirements TEXT          NULL,
  quantity               INT           NULL     DEFAULT 1,
  deadline               DATE          NOT NULL COMMENT '投标/开标截止日期',
  deposit                DECIMAL(15,2) NOT NULL COMMENT '保证金，金额用 DECIMAL',
  description            TEXT          NULL,
  budget_limit           DECIMAL(15,2) NULL     COMMENT '最高投标限价/预算控制价（元）',
  delivery_period        VARCHAR(50)   NULL     COMMENT '交货期要求（如：合同签订后60日历天）',
  warranty_period        VARCHAR(50)   NULL     COMMENT '质保期要求（如：验收合格后24个月）',
  payment_terms          VARCHAR(255)  NULL     COMMENT '付款方式与节点约定',
  tender_method          VARCHAR(30)   NULL     DEFAULT 'public' COMMENT '招标方式：public(公开招标)/invited(邀请招标)等',
  status                 VARCHAR(20)   NOT NULL DEFAULT 'open' COMMENT 'open/closed/cancelled',
  deleted                TINYINT       NOT NULL DEFAULT 0 COMMENT '逻辑删除：0正常 1已删',
  created_at             DATETIME      NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at             DATETIME      NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uk_project_number (project_number, deleted),
  KEY idx_tender_status (status),
  KEY idx_tender_deadline (deadline),
  KEY idx_tender_unit (tender_unit_id),
  CONSTRAINT fk_tender_project_unit FOREIGN KEY (tender_unit_id) REFERENCES tender_units (id)
) ENGINE = InnoDB DEFAULT CHARSET = utf8mb4 COMMENT ='招标项目';

-- 5. 投标表
CREATE TABLE IF NOT EXISTS bids (
  id                   BIGINT        NOT NULL AUTO_INCREMENT,
  tender_project_id    BIGINT        NOT NULL,
  manufacturer_id      BIGINT        NOT NULL,
  bid_date             DATE          NOT NULL,
  production_date      DATE          NULL,
  warranty_period      VARCHAR(50)   NOT NULL,
  delivery_period      VARCHAR(64)   NULL     COMMENT '投标承诺交货期/工期',
  total_amount         DECIMAL(15,2) NOT NULL,
  deposit_payment_date DATE          NULL,
  bid_document         VARCHAR(255)  NULL,
  bid_doc_id           BIGINT        NULL     COMMENT '关联 tender_documents.id',
  quotation_items_json JSON          NULL     COMMENT '解析后的分项报价清单明细数组',
  quotation_file_name  VARCHAR(255)  NULL     COMMENT '上传的报价清单 Excel 原文件名',
  status               VARCHAR(20)   NOT NULL DEFAULT 'submitted' COMMENT 'submitted/accepted/rejected',
  deleted              TINYINT       NOT NULL DEFAULT 0 COMMENT '逻辑删除',
  created_at           DATETIME      NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at           DATETIME      NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uk_bid_manufacturer_project (manufacturer_id, tender_project_id, deleted),
  KEY idx_bid_project (tender_project_id),
  CONSTRAINT fk_bid_project FOREIGN KEY (tender_project_id) REFERENCES tender_projects (id),
  CONSTRAINT fk_bid_manufacturer FOREIGN KEY (manufacturer_id) REFERENCES manufacturers (id)
) ENGINE = InnoDB DEFAULT CHARSET = utf8mb4 COMMENT ='投标';

-- 6. RAG 问答审计表
CREATE TABLE IF NOT EXISTS rag_qa_log (
  id                BIGINT       NOT NULL AUTO_INCREMENT,
  trace_id          CHAR(32)     NOT NULL COMMENT 'Java 生成，贯穿 HTTP 头 / Java 日志 / Python 日志 / 本表',
  tender_id         BIGINT       NOT NULL COMMENT '提问所属项目（隔离键）',
  user_id           BIGINT       NOT NULL COMMENT '提问人',
  query_text        TEXT         NOT NULL COMMENT '用户原问题',
  hit_count         INT          NOT NULL DEFAULT 0 COMMENT '本项目命中 chunk 数；0 表示拒答',
  sources           JSON         NULL     COMMENT '命中的 source/page 列表，供事后复核',
  answer_len        INT          NOT NULL DEFAULT 0 COMMENT '答案字符数',
  latency_ms        INT          NOT NULL DEFAULT 0 COMMENT '首帧到 done 的耗时',
  refused           TINYINT      NOT NULL DEFAULT 0 COMMENT '1=拒答（本项目未收录），0=正常作答',
  aborted           TINYINT      NOT NULL DEFAULT 0 COMMENT '1=客户端断连，与 refused 正交',
  prompt_tokens     INT          NOT NULL DEFAULT 0 COMMENT '本轮输入 Token',
  completion_tokens INT          NOT NULL DEFAULT 0 COMMENT '本轮输出 Token',
  top_rerank_score  DECIMAL(5,4) NULL     COMMENT 'Top1 精排概率分',
  status            VARCHAR(16)  NOT NULL DEFAULT 'ok' COMMENT 'ok/refused/aborted/error',
  created_at        DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY idx_trace (trace_id),
  KEY idx_tender_created (tender_id, created_at),
  KEY idx_refused (refused)
) ENGINE = InnoDB DEFAULT CHARSET = utf8mb4 COMMENT ='RAG 问答审计';

-- 7. 上传文档元数据表
CREATE TABLE IF NOT EXISTS tender_documents (
  id          BIGINT       NOT NULL AUTO_INCREMENT,
  tender_id   BIGINT       NOT NULL COMMENT '所属招标项目',
  doc_id      BIGINT       NOT NULL COMMENT '文档 id（Python 侧 chunk 的 doc_id）',
  doc_type    VARCHAR(16)  NOT NULL DEFAULT 'TENDER' COMMENT '文档类型：TENDER/BID',
  bid_id      BIGINT       NULL     COMMENT '关联投标记录 bids.id',
  file_name   VARCHAR(255) NOT NULL COMMENT '原始文件名',
  stored_path VARCHAR(500) NOT NULL COMMENT '落盘绝对路径',
  page_count  INT          NULL     COMMENT 'PDF 页数；docx 无页码时为 NULL',
  chunk_count INT          NOT NULL DEFAULT 0 COMMENT '入库后的 chunk 数',
  status      VARCHAR(16)  NOT NULL DEFAULT 'pending' COMMENT 'pending/queued/ingesting/ready/failed/quarantined',
  created_at  DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at  DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uk_tender_doc (tender_id, doc_id),
  KEY idx_status (status),
  KEY idx_td_tender_doctype (tender_id, doc_type)
) ENGINE = InnoDB DEFAULT CHARSET = utf8mb4 COMMENT ='招标文件上传记录';

-- 8. 标书结构化体检缓存表
CREATE TABLE IF NOT EXISTS tender_analysis (
  id                BIGINT   NOT NULL AUTO_INCREMENT,
  tender_id         BIGINT   NOT NULL COMMENT '所属招标项目（唯一）',
  report_json       JSON     NOT NULL COMMENT '结构化体检报告 JSON',
  redline_count     INT      NOT NULL DEFAULT 0 COMMENT '识别出的废标红线条数',
  prompt_tokens     INT      NOT NULL DEFAULT 0 COMMENT '生成消耗输入 Token',
  completion_tokens INT      NOT NULL DEFAULT 0 COMMENT '生成消耗输出 Token',
  created_at        DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at        DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uk_analysis_tender (tender_id)
) ENGINE = InnoDB DEFAULT CHARSET = utf8mb4 COMMENT ='标书结构化智能体检缓存';

-- 9. 招标文件智能生成草稿表
CREATE TABLE IF NOT EXISTS tender_doc_drafts (
  id                BIGINT       NOT NULL AUTO_INCREMENT,
  tender_id         BIGINT       NOT NULL COMMENT '所属招标项目 ID',
  template_id       VARCHAR(64)  NOT NULL COMMENT '选用的招标模板 ID',
  version           INT          NOT NULL DEFAULT 1 COMMENT '草稿版本号（同项目递增）',
  sections_json     JSON         NOT NULL COMMENT '结构化章节内容 JSON',
  audit_json        JSON         NULL     COMMENT '合规自查报告 JSON',
  audit_passed      TINYINT(1)   NOT NULL DEFAULT 0 COMMENT '是否通过合规自查（1=通过，0=未通过/待检）',
  status            VARCHAR(32)  NOT NULL DEFAULT 'draft' COMMENT 'draft / audited / confirmed',
  prompt_tokens     INT          NOT NULL DEFAULT 0 COMMENT '累计消耗输入 Token',
  completion_tokens INT          NOT NULL DEFAULT 0 COMMENT '累计消耗输出 Token',
  created_by        BIGINT       NULL     COMMENT '创建人用户 ID',
  created_at        DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at        DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY idx_draft_tender (tender_id),
  KEY idx_draft_status (status)
) ENGINE = InnoDB DEFAULT CHARSET = utf8mb4 COMMENT ='招标文件智能生成草稿表';

-- 10. 投标文件合规比对与偏离表报告
CREATE TABLE IF NOT EXISTS bid_compliance_reports (
  id                        BIGINT       NOT NULL AUTO_INCREMENT,
  tender_id                 BIGINT       NOT NULL COMMENT '所属招标项目 ID',
  bid_id                    BIGINT       NOT NULL COMMENT '所属投标记录 ID',
  overall_status            VARCHAR(32)  NOT NULL COMMENT 'PASS, FAIL, RISK, NEEDS_REVIEW',
  summary                   TEXT         NULL     COMMENT '合规比对总结评价',
  disqualification_items    JSON         NULL     COMMENT '废标项检查明细',
  technical_deviation_table JSON         NULL     COMMENT '技术偏离表明细',
  business_deviation_table  JSON         NULL     COMMENT '商务偏离表明细',
  pass_count                INT          NOT NULL DEFAULT 0 COMMENT '合规通过项计数',
  fail_count                INT          NOT NULL DEFAULT 0 COMMENT '不合规/负偏离项计数',
  risk_count                INT          NOT NULL DEFAULT 0 COMMENT '风险/待核查项计数',
  review_count              INT          NOT NULL DEFAULT 0 COMMENT '需人工复核条款数',
  agent_stats_json          TEXT         NULL     COMMENT 'Agent 审查统计 JSON',
  created_at                DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at                DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uk_bid_compliance_bid (bid_id),
  KEY idx_tender_bid (tender_id, bid_id),
  KEY idx_bid_id (bid_id)
) ENGINE = InnoDB DEFAULT CHARSET = utf8mb4 COMMENT ='投标文件合规比对与偏离表报告';

-- 11. 评标委员会综合评审报告
CREATE TABLE IF NOT EXISTS tender_evaluation_reports (
  id                       BIGINT        NOT NULL AUTO_INCREMENT,
  tender_id                BIGINT        NOT NULL COMMENT '所属招标项目 ID',
  report_title             VARCHAR(255)  NOT NULL COMMENT '评审报告标题',
  scoring_summary          JSON          NULL     COMMENT '各投标方得分明细与排名',
  ranking_list             JSON          NULL     COMMENT '推荐中标候选人名单',
  disqualification_summary JSON          NULL     COMMENT '废标单位及原因汇总',
  score_source             VARCHAR(32)   NOT NULL DEFAULT 'AI_DRAFT' COMMENT '评分来源：AI_DRAFT/EXPERT_CONSENSUS',
  base_price               DECIMAL(15,2) NULL     COMMENT '评标基准价（元）',
  created_at               DATETIME      NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at               DATETIME      NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY idx_tender_id (tender_id)
) ENGINE = InnoDB DEFAULT CHARSET = utf8mb4 COMMENT ='评标委员会综合评审报告';

-- 12. 异步长任务进度跟踪表（含心跳租约与生成列活跃态幂等互斥键）
CREATE TABLE IF NOT EXISTS async_tasks (
  task_id               VARCHAR(64)  NOT NULL COMMENT '长任务全局唯一标识符',
  task_type             VARCHAR(32)  NOT NULL COMMENT '任务类型',
  owner_user_id         BIGINT       NULL     COMMENT '任务发起人用户 ID',
  tender_id             BIGINT       NULL     COMMENT '任务所属招标项目 ID',
  task_scope            VARCHAR(32)  NULL     COMMENT '任务权限域（TENDER_ONLY / OWNER_ONLY / ADMIN_ONLY）',
  status                VARCHAR(32)  NOT NULL COMMENT '任务状态（PENDING, RUNNING, COMPLETED, FAILED）',
  progress              INT          NOT NULL DEFAULT 0 COMMENT '执行进度百分比（0-100）',
  message               VARCHAR(255) NULL     COMMENT '当前进度阶段提示信息',
  result_json           JSON         NULL     COMMENT '任务成功执行结果数据',
  error_message         TEXT         NULL     COMMENT '执行失败堆栈或错误描述',
  lease_until           DATETIME     NULL     COMMENT '心跳租约过期时间',
  attempt_count         INT          NOT NULL DEFAULT 1 COMMENT '执行尝试次数',
  idempotency_key       VARCHAR(128) NULL     COMMENT '业务幂等键（同标段同快照去重）',
  active_idempotency_key VARCHAR(128)
    GENERATED ALWAYS AS (IF(status IN ('PENDING', 'RUNNING'), idempotency_key, NULL)) STORED
    COMMENT '活跃态幂等互斥键（PENDING/RUNNING 时等于 idempotency_key，终态为 NULL）',
  created_at            DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at            DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (task_id),
  KEY idx_status (status),
  KEY idx_task_type (task_type),
  KEY idx_async_tasks_owner_tender (owner_user_id, tender_id),
  UNIQUE KEY uk_async_tasks_active_idem (active_idempotency_key),
  KEY idx_async_tasks_status_lease (status, lease_until)
) ENGINE = InnoDB DEFAULT CHARSET = utf8mb4 COMMENT ='异步长任务进度跟踪表';

-- 13. 标段围标串标与雷同性排查报告
CREATE TABLE IF NOT EXISTS tender_collusion_reports (
  id                     BIGINT      NOT NULL AUTO_INCREMENT,
  tender_id              BIGINT      NOT NULL COMMENT '所属招标项目 ID',
  overall_risk_level     VARCHAR(32) NOT NULL COMMENT '总体风险等级（HIGH, MEDIUM, LOW, NORMAL）',
  metadata_alerts        JSON        NULL     COMMENT '元数据同源预警明细',
  text_similarity_alerts JSON        NULL     COMMENT '正文雷同切片明细',
  quotation_alerts       JSON        NULL     COMMENT '报价规律性分析明细',
  summary                TEXT        NULL     COMMENT '排查结论与审计建议',
  created_at             DATETIME    NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at             DATETIME    NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY idx_tender_id (tender_id)
) ENGINE = InnoDB DEFAULT CHARSET = utf8mb4 COMMENT ='标段围标串标与雷同性排查报告';

-- 14. 评标专家独立打分明细与签名表
CREATE TABLE IF NOT EXISTS expert_evaluations (
  id                  BIGINT       NOT NULL AUTO_INCREMENT,
  tender_id           BIGINT       NOT NULL COMMENT '所属招标项目 ID',
  expert_id           BIGINT       NOT NULL COMMENT '专家用户 ID',
  expert_name         VARCHAR(64)  NOT NULL COMMENT '专家姓名',
  bid_id              BIGINT       NOT NULL COMMENT '投标记录 ID',
  technical_score     DECIMAL(5,2) NOT NULL COMMENT '技术评分',
  business_score      DECIMAL(5,2) NOT NULL COMMENT '商务评分',
  total_score         DECIMAL(5,2) NOT NULL COMMENT '综合总分',
  score_modifications JSON         NULL     COMMENT '专家修改AI建议分的明细',
  status              VARCHAR(32)  NOT NULL DEFAULT 'DRAFT' COMMENT '打分状态：DRAFT/SUBMITTED',
  signature           VARCHAR(255) NULL     COMMENT '签字状态或签名标识',
  created_at          DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at          DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uk_tender_expert_bid (tender_id, expert_id, bid_id),
  KEY idx_tender_expert (tender_id, expert_id),
  KEY idx_tender_bid (tender_id, bid_id)
) ENGINE = InnoDB DEFAULT CHARSET = utf8mb4 COMMENT ='评标专家独立打分明细与签名表';

-- 15. 批量审查主任务编排表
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
) ENGINE = InnoDB DEFAULT CHARSET = utf8mb4 COLLATE = utf8mb4_unicode_ci COMMENT ='批量审查主任务编排表';

-- 16. 批量审查子任务明细表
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
) ENGINE = InnoDB DEFAULT CHARSET = utf8mb4 COLLATE = utf8mb4_unicode_ci COMMENT ='批量审查子任务明细表';

-- 17. 标段评标专家抽签指派表
CREATE TABLE IF NOT EXISTS tender_experts (
  id             BIGINT      NOT NULL AUTO_INCREMENT,
  tender_id      BIGINT      NOT NULL COMMENT '标段项目 ID',
  expert_user_id BIGINT      NOT NULL COMMENT '评标专家 users.id',
  expert_role    VARCHAR(32) NOT NULL DEFAULT 'tech' COMMENT 'leader/tech/economic',
  specialty      VARCHAR(64) NULL     COMMENT '评审专业领域',
  assigned_at    DATETIME    NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uk_tender_expert (tender_id, expert_user_id),
  KEY idx_te_expert_user (expert_user_id)
) ENGINE = InnoDB DEFAULT CHARSET = utf8mb4 COMMENT ='标段评标专家抽签指派表';
