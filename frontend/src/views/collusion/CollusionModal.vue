<template>
  <component
    :is="inline ? 'div' : 'el-dialog'"
    v-bind="containerProps"
    v-on="containerListeners"
  >
    <!-- 顶部操作栏与刷新 -->
    <div class="modal-top-bar">
      <div class="top-info">
        <span v-if="currentProjectNumber" class="tender-badge">{{ currentProjectNumber }}</span>
        <span v-else-if="!inline && currentTenderId" class="tender-badge">标段 #{{ currentTenderId }}</span>
        <span class="tender-name">{{ currentTenderTitle }}</span>
      </div>
      <div class="top-actions">
        <el-button
          type="primary"
          icon="el-icon-cpu"
          size="small"
          :loading="analyzing"
          @click="startAnalysis"
        >
          {{ hasReport ? '重新异步排查' : '发起异步串标排查' }}
        </el-button>
        <el-button
          icon="el-icon-refresh"
          size="small"
          :disabled="analyzing"
          @click="fetchReport"
        >
          刷新
        </el-button>
      </div>
    </div>

    <!-- 异步排查真实阶段进度条 -->
    <div v-if="taskRunning || taskProgress > 0" class="collusion-progress-card">
      <div class="progress-head">
        <span>
          <i :class="taskFailed ? 'el-icon-circle-close' : (taskProgress === 100 ? 'el-icon-circle-check' : 'el-icon-loading')"></i>
          围标串标智能穿透排查进度
        </span>
        <el-tag size="mini" :type="taskFailed ? 'danger' : (taskProgress === 100 ? 'success' : 'primary')">
          {{ taskFailed ? '失败' : (taskProgress === 100 ? '已完成' : taskProgress + '%') }}
        </el-tag>
      </div>
      <el-progress
        :percentage="taskProgress"
        :status="taskFailed ? 'exception' : (taskProgress === 100 ? 'success' : undefined)"
        :stroke-width="10"
      />
      <div class="progress-msg">{{ taskMessage }}</div>
    </div>

    <div v-loading="loading || (analyzing && !taskRunning)" class="modal-body">
      <!-- 1. 风险等级大卡片 -->
      <div v-if="hasReport" class="risk-card" :class="'risk-' + currentRiskLevel.toLowerCase()">
        <div class="risk-header">
          <div class="risk-badge-box">
            <span class="risk-icon">
              <i v-if="currentRiskLevel === 'HIGH'" class="el-icon-warning"></i>
              <i v-else-if="currentRiskLevel === 'MEDIUM'" class="el-icon-info"></i>
              <i v-else class="el-icon-success"></i>
            </span>
            <div class="risk-text-group">
              <span class="risk-label">围标串标综合风险判定</span>
              <h3 class="risk-title">{{ riskTitleText }}</h3>
            </div>
          </div>
          <div class="risk-stats num-tabular">
            <div class="stat-item">
              <span class="stat-num">{{ metadataList.length }}</span>
              <span class="stat-lbl">元数据预警</span>
            </div>
            <div class="stat-divider"></div>
            <div class="stat-item">
              <span class="stat-num">{{ similarityList.length }}</span>
              <span class="stat-lbl">正文雷同组</span>
            </div>
            <div class="stat-divider"></div>
            <div class="stat-item">
              <span class="stat-num">{{ quotationList.length }}</span>
              <span class="stat-lbl">报价异常项</span>
            </div>
          </div>
        </div>

        <!-- 排查结论与审计建议摘要 -->
        <div class="risk-summary">
          <div class="summary-tag-bar">
            <span class="summary-tag">审计与监察结论</span>
            <span v-if="report.updated_at || report.created_at" class="audit-time">
              排查时间: {{ report.updated_at || report.created_at }}
            </span>
          </div>
          <div class="summary-text-box">
            {{ report.summary || '未检出明显串标线索。' }}
          </div>
        </div>
      </div>

      <!-- 未生成报告时的提示 -->
      <div v-else class="empty-report-card">
        <i class="el-icon-search empty-icon"></i>
        <h4>尚未对该标段生成围标串标穿透排查报告</h4>
        <p>系统将自动比对各投标方文档元数据同源性、技术方案局部正文雷同度以及报价规律性协同作价特征。</p>
        <el-button type="primary" plain :loading="analyzing" @click="startAnalysis">立即启动排查</el-button>
      </div>

      <!-- 2. 三 Tab 审计穿透视图 -->
      <div v-if="hasReport" class="tabs-container">
        <el-tabs v-model="activeTab" type="border-card">
          <!-- Tab 1: 元数据同源预警表 -->
          <el-tab-pane name="metadata">
            <span slot="label">
              <i class="el-icon-document-copy"></i> 元数据同源预警
              <el-badge v-if="metadataList.length" :value="metadataList.length" class="tab-badge" />
            </span>

            <div v-if="metadataList.length > 0" class="tab-content-block">
              <div class="tab-tip-alert info-tip">
                <i class="el-icon-info"></i>
                识别不同投标方文件是否由同一人员、设备或软件在极近时间段导出（同源特征）。
              </div>

              <el-table :data="metadataList" stripe border style="width: 100%">
                <el-table-column label="风险等级" width="100" align="center">
                  <template slot-scope="scope">
                    <el-tag :type="riskTagType(scope.row.risk)" size="small">
                      {{ riskLevelText(scope.row.risk) }}
                    </el-tag>
                  </template>
                </el-table-column>
                <el-table-column label="涉及投标企业" min-width="180">
                  <template slot-scope="scope">
                    <div class="bidders-tags">
                      <el-tag
                        v-for="(b, idx) in formatBiddersArray(scope.row.bidders)"
                        :key="'b-' + idx"
                        size="mini"
                        class="bidder-tag"
                      >
                        {{ b }}
                      </el-tag>
                    </div>
                  </template>
                </el-table-column>
                <el-table-column prop="field" label="预警属性" width="130" align="center">
                  <template slot-scope="scope">
                    <span class="code-field">{{ scope.row.field }}</span>
                  </template>
                </el-table-column>
                <el-table-column prop="value" label="同源特征值" width="150" show-overflow-tooltip>
                  <template slot-scope="scope">
                    <span class="mono-value">{{ scope.row.value }}</span>
                  </template>
                </el-table-column>
                <el-table-column prop="description" label="排查线索描述" min-width="220" />
              </el-table>
            </div>
            <div v-else class="tab-empty-tip">
              <i class="el-icon-circle-check"></i> 未发现元数据同源异常，各投标方文件创建人、修改人及生成时间彼此独立。
            </div>
          </el-tab-pane>

          <!-- Tab 2: 正文雷同切片对照查看 -->
          <el-tab-pane name="similarity">
            <span slot="label">
              <i class="el-icon-connection"></i> 正文雷同切片对照
              <el-badge v-if="similarityList.length" :value="similarityList.length" class="tab-badge" type="danger" />
            </span>

            <div v-if="similarityList.length > 0" class="tab-content-block">
              <div class="tab-tip-alert warn-tip">
                <i class="el-icon-warning"></i>
                以下投标企业在技术方案、实施步骤或质量控制等核心章节检出高度相似或完全雷同切片。
              </div>

              <!-- 按雷同对比组展开 -->
              <div
                v-for="(group, gIdx) in similarityList"
                :key="'sim-g-' + gIdx"
                class="similarity-group-card"
              >
                <div class="group-header">
                  <div class="group-names">
                    <span class="company-badge badge-a">{{ group.bidder_a }}</span>
                    <span class="vs-divider">VS</span>
                    <span class="company-badge badge-b">{{ group.bidder_b }}</span>
                  </div>
                  <div class="group-meta">
                    <el-tag
                      v-if="hasTemplateStripped(group)"
                      size="mini"
                      type="success"
                      effect="plain"
                    >已剔除招标公共模板</el-tag>
                    <span class="sim-rate-badge num-tabular" :class="groupCoverageRate(group) >= 0.35 ? 'rate-high' : 'rate-med'">
                      独创覆盖率: {{ (groupCoverageRate(group) * 100).toFixed(1) }}%
                    </span>
                    <span v-if="group.max_snippet_sim != null" class="sim-max-badge num-tabular">
                      最高单段: {{ (group.max_snippet_sim * 100).toFixed(1) }}%
                    </span>
                    <el-tag size="mini" :type="group.risk === 'HIGH' ? 'danger' : (group.risk === 'MEDIUM' ? 'warning' : 'info')">
                      {{ group.risk === 'HIGH' ? '高危雷同' : (group.risk === 'MEDIUM' ? '中度雷同' : '低度关注') }}
                    </el-tag>
                    <span class="matched-count num-tabular">检出 {{ group.match_count || (group.matched_snippets || []).length }} 处雷同段落</span>
                  </div>
                </div>

                <!-- 左右分栏段落高亮对照查看（严格杜绝 v-html） -->
                <div class="snippets-container">
                  <div
                    v-for="(snip, sIdx) in (group.matched_snippets || [])"
                    :key="'snip-' + gIdx + '-' + sIdx"
                    class="snippet-compare-row"
                  >
                    <div class="snippet-header-line">
                      <span class="snip-num num-tabular">
                        片段 #{{ sIdx + 1 }}
                        <el-tag v-if="snip.template_stripped" size="mini" type="info" effect="plain" style="margin-left: 6px;">模板剔除后比对</el-tag>
                      </span>
                      <span class="snip-rate num-tabular">切片相似度: {{ (snip.similarity * 100).toFixed(1) }}%</span>
                    </div>
                    <div class="snippet-cols">
                      <!-- 左栏：企业 A 原文 -->
                      <div class="col-box col-a">
                        <div class="col-header">
                          <span class="col-title">{{ group.bidder_a }}</span>
                          <span class="page-tag num-tabular">第 {{ snip.page_a }} 页</span>
                        </div>
                        <div class="col-text">{{ snip.content_a }}</div>
                      </div>

                      <!-- 右栏：企业 B 原文 -->
                      <div class="col-box col-b">
                        <div class="col-header">
                          <span class="col-title">{{ group.bidder_b }}</span>
                          <span class="page-tag num-tabular">第 {{ snip.page_b }} 页</span>
                        </div>
                        <div class="col-text">{{ snip.content_b }}</div>
                      </div>
                    </div>
                  </div>
                </div>
              </div>
            </div>
            <div v-else class="tab-empty-tip">
              <i class="el-icon-circle-check"></i> 未发现不同投标企业正文异常雷同段落（切片相似度均低于 80% 警戒线）。
            </div>
          </el-tab-pane>

          <!-- Tab 3: 报价规律性分析（含分项报价清单单价规律预警） -->
          <el-tab-pane name="quotation">
            <span slot="label">
              <i class="el-icon-data-analysis"></i> 分项单价与报价规律预警
              <el-badge v-if="quotationList.length" :value="quotationList.length" class="tab-badge" type="warning" />
            </span>

            <div v-if="quotationList.length > 0" class="tab-content-block">
              <div class="tab-tip-alert info-tip">
                <i class="el-icon-info"></i>
                排查 Excel 分项报价清单单价及总报价是否存在规律性倍数变动（如等比例乘算）、标准差趋零或异常趋同协同作价。
              </div>

              <el-table :data="quotationList" stripe border style="width: 100%">
                <el-table-column label="风险等级" width="100" align="center">
                  <template slot-scope="scope">
                    <el-tag :type="riskTagType(scope.row.risk)" size="small">
                      {{ riskLevelText(scope.row.risk) }}
                    </el-tag>
                  </template>
                </el-table-column>
                <el-table-column label="预警维度" width="120" align="center">
                  <template slot-scope="scope">
                    <el-tag
                      size="mini"
                      :type="isItemizedPriceAlert(scope.row) ? 'primary' : 'info'"
                      effect="plain"
                    >{{ isItemizedPriceAlert(scope.row) ? '分项单价清单' : '投标总报价' }}</el-tag>
                  </template>
                </el-table-column>
                <el-table-column label="关联投标单位" min-width="180">
                  <template slot-scope="scope">
                    <div class="bidders-tags">
                      <el-tag
                        v-for="(b, idx) in formatBiddersArray(scope.row.bidders)"
                        :key="'qb-' + idx"
                        size="mini"
                        class="bidder-tag"
                      >
                        {{ b }}
                      </el-tag>
                    </div>
                  </template>
                </el-table-column>
                <el-table-column prop="pattern" label="作价规律特征" width="190">
                  <template slot-scope="scope">
                    <span class="pattern-badge">{{ scope.row.pattern }}</span>
                  </template>
                </el-table-column>
                <el-table-column prop="ratio" label="均值比率 / 标准差" width="140" align="center">
                  <template slot-scope="scope">
                    <span class="mono-value">{{ scope.row.ratio != null ? scope.row.ratio + 'x' : '—' }}</span>
                    <div v-if="scope.row.std_dev != null" class="std-dev-sub">
                      σ = {{ scope.row.std_dev }}
                    </div>
                  </template>
                </el-table-column>
                <el-table-column prop="details" label="协同作价分析明细" min-width="250" />
              </el-table>
            </div>
            <div v-else class="tab-empty-tip">
              <i class="el-icon-circle-check"></i> 未发现分项单价等比例上浮、阶梯倍数或异常趋同特征，报价竞争分布正常。
            </div>
          </el-tab-pane>
        </el-tabs>
      </div>
    </div>

    <div v-if="!inline" slot="footer" class="modal-footer">
      <el-button @click="handleClose">关 闭</el-button>
    </div>
  </component>
