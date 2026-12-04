<template>
  <component
    :is="inline ? 'div' : 'el-dialog'"
    v-bind="containerProps"
    v-on="containerListeners"
  >
    <div v-loading="loading" class="compliance-body">
      <!-- ── 顶部状态与统计面板 ── -->
      <div v-if="report" class="compliance-overview-card" :class="'status-border-' + (report.overall_status || 'RISK').toLowerCase()">
        <div class="overview-header">
          <div class="overview-title-group">
            <span class="overview-title">总体合规审查结论：</span>
            <el-tag :type="overallStatusTagType(report.overall_status)" effect="dark" size="medium" class="status-tag">
              <i :class="overallStatusIcon(report.overall_status)"></i>
              {{ overallStatusText(report.overall_status) }}
            </el-tag>
          </div>
          <div class="overview-actions">
            <el-button
              size="small"
              type="primary"
              :plain="inline"
              icon="el-icon-refresh"
              :loading="analyzing"
              @click="triggerReanalyze"
            >重新执行合规比对</el-button>
          </div>
        </div>

        <div class="overview-summary-text">
          {{ report.summary || '暂无总结描述' }}
        </div>

        <div v-if="agentStats" class="agent-stats-bar num-tabular">
          <span class="agent-stats-label"><i class="el-icon-cpu"></i> 智能核查统计：</span>
          <el-tag size="mini" type="success" effect="plain">常规核查 {{ agentStats.fast_path_count }} 条</el-tag>
          <span class="stats-sep">·</span>
          <el-tag size="mini" type="primary" effect="plain">深度核查 {{ agentStats.agent_path_count }} 条</el-tag>
          <span class="stats-sep">·</span>
          <el-tag size="mini" type="info" effect="plain">证据溯源 {{ agentStats.total_tool_calls }} 次</el-tag>
        </div>

        <div class="overview-stats-grid num-tabular">
          <div class="stat-box stat-pass">
            <div class="stat-num">{{ passCount }}</div>
            <div class="stat-label">合规/正偏离项</div>
          </div>
          <div class="stat-box stat-fail">
            <div class="stat-num">{{ failCount }}</div>
            <div class="stat-label">负偏离/废标项</div>
          </div>
          <div class="stat-box stat-review">
            <div class="stat-num">{{ reviewCount }}</div>
            <div class="stat-label">待人工复核</div>
          </div>
          <div class="stat-box stat-risk">
            <div class="stat-num">{{ riskCount }}</div>
            <div class="stat-label">缺漏/风险项</div>
          </div>
          <div class="stat-box stat-total">
            <div class="stat-num">{{ totalItemCount }}</div>
            <div class="stat-label">核查条款总数</div>
          </div>
        </div>
      </div>

      <!-- ── 人工重点复核警示条（含 ★ 条款或 NEEDS_REVIEW） ── -->
      <el-alert
        v-if="showManualReviewBanner"
        type="warning"
        show-icon
        :closable="false"
        title="存在待人工复核条款，请重点核对关键及 ★ 实质性条款"
        class="manual-review-banner"
      >
        <div class="manual-review-banner-body">
          <div class="manual-review-desc">
            以下条款存在语义不确定、证据上下文不足或低置信度判定，请结合招投标文件原文人工复核裁定：
          </div>
          <div v-if="displayReviewItems.length > 0" class="manual-review-tags">
            <el-tag
              v-for="(item, idx) in displayReviewItems"
              :key="'rev-' + idx"
              size="mini"
              type="warning"
              effect="plain"
              class="manual-review-item-tag"
            >{{ item }}</el-tag>
          </div>
        </div>
      </el-alert>

      <!-- ── 尚未生成报告的引导视图 ── -->
      <div v-if="!loading && !report" class="compliance-empty-card">
        <i class="el-icon-document-checked empty-icon"></i>
        <div class="empty-title">该投标尚未生成合规比对与偏离表</div>
        <div class="empty-desc">点击下方按钮，自动跨文档定向核对招标文件与投标文件，生成双向页码溯源偏离表。</div>
        <el-button
          type="primary"
          :plain="inline"
          icon="el-icon-cpu"
          :loading="analyzing"
          @click="triggerReanalyze"
        >立即生成跨文档偏离表</el-button>
      </div>

      <!-- ── 表格内容区 ── -->
      <div v-if="report" class="compliance-tables-wrapper">
        <div class="filter-toolbar">
          <div class="filter-left num-tabular">
            <span class="filter-label">偏离状态筛选：</span>
            <el-radio-group v-model="filterStatus" size="small">
              <el-radio-button label="ALL">全部 ({{ totalItemCount }})</el-radio-button>
              <el-radio-button label="NEGATIVE_DEVIATION">负偏离 ({{ failCount }})</el-radio-button>
              <el-radio-button label="NEEDS_REVIEW">待复核 ({{ reviewCount }})</el-radio-button>
              <el-radio-button label="COMPLIANT">合规 ({{ passCount }})</el-radio-button>
              <el-radio-button label="MISSING">未响应 ({{ riskCount }})</el-radio-button>
            </el-radio-group>
          </div>
          <div class="filter-right">
            <el-input
              v-model="keyword"
              placeholder="搜索条款或指标名称..."
              size="small"
              prefix-icon="el-icon-search"
              clearable
              style="width: 220px;"
            />
          </div>
        </div>

        <el-tabs v-model="activeTab" type="border-card">
          <!-- 1. 废标红线核查表 -->
          <el-tab-pane name="disqualification">
            <span slot="label">
              <i class="el-icon-warning"></i> 废标红线核查
              <el-badge v-if="filteredDisqualification.length" :value="filteredDisqualification.length" class="tab-badge" />
            </span>
            <el-table ref="disqTable" :data="filteredDisqualification" stripe style="width: 100%" size="small" empty-text="无匹配核查项">
              <el-table-column type="expand" width="42">
                <template slot-scope="scope">
                  <agent-trace-timeline
                    :trace="scope.row.agent_trace || scope.row.agentTrace"
                    :review-mode="scope.row.review_mode || scope.row.reviewMode || ''"
                    :deviation-desc="scope.row.deviation_desc || ''"
                  />
                </template>
              </el-table-column>
              <el-table-column prop="item_no" label="序号" width="75" align="center" />
              <el-table-column label="招标文件要求（废标条款）" min-width="220">
                <template slot-scope="scope">
                  <div class="req-title">
                    <span v-if="scope.row.is_starred" class="star-badge">★</span>
                    <span class="req-text">{{ scope.row.tender_requirement }}</span>
                  </div>
                  <div v-if="scope.row.tender_page || isAgentMode(scope.row)" class="page-badge-row">
                    <el-tag v-if="scope.row.tender_page" size="mini" type="info">招标文档 第 {{ scope.row.tender_page }} 页</el-tag>
                    <el-tag v-if="isAgentMode(scope.row)" size="mini" type="primary" effect="plain" class="agent-mode-tag">深度核查</el-tag>
                  </div>
                  <div v-if="scope.row.tender_quote" class="quote-box">
                    <span class="quote-label">原文摘要：</span>{{ scope.row.tender_quote }}
                  </div>
                </template>
              </el-table-column>
              <el-table-column label="投标文件响应与证据" min-width="220">
                <template slot-scope="scope">
                  <div class="resp-text">{{ scope.row.bid_response }}</div>
                  <div v-if="scope.row.bid_page" class="page-badge-row">
                    <el-tag size="mini" type="success">投标文档 第 {{ scope.row.bid_page }} 页</el-tag>
                  </div>
                  <div v-if="scope.row.bid_quote" class="quote-box bid-quote">
                    <span class="quote-label">响应原文：</span>{{ scope.row.bid_quote }}
                  </div>
                </template>
              </el-table-column>
              <el-table-column label="合规判定" width="130" align="center">
                <template slot-scope="scope">
                  <div class="status-cell">
                    <el-tag
                      :type="getStatusTagType(scope.row.status)"
                      :class="{ 'needs-review-tag': isNeedsReview(scope.row.status) }"
                      size="small"
                    >
                      {{ getStatusLabel(scope.row.status) }}
                    </el-tag>
                    <el-button
                      v-if="hasAgentTrace(scope.row)"
                      type="text"
                      size="mini"
                      class="trace-toggle-btn"
                      @click="toggleRowExpand('disqTable', scope.row)"
                    >查看核查追溯</el-button>
                  </div>
                </template>
              </el-table-column>
              <el-table-column prop="deviation_desc" label="偏离与审查说明" min-width="160" />
              <el-table-column label="置信度" width="80" align="center">
                <template slot-scope="scope">
                  <span class="confidence-text" :class="'conf-' + (scope.row.confidence || 'high').toLowerCase()">
                    {{ confidenceLabel(scope.row.confidence) }}
                  </span>
                </template>
              </el-table-column>
            </el-table>
          </el-tab-pane>

          <!-- 2. 技术规格偏离表 -->
          <el-tab-pane name="technical">
            <span slot="label">
              <i class="el-icon-cpu"></i> 技术规格偏离表
              <el-badge v-if="filteredTechnical.length" :value="filteredTechnical.length" class="tab-badge" />
            </span>
            <el-table ref="techTable" :data="filteredTechnical" stripe style="width: 100%" size="small" empty-text="无匹配技术偏离项">
              <el-table-column type="expand" width="42">
                <template slot-scope="scope">
                  <agent-trace-timeline
                    :trace="scope.row.agent_trace || scope.row.agentTrace"
                    :review-mode="scope.row.review_mode || scope.row.reviewMode || ''"
                    :deviation-desc="scope.row.deviation_desc || ''"
                  />
                </template>
              </el-table-column>
              <el-table-column prop="item_no" label="序号" width="75" align="center" />
              <el-table-column prop="parameter_name" label="技术参数名称" width="130" />
              <el-table-column label="招标文件规格要求" min-width="210">
                <template slot-scope="scope">
                  <div class="req-title">
                    <span v-if="scope.row.is_starred" class="star-badge">★</span>
                    <span class="req-text">{{ scope.row.tender_requirement }}</span>
                  </div>
                  <div v-if="scope.row.tender_page || isAgentMode(scope.row)" class="page-badge-row">
                    <el-tag v-if="scope.row.tender_page" size="mini" type="info">招标文档 第 {{ scope.row.tender_page }} 页</el-tag>
                    <el-tag v-if="isAgentMode(scope.row)" size="mini" type="primary" effect="plain" class="agent-mode-tag">深度核查</el-tag>
                  </div>
                  <div v-if="scope.row.tender_quote" class="quote-box">
                    <span class="quote-label">原文摘要：</span>{{ scope.row.tender_quote }}
                  </div>
                </template>
              </el-table-column>
              <el-table-column label="投标文件响应规格" min-width="210">
                <template slot-scope="scope">
                  <div class="resp-text">{{ scope.row.bid_response }}</div>
                  <div v-if="scope.row.bid_page" class="page-badge-row">
                    <el-tag size="mini" type="success">投标文档 第 {{ scope.row.bid_page }} 页</el-tag>
                  </div>
                  <div v-if="scope.row.bid_quote" class="quote-box bid-quote">
                    <span class="quote-label">响应原文：</span>{{ scope.row.bid_quote }}
                  </div>
                </template>
              </el-table-column>
              <el-table-column label="偏离判定" width="130" align="center">
                <template slot-scope="scope">
                  <div class="status-cell">
                    <el-tag
                      :type="getStatusTagType(scope.row.status)"
                      :class="{ 'needs-review-tag': isNeedsReview(scope.row.status) }"
                      size="small"
                    >
                      {{ getStatusLabel(scope.row.status) }}
                    </el-tag>
                    <el-button
                      v-if="hasAgentTrace(scope.row)"
                      type="text"
                      size="mini"
                      class="trace-toggle-btn"
                      @click="toggleRowExpand('techTable', scope.row)"
                    >查看核查追溯</el-button>
                  </div>
                </template>
              </el-table-column>
              <el-table-column prop="deviation_desc" label="偏离说明" min-width="150" />
              <el-table-column label="置信度" width="80" align="center">
                <template slot-scope="scope">
                  <span class="confidence-text" :class="'conf-' + (scope.row.confidence || 'high').toLowerCase()">
                    {{ confidenceLabel(scope.row.confidence) }}
                  </span>
                </template>
              </el-table-column>
              <el-table-column label="人工复核 / 裁决" width="160" align="center">
                <template slot-scope="scope">
                  <div class="decision-cell">
                    <el-button
                      v-if="isNeedsReview(scope.row.status)"
                      type="text"
                      size="mini"
                      class="decision-link-btn"
                      @click="openDecisionDialog('technical', scope.row)"
                    >人工裁决</el-button>
                    <template v-else-if="hasManualDecision(scope.row)">
                      <el-tooltip
                        :content="manualReason(scope.row) || '已完成人工复核裁决'"
                        placement="top"
                        :disabled="!manualReason(scope.row)"
                      >
                        <el-tag size="mini" type="info" effect="plain" class="manual-decided-tag">
                          已人工复核 · {{ decidedBy(scope.row) }}
                        </el-tag>
                      </el-tooltip>
                      <div v-if="manualReason(scope.row)" class="manual-reason-sub" :title="manualReason(scope.row)">
                        {{ manualReason(scope.row) }}
                      </div>
                    </template>
                    <span v-else class="muted-dash">—</span>
                  </div>
                </template>
              </el-table-column>
            </el-table>
          </el-tab-pane>

          <!-- 3. 商务条款偏离表 -->
          <el-tab-pane name="business">
            <span slot="label">
              <i class="el-icon-tickets"></i> 商务条款偏离表
              <el-badge v-if="filteredBusiness.length" :value="filteredBusiness.length" class="tab-badge" />
            </span>
            <el-table ref="busTable" :data="filteredBusiness" stripe style="width: 100%" size="small" empty-text="无匹配商务偏离项">
              <el-table-column type="expand" width="42">
                <template slot-scope="scope">
                  <agent-trace-timeline
                    :trace="scope.row.agent_trace || scope.row.agentTrace"
                    :review-mode="scope.row.review_mode || scope.row.reviewMode || ''"
                    :deviation-desc="scope.row.deviation_desc || ''"
                  />
                </template>
              </el-table-column>
              <el-table-column prop="item_no" label="序号" width="75" align="center" />
              <el-table-column prop="parameter_name" label="商务条款项" width="130" />
              <el-table-column label="招标文件要求" min-width="210">
                <template slot-scope="scope">
                  <div class="req-title">
                    <span v-if="scope.row.is_starred" class="star-badge">★</span>
                    <span class="req-text">{{ scope.row.tender_requirement }}</span>
                  </div>
                  <div v-if="scope.row.tender_page || isAgentMode(scope.row)" class="page-badge-row">
                    <el-tag v-if="scope.row.tender_page" size="mini" type="info">招标文档 第 {{ scope.row.tender_page }} 页</el-tag>
                    <el-tag v-if="isAgentMode(scope.row)" size="mini" type="primary" effect="plain" class="agent-mode-tag">深度核查</el-tag>
                  </div>
                  <div v-if="scope.row.tender_quote" class="quote-box">
                    <span class="quote-label">原文摘要：</span>{{ scope.row.tender_quote }}
                  </div>
                </template>
              </el-table-column>
              <el-table-column label="投标响应说明" min-width="210">
                <template slot-scope="scope">
                  <div class="resp-text">{{ scope.row.bid_response }}</div>
                  <div v-if="scope.row.bid_page" class="page-badge-row">
                    <el-tag size="mini" type="success">投标文档 第 {{ scope.row.bid_page }} 页</el-tag>
                  </div>
                  <div v-if="scope.row.bid_quote" class="quote-box bid-quote">
                    <span class="quote-label">响应原文：</span>{{ scope.row.bid_quote }}
                  </div>
                </template>
              </el-table-column>
              <el-table-column label="偏离判定" width="130" align="center">
                <template slot-scope="scope">
                  <div class="status-cell">
                    <el-tag
                      :type="getStatusTagType(scope.row.status)"
                      :class="{ 'needs-review-tag': isNeedsReview(scope.row.status) }"
                      size="small"
                    >
                      {{ getStatusLabel(scope.row.status) }}
                    </el-tag>
                    <el-button
                      v-if="hasAgentTrace(scope.row)"
                      type="text"
                      size="mini"
                      class="trace-toggle-btn"
                      @click="toggleRowExpand('busTable', scope.row)"
                    >查看核查追溯</el-button>
                  </div>
                </template>
              </el-table-column>
              <el-table-column prop="deviation_desc" label="偏离说明" min-width="150" />
              <el-table-column label="置信度" width="80" align="center">
                <template slot-scope="scope">
                  <span class="confidence-text" :class="'conf-' + (scope.row.confidence || 'high').toLowerCase()">
                    {{ confidenceLabel(scope.row.confidence) }}
                  </span>
                </template>
              </el-table-column>
              <el-table-column label="人工复核 / 裁决" width="160" align="center">
                <template slot-scope="scope">
                  <div class="decision-cell">
                    <el-button
                      v-if="isNeedsReview(scope.row.status)"
                      type="text"
                      size="mini"
                      class="decision-link-btn"
                      @click="openDecisionDialog('business', scope.row)"
                    >人工裁决</el-button>
                    <template v-else-if="hasManualDecision(scope.row)">
                      <el-tooltip
                        :content="manualReason(scope.row) || '已完成人工复核裁决'"
                        placement="top"
                        :disabled="!manualReason(scope.row)"
                      >
                        <el-tag size="mini" type="info" effect="plain" class="manual-decided-tag">
                          已人工复核 · {{ decidedBy(scope.row) }}
                        </el-tag>
                      </el-tooltip>
                      <div v-if="manualReason(scope.row)" class="manual-reason-sub" :title="manualReason(scope.row)">
                        {{ manualReason(scope.row) }}
                      </div>
                    </template>
                    <span v-else class="muted-dash">—</span>
                  </div>
                </template>
              </el-table-column>
            </el-table>
          </el-tab-pane>
        </el-tabs>

        <!-- ── 人工复核裁决留痕（紧凑可折叠） ── -->
        <div class="audit-trail-card">
          <div class="audit-trail-header" @click="auditsExpanded = !auditsExpanded">
            <div class="audit-trail-title">
              <i :class="auditsExpanded ? 'el-icon-arrow-down' : 'el-icon-arrow-right'"></i>
              <span>人工复核裁决留痕（{{ audits.length }} 条）</span>
            </div>
            <span class="audit-trail-toggle-text">{{ auditsExpanded ? '收起' : '展开查看' }}</span>
          </div>
          <div v-show="auditsExpanded" class="audit-trail-body">
            <div v-if="!audits.length" class="audit-empty-tip">暂无人工复核裁决记录</div>
            <el-table
              v-else
              :data="audits"
              size="mini"
              border
              stripe
              style="width: 100%"
            >
              <el-table-column label="时间" width="165">
                <template slot-scope="scope">
                  <span class="num-cell">{{ formatAuditTime(scope.row.created_at || scope.row.createdAt || scope.row.decided_at || scope.row.decidedAt) }}</span>
                </template>
              </el-table-column>
              <el-table-column label="操作人" width="110">
                <template slot-scope="scope">
                  {{ scope.row.reviewer_username || scope.row.reviewerUsername || scope.row.decided_by || scope.row.decidedBy || scope.row.operator || '审查员' }}
                </template>
              </el-table-column>
              <el-table-column label="条款名" min-width="150" show-overflow-tooltip>
                <template slot-scope="scope">
                  {{ formatAuditItemName(scope.row) }}
                </template>
              </el-table-column>
              <el-table-column label="状态变更" width="210">
                <template slot-scope="scope">
                  <span class="audit-status-old">{{ getStatusLabel(scope.row.old_status || scope.row.oldStatus || scope.row.previous_status || scope.row.previousStatus || 'NEEDS_REVIEW') }}</span>
                  <span class="audit-status-arrow">→</span>
                  <span class="audit-status-new">{{ getStatusLabel(scope.row.new_status || scope.row.newStatus || scope.row.decision) }}</span>
                </template>
              </el-table-column>
              <el-table-column label="裁决理由" min-width="200" show-overflow-tooltip>
                <template slot-scope="scope">
                  {{ scope.row.decision_reason || scope.row.decisionReason || scope.row.reason || scope.row.manual_reason || scope.row.manualReason || '—' }}
                </template>
              </el-table-column>
            </el-table>
          </div>
        </div>
      </div>
    </div>

    <!-- ── 人工复核裁决弹窗（append-to-body 防止遮罩嵌套错位） ── -->
    <el-dialog
      title="人工复核裁决"
      :visible.sync="decisionDialog.visible"
      width="620px"
      append-to-body
      :close-on-click-modal="false"
      custom-class="manual-decision-dialog"
    >
      <div v-if="decisionDialog.row" class="decision-context-box">
        <div class="decision-context-block">
          <div class="context-label">
            原招标条款<span v-if="decisionDialog.row.parameter_name">（{{ decisionDialog.row.parameter_name }}）</span>
          </div>
          <div class="context-content">
            <span v-if="decisionDialog.row.is_starred" class="star-badge">★</span>
            {{ decisionDialog.row.tender_requirement || '—' }}
          </div>
          <div v-if="decisionDialog.row.tender_quote" class="context-quote">
            原文摘要：{{ decisionDialog.row.tender_quote }}
          </div>
        </div>
        <div class="decision-context-block">
          <div class="context-label">投标响应内容</div>
          <div class="context-content">{{ decisionDialog.row.bid_response || '—' }}</div>
          <div v-if="decisionDialog.row.bid_quote" class="context-quote">
            响应原文：{{ decisionDialog.row.bid_quote }}
          </div>
        </div>
      </div>

      <el-form
        ref="decisionFormRef"
        :model="decisionForm"
        :rules="decisionRules"
        label-position="top"
        size="small"
        @submit.native.prevent
      >
        <el-form-item label="裁决结论" prop="decision">
          <el-radio-group v-model="decisionForm.decision" class="decision-radio-group">
            <el-radio label="COMPLIANT">确认通过（符合要求）</el-radio>
            <el-radio label="NEGATIVE_DEVIATION">确认实质性不响应（负偏离/废标风险）</el-radio>
          </el-radio-group>
        </el-form-item>
        <el-form-item label="裁决依据与说明" prop="reason">
          <el-input
            v-model="decisionForm.reason"
            type="textarea"
            :rows="3"
            placeholder="请填写裁决依据与说明（例如：经澄清函第2条核实满足交货期要求）"
          />
        </el-form-item>
      </el-form>

      <span slot="footer" class="dialog-footer">
        <el-button size="small" @click="decisionDialog.visible = false">取 消</el-button>
        <el-button
          type="primary"
          size="small"
          :loading="submittingDecision"
          @click="submitDecision"
        >确认提交裁决</el-button>
      </span>
    </el-dialog>

    <span v-if="!inline" slot="footer" class="dialog-footer">
      <el-button @click="handleClose">关 闭</el-button>
    </span>
  </component>
