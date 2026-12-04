-- =====================================================================
-- 演示数据初始化脚本（100% 架空地名与企业名 + 完整清标与评标历史轨迹）
-- 执行顺序：在 schema.sql 与 02~12 全部迁移脚本之后执行（docker-compose 为 13_seed.sql）
-- 登录账号（封闭评审端）：
--   系统管理员    admin       / admin123
--   清标审查员    tender01    / 123456  （tender02 同密码，分别隶属 1 / 2 号清标代理中心）
--   评标专家      expert01~05 / 123456  （独立 expert 角色，支持标段抽签指派与独立打分）
-- 说明：密码均为 bcrypt 加密存储，绝无明文。所有地区与单位均为虚构架空名称。
-- =====================================================================

USE bidding_system;

-- 兜底保障：若独立运行 seed.sql，幂等补齐 bids 报价清单扩展列
SET @c_seed_qitems := (
  SELECT COUNT(*) FROM information_schema.COLUMNS
  WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'bids' AND COLUMN_NAME = 'quotation_items_json'
);
SET @ddl_seed_qitems := IF(
  @c_seed_qitems = 0,
  'ALTER TABLE bids ADD COLUMN quotation_items_json JSON NULL COMMENT ''解析后的分项报价清单明细数组''',
  'SELECT 1'
);
PREPARE s_seed_qitems FROM @ddl_seed_qitems; EXECUTE s_seed_qitems; DEALLOCATE PREPARE s_seed_qitems;

SET @c_seed_qfile := (
  SELECT COUNT(*) FROM information_schema.COLUMNS
  WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'bids' AND COLUMN_NAME = 'quotation_file_name'
);
SET @ddl_seed_qfile := IF(
  @c_seed_qfile = 0,
  'ALTER TABLE bids ADD COLUMN quotation_file_name VARCHAR(255) NULL COMMENT ''上传的报价清单 Excel 原文件名''',
  'SELECT 1'
);
PREPARE s_seed_qfile FROM @ddl_seed_qfile; EXECUTE s_seed_qfile; DEALLOCATE PREPARE s_seed_qfile;

-- ---------------------------------------------------------------------
-- 1. 用户账号（admin + 2 名清标审查员 + 5 位独立评标专家，保留既有主键 ID）
-- ---------------------------------------------------------------------
INSERT INTO users (id, username, password, email, role, tender_unit_id) VALUES
  (1,  'admin',    '$2b$10$r3JK1cUXhT5H/wsKr0NVEeCUxYgUPFJJ6r0eTwOb9J9E/VGOTkpV2', 'admin@qinglan-bidding.example',    'admin',  NULL),
  (5,  'tender01', '$2b$10$30c/I3nqcFhmyQdU7NWAAOBpeWbOzscO4XSzKlL7FO3QCtMjXpo8C', 'tender01@qinglan-bidding.example', 'tender', 1),
  (6,  'tender02', '$2b$10$30c/I3nqcFhmyQdU7NWAAOBpeWbOzscO4XSzKlL7FO3QCtMjXpo8C', 'tender02@qinglan-bidding.example', 'tender', 2),
  (9,  'expert01', '$2b$10$30c/I3nqcFhmyQdU7NWAAOBpeWbOzscO4XSzKlL7FO3QCtMjXpo8C', 'expert01@qinglan-bidding.example', 'expert', NULL),
  (10, 'expert02', '$2b$10$30c/I3nqcFhmyQdU7NWAAOBpeWbOzscO4XSzKlL7FO3QCtMjXpo8C', 'expert02@qinglan-bidding.example', 'expert', NULL),
  (11, 'expert03', '$2b$10$30c/I3nqcFhmyQdU7NWAAOBpeWbOzscO4XSzKlL7FO3QCtMjXpo8C', 'expert03@qinglan-bidding.example', 'expert', NULL),
  (12, 'expert04', '$2b$10$30c/I3nqcFhmyQdU7NWAAOBpeWbOzscO4XSzKlL7FO3QCtMjXpo8C', 'expert04@qinglan-bidding.example', 'expert', NULL),
  (13, 'expert05', '$2b$10$30c/I3nqcFhmyQdU7NWAAOBpeWbOzscO4XSzKlL7FO3QCtMjXpo8C', 'expert05@qinglan-bidding.example', 'expert', NULL);

-- ---------------------------------------------------------------------
-- 2. 架空投标企业档案（封闭清标端企业库，不绑定登录账号）
-- ---------------------------------------------------------------------
INSERT INTO manufacturers
  (id, user_id, company_name, legal_person, contact_phone, address, business_license, unified_social_credit_code, company_profile, status) VALUES
  (1, NULL, '青禾云联信息技术有限公司', '苏子涵', '13800002001', '青岚市明湖高新区科创一路18号', 'QY-9100-001', 'USCC-QL-2026-001', '专注算力云平台、国产化信创集成与三级等保交付', 'active'),
  (2, NULL, '岚川数智科技股份有限公司', '陆启明', '13800002002', '苍梧市栖霞科技园B座6层',       'QY-9100-002', 'USCC-QL-2026-002', '政务软件研发、医院信息总线与数据中心集成服务商', 'active'),
  (3, NULL, '澄海矩元系统工程有限公司', '顾言蹊', '13800002003', '青岚市澄海港区智造大道45号',   'QY-9100-003', 'USCC-QL-2026-003', '政企算力底座、双活容灾及弱电智能化总包企业', 'active'),
  (4, NULL, '苍梧玄衡新能源装备有限公司', '沈知行', '13800002004', '苍梧市锦江数字谷7号楼',       'QY-9100-004', 'USCC-QL-2026-004', '微电网储能变流器、EMS能量管理系统及配电成套商', 'active'),
  (5, NULL, '星枢智算网络科技有限公司', '许清晏', '13800002005', '星澜新区凌霄路210号',         'QY-9100-005', 'USCC-QL-2026-005', '高性能GPU算力集群、全闪存储与智慧医疗网络集成商', 'active');

-- ---------------------------------------------------------------------
-- 3. 架空招标代理/清标中心档案
-- ---------------------------------------------------------------------
INSERT INTO tender_units (id, user_id, company_name, legal_person, contact_phone, address, business_license, company_profile, status) VALUES
  (1, 5, '青岚市公共资源清标代理中心', '陈明远', '13900001001', '青岚市云溪新区清河大道88号', 'ZL-DL-2026-001', '承接政务云、医疗信息化与港区能源开标后清标及辅助评标业务', 'active'),
  (2, 6, '星澜新区招采评审服务中心',   '林致远', '13900001002', '星澜新区望岳东路102号',     'ZL-DL-2026-002', '负责星澜新区及苍梧高新区管网改造、科研算力评审组织工作', 'active');

