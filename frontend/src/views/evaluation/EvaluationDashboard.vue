<template>
  <div class="evaluation-dashboard" :class="{ 'is-inline': inline }">
    <!-- 顶部导航与项目标头 -->
    <div class="eval-header-bar">
      <div class="header-left">
        <el-button
          v-if="!inline"
          icon="el-icon-back"
          size="small"
          @click="goBack"
          class="back-btn"
        >返回</el-button>
        <div class="title-group">
          <h2 class="project-title">{{ projectTitle }}</h2>
          <div class="meta-tags">
            <el-tag v-if="projectNumber" size="small" type="primary">编号: {{ projectNumber }}</el-tag>
            <el-tag v-else-if="tenderId" size="small" type="info">标段 #{{ tenderId }}</el-tag>
            <el-tag v-if="!isExpert && report && report.created_at" size="small" type="success">报告已生成</el-tag>
            <el-tag v-else-if="!isExpert" size="small" type="warning">待评标</el-tag>
            <el-tag
              v-if="!isExpert && report"
              size="small"
              :type="isExpertConsensus ? 'success' : 'info'"
              effect="plain"
            >评分来源：{{ scoreSourceLabel }}</el-tag>
          </div>
        </div>
      </div>
      <div class="header-actions">
        <el-button
          v-if="!isExpert"
          type="primary"
          size="small"
          icon="el-icon-cpu"
          :loading="evaluating"
          @click="startEvaluation(false)"
        >快速打分</el-button>
        <el-button
          v-if="!isExpert"
          type="primary"
          plain
          size="small"
          icon="el-icon-time"
          :loading="evaluating"
          @click="startEvaluation(true)"
        >异步长任务打分</el-button>
        <el-button
          v-if="!isExpert"
          type="success"
          plain
          size="small"
          icon="el-icon-download"
          :disabled="!hasReport"
          :loading="downloading"
          @click="handleDownloadDocx"
        >下载综合评审报告 (Word)</el-button>
        <el-button
          type="warning"
          plain
          size="small"
          icon="el-icon-edit-outline"
          @click="switchToTab('expert-room')"
        >专家独立打分室</el-button>
        <el-button
          type="info"
          plain
          size="small"
          icon="el-icon-s-grid"
          @click="switchToTab('expert-matrix')"
        >多专家打分矩阵</el-button>
        <el-button
          v-if="!inline"
          type="danger"
          plain
          size="small"
          icon="el-icon-warning-outline"
          @click="collusionVisible = true"
        >围标串标排查</el-button>
      </div>
    </div>

    <!-- 异步长任务执行进度卡片 -->
    <el-card v-if="taskRunning || taskProgress > 0" class="progress-card shadow-sm">
      <div slot="header" class="progress-header">
        <span><i class="el-icon-loading"></i> 评标分析长任务执行中</span>
        <el-tag size="mini" :type="taskStatusType">{{ taskStatusText }}</el-tag>
      </div>
      <div class="progress-body">
        <el-progress
          :percentage="taskProgress"
          :status="taskProgress === 100 ? 'success' : (taskFailed ? 'exception' : undefined)"
          :stroke-width="16"
        />
        <p class="task-msg">{{ taskMessage }}</p>
      </div>
    </el-card>

    <!-- 评标多模式选项卡导航 -->
    <el-tabs v-model="activeTab" type="border-card" class="evaluation-tabs-container shadow-sm" @tab-click="handleTabClick">
      <!-- Tab 1: 综合评审大屏（仅招标方与管理员可见） -->
      <el-tab-pane v-if="!isExpert" name="summary">
        <span slot="label"><i class="el-icon-data-line"></i> 综合评审大屏</span>
        <div v-loading="loading" class="dashboard-content">
      <!-- 废标单位警示卡片 -->
      <div v-if="hasReport && disqualificationList.length > 0" class="section-block disq-section-block">
        <div class="disq-elimination-strip">
          <div class="elim-left">
            <span class="elim-badge">废标剔除</span>
            <span class="elim-text num-tabular">
              已依法否决 <strong>{{ disqualificationList.length }}</strong> 家投标单位，已从详细评审打分与中标候选人排序中剔除：
              <strong>{{ disqualifiedBidderNamesText }}</strong>
            </span>
          </div>
        </div>
        <el-alert
          title="废标与否决投标预警"
          type="error"
          description="经评标委员会审查，以下投标方因触发招标文件实质性废标红线或未满足硬性要求，已被依法否决投标，不参与综合得分排名："
          show-icon
          :closable="false"
          class="disq-alert"
        />
        <div class="disq-cards-grid">
          <div
            v-for="(item, idx) in disqualificationList"
            :key="'disq-' + idx"
            class="disq-item-card"
          >
            <div class="disq-item-header">
              <span class="disq-badge">废标单位</span>
              <strong class="disq-name">{{ item.bidder_name }}</strong>
            </div>
            <div class="disq-item-body">
              <p class="disq-clause"><strong>依据条款：</strong>{{ item.clause || '招标文件否决投标实质性条款' }}</p>
              <p class="disq-reason"><strong>否决原因：</strong>{{ item.reason }}</p>
            </div>
          </div>
        </div>
      </div>

      <div v-else-if="hasReport && disqualificationList.length === 0" class="section-block">
        <el-alert
          title="初审符合性通过"
          type="success"
          description="经评标委员会严格资格与响应性初审，本项目所有投标单位均符合招标文件实质性要求，无废标情形。"
          show-icon
          :closable="false"
        />
      </div>

      <!-- 待人工复核存疑条款警示列表 -->
      <div v-if="hasReport && manualReviewWarnings.length > 0" class="section-block manual-review-block">
        <el-alert
          title="待人工复核存疑条款提示"
          type="warning"
          description="以下投标存在系统无法直接裁定或置信度较低的存疑条款（含 ★ 关键条款），请评标专家与招标方结合投标文件原文人工重点复核："
          show-icon
          :closable="false"
          class="manual-review-alert"
        />
        <ul class="manual-review-list">
          <li
            v-for="(warn, idx) in manualReviewWarnings"
            :key="'mrw-' + idx"
            class="manual-review-item"
          >
            <template v-if="typeof warn === 'string'">
              <el-tag size="mini" type="warning" effect="plain" class="mrw-badge">待人工复核</el-tag>
              <span class="mrw-text">{{ warn }}</span>
            </template>
            <template v-else-if="warn && typeof warn === 'object'">
              <el-tag size="mini" type="warning" effect="plain" class="mrw-badge">
                {{ warn.bidder_name || warn.manufacturer_name || '待人工复核' }}
              </el-tag>
              <strong v-if="warn.clause || warn.parameter_name" class="mrw-clause">
                {{ warn.clause || warn.parameter_name }}：
              </strong>
              <span class="mrw-text">
                {{ formatManualReviewWarning(warn) }}
              </span>
              <span v-if="warn.review_count" class="mrw-count">（{{ warn.review_count }} 项）</span>
            </template>
          </li>
        </ul>
      </div>

      <!-- 中标候选人推荐金银铜卡片 -->
      <div v-if="hasReport && rankingCandidates.length > 0" class="section-block">
        <h3 class="section-title"><i class="el-icon-medal-1"></i> 推荐中标候选人</h3>
        <el-row :gutter="20" class="candidates-row">
          <el-col
            v-for="(cand, idx) in rankingCandidates"
            :key="'cand-' + idx"
            :xs="24"
            :sm="8"
          >
            <div class="candidate-card" :class="'rank-' + (idx + 1)">
              <div class="cand-badge">
                <span class="medal-icon">{{ getMedalIcon(idx + 1) }}</span>
                <span class="rank-title">{{ getRankTitle(idx + 1) }}</span>
              </div>
              <div class="cand-name">{{ cand.bidder_name }}</div>
              <div class="cand-details">
                <div class="cand-stat">
                  <span class="stat-label">综合得分</span>
                  <strong class="stat-val total num-tabular">{{ formatScore(cand.total_score) }} 分</strong>
                </div>
                <div class="cand-stat">
                  <span class="stat-label">投标报价</span>
                  <span class="stat-val price num-tabular">¥ {{ formatNumber(cand.bid_price) }}</span>
                </div>
                <div class="cand-stat">
                  <span class="stat-label">交货工期</span>
                  <span class="stat-val">{{ cand.delivery_period || '按招标文件' }}</span>
                </div>
              </div>
            </div>
          </el-col>
        </el-row>
      </div>

      <!-- 得分对比柱状图与打分汇总表 -->
      <div v-if="hasReport" class="section-block">
        <div class="section-header-flex">
          <h3 class="section-title"><i class="el-icon-data-analysis"></i> 分项评审得分矩阵</h3>
          <span class="base-price-tag num-tabular">
            评标基准价（最低有效报价）:
            <strong>¥ {{ formatNumber(basePrice) }} 元</strong>
          </span>
        </div>

        <!-- 分数对比直观条形柱 -->
        <div class="bars-container">
          <div
            v-for="row in validScoringList"
            :key="'bar-' + row.bid_id"
            class="score-bar-row"
          >
            <div class="bar-label">
              <span class="bar-rank-badge num-tabular" :class="'badge-' + row.rank">#{{ row.rank }}</span>
              <span class="bar-name">{{ row.bidder_name }}</span>
            </div>
            <div class="bar-track">
              <!-- 技术分段 (默认满分50) -->
              <el-tooltip :content="'技术标得分: ' + row.technical_score + ' 分'" placement="top">
                <div
                  class="bar-segment tech"
                  :style="{ width: (row.technical_score) + '%' }"
                >
                  <span v-if="row.technical_score >= 15" class="seg-text num-tabular">技术 {{ row.technical_score }}</span>
                </div>
              </el-tooltip>
              <!-- 商务分段 (默认满分40) -->
              <el-tooltip :content="'商务标得分: ' + row.business_score + ' 分'" placement="top">
                <div
                  class="bar-segment biz"
                  :style="{ width: (row.business_score) + '%' }"
                >
                  <span v-if="row.business_score >= 12" class="seg-text num-tabular">商务 {{ row.business_score }}</span>
                </div>
              </el-tooltip>
              <!-- 资信分段 (默认满分10) -->
              <el-tooltip :content="'资信其他分: ' + row.other_score + ' 分'" placement="top">
                <div
                  class="bar-segment other"
                  :style="{ width: (row.other_score) + '%' }"
                >
                  <span v-if="row.other_score >= 5" class="seg-text num-tabular">{{ row.other_score }}</span>
                </div>
              </el-tooltip>
            </div>
            <div class="bar-total num-tabular">
              <strong>{{ formatScore(row.total_score) }}</strong> 分
            </div>
          </div>
        </div>

        <!-- 详细数据表格 -->
        <el-table
          :data="allScoringList"
          border
          stripe
          style="width: 100%; margin-top: 18px;"
          :header-cell-style="{ background: '#F7F8FA', color: '#1D2129', fontWeight: '600' }"
        >
          <el-table-column label="名次" width="85" align="center">
            <template slot-scope="scope">
              <span v-if="scope.row.is_disqualified" class="disq-tag">废标</span>
              <span v-else-if="scope.row.rank === 1" class="rank-tag gold num-tabular">🥇 1</span>
              <span v-else-if="scope.row.rank === 2" class="rank-tag silver num-tabular">🥈 2</span>
              <span v-else-if="scope.row.rank === 3" class="rank-tag bronze num-tabular">🥉 3</span>
              <span v-else class="rank-tag normal num-tabular">{{ scope.row.rank }}</span>
            </template>
          </el-table-column>
          <el-table-column prop="bidder_name" label="投标人单位名称" min-width="180">
            <template slot-scope="scope">
              <strong :class="{ 'text-muted': scope.row.is_disqualified }">
                {{ scope.row.bidder_name }}
              </strong>
            </template>
          </el-table-column>
          <el-table-column prop="bid_price" label="投标报价（元）" width="140" align="right">
            <template slot-scope="scope">
              <span class="num-tabular">¥ {{ formatNumber(scope.row.bid_price) }}</span>
            </template>
          </el-table-column>
          <el-table-column prop="technical_score" label="技术得分" width="110" align="center">
            <template slot-scope="scope">
              <span v-if="scope.row.is_disqualified">—</span>
              <span v-else class="score-num tech num-tabular">{{ formatScore(scope.row.technical_score) }}</span>
            </template>
          </el-table-column>
          <el-table-column prop="business_score" label="商务得分" width="110" align="center">
            <template slot-scope="scope">
              <span v-if="scope.row.is_disqualified">—</span>
              <span v-else class="score-num biz num-tabular">{{ formatScore(scope.row.business_score) }}</span>
            </template>
          </el-table-column>
          <el-table-column prop="other_score" label="资信其他" width="100" align="center">
            <template slot-scope="scope">
              <span v-if="scope.row.is_disqualified">—</span>
              <span v-else class="score-num num-tabular">{{ formatScore(scope.row.other_score) }}</span>
            </template>
          </el-table-column>
          <el-table-column prop="total_score" label="综合总分" width="120" align="center">
            <template slot-scope="scope">
              <span v-if="scope.row.is_disqualified" class="text-danger">否决投标</span>
              <strong v-else class="score-total num-tabular">{{ formatScore(scope.row.total_score) }}</strong>
            </template>
          </el-table-column>
          <el-table-column label="评审状态" width="120" align="center">
            <template slot-scope="scope">
              <el-tag v-if="scope.row.is_disqualified" type="danger" size="small">废标/无效</el-tag>
              <el-tag v-else-if="scope.row.rank && scope.row.rank <= 3" type="success" size="small">推荐候选人</el-tag>
              <el-tag v-else type="info" size="small">有效标</el-tag>
            </template>
          </el-table-column>
        </el-table>
      </div>

      <!-- 空白占位卡片 -->
      <div v-else-if="!loading" class="empty-placeholder">
        <i class="el-icon-document-checked empty-icon"></i>
        <h3>本项目尚未执行专家评标打分</h3>
        <p>系统将基于已提交的投标文件与初步评审偏离表核查结果，自动执行技术标扣分、低价优先法基准价计算与综合排序。</p>
        <el-button type="primary" plain icon="el-icon-cpu" @click="startEvaluation(false)">立即启动评标打分</el-button>
      </div>
    </div>
  </el-tab-pane>

  <!-- Tab 2: 专家独立打分室 -->
  <el-tab-pane name="expert-room" lazy>
    <span slot="label"><i class="el-icon-edit-outline"></i> 专家独立打分室</span>
    <expert-evaluation-room :tender-id-prop="tenderId" />
  </el-tab-pane>

  <!-- Tab 3: 多专家打分矩阵 -->
  <el-tab-pane name="expert-matrix">
    <span slot="label"><i class="el-icon-s-grid"></i> 多专家打分矩阵</span>
    <div v-loading="matrixLoading" class="matrix-content-pane">
      <!-- 权限受控提示 -->
      <div v-if="matrixForbidden" class="section-block">
        <el-alert
          title="打分汇总权限受控"
          type="warning"
          :description="matrixForbiddenMsg || '《招标投标法》保密规定：多专家打分汇总矩阵仅限招标单位与评委会组长查阅，投标厂家与未授权人员禁止横向查阅。'"
          show-icon
          :closable="false"
        />
      </div>

      <div v-else-if="matrixData">
        <!-- 废标剔除条（与综合评审大屏保持一致） -->
        <div v-if="effectiveMatrixDisqNames.length > 0" class="disq-elimination-strip">
          <div class="elim-left">
            <span class="elim-badge">废标剔除</span>
            <span class="elim-text num-tabular">
              初审已依法否决 <strong>{{ effectiveMatrixDisqNames.length }}</strong> 家投标单位，已从多专家打分矩阵与排名中剔除：
              <strong>{{ effectiveMatrixDisqNames.join('、') }}</strong>
            </span>
          </div>
        </div>

        <!-- 规则提示条 -->
        <div class="matrix-rule-banner">
          <i class="el-icon-info rule-icon"></i>
          <span class="rule-text">{{ matrixData.rule_notice }}</span>
          <el-button
            type="text"
            icon="el-icon-refresh"
            size="small"
            @click="loadMatrixSummary"
            style="margin-left: auto;"
          >刷新矩阵</el-button>
        </div>

        <!-- 统计摘要指标卡片 -->
        <el-row :gutter="16" class="matrix-stat-row">
          <el-col :xs="12" :sm="6">
            <div class="stat-card">
              <div class="stat-num num-tabular">{{ matrixData.total_experts_count }}</div>
              <div class="stat-desc">参评专家总人数</div>
            </div>
          </el-col>
          <el-col :xs="12" :sm="6">
            <div class="stat-card">
              <div class="stat-num text-primary num-tabular">{{ matrixData.submitted_experts_count }}</div>
              <div class="stat-desc">已正式提交专家人数</div>
            </div>
          </el-col>
          <el-col :xs="12" :sm="6">
            <div class="stat-card">
              <div class="stat-num num-tabular" :class="matrixData.is_trimmed ? 'text-success' : 'text-warning'">
                {{ matrixData.is_trimmed ? '已执行 (≥5人)' : '未执行 (不足5人)' }}
              </div>
              <div class="stat-desc">最高分/最低分极值剔除</div>
            </div>
          </el-col>
          <el-col :xs="12" :sm="6">
            <div class="stat-card">
              <div class="stat-num text-info num-tabular">{{ matrixData.rows ? matrixData.rows.length : 0 }}</div>
              <div class="stat-desc">参评有效投标单位数</div>
            </div>
          </el-col>
        </el-row>

        <!-- 多专家打分横向矩阵大表 -->
        <div class="matrix-table-container">
          <el-table
            :data="matrixData.rows"
            border
            stripe
            style="width: 100%;"
            :header-cell-style="{ background: '#F7F8FA', color: '#1D2129', fontWeight: '600' }"
          >
            <el-table-column label="名次" width="85" align="center" fixed="left">
              <template slot-scope="scope">
                <span v-if="scope.row.rank === 1" class="rank-tag gold num-tabular">🥇 1</span>
                <span v-else-if="scope.row.rank === 2" class="rank-tag silver num-tabular">🥈 2</span>
                <span v-else-if="scope.row.rank === 3" class="rank-tag bronze num-tabular">🥉 3</span>
                <span v-else class="rank-tag normal num-tabular">{{ scope.row.rank }}</span>
              </template>
            </el-table-column>

            <el-table-column prop="bidder_name" label="投标单位名称" min-width="180" fixed="left">
              <template slot-scope="scope">
                <strong>{{ scope.row.bidder_name }}</strong>
              </template>
            </el-table-column>

            <el-table-column prop="bid_price" label="投标报价 (元)" width="140" align="right">
              <template slot-scope="scope">
                <span class="num-tabular">¥ {{ formatNumber(scope.row.bid_price) }}</span>
              </template>
            </el-table-column>

            <!-- 各专家打分动态列 -->
            <el-table-column
              v-for="exp in matrixData.experts"
              :key="'exp-col-' + exp.expert_id"
              :label="exp.expert_name"
              min-width="150"
              align="center"
            >
              <template slot-scope="scope">
                <div
                  v-if="scope.row.expert_scores && scope.row.expert_scores[exp.expert_id]"
                  class="expert-score-cell"
                  :class="{ 'is-trimmed-cell': isCellTrimmed(scope.row.expert_scores[exp.expert_id]) }"
                >
                  <div class="cell-total num-tabular">
                    <strong>{{ formatScore(scope.row.expert_scores[exp.expert_id].total_score) }}</strong> 分
                  </div>
                  <div class="cell-sub num-tabular">
                    技: {{ formatScore(scope.row.expert_scores[exp.expert_id].technical_score) }} | 商: {{ formatScore(scope.row.expert_scores[exp.expert_id].business_score) }}
                  </div>
                  <div v-if="isCellTrimmed(scope.row.expert_scores[exp.expert_id])" class="cell-tags">
                    <span
                      v-if="scope.row.expert_scores[exp.expert_id].is_highest"
                      class="trimmed-badge is-high"
                    >最高分·已剔除</span>
                    <span
                      v-else-if="scope.row.expert_scores[exp.expert_id].is_lowest"
                      class="trimmed-badge is-low"
                    >最低分·已剔除</span>
                  </div>
                </div>
                <span v-else class="text-muted">— 未提交 —</span>
              </template>
            </el-table-column>

            <el-table-column prop="avg_technical_score" label="技术标均分" width="110" align="center">
              <template slot-scope="scope">
                <span class="score-num tech num-tabular">{{ formatScore(scope.row.avg_technical_score) }}</span>
              </template>
            </el-table-column>

            <el-table-column prop="avg_business_score" label="商务标均分" width="110" align="center">
              <template slot-scope="scope">
                <span class="score-num biz num-tabular">{{ formatScore(scope.row.avg_business_score) }}</span>
              </template>
            </el-table-column>

            <el-table-column prop="final_score" label="综合得分" width="120" align="center" fixed="right">
              <template slot-scope="scope">
                <strong class="score-total text-primary num-tabular">{{ formatScore(scope.row.final_score) }}</strong>
              </template>
            </el-table-column>
          </el-table>
        </div>
      </div>

      <div v-else-if="!matrixLoading" class="empty-placeholder">
        <i class="el-icon-s-grid empty-icon"></i>
        <h3>暂无多专家打分汇总数据</h3>
        <p>请专家先进入“专家独立打分室”进行独立打分与签署提交。</p>
        <el-button type="primary" icon="el-icon-edit-outline" @click="switchToTab('expert-room')">进入独立打分室</el-button>
      </div>
    </div>
  </el-tab-pane>
