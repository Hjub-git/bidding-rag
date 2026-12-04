<template>
  <el-drawer
    :visible="visible"
    :with-header="false"
    :size="drawerSize"
    direction="rtl"
    custom-class="docgen-drawer"
    :wrapper-closable="!busy"
    @close="handleClose"
  >
    <div class="docgen-container">
      <!-- ── 顶部标题栏 ── -->
      <div class="docgen-header">
        <div class="docgen-header-main">
          <div class="docgen-title">
            <i class="el-icon-document-checked"></i>
            <span>AI 招标文件智能生成</span>
            <el-tag v-if="currentDraft" :type="draftStatusType(currentDraft.status)" size="mini" class="docgen-status-tag">
              {{ draftStatusLabel(currentDraft.status) }}
            </el-tag>
          </div>
          <div v-if="tenderLabel" class="docgen-subtitle" :title="tenderLabel">{{ tenderLabel }}</div>
        </div>
        <el-button type="text" class="docgen-close" title="关闭" :disabled="busy" @click="handleClose">
          <i class="el-icon-close"></i>
        </el-button>
      </div>

      <!-- ── 版本管理条 ── -->
      <div class="docgen-version-bar">
        <div class="docgen-version-left">
          <span class="docgen-version-label">草稿版本</span>
          <el-select
            v-if="drafts.length"
            v-model="selectedDraftId"
            size="mini"
            placeholder="选择历史草稿"
            class="docgen-version-select"
            :disabled="busy"
            @change="onSelectDraft"
          >
            <el-option
              v-for="item in drafts"
              :key="item.id"
              :label="formatDraftOption(item)"
              :value="item.id"
            />
          </el-select>
          <span v-else class="docgen-version-empty">暂无历史草稿，请在下方配置参数后生成</span>
        </div>
        <div class="docgen-version-actions">
          <el-button
            size="mini"
            icon="el-icon-refresh"
            :loading="loadingInit"
            :disabled="busy"
            @click="loadInitialData(true)"
          >刷新</el-button>
          <el-button
            type="primary"
            plain
            size="mini"
            icon="el-icon-plus"
            :disabled="busy"
            @click="startNewDraft"
          >新建草稿</el-button>
        </div>
      </div>

      <!-- ── 主内容滚动区 ── -->
      <div v-loading="loadingInit" class="docgen-body">
        <!-- 1. 配置表单区（可折叠） -->
        <div class="docgen-card">
          <div class="docgen-card-head is-clickable" @click="configCollapsed = !configCollapsed">
            <div class="docgen-card-title-group">
              <i :class="configCollapsed ? 'el-icon-arrow-right' : 'el-icon-arrow-down'"></i>
              <span class="docgen-card-title">生成参数配置</span>
              <span class="docgen-card-hint">
                {{ currentTemplateName }} · 权重 {{ weightSummaryText }}
              </span>
            </div>
            <span class="docgen-toggle-text">{{ configCollapsed ? '展开配置' : '收起配置' }}</span>
          </div>

          <div v-show="!configCollapsed" class="docgen-card-body">
            <!-- 项目核心只读信息回显 -->
            <div v-if="tender" class="docgen-project-strip">
              <span><b>编号：</b>{{ tender.project_number || '—' }}</span>
              <span><b>设备：</b>{{ tender.equipment_name || '—' }}</span>
              <span><b>型号：</b>{{ tender.model || '—' }}</span>
              <span><b>数量：</b>{{ tender.quantity != null ? tender.quantity : '—' }}</span>
              <span><b>截止：</b>{{ formatDate(tender.deadline) || '—' }}</span>
              <span><b>保证金：</b>{{ tender.deposit != null ? tender.deposit + ' 元' : '—' }}</span>
            </div>

            <el-form :model="configForm" label-width="96px" size="small" class="docgen-form" @submit.native.prevent>
              <!-- 模板选择 -->
              <el-form-item label="采购模板">
                <el-radio-group v-model="configForm.template_id" :disabled="busy" @change="onTemplateChange">
                  <el-radio-button
                    v-for="tpl in templates"
                    :key="tpl.template_id"
                    :label="tpl.template_id"
                  >{{ tpl.short_name || tpl.name }}</el-radio-button>
                </el-radio-group>
                <div v-if="currentTemplateDesc" class="docgen-field-tip">{{ currentTemplateDesc }}</div>
              </el-form-item>

              <!-- 扩展参数 -->
              <el-row :gutter="12">
                <el-col :span="12">
                  <el-form-item label="最高投标限价">
                    <el-input
                      v-model.trim="configForm.budget_limit"
                      placeholder="如 500000"
                      clearable
                      :disabled="busy"
                    >
                      <template slot="append">元</template>
                    </el-input>
                  </el-form-item>
                </el-col>
                <el-col :span="12">
                  <el-form-item label="交货期">
                    <el-input
                      v-model.trim="configForm.delivery_period"
                      placeholder="如 合同签订后30日内"
                      clearable
                      :disabled="busy"
                    />
                  </el-form-item>
                </el-col>
                <el-col :span="12">
                  <el-form-item label="质保期">
                    <el-input
                      v-model.trim="configForm.warranty_period"
                      placeholder="如 验收合格后24个月"
                      clearable
                      :disabled="busy"
                    />
                  </el-form-item>
                </el-col>
                <el-col :span="12">
                  <el-form-item label="付款方式">
                    <el-input
                      v-model.trim="configForm.payment_terms"
                      placeholder="如 验收合格后付90%，质保期满付10%"
                      clearable
                      :disabled="busy"
                    />
                  </el-form-item>
                </el-col>
              </el-row>

              <!-- 评分权重配置 -->
              <el-form-item label="评分权重">
                <div class="docgen-weights-row">
                  <div class="docgen-weight-box">
                    <span class="docgen-weight-label">价格分</span>
                    <el-input-number
                      v-model="configForm.scoring_weights.price"
                      :min="0"
                      :max="100"
                      :step="5"
                      size="mini"
                      controls-position="right"
                      :disabled="busy"
                    />
                  </div>
                  <div class="docgen-weight-box">
                    <span class="docgen-weight-label">技术分</span>
                    <el-input-number
                      v-model="configForm.scoring_weights.technical"
                      :min="0"
                      :max="100"
                      :step="5"
                      size="mini"
                      controls-position="right"
                      :disabled="busy"
                    />
                  </div>
                  <div class="docgen-weight-box">
                    <span class="docgen-weight-label">商务分</span>
                    <el-input-number
                      v-model="configForm.scoring_weights.commercial"
                      :min="0"
                      :max="100"
                      :step="5"
                      size="mini"
                      controls-position="right"
                      :disabled="busy"
                    />
                  </div>
                </div>
                <div class="docgen-weight-sum" :class="{ 'is-invalid': !isWeightValid }">
                  <i :class="isWeightValid ? 'el-icon-success' : 'el-icon-warning'"></i>
                  <span v-if="isWeightValid">当前权重总和：{{ weightSum }} 分（符合满分 100 分要求）</span>
                  <span v-else>当前权重总和：{{ weightSum }} 分 — 评分权重总和必须等于 100 分，请调整！</span>
                </div>
              </el-form-item>

              <!-- 资格要求多选勾选框 -->
              <el-form-item label="资格要求">
                <el-checkbox-group v-model="configForm.qualifications" class="docgen-qual-group" :disabled="busy">
                  <el-checkbox
                    v-for="qual in qualificationOptions"
                    :key="qual"
                    :label="qual"
                    class="docgen-qual-item"
                  >{{ qual }}</el-checkbox>
                </el-checkbox-group>
              </el-form-item>

              <!-- 生成主按钮 -->
              <el-form-item class="docgen-generate-row">
                <el-button
                  type="primary"
                  size="medium"
                  class="docgen-generate-btn"
                  :loading="generating"
                  :disabled="busy || !isWeightValid"
                  @click="handleGenerate"
                >
                  {{ generating ? '正在填充标准模板与自查，请稍候...' : '🤖 AI 生成招标文件草稿' }}
                </el-button>
                <div v-if="generating" class="docgen-progress-tip">
                  <i class="el-icon-loading"></i>
                  正在基于项目结构化字段填充标准模板、生成智能定制条款并运行合规自查，预计需 15~60 秒…
                </div>
              </el-form-item>
            </el-form>
          </div>
        </div>

        <!-- 2. 分章节编辑区 -->
        <div v-if="editableSections.length" class="docgen-card">
          <div class="docgen-card-head">
            <div class="docgen-card-title-group">
              <i class="el-icon-edit-outline"></i>
              <span class="docgen-card-title">招标文件正文（共 {{ editableSections.length }} 章）</span>
              <el-tag v-if="hasUnsavedChanges" type="warning" size="mini">有未保存修改</el-tag>
            </div>
            <div class="docgen-section-tools">
              <el-button type="text" size="mini" @click="expandAllChapters">全部展开</el-button>
              <el-button type="text" size="mini" @click="collapseAllChapters">全部折叠</el-button>
            </div>
          </div>

          <div class="docgen-legend">
            <span class="docgen-legend-label">生成来源说明：</span>
            <span class="docgen-badge badge-high">高置信 · 模板确定性填充</span>
            <span class="docgen-badge badge-medium">中置信 · 智能定制建议</span>
            <span class="docgen-badge badge-low">低置信 · 草案请人工核实</span>
          </div>

          <el-collapse v-model="activeChapters" class="docgen-chapters">
            <el-collapse-item
              v-for="(sec, idx) in editableSections"
              :key="sec.key"
              :name="sec.key"
            >
              <template slot="title">
                <div class="docgen-chapter-head">
                  <span class="docgen-chapter-title">{{ formatChapterTitle(sec, idx) }}</span>
                  <div class="docgen-chapter-badges">
                    <span v-if="isChapterDirty(sec)" class="docgen-dirty-dot">已修改</span>
                    <span
                      v-if="chapterIssueCount(sec) > 0"
                      class="docgen-issue-count"
                    >自查 {{ chapterIssueCount(sec) }} 项</span>
                    <span class="docgen-badge" :class="confidenceBadgeClass(sec.confidence)">
                      {{ confidenceBadgeText(sec.confidence) }}
                    </span>
                  </div>
                </div>
              </template>
              <div class="docgen-chapter-editor">
                <el-input
                  v-model="sec.content"
                  type="textarea"
                  :autosize="{ minRows: 6, maxRows: 18 }"
                  placeholder="请输入章节正文内容"
                  :disabled="busy"
                />
                <div class="docgen-chapter-meta">
                  <span>字数：{{ (sec.content || '').length }}</span>
                  <el-button
                    v-if="isChapterDirty(sec)"
                    type="text"
                    size="mini"
                    :disabled="busy"
                    @click="revertChapter(sec)"
                  >撤销本章修改</el-button>
                </div>
              </div>
            </el-collapse-item>
          </el-collapse>
        </div>

        <!-- 尚未生成草稿时的空引导 -->
        <div v-else-if="!loadingInit && !generating" class="docgen-empty-guide">
          <i class="el-icon-document-add"></i>
          <p class="docgen-empty-title">尚未生成招标文件草稿</p>
          <p class="docgen-empty-desc">
            请在上方确认模板类型、最高投标限价、交货/质保/付款条款、评分权重与资格要求，点击「生成招标文件草稿」一键生成 6 章标准招标文件并自动执行合规自查。
          </p>
        </div>

        <!-- 3. 合规自查报告区 -->
        <div v-if="currentDraft" class="docgen-card">
          <div class="docgen-card-head">
            <div class="docgen-card-title-group">
              <i class="el-icon-finished"></i>
              <span class="docgen-card-title">招标文件合规自查报告</span>
            </div>
            <el-button
              type="text"
              size="mini"
              icon="el-icon-search"
              :loading="auditing"
              :disabled="busy"
              @click="handleAudit"
            >重新自查</el-button>
          </div>

          <div class="docgen-card-body">
            <!-- 汇总横幅 -->
            <div class="docgen-audit-summary" :class="auditSummaryClass">
              <i :class="auditSummaryIcon"></i>
              <div class="docgen-audit-summary-text">
                <div class="docgen-audit-headline">{{ auditHeadline }}</div>
                <div v-if="auditReport && auditReport.summary" class="docgen-audit-sub">{{ auditReport.summary }}</div>
              </div>
            </div>

            <!-- 问题逐条列表 -->
            <div v-if="auditIssues.length" class="docgen-audit-list">
              <div
                v-for="(issue, idx) in auditIssues"
                :key="idx"
                class="docgen-audit-item"
                :class="'is-' + issue.severity"
              >
                <div class="docgen-audit-item-head">
                  <el-tag :type="issue.isHardRule ? 'danger' : 'warning'" size="mini" effect="dark">
                    {{ issue.isHardRule ? '硬规则' : 'AI 软规则' }}
                  </el-tag>
                  <el-tag :type="severityTagType(issue.severity)" size="mini" plain>
                    {{ severityLabel(issue.severity) }}
                  </el-tag>
                  <span v-if="issue.chapter" class="docgen-audit-chapter">{{ issue.chapter }}</span>
                  <span v-if="issue.ruleCode" class="docgen-audit-code">{{ issue.ruleCode }}</span>
                </div>
                <div class="docgen-audit-msg">
                  <b>问题描述：</b>{{ issue.message }}
                </div>
                <div v-if="issue.suggestion" class="docgen-audit-fix">
                  <b>整改建议：</b>{{ issue.suggestion }}
                </div>
              </div>
            </div>
            <div v-else class="docgen-audit-empty">
              未发现合规错误或风险警告，可放心导出 Word 或发布入库 RAG。
            </div>
          </div>
        </div>
      </div>

      <!-- ── 底部固定操作栏 ── -->
      <div v-if="currentDraft" class="docgen-footer">
        <div class="docgen-footer-left">
          <el-button
            size="small"
            icon="el-icon-check"
            :loading="saving"
            :disabled="busy"
            @click="handleSave(false)"
          >保存修改</el-button>
          <el-button
            size="small"
            type="warning"
            plain
            :loading="auditing"
            :disabled="busy"
            @click="handleAudit"
          >🔍 重新 AI 自查</el-button>
        </div>
        <div class="docgen-footer-right">
          <el-button
            size="small"
            type="info"
            plain
            :loading="exporting"
            :disabled="busy"
            @click="handleExport"
          >📥 导出 Word (.docx)</el-button>
          <el-button
            size="small"
            type="success"
            :loading="publishing"
            :disabled="busy"
            @click="handlePublish"
          >🚀 确认发布并自动入库 RAG</el-button>
        </div>
      </div>
    </div>
  </el-drawer>
