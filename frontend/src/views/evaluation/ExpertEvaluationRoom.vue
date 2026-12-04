<template>
  <div class="expert-evaluation-room" :class="{ 'is-inline': !!tenderIdProp }">
    <!-- 顶部法规提示与专家身份标头 -->
    <div class="room-header-card">
      <div class="header-main">
        <div class="identity-badge">
          <i class="el-icon-s-custom expert-icon"></i>
          <div>
            <h3 class="room-title">专家独立评标室（私密打分）</h3>
            <p class="room-subtitle">
              《中华人民共和国招标投标法》第40条：专家依法独立评标打分。提交前打分草稿仅本人可见，开标汇总前严禁横向查看他人评分。
            </p>
          </div>
        </div>
        <div class="header-status">
          <el-button
            v-if="!tenderIdProp"
            size="small"
            plain
            icon="el-icon-back"
            class="back-wb-btn"
            @click="$router.push(tenderId ? '/projects/' + tenderId : '/projects')"
          >返回清标工作台</el-button>
          <el-tag v-if="allSubmitted" type="success" size="medium" effect="plain">
            <i class="el-icon-check"></i> 全部打分已签署提交锁定
          </el-tag>
          <el-tag v-else type="warning" size="medium" effect="plain">
            <i class="el-icon-edit-outline"></i> 评审打分进行中（草稿）
          </el-tag>
        </div>
      </div>
      <div class="header-meta-bar num-tabular">
        <span><strong>招标标段 ID：</strong>{{ tenderId }}</span>
        <span v-if="projectNumber"><strong>项目编号：</strong>{{ projectNumber }}</span>
        <span v-if="equipmentName"><strong>标段名称：</strong>{{ equipmentName }}</span>
        <span><strong>评审专家：</strong>{{ expertName || '评审委员会专家' }}</span>
      </div>
    </div>

    <!-- 初审废标自动剔除提示条 -->
    <div v-if="disqualifiedCount > 0" class="disq-elimination-strip">
      <div class="elim-left">
        <span class="elim-badge">初审废标剔除</span>
        <span class="elim-text num-tabular">
          初步评审已依法废标 <strong>{{ disqualifiedCount }}</strong> 家，已自动从专家独立打分名单中剔除，以下仅展示有效投标单位：
        </span>
      </div>
    </div>

    <!-- 专家打分卡片列表 -->
    <div v-loading="loading" class="bid-scoring-list">
      <div v-if="bidItems.length === 0 && !loading" class="empty-box">
        <i class="el-icon-info empty-icon"></i>
        <p>当前标段暂无可评审的有效投标单位记录</p>
      </div>

      <el-card
        v-for="(item, index) in bidItems"
        :key="item.bid_id"
        class="bid-score-card shadow-sm"
        :class="{ 'card-submitted': item.status === 'SUBMITTED' }"
      >
        <div slot="header" class="card-header-flex">
          <div class="bidder-info">
            <span class="bid-index num-tabular">#{{ index + 1 }}</span>
            <strong class="bidder-name">{{ item.bidder_name }}</strong>
            <span class="bid-price num-tabular">投标报价：¥ {{ formatNumber(item.bid_price) }} 元</span>
          </div>
          <div class="bid-status-tag">
            <el-tag v-if="item.status === 'SUBMITTED'" type="success" size="small">
              <i class="el-icon-lock"></i> 已正式签署提交
            </el-tag>
            <el-tag v-else-if="item.status === 'DRAFT'" type="warning" size="small">
              <i class="el-icon-document"></i> 个人草稿
            </el-tag>
            <el-tag v-else type="info" size="small">
              <i class="el-icon-time"></i> 待打分
            </el-tag>
          </div>
        </div>

        <div class="card-body-content">
          <!-- 分数输入区 -->
          <el-form label-position="top" size="medium">
            <el-row :gutter="24">
              <el-col :xs="24" :sm="8">
                <el-form-item label="技术标得分 (满分50分 / 60分)">
                  <el-input-number
                    v-model="item.technical_score"
                    :min="0"
                    :max="100"
                    :step="0.5"
                    :precision="2"
                    :disabled="isItemLocked(item)"
                    @change="updateTotalScore(item)"
                    style="width: 100%;"
                  />
                </el-form-item>
              </el-col>
              <el-col :xs="24" :sm="8">
                <el-form-item label="商务标得分 (满分40分 / 50分)">
                  <el-input-number
                    v-model="item.business_score"
                    :min="0"
                    :max="100"
                    :step="0.5"
                    :precision="2"
                    :disabled="isItemLocked(item)"
                    @change="updateTotalScore(item)"
                    style="width: 100%;"
                  />
                </el-form-item>
              </el-col>
              <el-col :xs="24" :sm="8">
                <div class="total-score-badge-box">
                  <span class="total-label">综合得分合计</span>
                  <div class="total-value-display">
                    <strong class="total-num num-tabular">{{ formatScore(item.total_score) }}</strong>
                    <span class="total-unit">分</span>
                  </div>
                </div>
              </el-col>
            </el-row>
          </el-form>

          <!-- AI建议分调整与扣分理由明细 -->
          <div class="modifications-section">
            <div class="mod-header-flex">
              <span class="mod-title">
                <i class="el-icon-document-copy"></i> 分项评审说明与扣分调整依据（对比 AI 基准分）
              </span>
              <el-button
                v-if="!isItemLocked(item)"
                type="text"
                icon="el-icon-plus"
                size="small"
                @click="addModification(item)"
              >
                添加分项扣分/调整说明
              </el-button>
            </div>

            <div v-if="item.score_modifications && item.score_modifications.length > 0" class="mod-table-box">
              <el-table :data="item.score_modifications" border size="mini" style="width: 100%;">
                <el-table-column label="评审指标项" width="180">
                  <template slot-scope="scope">
                    <el-input
                      v-if="!isItemLocked(item)"
                      v-model="scope.row.criterion"
                      size="mini"
                      placeholder="如：技术响应偏离/主要设备工期"
                    />
                    <span v-else>{{ scope.row.criterion }}</span>
                  </template>
                </el-table-column>
                <el-table-column label="AI建议基准分" width="130" align="center">
                  <template slot-scope="scope">
                    <el-input-number
                      v-if="!isItemLocked(item)"
                      v-model="scope.row.ai_score"
                      :min="0"
                      :max="100"
                      :step="0.5"
                      size="mini"
                      style="width: 100px;"
                    />
                    <span v-else class="num-tabular">{{ scope.row.ai_score }} 分</span>
                  </template>
                </el-table-column>
                <el-table-column label="专家实评得分" width="130" align="center">
                  <template slot-scope="scope">
                    <el-input-number
                      v-if="!isItemLocked(item)"
                      v-model="scope.row.expert_score"
                      :min="0"
                      :max="100"
                      :step="0.5"
                      size="mini"
                      style="width: 100px;"
                    />
                    <span v-else class="num-tabular">{{ scope.row.expert_score }} 分</span>
                  </template>
                </el-table-column>
                <el-table-column label="扣分/调整依据与详细理由" min-width="220">
                  <template slot-scope="scope">
                    <el-input
                      v-if="!isItemLocked(item)"
                      v-model="scope.row.reason"
                      type="textarea"
                      :rows="1"
                      size="mini"
                      placeholder="请如实陈述扣分或加分依据条款及专业判断理由"
                    />
                    <span v-else>{{ scope.row.reason }}</span>
                  </template>
                </el-table-column>
                <el-table-column v-if="!isItemLocked(item)" label="操作" width="70" align="center">
                  <template slot-scope="scope">
                    <el-button
                      type="text"
                      icon="el-icon-delete"
                      class="text-danger"
                      size="mini"
                      @click="removeModification(item, scope.$index)"
                    >删除</el-button>
                  </template>
                </el-table-column>
              </el-table>
            </div>
            <p v-else class="mod-empty-hint">
              暂无手动调整分项说明（技术与商务分将按专家填报实评分直接生效）。
            </p>
          </div>
        </div>
      </el-card>

      <!-- 底部签署与提交控制栏 -->
      <el-card v-if="bidItems.length > 0" class="submit-action-card shadow-sm">
        <el-form class="signature-form" label-position="top" size="small" @submit.native.prevent>
          <el-row :gutter="20" type="flex" align="middle">
            <el-col :xs="24" :sm="10">
              <el-form-item label="专家电子签署确认：" style="margin-bottom: 0;">
                <el-input
                  v-model="signatureName"
                  :disabled="allSubmitted"
                  placeholder="请输入专家姓名或数字工号作为电子签名"
                  prefix-icon="el-icon-edit"
                />
              </el-form-item>
            </el-col>
            <el-col :xs="24" :sm="14">
              <div class="signature-notice">
                <el-checkbox v-model="confirmedLegal" :disabled="allSubmitted">
                  本人声明：已按照招标法规客观独立审慎评分，对以上全部投标单位打分及理由承担法定评审责任。
                </el-checkbox>
              </div>
            </el-col>
          </el-row>
        </el-form>

        <div class="actions-flex-bar">
          <div class="left-tip">
            <span v-if="allSubmitted" class="text-success">
              <i class="el-icon-circle-check"></i> 本专家所有评分已签署提交闭环，依法锁定。
            </span>
            <span v-else class="text-muted">
              保存草稿仅供个人修改；确认签署提交后将纳入评标委员会多专家极值剔除汇总。
            </span>
          </div>
          <div class="right-buttons">
            <el-button
              v-if="!allSubmitted"
              type="primary"
              plain
              icon="el-icon-document"
              :loading="saving"
              @click="handleSaveDraft"
            >
              保存打分草稿
            </el-button>
            <el-button
              v-if="!allSubmitted"
              type="success"
              icon="el-icon-check"
              :loading="submitting"
              @click="handleSubmitFormal"
            >
              确认并正式签署提交
            </el-button>
            <el-button
              v-else
              type="info"
              plain
              icon="el-icon-refresh"
              @click="fetchMyScores"
            >
              刷新打分状态
            </el-button>
          </div>
        </div>
      </el-card>
    </div>
  </div>
