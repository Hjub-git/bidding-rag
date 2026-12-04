import Vue from 'vue'
import App from './App.vue'
import router from './router'
import store from './store'
import ElementUI from 'element-ui'
import 'element-ui/lib/theme-chalk/index.css'
import locale from 'element-ui/lib/locale/lang/zh-CN'
import './styles/enterprise-theme.css'

Vue.config.productionTip = false

// 使用Element UI
Vue.use(ElementUI, { locale })

// 全局错误处理：避免未捕获渲染异常静默中断交互
Vue.config.errorHandler = (err, vm) => {
  if (vm && vm.$message && err && err.message) {
    vm.$message.error(err.message)
  }
}

new Vue({
  router,
  store,
  render: h => h(App)
}).$mount('#app')