-- ---------------------------------------------------------------------
-- 4. 标段项目档案（12 个跨品类架空项目：含已完结归档与已开标清标中）
-- ---------------------------------------------------------------------
INSERT INTO tender_projects
  (id, project_number, tender_unit_id, equipment_name, model, packaging_requirements, quantity, deadline, deposit, budget_limit, tender_method, delivery_period, warranty_period, description, status, deleted) VALUES
  (1,  'TP-2026-001', 1, '青岚市政务算力云平台一期建设',           'GOV-CLOUD-V1',  '原厂防静电恒温箱封装，含驻场交付', 1,   '2026-11-14', 100000.00, 5200000.00, '公开招标', '合同签订后60日历天', '终验合格后36个月', '涵盖超融合计算节点、全闪存储、云管平台及等保三级体系，★要求质保≥36个月、电源冗余≥2kW、交货期≤60天', 'open',   0),
  (2,  'TP-2026-002', 1, '青岚第一人民医院核心网络与影像集成项目', 'HIS-NET-100G',  '防震木箱及防潮真空封装',           1,   '2026-11-19', 80000.00,  4000000.00, '公开招标', '合同签订后60日历天', '验收合格后36个月', '包含双活核心交换机、万兆汇聚链路、HIS/EMR集成总线与RPO<=5分钟容灾备份系统', 'open',   0),
  (3,  'TP-2026-003', 1, '澄海港区微电网储能与配电系统采购',       'ESS-2MW-4MWH',  '户外IP54预制舱防倾覆加固',         4,   '2026-11-22', 120000.00, 6800000.00, '公开招标', '合同签订后90日历天', '验收合格后60个月', '磷酸铁锂储能舱、PCS变流升压一体机及EMS能量管理系统（当前仅2家有效解密，用于演示流标合规门控）', 'open',   0),
  (4,  'TP-2026-004', 2, '星澜新区智慧管网感知终端改造',           'PIPE-IOT-5G',   'IP68工业防水抗压箱批量封装',       300, '2026-11-25', 40000.00,  2100000.00, '公开招标', '合同签订后45日历天', '验收合格后36个月', '地下管网液位流量多参数监测终端、防爆5G网关与GIS监管平台联动', 'open',   0),
  (5,  'TP-2026-005', 1, '苍梧研究院超算GPU集群采购',              'HPC-GPU-8X',    '气垫减震航空箱整机发运',           12,  '2026-11-25', 150000.00, 9500000.00, '公开招标', '合同签订后60日历天', '验收合格后36个月', '异构AI训练计算节点、高速无损互联交换机及液冷机柜整装交付', 'open',   0),
  (6,  'TP-2026-006', 1, '云溪政务大厅智能自助服务终端采购',       'KIOSK-27T',     '泡沫护角+加厚木箱',                40,  '2026-11-18', 25000.00,  1200000.00, '公开招标', '合同签订后30日历天', '验收合格后24个月', '支持证照核验、高拍仪与票据打印的一体化政务自助终端', 'open',   0),
  (7,  'TP-2026-007', 2, '青岚市医学影像PACS云存储扩容项目',       'PACS-SAN-500T', '抗震防静电航空箱',                 2,   '2026-09-30', 90000.00,  4500000.00, '公开招标', '合同签订后45日历天', '验收合格后36个月', 'DICOM影像高频热存与归档分级存储系统扩容（已归档结项）', 'closed', 0),
  (8,  'TP-2026-008', 1, '明湖实验学校智慧安防与AI巡检平台',       'SEC-AI-BOX',    '标准纸箱+防潮内衬',                80,  '2026-11-21', 30000.00,  1600000.00, '公开招标', '合同签订后45日历天', '验收合格后36个月', '周界智能识别摄像机、边缘AI分析盒及校园应急指挥联动', 'open',   0),
  (9,  'TP-2026-009', 2, '苍梧质检中心液相质谱分析仪采购',         'LC-MS-8050',    '恒温防震仪器木箱',                 3,   '2026-08-31', 180000.00, 8800000.00, '公开招标', '合同签订后90日历天', '验收合格后36个月', '超高效液相色谱串联质谱仪及配套前处理工作站（已归档结项）', 'closed', 0),
  (10, 'TP-2026-010', 1, '青岚市应急指挥中心融合通信调度系统',     'CMD-UCS-300',   '防静电袋+木箱',                    1,   '2026-11-23', 50000.00,  2600000.00, '公开招标', '合同签订后45日历天', '验收合格后36个月', '音视频融合调度台、卫星便携站接入网关及多部门联动会商终端', 'open',   0),
  (11, 'TP-2026-011', 2, '星澜科创园微电网与碳排放监测平台',       'CARBON-EMS-20', '工业防护木箱',                     10,  '2026-07-31', 35000.00,  1800000.00, '邀请招标', '合同签订后60日历天', '验收合格后24个月', '园区分布式光伏计量网关及重点用能碳足迹核算平台（已归档结项）', 'closed', 0),
  (12, 'TP-2026-012', 1, '苍梧市档案馆数字加工与电子档案系统',     'ARC-DMS-V3',    '专用密封载体箱（软件光盘）',       1,   '2026-11-24', 20000.00,  1100000.00, '公开招标', '合同签订后60日历天', '验收合格后36个月', '百万页历史档案高速OCR数字化加工及电子档案长期保存系统', 'open',   0);