</template>

<script>
import { bidApi, bidComplianceApi } from '@/services/api';
import AgentTraceTimeline from './AgentTraceTimeline.vue';

export default {
  name: 'BidComplianceModal',
  components: {
    AgentTraceTimeline
  },
  props: {
    inline: {
      type: Boolean,
      default: false
    },
    visible: {
      type: Boolean,
      default: false
    },
    bidId: {
      type: [Number, String],
      default: null
    },
    bidInfo: {
      type: Object,
      default: () => ({})
    }
  },
  data() {
    return {
      loading: false,
      analyzing: false,
      report: null,
      activeTab: 'disqualification',
      filterStatus: 'ALL',
      keyword: '',
      disqualificationList: [],
      technicalList: [],
      businessList: [],
      audits: [],
      auditsExpanded: false,
      submittingDecision: false,
      decisionDialog: {
        visible: false,
        tableType: '',
        itemIndex: -1,
        row: null
      },
      decisionForm: {
        decision: 'COMPLIANT',
        reason: ''
      },
      decisionRules: {
        decision: [{ required: true, message: '请选择裁决结论', trigger: 'change' }],
        reason: [
          {
            required: true,
            validator: (rule, value, callback) => {
              if (!value || !String(value).trim()) {
                callback(new Error('请填写裁决依据与说明'));
                return;
              }
              callback();
            },
            trigger: 'blur'
          }
        ]
      }
    };
  },
  computed: {
    containerProps() {
      if (this.inline) {
        return { class: 'compliance-inline-panel' };
      }
      return {
        title: this.dialogTitle,
        visible: this.visible,
        width: '1100px',
        top: '5vh',
        customClass: 'compliance-dialog',
        beforeClose: this.handleClose
      };
    },
    containerListeners() {
      if (this.inline) return {};
      return {
        open: this.loadReport
      };
    },
    dialogTitle() {
      const mName = (this.bidInfo && this.bidInfo.manufacturer_name) || (this.bidInfo && this.bidInfo.manufacturerName) || '';
      return mName ? `投标文件合规比对与偏离表 - ${mName}` : '投标文件合规比对与偏离表';
    },
    passCount() {
      if (!this.report) return 0;
      return this.report.pass_count ?? this.report.passCount ?? 0;
    },
    failCount() {
      if (!this.report) return 0;
      return this.report.fail_count ?? this.report.failCount ?? 0;
    },
    reviewCount() {
      if (!this.report) return 0;
      const explicit = this.report.review_count ?? this.report.reviewCount;
      if (explicit !== undefined && explicit !== null) return explicit;
      return this.needsReviewFallbackItems.length;
    },
    riskCount() {
      if (!this.report) return 0;
      return this.report.risk_count ?? this.report.riskCount ?? 0;
    },
    agentStats() {
      if (!this.report) return null;
      const raw = this.report.agent_stats !== undefined
        ? this.report.agent_stats
        : (this.report.agentStats !== undefined
          ? this.report.agentStats
          : (this.report.agent_stats_json !== undefined ? this.report.agent_stats_json : this.report.agentStatsJson));
      const obj = this.safeParseObject(raw);
      if (!obj) return null;
      return {
        fast_path_count: Number(obj.fast_path_count ?? obj.fastPathCount ?? 0) || 0,
        agent_path_count: Number(obj.agent_path_count ?? obj.agentPathCount ?? 0) || 0,
        total_tool_calls: Number(obj.total_tool_calls ?? obj.totalToolCalls ?? 0) || 0
      };
    },
    reviewRequiredItems() {
      if (!this.report) return [];
      const raw = this.report.review_required_items !== undefined
        ? this.report.review_required_items
        : this.report.reviewRequiredItems;
      return this.safeParseJson(raw);
    },
    needsReviewFallbackItems() {
      const all = [
        ...this.disqualificationList,
        ...this.technicalList,
        ...this.businessList
      ];
      return all.filter(it => it && String(it.status || '').toUpperCase() === 'NEEDS_REVIEW');
    },
    showManualReviewBanner() {
      if (!this.report) return false;
      return this.reviewRequiredItems.length > 0 || this.reviewCount > 0 || this.needsReviewFallbackItems.length > 0;
    },
    displayReviewItems() {
      const source = this.reviewRequiredItems.length > 0
        ? this.reviewRequiredItems
        : this.needsReviewFallbackItems;
      return source
        .map(it => this.formatReviewItemLabel(it))
        .filter(Boolean);
    },
    totalItemCount() {
      return this.disqualificationList.length + this.technicalList.length + this.businessList.length;
    },
    filteredDisqualification() {
      return this.filterItems(this.disqualificationList);
    },
    filteredTechnical() {
      return this.filterItems(this.technicalList);
    },
    filteredBusiness() {
      return this.filterItems(this.businessList);
    }
  },
  watch: {
    bidId: {
      immediate: true,
      handler(val) {
        if (this.inline) {
          if (val) {
            this.loadReport();
          } else {
            this.report = null;
            this.disqualificationList = [];
            this.technicalList = [];
            this.businessList = [];
            this.audits = [];
          }
        }
      }
    }
  },
  methods: {
    handleClose() {
      this.$emit('update:visible', false);
    },
    async loadReport() {
      if (!this.bidId) return;
      this.filterStatus = 'ALL';
      this.keyword = '';
      this.loading = true;
      try {
        const [res] = await Promise.all([
          bidApi.getComplianceReport(this.bidId),
          this.loadAudits()
        ]);
        if (res && res.id) {
          this.parseReportData(res);
        } else {
          this.report = null;
          this.disqualificationList = [];
          this.technicalList = [];
          this.businessList = [];
        }
      } catch (err) {
        this.$message.error((err.response && err.response.data && err.response.data.message) || '获取合规报告失败');
      } finally {
        this.loading = false;
      }
    },
    async loadAudits() {
      if (!this.bidId) {
        this.audits = [];
        return;
      }
      try {
        const res = await bidComplianceApi.getAudits(this.bidId);
        if (Array.isArray(res)) {
          this.audits = res;
        } else if (res && Array.isArray(res.items)) {
          this.audits = res.items;
        } else if (res && Array.isArray(res.audits)) {
          this.audits = res.audits;
        } else {
          this.audits = [];
        }
      } catch (e) {
        this.audits = [];
      }
    },
    async triggerReanalyze() {
      if (!this.bidId) return;
      this.analyzing = true;
      try {
        const res = await bidApi.checkCompliance(this.bidId, {});
        this.$message.success('合规审查与偏离表分析完成');
        this.parseReportData(res);
        await this.loadAudits();
        this.$emit('updated', res);
      } catch (err) {
        this.$message.error((err.response && err.response.data && err.response.data.message) || '触发合规审查失败');
      } finally {
        this.analyzing = false;
      }
    },
    parseReportData(data) {
      if (!data) {
        this.report = null;
        this.disqualificationList = [];
        this.technicalList = [];
        this.businessList = [];
        return;
      }
      this.report = data;
      this.disqualificationList = this.safeParseJson(data.disqualification_items || data.disqualificationItems);
      this.technicalList = this.safeParseJson(data.technical_deviation_table || data.technicalDeviationTable);
      this.businessList = this.safeParseJson(data.business_deviation_table || data.businessDeviationTable);
    },
    safeParseJson(val) {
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
    safeParseObject(val) {
      if (!val) return null;
      if (typeof val === 'object' && !Array.isArray(val)) return val;
      if (typeof val === 'string') {
        try {
          const parsed = JSON.parse(val);
          return parsed && typeof parsed === 'object' && !Array.isArray(parsed) ? parsed : null;
        } catch (e) {
          return null;
        }
      }
      return null;
    },
    formatReviewItemLabel(item) {
      if (!item) return '';
      if (typeof item === 'string') return item.trim();
      if (typeof item === 'object') {
        const starPrefix = item.is_starred ? '★ ' : '';
        const title = item.parameter_name || item.clause || item.tender_requirement || item.item_no || '';
        const reason = item.reason || item.deviation_desc || '';
        if (title && reason && title !== reason) {
          return `${starPrefix}${title}（${reason}）`;
        }
        return `${starPrefix}${title || reason}`.trim();
      }
      return String(item);
    },
    isAgentMode(row) {
      if (!row) return false;
      return (row.review_mode || row.reviewMode) === 'agent';
    },
    hasAgentTrace(row) {
      if (!row) return false;
      const trace = row.agent_trace !== undefined ? row.agent_trace : row.agentTrace;
      if (Array.isArray(trace)) return trace.length > 0;
      if (typeof trace === 'string' && trace.trim()) {
        return this.safeParseJson(trace).length > 0;
      }
      return false;
    },
    isNeedsReview(st) {
      return String(st || '').toUpperCase() === 'NEEDS_REVIEW';
    },
    hasManualDecision(row) {
      if (!row) return false;
      const d = row.manual_decision !== undefined ? row.manual_decision : row.manualDecision;
      return Boolean(d && String(d).trim());
    },
    decidedBy(row) {
      if (!row) return '审查员';
      return row.decided_by || row.decidedBy || '审查员';
    },
    manualReason(row) {
      if (!row) return '';
      return row.manual_reason || row.manualReason || '';
    },
    resolveItemIndex(tableType, row) {
      const sourceList = tableType === 'technical'
        ? this.technicalList
        : (tableType === 'business' ? this.businessList : this.disqualificationList);
      const idx = sourceList.indexOf(row);
      if (idx !== -1) return idx;
      if (row && (row.item_index !== undefined || row.itemIndex !== undefined)) {
        return Number(row.item_index !== undefined ? row.item_index : row.itemIndex);
      }
      return 0;
    },
    openDecisionDialog(tableType, row) {
      this.decisionDialog = {
        visible: true,
        tableType,
        itemIndex: this.resolveItemIndex(tableType, row),
        row
      };
      this.decisionForm = {
        decision: 'COMPLIANT',
        reason: ''
      };
      this.$nextTick(() => {
        if (this.$refs.decisionFormRef) {
          this.$refs.decisionFormRef.clearValidate();
        }
      });
    },
    submitDecision() {
      if (!this.$refs.decisionFormRef) return;
      this.$refs.decisionFormRef.validate(async valid => {
        if (!valid || !this.bidId) return;
        this.submittingDecision = true;
        try {
          const payload = {
            table_type: this.decisionDialog.tableType,
            item_index: this.decisionDialog.itemIndex,
            decision: this.decisionForm.decision,
            reason: String(this.decisionForm.reason || '').trim(),
            expected_version: this.report ? this.report.version : undefined
          };
          const updated = await bidComplianceApi.decideItem(this.bidId, payload);
          if (updated && (updated.id || updated.technical_deviation_table || updated.technicalDeviationTable || updated.business_deviation_table || updated.businessDeviationTable)) {
            this.parseReportData(updated);
          } else {
            await this.loadReport();
          }
          await this.loadAudits();
          this.decisionDialog.visible = false;
          this.$message.success('人工复核裁决已提交');
          this.$emit('decision-updated', this.report || updated);
        } catch (err) {
          const status = err && err.response && err.response.status;
          if (status === 409) {
            this.decisionDialog.visible = false;
            this.$message.warning('报告已被其他审查员同步更新，已为您刷新最新数据');
            await this.loadReport();
            this.$emit('decision-updated', this.report);
          } else {
            const msg = (err && err.response && err.response.data && err.response.data.message) || (err && err.message) || '提交人工裁决失败';
            this.$message.error(msg);
          }
        } finally {
          this.submittingDecision = false;
        }
      });
    },
    formatAuditTime(val) {
      if (!val) return '—';
      const s = String(val).replace('T', ' ');
      return s.length > 19 ? s.slice(0, 19) : s;
    },
    formatAuditItemName(row) {
      if (!row) return '—';
      const name = row.item_name || row.itemName || row.parameter_name || row.parameterName || row.clause_name || row.clauseName;
      if (name) return name;
      const tbl = row.table_type || row.tableType || '';
      const tblLabel = tbl === 'technical' ? '技术偏离表' : (tbl === 'business' ? '商务偏离表' : (tbl || '偏离表'));
      const idx = row.clause_index !== undefined
        ? row.clause_index
        : (row.clauseIndex !== undefined
          ? row.clauseIndex
          : (row.item_index !== undefined ? row.item_index : row.itemIndex));
      if (idx !== undefined && idx !== null) {
        return `${tblLabel} #${Number(idx) + 1}`;
      }
      return tblLabel;
    },
    toggleRowExpand(tableRef, row) {
      const tbl = this.$refs[tableRef];
      if (tbl && typeof tbl.toggleRowExpansion === 'function') {
        tbl.toggleRowExpansion(row);
      }
    },
    filterItems(list) {
      let result = list;
      if (this.filterStatus !== 'ALL') {
        result = result.filter(it => String(it.status || '').toUpperCase() === this.filterStatus);
      }
      if (this.keyword && this.keyword.trim()) {
        const kw = this.keyword.trim().toLowerCase();
        result = result.filter(it => {
          const name = (it.parameter_name || '').toLowerCase();
          const req = (it.tender_requirement || '').toLowerCase();
          const resp = (it.bid_response || '').toLowerCase();
          const desc = (it.deviation_desc || '').toLowerCase();
          return name.includes(kw) || req.includes(kw) || resp.includes(kw) || desc.includes(kw);
        });
      }
      return result;
    },
    overallStatusTagType(st) {
      const s = (st || '').toUpperCase();
      if (s === 'PASS') return 'success';
      if (s === 'FAIL') return 'danger';
      return 'warning';
    },
    overallStatusIcon(st) {
      const s = (st || '').toUpperCase();
      if (s === 'PASS') return 'el-icon-circle-check';
      if (s === 'FAIL') return 'el-icon-circle-close';
      return 'el-icon-warning-outline';
    },
    overallStatusText(st) {
      const s = (st || '').toUpperCase();
      if (!s || s === 'NOT_CHECKED' || s === 'PENDING') return '待审查';
      if (s === 'PASS') return '通过';
      if (s === 'FAIL') return '废标风险';
      if (s === 'RISK') return '待复核';
      if (s === 'NEEDS_REVIEW') return '待人工复核';
      return '待审查';
    },
    confidenceLabel(conf) {
      const c = String(conf || 'HIGH').toUpperCase();
      if (c === 'HIGH') return '高';
      if (c === 'MEDIUM') return '中';
      if (c === 'LOW') return '低';
      return '中';
    },
    getStatusTagType(st) {
      const s = (st || '').toUpperCase();
      if (s === 'COMPLIANT') return 'success';
      if (s === 'POSITIVE_DEVIATION') return 'primary';
      if (s === 'NEGATIVE_DEVIATION') return 'danger';
      if (s === 'NEEDS_REVIEW') return 'warning';
      if (s === 'MISSING') return 'info';
      return 'info';
    },
    getStatusLabel(st) {
      const s = (st || '').toUpperCase();
      if (s === 'COMPLIANT') return '合规/无偏离';
      if (s === 'POSITIVE_DEVIATION') return '正偏离';
      if (s === 'NEGATIVE_DEVIATION') return '负偏离';
      if (s === 'NEEDS_REVIEW') return '待人工复核';
      if (s === 'MISSING') return '未响应/缺漏';
      return st || '未评定';
    },
    statusTagType(st) {
      return this.getStatusTagType(st);
    },
    statusLabel(st) {
      return this.getStatusLabel(st);
    }
  }
};
</script>

<style scoped>
.compliance-body {
  min-height: 400px;
}
.num-tabular,
.num-cell {
  font-variant-numeric: tabular-nums;
}
.compliance-overview-card {
  padding: 18px 20px;
  background: #F7F8FA;
  border: 1px solid #E5E6EB;
  border-radius: 6px;
  border-left: 5px solid #86909C;
  margin-bottom: 20px;
}
.status-border-pass {
  border-left-color: #00B42A;
}
.status-border-fail {
  border-left-color: #F53F3F;
}
.status-border-risk {
  border-left-color: #FF7D00;
}

.overview-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 12px;
}
.overview-title-group {
  display: flex;
  align-items: center;
  gap: 12px;
}
.overview-title {
  font-size: 16px;
  font-weight: 600;
  color: #1D2129;
}
.overview-summary-text {
  font-size: 13px;
  color: #4E5969;
  line-height: 1.6;
  margin-bottom: 16px;
  background: #FFFFFF;
  padding: 10px 14px;
  border-radius: 6px;
  border: 1px solid #E5E6EB;
}