</el-tabs>

    <!-- 围标串标与雷同性智能排查弹窗 -->
    <collusion-modal
      :visible.sync="collusionVisible"
      :tender-id="tenderId"
      :tender-title="projectTitle"
    />
  </div>
</template>

<script>
import { evaluationApi, tenderApi, expertEvaluationApi } from '@/services/api'
import CollusionModal from '@/views/collusion/CollusionModal.vue'
import ExpertEvaluationRoom from './ExpertEvaluationRoom.vue'

export default {
  name: 'EvaluationDashboard',
  components: { CollusionModal, ExpertEvaluationRoom },
  props: {
    inline: {
      type: Boolean,
      default: false
    },
    tenderIdProp: {
      type: [Number, String],
      default: null
    }
  },
  data() {
    return {
      activeTab: 'summary',
      matrixLoading: false,
      matrixData: null,
      matrixForbidden: false,
      matrixForbiddenMsg: '',
      tenderId: null,
      projectTitle: '评标综合评审工作台',
      projectNumber: '',
      loading: false,
      evaluating: false,
      downloading: false,
      collusionVisible: false,
      report: null,
      scoringSummary: [],
      rankingCandidates: [],
      disqualificationList: [],
      manualReviewWarnings: [],
      basePrice: 0.0,
      // 异步长任务状态管理
      currentTaskId: null,
      taskProgress: 0,
      taskMessage: '',
      taskRunning: false,
      taskFailed: false,
      pollTimer: null
    }
  },
  computed: {
    userRole() {
      return (this.$store && this.$store.getters && this.$store.getters.userRole) || ''
    },
    isExpert() {
      return this.userRole === 'expert'
    },
    hasReport() {
      return !!this.report && this.scoringSummary.length > 0
    },
    isExpertConsensus() {
      return !!(this.report && this.report.score_source === 'EXPERT_CONSENSUS')
    },
    scoreSourceLabel() {
      return this.isExpertConsensus ? '评标委员会正式汇总' : 'AI 辅助试算初稿'
    },
    validScoringList() {
      return this.scoringSummary.filter(item => !item.is_disqualified)
    },
    allScoringList() {
      return this.scoringSummary
    },
    taskStatusType() {
      if (this.taskFailed) return 'danger'
      if (this.taskProgress === 100) return 'success'
      return 'primary'
    },
    taskStatusText() {
      if (this.taskFailed) return '任务失败'
      if (this.taskProgress === 100) return '已完成'
      return '进行中 ' + this.taskProgress + '%'
    },
    disqualifiedBidderNamesText() {
      return this.disqualificationList
        .map(d => (d && (d.bidder_name || d.bidderName)) || '')
        .filter(Boolean)
        .join('、')
    },
    effectiveMatrixDisqNames() {
      const names = []
      const pushName = n => {
        if (n && names.indexOf(n) === -1) names.push(n)
      }
      this.disqualificationList.forEach(d => {
        pushName(d && (d.bidder_name || d.bidderName))
      })
      if (this.matrixData) {
        const extra = this.matrixData.disqualified_bidders || this.matrixData.disqualification_summary
        if (Array.isArray(extra)) {
          extra.forEach(item => {
            if (typeof item === 'string') pushName(item)
            else if (item) pushName(item.bidder_name || item.bidderName || item.manufacturer_name)
          })
        }
      }
      return names
    }
  },
  watch: {
    tenderIdProp(val) {
      this.clearPollTimer()
      this.taskRunning = false
      this.taskProgress = 0
      this.taskMessage = ''
      this.taskFailed = false
      this.evaluating = false
      this.report = null
      this.scoringSummary = []
      this.rankingCandidates = []
      this.disqualificationList = []
      this.manualReviewWarnings = []
      this.basePrice = 0.0
      this.matrixData = null
      this.matrixForbidden = false
      this.matrixForbiddenMsg = ''
      this.resolveTenderId()
      if (this.isExpert && this.activeTab === 'summary') {
        this.activeTab = 'expert-room'
      }
      if (val) {
        this.loadTenderInfo()
        if (!this.isExpert) {
          this.loadExistingReport()
        }
        if (this.activeTab === 'expert-matrix') {
          this.loadMatrixSummary()
        }
      }
    }
  },
  created() {
    if (this.isExpert) {
      this.activeTab = 'expert-room'
    }
    this.resolveTenderId()
    this.loadTenderInfo()
    if (!this.isExpert) {
      this.loadExistingReport()
    }
  },
  beforeDestroy() {
    this.clearPollTimer()
  },
  methods: {
    resolveTenderId() {
      if (this.tenderIdProp) {
        this.tenderId = Number(this.tenderIdProp)
      } else if (this.$route && this.$route.params && this.$route.params.tenderId) {
        this.tenderId = Number(this.$route.params.tenderId)
      } else if (this.$route && this.$route.query && this.$route.query.tenderId) {
        this.tenderId = Number(this.$route.query.tenderId)
      }
    },
    goBack() {
      if (window.history.length > 1) {
        this.$router.go(-1)
      } else {
        this.$router.push('/projects')
      }
    },
    isCellTrimmed(cellScore) {
      return !!(cellScore && (cellScore.is_highest || cellScore.is_lowest))
    },
    switchToTab(tabName) {
      this.activeTab = tabName
      if (tabName === 'expert-matrix' && !this.matrixData) {
        this.loadMatrixSummary()
      }
    },
    handleTabClick(tab) {
      if (tab && tab.name === 'expert-matrix' && !this.matrixData) {
        this.loadMatrixSummary()
      }
    },
    async loadMatrixSummary() {
      if (!this.tenderId) return
      this.matrixLoading = true
      this.matrixForbidden = false
      try {
        const res = await expertEvaluationApi.getScoreSummary(this.tenderId)
        const payload = res && res.code === 200 && res.data ? res.data : res
        if (payload && (payload.rows || payload.experts || payload.total_experts_count !== undefined)) {
          this.matrixData = payload
        }
      } catch (err) {
        if (err && err.response && err.response.status === 403) {
          this.matrixForbidden = true
          this.matrixForbiddenMsg = (err.response.data && err.response.data.message) || '依据保密法规，多专家打分汇总矩阵仅限招标单位与评委会组长查阅'
        } else {
          const msg = (err && err.response && err.response.data && err.response.data.message) || err.message || '获取专家打分矩阵失败'
          this.$message.error(msg)
        }
      } finally {
        this.matrixLoading = false
      }
    },
    async loadTenderInfo() {
      if (!this.tenderId) return
      try {
        const resp = await tenderApi.getTenderDetail(this.tenderId)
        if (resp) {
          this.projectTitle = (resp.equipment_name || '招标项目') + ' 评标委员会综合评审'
          this.projectNumber = resp.project_number || ''
        }
      } catch (e) {
        // 忽略非致命详情拉取错误
      }
    },
    async loadExistingReport() {
      if (!this.tenderId) return
      this.loading = true
      try {
        const report = await evaluationApi.getReport(this.tenderId)
        if (report) {
          this.parseReportData(report)
        }
      } catch (e) {
        // 未生成报告时静默忽略 404
      } finally {
        this.loading = false
      }
    },
    parseReportData(report) {
      this.report = report
      if (report.report_title) {
        this.projectTitle = report.report_title
      }

      // 解析各 JSON 字段
      try {
        this.scoringSummary = typeof report.scoring_summary === 'string'
          ? JSON.parse(report.scoring_summary)
          : (report.scoring_summary || [])
      } catch (e) {
        this.scoringSummary = []
      }

      try {
        this.rankingCandidates = typeof report.ranking_list === 'string'
          ? JSON.parse(report.ranking_list)
          : (report.ranking_list || [])
      } catch (e) {
        this.rankingCandidates = []
      }

      try {
        this.disqualificationList = typeof report.disqualification_summary === 'string'
          ? JSON.parse(report.disqualification_summary)
          : (report.disqualification_summary || [])
      } catch (e) {
        this.disqualificationList = []
      }

      try {
        const rawWarnings = report.manual_review_warnings !== undefined
          ? report.manual_review_warnings
          : report.manualReviewWarnings
        const parsedWarnings = typeof rawWarnings === 'string'
          ? JSON.parse(rawWarnings)
          : rawWarnings
        this.manualReviewWarnings = Array.isArray(parsedWarnings) ? parsedWarnings : []
      } catch (e) {
        this.manualReviewWarnings = []
      }

      // 优先使用后端落库的评标基准价 base_price，缺省时从有效投标报价取最小值兜底
      const backendBasePrice = report.base_price !== undefined ? report.base_price : report.basePrice
      if (backendBasePrice !== null && backendBasePrice !== undefined && !Number.isNaN(Number(backendBasePrice))) {
        this.basePrice = Number(backendBasePrice)
      } else {
        const valid = this.scoringSummary.filter(s => !s.is_disqualified)
        if (valid.length > 0) {
          this.basePrice = Math.min(...valid.map(v => v.bid_price))
        } else {
          this.basePrice = 0.0
        }
      }
      this.$emit('report-loaded', report)
    },
    async startEvaluation(isAsync = false) {
      if (!this.tenderId) return
      this.evaluating = true
      this.taskFailed = false

      try {
        if (isAsync) {
          // 异步长任务模式
          this.taskRunning = true
          this.taskProgress = 5
          this.taskMessage = '已提交专家评标长任务，准备调度执行...'
          const res = await evaluationApi.calculate(this.tenderId, {}, true)
          if (res && res.task_id) {
            this.currentTaskId = res.task_id
            this.startPollingTask(res.task_id)
          }
        } else {
          // 同步快速打分模式
          const report = await evaluationApi.calculate(this.tenderId, {}, false)
          this.$message.success('专家评标打分计算完成，综合评审报告已生成！')
          this.parseReportData(report)
        }
      } catch (e) {
        this.$message.error('启动评标打分失败: ' + (e.message || '网络异常'))
      } finally {
        if (!isAsync) {
          this.evaluating = false
        }
      }
    },
    startPollingTask(taskId) {
      this.clearPollTimer()
      this.pollTimer = setInterval(async () => {
        try {
          const task = await evaluationApi.getTaskProgress(taskId)
          if (!task) return

          this.taskProgress = task.progress || 0
          this.taskMessage = task.message || '分析中...'

          if (task.status === 'COMPLETED') {
            this.clearPollTimer()
            this.taskRunning = false
            this.evaluating = false
            this.taskProgress = 100
            this.$message.success('长任务执行完成，评审报告已实时同步！')
            await this.loadExistingReport()
          } else if (task.status === 'FAILED') {
            this.clearPollTimer()
            this.taskRunning = false
            this.evaluating = false
            this.taskFailed = true
            this.$message.error('评标长任务执行失败: ' + (task.error_message || '未知异常'))
          }
        } catch (e) {
          // 轮询异常静默重试
        }
      }, 1000)
    },
    clearPollTimer() {
      if (this.pollTimer) {
        clearInterval(this.pollTimer)
        this.pollTimer = null
      }
    },
    async handleDownloadDocx() {
      if (!this.tenderId) return
      this.downloading = true
      try {
        const fileName = (this.projectNumber || '标段' + this.tenderId) + '_评标委员会综合评审报告.docx'
        await evaluationApi.downloadDocx(this.tenderId, fileName)
        this.$message.success('综合评审报告 Word 文档导出下载成功！')
      } catch (e) {
        this.$message.error('导出 Word 失败: ' + (e.message || '未知错误'))
      } finally {
        this.downloading = false
      }
    },
    getMedalIcon(rank) {
      if (rank === 1) return '🥇'
      if (rank === 2) return '🥈'
      if (rank === 3) return '🥉'
      return '🎖️'
    },
    getRankTitle(rank) {
      if (rank === 1) return '第一中标候选人'
      if (rank === 2) return '第二中标候选人'
      if (rank === 3) return '第三中标候选人'
      return '候选人第 ' + rank + ' 名'
    },
    formatNumber(num) {
      if (num === null || num === undefined) return '0.00'
      return Number(num).toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
    },
    formatScore(val) {
      if (val === null || val === undefined) return '0.00'
      return Number(val).toFixed(2)
    },
    formatManualReviewWarning(warn) {
      if (!warn || typeof warn !== 'object') return ''
      return (
        warn.warning ||
        warn.reason ||
        warn.message ||
        warn.deviation_desc ||
        warn.tender_requirement ||
        '存在需人工核实的存疑条款，请结合投标文件原文复核'
      )
    }
  }
}
</script>