-- ---------------------------------------------------------------------
-- 5. 已解密投标档案与分项报价清单（覆盖项目 1~5，含交货期承诺）
-- ---------------------------------------------------------------------
INSERT INTO bids
  (id, tender_project_id, manufacturer_id, bid_date, production_date, warranty_period, delivery_period, total_amount, deposit_payment_date, bid_document, quotation_items_json, quotation_file_name, status, deleted) VALUES
  -- 项目1（3家有效：青禾云联 vs 岚川数智 呈5%等比例规律；澄海矩元正常合规）
  (1, 1, 1, '2026-11-12', '2026-10-20', '36个月', '45-75天', 4850000.00, '2026-11-10', NULL,
   '[{"item_name":"国产化超融合计算节点","specification":"双路鲲鹏920/512GB/15.36TB NVMe","unit":"台","quantity":8,"unit_price":260000.00,"total_price":2080000.00},{"item_name":"分布式全闪存块存储系统","specification":"有效容量200TB双控冗余","unit":"套","quantity":1,"unit_price":1120000.00,"total_price":1120000.00},{"item_name":"政务云管与统一运维平台软件","specification":"支持异构纳管及计量计费","unit":"套","quantity":1,"unit_price":680000.00,"total_price":680000.00},{"item_name":"等保三级云安全防护套件","specification":"云防火墙/WAF/态势感知","unit":"套","quantity":1,"unit_price":520000.00,"total_price":520000.00},{"item_name":"系统集成迁移与三年驻场运维","specification":"含业务系统平滑上云","unit":"项","quantity":1,"unit_price":450000.00,"total_price":450000.00}]',
   '青禾云联_青岚政务云分项报价清单.xlsx', 'submitted', 0),
  (2, 1, 2, '2026-11-12', '2026-10-22', '12个月', '55天', 5092500.00, '2026-11-10', NULL,
   '[{"item_name":"国产化超融合计算节点","specification":"双路鲲鹏920/512GB/15.36TB NVMe","unit":"台","quantity":8,"unit_price":273000.00,"total_price":2184000.00},{"item_name":"分布式全闪存块存储系统","specification":"有效容量200TB双控冗余","unit":"套","quantity":1,"unit_price":1176000.00,"total_price":1176000.00},{"item_name":"政务云管与统一运维平台软件","specification":"支持异构纳管及计量计费","unit":"套","quantity":1,"unit_price":714000.00,"total_price":714000.00},{"item_name":"等保三级云安全防护套件","specification":"云防火墙/WAF/态势感知","unit":"套","quantity":1,"unit_price":546000.00,"total_price":546000.00},{"item_name":"系统集成迁移与三年驻场运维","specification":"含业务系统平滑上云","unit":"项","quantity":1,"unit_price":472500.00,"total_price":472500.00}]',
   '岚川数智_青岚政务云分项报价清单.xlsx', 'rejected', 0),
  (3, 1, 3, '2026-11-13', '2026-10-25', '48个月', '45天', 4726000.00, '2026-11-11', NULL,
   '[{"item_name":"国产化超融合计算节点","specification":"双路海光C86/512GB/15.36TB NVMe","unit":"台","quantity":8,"unit_price":248000.00,"total_price":1984000.00},{"item_name":"分布式全闪存块存储系统","specification":"有效容量200TB双控冗余","unit":"套","quantity":1,"unit_price":1090000.00,"total_price":1090000.00},{"item_name":"政务云管与统一运维平台软件","specification":"支持异构纳管及计量计费","unit":"套","quantity":1,"unit_price":712000.00,"total_price":712000.00},{"item_name":"等保三级云安全防护套件","specification":"云防火墙/WAF/态势感知","unit":"套","quantity":1,"unit_price":490000.00,"total_price":490000.00},{"item_name":"系统集成迁移与三年驻场运维","specification":"含业务系统平滑上云","unit":"项","quantity":1,"unit_price":450000.00,"total_price":450000.00}]',
   '澄海矩元_青岚政务云分项报价清单.xlsx', 'accepted', 0),

  -- 项目2（4家有效投标，含医疗核心网络报价单）
  (4, 2, 1, '2026-11-18', '2026-11-01', '36个月', '45天', 3680000.00, '2026-11-16', NULL,
   '[{"item_name":"医院双活核心交换机","specification":"100G QSFP28框式双引擎","unit":"台","quantity":2,"unit_price":620000.00,"total_price":1240000.00},{"item_name":"临床信息集成平台与ESB总线","specification":"支持HL7/FHIR医疗交互","unit":"套","quantity":1,"unit_price":1180000.00,"total_price":1180000.00},{"item_name":"万兆接入交换机及PoE汇聚","specification":"48口全万兆上行医疗级","unit":"台","quantity":24,"unit_price":32000.00,"total_price":768000.00},{"item_name":"院区容灾备份一体机与实施","specification":"RPO<=5分钟，含割接演练","unit":"套","quantity":1,"unit_price":492000.00,"total_price":492000.00}]',
   '青禾云联_青岚医院网络报价表.xlsx', 'submitted', 0),
  (5, 2, 2, '2026-11-18', '2026-11-02', '36个月', '55天', 3810000.00, '2026-11-16', NULL,
   '[{"item_name":"医院双活核心交换机","specification":"100G QSFP28框式双引擎","unit":"台","quantity":2,"unit_price":650000.00,"total_price":1300000.00},{"item_name":"临床信息集成平台与ESB总线","specification":"支持HL7/FHIR医疗交互","unit":"套","quantity":1,"unit_price":1210000.00,"total_price":1210000.00},{"item_name":"万兆接入交换机及PoE汇聚","specification":"48口全万兆上行医疗级","unit":"台","quantity":24,"unit_price":32500.00,"total_price":780000.00},{"item_name":"院区容灾备份一体机与实施","specification":"RPO<=5分钟，含割接演练","unit":"套","quantity":1,"unit_price":520000.00,"total_price":520000.00}]',
   '岚川数智_青岚医院网络报价表.xlsx', 'submitted', 0),
  (6, 2, 3, '2026-11-19', '2026-11-03', '48个月', '45天', 3590000.00, '2026-11-17', NULL,
   '[{"item_name":"医院双活核心交换机","specification":"100G QSFP28框式双引擎","unit":"台","quantity":2,"unit_price":605000.00,"total_price":1210000.00},{"item_name":"临床信息集成平台与ESB总线","specification":"支持HL7/FHIR医疗交互","unit":"套","quantity":1,"unit_price":1150000.00,"total_price":1150000.00},{"item_name":"万兆接入交换机及PoE汇聚","specification":"48口全万兆上行医疗级","unit":"台","quantity":24,"unit_price":31000.00,"total_price":744000.00},{"item_name":"院区容灾备份一体机与实施","specification":"RPO<=5分钟，含割接演练","unit":"套","quantity":1,"unit_price":486000.00,"total_price":486000.00}]',
   '澄海矩元_青岚医院网络报价表.xlsx', 'submitted', 0),
  (7, 2, 5, '2026-11-19', '2026-11-04', '36个月', '50天', 3745000.00, '2026-11-17', NULL,
   '[{"item_name":"医院双活核心交换机","specification":"100G QSFP28框式双引擎","unit":"台","quantity":2,"unit_price":635000.00,"total_price":1270000.00},{"item_name":"临床信息集成平台与ESB总线","specification":"支持HL7/FHIR医疗交互","unit":"套","quantity":1,"unit_price":1195000.00,"total_price":1195000.00},{"item_name":"万兆接入交换机及PoE汇聚","specification":"48口全万兆上行医疗级","unit":"台","quantity":24,"unit_price":32000.00,"total_price":768000.00},{"item_name":"院区容灾备份一体机与实施","specification":"RPO<=5分钟，含割接演练","unit":"套","quantity":1,"unit_price":512000.00,"total_price":512000.00}]',
   '星枢智算_青岚医院网络报价表.xlsx', 'submitted', 0),

  -- 项目3（刻意仅 2 家解密投标：触发步骤1不足3家流标提示）
  (8, 3, 3, '2026-11-22', '2026-11-10', '60个月', '60天', 6280000.00, '2026-11-20', NULL,
   '[{"item_name":"磷酸铁锂储能预制舱(1MWh)","specification":"IP54带全氟己酮PACK消防","unit":"套","quantity":4,"unit_price":1120000.00,"total_price":4480000.00},{"item_name":"PCS变流升压一体机","specification":"500kW双向变流","unit":"台","quantity":4,"unit_price":290000.00,"total_price":1160000.00},{"item_name":"EMS能量管理与并网保护柜","specification":"支持峰谷套利与需量控制","unit":"套","quantity":1,"unit_price":640000.00,"total_price":640000.00}]',
   '澄海矩元_澄海储能报价单.xlsx', 'submitted', 0),
  (9, 3, 4, '2026-11-22', '2026-11-11', '60个月', '75天', 6120000.00, '2026-11-20', NULL,
   '[{"item_name":"磷酸铁锂储能预制舱(1MWh)","specification":"IP54带全氟己酮PACK消防","unit":"套","quantity":4,"unit_price":1090000.00,"total_price":4360000.00},{"item_name":"PCS变流升压一体机","specification":"500kW双向变流","unit":"台","quantity":4,"unit_price":285000.00,"total_price":1140000.00},{"item_name":"EMS能量管理与并网保护柜","specification":"支持峰谷套利与需量控制","unit":"套","quantity":1,"unit_price":620000.00,"total_price":620000.00}]',
   '苍梧玄衡_澄海储能报价单.xlsx', 'submitted', 0),

  -- 项目4（3家）
  (10, 4, 1, '2026-11-24', '2026-11-12', '36个月', '35天', 1860000.00, '2026-11-22', NULL, NULL, NULL, 'submitted', 0),
  (11, 4, 3, '2026-11-24', '2026-11-14', '36个月', '40天', 1795000.00, '2026-11-22', NULL, NULL, NULL, 'submitted', 0),
  (12, 4, 5, '2026-11-25', '2026-11-15', '36个月', '45天', 1920000.00, '2026-11-23', NULL, NULL, NULL, 'submitted', 0),

  -- 项目5（3家）
  (13, 5, 1, '2026-11-25', '2026-11-15', '36个月', '50天', 8950000.00, '2026-11-23', NULL, NULL, NULL, 'submitted', 0),
  (14, 5, 2, '2026-11-25', '2026-11-16', '36个月', '60天', 9180000.00, '2026-11-24', NULL, NULL, NULL, 'submitted', 0),
  (15, 5, 5, '2026-11-25', '2026-11-16', '48个月', '45天', 8790000.00, '2026-11-24', NULL, NULL, NULL, 'submitted', 0);

