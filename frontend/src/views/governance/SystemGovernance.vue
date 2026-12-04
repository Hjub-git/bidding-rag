<template>
  <div class="gov-page">
    <div class="gov-container">
      <!-- ── 页头与控制栏 ── -->
      <header class="gov-header">
        <div class="gov-title-group">
          <h1 class="gov-title">系统治理监控中心</h1>
          <p class="gov-subtitle">
            实时观测双维度令牌桶限流、DeepSeek LLM 滑动窗口熔断器、语义问答缓存及 Python RAG 服务健康状态
          </p>
        </div>

        <div class="gov-controls">
          <el-select
            v-model="selectedTenderId"
            size="small"
            clearable
            filterable
            placeholder="全局视角（可选定标段测算项目余量）"
            class="gov-tender-select"
            @change="fetchStatus"
          >
            <el-option
              v-for="item in tenderOptions"
              :key="item.id"
              :label="formatTenderOption(item)"
              :value="item.id"
            />
          </el-select>

          <el-select
            v-model="autoRefreshSec"
            size="small"
            class="gov-refresh-select"
            @change="setupAutoRefresh"
          >
            <el-option label="自动刷新：15 秒" :value="15" />
            <el-option label="自动刷新：30 秒" :value="30" />
            <el-option label="自动刷新：关闭" :value="0" />
          </el-select>

          <el-button
            type="primary"
            size="small"
            icon="el-icon-refresh"
            :loading="loading"
            @click="fetchStatus"
          >立即刷新</el-button>
        </div>
      </header>

      <div class="gov-meta-strip">
        <span class="gov-meta-item">
          <i class="el-icon-time"></i>
          最近刷新：<strong class="tabular-nums">{{ lastUpdatedAt || '尚未加载' }}</strong>
        </span>
        <span class="gov-meta-sep">｜</span>
        <span class="gov-meta-item">
          监控作用域：<strong>{{ selectedTenderLabel }}</strong>
        </span>
        <span v-if="errorMessage" class="gov-error-pill">
          <i class="el-icon-warning"></i> {{ errorMessage }}
        </span>
      </div>

      <!-- ── 4 大核心治理指标卡 ── -->
      <section v-loading="loading" class="gov-cards-grid">
        <!-- 1. 分布式/内存限流器 -->
        <div class="gov-card">
          <div class="gov-card-head">
            <span class="gov-card-title">分布式 / 内存限流器</span>
            <el-tag size="mini" :type="rateModeTagType">{{ rateLimiterInfo.modeLabel }}</el-tag>
          </div>
          <div class="gov-card-body">
            <div class="progress-block">
              <div class="progress-label-row">
                <span>个人维度配额</span>
                <span class="tabular-nums progress-num">
                  {{ rateLimiterInfo.userRemaining }} / {{ rateLimiterInfo.userCapacity }}
                </span>
              </div>
              <el-progress
                :percentage="rateLimiterInfo.userPercent"
                :stroke-width="8"
                :show-text="false"
                :color="progressColor(rateLimiterInfo.userPercent)"
              />
            </div>

            <div class="progress-block">
              <div class="progress-label-row">
                <span>{{ selectedTenderId ? '所选标段配额' : '标段维度默认配额' }}</span>
                <span class="tabular-nums progress-num">
                  {{ rateLimiterInfo.tenderRemaining }} / {{ rateLimiterInfo.tenderCapacity }}
                </span>
              </div>
              <el-progress
                :percentage="rateLimiterInfo.tenderPercent"
                :stroke-width="8"
                :show-text="false"
                :color="progressColor(rateLimiterInfo.tenderPercent)"
              />
            </div>

            <div class="gov-card-foot">
              限流算法：{{ rateLimiterInfo.mode === 'REDIS_LUA' ? 'Redis Lua 原子令牌桶' : 'JVM 本地线程安全令牌桶' }}
            </div>
          </div>
        </div>

        <!-- 2. DeepSeek LLM 熔断器 -->
        <div class="gov-card">
          <div class="gov-card-head">
            <span class="gov-card-title">DeepSeek LLM 熔断器</span>
            <span class="state-pill" :class="breakerStateClass">{{ breakerInfo.stateLabel }}</span>
          </div>
          <div class="gov-card-body">
            <div class="big-stat-row">
              <span class="big-stat-num tabular-nums">{{ breakerInfo.state }}</span>
              <span class="big-stat-sub tabular-nums">
                失败率 {{ breakerInfo.failureRateText }}
              </span>
            </div>
            <div class="mini-kv-grid">
              <div class="mini-kv">
                <span class="mini-k">窗口调用</span>
                <span class="mini-v tabular-nums">{{ breakerInfo.windowCallsText }}</span>
              </div>
              <div class="mini-kv">
                <span class="mini-k">累计跳闸</span>
                <span class="mini-v tabular-nums">{{ breakerInfo.tripCountText }}</span>
              </div>
              <div class="mini-kv">
                <span class="mini-k">快速降级</span>
                <span class="mini-v tabular-nums">{{ breakerInfo.fallbackCountText }}</span>
              </div>
              <div class="mini-kv">
                <span class="mini-k">阈值 / 冷却</span>
                <span class="mini-v tabular-nums">{{ breakerInfo.thresholdCooldownText }}</span>
              </div>
            </div>
          </div>
        </div>

        <!-- 3. 语义问答缓存 -->
        <div class="gov-card">
          <div class="gov-card-head">
            <span class="gov-card-title">语义问答缓存（QA Cache）</span>
            <el-tag size="mini" type="info">{{ cacheInfo.backendLabel }}</el-tag>
          </div>
          <div class="gov-card-body">
            <div class="big-stat-row">
              <span class="big-stat-num tabular-nums">{{ cacheInfo.hitRateText }}</span>
              <span class="big-stat-sub">累计命中率</span>
            </div>
            <div class="mini-kv-grid">
              <div class="mini-kv">
                <span class="mini-k">节省 Token</span>
                <span class="mini-v tabular-nums">{{ cacheInfo.tokensSavedText }}</span>
              </div>
              <div class="mini-kv">
                <span class="mini-k">估算省费</span>
                <span class="mini-v tabular-nums">{{ cacheInfo.costSavedText }}</span>
              </div>
              <div class="mini-kv">
                <span class="mini-k">命中 / 未命中</span>
                <span class="mini-v tabular-nums">{{ cacheInfo.hitsMissesText }}</span>
              </div>
              <div class="mini-kv">
                <span class="mini-k">当前条目数</span>
                <span class="mini-v tabular-nums">{{ cacheInfo.sizeText }}</span>
              </div>
            </div>
          </div>
        </div>

        <!-- 4. Python RAG 服务连通性 -->
        <div class="gov-card">
          <div class="gov-card-head">
            <span class="gov-card-title">Python RAG 服务连通性</span>
            <el-tag size="mini" :type="pythonReachable ? 'success' : 'danger'">
              {{ pythonReachable ? '在线正常' : '不可达' }}
            </el-tag>
          </div>
          <div class="gov-card-body">
            <div class="big-stat-row">
              <span
                class="big-stat-num"
                :class="pythonReachable ? 'text-success' : 'text-danger'"
              >
                {{ pythonReachable ? 'REACHABLE' : 'DEGRADED' }}
              </span>
            </div>
            <p class="reachability-desc">
              {{
                pythonReachable
                  ? 'Java 后端已成功通过 X-Internal-Token 鉴权并拉取 FastAPI RAG 服务实时运行指标。'
                  : 'Java 后端无法连接 FastAPI RAG 引擎或响应异常，已触发安全降级返回状态快照。'
              }}
            </p>
            <div class="gov-card-foot">
              采集接口：<span class="tabular-nums">GET /api/governance/status</span>
            </div>
          </div>
        </div>
      </section>

      <!-- ── 结构化治理明细表 ── -->
      <section class="gov-section-card">
        <div class="section-head">
          <h2>治理指标结构化明细</h2>
          <span class="section-hint">字段与后端 /api/governance/status 实时同步</span>
        </div>
        <el-table
          :data="detailTableRows"
          size="small"
          border
          stripe
          empty-text="暂无治理明细数据"
        >
          <el-table-column prop="module" label="治理模块" width="170" />
          <el-table-column prop="metric" label="指标名称" width="210" />
          <el-table-column prop="key" label="JSON 字段路径" width="240">
            <template slot-scope="scope">
              <code class="mono-code">{{ scope.row.key }}</code>
            </template>
          </el-table-column>
          <el-table-column prop="value" label="当前值" width="180">
            <template slot-scope="scope">
              <span class="tabular-nums detail-val">{{ scope.row.value }}</span>
            </template>
          </el-table-column>
          <el-table-column prop="note" label="运行说明" min-width="240" />
        </el-table>
      </section>

      <!-- ── Prometheus 7 条核心告警规则参考矩阵 ── -->
      <section class="gov-section-card">
        <div class="section-head">
          <h2>Prometheus 核心告警规则矩阵（7 项）</h2>
          <span class="section-hint">对齐 monitoring/prometheus/alerts.yml 生产告警基线</span>
        </div>
        <el-table
          :data="alertRules"
          size="small"
          border
          stripe
        >
          <el-table-column prop="name" label="告警规则名称" width="240">
            <template slot-scope="scope">
              <code class="mono-code">{{ scope.row.name }}</code>
            </template>
          </el-table-column>
          <el-table-column label="级别" width="100" align="center">
            <template slot-scope="scope">
              <el-tag
                size="mini"
                :type="scope.row.severity === 'critical' ? 'danger' : 'warning'"
              >{{ scope.row.severity }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column prop="forWindow" label="持续窗口" width="95" align="center">
            <template slot-scope="scope">
              <span class="tabular-nums">{{ scope.row.forWindow }}</span>
            </template>
          </el-table-column>
          <el-table-column prop="expr" label="触发条件表达式" min-width="290">
            <template slot-scope="scope">
              <code class="mono-code">{{ scope.row.expr }}</code>
            </template>
          </el-table-column>
          <el-table-column prop="summary" label="告警摘要与处置提示" min-width="250" />
        </el-table>
      </section>

      <!-- ── 可折叠只读原始 JSON ── -->
      <section class="gov-section-card">
        <div
          class="section-head is-clickable"
          @click="rawExpanded = !rawExpanded"
        >
          <div class="raw-toggle-left">
            <i :class="rawExpanded ? 'el-icon-arrow-down' : 'el-icon-arrow-right'"></i>
            <h2>原始治理响应报文（只读 JSON）</h2>
          </div>
          <span class="section-hint">{{ rawExpanded ? '点击收起' : '点击展开查看原始响应' }}</span>
        </div>
        <pre v-show="rawExpanded" class="gov-raw-json">{{ formattedGovJson }}</pre>
      </section>
    </div>
  </div>
</template>

<script>
import { governanceApi, tenderApi } from '../../services/api'

const PROMETHEUS_ALERT_RULES = [
  {
    name: 'BiddingServiceDown',
    severity: 'critical',
    forWindow: '1m',
    expr: 'up{job=~"spring-boot-backend|fastapi-rag"} == 0',
    summary: '核心后端或 FastAPI RAG 服务实例不可达超过 1 分钟，需立即检查容器与健康探针'
  },
  {
    name: 'AsyncTaskZombieReclamationSpike',
    severity: 'warning',
    forWindow: '2m',
    expr: 'sum(increase(bidding_async_tasks_reclaimed_total[10m])) > 5',
    summary: '10 分钟内僵尸异步任务租约回收超过 5 次，需排查工作节点阻塞或异常重启'
  },
  {
    name: 'BatchReviewDeadLetterBacklog',
    severity: 'critical',
    forWindow: '2m',
    expr: '(sum(bidding_batch_review_dead_letter_current) > 0) or (sum(increase(bidding_batch_review_dead_letter_total[15m])) > 3)',
    summary: '批量初审存在未处理 DEAD_LETTER 死信或 15 分钟内激增，需在工作台执行死信重试'
  },
  {
    name: 'LlmCircuitBreakerOpen',
    severity: 'critical',
    forWindow: '1m',
    expr: 'max(llm_circuit_breaker_state) >= 2',
    summary: 'DeepSeek LLM 熔断器持续处于 OPEN（状态值 2）超过 1 分钟，已触发快速降级'
  },
  {
    name: 'LlmFallbackRateHigh',
    severity: 'warning',
    forWindow: '2m',
    expr: 'sum(rate(llm_circuit_breaker_fallbacks_total[5m])) > 0.1',
    summary: '5 分钟内 LLM 熔断降级速率超过 0.1 req/s，需核查上游模型接口可用性与配额'
  },
  {
    name: 'RagQaTtftP95High',
    severity: 'warning',
    forWindow: '2m',
    expr: 'histogram_quantile(0.95, sum(rate(rag_ttft_seconds_bucket[5m])) by (le)) > 3.5',
    summary: '流式 RAG 问答首字延迟 P95 超过 3.5 秒，需检查向量检索耗时与模型响应速度'
  },
  {
    name: 'DocumentIngestFailureRateHigh',
    severity: 'warning',
    forWindow: '2m',
    expr: '(sum(increase(rag_ingest_total{status!="success"}[10m])) / clamp_min(sum(increase(rag_ingest_total[10m])), 1)) > 0.2 and sum(increase(rag_ingest_total[10m])) >= 5',
    summary: '10 分钟内文档解析入库失败率超过 20%（样本不少于 5 份），需核查文件格式与解析器'
  }
]

function formatNowTimestamp() {
  const d = new Date()
  const pad = n => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`
}

export default {
  name: 'SystemGovernance',
  data() {
    return {
      loading: false,
      errorMessage: '',
      selectedTenderId: null,
      tenderOptions: [],
      autoRefreshSec: 30,
      refreshTimer: null,
      lastUpdatedAt: '',
      rawExpanded: false,
      govData: null,
      alertRules: PROMETHEUS_ALERT_RULES
    }
  },
  computed: {
    selectedTenderLabel() {
      if (!this.selectedTenderId) return '全局默认视角'
      for (let i = 0; i < this.tenderOptions.length; i += 1) {
        if (this.tenderOptions[i].id === this.selectedTenderId) {
          return this.formatTenderOption(this.tenderOptions[i])
        }
      }
      return `标段 #${this.selectedTenderId}`
    },
    rateLimiterInfo() {
      const d = this.govData || {}
      const rl = d.rate_limiter || {}
      const mode = String(rl.mode || 'IN_MEMORY').toUpperCase()
      const userCapacity = Number(rl.user_capacity != null ? rl.user_capacity : 30)
      const userRemaining = Number(rl.user_remaining != null ? rl.user_remaining : userCapacity)
      const tenderCapacity = Number(rl.tender_capacity != null ? rl.tender_capacity : 60)
      const tenderRemaining = Number(rl.tender_remaining != null ? rl.tender_remaining : tenderCapacity)
      const userPercent = userCapacity > 0 ? Math.min(100, Math.max(0, Math.round((userRemaining / userCapacity) * 100))) : 0
      const tenderPercent = tenderCapacity > 0 ? Math.min(100, Math.max(0, Math.round((tenderRemaining / tenderCapacity) * 100))) : 0
      return {
        mode,
        modeLabel: mode === 'REDIS_LUA' ? 'REDIS_LUA' : 'IN_MEMORY',
        userCapacity,
        userRemaining,
        tenderCapacity,
        tenderRemaining,
        userPercent,
        tenderPercent
      }
    },
    rateModeTagType() {
      return this.rateLimiterInfo.mode === 'REDIS_LUA' ? 'success' : 'warning'
    },
    breakerInfo() {
      const d = this.govData || {}
      const cb = d.circuit_breaker || {}
      const state = String(cb.state || 'UNREACHABLE').toUpperCase()
      const labelMap = {
        CLOSED: '正常通行',
        HALF_OPEN: '半开试探',
        OPEN: '熔断开启',
        UNREACHABLE: '不可达'
      }
      const failRateRaw = cb.window_failure_rate
      const failureRateText = failRateRaw != null && Number.isFinite(Number(failRateRaw))
        ? `${(Number(failRateRaw) <= 1 ? Number(failRateRaw) * 100 : Number(failRateRaw)).toFixed(1)}%`
        : '—'
      const winFail = cb.window_failures
      const winCount = cb.window_count
      const totalCalls = cb.total_calls
      let windowCallsText = '—'
      if (winFail != null && winCount != null) {
        windowCallsText = `${winFail} 败 / ${winCount} 次`
      } else if (totalCalls != null) {
        windowCallsText = `总调用 ${totalCalls}`
      }
      const tripCountText = cb.trip_count != null ? String(cb.trip_count) : '—'
      const fallbackCountText = cb.fallback_count != null ? String(cb.fallback_count) : '—'
      const thresholdPart = cb.failure_threshold != null ? `${cb.failure_threshold}次` : '默认'
      const cooldownPart = cb.cooldown_seconds != null ? `${cb.cooldown_seconds}s` : '默认'
      return {
        state,
        stateLabel: labelMap[state] || state,
        failureRateText,
        windowCallsText,
        tripCountText,
        fallbackCountText,
        thresholdCooldownText: `${thresholdPart} / ${cooldownPart}`,
        totalCallsText: totalCalls != null ? String(totalCalls) : '—',
        windowSizeText: cb.window_size != null ? String(cb.window_size) : '—'
      }
    },
    breakerStateClass() {
      const st = this.breakerInfo.state
      if (st === 'CLOSED') return 'pill-closed'
      if (st === 'HALF_OPEN') return 'pill-half'
      if (st === 'OPEN') return 'pill-open'
      return 'pill-unknown'
    },
    cacheInfo() {
      const d = this.govData || {}
      const qa = d.qa_cache || {}
      const hitRateRaw = qa.hit_rate
      let hitRateText = '—'
      if (hitRateRaw != null && Number.isFinite(Number(hitRateRaw))) {
        const num = Number(hitRateRaw)
        hitRateText = `${(num <= 1 ? num * 100 : num).toFixed(1)}%`
      }
      const tokensRaw = qa.estimated_tokens_saved
      const tokensSavedText = tokensRaw != null && Number.isFinite(Number(tokensRaw))
        ? Number(tokensRaw).toLocaleString('zh-CN')
        : '—'
      const costRaw = qa.estimated_cost_saved_rmb
      const costSavedText = costRaw != null && Number.isFinite(Number(costRaw))
        ? `¥ ${Number(costRaw).toFixed(4)}`
        : '—'
      const hits = qa.hits != null ? qa.hits : '—'
      const misses = qa.misses != null ? qa.misses : '—'
      const sizeText = qa.size != null ? String(qa.size) : '—'
      const backend = qa.backend ? String(qa.backend).toUpperCase() : 'UNKNOWN'
      return {
        hitRateText,
        tokensSavedText,
        costSavedText,
        hitsMissesText: `${hits} / ${misses}`,
        sizeText,
        backendLabel: backend
      }
    },
    pythonReachable() {
      return Boolean(this.govData && this.govData.python_reachable)
    },
    detailTableRows() {
      const rl = this.rateLimiterInfo
      const cb = this.breakerInfo
      const qa = this.cacheInfo
      return [
        {
          module: '限流器',
          metric: '限流运行模式',
          key: 'rate_limiter.mode',
          value: rl.mode,
          note: rl.mode === 'REDIS_LUA' ? '多节点分布式原子令牌桶' : '单机内存令牌桶（未启用 Redis 或已降级）'
        },
        {
          module: '限流器',
          metric: '当前用户剩余 / 容量',
          key: 'rate_limiter.user_remaining / user_capacity',
          value: `${rl.userRemaining} / ${rl.userCapacity}`,
          note: '按当前登录管理员账号每分钟配额测算'
        },
        {
          module: '限流器',
          metric: '标段维度剩余 / 容量',
          key: 'rate_limiter.tender_remaining / tender_capacity',
          value: `${rl.tenderRemaining} / ${rl.tenderCapacity}`,
          note: this.selectedTenderId ? `标段 #${this.selectedTenderId} 当前剩余令牌` : '未指定标段时显示默认满额配额'
        },
        {
          module: 'LLM 熔断器',
          metric: '熔断器当前状态',
          key: 'circuit_breaker.state',
          value: `${cb.state}（${cb.stateLabel}）`,
          note: 'CLOSED=正常，HALF_OPEN=冷却后试探，OPEN=熔断降级，UNREACHABLE=RAG 不可达'
        },
        {
          module: 'LLM 熔断器',
          metric: '滑动窗口失败率 / 调用统计',
          key: 'circuit_breaker.window_failure_rate',
          value: `${cb.failureRateText}（${cb.windowCallsText}）`,
          note: `累计调用 ${cb.totalCallsText}，窗口大小 ${cb.windowSizeText}`
        },
        {
          module: 'LLM 熔断器',
          metric: '跳闸与快速降级次数',
          key: 'circuit_breaker.trip_count / fallback_count',
          value: `${cb.tripCountText} 次跳闸 / ${cb.fallbackCountText} 次降级`,
          note: '触发 OPEN 后直接走本地规则降级而不等待超时'
        },
        {
          module: '语义问答缓存',
          metric: '缓存后端与条目数',
          key: 'qa_cache.backend / size',
          value: `${qa.backendLabel} / ${qa.sizeText} 条`,
          note: '按 doc_version + 问题语义键缓存，文档更新自动失效'
        },
        {
          module: '语义问答缓存',
          metric: '命中率与节省 Token',
          key: 'qa_cache.hit_rate / estimated_tokens_saved',
          value: `${qa.hitRateText} / ${qa.tokensSavedText} tokens`,
          note: `命中/未命中：${qa.hitsMissesText}，估算省费：${qa.costSavedText}`
        },
        {
          module: '服务连通性',
          metric: 'Python RAG 引擎可达性',
          key: 'python_reachable',
          value: this.pythonReachable ? 'true（在线）' : 'false（不可达）',
          note: 'Java 后端聚合请求 /api/governance/metrics 的真实探测结果'
        }
      ]
    },
    formattedGovJson() {
      if (!this.govData) return '{}'
      try {
        return JSON.stringify(this.govData, null, 2)
      } catch (e) {
        return String(this.govData)
      }
    }
  },
  created() {
    this.loadTenderOptions()
    this.fetchStatus()
    this.setupAutoRefresh()
  },
  beforeDestroy() {
    this.clearAutoRefresh()
  },
  methods: {
    formatTenderOption(item) {
      if (!item) return ''
      return [item.project_number || `#${item.id}`, item.equipment_name].filter(Boolean).join(' · ')
    },
    progressColor(percent) {
      if (percent <= 20) return '#F53F3F'
      if (percent <= 50) return '#FF7D00'
      return '#165DFF'
    },
    async loadTenderOptions() {
      try {
        const res = await tenderApi.getTenders({ page: 1, pageSize: 100 })
        if (Array.isArray(res)) {
          this.tenderOptions = res
        } else if (res && Array.isArray(res.items)) {
          this.tenderOptions = res.items
        } else {
          this.tenderOptions = []
        }
      } catch (e) {
        this.tenderOptions = []
      }
    },
    async fetchStatus() {
      this.loading = true
      this.errorMessage = ''
      try {
        const res = await governanceApi.getStatus(this.selectedTenderId || undefined)
        this.govData = res && typeof res === 'object' ? res : {}
        this.lastUpdatedAt = formatNowTimestamp()
      } catch (err) {
        const msg = (err && err.response && err.response.data && err.response.data.message) || err.message || '获取治理状态失败'
        this.errorMessage = msg
      } finally {
        this.loading = false
      }
    },
    clearAutoRefresh() {
      if (this.refreshTimer) {
        clearInterval(this.refreshTimer)
        this.refreshTimer = null
      }
    },
    setupAutoRefresh() {
      this.clearAutoRefresh()
      if (this.autoRefreshSec > 0) {
        this.refreshTimer = setInterval(() => {
          this.fetchStatus()
        }, this.autoRefreshSec * 1000)
      }
    }
  }
}
</script>

