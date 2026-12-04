-- =====================================================================
-- 04_rag_v2_extensions.sql
-- 招投标 RAG v2 生产增强扩展（全部幂等，可重复执行）：
--   1. tender_analysis 表：缓存标书结构化体检报告（废标红线/评分表/资质/核心指标）
--   2. rag_qa_log 扩展可观测列：prompt_tokens / completion_tokens / top_rerank_score / status
-- =====================================================================

USE bidding_system;

CREATE TABLE IF NOT EXISTS tender_analysis (
  id             BIGINT   NOT NULL AUTO_INCREMENT,
  tender_id      BIGINT   NOT NULL COMMENT '所属招标项目（唯一）',
  report_json    JSON     NOT NULL COMMENT '结构化体检报告 JSON',
  redline_count  INT      NOT NULL DEFAULT 0 COMMENT '识别出的废标红线条数',
  prompt_tokens  INT      NOT NULL DEFAULT 0 COMMENT '生成消耗输入 Token',
  completion_tokens INT   NOT NULL DEFAULT 0 COMMENT '生成消耗输出 Token',
  created_at     DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at     DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uk_analysis_tender (tender_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='标书结构化智能体检缓存';

-- 幂等给 rag_qa_log 增加 prompt_tokens / completion_tokens / top_rerank_score / status
SET @c1 := (SELECT COUNT(*) FROM information_schema.COLUMNS
            WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'rag_qa_log' AND COLUMN_NAME = 'prompt_tokens');
SET @ddl1 := IF(@c1 = 0,
  'ALTER TABLE rag_qa_log ADD COLUMN prompt_tokens INT NOT NULL DEFAULT 0 COMMENT ''本轮输入 Token''',
  'SELECT 1');
PREPARE s1 FROM @ddl1; EXECUTE s1; DEALLOCATE PREPARE s1;

SET @c2 := (SELECT COUNT(*) FROM information_schema.COLUMNS
            WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'rag_qa_log' AND COLUMN_NAME = 'completion_tokens');
SET @ddl2 := IF(@c2 = 0,
  'ALTER TABLE rag_qa_log ADD COLUMN completion_tokens INT NOT NULL DEFAULT 0 COMMENT ''本轮输出 Token''',
  'SELECT 1');
PREPARE s2 FROM @ddl2; EXECUTE s2; DEALLOCATE PREPARE s2;

SET @c3 := (SELECT COUNT(*) FROM information_schema.COLUMNS
            WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'rag_qa_log' AND COLUMN_NAME = 'top_rerank_score');
SET @ddl3 := IF(@c3 = 0,
  'ALTER TABLE rag_qa_log ADD COLUMN top_rerank_score DECIMAL(5,4) NULL COMMENT ''Top1 精排概率分''',
  'SELECT 1');
PREPARE s3 FROM @ddl3; EXECUTE s3; DEALLOCATE PREPARE s3;

SET @c4 := (SELECT COUNT(*) FROM information_schema.COLUMNS
            WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'rag_qa_log' AND COLUMN_NAME = 'status');
SET @ddl4 := IF(@c4 = 0,
  'ALTER TABLE rag_qa_log ADD COLUMN status VARCHAR(16) NOT NULL DEFAULT ''ok'' COMMENT ''ok/refused/aborted/error''',
  'SELECT 1');
PREPARE s4 FROM @ddl4; EXECUTE s4; DEALLOCATE PREPARE s4;