</template>

<script>
import { docGenApi } from '@/services/api'

const DEFAULT_TEMPLATES = [
  {
    template_id: 'public_tender',
    name: '公开招标',
    tender_method: 'public',
    description: '适用于公开向社会发布招标公告的标准设备/货物采购项目（含完整 6 章结构）'
  },
  {
    template_id: 'invited_tender',
    name: '邀请招标',
    tender_method: 'invited',
    description: '适用于定向向具备资质的特定供应商发出投标邀请书的采购项目'
  },
  {
    template_id: 'competitive_negotiation',
    name: '竞争性谈判',
    tender_method: 'negotiation',
    description: '适用于技术复杂或采购周期紧迫、通过多轮谈判确定最终技术与报价的项目'
  }
]

const QUALIFICATION_OPTIONS = [
  '具有独立承担民事责任的能力（有效营业执照）',
  '具有良好的商业信誉和健全的财务会计制度',
  '具有履行合同所必需的设备和专业技术能力',
  '有依法缴纳税收和社会保障资金的良好记录',
  '参加采购活动前三年内在经营活动中没有重大违法记录',
  '未被列入失信被执行人、重大税收违法失信主体及政府采购严重违法失信行为记录名单',
  '本项目不接受联合体投标',
  '具备所投产品相关行业资质证书或原厂授权证明'
]