.overview-stats-grid {
  display: grid;
  grid-template-columns: repeat(5, 1fr);
  gap: 12px;
}
.agent-stats-bar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 14px;
  padding: 8px 12px;
  background: #FFFFFF;
  border: 1px solid #E5E6EB;
  border-radius: 6px;
}
.agent-stats-label {
  font-size: 12px;
  font-weight: 600;
  color: #1D2129;
}
.stats-sep {
  color: #C9CDD4;
  font-weight: 700;
}
.stat-box {
  background: #FFFFFF;
  padding: 12px;
  border-radius: 6px;
  text-align: center;
  border: 1px solid #E5E6EB;
}
.stat-num {
  font-size: 22px;
  font-weight: 700;
  line-height: 1.2;
  font-variant-numeric: tabular-nums;
}
.stat-label {
  font-size: 12px;
  color: #4E5969;
  margin-top: 4px;
}
.stat-pass .stat-num {
  color: #00B42A;
}
.stat-fail .stat-num {
  color: #F53F3F;
}
.stat-review {
  background: #FFFBE6;
  border-color: #FFE58F;
}
.stat-review .stat-num {
  color: #FF7D00;
}
.stat-review .stat-label {
  color: #AD6800;
  font-weight: 500;
}
.stat-risk .stat-num {
  color: #4E5969;
}
.stat-total .stat-num {
  color: #165DFF;
}
.manual-review-banner {
  margin-bottom: 16px;
  border: 1px solid #fcd34d;
}
.manual-review-banner-body {
  margin-top: 4px;
}
.manual-review-desc {
  font-size: 12px;
  color: #92400e;
  line-height: 1.5;
}
.manual-review-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 8px;
}
.manual-review-item-tag {
  max-width: 100%;
  white-space: normal;
  height: auto;
  line-height: 1.4;
  padding: 2px 8px;
}