-- ---------------------------------------------------------------------
-- 6. 历史合规偏离审查报告（项目1 全部3家完成；项目2 前3家完成、第4家星枢智算为DEAD_LETTER待重试）
-- ---------------------------------------------------------------------
INSERT INTO bid_compliance_reports
  (id, tender_id, bid_id, overall_status, summary, disqualification_items, technical_deviation_table, business_deviation_table, pass_count, fail_count, risk_count, review_count, created_at) VALUES
  (1, 1, 1, 'RISK',
   '共核查 5 项实质性条款：4 项合规通过，0 项明确负偏离；有 1 项交货期表述模糊触发 Agent 二次检索后仍建议专家复核（NEEDS_REVIEW）。',
   '[]',
   '[{"category":"技术参数","parameter_name":"电源冗余功率","clause":"第3章 3.2 ★电源冗余功率","tender_requirement":"★服务器与存储机箱电源冗余功率 >= 2kW","bid_response":"配置双路 2200W 白金冗余电源模块","status":"COMPLIANT","confidence":"HIGH","deviation_desc":"2200W (2.2kW) 满足 >= 2kW 要求","review_mode":"fast","tender_page":4,"bid_page":7},{"category":"技术参数","parameter_name":"等保三级与信创认证","clause":"第3章 3.4 ★信创安全认证","tender_requirement":"★须满足国家等保三级测评及自主安全可靠认证","bid_response":"附等保三级备案证明及信创目录入围证书","status":"COMPLIANT","confidence":"HIGH","deviation_desc":"资质响应明确齐全","review_mode":"fast","tender_page":5,"bid_page":11}]',
   '[{"category":"商务条款","parameter_name":"质保期","clause":"第2章 2.1 ★质保期限","tender_requirement":"★整套算力平台及软件系统质保期 >= 36个月","bid_response":"提供自终验合格起 3 年免费原厂质保","status":"COMPLIANT","confidence":"HIGH","deviation_desc":"3年（36个月）满足 >= 36个月要求","review_mode":"fast","tender_page":3,"bid_page":4},{"category":"商务条款","parameter_name":"交货期","clause":"第2章 2.3 ★交付工期","tender_requirement":"★合同签订后 <= 60日历天完成到货部署","bid_response":"承诺积极配合建设方进度按需分批交付，常规周期约45至75天","status":"NEEDS_REVIEW","confidence":"LOW","deviation_desc":"出现区间上限75天超出60天红线，需专家人工核对并视情况发澄清函","review_mode":"agent","tender_page":3,"bid_page":6,"agent_trace":[{"step":1,"tool":"search_bid_doc","args":{"query":"交付时间 到货期 进度计划 60天","k":3},"summary":"命中2段实施进度文本（含chunk_5）","chunk_ids":["demo_b1_c5"],"latency_ms":142},{"step":2,"tool":"read_neighbors","args":{"chunk_id":"demo_b1_c5","window":1},"summary":"读取前后邻块确认原文为45至75天弹性排期","chunk_ids":["demo_b1_c4","demo_b1_c6"],"latency_ms":68},{"step":3,"tool":"finalize","args":{"status":"NEEDS_REVIEW","confidence":"LOW"},"summary":"存在超出60天风险但属弹性区间，按规则移交人工复核","chunk_ids":["demo_b1_c5","demo_b1_c6"],"latency_ms":95}]}]',
   4, 0, 1, 1, '2026-11-15 10:22:00'),

  (2, 1, 2, 'FAIL',
   '共核查 5 项条款：触发 2 项 ★ 废标红线（质保期 12 个月 < 36 个月；电源功率 1500W < 2kW），依法建议否决投标。',
   '[{"parameter_name":"质保期","clause":"第2章 2.1 ★质保期限","tender_requirement":"★质保期 >= 36个月","bid_response":"质保期 12 个月（1年免费维保）","status":"NEGATIVE_DEVIATION","deviation_desc":"12个月小于招标最低要求36个月（负偏离-24个月）","reason":"12个月小于招标最低要求36个月"},{"parameter_name":"电源冗余功率","clause":"第3章 3.2 ★电源冗余功率","tender_requirement":"★电源冗余功率 >= 2kW","bid_response":"配置 1500W 双电源模块","status":"NEGATIVE_DEVIATION","deviation_desc":"1500W（1.5kW）低于招标要求 2kW","reason":"1500W（1.5kW）低于招标要求 2kW"}]',
   '[{"category":"技术参数","parameter_name":"电源冗余功率","clause":"第3章 3.2 ★电源冗余功率","tender_requirement":"★电源冗余功率 >= 2kW","bid_response":"配置 1500W 双电源模块","status":"NEGATIVE_DEVIATION","confidence":"HIGH","deviation_desc":"单位换算后 1.5kW < 2.0kW，触发 ★ 实质性负偏离","review_mode":"fast","tender_page":4,"bid_page":8},{"category":"技术参数","parameter_name":"等保三级与信创认证","clause":"第3章 3.4 ★信创安全认证","tender_requirement":"★须具备等保三级及信创目录证书","bid_response":"已附等保三级证书扫描件","status":"COMPLIANT","confidence":"HIGH","deviation_desc":"响应明确","review_mode":"fast","tender_page":5,"bid_page":12}]',
   '[{"category":"商务条款","parameter_name":"质保期","clause":"第2章 2.1 ★质保期限","tender_requirement":"★质保期 >= 36个月","bid_response":"免费质保期为 12 个月","status":"NEGATIVE_DEVIATION","confidence":"HIGH","deviation_desc":"12个月 < 36个月，实质性负偏离","review_mode":"fast","tender_page":3,"bid_page":4},{"category":"商务条款","parameter_name":"交货期","clause":"第2章 2.3 ★交付工期","tender_requirement":"★交付周期 <= 60日历天","bid_response":"承诺 55 个日历天内完成安装上线","status":"COMPLIANT","confidence":"HIGH","deviation_desc":"55天 <= 60天","review_mode":"fast","tender_page":3,"bid_page":5}]',
   2, 2, 0, 0, '2026-11-15 10:23:15'),

  (3, 1, 3, 'PASS',
   '共核查 5 项实质性条款：全部满足招标要求，其中质保 48 个月、交货 45 天优于基准指标（正偏离）。',
   '[]',
   '[{"category":"技术参数","parameter_name":"电源冗余功率","clause":"第3章 3.2 ★电源冗余功率","tender_requirement":"★电源冗余功率 >= 2kW","bid_response":"双路 2400W 冗余热插拔电源","status":"POSITIVE_DEVIATION","confidence":"HIGH","deviation_desc":"2.4kW > 2.0kW，正偏离","review_mode":"fast","tender_page":4,"bid_page":6},{"category":"技术参数","parameter_name":"等保三级与信创认证","clause":"第3章 3.4 ★信创安全认证","tender_requirement":"★须具备等保三级及信创目录证书","bid_response":"提供完整信创认证与三级等保测评报告","status":"COMPLIANT","confidence":"HIGH","deviation_desc":"符合要求","review_mode":"fast","tender_page":5,"bid_page":9}]',
   '[{"category":"商务条款","parameter_name":"质保期","clause":"第2章 2.1 ★质保期限","tender_requirement":"★质保期 >= 36个月","bid_response":"提供 48 个月原厂驻场质保","status":"POSITIVE_DEVIATION","confidence":"HIGH","deviation_desc":"48个月 > 36个月，正偏离+12个月","review_mode":"fast","tender_page":3,"bid_page":4},{"category":"商务条款","parameter_name":"交货期","clause":"第2章 2.3 ★交付工期","tender_requirement":"★交付周期 <= 60日历天","bid_response":"45日历天完成全栈交付","status":"POSITIVE_DEVIATION","confidence":"HIGH","deviation_desc":"45天 <= 60天，提前15天","review_mode":"fast","tender_page":3,"bid_page":5}]',
   5, 0, 0, 0, '2026-11-15 10:24:02'),

  (4, 2, 4, 'PASS',
   '共核查 5 项实质性条款：全部满足青岚第一人民医院核心网络与影像集成招标要求，其中容灾 RPO<=3 分钟、交货 45 天呈正偏离。',
   '[]',
   '[{"category":"技术参数","parameter_name":"双活核心交换架构","clause":"第3章 3.1 ★双活核心交换机","tender_requirement":"★配置双活核心交换机，支持 100G QSFP28 框式双引擎与毫秒级故障倒换","bid_response":"配置2台 100G QSFP28 框式双引擎核心交换机，主备倒换时延 < 50ms","status":"COMPLIANT","confidence":"HIGH","deviation_desc":"硬件规格与双活倒换指标均满足招标要求","review_mode":"fast","tender_page":4,"bid_page":8},{"category":"技术参数","parameter_name":"容灾备份RPO指标","clause":"第3章 3.3 ★容灾备份指标","tender_requirement":"★院区容灾备份系统须满足 RPO <= 5分钟","bid_response":"采用院区容灾一体机块级连续复制，实测 RPO <= 3分钟","status":"POSITIVE_DEVIATION","confidence":"HIGH","deviation_desc":"RPO <= 3分钟优于 <= 5分钟要求（正偏离）","review_mode":"fast","tender_page":5,"bid_page":12},{"category":"技术参数","parameter_name":"医疗集成总线协议","clause":"第3章 3.5 ★HIS/EMR集成总线","tender_requirement":"★支持 HL7/FHIR 医疗交互协议与影像 PACS 高并发接入","bid_response":"提供成熟 ESB 医疗集成总线，全面支持 HL7 v2/v3 及 FHIR R4","status":"COMPLIANT","confidence":"HIGH","deviation_desc":"协议支持完整，满足院内业务集成要求","review_mode":"fast","tender_page":6,"bid_page":15}]',
   '[{"category":"商务条款","parameter_name":"质保期","clause":"第2章 2.1 ★质保期限","tender_requirement":"★系统验收合格后免费质保期 >= 36个月","bid_response":"承诺自项目验收合格之日起提供 36 个月原厂免费质保","status":"COMPLIANT","confidence":"HIGH","deviation_desc":"36个月满足 >= 36个月要求","review_mode":"fast","tender_page":3,"bid_page":4},{"category":"商务条款","parameter_name":"交货与割接周期","clause":"第2章 2.3 ★交付工期","tender_requirement":"★合同签订后 <= 60日历天完成到货部署与割接演练","bid_response":"承诺 45 日历天完成全部设备到货、双活割接及联调上线","status":"POSITIVE_DEVIATION","confidence":"HIGH","deviation_desc":"45天 <= 60天，提前15天（正偏离）","review_mode":"fast","tender_page":3,"bid_page":6}]',
   5, 0, 0, 0, '2026-11-21 09:11:12'),

  (5, 2, 5, 'RISK',
   '共核查 5 项实质性条款：4 项合规通过，0 项明确负偏离；容灾备份 RPO 切换在影像并发高峰期的表述存在区间波动，触发 Agent 复检后建议专家重点澄清（NEEDS_REVIEW）。',
   '[]',
   '[{"category":"技术参数","parameter_name":"双活核心交换架构","clause":"第3章 3.1 ★双活核心交换机","tender_requirement":"★配置双活核心交换机，支持 100G QSFP28 框式双引擎与毫秒级故障倒换","bid_response":"提供2台 100G QSFP28 框式双引擎交换机，支持跨机房双活链路聚合","status":"COMPLIANT","confidence":"HIGH","deviation_desc":"核心交换规格符合招标要求","review_mode":"fast","tender_page":4,"bid_page":7},{"category":"技术参数","parameter_name":"容灾备份RPO指标","clause":"第3章 3.3 ★容灾备份指标","tender_requirement":"★院区容灾备份系统须满足 RPO <= 5分钟，高峰期切换不可超限","bid_response":"常规异步快照策略 RPO <= 5分钟，但在临床影像并发归档高峰期预计需 5至8分钟完成同步切换","status":"NEEDS_REVIEW","confidence":"LOW","deviation_desc":"高峰期 RPO 切换上限 8 分钟超出 5 分钟红线，需专家核实具体拓扑或发函澄清","review_mode":"agent","tender_page":5,"bid_page":13,"agent_trace":[{"step":1,"tool":"search_bid_doc","args":{"query":"容灾备份 RPO 5分钟 影像高峰 同步切换","k":3},"summary":"命中2段容灾架构说明（含demo_b5_c9）","chunk_ids":["demo_b5_c9"],"latency_ms":136},{"step":2,"tool":"read_neighbors","args":{"chunk_id":"demo_b5_c9","window":1},"summary":"读取上下文确认高峰期存在5至8分钟同步波动说明","chunk_ids":["demo_b5_c8","demo_b5_c10"],"latency_ms":72},{"step":3,"tool":"finalize","args":{"status":"NEEDS_REVIEW","confidence":"LOW"},"summary":"常规达标但高峰期存超限风险，移交评标专家人工复核","chunk_ids":["demo_b5_c9","demo_b5_c10"],"latency_ms":89}]},{"category":"技术参数","parameter_name":"医疗集成总线协议","clause":"第3章 3.5 ★HIS/EMR集成总线","tender_requirement":"★支持 HL7/FHIR 医疗交互协议与影像 PACS 高并发接入","bid_response":"集成平台支持 HL7、FHIR 及 DICOM 路由调度","status":"COMPLIANT","confidence":"HIGH","deviation_desc":"响应明确符合","review_mode":"fast","tender_page":6,"bid_page":16}]',
   '[{"category":"商务条款","parameter_name":"质保期","clause":"第2章 2.1 ★质保期限","tender_requirement":"★系统验收合格后免费质保期 >= 36个月","bid_response":"提供自验收合格起 36 个月原厂质保及 7x24 应急响应","status":"COMPLIANT","confidence":"HIGH","deviation_desc":"36个月满足 >= 36个月要求","review_mode":"fast","tender_page":3,"bid_page":4},{"category":"商务条款","parameter_name":"交货与割接周期","clause":"第2章 2.3 ★交付工期","tender_requirement":"★合同签订后 <= 60日历天完成到货部署与割接演练","bid_response":"承诺 55 日历天完成院区安装部署与割接测试","status":"COMPLIANT","confidence":"HIGH","deviation_desc":"55天 <= 60天，满足工期要求","review_mode":"fast","tender_page":3,"bid_page":5}]',
   4, 0, 1, 1, '2026-11-21 09:11:55'),

  (6, 2, 6, 'PASS',
   '共核查 5 项实质性条款：全部满足招标要求，其中容灾 RPO<=1 分钟、质保 48 个月与交货 45 天均显著优于基准指标（正偏离）。',
   '[]',
   '[{"category":"技术参数","parameter_name":"双活核心交换架构","clause":"第3章 3.1 ★双活核心交换机","tender_requirement":"★配置双活核心交换机，支持 100G QSFP28 框式双引擎与毫秒级故障倒换","bid_response":"配置双主控四交换网板冗余 100G QSFP28 核心交换机，业务倒换无丢包","status":"POSITIVE_DEVIATION","confidence":"HIGH","deviation_desc":"网板冗余度高于基准要求（正偏离）","review_mode":"fast","tender_page":4,"bid_page":6},{"category":"技术参数","parameter_name":"容灾备份RPO指标","clause":"第3章 3.3 ★容灾备份指标","tender_requirement":"★院区容灾备份系统须满足 RPO <= 5分钟","bid_response":"采用双活存储实时镜像同步机制，RPO <= 1分钟","status":"POSITIVE_DEVIATION","confidence":"HIGH","deviation_desc":"RPO <= 1分钟大幅优于 <= 5分钟要求（正偏离）","review_mode":"fast","tender_page":5,"bid_page":10},{"category":"技术参数","parameter_name":"医疗集成总线协议","clause":"第3章 3.5 ★HIS/EMR集成总线","tender_requirement":"★支持 HL7/FHIR 医疗交互协议与影像 PACS 高并发接入","bid_response":"内置医疗 ESB 总线，全面支持 HL7/FHIR 标准及电子病历五级互联互通规范","status":"COMPLIANT","confidence":"HIGH","deviation_desc":"协议覆盖完整，符合要求","review_mode":"fast","tender_page":6,"bid_page":14}]',
   '[{"category":"商务条款","parameter_name":"质保期","clause":"第2章 2.1 ★质保期限","tender_requirement":"★系统验收合格后免费质保期 >= 36个月","bid_response":"提供验收合格后 48 个月原厂驻场免费质保服务","status":"POSITIVE_DEVIATION","confidence":"HIGH","deviation_desc":"48个月 > 36个月，正偏离+12个月","review_mode":"fast","tender_page":3,"bid_page":4},{"category":"商务条款","parameter_name":"交货与割接周期","clause":"第2章 2.3 ★交付工期","tender_requirement":"★合同签订后 <= 60日历天完成到货部署与割接演练","bid_response":"承诺 45 日历天完成全套交付与割接演练","status":"POSITIVE_DEVIATION","confidence":"HIGH","deviation_desc":"45天 <= 60天，提前15天（正偏离）","review_mode":"fast","tender_page":3,"bid_page":5}]',
   5, 0, 0, 0, '2026-11-21 09:12:40');

