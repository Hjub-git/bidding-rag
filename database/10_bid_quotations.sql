-- =====================================================================
-- 10_bid_quotations.sql
-- 分项报价清单持久化扩展（全部幂等，MySQL 8 兼容）：
--   为 bids 表增补可空列：
--     1. quotation_items_json  JSON NULL         存储解析后的分项报价清单明细数组
--     2. quotation_file_name   VARCHAR(255) NULL 存储上传的报价清单 Excel 原文件名
-- =====================================================================

USE bidding_system;

-- 1. quotation_items_json
SET @c_qitems := (
  SELECT COUNT(*) FROM information_schema.COLUMNS
  WHERE TABLE_SCHEMA = DATABASE()
    AND TABLE_NAME = 'bids'
    AND COLUMN_NAME = 'quotation_items_json'
);
SET @ddl_qitems := IF(
  @c_qitems = 0,
  'ALTER TABLE bids ADD COLUMN quotation_items_json JSON NULL COMMENT ''解析后的分项报价清单明细数组''',
  'SELECT 1'
);
PREPARE s_qitems FROM @ddl_qitems;
EXECUTE s_qitems;
DEALLOCATE PREPARE s_qitems;

-- 2. quotation_file_name
SET @c_qfile := (
  SELECT COUNT(*) FROM information_schema.COLUMNS
  WHERE TABLE_SCHEMA = DATABASE()
    AND TABLE_NAME = 'bids'
    AND COLUMN_NAME = 'quotation_file_name'
);
SET @ddl_qfile := IF(
  @c_qfile = 0,
  'ALTER TABLE bids ADD COLUMN quotation_file_name VARCHAR(255) NULL COMMENT ''上传的报价清单 Excel 原文件名''',
  'SELECT 1'
);
PREPARE s_qfile FROM @ddl_qfile;
EXECUTE s_qfile;
DEALLOCATE PREPARE s_qfile;
