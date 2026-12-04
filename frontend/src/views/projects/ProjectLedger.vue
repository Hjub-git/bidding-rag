<template>
  <div class="ledger-page">
    <div class="ledger-container">
      <!-- ── 页头操作区 ── -->
      <header class="ledger-header">
        <div class="ledger-title-group">
          <h1 class="ledger-title">标段台账中心</h1>
          <p class="ledger-subtitle">{{ pageSubtitle }}</p>
        </div>
        <div class="ledger-header-actions">
          <el-button
            size="small"
            icon="el-icon-refresh"
            :loading="tableLoading || summaryLoading"
            @click="refreshAll"
          >刷新</el-button>
          <el-button
            v-if="canCreateTender"
            type="primary"
            size="small"
            icon="el-icon-plus"
            @click="openCreateModal"
          >新建标段建档</el-button>
        </div>
      </header>

      <!-- ── 4 项紧凑 KPI 指标卡 ── -->
      <section class="kpi-grid" aria-label="标段台账核心统计">
        <div class="kpi-card">
          <div class="kpi-label">全部标段数</div>
          <div class="kpi-value tabular-nums">{{ kpiStats.total }}</div>
          <div class="kpi-foot">当前权限范围内建档总计</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label">评审中标段</div>
          <div class="kpi-value kpi-primary tabular-nums">{{ kpiStats.open }}</div>
          <div class="kpi-foot">处于开标后清标及评标阶段</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label">不足 3 家流标预警标段</div>
          <div class="kpi-value kpi-warning tabular-nums">{{ kpiStats.shortage }}</div>
          <div class="kpi-foot">已解密投标少于法定 3 家阈值</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label">已截止或流标</div>
          <div class="kpi-value kpi-muted tabular-nums">{{ kpiStats.closedOrCancelled }}</div>
          <div class="kpi-foot">已完成截止归档或依法流标</div>
        </div>
      </section>

      <!-- ── 主台账卡片（状态 Tabs + 筛选栏 + 数据表 + 分页） ── -->
      <section class="ledger-card">
        <div class="ledger-tabs-bar">
          <el-tabs v-model="activeStatus" @tab-click="handleStatusTabChange">
            <el-tab-pane label="全部" name="all" />
            <el-tab-pane label="评审中" name="open" />
            <el-tab-pane label="已截止" name="closed" />
            <el-tab-pane label="已流标" name="cancelled" />
          </el-tabs>
        </div>

        <div class="filter-bar">
          <el-input
            v-model.trim="filters.keyword"
            size="small"
            clearable
            prefix-icon="el-icon-search"
            placeholder="搜索标段编号 / 项目名称 / 招标单位"
            class="filter-item filter-keyword"
            @keyup.enter.native="handleSearch"
            @clear="handleSearch"
          />
          <el-select
            v-model="filters.tenderMethod"
            size="small"
            clearable
            placeholder="全部招标方式"
            class="filter-item filter-method"
            @change="handleSearch"
          >
            <el-option
              v-for="opt in tenderMethodOptions"
              :key="opt"
              :label="opt"
              :value="opt"
            />
          </el-select>
          <el-select
            v-model="filters.shortage"
            size="small"
            placeholder="流标预警状态"
            class="filter-item filter-shortage"
            @change="handleSearch"
          >
            <el-option label="全部投标家数" value="all" />
            <el-option label="不足 3 家（流标预警）" value="shortage" />
            <el-option label="满 3 家及以上（正常）" value="normal" />
          </el-select>
          <el-date-picker
            v-model="filters.dateRange"
            type="daterange"
            size="small"
            range-separator="至"
            start-placeholder="开标起始日期"
            end-placeholder="开标结束日期"
            value-format="yyyy-MM-dd"
            class="filter-item filter-date"
            @change="handleSearch"
          />
          <div class="filter-actions">
            <el-button type="primary" size="small" icon="el-icon-search" @click="handleSearch">查询</el-button>
            <el-button size="small" icon="el-icon-refresh-left" @click="resetFilters">重置</el-button>
          </div>
        </div>

        <el-table
          v-loading="tableLoading"
          :data="tableRows"
          size="small"
          border
          stripe
          empty-text="暂无符合条件的招标标段"
          class="ledger-table"
        >
          <el-table-column label="标段编号" width="160" show-overflow-tooltip>
            <template slot-scope="scope">
              <button
                type="button"
                class="code-link-btn num-cell"
                @click="goToWorkbench(scope.row)"
              >
                {{ scope.row.project_number || ('PRJ-' + scope.row.id) }}
              </button>
            </template>
          </el-table-column>

          <el-table-column label="标段名称 & 招标单位" min-width="250">
            <template slot-scope="scope">
              <div class="proj-name-cell" :title="scope.row.equipment_name">
                {{ scope.row.equipment_name || '未命名招标标段' }}
              </div>
              <div class="proj-unit-cell" :title="scope.row.tender_unit_name">
                {{ scope.row.tender_unit_name || '招标单位未标注' }}
              </div>
            </template>
          </el-table-column>

          <el-table-column label="招标方式" width="128" align="center">
            <template slot-scope="scope">
              <span>{{ formatTenderMethod(scope.row.tender_method) }}</span>
            </template>
          </el-table-column>

          <el-table-column label="最高投标限价" width="160" align="right">
            <template slot-scope="scope">
              <span class="num-cell money-cell">{{ formatMoney(scope.row.budget_limit) }}</span>
            </template>
          </el-table-column>

          <el-table-column label="已解密投标" width="195">
            <template slot-scope="scope">
              <div class="bid-count-cell">
                <span class="num-cell bid-count-num">{{ getBidCount(scope.row) }} 家</span>
                <span v-if="isBidShortage(scope.row)" class="shortage-badge">不足3家·流标预警</span>
              </div>
            </template>
          </el-table-column>

          <el-table-column label="开标截止日期" width="130" align="center">
            <template slot-scope="scope">
              <span class="num-cell">{{ formatDate(scope.row.deadline) || '—' }}</span>
            </template>
          </el-table-column>

          <el-table-column label="状态" width="100" align="center">
            <template slot-scope="scope">
              <el-tag size="mini" :type="statusTagType(scope.row.status)">
                {{ statusText(scope.row.status) }}
              </el-tag>
            </template>
          </el-table-column>

          <el-table-column label="操作" width="190" fixed="right">
            <template slot-scope="scope">
              <el-button
                v-if="isExpert"
                type="text"
                size="mini"
                @click="goToExpertRoom(scope.row)"
              >进入评标室</el-button>
              <el-button
                v-else
                type="text"
                size="mini"
                @click="goToWorkbench(scope.row)"
              >进入工作台</el-button>
              <el-button
                v-if="canUseDocGen"
                type="text"
                size="mini"
                @click="triggerDocGen(scope.row)"
              >标前自查</el-button>
            </template>
          </el-table-column>
        </el-table>

        <div class="pagination-bar">
          <div class="pagination-summary tabular-nums">
            共 {{ totalCount }} 条标段记录
            <span v-if="isClientFiltered" class="filter-mode-tip">（已启用组合筛选）</span>
          </div>
          <el-pagination
            background
            layout="total, sizes, prev, pager, next"
            :current-page="pagination.page"
            :page-size="pagination.pageSize"
            :page-sizes="[10, 20, 50]"
            :total="totalCount"
            @size-change="handleSizeChange"
            @current-change="handlePageChange"
          />
        </div>
      </section>
    </div>

    <!-- ── 新建标段建档弹窗 ── -->
    <el-dialog
      title="新建标段建档"
      :visible.sync="createVisible"
      width="580px"
    >
      <el-form
        ref="createForm"
        :model="createForm"
        :rules="createRules"
        label-width="145px"
        size="small"
        @submit.native.prevent
      >
        <el-form-item label="标段编号" prop="project_number">
          <el-input v-model.trim="createForm.project_number" placeholder="如 ZB-2026-001" />
        </el-form-item>
        <el-form-item label="标段名称" prop="equipment_name">
          <el-input v-model.trim="createForm.equipment_name" placeholder="如 智慧实验室精密检测仪器采购项目（一标段）" />
        </el-form-item>
        <el-row :gutter="12">
          <el-col :span="12">
            <el-form-item label="最高投标限价（元）" prop="budget_limit">
              <el-input-number
                v-model="createForm.budget_limit"
                :min="0"
                :precision="2"
                :controls="false"
                placeholder="如 1500000"
                style="width: 100%"
              />
            </el-form-item>
          </el-col>
          <el-col :span="12">
            <el-form-item label="招标方式" prop="tender_method">
              <el-select v-model="createForm.tender_method" placeholder="选择招标方式" style="width: 100%">
                <el-option
                  v-for="opt in tenderMethodOptions"
                  :key="opt"
                  :label="opt"
                  :value="opt"
                />
              </el-select>
            </el-form-item>
          </el-col>
        </el-row>
        <el-row :gutter="12">
          <el-col :span="12">
            <el-form-item label="开标 / 投标截止日期" prop="deadline">
              <el-date-picker
                v-model="createForm.deadline"
                type="date"
                value-format="yyyy-MM-dd"
                placeholder="选择日期"
                style="width: 100%"
              />
            </el-form-item>
          </el-col>
          <el-col :span="12">
            <el-form-item label="投标保证金（元）" prop="deposit">
              <el-input-number
                v-model="createForm.deposit"
                :min="0"
                :precision="2"
                :controls="false"
                placeholder="可选，默认 0"
                style="width: 100%"
              />
            </el-form-item>
          </el-col>
        </el-row>
        <el-row :gutter="12">
          <el-col :span="12">
            <el-form-item label="要求交货期/工期" prop="delivery_period">
              <el-input v-model.trim="createForm.delivery_period" placeholder="如 合同签订后30日历天" />
            </el-form-item>
          </el-col>
          <el-col :span="12">
            <el-form-item label="质保期要求" prop="warranty_period">
              <el-input v-model.trim="createForm.warranty_period" placeholder="如 验收合格后24个月" />
            </el-form-item>
          </el-col>
        </el-row>
        <el-form-item label="标段概况与废标核心要求" prop="description">
          <el-input
            v-model="createForm.description"
            type="textarea"
            :rows="3"
            placeholder="可选：标段概况、资格门槛及实质性废标红线重点说明"
          />
        </el-form-item>
      </el-form>
      <span slot="footer">
        <el-button size="small" @click="createVisible = false">取消</el-button>
        <el-button type="primary" size="small" :loading="creating" @click="submitCreateTender">创建标段</el-button>
      </span>
    </el-dialog>
  </div>