</template>

<script>
import { collusionApi, evaluationApi } from '@/services/api';

export default {
  name: 'CollusionModal',
  props: {
    inline: {
      type: Boolean,
      default: false
    },
    visible: {
      type: Boolean,
      default: false
    },
    tender: {
      type: Object,
      default: () => ({})
    },
    tenderId: {
      type: [Number, String],
      default: null
    },
    tenderTitle: {
      type: String,
      default: ''
    }
  },
  data() {
    return {
      dialogVisible: false,
      loading: false,
      analyzing: false,
      report: null,
      activeTab: 'metadata',
      taskRunning: false,
      taskProgress: 0,
      taskMessage: '',
      taskFailed: false,
      taskTimer: null
    };
  },
  computed: {
    containerProps() {
      if (this.inline) {
        return { class: 'collusion-inline-panel' };
      }
      return {
        visible: this.dialogVisible,
        title: this.dialogTitle,
        width: '920px',
        top: '5vh',
        customClass: 'collusion-modal',
        beforeClose: this.handleClose
      };
    },
    containerListeners() {
      if (this.inline) return {};
      return {
        'update:visible': val => {
          this.dialogVisible = val;
        }
      };
    },
    currentTenderId() {
      if (this.tenderId) return this.tenderId;
      if (this.tender && (this.tender.id || this.tender.tender_id)) {
        return this.tender.id || this.tender.tender_id;
      }
      return null;
    },
    currentProjectNumber() {
      return (this.tender && (this.tender.project_number || this.tender.projectNumber)) || '';
    },
    currentTenderTitle() {
      if (this.tenderTitle) return this.tenderTitle;
      if (this.tender) {
        return this.tender.equipment_name || this.tender.equipmentName || this.tender.title || '招标项目';
      }
      return '招标项目';
    },
    dialogTitle() {
      return `围标串标与雷同性智能排查 — ${this.currentTenderTitle}`;
    },
    hasReport() {
      return !!(this.report && (this.report.overall_risk_level || this.report.overallRiskLevel));
    },
    currentRiskLevel() {
      if (!this.report) return 'NORMAL';
      return this.report.overall_risk_level || this.report.overallRiskLevel || 'NORMAL';
    },
    riskTitleText() {
      const lvl = String(this.currentRiskLevel || '').toUpperCase();
      if (lvl === 'HIGH') return '高风险 — 存在高度疑似串标行为';
      if (lvl === 'MEDIUM') return '中风险 — 存在异常雷同特征，需重点复核';
      if (lvl === 'LOW') return '低风险 — 仅有个别行业通用表述重合';
      return '低风险 — 未发现围标串标异常特征';
    },
    metadataList() {
      if (!this.report) return [];
      const raw = this.report.metadata_alerts || this.report.metadataAlerts;
      return this.parseJsonSafe(raw);
    },
    similarityList() {
      if (!this.report) return [];
      const raw = this.report.text_similarity_alerts || this.report.textSimilarityAlerts;
      return this.parseJsonSafe(raw);
    },
    quotationList() {
      if (!this.report) return [];
      const raw = this.report.quotation_alerts || this.report.quotationAlerts;
      return this.parseJsonSafe(raw);
    }
  },
  watch: {
    visible(val) {
      this.dialogVisible = val;
      if (!this.inline && val && this.currentTenderId) {
        this.fetchReport();
      }
    },
    dialogVisible(val) {
      this.$emit('update:visible', val);
    },
    currentTenderId: {
      immediate: true,
      handler(val) {
        this.clearTaskTimer();
        this.taskRunning = false;
        this.taskProgress = 0;
        this.taskMessage = '';
        this.taskFailed = false;
        this.analyzing = false;
        if (this.inline) {
          this.report = null;
          if (val) {
            this.fetchReport();
          }
        }
      }
    }
  },
  beforeDestroy() {
    this.clearTaskTimer();
  },
  methods: {
    riskTagType(risk) {
      const r = String(risk || '').toUpperCase();
      if (r === 'HIGH') return 'danger';
      if (r === 'MEDIUM') return 'warning';
      return 'info';
    },
    riskLevelText(risk) {
      const r = String(risk || '').toUpperCase();
      if (r === 'HIGH') return '高风险';
      if (r === 'MEDIUM') return '中风险';
      if (r === 'LOW' || r === 'NORMAL') return '低风险';
      return '待评估';
    },
    groupCoverageRate(group) {
      if (!group) return 0;
      const val = group.coverage_rate != null ? group.coverage_rate : group.similarity_rate;
      return Number(val) || 0;
    },
    hasTemplateStripped(group) {
      if (!group || !Array.isArray(group.matched_snippets)) return false;
      return group.matched_snippets.some(s => s && s.template_stripped);
    },
    isItemizedPriceAlert(row) {
      if (!row) return false;
      const p = String(row.pattern || '') + ' ' + String(row.details || '');
      return p.indexOf('分项') !== -1 || p.indexOf('清单') !== -1 || p.indexOf('单价') !== -1;
    },
    clearTaskTimer() {
      if (this.taskTimer) {
        clearInterval(this.taskTimer);
        this.taskTimer = null;
      }
    },
    parseJsonSafe(val) {
      if (!val) return [];
      if (Array.isArray(val)) return val;
      if (typeof val === 'string') {
        try {
          const parsed = JSON.parse(val);
          return Array.isArray(parsed) ? parsed : [];
        } catch (e) {
          return [];
        }
      }
      return [];
    },
    formatBiddersArray(bidders) {
      if (Array.isArray(bidders)) return bidders;
      if (typeof bidders === 'string') {
        try {
          const parsed = JSON.parse(bidders);
          if (Array.isArray(parsed)) return parsed;
        } catch (e) {
          // 纯文本按逗号分割
        }
        return [bidders];
      }
      return [];
    },
    async fetchReport() {
      if (!this.currentTenderId) return;
      this.loading = true;
      try {
        const res = await collusionApi.getCollusionReport(this.currentTenderId);
        this.report = res || null;
      } catch (err) {
        // 404 或无报告时正常置空
        if (err.response && err.response.status === 404) {
          this.report = null;
        } else {
          const msg = (err.response && err.response.data && err.response.data.message) || err.message;
          this.$message.error('获取排查报告失败: ' + msg);
        }
      } finally {
        this.loading = false;
      }
    },
    async startAnalysis() {
      if (!this.currentTenderId) return;
      this.analyzing = true;
      this.taskFailed = false;
      this.taskRunning = true;
      this.taskProgress = 5;
      this.taskMessage = '正在提交围标串标智能排查异步任务...';
      try {
        const res = await collusionApi.analyzeCollusion(this.currentTenderId, {}, true);
        if (res && res.task_id) {
          this.startPollingTask(res.task_id);
        } else if (res && (res.overall_risk_level || res.overallRiskLevel)) {
          this.report = res;
          this.taskRunning = false;
          this.taskProgress = 100;
          this.taskMessage = '排查已完成';
          this.analyzing = false;
          this.$message.success('围标串标智能穿透排查完成！');
        } else {
          await this.fetchReport();
          this.taskRunning = false;
          this.analyzing = false;
        }
      } catch (err) {
        this.taskRunning = false;
        this.taskFailed = true;
        this.analyzing = false;
        const msg = (err.response && err.response.data && err.response.data.message) || err.message;
        this.taskMessage = '排查分析失败: ' + msg;
        this.$message.error('排查分析失败: ' + msg);
      }
    },
    startPollingTask(taskId) {
      this.clearTaskTimer();
      this.taskTimer = setInterval(async () => {
        try {
          const task = await evaluationApi.getTaskProgress(taskId);
          if (!task) return;
          this.taskProgress = Number(task.progress || 0);
          this.taskMessage = task.message || '正在执行跨文档串标穿透分析...';
          if (task.status === 'COMPLETED') {
            this.clearTaskTimer();
            this.taskRunning = false;
            this.analyzing = false;
            this.taskProgress = 100;
            this.$message.success('围标串标智能穿透排查完成！');
            await this.fetchReport();
          } else if (task.status === 'FAILED') {
            this.clearTaskTimer();
            this.taskRunning = false;
            this.analyzing = false;
            this.taskFailed = true;
            this.taskMessage = task.error_message || '排查任务执行失败';
            this.$message.error('排查任务执行失败: ' + this.taskMessage);
          }
        } catch (e) {
          // 轮询异常静默重试
        }
      }, 1000);
    },
    handleClose() {
      this.dialogVisible = false;
    }
  }
};
</script>

