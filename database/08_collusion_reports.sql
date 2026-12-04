-- =====================================================================
-- 08_collusion_reports.sql
-- 围标串标与雷同性智能排查数据库定义（MySQL 8 兼容）
-- =====================================================================

USE bidding_system;

CREATE TABLE IF NOT EXISTS tender_collusion_reports (
  id                      BIGINT       NOT NULL AUTO_INCREMENT,
  tender_id               BIGINT       NOT NULL COMMENT '所属招标项目 ID',
  overall_risk_level      VARCHAR(32)  NOT NULL COMMENT '总体风险等级（HIGH, MEDIUM, LOW, NORMAL）',
  metadata_alerts         JSON         NULL     COMMENT '元数据同源预警明细 [{bidders: [...], field: "Author", value: "张三", risk: "HIGH"}]',
  text_similarity_alerts  JSON         NULL     COMMENT '正文雷同切片明细 [{bidder_a, bidder_b, similarity_rate, matched_snippets: [{content_a, content_b, page_a, page_b}]}]',
  quotation_alerts        JSON         NULL     COMMENT '报价规律性分析明细 [{bidders: [...], pattern: "分项单价规律性上浮5%", risk: "MEDIUM"}]',
  summary                 TEXT         NULL     COMMENT '排查结论与审计建议',
  created_at              DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at              DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY idx_tender_id (tender_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='标段围标串标与雷同性排查报告';