-- ---------------------------------------------------------------------
-- 7. 历史围标串标排查报告（项目1 检出等比例报价+独创段落雷同）
-- ---------------------------------------------------------------------
INSERT INTO tender_collusion_reports
  (id, tender_id, overall_risk_level, metadata_alerts, text_similarity_alerts, quotation_alerts, summary, created_at) VALUES
  (1, 1, 'MEDIUM',
   '[]',
   '[{"bidder_a":"青禾云联信息技术有限公司","bidder_b":"岚川数智科技股份有限公司","similarity_rate":0.286,"coverage_rate":0.286,"max_snippet_sim":0.842,"match_count":2,"risk":"MEDIUM","matched_snippets":[{"content_a":"云管平台采用自研双通道异步编排总线，针对政务专网波峰波谷特征动态调度计算节点休眠唤醒策略。","content_b":"云管平台采用自研双通道异步编排总线，针对政务专网波峰波谷特征动态调度计算节点休眠唤醒策略。","page_a":9,"page_b":10,"similarity":0.842,"template_stripped":true}]}]',
   '[{"bidders":["青禾云联信息技术有限公司","岚川数智科技股份有限公司"],"pattern":"分项单价规律性上浮5%","ratio":1.05,"std_dev":0.0,"risk":"MEDIUM","details":"对比 5 项分项清单单价，岚川数智各分项单价精确等于青禾云联对应单价的 1.0500 倍（标准差 0.000000 < 0.008），疑似人为系数乘算作价。"}]',
   '本次清标共比对 3 家投标档案：发现青禾云联与岚川数智存在两项 MEDIUM 级风险线索（剔除招标模板后 2 处独创方案段落高度雷同 + 5 项分项单价精确呈 1.05 倍等比例上浮），已提请评标委员会重点核查并依法对不满足质保红线的岚川数智予以初审预警。',
   '2026-11-15 10:26:00');