const DEFAULT_QUALIFICATIONS = QUALIFICATION_OPTIONS.slice(0, 6)

const STATUS_META = {
  draft: { label: '草稿', type: 'info' },
  audited: { label: '已自查', type: 'warning' },
  confirmed: { label: '已发布入库', type: 'success' },
  published: { label: '已发布入库', type: 'success' }
}

function safeJsonParse(val) {
  if (typeof val !== 'string') return val
  const trimmed = val.trim()
  if (!trimmed) return null
  try {
    return JSON.parse(trimmed)
  } catch (e) {
    return null
  }
}

export default {
  name: 'TenderDocGenModal',
  props: {
    visible: {
      type: Boolean,
      default: false
    },
    tender: {
      type: Object,
      default: null
    }
  },
  data() {
    return {
      viewportWidth: typeof window !== 'undefined' ? window.innerWidth : 1280,
      loadingInit: false,
      generating: false,
      saving: false,
      auditing: false,
      exporting: false,
      publishing: false,
      configCollapsed: false,
      templates: DEFAULT_TEMPLATES.slice(),
      qualificationOptions: QUALIFICATION_OPTIONS.slice(),
      drafts: [],
      selectedDraftId: null,
      currentDraft: null,
      sectionsShape: 'array',
      editableSections: [],
      activeChapters: [],
      auditReport: null,
      configForm: this.createEmptyConfigForm(null)
    }
  },
  computed: {
    drawerSize() {
      return this.viewportWidth < 760 ? '96%' : '720px'
    },
    busy() {
      return this.loadingInit || this.generating || this.saving || this.auditing || this.exporting || this.publishing
    },
    tenderId() {
      return this.tender && this.tender.id ? this.tender.id : null
    },
    tenderLabel() {
      if (!this.tender) return ''
      return [this.tender.project_number, this.tender.equipment_name].filter(Boolean).join(' · ')
    },
    currentTemplateObj() {
      const target = this.configForm.template_id
      for (let i = 0; i < this.templates.length; i += 1) {
        if (this.templates[i].template_id === target) return this.templates[i]
      }
      return this.templates[0] || null
    },
    currentTemplateName() {
      return (this.currentTemplateObj && this.currentTemplateObj.name) || '公开招标'
    },
    currentTemplateDesc() {
      return (this.currentTemplateObj && this.currentTemplateObj.description) || ''
    },
    weightSum() {
      const w = this.configForm.scoring_weights || {}
      const p = Number(w.price) || 0
      const t = Number(w.technical) || 0
      const c = Number(w.commercial) || 0
      return Math.round((p + t + c) * 100) / 100
    },
    isWeightValid() {
      return this.weightSum === 100
    },
    weightSummaryText() {
      const w = this.configForm.scoring_weights || {}
      return `价格${Number(w.price) || 0} / 技术${Number(w.technical) || 0} / 商务${Number(w.commercial) || 0}`
    },
    hasUnsavedChanges() {
      return this.editableSections.some(sec => sec.content !== sec.originalContent)
    },
    auditIssues() {
      const report = this.auditReport
      if (!report || typeof report !== 'object') return []
      const rawList = Array.isArray(report.issues)
        ? report.issues
        : (Array.isArray(report.items) ? report.items : (Array.isArray(report.findings) ? report.findings : []))
      return rawList.map(item => this.normalizeAuditIssue(item))
    },
    auditErrorCount() {
      if (this.auditReport && typeof this.auditReport.error_count === 'number') {
        return this.auditReport.error_count
      }
      return this.auditIssues.filter(item => item.severity === 'error').length
    },
    auditWarningCount() {
      if (this.auditReport && typeof this.auditReport.warning_count === 'number') {
        return this.auditReport.warning_count
      }
      return this.auditIssues.filter(item => item.severity === 'warning').length
    },
    auditPassed() {
      if (this.auditReport && typeof this.auditReport.passed === 'boolean') {
        return this.auditReport.passed
      }
      if (this.currentDraft && typeof this.currentDraft.audit_passed === 'boolean') {
        return this.currentDraft.audit_passed
      }
      return this.auditErrorCount === 0
    },
    auditHeadline() {
      if (!this.auditReport) {
        return '暂无自查报告，可点击「重新 AI 自查」执行全面校验'
      }
      if (this.auditErrorCount === 0 && this.auditWarningCount === 0 && this.auditPassed) {
        return '自查通过 · 发现 0 个错误、0 个警告'
      }
      if (this.auditPassed) {
        return `自查通过 · 发现 ${this.auditErrorCount} 个错误、${this.auditWarningCount} 个警告`
      }
      return `自查未通过 · 发现 ${this.auditErrorCount} 个错误、${this.auditWarningCount} 个警告`
    },
    auditSummaryClass() {
      if (!this.auditReport) return 'is-info'
      if (!this.auditPassed || this.auditErrorCount > 0) return 'is-error'
      if (this.auditWarningCount > 0) return 'is-warning'
      return 'is-pass'
    },
    auditSummaryIcon() {
      if (!this.auditReport) return 'el-icon-info'
      if (!this.auditPassed || this.auditErrorCount > 0) return 'el-icon-error'
      if (this.auditWarningCount > 0) return 'el-icon-warning'
      return 'el-icon-success'
    }
  },
  watch: {
    visible(val) {
      if (val) {
        this.resetForTender()
        this.loadInitialData(false)
      }
    },
    tender(newVal, oldVal) {
      const newId = newVal && newVal.id
      const oldId = oldVal && oldVal.id
      if (this.visible && newId && newId !== oldId) {
        this.resetForTender()
        this.loadInitialData(false)
      }
    }
  },
  mounted() {
    window.addEventListener('resize', this.onResize)
  },
  beforeDestroy() {
    window.removeEventListener('resize', this.onResize)
  },
  methods: {
    onResize() {
      this.viewportWidth = window.innerWidth
    },
    createEmptyConfigForm(tender) {
      const t = tender || {}
      return {
        template_id: 'public_tender',
        budget_limit: t.budget_limit != null && t.budget_limit !== '' ? String(t.budget_limit) : '',
        delivery_period: t.delivery_period || '',
        warranty_period: t.warranty_period || '',
        payment_terms: t.payment_terms || '',
        scoring_weights: {
          price: 30,
          technical: 50,
          commercial: 20
        },
        qualifications: DEFAULT_QUALIFICATIONS.slice()
      }
    },
    resetForTender() {
      this.drafts = []
      this.selectedDraftId = null
      this.currentDraft = null
      this.sectionsShape = 'array'
      this.editableSections = []
      this.activeChapters = []
      this.auditReport = null
      this.configCollapsed = false
      this.configForm = this.createEmptyConfigForm(this.tender)
    },
    handleClose() {
      if (this.busy) return
      if (this.visible) {
        this.$emit('update:visible', false)
      }
    },
    extractErrorMessage(err, fallback) {
      if (err && err.response && err.response.data) {
        const d = err.response.data
        if (typeof d === 'string' && d.trim()) return d.trim()
        if (d.message) return d.message
        if (d.error) return d.error
      }
      return (err && err.message) || fallback
    },
    formatDate(val) {
      if (!val) return ''
      if (typeof val === 'string') return val.slice(0, 10)
      const d = new Date(val)
      if (isNaN(d.getTime())) return ''
      const m = String(d.getMonth() + 1).padStart(2, '0')
      const day = String(d.getDate()).padStart(2, '0')
      return `${d.getFullYear()}-${m}-${day}`
    },
    formatDateTime(val) {
      if (!val) return ''
      if (typeof val === 'string') return val.replace('T', ' ').slice(0, 16)
      return ''
    },
    draftStatusLabel(status) {
      const key = String(status || 'draft').toLowerCase()
      return (STATUS_META[key] && STATUS_META[key].label) || status || '草稿'
    },
    draftStatusType(status) {
      const key = String(status || 'draft').toLowerCase()
      return (STATUS_META[key] && STATUS_META[key].type) || 'info'
    },
    templateNameById(templateId) {
      for (let i = 0; i < this.templates.length; i += 1) {
        if (this.templates[i].template_id === templateId) {
          return this.templates[i].name
        }
      }
      return templateId || '公开招标'
    },
    formatDraftOption(draft) {
      const ver = draft.version != null ? `v${draft.version}` : `#${draft.id}`
      const tpl = this.templateNameById(draft.template_id)
      const st = this.draftStatusLabel(draft.status)
      const time = this.formatDateTime(draft.updated_at || draft.created_at)
      return [ver, tpl, st, time].filter(Boolean).join(' · ')
    },

    // ── 数据归一化（对齐后端 TenderDocDraft / Python DocGen 返回结构） ──
    normalizeTemplates(raw) {
      const list = Array.isArray(raw)
        ? raw
        : (raw && Array.isArray(raw.templates) ? raw.templates : (raw && Array.isArray(raw.items) ? raw.items : []))
      if (!list.length) return DEFAULT_TEMPLATES.slice()
      return list.map((item, idx) => {
        const obj = item && typeof item === 'object' ? item : {}
        const fallback = DEFAULT_TEMPLATES[idx] || DEFAULT_TEMPLATES[0]
        const fullName = obj.name || obj.label || obj.title || fallback.name
        const shortName = obj.procurement_method || fullName
        const descText = obj.description || obj.desc || ''
        return {
          template_id: obj.template_id || obj.id || obj.template_type || obj.type || obj.code || fallback.template_id,
          name: fullName,
          short_name: shortName,
          tender_method: obj.tender_method || obj.method || fallback.tender_method || 'public',
          description: obj.procurement_method && fullName !== obj.procurement_method
            ? `${fullName}：${descText}`
            : descText,
          default_scoring_weights: obj.default_scoring_weights || obj.scoring_weights || null
        }
      })
    },
    normalizeSections(rawSections) {
      const parsed = safeJsonParse(rawSections)
      let shape = 'array'
      let list = []
      if (Array.isArray(parsed)) {
        shape = 'array'
        list = parsed
      } else if (parsed && typeof parsed === 'object') {
        if (Array.isArray(parsed.sections)) {
          shape = 'array'
          list = parsed.sections
        } else if (Array.isArray(parsed.chapters)) {
          shape = 'array'
          list = parsed.chapters
        } else {
          shape = 'object'
          list = Object.keys(parsed).map((k, idx) => {
            const val = parsed[k]
            if (val && typeof val === 'object') {
              return Object.assign({ key: k, order: idx + 1 }, val)
            }
            return { key: k, order: idx + 1, title: k, content: String(val || '') }
          })
        }
      }
      const normalized = list.map((sec, idx) => {
        const obj = sec && typeof sec === 'object' ? sec : {}
        const rawConf = String(obj.confidence || obj.confidence_level || 'MEDIUM').toUpperCase()
        const confidence = rawConf === 'HIGH' || rawConf === 'MEDIUM' || rawConf === 'LOW' ? rawConf : 'MEDIUM'
        const content = typeof obj.content === 'string'
          ? obj.content
          : (typeof obj.body === 'string' ? obj.body : (typeof obj.text === 'string' ? obj.text : ''))
        return {
          key: String(obj.key || obj.section_key || obj.id || ('chapter_' + (idx + 1))),
          order: Number(obj.order || obj.chapter_no || obj.index || (idx + 1)),
          title: obj.title || obj.name || obj.chapter_title || ('第' + (idx + 1) + '章'),
          content,
          originalContent: content,
          confidence,
          raw: Object.assign({}, obj)
        }
      })
      normalized.sort((a, b) => a.order - b.order)
      return { shape, list: normalized }
    },
    normalizeAuditIssue(raw) {
      const item = raw && typeof raw === 'object' ? raw : {}
      const rawType = String(item.rule_type || item.source || item.type || item.category || '').toLowerCase()
      const isHardRule = item.is_hard_rule === true ||
        rawType.indexOf('hard') !== -1 ||
        rawType === 'deterministic' ||
        rawType === 'rule'
      const rawSev = String(item.severity || item.level || 'warning').toLowerCase()
      let severity = 'warning'
      if (rawSev === 'error' || rawSev === 'high' || rawSev === 'critical' || rawSev === 'fatal') {
        severity = 'error'
      } else if (rawSev === 'info' || rawSev === 'low' || rawSev === 'notice') {
        severity = 'info'
      }
      return {
        isHardRule,
        severity,
        chapter: item.chapter || item.section_title || item.chapter_title || item.section || item.section_key || '',
        ruleCode: item.rule || item.rule_code || item.code || item.rule_id || '',
        message: item.message || item.description || item.detail || item.issue || '存在潜在合规风险',
        suggestion: item.suggestion || item.fix_suggestion || item.recommendation || item.advice || ''
      }
    },
    normalizeDraft(raw) {
      if (!raw || typeof raw !== 'object') return null
      const draftObj = raw.draft && typeof raw.draft === 'object' ? raw.draft : raw
      const sectionsRaw = draftObj.sections || draftObj.chapters || draftObj.sections_json || draftObj.content_json || []
      const parsedSections = this.normalizeSections(sectionsRaw)
      const auditRaw = draftObj.audit_report || draftObj.audit || draftObj.audit_json || draftObj.audit_result || draftObj.self_audit || raw.audit_report || raw.audit || null
      const paramsRaw = draftObj.input_params || draftObj.params || draftObj.generation_params || draftObj.config || null
      return {
        id: draftObj.id || draftObj.draft_id,
        tender_id: draftObj.tender_id || this.tenderId,
        version: draftObj.version != null ? draftObj.version : (draftObj.version_no != null ? draftObj.version_no : 1),
        template_id: draftObj.template_id || draftObj.template_type || draftObj.template || 'public_tender',
        title: draftObj.title || draftObj.doc_title || '',
        status: draftObj.status || 'draft',
        audit_passed: typeof draftObj.audit_passed === 'boolean' ? draftObj.audit_passed : null,
        sectionsShape: parsedSections.shape,
        sections: parsedSections.list,
        audit_report: safeJsonParse(auditRaw),
        input_params: safeJsonParse(paramsRaw),
        published_doc_id: draftObj.published_doc_id || draftObj.rag_doc_id || null,
        created_at: draftObj.created_at || '',
        updated_at: draftObj.updated_at || ''
      }
    },

    // ── 初始化加载模板与历史草稿 ──
    async loadInitialData(keepSelection) {
      if (!this.tenderId) return
      this.loadingInit = true
      try {
        const [tplRes, draftsRes] = await Promise.all([
          docGenApi.getTemplates().catch(() => null),
          docGenApi.listDrafts(this.tenderId).catch(() => [])
        ])
        this.templates = this.normalizeTemplates(tplRes)
        if (this.templates.length && !this.templates.some(t => t.template_id === this.configForm.template_id)) {
          this.configForm.template_id = this.templates[0].template_id
        }

        const rawDraftList = Array.isArray(draftsRes)
          ? draftsRes
          : (draftsRes && Array.isArray(draftsRes.drafts) ? draftsRes.drafts : (draftsRes && Array.isArray(draftsRes.items) ? draftsRes.items : []))
        const normalizedList = rawDraftList
          .map(d => this.normalizeDraft(d))
          .filter(d => d && d.id != null)
        normalizedList.sort((a, b) => {
          if (b.version !== a.version) return b.version - a.version
          return Number(b.id) - Number(a.id)
        })
        this.drafts = normalizedList

        if (normalizedList.length) {
          let target = normalizedList[0]
          if (keepSelection && this.selectedDraftId != null) {
            const matched = normalizedList.find(d => d.id === this.selectedDraftId)
            if (matched) target = matched
          }
          this.applyDraft(target, true)
        } else {
          this.currentDraft = null
          this.selectedDraftId = null
          this.sectionsShape = 'array'
          this.editableSections = []
          this.auditReport = null
          this.configCollapsed = false
        }
      } catch (err) {
        this.$message.error(this.extractErrorMessage(err, '加载模板与草稿失败'))
      } finally {
        this.loadingInit = false
      }
    },

    applyDraft(draft, autoCollapseConfig) {
      if (!draft) return
      this.currentDraft = draft
      this.selectedDraftId = draft.id
      this.sectionsShape = draft.sectionsShape || 'array'
      this.editableSections = (draft.sections || []).map(sec => Object.assign({}, sec, {
        originalContent: sec.content
      }))
      this.auditReport = draft.audit_report || null
      // 默认展开第一章便于审阅
      this.activeChapters = this.editableSections.length ? [this.editableSections[0].key] : []
      this.echoParamsFromDraft(draft)
      if (autoCollapseConfig) {
        this.configCollapsed = true
      }
    },

    echoParamsFromDraft(draft) {
      const base = this.createEmptyConfigForm(this.tender)
      const params = (draft && draft.input_params && typeof draft.input_params === 'object') ? draft.input_params : {}
      const tplId = (draft && draft.template_id) || params.template_id || params.template_type || base.template_id
      const validTpl = this.templates.some(t => t.template_id === tplId)
        ? tplId
        : (this.templates[0] ? this.templates[0].template_id : base.template_id)

      const weights = params.scoring_weights && typeof params.scoring_weights === 'object'
        ? params.scoring_weights
        : base.scoring_weights
      const rawQuals = Array.isArray(params.qualifications)
        ? params.qualifications
        : (Array.isArray(params.qualification_requirements) ? params.qualification_requirements : null)
      const quals = rawQuals && rawQuals.length ? rawQuals.slice() : base.qualifications

      this.configForm = {
        template_id: validTpl,
        budget_limit: params.budget_limit != null && params.budget_limit !== ''
          ? String(params.budget_limit)
          : base.budget_limit,
        delivery_period: params.delivery_period || base.delivery_period,
        warranty_period: params.warranty_period || base.warranty_period,
        payment_terms: params.payment_terms || base.payment_terms,
        scoring_weights: {
          price: weights.price != null ? Number(weights.price) : 30,
          technical: weights.technical != null ? Number(weights.technical) : 50,
          commercial: weights.commercial != null ? Number(weights.commercial) : 20
        },
        qualifications: quals
      }
      quals.forEach(q => {
        if (q && this.qualificationOptions.indexOf(q) === -1) {
          this.qualificationOptions.push(q)
        }
      })
    },

    onSelectDraft(draftId) {
      const found = this.drafts.find(d => d.id === draftId)
      if (found) {
        this.applyDraft(found, false)
      }
    },

    onTemplateChange() {
      const tpl = this.currentTemplateObj
      if (tpl && tpl.default_scoring_weights && typeof tpl.default_scoring_weights === 'object') {
        const w = tpl.default_scoring_weights
        const p = Number(w.price) || 0
        const t = Number(w.technical) || 0
        const c = Number(w.commercial) || 0
        if (p + t + c === 100) {
          this.configForm.scoring_weights = { price: p, technical: t, commercial: c }
        }
      }
    },

    startNewDraft() {
      this.currentDraft = null
      this.selectedDraftId = null
      this.sectionsShape = 'array'
      this.editableSections = []
      this.activeChapters = []
      this.auditReport = null
      this.configForm = this.createEmptyConfigForm(this.tender)
      if (this.templates.length && !this.templates.some(t => t.template_id === this.configForm.template_id)) {
        this.configForm.template_id = this.templates[0].template_id
      }
      this.configCollapsed = false
    },

    // ── 章节辅助 ──
    formatChapterTitle(sec, idx) {
      if (sec.title) return sec.title
      return `第${idx + 1}章`
    },
    confidenceBadgeClass(confidence) {
      const c = String(confidence || 'MEDIUM').toUpperCase()
      if (c === 'HIGH') return 'badge-high'
      if (c === 'LOW') return 'badge-low'
      return 'badge-medium'
    },
    confidenceBadgeText(confidence) {
      const c = String(confidence || 'MEDIUM').toUpperCase()
      if (c === 'HIGH') return '高置信 · 模板确定性填充'
      if (c === 'LOW') return '低置信 · 草案请人工核实'
      return '中置信 · 智能定制建议'
    },
    isChapterDirty(sec) {
      return sec.content !== sec.originalContent
    },
    revertChapter(sec) {
      sec.content = sec.originalContent
    },
    expandAllChapters() {
      this.activeChapters = this.editableSections.map(s => s.key)
    },
    collapseAllChapters() {
      this.activeChapters = []
    },
    chapterIssueCount(sec) {
      if (!this.auditIssues.length || !sec) return 0
      const title = String(sec.title || '').trim()
      const key = String(sec.key || '').trim()
      return this.auditIssues.filter(issue => {
        const ch = String(issue.chapter || '').trim()
        if (!ch) return false
        return (title && (ch.indexOf(title) !== -1 || title.indexOf(ch) !== -1)) || (key && ch === key)
      }).length
    },
    severityTagType(severity) {
      if (severity === 'error') return 'danger'
      if (severity === 'warning') return 'warning'
      return 'info'
    },
    severityLabel(severity) {
      if (severity === 'error') return '错误'
      if (severity === 'warning') return '警告'
      return '提示'
    },

    // ── 构造请求载荷（严格对齐后端 TenderDocGenRequest / TenderDocDraftUpdateRequest） ──
    validateBudgetLimit() {
      const raw = (this.configForm.budget_limit || '').trim()
      if (!raw) return { valid: true, value: null }
      if (!/^\d+(\.\d{1,2})?$/.test(raw)) {
        return { valid: false, message: '最高投标限价请填写有效的非负数字（单位：元，最多两位小数，如 500000）' }
      }
      const num = Number(raw)
      if (!isFinite(num) || num < 0) {
        return { valid: false, message: '最高投标限价不能为负数' }
      }
      return { valid: true, value: num }
    },
    trimOrNull(val) {
      const s = typeof val === 'string' ? val.trim() : ''
      return s || null
    },
    resolveTenderMethod() {
      if (this.currentTemplateObj && this.currentTemplateObj.tender_method) {
        return this.currentTemplateObj.tender_method
      }
      const id = String(this.configForm.template_id || '').toLowerCase()
      if (id.indexOf('invited') !== -1) return 'invited'
      if (id.indexOf('negotiation') !== -1) return 'negotiation'
      return 'public'
    },
    buildGeneratePayload(budgetValue) {
      return {
        template_id: this.configForm.template_id,
        budget_limit: budgetValue,
        delivery_period: this.trimOrNull(this.configForm.delivery_period),
        warranty_period: this.trimOrNull(this.configForm.warranty_period),
        payment_terms: this.trimOrNull(this.configForm.payment_terms),
        tender_method: this.resolveTenderMethod(),
        scoring_weights: {
          price: Number(this.configForm.scoring_weights.price) || 0,
          technical: Number(this.configForm.scoring_weights.technical) || 0,
          commercial: Number(this.configForm.scoring_weights.commercial) || 0
        },
        qualifications: this.configForm.qualifications.slice()
      }
    },
    serializeSections() {
      if (this.sectionsShape === 'object') {
        const mapped = {}
        this.editableSections.forEach((sec, idx) => {
          mapped[sec.key] = Object.assign({}, sec.raw || {}, {
            key: sec.key,
            order: sec.order || (idx + 1),
            title: sec.title,
            content: sec.content,
            confidence: sec.confidence
          })
        })
        return mapped
      }
      return this.editableSections.map((sec, idx) => Object.assign({}, sec.raw || {}, {
        key: sec.key,
        order: sec.order || (idx + 1),
        title: sec.title,
        content: sec.content,
        confidence: sec.confidence
      }))
    },
    buildSectionsPayload(runAudit) {
      const payload = {
        sections: this.serializeSections()
      }
      if (typeof runAudit === 'boolean') {
        payload.run_audit = runAudit
      }
      return payload
    },

    // ── 生成草稿 ──
    async handleGenerate() {
      if (!this.tenderId) {
        this.$message.error('缺少招标项目信息')
        return
      }
      if (!this.isWeightValid) {
        this.$message.error(`评分权重总和必须等于 100 分（当前为 ${this.weightSum} 分）`)
        return
      }
      const budgetCheck = this.validateBudgetLimit()
      if (!budgetCheck.valid) {
        this.$message.error(budgetCheck.message)
        return
      }
      this.generating = true
      try {
        const res = await docGenApi.generateDraft(this.tenderId, this.buildGeneratePayload(budgetCheck.value))
        const draft = this.normalizeDraft(res)
        if (!draft) {
          throw new Error('后端未返回有效的草稿数据')
        }
        const existingIdx = this.drafts.findIndex(d => d.id === draft.id)
        if (existingIdx !== -1) {
          this.drafts.splice(existingIdx, 1, draft)
        } else {
          this.drafts.unshift(draft)
        }
        this.applyDraft(draft, true)
        this.$message.success('招标文件草稿已生成并完成 SelfAuditor 自查')
      } catch (err) {
        this.$message.error(this.extractErrorMessage(err, 'AI 生成招标文件草稿失败'))
      } finally {
        this.generating = false
      }
    },

    // ── 保存修改 ──
    async handleSave(silent) {
      if (!this.tenderId || !this.currentDraft || !this.currentDraft.id) return false
      this.saving = true
      try {
        const res = await docGenApi.updateDraft(this.tenderId, this.currentDraft.id, this.buildSectionsPayload(false))
        const updated = this.normalizeDraft(res)
        if (updated && updated.id != null) {
          const idx = this.drafts.findIndex(d => d.id === updated.id)
          if (idx !== -1) {
            this.drafts.splice(idx, 1, updated)
          }
          this.currentDraft = updated
          this.sectionsShape = updated.sectionsShape || this.sectionsShape
          this.editableSections = (updated.sections && updated.sections.length ? updated.sections : this.editableSections).map(sec => Object.assign({}, sec, {
            originalContent: sec.content
          }))
          if (updated.audit_report) {
            this.auditReport = updated.audit_report
          }
        } else {
          this.editableSections.forEach(sec => {
            sec.originalContent = sec.content
          })
        }
        if (!silent) {
          this.$message.success('草稿修改已保存')
        }
        return true
      } catch (err) {
        this.$message.error(this.extractErrorMessage(err, '保存修改失败'))
        return false
      } finally {
        this.saving = false
      }
    },

    // ── 重新 AI 自查 ──
    async handleAudit() {
      if (!this.tenderId || !this.currentDraft || !this.currentDraft.id) return
      // 后端 auditDraft 会读取已持久化的草稿章节，如有未保存修改先自动落盘，确保自查结果反映最新编辑
      if (this.hasUnsavedChanges) {
        const saved = await this.handleSave(true)
        if (!saved) return
      }
      this.auditing = true
      try {
        const res = await docGenApi.auditDraft(this.tenderId, this.currentDraft.id, {})
        const report = (res && (res.audit || res.audit_report || res.audit_json))
          ? safeJsonParse(res.audit || res.audit_report || res.audit_json)
          : safeJsonParse(res)
        this.auditReport = report || null
        if (this.currentDraft) {
          this.currentDraft.audit_report = this.auditReport
          if (res && typeof res.audit_passed === 'boolean') {
            this.currentDraft.audit_passed = res.audit_passed
          }
          if (res && res.status) {
            this.currentDraft.status = res.status
          }
        }
        if (this.auditErrorCount === 0) {
          this.$message.success('自查完成：未发现错误项')
        } else {
          this.$message.warning(`自查完成：发现 ${this.auditErrorCount} 个错误、${this.auditWarningCount} 个警告`)
        }
      } catch (err) {
        this.$message.error(this.extractErrorMessage(err, '重新自查失败'))
      } finally {
        this.auditing = false
      }
    },

    // ── 导出 Word (.docx) ──
    async handleExport() {
      if (!this.tenderId || !this.currentDraft || !this.currentDraft.id) return
      if (this.hasUnsavedChanges) {
        const saved = await this.handleSave(true)
        if (!saved) return
      }
      this.exporting = true
      try {
        const baseName = [
          this.tender && this.tender.project_number,
          this.tender && this.tender.equipment_name,
          '招标文件',
          'v' + (this.currentDraft.version || 1)
        ].filter(Boolean).join('_')
        await docGenApi.downloadDocx(this.tenderId, this.currentDraft.id, baseName + '.docx')
        this.$message.success('Word (.docx) 文件已开始下载')
      } catch (err) {
        this.$message.error(this.extractErrorMessage(err, '导出 Word 文件失败'))
      } finally {
        this.exporting = false
      }
    },

    // ── 确认发布并自动入库 RAG ──
    async handlePublish() {
      if (!this.tenderId || !this.currentDraft || !this.currentDraft.id) return
      const warnLines = []
      if (this.hasUnsavedChanges) {
        warnLines.push('当前存在未保存的章节编辑，发布前将自动保存。')
      }
      if (this.auditErrorCount > 0) {
        warnLines.push(`SelfAuditor 自查仍存在 ${this.auditErrorCount} 个错误项，建议先整改再发布。`)
      }
      const confirmMsg = warnLines.length
        ? warnLines.join('\n') + '\n确认将当前草稿正式发布并自动入库 RAG 知识库？'
        : '确认将当前招标文件草稿正式发布，并自动生成 Word 入库到 RAG 知识库（用于智能问答与标书体检）？'

      try {
        await this.$confirm(confirmMsg, '确认发布并入库 RAG', {
          type: this.auditErrorCount > 0 ? 'warning' : 'info',
          confirmButtonText: '确认发布并入库',
          cancelButtonText: '再检查一下'
        })
      } catch (e) {
        return
      }

      if (this.hasUnsavedChanges) {
        const saved = await this.handleSave(true)
        if (!saved) return
      }

      this.publishing = true
      try {
        const result = await docGenApi.publishToRag(this.tenderId, this.currentDraft.id)
        if (this.currentDraft) {
          this.currentDraft.status = 'confirmed'
        }
        const idx = this.drafts.findIndex(d => d.id === this.currentDraft.id)
        if (idx !== -1) {
          this.drafts[idx].status = 'confirmed'
        }
        this.$message.success('发布成功！招标文件已自动渲染并入库 RAG 知识库')
        this.$emit('published', {
          tender: this.tender,
          draft: this.currentDraft,
          result
        })
      } catch (err) {
        this.$message.error(this.extractErrorMessage(err, '发布并入库 RAG 失败'))
      } finally {
        this.publishing = false
      }
    }
  }
}
</script>

