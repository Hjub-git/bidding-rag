<template>
  <div class="app-shell">
    <!-- ── 48px 纯白全局顶栏 ── -->
    <header class="app-topbar">
      <div class="topbar-inner">
        <div class="topbar-left">
          <button type="button" class="brand-trigger" @click="navigateTo('/projects')">
            <span class="brand-badge">清标</span>
            <span class="brand-title">政企智能清标平台</span>
          </button>
        </div>

        <nav class="topbar-nav" aria-label="主导航">
          <button
            type="button"
            class="nav-item"
            :class="{ 'is-active': isProjectsActive }"
            @click="navigateTo('/projects')"
          >
            标段台账
          </button>

          <button
            v-if="canUseDocGen"
            type="button"
            class="nav-item"
            :class="{ 'is-active': docGenVisible || pickerVisible }"
            @click="handleClickDocGenNav"
          >
            标前合规自查
          </button>

          <button
            v-if="isAdmin"
            type="button"
            class="nav-item"
            :class="{ 'is-active': isGovernanceActive }"
            @click="navigateTo('/governance')"
          >
            系统治理监控
          </button>
        </nav>

        <div class="topbar-right">
          <el-dropdown trigger="click" @command="handleUserCommand">
            <span class="user-trigger">
              <span class="user-avatar">{{ userInitial }}</span>
              <span class="user-name">{{ displayName }}</span>
              <span class="user-role-tag">{{ roleShortLabel }}</span>
              <i class="el-icon-arrow-down user-arrow"></i>
            </span>
            <el-dropdown-menu slot="dropdown">
              <el-dropdown-item disabled class="role-desc-item">
                <div class="role-desc-title">当前权限角色</div>
                <div class="role-desc-text">{{ roleDescription }}</div>
              </el-dropdown-item>
              <el-dropdown-item divided command="projects" icon="el-icon-tickets">
                标段台账
              </el-dropdown-item>
              <el-dropdown-item
                v-if="isAdmin"
                command="governance"
                icon="el-icon-monitor"
              >
                系统治理监控
              </el-dropdown-item>
              <el-dropdown-item divided command="logout" icon="el-icon-switch-button">
                退出登录
              </el-dropdown-item>
            </el-dropdown-menu>
          </el-dropdown>
        </div>
      </div>
    </header>

    <!-- ── 主内容画布 ── -->
    <main class="app-main">
      <router-view />
    </main>

    <!-- ── 选择标段开展标前合规自查弹窗 ── -->
    <el-dialog
      title="选择标段开展标前合规自查"
      :visible.sync="pickerVisible"
      width="640px"
      append-to-body
    >
      <div class="picker-toolbar">
        <el-input
          v-model.trim="pickerKeyword"
          size="small"
          clearable
          prefix-icon="el-icon-search"
          placeholder="搜索标段编号、项目名称或招标单位"
        />
      </div>
      <el-table
        v-loading="pickerLoading"
        :data="filteredPickerTenders"
        size="small"
        border
        max-height="360"
        empty-text="暂无可选招标标段"
      >
        <el-table-column prop="project_number" label="标段编号" width="140" show-overflow-tooltip>
          <template slot-scope="scope">
            <span class="num-cell">{{ scope.row.project_number || ('#' + scope.row.id) }}</span>
          </template>
        </el-table-column>
        <el-table-column prop="equipment_name" label="标段名称" min-width="200" show-overflow-tooltip />
        <el-table-column label="状态" width="90" align="center">
          <template slot-scope="scope">
            <el-tag size="mini" :type="statusTagType(scope.row.status)">
              {{ statusLabel(scope.row.status) }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="110" align="center">
          <template slot-scope="scope">
            <el-button
              type="text"
              size="mini"
              @click="selectTenderForDocGen(scope.row)"
            >开展自查</el-button>
          </template>
        </el-table-column>
      </el-table>
      <span slot="footer">
        <el-button size="small" @click="pickerVisible = false">取消</el-button>
      </span>
    </el-dialog>

    <!-- ── 标前招标文件合规自查与智能生成抽屉 ── -->
    <tender-doc-gen-modal
      v-if="canUseDocGen"
      :visible.sync="docGenVisible"
      :tender="docGenTender"
    />
  </div>
</template>

<script>
import { mapGetters } from 'vuex'
import { tenderApi } from '../services/api'
import TenderDocGenModal from '../components/TenderDocGenModal.vue'

const ROLE_META = {
  tender: {
    short: '招标审查员',
    desc: '招标代理 / 审查员（建档、清标审查、标前合规自查）'
  },
  admin: {
    short: '系统管理员',
    desc: '系统管理员（全局标段监管、系统治理监控）'
  },
  expert: {
    short: '评标专家',
    desc: '评标专家（独立评标室打分与原件溯源）'
  }
}

const STATUS_MAP = {
  open: { label: '评审中', type: 'success' },
  closed: { label: '已截止', type: 'warning' },
  cancelled: { label: '已流标', type: 'danger' }
}

export default {
  name: 'AppShell',
  components: {
    TenderDocGenModal
  },
  data() {
    return {
      pickerVisible: false,
      pickerLoading: false,
      pickerKeyword: '',
      pickerTenders: [],
      docGenVisible: false,
      docGenTender: null
    }
  },
  computed: {
    ...mapGetters(['currentUser', 'userRole', 'activeTender']),
    isAdmin() {
      return this.userRole === 'admin'
    },
    canUseDocGen() {
      return this.userRole === 'tender' || this.userRole === 'admin'
    },
    isProjectsActive() {
      return this.$route.path === '/projects' || this.$route.path.indexOf('/projects/') === 0
    },
    isGovernanceActive() {
      return this.$route.path.indexOf('/governance') === 0
    },
    displayName() {
      return (this.currentUser && this.currentUser.username) || '审查员'
    },
    userInitial() {
      const name = this.displayName.trim()
      return name ? name.charAt(0).toUpperCase() : 'U'
    },
    roleShortLabel() {
      const meta = ROLE_META[this.userRole]
      return (meta && meta.short) || '平台用户'
    },
    roleDescription() {
      const meta = ROLE_META[this.userRole]
      return (meta && meta.desc) || '受限评审账号'
    },
    filteredPickerTenders() {
      const kw = (this.pickerKeyword || '').trim().toLowerCase()
      if (!kw) return this.pickerTenders
      return this.pickerTenders.filter(item => {
        const text = [
          item.project_number,
          item.equipment_name,
          item.tender_unit_name
        ].filter(Boolean).join(' ').toLowerCase()
        return text.indexOf(kw) !== -1
      })
    }
  },
  watch: {
    '$route.path'(val) {
      if (!/^\/projects\/\d+/.test(val)) {
        this.$store.commit('SET_ACTIVE_TENDER', null)
      }
    }
  },
  mounted() {
    this.$root.$on('open-docgen', this.onRootOpenDocGen)
  },
  beforeDestroy() {
    this.$root.$off('open-docgen', this.onRootOpenDocGen)
  },
  methods: {
    navigateTo(path) {
      if (this.$route.path === path) return
      this.$router.push(path).catch(() => {})
    },
    statusLabel(status) {
      return (STATUS_MAP[status] && STATUS_MAP[status].label) || status || '—'
    },
    statusTagType(status) {
      return (STATUS_MAP[status] && STATUS_MAP[status].type) || 'info'
    },
    onRootOpenDocGen(tender) {
      if (!this.canUseDocGen) return
      if (tender && tender.id) {
        this.docGenTender = tender
        this.docGenVisible = true
        return
      }
      this.handleClickDocGenNav()
    },
    async handleClickDocGenNav() {
      if (!this.canUseDocGen) return
      if (this.activeTender && this.activeTender.id) {
        this.docGenTender = this.activeTender
        this.docGenVisible = true
        return
      }
      this.pickerKeyword = ''
      this.pickerVisible = true
      await this.loadPickerTenders()
    },
    async loadPickerTenders() {
      this.pickerLoading = true
      try {
        const res = await tenderApi.getTenders({ page: 1, pageSize: 50 })
        if (Array.isArray(res)) {
          this.pickerTenders = res
        } else if (res && Array.isArray(res.items)) {
          this.pickerTenders = res.items
        } else {
          this.pickerTenders = []
        }
      } catch (err) {
        try {
          const fallback = await tenderApi.getMyTenders()
          this.pickerTenders = Array.isArray(fallback) ? fallback : []
        } catch (innerErr) {
          this.pickerTenders = []
          const msg = (err && err.response && err.response.data && err.response.data.message) || err.message || '加载标段列表失败'
          this.$message.error(msg)
        }
      } finally {
        this.pickerLoading = false
      }
    },
    selectTenderForDocGen(tender) {
      if (!tender || !tender.id) return
      this.pickerVisible = false
      this.docGenTender = tender
      this.docGenVisible = true
    },
    async handleUserCommand(command) {
      if (command === 'projects') {
        this.navigateTo('/projects')
        return
      }
      if (command === 'governance') {
        this.navigateTo('/governance')
        return
      }
      if (command === 'logout') {
        await this.$store.dispatch('logout')
        this.$message.success('已安全退出登录')
        this.$router.push('/login').catch(() => {})
      }
    }
  }
}
</script>

<style scoped>
.app-shell {
  min-height: 100vh;
  background-color: var(--bg-canvas);
  display: flex;
  flex-direction: column;
}

.app-topbar {
  position: sticky;
  top: 0;
  z-index: 1000;
  height: 48px;
  background-color: #FFFFFF;
  border-bottom: 1px solid #E5E6EB;
}

.topbar-inner {
  height: 100%;
  max-width: 1440px;
  margin: 0 auto;
  padding: 0 24px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 24px;
}

.topbar-left {
  display: flex;
  align-items: center;
  flex-shrink: 0;
}

.brand-trigger {
  display: inline-flex;
  align-items: center;
  gap: 10px;
  padding: 0;
  border: none;
  background: transparent;
  cursor: pointer;
  color: var(--text-primary);
}

.brand-badge {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  height: 26px;
  padding: 0 8px;
  background-color: #165DFF;
  color: #FFFFFF;
  font-size: 12px;
  font-weight: 700;
  border-radius: 4px;
  letter-spacing: 0.04em;
}

.brand-title {
  font-size: 15px;
  font-weight: 600;
  color: #1D2129;
  letter-spacing: 0.01em;
}

.topbar-nav {
  display: flex;
  align-items: stretch;
  height: 48px;
  gap: 8px;
  flex: 1;
}

.nav-item {
  position: relative;
  display: inline-flex;
  align-items: center;
  height: 48px;
  padding: 0 14px;
  border: none;
  background: transparent;
  cursor: pointer;
  font-size: 14px;
  font-weight: 500;
  color: #4E5969;
  transition: color 0.15s ease;
}

.nav-item:hover {
  color: #165DFF;
}

.nav-item.is-active {
  color: #165DFF;
  font-weight: 600;
}

.nav-item.is-active::after {
  content: '';
  position: absolute;
  left: 14px;
  right: 14px;
  bottom: 0;
  height: 2px;
  background-color: #165DFF;
}

.topbar-right {
  display: flex;
  align-items: center;
  flex-shrink: 0;
}

.user-trigger {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  padding: 4px 8px;
  border-radius: 4px;
  cursor: pointer;
  transition: background-color 0.15s ease;
}

.user-trigger:hover {
  background-color: #F7F8FA;
}

.user-avatar {
  width: 26px;
  height: 26px;
  border-radius: 4px;
  background-color: #E8F3FF;
  color: #165DFF;
  font-size: 12px;
  font-weight: 700;
  display: inline-flex;
  align-items: center;
  justify-content: center;
}

.user-name {
  font-size: 13px;
  font-weight: 600;
  color: #1D2129;
}

.user-role-tag {
  font-size: 12px;
  color: #4E5969;
  background-color: #F7F8FA;
  border: 1px solid #E5E6EB;
  border-radius: 4px;
  padding: 1px 6px;
  line-height: 18px;
}

.user-arrow {
  font-size: 12px;
  color: #86909C;
}

.role-desc-item {
  cursor: default !important;
  opacity: 1 !important;
  max-width: 240px;
  white-space: normal !important;
  line-height: 1.45 !important;
}

.role-desc-title {
  font-size: 11px;
  color: #86909C;
}

.role-desc-text {
  font-size: 12px;
  color: #1D2129;
  font-weight: 500;
  margin-top: 2px;
}

.app-main {
  flex: 1;
  min-height: calc(100vh - 48px);
  background-color: var(--bg-canvas);
}

.picker-toolbar {
  margin-bottom: 12px;
}

@media (max-width: 768px) {
  .topbar-inner {
    padding: 0 12px;
    gap: 10px;
  }

  .brand-title,
  .user-role-tag {
    display: none;
  }

  .nav-item {
    padding: 0 8px;
    font-size: 13px;
  }
}
</style>