</template>

<script>
import { mapGetters } from 'vuex'
import { tenderApi } from '../../services/api'

const METHOD_NORMALIZE_MAP = {
  public: '公开招标',
  public_tender: '公开招标',
  invited: '邀请招标',
  invited_tender: '邀请招标',
  competitive_consultation: '竞争性磋商',
  competitive_negotiation: '竞争性谈判',
  inquiry: '询价采购',
  single_source: '单一来源采购'
}

const TENDER_METHOD_OPTIONS = [
  '公开招标',
  '邀请招标',
  '竞争性磋商',
  '竞争性谈判',
  '询价采购',
  '单一来源采购'
]

const STATUS_META = {
  open: { label: '评审中', type: 'success' },
  closed: { label: '已截止', type: 'warning' },
  cancelled: { label: '已流标', type: 'danger' }
}

function todayIso() {
  const now = new Date()
  const y = now.getFullYear()
  const m = String(now.getMonth() + 1).padStart(2, '0')
  const d = String(now.getDate()).padStart(2, '0')
  return `${y}-${m}-${d}`
}

function createDefaultForm() {
  return {
    project_number: '',
    equipment_name: '',
    budget_limit: null,
    tender_method: '公开招标',
    deadline: todayIso(),
    deposit: 0,
    delivery_period: '',
    warranty_period: '',
    description: ''
  }
}