<style>
.docgen-drawer .el-drawer__body {
  padding: 0;
  overflow: hidden;
  display: flex;
  flex-direction: column;
}
</style>

<style scoped>
.docgen-container {
  display: flex;
  flex-direction: column;
  flex: 1 1 auto;
  min-height: 0;
  height: 100%;
  background: #f5f7fa;
}

/* ── 头部 ── */
.docgen-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  padding: 14px 18px;
  background: #ffffff;
  border-bottom: 1px solid #ebeef5;
  flex: 0 0 auto;
}
.docgen-header-main {
  min-width: 0;
}
.docgen-title {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 16px;
  font-weight: 600;
  color: #303133;
}
.docgen-title i {
  font-size: 18px;
  color: #409eff;
}
.docgen-status-tag {
  margin-left: 4px;
}
.docgen-subtitle {
  margin-top: 4px;
  font-size: 12px;
  color: #909399;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.docgen-close {
  padding: 4px;
  font-size: 18px;
  color: #909399;
  flex: 0 0 auto;
}
.docgen-close:hover {
  color: #409eff;
}

/* ── 版本切换条 ── */
.docgen-version-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 8px 18px;
  background: #fafbfc;
  border-bottom: 1px solid #ebeef5;
  flex: 0 0 auto;
}
.docgen-version-left {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
  flex: 1 1 auto;
}
.docgen-version-label {
  font-size: 12px;
  font-weight: 600;
  color: #606266;
  flex: 0 0 auto;
}
.docgen-version-select {
  width: 300px;
  max-width: 100%;
}
.docgen-version-empty {
  font-size: 12px;
  color: #909399;
}
.docgen-version-actions {
  flex: 0 0 auto;
  display: flex;
  gap: 6px;
}