-- ---------------------------------------------------------------------
-- 8. 历史综合评标报告 + 5 位专家独立打分矩阵 + 专家抽签指派（项目1 / 项目2）
-- ---------------------------------------------------------------------
INSERT INTO tender_evaluation_reports
  (id, tender_id, report_title, score_source, base_price, scoring_summary, ranking_list, disqualification_summary, created_at) VALUES
  (1, 1, '青岚市政务算力云平台一期建设 评标委员会综合评审报告',
   'EXPERT_CONSENSUS', 4726000.00,
   '[{"bid_id":3,"bidder_name":"澄海矩元系统工程有限公司","bid_price":4726000.00,"delivery_period":"45天","warranty_period":"48个月","technical_score":56.80,"business_score":38.60,"other_score":0.00,"total_score":95.40,"is_disqualified":false,"overall_status":"PASS","rank":1},{"bid_id":1,"bidder_name":"青禾云联信息技术有限公司","bid_price":4850000.00,"delivery_period":"45-75天","warranty_period":"36个月","technical_score":52.40,"business_score":36.80,"other_score":0.00,"total_score":89.20,"is_disqualified":false,"overall_status":"RISK","rank":2}]',
   '[{"rank":1,"bid_id":3,"bidder_name":"澄海矩元系统工程有限公司","bid_price":4726000.00,"total_score":95.40,"technical_score":56.80,"business_score":38.60,"delivery_period":"45天"},{"rank":2,"bid_id":1,"bidder_name":"青禾云联信息技术有限公司","bid_price":4850000.00,"total_score":89.20,"technical_score":52.40,"business_score":36.80,"delivery_period":"45-75天"}]',
   '[{"bid_id":2,"bidder_name":"岚川数智科技股份有限公司","bid_price":5092500.00,"clause":"第2章 2.1 ★质保期限 / 第3章 3.2 ★电源冗余功率","reason":"质保期12个月低于招标要求36个月；电源冗余1500W低于2kW要求，初审予以废标。"}]',
   '2026-11-16 14:30:00');