<style scoped>
.gov-page {
  padding: 20px 24px 32px;
  background-color: var(--bg-canvas);
}

.gov-container {
  max-width: 1440px;
  margin: 0 auto;
}

.gov-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 16px;
  margin-bottom: 12px;
}

.gov-title {
  margin: 0;
  font-size: 20px;
  font-weight: 600;
  color: #1D2129;
  line-height: 1.4;
}

.gov-subtitle {
  margin: 4px 0 0;
  font-size: 13px;
  color: #4E5969;
}

.gov-controls {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
}

.gov-tender-select {
  width: 260px;
}

.gov-refresh-select {
  width: 160px;
}

.gov-meta-strip {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  padding: 8px 14px;
  margin-bottom: 16px;
  background-color: #FFFFFF;
  border: 1px solid #E5E6EB;
  border-radius: 4px;
  font-size: 12.5px;
  color: #4E5969;
}

.gov-meta-item strong {
  color: #1D2129;
}

.gov-meta-sep {
  color: #E5E6EB;
}

.gov-error-pill {
  margin-left: auto;
  color: #F53F3F;
  font-weight: 500;
}

/* ── 4 大核心治理卡 ── */
.gov-cards-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 14px;
  margin-bottom: 16px;
}

.gov-card {
  background-color: #FFFFFF;
  border: 1px solid #E5E6EB;
  border-radius: 4px;
  display: flex;
  flex-direction: column;
}