/* ── 主体滚动区 ── */
.docgen-body {
  flex: 1 1 auto;
  min-height: 0;
  overflow-y: auto;
  padding: 14px 18px 20px;
}

.docgen-card {
  background: #ffffff;
  border: 1px solid #ebeef5;
  border-radius: 6px;
  margin-bottom: 14px;
  overflow: hidden;
}
.docgen-card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 11px 14px;
  background: #fafafa;
  border-bottom: 1px solid #ebeef5;
}
.docgen-card-head.is-clickable {
  cursor: pointer;
  user-select: none;
}
.docgen-card-head.is-clickable:hover {
  background: #f2f6fc;
}
.docgen-card-title-group {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}
.docgen-card-title {
  font-size: 14px;
  font-weight: 600;
  color: #303133;
}
.docgen-card-hint {
  font-size: 12px;
  color: #909399;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.docgen-toggle-text {
  font-size: 12px;
  color: #409eff;
  flex: 0 0 auto;
}
.docgen-card-body {
  padding: 14px;
}

/* ── 项目信息条 ── */
.docgen-project-strip {
  display: flex;
  flex-wrap: wrap;
  gap: 8px 16px;
  padding: 8px 12px;
  margin-bottom: 14px;
  background: #f5f7fa;
  border-radius: 4px;
  font-size: 12px;
  color: #606266;
}
.docgen-project-strip b {
  color: #303133;
}

