<template>
  <div class="gov-login-page">
    <div class="gov-login-box">
      <!-- 顶部纯平政企科技蓝标头栏 -->
      <div class="gov-login-header">
        <div class="gov-badge">封闭清标平台 · 仅限开标后评审端</div>
        <h1 class="gov-title">政企招投标 · 智能清标与辅助评标系统</h1>
        <p class="gov-boundary">
          依据《电子招标投标办法》边界设计：专注开标解密后的智能清标、废标排雷与辅助评标（封闭运行，不开放投标人端）
        </p>
      </div>

      <!-- 表单区 -->
      <div class="gov-login-body">
        <div class="gov-section-title">工作台登录（支持招标代理/审查员、评标专家与系统管理员）</div>

        <el-form
          ref="loginForm"
          :model="loginForm"
          :rules="rules"
          label-position="top"
          @submit.native.prevent
        >
          <el-form-item label="登录账号" prop="username">
            <el-input
              v-model.trim="loginForm.username"
              placeholder="请输入招标代理/审查员、评标专家或系统管理员账号"
              prefix-icon="el-icon-user"
              size="medium"
              autocomplete="username"
            />
          </el-form-item>

          <el-form-item label="登录密码" prop="password">
            <el-input
              v-model="loginForm.password"
              type="password"
              show-password
              placeholder="请输入密码"
              prefix-icon="el-icon-lock"
              size="medium"
              autocomplete="current-password"
              @keyup.enter.native="submitForm('loginForm')"
            />
          </el-form-item>

          <el-form-item class="gov-submit-row">
            <el-button
              type="primary"
              size="medium"
              class="gov-submit-btn"
              :loading="loading"
              @click="submitForm('loginForm')"
            >登录进入标段台账</el-button>
          </el-form-item>
        </el-form>

        <div class="gov-demo-panel">
          <div class="gov-demo-title">快捷体验账号（点击一键填入）：</div>
          <div class="gov-demo-actions">
            <el-button
              size="mini"
              plain
              icon="el-icon-s-check"
              @click="fillDemo('tender01')"
            >tender01（招标代理/审查员）</el-button>
            <el-button
              size="mini"
              plain
              icon="el-icon-s-custom"
              @click="fillDemo('expert01')"
            >expert01（评标专家）</el-button>
            <el-button
              size="mini"
              plain
              icon="el-icon-setting"
              @click="fillDemo('admin')"
            >admin（系统管理员）</el-button>
          </div>
        </div>

        <div class="gov-login-footer">
          <i class="el-icon-lock"></i>
          <span>本系统不承担投标报名、标书递交及 CA 电子签章，投标人无权登录。</span>
        </div>
      </div>
    </div>
  </div>
</template>

<script>
const DEMO_CREDENTIALS = {
  tender01: '123456',
  expert01: '123456',
  admin: 'admin123'
}

export default {
  name: 'Login',
  data() {
    return {
      loading: false,
      loginForm: {
        username: '',
        password: ''
      },
      rules: {
        username: [
          { required: true, message: '请输入用户名', trigger: 'blur' },
          { min: 3, max: 20, message: '长度在 3 到 20 个字符', trigger: 'blur' }
        ],
        password: [
          { required: true, message: '请输入密码', trigger: 'blur' },
          { min: 6, max: 20, message: '长度在 6 到 20 个字符', trigger: 'blur' }
        ]
      }
    }
  },
  methods: {
    fillDemo(account) {
      this.loginForm.username = account
      this.loginForm.password = DEMO_CREDENTIALS[account] || ''
      if (this.$refs.loginForm) {
        this.$refs.loginForm.clearValidate()
      }
      this.$message.info(`已填入账号 ${account}，点击「登录进入标段台账」即可登录`)
    },
    submitForm(formName) {
      this.$refs[formName].validate(async valid => {
        if (!valid) return false
        this.loading = true
        try {
          await this.$store.dispatch('login', this.loginForm)
          const role = this.$store.getters.userRole
          if (role === 'tender' || role === 'admin' || role === 'expert') {
            this.$message.success('登录成功')
            this.$router.push('/projects')
          } else {
            await this.$store.dispatch('logout')
            this.$message.warning('本系统为开标后清标与辅助评标封闭平台，投标人无权登录')
          }
        } catch (error) {
          const msg = (error.response && error.response.data && error.response.data.message) || error.message || '账号或密码错误'
          this.$message.error('登录失败: ' + msg)
        } finally {
          this.loading = false
        }
        return true
      })
    }
  }
}
</script>

<style scoped>
.gov-login-page {
  min-height: 100vh;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 24px;
  background-color: #F5F7FA;
}

.gov-login-box {
  width: 100%;
  max-width: 520px;
  background-color: #FFFFFF;
  border: 1px solid #E5E6EB;
  border-radius: 4px;
  overflow: hidden;
}

.gov-login-header {
  background-color: #165DFF;
  color: #FFFFFF;
  padding: 24px 28px 20px;
  border-bottom: 1px solid #0E42D2;
}

.gov-badge {
  display: inline-block;
  font-size: 11px;
  font-weight: 600;
  letter-spacing: 0.04em;
  padding: 2px 8px;
  border: 1px solid rgba(255, 255, 255, 0.45);
  border-radius: 4px;
  background-color: #0E42D2;
  color: #E8F3FF;
  margin-bottom: 10px;
}

.gov-title {
  margin: 0 0 8px;
  font-size: 20px;
  font-weight: 700;
  line-height: 1.4;
  color: #FFFFFF;
}

.gov-boundary {
  margin: 0;
  font-size: 12.5px;
  line-height: 1.65;
  color: #E8F3FF;
}

.gov-login-body {
  padding: 24px 28px 22px;
}

.gov-section-title {
  font-size: 15px;
  font-weight: 700;
  color: #1D2129;
  padding-bottom: 10px;
  margin-bottom: 16px;
  border-bottom: 1px solid #E5E6EB;
}

.gov-submit-row {
  margin-top: 8px;
  margin-bottom: 16px;
}

.gov-submit-btn {
  width: 100%;
  height: 40px;
  font-size: 14px;
  font-weight: 600;
}

.gov-demo-panel {
  background-color: #F7F8FA;
  border: 1px solid #E5E6EB;
  border-radius: 4px;
  padding: 12px 14px;
  margin-bottom: 14px;
}

.gov-demo-title {
  font-size: 12px;
  color: #4E5969;
  margin-bottom: 8px;
}

.gov-demo-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.gov-login-footer {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: #4E5969;
  padding-top: 10px;
  border-top: 1px solid #E5E6EB;
}
</style>
