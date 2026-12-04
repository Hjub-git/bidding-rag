# Bidding Copilot · 面向政企复杂长文档的招投标智能清标与合规审查引擎

![Java](https://img.shields.io/badge/Java-17-165DFF?style=flat-square)
![Spring Boot](https://img.shields.io/badge/Spring%20Boot-3.2.12-165DFF?style=flat-square)
![FastAPI](https://img.shields.io/badge/FastAPI-Python%203.11-165DFF?style=flat-square)
![Vue](https://img.shields.io/badge/Vue-2.7.16%20%2B%20Element%20UI-165DFF?style=flat-square)
![MySQL](https://img.shields.io/badge/MySQL-8.4-165DFF?style=flat-square)
![Qdrant](https://img.shields.io/badge/Vector%20Store-Qdrant%201.13.4-165DFF?style=flat-square)
![License](https://img.shields.io/badge/License-MIT-00B42A?style=flat-square)

> **产品定位**：面向政企采购、信息化建设、医疗设备、能源基建与工程服务等复杂长标书场景的 **智能清标与合规审查引擎**（非电子招投标交易平台）。  
> **系统边界声明**：依据《电子招标投标办法》，开标前的投标文件加密封存、CA 数字证书签章解密与评标专家随机抽取属于前置公共资源交易平台职责；**Bidding Copilot 聚焦开标解密后的核心高价值环节——智能清标排雷、废标红线核查、围标串标预警与辅助评标**。

---

## 1. 为什么需要 Bidding Copilot？（业务痛点与 4 大核心场景）

### 传统人工清标的真实痛点
在政企集中采购与大型工程招投标中，一份招标文件动辄上百页，单标段常有 3~10 家投标人同时递交数百页技术标书与上百行分项报价表。传统“人工 Ctrl+F + Excel 核对”面临四大难题：
1. **隐蔽废标红线易“漏杀”**：招标文件中的 `★` 号实质性条款与散落在投标文件附录/参数表中的响应存在跨单位换算（如 `100kW` vs `85000W`、`2TB` vs `1024GB`、`2小时` vs `180分钟`）或同义表述鸿沟，人工易疲惫漏判，规则脚本则容易因出现“响应”字样而误放行。
2. **多表跨页检索查证效率低**：复杂标书充斥跨页合并表格与扫描件 PDF，传统全文搜索无法还原表格行列关系，评标专家需要反复翻页核对原文依据。
3. **围标串标人眼难察觉**：多份投标书表面格式不同，但隐藏着文档创建者/时间戳同源、剔除招标公共模板后的独创段落大面积雷同、或分项报价单价按固定系数等比例乘算（标准差趋零）等隐蔽协同痕迹。
4. **评标过程与报告整合繁琐**：清标偏离、串标风险、多专家独立打分与最终《综合评审报告》往往割裂在多个表格和 Word 文档中，手工整理耗时且难以审计溯源。

### 4 大核心业务场景与价值
| 场景 | 解决什么问题 | 系统核心能力 |
|---|---|---|
| **1. 原文框选秒级查证** | 翻百页标书找条款、跨页表格列错位 | 基于混合检索 + PDF Canvas 归一化 `bbox` 坐标高亮，问答每条结论均附 `[S1]`…`[S6]` 引用角标，点击直达原文页高亮框选位置 |
| **2. 废标红线 Agent 排雷** | 跨单位数值暗降、资质缺漏、超最高限价与含“响应”减配陷阱 | **确定性规则 + 快慢双路径合规 Agent**：按 `doc_type='TENDER'/'BID'` 精确隔离招标与投标文档防自比对，常见条款毫秒级快路径裁决，疑难条款交由多步工具 Agent 深审，输出带双向页码与推理轨迹的偏离表；同步校核最高投标限价 `budget_limit` 超限自动废标 |
| **3. 文本 + 分项报价双维度串标预警** | 照搬招标模板误报、暗中按比例协同调价 | 先剔除招标公共模板再做 `4-gram Shingling + 64维 MinHash/LSH` 段落对照；同步解析 Excel 分项报价清单，统计检验各品目单价比例标准差 |
| **4. 辅助评标与报告一键导出** | 专家横向干扰、废标误入打分、汇总耗时 | 依据《招标投标法》第 40 条由独立 `expert` 角色按 `tender_experts` 抽签指派隔离打分，自动剔除初审废标单位并执行 `≥5` 人极值剔除汇总；专家正式汇总分自动回流综合评审报告（区分 `EXPERT_CONSENSUS` 与 `AI_DRAFT` 试算初稿），支持一键导出 Word 综合评审报告 |

---

## 2. 真实在线 DeepSeek A/B 实测表现（`compliance_20`）

为验证智能清标引擎在真实隐蔽风险下的防误放行能力，项目构建了评测集 `eval/golden/compliance_20.json`（样本量 `N=20`，含 **15 个废标正例** 与 5 个非废标样本；构造方式为：**基于真实标书条款人工注入隐蔽偏离、跨单位减配、资质缺漏与“响应”字样陷阱**，涵盖 5 类典型场景：5 跨单位数值负偏离 + 4 `★` 资质缺漏 + 4 含“响应”减配陷阱 + 4 首轮 Top-1 易漏隐蔽响应 + 3 真实合规/正偏离）。

以下为调用 **真实在线 DeepSeek API（`deepseek-chat`）** 的三组对照实测结果（由 `python eval/compliance_benchmark.py --mode live` 生成，原始输出位于本地 `eval/runs/compliance_benchmark_live.json`）：

| 评测实验组 | 废标召回率 | 废标精确率 | 误放行率（危险） | 人工复核率 | Agent 接管率 | 平均工具调用 | P95 延迟 | 单套 20 条实测成本 |
|---|---|---|---|---|---|---|---|---|
| `legacy_baseline`（改造前规则基线） | 46.7% (7/15) | 100.0% (7/7) | **53.3% (8/15)** | 0.0% (0/20) | 0.0% (0/20) | 0.00 | 3.22 ms | ¥0.0000 |
| `fixed_pipeline`（防放行 + 检索门槛，关 Agent） | 86.7% (13/15) | 100.0% (13/13) | **0.0% (0/15)** | 20.0% (4/20) | 0.0% (0/20) | 0.00 | 1741.12 ms | ¥0.0046 (1,389 tokens) |
| `pipeline_plus_agent`（**快慢双路径真 Agent**） | **100.0% (15/15)** | **100.0% (15/15)** | **0.0% (0/15)** | 0.0% (0/20) | **20.0% (4/20)** | **0.95 次**（共 19 次） | **5511.35 ms** | **¥0.0613** (22,741 tokens) |

> **关键结论**：
> - 从改造前的 `46.7%` 召回、高达 `53.3%` 的危险误放行，提升至 **100.0% 废标召回、0.0% 误放行**；
> - 通过快慢双路径路由，**80% 条款在快路径低成本完成**，仅 **20%（4/20）疑难条款触发 Agent 多步取证**，在保证全召回的同时将 20 条全量审查成本控制在 **¥0.0613**。

---

## 3. 架构设计：单一业务网关 + 四端协同工作台

系统采用 **Nginx → Spring Boot 3.2 业务网关 → FastAPI AI 引擎** 的三层隔离架构。浏览器仅持用户 JWT 访问 `/api/*`，永远无法直连 `rag-service:8000`；Spring Boot 完成 RBAC 权限、项目/投标归属校验与三线程池隔离后，再携带 `X-Internal-Token` 代理调用 Python AI 引擎。

```mermaid
flowchart LR
    U["浏览器 · Vue 2.7 + Element UI（政企浅色 B 端两级架构）<br/>48px 顶栏 · /projects 标段台账 · /projects/:tenderId 纵向5步工作台<br/>/governance 治理监控 · 独立评标室 · Canvas bbox 原文高亮"]
    NGX["Nginx 网关 (:80)<br/>静态资源 + /api/* 反向代理<br/>SSE 关缓冲 / 屏蔽 /actuator"]

    subgraph JAVA["Spring Boot 3.2 业务网关 (:8080 · Java 17)"]
        SEC["JWT + Redis 黑名单/防爆破<br/>RBAC (仅 tender/expert/admin) + IDOR 校验"]
        GOV["AI 治理网关<br/>Redis+Lua 双维令牌桶限流 (429)<br/>治理指标聚合 /api/governance/status"]
        POOLS["三线程池物理隔离<br/>ragProxyExecutor (SSE)<br/>ragIngestExecutor (入库)<br/>biddingTaskExecutor (重计算/扇出)"]
        BIZ["5 步清标工作台 / 报价清单 / 独立专家评标室<br/>BatchReview Redis Stream 扇出汇合<br/>AsyncTask DB 单一事实源"]
    end

    subgraph PY["FastAPI RAG 与审查引擎 (:8000 · 仅受 X-Internal-Token 保护)"]
        PARSE["复杂版面解析 + RapidOCR ONNX<br/>DOCX 网格 / PDF 跨页表头 / Excel 分项报价"]
        RET["混合检索引擎 (Qdrant / Chroma)<br/>bge-small-zh-v1.5 + Sparse/BM25<br/>Weighted RRF · doc_version 原子切换"]
        ENG["审查与 AI 治理引擎<br/>doc_version 问答缓存 · DeepSeek 滑动窗口熔断器<br/>快慢双路径合规 Agent · 串标规则统计引擎"]
    end

    MYSQL[("MySQL 8.4<br/>业务/报价/AsyncTask/BatchReview")]
    REDIS[("Redis 7.4<br/>黑名单/防爆破/Lua限流<br/>Stream 编排 & QA 缓存")]
    VEC[("Qdrant 1.13.4 (默认)<br/>或 Chroma 1.5.9 (本地离线)")]
    LLM["DeepSeek API<br/>deepseek-chat"]
    OBS["Prometheus + Grafana<br/>15 面板业务与运行时监控"]

    U -->|"HTTP + JWT"| NGX
    NGX -->|"全部 /api/*"| SEC
    SEC --> GOV
    GOV --> BIZ
    GOV --> POOLS
    BIZ --> MYSQL
    SEC --> REDIS
    GOV --> REDIS
    BIZ -->|"Stream / DLQ"| REDIS
    POOLS -->|"X-Internal-Token"| PARSE
    POOLS -->|"X-Internal-Token"| ENG
    PARSE --> RET
    ENG --> RET
    ENG -.->|"REDIS_URL (可选)"| REDIS
    RET --> VEC
    ENG -->|"受限上下文 + 熔断保护"| LLM
    JAVA -.->|"/actuator/prometheus"| OBS
    PY -.->|"/metrics"| OBS
```

### 核心工程落地亮点
1. **复杂标书解析与安全防护**（`rag-service/app/parsers/document_parser.py`）：
   - DOCX 解析 OOXML `gridSpan`/`vMerge` 还原合并单元格真实二维网格，同步抽取页眉、页脚与文本框；
   - PDF 支持跨页表格自动继承表头、双轨 OCR 分流（原生文本直接抽取，扫描/低文本页自动回退 RapidOCR ONNX）及归一化 `bbox` 坐标；
   - Excel 分项报价解析器（`parse_quotation_excel`）自动跳过顶部合并横幅标题行，校验必需列并清洗货币符号，落库 `bids.quotation_items_json`；
   - 解析前强制 Zip Bomb 校验（解压上限 `200MB`、压缩比上限 `100`）与 PDF 页数上限（`1000` 页）。
2. **快慢双路径合规审查 Agent 与 4 项工程硬约束**（`rag-service/app/agents/compliance_review_agent.py`、`rag-service/app/agents/tools.py`）：
   - **架构分工**：确定性规则引擎内置功率/金额/存储/时间跨单位换算，拦截句首编号误读、弹性不确定工期与“响应”陷阱；仅低置信、首轮未命中（`< 0.15`）或存疑 `★` 条款转由 `ComplianceReviewAgent`（`plan → act → check → finalize` 显式状态机，支持同义词二次检索 `search_bid_doc`、邻块扩展 `read_neighbors`、数值核验 `compare_quantity`）接管；
   - **4 项工程硬约束**：① `ToolContext` 强注入 `tender_id`/`bid_doc_id`，LLM 无法伪造租户参数；② **Citation Grounding Guard** 校验 `evidence_chunk_ids` 必须全量来自已登记 `seen_chunk_ids` 白名单，否则降级 `NEEDS_REVIEW` + `evidence_ungrounded=True`；③ `max_steps=4`、`max_tokens=4000`、`timeout=25.0s` 熔断降级；④ 完整 `agent_trace` 经 Java 透传至前端 `frontend/src/views/bid/AgentTraceTimeline.vue` 逐帧回放。
3. **围标串标规则与统计检索引擎**（`rag-service/app/services/collusion_agent.py`）：
   - 自动拉取招标主文档执行 **公共模板剔除（Template Stripping）**；
   - `4-gram Shingling + 64维 MinHash/LSH`（16 bands × 4 rows）召回后精确 Jaccard 复核，按残余独创 shingle 覆盖率与命中段数综合定级（单段偶发雷同最高仅判 `LOW`）；
   - 结合 Excel 分项报价单价比例标准差（$\sigma < 0.008$ 预警系数乘算作价）与文档元数据同源校验；跨容器通过 `bid_doc_id` 从向量库取块，剥离前端任意路径参数防文件读取漏洞。
4. **政企浅色 B 端两级架构与 5 步法定清标工作台**（`frontend/src/layouts/AppShell.vue`、`ProjectLedger.vue`、`ReviewWorkbench.vue`、`SystemGovernance.vue`）：
   - **封闭评审边界与现代浅色视觉**：下线公开招标大厅、注册页（`/register`）、留言板（`messages`/`replies`）与匿名 `GET /api/tenders/**`，后端登录强拦截 `manufacturer` 角色，仅开放 `tender`/`expert`/`admin` 三类封闭评审端角色，并按 `tender_experts` 抽签指派隔离评标专家视野；全站采用 **全浅色纯平画布**（`#F5F7FA` + `#FFFFFF` + `#165DFF`、零渐变、零 `v-html`、现代系统无衬线字体栈 + `tabular-nums` 等宽数字对齐）；
   - **两级信息架构**：
     - **48px 纯白全局顶栏**（`AppShell.vue`）：承载 `标段台账`、`标前合规自查`（仅 `tender`/`admin` 可见，支持直达当前标段或选标段打开 `TenderDocGenModal`）、`系统治理监控`（仅 `admin` 可见）及用户菜单；
     - **一级页 `/projects`**（`ProjectLedger.vue`）：标段台账中心，提供 KPI 统计卡、状态 Tab、多条件筛选、分页、`bid_count < 3` 法定流标预警与标段建档；
     - **二级页 `/projects/:tenderId`**（`ReviewWorkbench.vue`）：顶部面包屑支持快速切标段，主体为 **左侧 `192px` 浅灰纵向 5 步导航 + 右侧全宽画布**（保留 `/workbench` 兼容重定向）：① 建档与解密标书导入（紧凑横向上传条 + `<3` 家步骤锁与演示模式解锁）→ ② 围标串标初筛 → ③ 初步评审（可折叠单行批量编排条 + Master-Detail 左列表右偏离表画布）→ ④ 详细评审与独立专家评标室（`/projects/:tenderId/expert-room`，自动剔除废标、组长极值删除线矩阵并区分 `EXPERT_CONSENSUS` 与 `AI_DRAFT`）→ ⑤ 评标报告审定与归档（顶部权威定稿横幅 + Word 导出）；
     - **独立治理页 `/governance`**（`SystemGovernance.vue`，仅 `admin`）：实时展示双维限流器、LLM 熔断器、语义问答缓存与 Python RAG 健康态；
   - **前端原文溯源与安全**：全局零 `v-html`，`pdfjs-dist` Canvas 渲染原文页并叠加 `bbox` 半透明高亮框；SSE 客户端断连主动取消上游请求并落审计表；投标文件绑定引用由 `BidDocumentRef.java` 编解码为 `doc:<docId>:<fileName>`，配合 `tender_documents.doc_type`（`'TENDER'`/`'BID'`）与 `bid_id` 实现文档精确隔离。
5. **高并发批量审查编排（扇出 / 汇合 + 死信重试）**（`backend/src/main/java/com/bidding/controller/BatchReviewController.java`、`BatchReviewOrchestratorService.java`、`BatchReviewStreamDispatcher.java`、`SchedulingConfig.java`）：
   - **Redis Stream 扇出与 DB 单一事实源**：将全标段多份投标的合规检查拆分为 `batch_review_jobs` + `batch_review_items`（`database/11_batch_review_orchestration.sql`），通过 Redis Stream（`XADD`/`XREADGROUP`/`XACK`/`XAUTOCLAIM`/DLQ `bidding:stream:batch_review:dlq`）并行消费，未启用 Redis 时无缝降级有界内存队列 + `biddingTaskExecutor`；
   - **并发防重与汇合 CAS**：执行前通过条件更新 `claimItemConditionally` 原子认领防重复消费；全部子任务落终态后由 `markConvergingConditionally` CAS 抢占，全集群仅触发 1 次全标段围标串标排查；配合 `SchedulingConfig.java`（`@Scheduled`）+ `XAUTOCLAIM` 心跳超时僵尸接管与 `POST /api/batch-reviews/{jobId}/items/{itemId}/retry` 死信手动重试。
6. **AI 调用高可用治理闭环（限流 + 熔断 + 缓存）**（`backend/src/main/java/com/bidding/controller/AiGovernanceController.java`、`AiGovernanceService.java`、`backend/src/main/resources/lua/token_bucket.lua`、`rag-service/app/core/circuit_breaker.py`、`rag-service/app/services/qa_cache.py`）：
   - **Redis + Lua 原子令牌桶双维度限流**：在问答与合规检查入口按「每用户 30 次/分 + 每项目 60 次/分」执行原子扣减（未启 Redis 时降级线程安全内存令牌桶），超限即返回 HTTP `429`；
   - **DeepSeek 滑动窗口熔断降级**：`LLMCircuitBreaker` 实现 `CLOSED → OPEN → HALF_OPEN` 状态机（默认最近 10 次窗口失败 `>=3` 且失败率 `>=50%` 跳闸，冷却 `30s`），熔断开启时合规审查自动回退确定性规则快路径并标记 `NEEDS_REVIEW`，同时更新 Prometheus 指标；
   - **`doc_version` 一致性问答缓存与治理看板**：`QACache` 按 `qa:v1:{tender_id}:{doc_version}:{sha256(norm_q)[:24]}` 缓存问答响应（Redis TTL 1800s 优先 + 本地有界 LRU 500 条降级），文档重入库变更 `doc_version` 自动失效旧缓存；Python `/api/governance/metrics` 与 Java `/api/governance/status` 聚合输出至 `/governance` 监控中心。
7. **Flyway 版本化迁移与 `NEEDS_REVIEW` 人工裁决闭环**：
   - **Flyway 版本化演进替代单次初始化**：引入 `V1__baseline_schema.sql` 与 `V2__compliance_manual_review_audit.sql`（`flyway.baseline-on-migrate=true, baseline-version=1`），使已有 `docker-entrypoint-initdb.d` 初始化库与全新空库均可平滑自动升级，不再受限于单次初始化脚本无法演进的问题；配套 `ConcurrencyAndMigrationIT`（支持 Testcontainers MySQL 8.4 与本地隔离库 `bidding_system_it`）实测验证 20 线程并发幂等提交、终态防倒退、僵尸租约回收与乐观锁冲突；
   - **`NEEDS_REVIEW` 人工裁决与审计留痕**：开放 `PATCH /api/bids/{bidId}/compliance-items/decision` 与 `GET /api/bids/{bidId}/compliance-audits`（`BidComplianceController.java` / `BidComplianceService.java` / `BidComplianceModal.vue`），基于 `bid_compliance_reports.version` 乐观锁防并发覆盖（版本过期即返回 `409 Conflict`），裁决结果同步写入 `bid_compliance_review_audits` 不可篡改审计表。
8. **运维可观测告警、灾备演练与 CI/E2E 自动化防线**：
   - **Prometheus 7 条业务告警与规则单测**：在 `monitoring/prometheus/alerts.yml` 配置服务存活、僵尸租约回收激增、批量审查死信积压、LLM 熔断开启/降级率过高、RAG TTFT P95 超限及文档入库失败率告警，并通过 `monitoring/prometheus/alerts_test.yml`（`promtool test rules`）覆盖正负用例验证；
   - **全量一键备份还原与三项校验**：提供跨平台 `scripts/backup.ps1` / `scripts/backup.sh` 与 `scripts/restore.ps1` / `scripts/restore.sh`（覆盖 MySQL `mysqldump`、Qdrant 快照/Chroma、上传文档与 `manifest.json`），还原时自动输出实测 RTO 与 RPO 说明，并执行「MySQL ready 文档数 vs 向量库」「逐标段 `doc_version` 一致性」「可选 `/api/rag/chat` 实时问答」三项校验；
   - **GitHub Actions CI + 确定性 Fake-LLM E2E**：配置 `.github/workflows/ci.yml`（后端单测 + Testcontainers 集成测试、Python RAG + Fake-LLM 单测、Node 22 前端 Lint/Build、`promtool` 规则校验）与 `.github/workflows/e2e.yml`（基于 `docker-compose.e2e.yml` + `tests/e2e/fake_llm_server.py` 仅在付费 LLM 边界做确定性 Stub，其余组件全真实拉起跑通 `tests/e2e/test_e2e_smoke.py`）。

---

## 4. 关键工程决策、已知边界与演进规划

在项目迭代中，系统依据实测数据推进核心取舍并持续保持边界透明：

1. **否决 CPU Reranker 默认开启（统计实测驱动）**：
   - 在 `seed_80`（可答集 `n=70`）纯 CPU 环境下，开启 `BAAI/bge-reranker-base` 单次耗时增加约 **1.9s**，Hit@5 与关闭前仅差 **3 题（68.6% vs 72.9%）**，在 `n=70` 下无统计显著收益。因此默认关闭（`RAG_RERANK_ENABLED=false`），同时保留 `RAG_RERANK_API_URL` 远程 GPU `/rerank` 接口与超时自动降级机制。
2. **修复合规引擎“含响应/长度默认放行”缺陷**：
   - 早期规则流水线遇到“响应”字样或长度达标即判 `COMPLIANT`，导致隐蔽减配测试中误放行率高达 **53.3% (8/15)**。现已废除兜底放行，引入 `COMPLIANCE_RETRIEVAL_MIN_SCORE=0.15` 检索门槛、弹性工期不确定识别与 `NEEDS_REVIEW` 人工复核态（严禁进入自动废标列表），再结合快慢双路径 Agent 将在线召回提升至 **100.0% (15/15)**、误放行降至 **0.0%**。
3. **修复异步长任务终态倒退与并发竞态**：
   - 以 MySQL `async_tasks` 为单一事实源：`AsyncTaskMapper` 通过条件 `UPDATE`（仅非终态允许推进且进度单调递增）防止终态覆盖与进度倒退；配合 `lease_until` 僵尸回收与生成列 `active_idempotency_key` 唯一索引（活跃期强互斥，终态自动释放），并在 `DuplicateKeyException` 冲突回查时兜底 `findLatestByIdempotencyKey` 防止极速完结竞态返回 500。
4. **收敛为两级浅色 B 端清标架构**：
   - 下线“公开竞标大厅 / 注册 / 留言板 / 投标人端”外壳，严格对齐《电子招标投标办法》开标后封闭清标定位，收敛为 48px 顶栏 + `/projects` 标段台账 + `/projects/:tenderId` 纵向 5 步工作台 + `/governance` 独立治理页。
5. **已知边界与后续演进（Known Limitations & Roadmap）**：
   - **并发压测说明**：`eval/bench_concurrency.py` 已跑通 `--mode dryrun`（3 并发 6 请求，错误率 `0.00%`，TTFT P95 `46.59 ms`，E2E P95 `111.34 ms`），并已通过 8 容器 Docker Compose 全栈 E2E 冒烟与 5 线程并发幂等实测；面向高并发长稳压测可使用预置脚本在已部署集群执行：
     ```bash
     python eval/bench_concurrency.py --mode live --base-url http://127.0.0.1:8000 --concurrency 3
     locust -f eval/locustfile.py --host http://127.0.0.1:8080
     ```
   - **后续生产演进项**：① 专家签署对接政企 CA 国密 SM2/SM3 验签与时间戳；② 本地标书存储卷迁移至 S3/MinIO 对象存储以支持多节点无状态水平扩展。

---

## 5. 快速开始

### 5.1 Docker Compose 一键编排（推荐）
```bash
cp .env.example .env
# 编辑 .env，填入 DEEPSEEK_API_KEY、JWT_SECRET(>=32位)、RAG_INTERNAL_TOKEN(>=16位) 及数据库/Redis 密码
docker compose up -d --build
```
- **Web 入口与 API 网关**：`http://localhost`（默认 `WEB_PORT=80`；封闭评审端演示账号：`admin / admin123`、`tender01 / 123456`、`expert01 / 123456`，登录后直达 **标段台账中心 `/projects`**；后端强拦截 `manufacturer` 登录，关闭 `/register` 与匿名 `GET /api/tenders/**`）
- **Grafana 监控大屏**：`http://localhost:3000`（预置 `bidding-rag-overview` 15 面板大屏）
- **MySQL 8.4 初始化与 Flyway 版本化迁移**：全新 `mysql` 容器按 `database/schema.sql`（挂载为 `01_schema.sql`）→ `02_rag_tables.sql` → `04`~`11` → `database/12_business_alignment.sql` → `database/seed.sql`（挂载为 `13_seed.sql`）初始化；Spring Boot 后端启动时自动启用 Flyway（`V1__baseline_schema.sql`、`V2__compliance_manual_review_audit.sql`，`baseline-on-migrate=true, baseline-version=1`），平滑接管存量库并支持后续版本化增量演进。
- **向量库默认后端**：`rag-service/app/core/config.py` 与 `docker-compose.yml` 均已默认配置 `VECTOR_STORE=qdrant`（本地无 Qdrant 实例做离线测试时，可设 `VECTOR_STORE=chroma`）。
- **本机开发启动、示范数据与灾备演练**：
  - Windows 本机开发可运行 `scripts/start-all.ps1`（或根目录 `start-all.bat`），脚本会自动探测 JDK 17+（停止请用 `scripts/stop-all.ps1` 或 `stop-all.bat`）；
  - 使用 `scripts/seed-demo.ps1` + `scripts/generate_demo_files.py` 一键重建并导入架空示范数据（覆盖 3 个示范标段与 5 家虚构企业，共 21 份 PDF/DOCX/XLSX）：
    - `scripts/seed-demo.ps1 -ResetDb`：按序重建 `bidding_system` 本地演示库（自动清理含 `bid_compliance_review_audits` 与 `flyway_schema_history` 在内的旧扩展表）并导入 `database/seed.sql`（需配置 `$env:DB_PASSWORD`）；
    - `scripts/seed-demo.ps1 -Yes`：生成 21 份示范标书与报价表并经由 Java 网关上传入库；
  - 灾备脚本：`scripts/backup.ps1` / `scripts/backup.sh` 与 `scripts/restore.ps1` / `scripts/restore.sh` 支持一键全量备份与还原演练（输出实测 RTO 与三项一致性校验）。

### 5.2 本地开发与全量回归验证
> 前端已升级至 **Vue 2.7.16 + Vue CLI 5.0.8（Webpack 5）**，**Node 18+ 直接执行 `npm install && npm run build`，无需设置 `--openssl-legacy-provider`**。

```powershell
# 1. Python RAG 单测（离线模式防 HuggingFace 联网探测超时）
$env:HF_HUB_OFFLINE = "1"; $env:TRANSFORMERS_OFFLINE = "1"; $env:VECTOR_STORE = "chroma"
cd rag-service
python -m pytest -q

# 2. 端到端评测、seed_80 归因与并发压测框架自检
cd ..
python eval/e2e_eval.py --mode offline
python eval/analyze_misses.py
python eval/bench_concurrency.py --mode dryrun
# 若需运行真实 DeepSeek 在线合规 A/B（会消耗 API 额度）：
# python eval/compliance_benchmark.py --mode live --out eval/runs/compliance_benchmark_live.json

# 3. Java 后端单测与真 MySQL 并发集成测试（JDK 17 + Maven 3.9+）
cd backend
mvn test package
# 真 MySQL 集成测试（不传 IT_MYSQL_PASSWORD 则自动使用 Testcontainers MySQL 8.4）
mvn test -Dgroups=integration -Dtest=ConcurrencyAndMigrationIT

# 4. Fake-LLM Stub 单测与全栈 Docker Compose E2E 冒烟（仓库根目录）
cd ..
python -m pytest tests/e2e/test_fake_llm_stub.py -q
docker compose -f docker-compose.yml -f docker-compose.e2e.yml up -d --build
# 就绪后执行：
python -m pytest tests/e2e/test_e2e_smoke.py -v

# 5. 前端 Lint 与生产构建（Node 18+ 原生支持，无需 --openssl-legacy-provider）
cd frontend
npm install
npm run lint && npm run build
```

最近一次全量回归实测结果：
- **Python 单测**：`116 passed`（12 个测试文件）+ Fake-LLM Stub 单测 `5 passed` + `py_compile eval/locustfile.py` 通过
- **Java 单测与打包**：`138 passed`（`Tests run: 138, Failures: 0, Errors: 0, Skipped: 0`，19 个单元测试类），`mvn test package` 成功构建 `backend/target/bidding-backend-1.0.0.jar`
- **Java 真 MySQL 集成测试（`ConcurrencyAndMigrationIT`）**：Testcontainers `mysql:8.4` 实测 `4 passed`（`Tests run: 4, Failures: 0, Errors: 0, Skipped: 0`）
- **全栈 Docker Compose E2E 冒烟（`tests/e2e/test_e2e_smoke.py`）**：`4 passed`（SSE 问答 + `NEEDS_REVIEW` 人工裁决与审计 + 串标 + 评标导出 `.docx` + 跨租户/非组长 403 + 并发异步幂等）
- **Prometheus 规则与灾备实演**：`promtool` `check config / check rules / test rules` **3/3 SUCCESS**；Docker `backup.ps1` / `restore.ps1` 三项一致性校验全部通过，实测 **RTO = `11.14s`**
- **端到端离线评测**：`faithfulness_mean=1.0`, `citation_precision_mean=1.0`, `refusal.f1=1.0`, `compliance.f1=1.0`, `disqualification_accuracy=1.0`
- **`seed_80` 检索归因**：`Context Recall@5=72.9% (51/70)`, `Context Recall@10=82.9% (58/70)`, `Mean ECR@10=0.8642`（19 题 `Miss@5` 主归因：`colloquial=11`, `chunk_boundary=5`, `table=2`, `neighbor=1`）
- **前端 Lint 与构建**：`No lint errors found!` + `DONE Build complete.`（`linear-gradient`/`radial-gradient` 0 处、`v-html` 0 处、`console.error`/`console.warn` 0 处、裸 `monospace` 0 处）

---

## 6. 核心目录与延伸文档

以下路径均已与当前磁盘目录逐项核对（仅列核心工程模块与入口）：

```text
bidding-rag/
├── .github/workflows/                # CI 与全栈 E2E 自动化流水线
│   ├── ci.yml                                          # Java 单测+Testcontainers / Python / Node 22 / promtool
│   └── e2e.yml                                         # Docker Compose + Fake-LLM 全栈冒烟流水线
├── backend/                          # Spring Boot 3.2 (Java 17) 单一业务网关
│   ├── pom.xml / Dockerfile
│   └── src/
│       ├── main/
│       │   ├── java/com/bidding/
│       │   │   ├── common/BidDocumentRef.java          # 投标文档 doc:<docId>:<fileName> 绑定编解码
│       │   │   ├── config/SchedulingConfig.java        # 定时回收/超时调度配置（隔离 @WebMvcTest）
│       │   │   ├── controller/
│       │   │   │   ├── AiGovernanceController.java     # 治理聚合端点 /api/governance/status
│       │   │   │   ├── BatchReviewController.java      # 批量审查扇出/查询/死信重试接口
│       │   │   │   └── BidComplianceController.java    # 合规审查、NEEDS_REVIEW 人工裁决与审计接口
│       │   │   ├── dto/ComplianceItemDecisionRequest.java
│       │   │   ├── entity/ (BidComplianceReviewAudit.java, BatchReviewJob.java, BatchReviewItem.java, TenderExpert.java, AsyncTask.java ...)
│       │   │   ├── mapper/ (BidComplianceReviewAuditMapper.java, BatchReviewJobMapper.java, BatchReviewItemMapper.java, TenderExpertMapper.java ...)
│       │   │   └── service/ (BidComplianceService.java, AiGovernanceService.java, BatchReviewOrchestratorService.java, BatchReviewStreamDispatcher.java ...)
│       │   └── resources/
│       │       ├── db/migration/
│       │       │   ├── V1__baseline_schema.sql         # Flyway 基线 17 张业务表
│       │       │   └── V2__compliance_manual_review_audit.sql  # 乐观锁 version + 人工裁决审计表
│       │       └── lua/token_bucket.lua                # Redis 原子双维令牌桶 Lua 脚本
│       └── test/
│           ├── java/com/bidding/integration/
│           │   └── ConcurrencyAndMigrationIT.java      # 真 MySQL 8.4 并发幂等/乐观锁/Flyway 集成测试
│           └── resources/
│               └── docker-java.properties              # Docker Engine 29+ API 版本兼容配置
├── rag-service/                      # FastAPI AI 解析、检索与审查引擎
│   ├── requirements.txt / Dockerfile
│   └── app/
│       ├── main.py                                     # FastAPI 入口、X-Internal-Token 保护与 lifespan
│       ├── agents/
│       │   ├── compliance_review_agent.py              # 快慢双路径合规 Agent 状态机
│       │   └── tools.py                                # ToolContext 强注入与 Citation Grounding Guard
│       ├── core/
│       │   ├── circuit_breaker.py                      # DeepSeek 滑动窗口熔断器
│       │   ├── config.py / llm_utils.py / metrics.py
│       ├── parsers/document_parser.py                  # DOCX 网格 / PDF 跨页表头与 OCR / Excel 报价解析
│       ├── services/
│       │   ├── qa_cache.py                             # doc_version 一致性问答缓存 (Redis + LRU)
│       │   ├── compliance_agent.py / collusion_agent.py / evaluation_agent.py / rag_service.py / qa_service.py
│       └── storage/qdrant_store.py                     # Qdrant Dense+Sparse 混合检索存储
├── frontend/                         # Vue 2.7.16 + Element UI + Vue CLI 5 (Webpack 5)
│   ├── public/index.html / nginx.conf / vue.config.js
│   └── src/
│       ├── layouts/AppShell.vue                        # 48px 纯白全局顶栏与标前自查弹窗宿主
│       ├── router/index.js                             # 两级封闭路由守卫（/projects、/governance）
│       ├── styles/enterprise-theme.css                 # 政企浅色 B 端令牌与 tabular-nums 规范
│       ├── components/ (RagChatDrawer.vue, TenderDocGenModal.vue)
│       └── views/
│           ├── Login.vue
│           ├── projects/ProjectLedger.vue              # 一级页：标段台账中心（<3家流标预警）
│           ├── workbench/ReviewWorkbench.vue           # 二级页：192px 纵向 5 步法定清标工作台
│           ├── governance/SystemGovernance.vue         # 独立管理员页：AI 治理与监控中心
│           ├── bid/ (BidComplianceModal.vue, AgentTraceTimeline.vue)
│           ├── collusion/CollusionModal.vue
│           └── evaluation/ (EvaluationDashboard.vue, ExpertEvaluationRoom.vue)
├── database/                         # 13 份 MySQL 8.4 初始化脚本（容器首次建库）
│   ├── schema.sql                                      # 基础表结构（容器挂载 01_schema.sql）
│   ├── 02_rag_tables.sql                               # tender_documents / rag_qa_log
│   ├── 04_rag_v2_extensions.sql                        # RAG v2 扩展与 tender_analysis 表
│   ├── 05_tender_docgen_extensions.sql                 # 招标文件草稿表
│   ├── 06_bid_compliance.sql                           # bid_compliance_reports 偏离表报告
│   ├── 07_evaluation_reports.sql                       # tender_evaluation_reports / async_tasks
│   ├── 08_async_tasks.sql                              # async_tasks 租约与幂等加固
│   ├── 08_collusion_reports.sql                        # tender_collusion_reports 串标报告表
│   ├── 09_expert_evaluations.sql                       # expert_evaluations 专家独立打分表
│   ├── 10_bid_quotations.sql                           # bids 分项报价清单 JSON 扩展列
│   ├── 11_batch_review_orchestration.sql               # batch_review_jobs / batch_review_items 编排表
│   ├── 12_business_alignment.sql                       # 封闭评审对齐（tender_experts/doc_type/score_source 等）
│   └── seed.sql                                        # 100% 架空跨品类示范数据（容器挂载 13_seed.sql）
├── scripts/                          # 运维、灾备与示范数据脚本（根目录另含 start-all.bat / stop-all.bat）
│   ├── start-all.ps1 / stop-all.ps1
│   ├── backup.ps1 / backup.sh                          # MySQL + Qdrant/Chroma + 上传文件一键备份
│   ├── restore.ps1 / restore.sh                        # 还原 + RTO 计时 + 三项一致性校验
│   ├── repair-vector.ps1 / repair-vector.bat
│   ├── generate_demo_files.py                          # 生成 3 标段共 21 份架空示范 PDF/DOCX/XLSX
│   └── seed-demo.ps1                                   # 支持 -ResetDb 重建库与 -Yes 一键上传入库
├── tests/e2e/                        # 全栈 Docker Compose E2E 与 Fake-LLM 确定性 Stub
│   ├── fake_llm_server.py                              # 仅在付费 LLM 边界做确定性 Stub
│   ├── test_fake_llm_stub.py                           # Fake-LLM Stub 单元测试
│   └── test_e2e_smoke.py                               # 全栈 E2E 正向闭环 + 负向安全/并发幂等测试
├── eval/                             # 自动化评测、基准与压测套件
│   ├── gate.ps1 / run_eval.py / compare.py / matcher.py / _common.py
│   ├── compliance_benchmark.py                         # 合规三组在线 DeepSeek A/B 基准
│   ├── e2e_eval.py                                     # 端到端忠实度/引用精确度/拒答/合规评测
│   ├── analyze_misses.py                               # seed_80 Miss@5 量化归因脚本
│   ├── bench_concurrency.py / locustfile.py            # 并发上传 + SSE TTFT 压测与 Locust 脚本
│   ├── baseline_probe.py / eval_upgrade_benchmark.py / o2_rewrite_eval.py / phase0_empirical_eval.py
│   └── golden/ (compliance_20.json, seed_80.json)
├── monitoring/                       # Prometheus 采集、7 条业务告警与 Grafana 15 面板大屏预置
│   ├── prometheus/ (prometheus.yml, alerts.yml, alerts_test.yml)
│   └── grafana/provisioning/ (dashboards/bidding-rag-overview.json, datasources/prometheus-datasource.yml)
├── docker-compose.yml / docker-compose.e2e.yml
└── docs/                             # 延伸项目文档
    └── 设计说明.md
```

- 早期架构设计说明：[docs/设计说明.md](docs/设计说明.md)

## License

[MIT](LICENSE)