<style scoped>
.evaluation-dashboard {
  padding: 20px 24px;
  background-color: #F5F7FA;
  min-height: calc(100vh - 84px);
}

.evaluation-dashboard.is-inline {
  padding: 0;
  background-color: transparent;
  min-height: auto;
}

.num-tabular {
  font-variant-numeric: tabular-nums;
}

.eval-header-bar {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: flex-start;
  gap: 12px;
  padding: 16px 20px;
  background: #FFFFFF;
  border: 1px solid #E5E6EB;
  border-radius: 4px;
  margin-bottom: 16px;
}

.header-left {
  display: flex;
  align-items: flex-start;
  gap: 12px;
  min-width: 0;
  flex: 1 1 320px;
}

.title-group {
  display: flex;
  flex-direction: column;
  gap: 6px;
  min-width: 0;
}

.project-title {
  margin: 0;
  font-size: 18px;
  line-height: 1.45;
  font-weight: 700;
  color: #1D2129;
  word-break: break-word;
}

.meta-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.header-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
}

/* 进度卡片 */
.progress-card {
  margin-bottom: 16px;
  border-left: 4px solid #165DFF !important;
}

.progress-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  font-weight: 600;
}

.task-msg {
  margin-top: 10px;
  font-size: 13px;
  color: #4E5969;
}