export default {
  name: 'ProjectLedger',
  data() {
    return {
      tenderMethodOptions: TENDER_METHOD_OPTIONS,
      activeStatus: 'all',
      filters: {
        keyword: '',
        tenderMethod: '',
        shortage: 'all',
        dateRange: null
      },
      pagination: {
        page: 1,
        pageSize: 10
      },
      tableLoading: false,
      summaryLoading: false,
      serverRows: [],
      serverTotal: 0,
      clientPoolRows: [],
      summaryRows: [],
      summaryTotal: 0,
      createVisible: false,
      creating: false,
      createForm: createDefaultForm(),
      createRules: {
        project_number: [{ required: true, message: '请填写标段编号', trigger: 'blur' }],
        equipment_name: [{ required: true, message: '请填写标段名称', trigger: 'blur' }],
        budget_limit: [
          {
            required: true,
            validator: (rule, value, callback) => {
              if (value === null || value === undefined || value === '') {
                callback(new Error('请填写最高投标限价'))
                return
              }
              const num = Number(value)
              if (!Number.isFinite(num) || num < 0) {
                callback(new Error('最高投标限价不能为负数'))
                return
              }
              callback()
            },
            trigger: 'blur'
          }
        ],
        deadline: [{ required: true, message: '请选择开标 / 投标截止日期', trigger: 'change' }]
      }
    }
  },
  computed: {
    ...mapGetters(['userRole']),
    isExpert() {
      return this.userRole === 'expert'
    },
    canCreateTender() {
      return this.userRole === 'tender'
    },
    canUseDocGen() {
      return this.userRole === 'tender' || this.userRole === 'admin'
    },
    pageSubtitle() {
      if (this.isExpert) {
        return '查看已指派评审的招标标段并直接进入专家独立评标室'
      }
      if (this.userRole === 'admin') {
        return '全局监管各招标单位标段进展、流标风险预警与五步清标执行状态'
      }
      return '统一管理本单位已建档招标标段，开展标前合规自查并进入五步清标工作台'
    },
    isClientFiltered() {
      const hasMethod = Boolean(this.filters.tenderMethod)
      const hasShortage = this.filters.shortage && this.filters.shortage !== 'all'
      const hasDate = Array.isArray(this.filters.dateRange) && this.filters.dateRange.length === 2
      return hasMethod || hasShortage || hasDate
    },
    filteredClientRows() {
      if (!this.isClientFiltered) return []
      const methodFilter = this.filters.tenderMethod
      const shortageFilter = this.filters.shortage
      const dateRange = Array.isArray(this.filters.dateRange) && this.filters.dateRange.length === 2
        ? this.filters.dateRange
        : null

      return this.clientPoolRows.filter(row => {
        if (methodFilter && this.formatTenderMethod(row.tender_method) !== methodFilter) {
          return false
        }
        if (shortageFilter === 'shortage' && !this.isBidShortage(row)) {
          return false
        }
        if (shortageFilter === 'normal' && this.isBidShortage(row)) {
          return false
        }
        if (dateRange) {
          const d = this.formatDate(row.deadline)
          if (!d || d < dateRange[0] || d > dateRange[1]) {
            return false
          }
        }
        return true
      })
    },
    tableRows() {
      if (!this.isClientFiltered) {
        return this.serverRows
      }
      const start = (this.pagination.page - 1) * this.pagination.pageSize
      return this.filteredClientRows.slice(start, start + this.pagination.pageSize)
    },
    totalCount() {
      return this.isClientFiltered ? this.filteredClientRows.length : this.serverTotal
    },
    kpiStats() {
      const rows = this.summaryRows
      let open = 0
      let shortage = 0
      let closedOrCancelled = 0
      for (let i = 0; i < rows.length; i += 1) {
        const item = rows[i]
        const st = item && item.status
        if (st === 'open') {
          open += 1
        } else if (st === 'closed' || st === 'cancelled') {
          closedOrCancelled += 1
        }
        if (this.isBidShortage(item)) {
          shortage += 1
        }
      }
      return {
        total: this.summaryTotal || rows.length,
        open,
        shortage,
        closedOrCancelled
      }
    }
  },
  created() {
    this.refreshAll()
  },
  methods: {
    getBidCount(row) {
      const count = Number(row && row.bid_count != null ? row.bid_count : 0)
      return Number.isFinite(count) ? count : 0
    },
    isBidShortage(row) {
      return this.getBidCount(row) < 3
    },
    formatTenderMethod(method) {
      if (!method) return '公开招标'
      const raw = String(method).trim()
      const lower = raw.toLowerCase()
      return METHOD_NORMALIZE_MAP[lower] || raw
    },
    statusText(status) {
      return (STATUS_META[status] && STATUS_META[status].label) || status || '—'
    },
    statusTagType(status) {
      return (STATUS_META[status] && STATUS_META[status].type) || 'info'
    },
    formatDate(val) {
      if (!val) return ''
      return String(val).slice(0, 10)
    },
    formatMoney(val) {
      if (val === null || val === undefined || val === '') return '—'
      const num = Number(val)
      if (!Number.isFinite(num)) return String(val)
      return '¥ ' + num.toLocaleString('zh-CN', {
        minimumFractionDigits: 2,
        maximumFractionDigits: 2
      })
    },
    extractPageData(res) {
      if (Array.isArray(res)) {
        return { items: res, total: res.length }
      }
      if (res && Array.isArray(res.items)) {
        return {
          items: res.items,
          total: typeof res.total === 'number' ? res.total : res.items.length
        }
      }
      if (res && Array.isArray(res.records)) {
        return {
          items: res.records,
          total: typeof res.total === 'number' ? res.total : res.records.length
        }
      }
      return { items: [], total: 0 }
    },
    async refreshAll() {
      await Promise.all([this.loadSummary(), this.loadTable()])
    },
    async loadSummary() {
      this.summaryLoading = true
      try {
        const res = await tenderApi.getTenders({ page: 1, pageSize: 100 })
        const parsed = this.extractPageData(res)
        this.summaryRows = parsed.items
        this.summaryTotal = parsed.total
      } catch (err) {
        this.summaryRows = []
        this.summaryTotal = 0
      } finally {
        this.summaryLoading = false
      }
    },
    async loadTable() {
      this.tableLoading = true
      try {
        const statusParam = this.activeStatus === 'all' ? undefined : this.activeStatus
        const keywordParam = this.filters.keyword ? this.filters.keyword : undefined
        if (this.isClientFiltered) {
          const res = await tenderApi.getTenders({
            keyword: keywordParam,
            status: statusParam,
            page: 1,
            pageSize: 100
          })
          const parsed = this.extractPageData(res)
          this.clientPoolRows = parsed.items
        } else {
          const res = await tenderApi.getTenders({
            keyword: keywordParam,
            status: statusParam,
            page: this.pagination.page,
            pageSize: this.pagination.pageSize
          })
          const parsed = this.extractPageData(res)
          this.serverRows = parsed.items
          this.serverTotal = parsed.total
        }
      } catch (err) {
        const msg = (err && err.response && err.response.data && err.response.data.message) || err.message || '加载标段台账失败'
        this.$message.error(msg)
      } finally {
        this.tableLoading = false
      }
    },
    handleStatusTabChange() {
      this.pagination.page = 1
      this.loadTable()
    },
    handleSearch() {
      this.pagination.page = 1
      this.loadTable()
    },
    resetFilters() {
      this.activeStatus = 'all'
      this.filters = {
        keyword: '',
        tenderMethod: '',
        shortage: 'all',
        dateRange: null
      }
      this.pagination.page = 1
      this.loadTable()
    },
    handlePageChange(page) {
      this.pagination.page = page
      if (!this.isClientFiltered) {
        this.loadTable()
      }
    },
    handleSizeChange(size) {
      this.pagination.pageSize = size
      this.pagination.page = 1
      if (!this.isClientFiltered) {
        this.loadTable()
      }
    },
    goToWorkbench(row) {
      if (!row || !row.id) return
      this.$router.push(`/projects/${row.id}`).catch(() => {})
    },
    goToExpertRoom(row) {
      if (!row || !row.id) return
      this.$router.push(`/projects/${row.id}/expert-room`).catch(() => {})
    },
    triggerDocGen(row) {
      if (!row || !row.id) return
      this.$root.$emit('open-docgen', row)
    },
    openCreateModal() {
      this.createForm = createDefaultForm()
      this.createVisible = true
      this.$nextTick(() => {
        if (this.$refs.createForm) {
          this.$refs.createForm.clearValidate()
        }
      })
    },
    submitCreateTender() {
      this.$refs.createForm.validate(async valid => {
        if (!valid) return
        this.creating = true
        try {
          const payload = {
            project_number: this.createForm.project_number,
            equipment_name: this.createForm.equipment_name,
            budget_limit: this.createForm.budget_limit,
            deposit: this.createForm.deposit != null ? this.createForm.deposit : 0,
            deadline: this.createForm.deadline,
            tender_method: this.createForm.tender_method || '公开招标',
            delivery_period: this.createForm.delivery_period || null,
            warranty_period: this.createForm.warranty_period || null,
            description: this.createForm.description || ''
          }
          const created = await tenderApi.createTender(payload)
          this.createVisible = false
          await this.refreshAll()
          if (created && created.id) {
            this.$confirm('标段建档创建成功！是否立即进入该标段清标工作台？', '建档成功', {
              confirmButtonText: '立即进入工作台',
              cancelButtonText: '留在标段台账',
              type: 'success'
            }).then(() => {
              this.$router.push(`/projects/${created.id}`).catch(() => {})
            }).catch(() => {})
          } else {
            this.$message.success('标段建档创建成功')
          }
        } catch (err) {
          const msg = (err && err.response && err.response.data && err.response.data.message) || err.message || '创建标段失败'
          this.$message.error(msg)
        } finally {
          this.creating = false
        }
      })
    }
  }
}
</script>