INSERT INTO tender_experts
  (tender_id, expert_user_id, expert_role, specialty) VALUES
  (1, 9,  'leader',   '评标组长 / 政务算力与云架构'),
  (1, 10, 'tech',     '网络通信与系统集成'),
  (1, 11, 'tech',     '信息安全与信创测评'),
  (1, 12, 'economic', '招采造价与商务经济'),
  (1, 13, 'economic', '财务审计与成本核算'),
  (2, 9,  'leader',   '评标组长 / 医疗信息化架构'),
  (2, 10, 'tech',     '医院核心网络与容灾'),
  (2, 11, 'tech',     '临床信息总线与互联互通'),
  (2, 12, 'economic', '招采造价与商务经济'),
  (2, 13, 'economic', '财务审计与成本核算');

INSERT INTO expert_evaluations
  (tender_id, expert_id, expert_name, bid_id, technical_score, business_score, total_score, score_modifications, status, signature) VALUES
  (1, 9,  '陈明远（组长）', 3, 57.00, 39.00, 96.00, '[]', 'SUBMITTED', '已确认提交'),
  (1, 10, '林致远（技术）', 3, 56.50, 38.50, 95.00, '[]', 'SUBMITTED', '已确认提交'),
  (1, 11, '苏明哲（技术）', 3, 58.00, 38.80, 96.80, '[]', 'SUBMITTED', '已确认提交'),
  (1, 12, '韩静姝（经济）', 3, 55.80, 38.20, 94.00, '[]', 'SUBMITTED', '已确认提交'),
  (1, 13, '唐建华（经济）', 3, 56.90, 38.50, 95.40, '[]', 'SUBMITTED', '已确认提交'),
  (1, 9,  '陈明远（组长）', 1, 52.50, 37.00, 89.50, '[{"criterion":"交付工期风险","ai_score":54,"expert_score":52.5,"reason":"因存在45-75天弹性交货期，酌情扣减1.5分待澄清"}]', 'SUBMITTED', '已确认提交'),
  (1, 10, '林致远（技术）', 1, 52.00, 36.50, 88.50, '[]', 'SUBMITTED', '已确认提交'),
  (1, 11, '苏明哲（技术）', 1, 53.20, 37.10, 90.30, '[]', 'SUBMITTED', '已确认提交'),
  (1, 12, '韩静姝（经济）', 1, 51.80, 36.40, 88.20, '[]', 'SUBMITTED', '已确认提交'),
  (1, 13, '唐建华（经济）', 1, 52.90, 36.80, 89.70, '[]', 'SUBMITTED', '已确认提交');