/* 章节通用样式 */
.section-block {
  background: #FFFFFF;
  padding: 20px;
  border: 1px solid #E5E6EB;
  border-radius: 4px;
  margin-bottom: 16px;
}

.section-title {
  margin: 0 0 14px 0;
  font-size: 15px;
  font-weight: 700;
  color: #1D2129;
  display: flex;
  align-items: center;
  gap: 8px;
}

.section-header-flex {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  margin-bottom: 14px;
}

.base-price-tag {
  font-size: 13px;
  color: #4E5969;
  background: #F7F8FA;
  border: 1px solid #E5E6EB;
  padding: 5px 12px;
  border-radius: 3px;
}

.base-price-tag strong {
  color: #00B42A;
  font-size: 14px;
}

/* 废标剔除条与卡片 */
.disq-elimination-strip {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  padding: 10px 14px;
  margin-bottom: 14px;
  background: #FFF2F0;
  border: 1px solid #FFCCC7;
  border-left: 4px solid #F53F3F;
  border-radius: 4px;
}

.elim-left {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.elim-badge {
  background: #F53F3F;
  color: #FFFFFF;
  font-size: 11px;
  font-weight: 700;
  padding: 2px 7px;
  border-radius: 3px;
  flex-shrink: 0;
}

.elim-text {
  font-size: 13px;
  color: #86181D;
  line-height: 1.5;
}

.disq-alert {
  margin-bottom: 16px;
}

.manual-review-block {
  border-left: 4px solid #f59e0b;
  background: #fffdf7;
}

.manual-review-alert {
  margin-bottom: 12px;
}

.manual-review-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.manual-review-item {
  display: flex;
  align-items: flex-start;
  flex-wrap: wrap;
  gap: 8px;
  padding: 8px 12px;
  background: #fffbeb;
  border: 1px solid #fde68a;
  border-radius: 6px;
  font-size: 13px;
  color: #78350f;
  line-height: 1.5;
}

.mrw-badge {
  flex-shrink: 0;
  margin-top: 2px;
}

.mrw-clause {
  color: #92400e;
}

.mrw-text {
  color: #78350f;
}

.mrw-count {
  color: #b45309;
  font-size: 12px;
}

.disq-cards-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(320px, 1fr));
  gap: 14px;
}