<style scoped>
.ledger-page {
  padding: 20px 24px 32px;
  background-color: var(--bg-canvas);
}

.ledger-container {
  max-width: 1440px;
  margin: 0 auto;
}

.ledger-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 16px;
}

.ledger-title {
  margin: 0;
  font-size: 20px;
  font-weight: 600;
  color: #1D2129;
  line-height: 1.4;
}

.ledger-subtitle {
  margin: 4px 0 0;
  font-size: 13px;
  color: #4E5969;
}

.ledger-header-actions {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-shrink: 0;
}

/* ── KPI 统计卡 ── */
.kpi-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 14px;
  margin-bottom: 16px;
}

.kpi-card {
  background-color: #FFFFFF;
  border: 1px solid #E5E6EB;
  border-radius: 4px;
  padding: 14px 18px;
}

.kpi-label {
  font-size: 12.5px;
  color: #4E5969;
  font-weight: 500;
}

.kpi-value {
  margin-top: 6px;
  font-size: 26px;
  font-weight: 700;
  line-height: 1.2;
  color: #1D2129;
}

.kpi-primary {
  color: #165DFF;
}

.kpi-warning {
  color: #FF7D00;
}

.kpi-muted {
  color: #4E5969;
}

.kpi-foot {
  margin-top: 6px;
  font-size: 12px;
  color: #86909C;
}