.docgen-form ::v-deep .el-form-item {
  margin-bottom: 12px;
}
.docgen-field-tip {
  margin-top: 4px;
  font-size: 12px;
  line-height: 1.5;
  color: #909399;
}

/* ── 评分权重 ── */
.docgen-weights-row {
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
}
.docgen-weight-box {
  display: flex;
  align-items: center;
  gap: 6px;
}
.docgen-weight-label {
  font-size: 12px;
  color: #606266;
}
.docgen-weight-box ::v-deep .el-input-number--mini {
  width: 96px;
}
.docgen-weight-sum {
  margin-top: 8px;
  padding: 5px 10px;
  border-radius: 4px;
  font-size: 12px;
  line-height: 1.5;
  color: #67c23a;
  background: #f0f9eb;
  border: 1px solid #e1f3d8;
  display: flex;
  align-items: center;
  gap: 6px;
}
.docgen-weight-sum.is-invalid {
  color: #f56c6c;
  background: #fef0f0;
  border-color: #fbc4c4;
  font-weight: 600;
}

/* ── 资格要求多选 ── */
.docgen-qual-group {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.docgen-qual-item {
  margin-left: 0 !important;
  margin-right: 0 !important;
  white-space: normal;
  line-height: 1.5;
}
.docgen-qual-item ::v-deep .el-checkbox__label {
  font-size: 12px;
  color: #606266;
  white-space: normal;
  vertical-align: top;
}

.docgen-generate-row {
  margin-top: 6px;
  margin-bottom: 0 !important;
}
.docgen-generate-btn {
  width: 100%;
  font-weight: 600;
}
.docgen-progress-tip {
  margin-top: 8px;
  padding: 6px 10px;
  border-radius: 4px;
  background: #ecf5ff;
  border: 1px solid #d9ecff;
  color: #409eff;
  font-size: 12px;
  line-height: 1.5;
}

/* ── 章节编辑区 ── */
.docgen-section-tools {
  display: flex;
  gap: 8px;
}
.docgen-legend {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  padding: 8px 14px;
  background: #fcfcfd;
  border-bottom: 1px solid #ebeef5;
  font-size: 12px;
}
.docgen-legend-label {
  color: #909399;
}
.docgen-badge {
  display: inline-block;
  padding: 1px 8px;
  border-radius: 10px;
  font-size: 11px;
  line-height: 18px;
  font-weight: 600;
  white-space: nowrap;
}
.badge-high {
  color: #529b2e;
  background: #f0f9eb;
  border: 1px solid #c2e7b0;
}
.badge-medium {
  color: #b88230;
  background: #fdf6ec;
  border: 1px solid #f5dab1;
}
.badge-low {
  color: #c45656;
  background: #fef0f0;
  border: 1px solid #fbc4c4;
}

.docgen-chapters {
  border-top: none;
  border-bottom: none;
}
.docgen-chapters ::v-deep .el-collapse-item__header {
  height: auto;
  min-height: 44px;
  line-height: 1.5;
  padding: 8px 14px;
}
.docgen-chapters ::v-deep .el-collapse-item__content {
  padding: 8px 14px 14px;
}
.docgen-chapter-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  width: 100%;
  padding-right: 8px;
}
.docgen-chapter-title {
  font-size: 13px;
  font-weight: 600;
  color: #303133;
}
.docgen-chapter-badges {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
  justify-content: flex-end;
}
.docgen-dirty-dot {
  font-size: 11px;
  color: #e6a23c;
  background: #fdf6ec;
  border: 1px solid #faecd8;
  border-radius: 3px;
  padding: 0 5px;
  line-height: 18px;
}
.docgen-issue-count {
  font-size: 11px;
  color: #f56c6c;
  background: #fef0f0;
  border: 1px solid #fbc4c4;
  border-radius: 3px;
  padding: 0 5px;
  line-height: 18px;
}
.docgen-chapter-editor ::v-deep textarea {
  font-size: 13px;
  line-height: 1.65;
  font-family: inherit;
}
.docgen-chapter-meta {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-top: 6px;
  font-size: 12px;
  color: #909399;
}