<style scoped>
.num-tabular {
  font-variant-numeric: tabular-nums;
}

.collusion-modal >>> .el-dialog__body {
  padding: 16px 24px;
  background-color: #F5F7FA;
}

.modal-top-bar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 10px 14px;
  background: #FFFFFF;
  border: 1px solid #E5E6EB;
  border-radius: 6px;
  margin-bottom: 16px;
}

.top-info {
  display: flex;
  align-items: center;
  gap: 10px;
}

.tender-badge {
  background: #E8F3FF;
  color: #165DFF;
  border: 1px solid #B2D4FF;
  font-size: 12px;
  padding: 2px 8px;
  border-radius: 4px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}

.tender-name {
  font-size: 15px;
  font-weight: 600;
  color: #1D2129;
}

/* 风险大卡片 */
.risk-card {
  border-radius: 8px;
  padding: 18px 20px;
  margin-bottom: 18px;
  border: 1px solid transparent;
  transition: all 0.3s ease;
}

.risk-high {
  background: #fff1f0;
  border-color: #ffa39e;
}

.risk-high .risk-title {
  color: #cf1322;
}

.risk-high .risk-icon {
  color: #cf1322;
}

.risk-medium {
  background: #fffbe6;
  border-color: #ffe58f;
}

.risk-medium .risk-title {
  color: #d48806;
}