/* ── 主台账卡 ── */
.ledger-card {
  background-color: #FFFFFF;
  border: 1px solid #E5E6EB;
  border-radius: 4px;
  padding: 12px 18px 18px;
}

.ledger-tabs-bar {
  margin-bottom: 10px;
}

.ledger-tabs-bar ::v-deep .el-tabs__header {
  margin-bottom: 0;
}

.filter-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
  padding: 12px 0 14px;
}

.filter-keyword {
  width: 260px;
}

.filter-method {
  width: 150px;
}

.filter-shortage {
  width: 180px;
}

.filter-date {
  width: 250px;
}

.filter-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}

.code-link-btn {
  padding: 0;
  border: none;
  background: transparent;
  color: #165DFF;
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
  text-align: left;
}

.code-link-btn:hover {
  color: #0E42D2;
  text-decoration: underline;
}

.proj-name-cell {
  font-size: 13px;
  font-weight: 600;
  color: #1D2129;
  line-height: 1.4;
}

.proj-unit-cell {
  font-size: 12px;
  color: #86909C;
  margin-top: 2px;
}

.money-cell {
  font-weight: 600;
  color: #1D2129;
}

.bid-count-cell {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.bid-count-num {
  font-weight: 600;
  color: #1D2129;
}

.shortage-badge {
  display: inline-block;
  padding: 1px 6px;
  font-size: 11px;
  line-height: 18px;
  font-weight: 600;
  color: #D25F00;
  background-color: #FFF7E8;
  border: 1px solid #FFD591;
  border-radius: 4px;
}

.pagination-bar {
  margin-top: 14px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 12px;
}

.pagination-summary {
  font-size: 12.5px;
  color: #4E5969;
}

.filter-mode-tip {
  color: #165DFF;
  margin-left: 4px;
}

@media (max-width: 1024px) {
  .kpi-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@media (max-width: 640px) {
  .ledger-page {
    padding: 14px 12px 24px;
  }

  .ledger-header {
    flex-direction: column;
  }

  .kpi-grid {
    grid-template-columns: 1fr;
  }

  .filter-keyword,
  .filter-method,
  .filter-shortage,
  .filter-date {
    width: 100%;
  }
}
</style>