.compliance-empty-card {
  text-align: center;
  padding: 50px 20px;
}
.empty-icon {
  font-size: 56px;
  color: #94a3b8;
  margin-bottom: 16px;
}
.empty-title {
  font-size: 17px;
  font-weight: 600;
  color: #1e293b;
  margin-bottom: 8px;
}
.empty-desc {
  font-size: 13px;
  color: #64748b;
  max-width: 480px;
  margin: 0 auto 20px;
  line-height: 1.5;
}

.filter-toolbar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 12px;
}
.filter-label {
  font-size: 13px;
  color: #475569;
}
.tab-badge {
  margin-left: 6px;
}

.star-badge {
  color: #ef4444;
  font-weight: 700;
  margin-right: 4px;
}
.req-title {
  font-weight: 500;
  color: #1e293b;
  line-height: 1.4;
}
.resp-text {
  color: #1e293b;
  line-height: 1.4;
}
.page-badge-row {
  margin-top: 4px;
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  align-items: center;
}
.agent-mode-tag {
  border-color: #B2D4FF;
  color: #165DFF;
  background-color: #E8F3FF;
}
.status-cell {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 4px;
}
.needs-review-tag {
  background-color: #FFFBE6;
  border-color: #FF7D00;
  color: #AD6800;
  font-weight: 600;
}
.trace-toggle-btn {
  padding: 2px 4px;
  font-size: 11px;
}
.quote-box {
  margin-top: 6px;
  padding: 5px 8px;
  background: #F7F8FA;
  border-radius: 4px;
  font-size: 12px;
  color: #4E5969;
  line-height: 1.4;
}
.quote-label {
  color: #86909C;
  font-weight: 500;
}
.bid-quote {
  background: #F6FFED;
}