.risk-medium .risk-icon {
  color: #d48806;
}

.risk-low,
.risk-normal {
  background: #f6ffed;
  border-color: #b7eb8f;
}

.risk-normal .risk-title {
  color: #389e0d;
}

.risk-normal .risk-icon {
  color: #389e0d;
}

.risk-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  border-bottom: 1px dashed rgba(0, 0, 0, 0.1);
  padding-bottom: 12px;
  margin-bottom: 12px;
}

.risk-badge-box {
  display: flex;
  align-items: center;
  gap: 12px;
}

.risk-icon {
  font-size: 32px;
}

.risk-label {
  font-size: 12px;
  color: #718096;
  text-transform: uppercase;
  letter-spacing: 0.5px;
}

.risk-title {
  margin: 2px 0 0 0;
  font-size: 18px;
  font-weight: 700;
}

.risk-stats {
  display: flex;
  align-items: center;
  gap: 14px;
}

.stat-item {
  display: flex;
  flex-direction: column;
  align-items: center;
}

.stat-num {
  font-size: 20px;
  font-weight: 700;
  color: #2d3748;
}

.stat-lbl {
  font-size: 11px;
  color: #718096;
}

.stat-divider {
  width: 1px;
  height: 24px;
  background: rgba(0, 0, 0, 0.15);
}