/* ── 空引导 ── */
.docgen-empty-guide {
  text-align: center;
  padding: 36px 24px;
  background: #ffffff;
  border: 1px dashed #dcdfe6;
  border-radius: 6px;
  color: #909399;
}
.docgen-empty-guide i {
  font-size: 38px;
  color: #c0c4cc;
}
.docgen-empty-title {
  margin: 10px 0 6px;
  font-size: 14px;
  font-weight: 600;
  color: #303133;
}
.docgen-empty-desc {
  margin: 0;
  font-size: 12px;
  line-height: 1.7;
}

/* ── SelfAuditor 自查报告区 ── */
.docgen-audit-summary {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 10px 12px;
  border-radius: 6px;
  margin-bottom: 12px;
}
.docgen-audit-summary i {
  font-size: 18px;
  margin-top: 1px;
  flex: 0 0 auto;
}
.docgen-audit-summary.is-pass {
  background: #f0f9eb;
  border: 1px solid #c2e7b0;
  color: #529b2e;
}
.docgen-audit-summary.is-warning {
  background: #fdf6ec;
  border: 1px solid #f5dab1;
  color: #b88230;
}
.docgen-audit-summary.is-error {
  background: #fef0f0;
  border: 1px solid #fbc4c4;
  color: #c45656;
}
.docgen-audit-summary.is-info {
  background: #f4f4f5;
  border: 1px solid #e9e9eb;
  color: #606266;
}
.docgen-audit-headline {
  font-size: 13px;
  font-weight: 600;
}
.docgen-audit-sub {
  margin-top: 4px;
  font-size: 12px;
  line-height: 1.5;
  opacity: 0.92;
}
.docgen-audit-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.docgen-audit-item {
  padding: 10px 12px;
  border-radius: 6px;
  background: #fafafa;
  border: 1px solid #ebeef5;
  border-left-width: 3px;
}
.docgen-audit-item.is-error {
  border-left-color: #f56c6c;
  background: #fff9f9;
}
.docgen-audit-item.is-warning {
  border-left-color: #e6a23c;
  background: #fffcf6;
}
.docgen-audit-item.is-info {
  border-left-color: #909399;
}
.docgen-audit-item-head {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  margin-bottom: 6px;
}
.docgen-audit-chapter {
  font-size: 12px;
  font-weight: 600;
  color: #303133;
}
.docgen-audit-code {
  font-size: 11px;
  color: #909399;
  font-family: var(--font-mono);
}
.docgen-audit-msg {
  font-size: 12px;
  color: #303133;
  line-height: 1.6;
  word-break: break-word;
}
.docgen-audit-fix {
  margin-top: 4px;
  font-size: 12px;
  color: #b88230;
  line-height: 1.6;
  word-break: break-word;
}
.docgen-audit-empty {
  text-align: center;
  padding: 12px 8px;
  font-size: 12px;
  color: #67c23a;
}

/* ── 底部操作栏 ── */
.docgen-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
  padding: 12px 18px;
  background: #ffffff;
  border-top: 1px solid #ebeef5;
  flex: 0 0 auto;
}
.docgen-footer-left,
.docgen-footer-right {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}
</style>