.disq-item-card {
  background: #fef2f2;
  border: 1px solid #fecaca;
  border-radius: 6px;
  padding: 14px;
}

.disq-item-header {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 8px;
}

.disq-badge {
  background: #dc2626;
  color: #ffffff;
  font-size: 11px;
  padding: 2px 6px;
  border-radius: 4px;
  font-weight: 600;
}

.disq-name {
  color: #991b1b;
  font-size: 14px;
}

.disq-clause, .disq-reason {
  margin: 4px 0;
  font-size: 12px;
  color: #7f1d1d;
  line-height: 1.5;
}

/* 中标候选人卡片 */
.candidates-row {
  margin-top: 10px;
}

.candidate-card {
  background: #FFFFFF;
  border-radius: 4px;
  border: 1px solid #E5E6EB;
  padding: 18px;
  position: relative;
  overflow: hidden;
  transition: border-color 0.2s ease;
}

.candidate-card:hover {
  border-color: #165DFF;
}

.candidate-card.rank-1 {
  border-color: #FFE58F;
  border-top: 3px solid #FF7D00;
  background: #FFFDF5;
}

.candidate-card.rank-2 {
  border-color: #E5E6EB;
  border-top: 3px solid #86909C;
  background: #F7F8FA;
}

.candidate-card.rank-3 {
  border-color: #FFD591;
  border-top: 3px solid #D46B08;
  background: #FFFAF4;
}