.risk-summary {
  margin-top: 10px;
}

.summary-tag-bar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 6px;
}

.summary-tag {
  font-size: 12px;
  font-weight: 600;
  color: #4a5568;
}

.audit-time {
  font-size: 11px;
  color: #a0aec0;
}

.summary-text-box {
  background: #ffffff;
  border: 1px solid #e2e8f0;
  border-radius: 6px;
  padding: 12px 14px;
  font-size: 13px;
  line-height: 1.6;
  color: #2d3748;
  white-space: pre-line;
  max-height: 140px;
  overflow-y: auto;
}

/* 空状态卡片 */
.empty-report-card {
  text-align: center;
  background: #ffffff;
  border: 1px dashed #cbd5e0;
  border-radius: 8px;
  padding: 40px 20px;
  margin-bottom: 18px;
}

.empty-icon {
  font-size: 44px;
  color: #a0aec0;
  margin-bottom: 12px;
}

.empty-report-card h4 {
  font-size: 16px;
  color: #2d3748;
  margin: 0 0 8px 0;
}

.empty-report-card p {
  font-size: 13px;
  color: #718096;
  max-width: 500px;
  margin: 0 auto 16px auto;
  line-height: 1.5;
}

/* Tab 视图 */
.tabs-container {
  background: #ffffff;
  border-radius: 6px;
  overflow: hidden;
}