.gov-card-head {
  padding: 12px 16px;
  border-bottom: 1px solid #E5E6EB;
  background-color: #F7F8FA;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.gov-card-title {
  font-size: 13.5px;
  font-weight: 600;
  color: #1D2129;
}

.gov-card-body {
  padding: 14px 16px;
  flex: 1;
  display: flex;
  flex-direction: column;
  justify-content: space-between;
}

.progress-block {
  margin-bottom: 12px;
}

.progress-label-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 12px;
  color: #4E5969;
  margin-bottom: 6px;
}

.progress-num {
  font-weight: 600;
  color: #1D2129;
}

.big-stat-row {
  display: flex;
  align-items: baseline;
  gap: 10px;
  margin-bottom: 12px;
}

.big-stat-num {
  font-size: 22px;
  font-weight: 700;
  color: #1D2129;
}

.big-stat-sub {
  font-size: 12px;
  color: #86909C;
}

.text-success {
  color: #00B42A;
}

.text-danger {
  color: #F53F3F;
}

.mini-kv-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px 12px;
}

.mini-kv {
  background-color: #F7F8FA;
  border: 1px solid #E5E6EB;
  border-radius: 4px;
  padding: 6px 8px;
}

.mini-k {
  display: block;
  font-size: 11px;
  color: #86909C;
}