-- ---------------------------------------------------------------------
-- 9. 批量审查编排历史任务（项目1 已完成汇合；项目2 含1条DEAD_LETTER可演示手动重试）
-- ---------------------------------------------------------------------
INSERT INTO batch_review_jobs
  (job_id, tender_id, owner_user_id, status, total_items, completed_items, failed_items, collusion_task_id, collusion_status, error_message, created_at, updated_at) VALUES
  ('batch_demo_tp001_done', 1, 5, 'COMPLETED', 3, 3, 0, 'collusion_demo_tp001', 'TRIGGERED', NULL, '2026-11-15 10:20:00', '2026-11-15 10:24:10'),
  ('batch_demo_tp002_part', 2, 5, 'PARTIAL_FAILED', 4, 3, 1, NULL, 'WAITING_ITEMS', '存在 1 家投标合规审查进入死信队列，待人工修复后手动重试', '2026-11-21 09:10:00', '2026-11-21 09:13:45');

INSERT INTO batch_review_items
  (id, job_id, tender_id, bid_id, bidder_name, status, attempt_count, max_attempts, stream_message_id, error_message, last_heartbeat_at, created_at, updated_at) VALUES
  (1, 'batch_demo_tp001_done', 1, 1, '青禾云联信息技术有限公司', 'COMPLETED', 1, 3, '1731637201000-0', NULL, '2026-11-15 10:22:00', '2026-11-15 10:20:00', '2026-11-15 10:22:00'),
  (2, 'batch_demo_tp001_done', 1, 2, '岚川数智科技股份有限公司', 'COMPLETED', 1, 3, '1731637201000-1', NULL, '2026-11-15 10:23:15', '2026-11-15 10:20:00', '2026-11-15 10:23:15'),
  (3, 'batch_demo_tp001_done', 1, 3, '澄海矩元系统工程有限公司', 'COMPLETED', 1, 3, '1731637201000-2', NULL, '2026-11-15 10:24:02', '2026-11-15 10:20:00', '2026-11-15 10:24:02'),
  (4, 'batch_demo_tp002_part', 2, 4, '青禾云联信息技术有限公司', 'COMPLETED', 1, 3, '1732151401000-0', NULL, '2026-11-21 09:11:12', '2026-11-21 09:10:00', '2026-11-21 09:11:12'),
  (5, 'batch_demo_tp002_part', 2, 5, '岚川数智科技股份有限公司', 'COMPLETED', 1, 3, '1732151401000-1', NULL, '2026-11-21 09:11:55', '2026-11-21 09:10:00', '2026-11-21 09:11:55'),
  (6, 'batch_demo_tp002_part', 2, 6, '澄海矩元系统工程有限公司', 'COMPLETED', 1, 3, '1732151401000-2', NULL, '2026-11-21 09:12:40', '2026-11-21 09:10:00', '2026-11-21 09:12:40'),
  (7, 'batch_demo_tp002_part', 2, 7, '星枢智算网络科技有限公司', 'DEAD_LETTER', 3, 3, '1732151401000-3', '星枢智算投标书尚未完成向量入库或上游响应超时，已达最大重试次数(3)移入死信队列', '2026-11-21 09:13:45', '2026-11-21 09:10:00', '2026-11-21 09:13:45');

-- ---------------------------------------------------------------------
-- 10. 历史问答审计日志
-- ---------------------------------------------------------------------
INSERT INTO rag_qa_log
  (trace_id, tender_id, user_id, query_text, hit_count, sources, answer_len, latency_ms, refused, aborted, prompt_tokens, completion_tokens, top_rerank_score, status, created_at) VALUES
  ('1a2b3c4d5e6f708192a3b4c5d6e7f801', 1, 5, '本项目对服务器电源冗余功率和质保期的★废标条款要求是什么？', 4, '[{"source":"青岚市政务算力云平台一期建设_招标文件.pdf","page":3},{"source":"青岚市政务算力云平台一期建设_招标文件.pdf","page":4}]', 186, 1240, 0, 0, 1420, 210, 0.8920, 'ok', '2026-11-15 10:15:12'),
  ('1a2b3c4d5e6f708192a3b4c5d6e7f802', 1, 5, '招标文件允许的最长交货验收周期是多少天？', 3, '[{"source":"青岚市政务算力云平台一期建设_招标文件.pdf","page":3}]', 92, 980, 0, 0, 1180, 115, 0.8640, 'ok', '2026-11-15 10:18:40'),
  ('1a2b3c4d5e6f708192a3b4c5d6e7f803', 1, 5, '投标保证金的缴纳上限和退还时限是怎么规定的？', 2, '[{"source":"青岚市政务算力云平台一期建设_招标文件.pdf","page":2}]', 124, 1105, 0, 0, 1260, 148, 0.8120, 'ok', '2026-11-16 09:42:18'),
  ('1a2b3c4d5e6f708192a3b4c5d6e7f804', 1, 5, '招标文件里有没有规定项目负责人的个人奖金分配方式？', 0, '[]', 48, 320, 1, 0, 410, 45, 0.1420, 'refused', '2026-11-16 09:45:03'),
  ('1a2b3c4d5e6f708192a3b4c5d6e7f805', 2, 5, '医院双活核心交换机割接允许的业务中断时间和RPO指标是多少？', 3, '[{"source":"青岚第一人民医院核心网络与影像集成项目_招标文件.pdf","page":4}]', 154, 1310, 0, 0, 1390, 176, 0.8750, 'ok', '2026-11-21 09:05:11');