.tab-badge {
  margin-left: 4px;
}

.tab-content-block {
  padding: 4px 0;
}

.tab-tip-alert {
  padding: 8px 12px;
  border-radius: 4px;
  font-size: 12px;
  margin-bottom: 12px;
  display: flex;
  align-items: center;
  gap: 8px;
}

.info-tip {
  background: #E8F3FF;
  color: #165DFF;
  border: 1px solid #B2D4FF;
}

.warn-tip {
  background: #FFFBE6;
  color: #AD6800;
  border: 1px solid #FFE58F;
}

.tab-empty-tip {
  text-align: center;
  padding: 30px 10px;
  color: #00B42A;
  font-size: 14px;
  background: #F6FFED;
  border-radius: 4px;
}

.bidders-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}

.bidder-tag {
  font-weight: 500;
}

.code-field {
  font-family: var(--font-mono);
  font-weight: 600;
  color: #165DFF;
  background: #E8F3FF;
  padding: 2px 6px;
  border-radius: 4px;
}

.mono-value {
  font-family: var(--font-sans);
  font-variant-numeric: tabular-nums;
  font-weight: 600;
  color: #1D2129;
}

.pattern-badge {
  font-weight: 600;
  color: #AD6800;
  background: #FFFBE6;
  padding: 2px 8px;
  border-radius: 4px;
  display: inline-block;
}