.confidence-text {
  font-size: 11px;
  font-weight: 600;
  padding: 2px 6px;
  border-radius: 4px;
}
.conf-high {
  color: #00B42A;
  background: #E8FFEA;
}
.conf-medium {
  color: #AD6800;
  background: #FFFBE6;
}
.conf-low {
  color: #CB2634;
  background: #FFF2F0;
}
.decision-cell {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 4px;
}
.decision-link-btn {
  color: #165DFF;
  font-weight: 600;
  padding: 2px 4px;
}
.decision-link-btn:hover,
.decision-link-btn:focus {
  color: #0E42D2;
}
.manual-decided-tag {
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
}
.manual-reason-sub {
  font-size: 11px;
  color: #86909C;
  line-height: 1.35;
  max-width: 146px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.muted-dash {
  color: #86909C;
  font-size: 12px;
}

.audit-trail-card {
  margin-top: 16px;
  border: 1px solid #E5E6EB;
  border-radius: 4px;
  background: #FFFFFF;
}
.audit-trail-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 10px 14px;
  background: #F7F8FA;
  cursor: pointer;
  user-select: none;
}
.audit-trail-header:hover {
  background: #E8F3FF;
}
.audit-trail-title {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
  font-weight: 600;
  color: #1D2129;
  font-variant-numeric: tabular-nums;
}
.audit-trail-toggle-text {
  font-size: 12px;
  color: #165DFF;
}
.audit-trail-body {
  padding: 12px 14px;
  border-top: 1px solid #E5E6EB;
}
.audit-empty-tip {
  text-align: center;
  color: #86909C;
  font-size: 12px;
  padding: 10px 0;
}
.audit-status-old {
  color: #D46B08;
  font-weight: 500;
}
.audit-status-arrow {
  margin: 0 6px;
  color: #86909C;
}
.audit-status-new {
  color: #1D2129;
  font-weight: 600;
}

.decision-context-box {
  background: #F7F8FA;
  border: 1px solid #E5E6EB;
  border-radius: 4px;
  padding: 12px 14px;
  margin-bottom: 16px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.decision-context-block {
  font-size: 13px;
  line-height: 1.5;
}
.context-label {
  font-size: 12px;
  font-weight: 600;
  color: #4E5969;
  margin-bottom: 4px;
}
.context-content {
  color: #1D2129;
}
.context-quote {
  margin-top: 4px;
  font-size: 12px;
  color: #4E5969;
  background: #FFFFFF;
  border: 1px solid #E5E6EB;
  border-radius: 3px;
  padding: 4px 8px;
}
.decision-radio-group {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding-top: 4px;
}
.decision-radio-group ::v-deep .el-radio {
  margin-right: 0;
}
</style>