</template>

<script>
import { expertEvaluationApi } from '@/services/api'

export default {
  name: 'ExpertEvaluationRoom',
  props: {
    tenderIdProp: {
      type: [Number, String],
      default: null
    }
  },
  data() {
    return {
      tenderId: null,
      projectNumber: '',
      equipmentName: '',
      expertName: '',
      disqualifiedCount: 0,
      allSubmitted: false,
      signatureName: '',
      confirmedLegal: false,
      bidItems: [],
      loading: false,
      saving: false,
      submitting: false
    }
  },
  watch: {
    tenderIdProp() {
      this.bidItems = []
      this.allSubmitted = false
      this.confirmedLegal = false
      this.projectNumber = ''
      this.equipmentName = ''
      this.disqualifiedCount = 0
      this.resolveTenderId()
      if (this.tenderId) {
        this.fetchMyScores()
      }
    }
  },
  created() {
    this.resolveTenderId()
    if (this.tenderId) {
      this.fetchMyScores()
    }
  },
  methods: {
    resolveTenderId() {
      if (this.tenderIdProp) {
        this.tenderId = this.tenderIdProp
      } else if (this.$route && this.$route.params && this.$route.params.tenderId) {
        this.tenderId = this.$route.params.tenderId
      } else {
        this.tenderId = null
      }
    },
    async fetchMyScores() {
      if (!this.tenderId) return
      this.loading = true
      try {
        const res = await expertEvaluationApi.getMyScores(this.tenderId)
        const data = (res && res.code === 200 && res.data) ? res.data : res
        if (data && typeof data === 'object' && Array.isArray(data.items)) {
          this.projectNumber = data.project_number || ''
          this.equipmentName = data.equipment_name || ''
          this.expertName = data.expert_name || ''
          this.disqualifiedCount = Number(data.disqualified_count || 0) || 0
          this.allSubmitted = !!data.all_submitted

          const items = data.items || []
          this.bidItems = items.map(item => {
            let mods = []
            if (Array.isArray(item.score_modifications)) {
              mods = item.score_modifications
            }
            return {
              bid_id: item.bid_id,
              bidder_name: item.bidder_name || '投标单位',
              bid_price: item.bid_price || 0,
              technical_score: item.technical_score !== null && item.technical_score !== undefined
                ? Number(item.technical_score)
                : 45.0,
              business_score: item.business_score !== null && item.business_score !== undefined
                ? Number(item.business_score)
                : 35.0,
              total_score: item.total_score !== null && item.total_score !== undefined
                ? Number(item.total_score)
                : 80.0,
              score_modifications: mods,
              status: item.status || 'NOT_STARTED',
              signature: item.signature || '',
              updated_at: item.updated_at
            }
          })

          if (!this.signatureName && this.expertName) {
            this.signatureName = this.expertName
          }
          if (this.allSubmitted) {
            this.confirmedLegal = true
          }
        }
      } catch (err) {
        const msg = (err && err.response && err.response.data && err.response.data.message) || err.message || '获取打分数据失败'
        this.$message.error(msg)
      } finally {
        this.loading = false
      }
    },
    isItemLocked(item) {
      return item.status === 'SUBMITTED' || this.allSubmitted
    },
    updateTotalScore(item) {
      const tech = Number(item.technical_score) || 0
      const biz = Number(item.business_score) || 0
      item.total_score = Number((tech + biz).toFixed(2))
    },
    addModification(item) {
      if (!item.score_modifications) {
        this.$set(item, 'score_modifications', [])
      }
      item.score_modifications.push({
        criterion: '',
        ai_score: 45.0,
        expert_score: item.technical_score || 45.0,
        reason: ''
      })
    },
    removeModification(item, index) {
      if (item.score_modifications && item.score_modifications.length > index) {
        item.score_modifications.splice(index, 1)
      }
    },
    buildPayload(status) {
      const scores = this.bidItems.map(item => ({
        bid_id: item.bid_id,
        technical_score: item.technical_score,
        business_score: item.business_score,
        total_score: item.total_score,
        score_modifications: item.score_modifications,
        status: status,
        signature: this.signatureName || this.expertName
      }))

      return {
        expert_name: this.expertName || this.signatureName,
        status: status,
        signature: this.signatureName,
        scores: scores
      }
    },
    async handleSaveDraft() {
      this.saving = true
      try {
        const payload = this.buildPayload('DRAFT')
        const res = await expertEvaluationApi.submitScores(this.tenderId, payload)
        if (!res || res.code === undefined || res.code === 200) {
          this.$message.success('打分草稿已成功保存')
          await this.fetchMyScores()
        }
      } catch (err) {
        const msg = (err && err.response && err.response.data && err.response.data.message) || err.message || '保存草稿失败'
        this.$message.error(msg)
      } finally {
        this.saving = false
      }
    },
    async handleSubmitFormal() {
      if (!this.signatureName || !this.signatureName.trim()) {
        this.$message.warning('请先在下方输入专家姓名或签名标识')
        return
      }
      if (!this.confirmedLegal) {
        this.$message.warning('请勾选确认法定评审承诺')
        return
      }

      try {
        await this.$confirm(
          '正式签署提交后，打分与扣分理由将依法永久锁定且无法自行篡改。是否确认正式签署提交？',
          '正式提交确认',
          {
            confirmButtonText: '确认提交并锁定',
            cancelButtonText: '返回修改',
            type: 'warning'
          }
        )
      } catch (e) {
        return
      }

      this.submitting = true
      try {
        const payload = this.buildPayload('SUBMITTED')
        const res = await expertEvaluationApi.submitScores(this.tenderId, payload)
        if (!res || res.code === undefined || res.code === 200) {
          this.$message.success('评分已正式签署提交！依法锁定保密')
          await this.fetchMyScores()
        }
      } catch (err) {
        const msg = (err && err.response && err.response.data && err.response.data.message) || err.message || '正式提交打分失败'
        this.$message.error(msg)
      } finally {
        this.submitting = false
      }
    },
    formatScore(val) {
      if (val === null || val === undefined || isNaN(val)) return '0.00'
      return Number(val).toFixed(2)
    },
    formatNumber(val) {
      if (!val && val !== 0) return '0.00'
      return Number(val).toLocaleString('zh-CN', {
        minimumFractionDigits: 2,
        maximumFractionDigits: 2
      })
    }
  }
}
</script>