.mini-v {
  display: block;
  margin-top: 2px;
  font-size: 12.5px;
  font-weight: 600;
  color: #1D2129;
}

.gov-card-foot {
  margin-top: 8px;
  font-size: 11.5px;
  color: #86909C;
}

.reachability-desc {
  margin: 0 0 10px;
  font-size: 12.5px;
  line-height: 1.6;
  color: #4E5969;
}

.state-pill {
  display: inline-block;
  padding: 1px 8px;
  border-radius: 4px;
  font-size: 11.5px;
  font-weight: 600;
}

.pill-closed {
  background-color: #E8FFEA;
  color: #00B42A;
  border: 1px solid #AFF0B5;
}

.pill-half {
  background-color: #FFF7E8;
  color: #FF7D00;
  border: 1px solid #FFD591;
}

.pill-open {
  background-color: #FFECE8;
  color: #F53F3F;
  border: 1px solid #FBB0A7;
}

.pill-unknown {
  background-color: #F2F3F5;
  color: #4E5969;
  border: 1px solid #E5E6EB;
}

/* ── 通用区块卡片 ── */
.gov-section-card {
  background-color: #FFFFFF;
  border: 1px solid #E5E6EB;
  border-radius: 4px;
  padding: 16px 18px;
  margin-bottom: 16px;
}

