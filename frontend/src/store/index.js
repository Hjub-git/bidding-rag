import Vue from 'vue'
import Vuex from 'vuex'
import { userApi, authApi } from '../services/api'

Vue.use(Vuex)

export default new Vuex.Store({
  state: {
    user: (() => {
      const userStr = localStorage.getItem('user')
      try {
        return userStr ? JSON.parse(userStr) : null
      } catch (e) {
        localStorage.removeItem('user')
        return null
      }
    })(),
    token: localStorage.getItem('token') || null,
    activeTender: null,
    loading: false,
    error: null
  },
  mutations: {
    SET_USER(state, user) {
      state.user = user
    },
    SET_TOKEN(state, token) {
      state.token = token
    },
    SET_ACTIVE_TENDER(state, tender) {
      state.activeTender = tender
    },
    SET_LOADING(state, loading) {
      state.loading = loading
    },
    SET_ERROR(state, error) {
      state.error = error
    },
    CLEAR_ERROR(state) {
      state.error = null
    }
  },
  actions: {
    async login({ commit }, credentials) {
      commit('SET_LOADING', true)
      commit('CLEAR_ERROR')
      try {
        const response = await userApi.login(credentials)
        const { id, username, email, role, token } = response
        const user = { id, username, email, role }

        localStorage.setItem('user', JSON.stringify(user))
        localStorage.setItem('token', token)

        commit('SET_USER', user)
        commit('SET_TOKEN', token)
        commit('SET_LOADING', false)
        return user
      } catch (error) {
        commit('SET_ERROR', error.response?.data?.message || '登录失败')
        commit('SET_LOADING', false)
        throw error
      }
    },
    async logout({ commit }) {
      const token = localStorage.getItem('token')
      localStorage.removeItem('user')
      localStorage.removeItem('token')
      commit('SET_USER', null)
      commit('SET_TOKEN', null)
      commit('SET_ACTIVE_TENDER', null)
      if (token) {
        try {
          await authApi.logout(token)
        } catch (e) {
          // 撤销失败不阻断本地登出
        }
      }
    }
  },
  getters: {
    isAuthenticated: state => !!state.token,
    currentUser: state => state.user,
    userRole: state => state.user ? state.user.role : null,
    activeTender: state => state.activeTender
  }
})