/* 正文雷同组卡片 */
.similarity-group-card {
  border: 1px solid #E5E6EB;
  border-radius: 6px;
  margin-bottom: 14px;
  overflow: hidden;
  background: #FFFFFF;
}

.group-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  background: #F7F8FA;
  padding: 10px 14px;
  border-bottom: 1px solid #E5E6EB;
}

.group-names {
  display: flex;
  align-items: center;
  gap: 8px;
}

.company-badge {
  font-weight: 600;
  font-size: 13px;
  padding: 3px 8px;
  border-radius: 4px;
}

.badge-a {
  background: #e6fffa;
  color: #234e52;
  border: 1px solid #b2f5ea;
}

.badge-b {
  background: #f7fafc;
  color: #2d3748;
  border: 1px solid #cbd5e0;
}

.vs-divider {
  font-size: 12px;
  font-weight: 700;
  color: #a0aec0;
}

.group-meta {
  display: flex;
  align-items: center;
  gap: 10px;
}

.sim-rate-badge {
  font-size: 12px;
  font-weight: 700;
  padding: 2px 8px;
  border-radius: 4px;
}

.rate-high {
  background: #fed7d7;
  color: #9b2c2c;
}

.rate-med {
  background: #feebc8;
  color: #7b341e;
}

.matched-count {
  font-size: 12px;
  color: #718096;
}