<style scoped>
.expert-evaluation-room {
  padding: 20px 24px;
  max-width: 1280px;
  margin: 0 auto;
  background: #F5F7FA;
  min-height: calc(100vh - 48px);
}
.expert-evaluation-room.is-inline {
  padding: 4px 0;
  max-width: none;
  background: transparent;
  min-height: auto;
}
.num-tabular {
  font-variant-numeric: tabular-nums;
}
.room-header-card {
  background: #FFFFFF;
  color: #1D2129;
  border: 1px solid #E5E6EB;
  border-left: 4px solid #165DFF;
  border-radius: 4px;
  padding: 18px 22px;
  margin-bottom: 16px;
}
.header-main {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  border-bottom: 1px solid #E5E6EB;
  padding-bottom: 14px;
  margin-bottom: 12px;
}
.header-status {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.back-wb-btn {
  background: #FFFFFF;
  border-color: #E5E6EB;
  color: #1D2129;
}
.back-wb-btn:hover {
  background: #E8F3FF;
  border-color: #165DFF;
  color: #165DFF;
}
.identity-badge {
  display: flex;
  align-items: center;
  gap: 14px;
}
.expert-icon {
  font-size: 30px;
  color: #165DFF;
  background: #E8F3FF;
  border: 1px solid #B2D4FF;
  padding: 8px;
  border-radius: 4px;
}
.room-title {
  margin: 0 0 6px 0;
  font-size: 18px;
  font-weight: 700;
  color: #1D2129;
  letter-spacing: 0.2px;
}
.room-subtitle {
  margin: 0;
  font-size: 13px;
  color: #4E5969;
  line-height: 1.5;
}
.header-meta-bar {
  display: flex;
  flex-wrap: wrap;
  gap: 24px;
  font-size: 13px;
  color: #4E5969;
}
.header-meta-bar strong {
  color: #1D2129;
}
.disq-elimination-strip {
  display: flex;
  align-items: center;
  justify-content: space-between;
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
.bid-score-card {
  margin-bottom: 16px;
  border-radius: 4px;
  border: 1px solid #E5E6EB;
}
.card-submitted {
  border-left: 4px solid #00B42A !important;
  background-color: #FAFCFB;
}
.card-header-flex {
  display: flex;
  justify-content: space-between;
  align-items: center;
}
.bidder-info {
  display: flex;
  align-items: center;
  gap: 12px;
}
.bid-index {
  display: inline-block;
  background: #F7F8FA;
  border: 1px solid #E5E6EB;
  color: #4E5969;
  font-weight: bold;
  padding: 2px 8px;
  border-radius: 4px;
  font-size: 12px;
}
.bidder-name {
  font-size: 16px;
  color: #1D2129;
}
.bid-price {
  font-size: 13px;
  color: #4E5969;
}
.total-score-badge-box {
  background: #E8F3FF;
  border: 1px dashed #B2D4FF;
  border-radius: 6px;
  padding: 10px 16px;
  text-align: center;
}
.total-label {
  display: block;
  font-size: 12px;
  color: #4E5969;
  margin-bottom: 4px;
}
.total-value-display {
  display: flex;
  justify-content: center;
  align-items: baseline;
  gap: 4px;
}
.total-num {
  font-size: 26px;
  color: #165DFF;
}
.total-unit {
  font-size: 13px;
  color: #4E5969;
}
.modifications-section {
  margin-top: 16px;
  background: #F7F8FA;
  border: 1px solid #E5E6EB;
  border-radius: 6px;
  padding: 14px 18px;
}
.mod-header-flex {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 10px;
}
.mod-title {
  font-size: 14px;
  font-weight: 600;
  color: #1D2129;
}
.mod-empty-hint {
  margin: 6px 0 0 0;
  font-size: 13px;
  color: #86909C;
  font-style: italic;
}
.submit-action-card {
  margin-top: 24px;
  border-radius: 6px;
  background: #FFFFFF;
  border: 1px solid #E5E6EB;
}
.signature-form {
  padding-bottom: 16px;
  border-bottom: 1px solid #E5E6EB;
}
.signature-notice {
  font-size: 13px;
  color: #4E5969;
}
.actions-flex-bar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding-top: 16px;
}
.empty-box {
  text-align: center;
  padding: 50px 0;
  color: #86909C;
}
.empty-icon {
  font-size: 40px;
  margin-bottom: 12px;
}
.text-danger {
  color: #F53F3F;
}
.text-success {
  color: #00B42A;
  font-weight: bold;
}
.text-muted {
  color: #86909C;
  font-size: 13px;
}
</style>
