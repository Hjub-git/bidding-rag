import Vue from 'vue'
import VueRouter from 'vue-router'
import { Message } from 'element-ui'
import store from '../store'
import Login from '../views/Login.vue'

Vue.use(VueRouter)

const ALLOWED_ROLES = ['tender', 'admin', 'expert']

const routes = [
  {
    path: '/',
    redirect: '/projects'
  },
  {
    path: '/login',
    name: 'Login',
    component: Login
  },
  {
    path: '/',
    component: () => import('../layouts/AppShell.vue'),
    meta: { requiresAuth: true, roles: ALLOWED_ROLES },
    children: [
      {
        path: 'projects',
        name: 'ProjectLedger',
        component: () => import('../views/projects/ProjectLedger.vue'),
        meta: { requiresAuth: true, roles: ALLOWED_ROLES }
      },
      {
        path: 'projects/:tenderId',
        name: 'ReviewWorkbench',
        component: () => import('../views/workbench/ReviewWorkbench.vue'),
        meta: { requiresAuth: true, roles: ALLOWED_ROLES }
      },
      {
        path: 'projects/:tenderId/expert-room',
        name: 'ExpertEvaluationRoom',
        component: () => import('../views/evaluation/ExpertEvaluationRoom.vue'),
        meta: { requiresAuth: true, roles: ALLOWED_ROLES }
      },
      {
        path: 'governance',
        name: 'SystemGovernance',
        component: () => import('../views/governance/SystemGovernance.vue'),
        meta: { requiresAuth: true, roles: ['admin'] }
      }
    ]
  },
  {
    path: '/workbench',
    redirect: '/projects'
  },
  {
    path: '/workbench/projects/:tenderId/expert-room',
    redirect: '/projects/:tenderId/expert-room'
  },
  {
    path: '*',
    redirect: '/projects'
  }
]

const router = new VueRouter({
  mode: 'history',
  base: process.env.BASE_URL,
  routes
})

function clearAuthState() {
  localStorage.removeItem('user')
  localStorage.removeItem('token')
  store.commit('SET_USER', null)
  store.commit('SET_TOKEN', null)
  store.commit('SET_ACTIVE_TENDER', null)
}

router.beforeEach((to, from, next) => {
  const loggedIn = localStorage.getItem('user')
  const token = localStorage.getItem('token')
  let user = null
  if (loggedIn) {
    try {
      user = JSON.parse(loggedIn)
    } catch (e) {
      clearAuthState()
    }
  }

  // 非招标方/管理员/评标专家角色（如投标人 manufacturer 或异常旧 token）一律禁止进入封闭清标平台
  if (user && ALLOWED_ROLES.indexOf(user.role) === -1) {
    clearAuthState()
    Message.warning('本系统为开标后清标与辅助评标封闭平台，投标人无权登录')
    if (to.path !== '/login') {
      next('/login')
    } else {
      next()
    }
    return
  }

  if (to.path === '/') {
    if (!user || !token) {
      next('/login')
    } else {
      next('/projects')
    }
    return
  }

  if (to.matched.some(record => record.meta && record.meta.requiresAuth)) {
    if (!user || !token) {
      clearAuthState()
      next('/login')
      return
    }

    const requiredRoles = (to.meta && Array.isArray(to.meta.roles)) ? to.meta.roles : ALLOWED_ROLES
    if (requiredRoles.indexOf(user.role) === -1) {
      if (ALLOWED_ROLES.indexOf(user.role) !== -1) {
        Message.warning('当前账号无权访问系统治理监控，已返回标段台账')
        next('/projects')
        return
      }
      clearAuthState()
      Message.warning('本系统为开标后清标与辅助评标封闭平台，投标人无权登录')
      next('/login')
      return
    }
  }

  next()
})

export default router