.section-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 12px;
}

.section-head h2 {
  margin: 0;
  font-size: 15px;
  font-weight: 600;
  color: #1D2129;
}

.section-head.is-clickable {
  cursor: pointer;
  margin-bottom: 0;
}

.section-hint {
  font-size: 12px;
  color: #86909C;
}

.raw-toggle-left {
  display: flex;
  align-items: center;
  gap: 8px;
}

.mono-code {
  font-family: var(--font-mono);
  font-size: 12px;
  color: #1D2129;
  background-color: #F7F8FA;
  padding: 1px 5px;
  border-radius: 4px;
  word-break: break-all;
}

.detail-val {
  font-weight: 600;
  color: #1D2129;
}

.gov-raw-json {
  margin: 12px 0 0;
  padding: 14px;
  background-color: #F7F8FA;
  border: 1px solid #E5E6EB;
  border-radius: 4px;
  font-family: var(--font-mono);
  font-size: 12px;
  line-height: 1.55;
  color: #1D2129;
  overflow-x: auto;
  max-height: 400px;
}

@media (max-width: 1200px) {
  .gov-cards-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@media (max-width: 640px) {
  .gov-page {
    padding: 14px 12px 24px;
  }

  .gov-cards-grid {
    grid-template-columns: 1fr;
  }

  .gov-tender-select,
  .gov-refresh-select {
    width: 100%;
  }
}
</style>