.cand-badge {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-bottom: 12px;
}

.medal-icon {
  font-size: 20px;
}

.rank-title {
  font-size: 13px;
  font-weight: 700;
  color: #475569;
}

.rank-1 .rank-title {
  color: #b45309;
}

.cand-name {
  font-size: 16px;
  font-weight: 700;
  color: #0f172a;
  margin-bottom: 16px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.cand-details {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.cand-stat {
  display: flex;
  justify-content: space-between;
  align-items: center;
  font-size: 13px;
}

.stat-label {
  color: #64748b;
}

.stat-val.total {
  font-size: 18px;
  color: #165DFF;
}

.rank-1 .stat-val.total {
  color: #FF7D00;
}

.stat-val.price {
  font-weight: 600;
  color: #1D2129;
}

/* 分数直观对比条 */
.bars-container {
  display: flex;
  flex-direction: column;
  gap: 12px;
  background: #F7F8FA;
  border: 1px solid #E5E6EB;
  padding: 16px;
  border-radius: 6px;
}

.score-bar-row {
  display: flex;
  align-items: center;
  gap: 14px;
}

.bar-label {
  width: 220px;
  display: flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
}

.bar-rank-badge {
  display: inline-block;
  width: 26px;
  height: 22px;
  line-height: 22px;
  text-align: center;
  border-radius: 4px;
  font-size: 12px;
  font-weight: 700;
  background: #e2e8f0;
  color: #475569;
}

.bar-rank-badge.badge-1 {
  background: #fef3c7;
  color: #b45309;
}

.bar-rank-badge.badge-2 {
  background: #e2e8f0;
  color: #334155;
}

.bar-rank-badge.badge-3 {
  background: #ffedd5;
  color: #c2410c;
}

.bar-name {
  font-size: 13px;
  font-weight: 600;
  color: #1e293b;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.bar-track {
  flex: 1;
  height: 24px;
  background: #E5E6EB;
  border-radius: 4px;
  display: flex;
  overflow: hidden;
}

.bar-segment {
  height: 100%;
  display: flex;
  align-items: center;
  justify-content: center;
  transition: width 0.4s ease;
}

.bar-segment.tech {
  background: #165DFF;
}

.bar-segment.biz {
  background: #00B42A;
}

.bar-segment.other {
  background: #722ED1;
}

.seg-text {
  color: #ffffff;
  font-size: 11px;
  font-weight: 600;
  white-space: nowrap;
}

.bar-total {
  width: 80px;
  text-align: right;
  font-size: 13px;
  color: #334155;
  flex-shrink: 0;
}

.bar-total strong {
  font-size: 15px;
  color: #0f172a;
}

/* 表格样式 */
.rank-tag {
  font-weight: 700;
  font-size: 13px;
}

.rank-tag.gold {
  color: #d97706;
}

.rank-tag.silver {
  color: #64748b;
}

.rank-tag.bronze {
  color: #c2410c;
}

.disq-tag {
  color: #dc2626;
  font-weight: 700;
}

.score-num.tech {
  color: #165DFF;
  font-weight: 600;
}

.score-num.biz {
  color: #00B42A;
  font-weight: 600;
}

.score-total {
  font-size: 14px;
  color: #0f172a;
}

.text-muted {
  color: #94a3b8;
}

.text-danger {
  color: #dc2626;
  font-weight: 600;
}

/* 空态卡片 */
.empty-placeholder {
  text-align: center;
  padding: 60px 20px;
  background: #ffffff;
  border-radius: 8px;
}

.empty-icon {
  font-size: 56px;
  color: #94a3b8;
  margin-bottom: 16px;
}

.empty-placeholder h3 {
  font-size: 18px;
  color: #1e293b;
  margin-bottom: 8px;
}

.empty-placeholder p {
  color: #64748b;
  max-width: 520px;
  margin: 0 auto 24px auto;
  line-height: 1.6;
}

/* 选项卡与矩阵样式 */
.evaluation-tabs-container {
  background: #ffffff;
  border-radius: 8px;
  margin-top: 10px;
}

.matrix-content-pane {
  padding: 10px 0;
}

.matrix-rule-banner {
  display: flex;
  align-items: center;
  background: #fdf6ec;
  border: 1px solid #faecd8;
  border-radius: 6px;
  padding: 12px 18px;
  margin-bottom: 20px;
  color: #e6a23c;
  font-size: 14px;
}

.rule-icon {
  font-size: 18px;
  margin-right: 10px;
}

.rule-text {
  font-weight: 500;
  line-height: 1.5;
}

.matrix-stat-row {
  margin-bottom: 20px;
}

.stat-card {
  background: #F7F8FA;
  border: 1px solid #E5E6EB;
  border-radius: 6px;
  padding: 16px;
  text-align: center;
}

.stat-num {
  font-size: 24px;
  font-weight: 700;
  color: #1D2129;
  margin-bottom: 4px;
}

.stat-desc {
  font-size: 12px;
  color: #4E5969;
}

.matrix-table-container {
  margin-top: 10px;
}

.expert-score-cell {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 2px;
  padding: 4px 6px;
}

.expert-score-cell.is-trimmed-cell {
  border: 1px dashed #D9DCE3;
  background: #F7F8FA;
  border-radius: 4px;
  padding: 6px 8px;
}

.cell-total {
  font-size: 15px;
  color: #1D2129;
}

.cell-sub {
  font-size: 11px;
  color: #86909C;
}

.expert-score-cell.is-trimmed-cell .cell-total,
.expert-score-cell.is-trimmed-cell .cell-sub {
  text-decoration: line-through;
  color: #86909C;
}

.cell-tags {
  margin-top: 4px;
}

.trimmed-badge {
  display: inline-block;
  font-size: 11px;
  font-weight: 600;
  line-height: 1.4;
  padding: 1px 6px;
  border-radius: 3px;
}

.trimmed-badge.is-high {
  color: #CB2634;
  background: #FFF2F0;
  border: 1px solid #FFCCC7;
}

.trimmed-badge.is-low {
  color: #D46B08;
  background: #FFF7E8;
  border: 1px solid #FFD591;
}
</style>