/* 段落对照左右分栏 */
.snippets-container {
  padding: 10px 14px;
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.snippet-compare-row {
  border: 1px solid #edf2f7;
  border-radius: 6px;
  overflow: hidden;
}

.snippet-header-line {
  background: #edf2f7;
  padding: 4px 10px;
  display: flex;
  justify-content: space-between;
  font-size: 11px;
  color: #4a5568;
}

.snip-num {
  font-weight: 600;
}

.snip-rate {
  font-weight: 600;
  color: #e53e3e;
}

.snippet-cols {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 1px;
  background: #e2e8f0;
}

.col-box {
  background: #ffffff;
  padding: 10px 12px;
}

.col-a {
  border-right: 1px solid #e2e8f0;
}

.col-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 6px;
}

.col-title {
  font-size: 12px;
  font-weight: 600;
  color: #4a5568;
}

.page-tag {
  font-size: 11px;
  background: #edf2f7;
  color: #718096;
  padding: 1px 6px;
  border-radius: 3px;
}

.col-text {
  font-size: 12px;
  line-height: 1.6;
  color: #2d3748;
  white-space: pre-wrap;
  word-break: break-all;
  background: #fcfcfc;
  padding: 8px;
  border-radius: 4px;
  border: 1px solid #f0f0f0;
  max-height: 160px;
  overflow-y: auto;
}

.collusion-inline-panel {
  width: 100%;
}

.collusion-progress-card {
  background: #FFFFFF;
  border: 1px solid #B2D4FF;
  border-left: 4px solid #165DFF;
  border-radius: 6px;
  padding: 12px 16px;
  margin-bottom: 16px;
}

.progress-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 8px;
  font-size: 13px;
  font-weight: 600;
  color: #1D2129;
}

.progress-msg {
  margin-top: 6px;
  font-size: 12px;
  color: #4E5969;
}

.sim-max-badge {
  font-size: 12px;
  color: #4E5969;
  background: #F7F8FA;
  border: 1px solid #E5E6EB;
  padding: 2px 8px;
  border-radius: 4px;
}

.std-dev-sub {
  font-size: 11px;
  color: #4E5969;
  font-variant-numeric: tabular-nums;
  margin-top: 2px;
}
</style>
