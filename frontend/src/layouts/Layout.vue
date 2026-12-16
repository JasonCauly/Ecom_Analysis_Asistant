<template>
  <el-container class="layout layout--admin">
    <el-aside width="240px" class="sidebar">
      <div class="brand">
        <div class="brand-icon">
          <el-icon :size="22"><DataAnalysis /></el-icon>
        </div>
        <span class="brand-text">电商分析 Agent</span>
      </div>
      <el-menu
        :default-active="activeMenu"
        router
        class="sidebar-menu"
        background-color="transparent"
        text-color="#94a3b8"
        active-text-color="#ffffff"
      >
        <el-menu-item index="/manager/home">
          <el-icon><icon-menu /></el-icon>
          <span>系统首页</span>
        </el-menu-item>
        <el-menu-item index="/manager/chat">
          <el-icon><ChatLineRound /></el-icon>
          <span>数据分析对话</span>
        </el-menu-item>
        <el-menu-item index="/manager/history">
          <el-icon><Clock /></el-icon>
          <span>运行历史</span>
        </el-menu-item>
        <el-menu-item index="/manager/metrics">
          <el-icon><TrendCharts /></el-icon>
          <span>观测看板</span>
        </el-menu-item>
        <el-menu-item index="/manager/reports">
          <el-icon><DataAnalysis /></el-icon>
          <span>报告与预警</span>
        </el-menu-item>
        <el-menu-item index="/manager/product">
          <el-icon><Goods /></el-icon>
          <span>商品数据</span>
        </el-menu-item>
        <el-menu-item index="/manager/order">
          <el-icon><ShoppingCart /></el-icon>
          <span>订单数据</span>
        </el-menu-item>
        <el-menu-item index="/manager/review">
          <el-icon><ChatDotRound /></el-icon>
          <span>评价数据</span>
        </el-menu-item>
        <el-menu-item v-if="userInfo?.role === 'admin'" index="/manager/user">
          <el-icon><User /></el-icon>
          <span>用户管理</span>
        </el-menu-item>
      </el-menu>
    </el-aside>

    <el-container class="main-wrap">
      <el-header class="topbar" height="60px">
        <div class="topbar-left">
          <span class="topbar-title">{{ currentTitle }}</span>
        </div>
        <div class="topbar-right">
          <el-popover
            v-model:visible="alertVisible"
            placement="bottom-end"
            :width="340"
            trigger="click"
            @show="loadRecentAlerts"
          >
            <template #reference>
              <button
                type="button"
                class="topbar-bell"
                :aria-label="
                  alertUnread === null
                    ? '预警通知'
                    : `预警通知，当前 ${alertUnread} 条未读`
                "
              >
                <el-badge :value="alertUnread || 0" :hidden="!alertUnread" :max="99">
                  <el-icon :size="19"><Bell /></el-icon>
                </el-badge>
              </button>
            </template>
            <div class="alert-pop">
              <div class="alert-pop__head">
                <strong>本人预警通知</strong>
                <span class="alert-pop__meta">
                  {{ alertUnread === null ? '读取中' : `${alertUnread} 条未读` }}
                </span>
              </div>
              <div v-if="alertSummaryError" class="alert-pop__err">
                {{ alertSummaryError }}
                <el-button link type="primary" size="small" @click="refreshAlertUnread">
                  重试
                </el-button>
              </div>
              <div v-if="recentError" class="alert-pop__err">
                {{ recentError }}
                <el-button link type="primary" size="small" @click="loadRecentAlerts">
                  重试
                </el-button>
              </div>
              <div v-else-if="recentLoading" class="alert-pop__empty">正在加载预警…</div>
              <ul v-else-if="recentAlerts.length" class="alert-pop__list">
                <li v-for="item in recentAlerts" :key="item.id">
                  <button type="button" class="alert-pop__item" @click="goAlerts">
                    <el-tag
                      size="small"
                      effect="light"
                      round
                      :type="item.level === 'critical' ? 'danger' : 'warning'"
                    >
                      {{ item.level === 'critical' ? '严重' : '提醒' }}
                    </el-tag>
                    <span class="alert-pop__text" :title="item.content">{{ item.content }}</span>
                    <span v-if="!item.is_read" class="alert-pop__dot" />
                  </button>
                </li>
              </ul>
              <div v-else class="alert-pop__empty">暂无预警记录</div>
              <div class="alert-pop__foot">
                <el-button link type="primary" @click="goAlerts">查看全部预警</el-button>
              </div>
            </div>
          </el-popover>

          <span class="topbar-user">{{ userInfo?.name || userInfo?.username }}</span>
          <el-dropdown trigger="click" placement="bottom-end" @command="handleCommand">
            <span class="topbar-dropdown-trigger">
              <el-avatar :size="36" class="topbar-avatar" :src="userInfo?.avatar || undefined">
                {{ avatarLetter }}
              </el-avatar>
            </span>
            <template #dropdown>
              <el-dropdown-menu>
                <el-dropdown-item command="profile">
                  <el-icon><UserFilled /></el-icon>
                  个人信息
                </el-dropdown-item>
                <el-dropdown-item command="password">
                  <el-icon><Lock /></el-icon>
                  修改密码
                </el-dropdown-item>
                <el-dropdown-item divided command="logout">
                  <el-icon><SwitchButton /></el-icon>
                  退出登录
                </el-dropdown-item>
              </el-dropdown-menu>
            </template>
          </el-dropdown>
        </div>
      </el-header>
      <el-main class="main-content">
        <router-view />
      </el-main>
    </el-container>
  </el-container>
</template>

<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { useRoute } from 'vue-router'
import {
  Bell,
  Menu as IconMenu,
  User,
  Clock,
  TrendCharts,
  DataAnalysis,
  UserFilled,
  Lock,
  SwitchButton,
  Goods,
  ShoppingCart,
  ChatDotRound,
  ChatLineRound
} from '@element-plus/icons-vue'
import { getRecentAlerts } from '@/api/ecommerce'
import { useAlertUnread } from '@/composables/useAlertUnread'
import router from '@/router'
import { logout } from '@/utils/auth'
import { useUser } from '@/utils/user'

const route = useRoute()
const { userInfo } = useUser()
const {
  unread: alertUnread,
  loading: alertLoading,
  error: alertSummaryError,
  refresh: refreshAlertUnread
} = useAlertUnread()
const alertVisible = ref(false)
const recentAlerts = ref([])
const recentLoading = ref(false)
const recentError = ref('')
const LAYOUT_LOCK_CLASS = 'admin-layout-lock'

const TITLE_MAP = {
  '/manager/home': '系统首页',
  '/manager/user': '用户管理',
  '/manager/chat': '数据分析对话',
  '/manager/history': '运行历史',
  '/manager/metrics': '观测看板',
  '/manager/reports': '报告与预警',
  '/manager/product': '商品数据',
  '/manager/order': '订单数据',
  '/manager/review': '评价数据',
  '/manager/profile': '个人信息',
  '/manager/password': '修改密码'
}

const activeMenu = computed(() => {
  if (route.path.startsWith('/manager/profile') || route.path.startsWith('/manager/password')) {
    return ''
  }
  return route.path
})

const currentTitle = computed(() => TITLE_MAP[route.path] || '电商分析 Agent')

const avatarLetter = computed(() => {
  const name = userInfo.value?.name || userInfo.value?.username || '?'
  return String(name).slice(0, 1).toUpperCase()
})

async function loadRecentAlerts() {
  recentLoading.value = true
  recentError.value = ''
  try {
    const [res] = await Promise.all([getRecentAlerts(5), refreshAlertUnread()])
    if (res.code !== 200) {
      throw new Error(res.message || '读取最近预警失败')
    }
    recentAlerts.value = res.data?.list || []
  } catch (err) {
    recentError.value = err?.message || '读取最近预警失败'
  } finally {
    recentLoading.value = false
  }
}

function goAlerts() {
  alertVisible.value = false
  router.push({ path: '/manager/reports', query: { tab: 'alerts' } })
}

onMounted(() => {
  document.documentElement.classList.add(LAYOUT_LOCK_CLASS)
  // 若子页面（如直达预警页）已在挂载时拉取未读数，则避免顶栏重复发出第二次 GET。
  if (!alertLoading.value && alertUnread.value === null) {
    refreshAlertUnread()
  }
})

onUnmounted(() => {
  document.documentElement.classList.remove(LAYOUT_LOCK_CLASS)
})

const handleCommand = (command) => {
  if (command === 'profile') {
    router.push('/manager/profile')
  } else if (command === 'password') {
    router.push('/manager/password')
  } else if (command === 'logout') {
    // logout() 会派发 app:auth-changed 事件自动重置全局未读缓存。
    logout()
    router.push('/login')
  }
}
</script>

<style scoped>
.layout {
  width: 100%;
  max-width: 100vw;
  height: 100vh;
  max-height: 100vh;
  overflow: hidden;
  background: var(--app-bg);
}

.sidebar {
  background: var(--app-sidebar-bg);
  border-right: 1px solid rgba(255, 255, 255, 0.06);
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

.brand {
  height: 60px;
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 0 20px;
  border-bottom: 1px solid rgba(255, 255, 255, 0.08);
}

.brand-icon {
  width: 36px;
  height: 36px;
  border-radius: 10px;
  background: linear-gradient(135deg, var(--app-primary-light), var(--app-primary-dark));
  display: flex;
  align-items: center;
  justify-content: center;
  color: #fff;
  flex-shrink: 0;
}

.brand-text {
  font-size: 16px;
  font-weight: 600;
  color: #f8fafc;
  white-space: nowrap;
}

.sidebar-menu {
  border-right: none;
  padding: 12px 10px;
  flex: 1;
  min-height: 0;
  overflow-y: auto;
}

.sidebar-menu :deep(.el-menu-item) {
  height: 44px;
  line-height: 44px;
  margin-bottom: 4px;
  border-radius: var(--app-radius-sm);
}

.sidebar-menu :deep(.el-menu-item:hover) {
  background: var(--app-sidebar-hover) !important;
}

.sidebar-menu :deep(.el-menu-item.is-active) {
  background: var(--app-sidebar-active) !important;
  font-weight: 500;
}

.main-wrap {
  flex: 1;
  min-width: 0;
  min-height: 0;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

.topbar {
  flex-shrink: 0;
  min-width: 0;
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 0 var(--app-space-page);
  background: var(--app-card-bg);
  border-bottom: 1px solid var(--app-border);
  box-shadow: var(--app-shadow);
}

.topbar-left {
  min-width: 0;
  flex: 1;
  overflow: hidden;
}

.topbar-title {
  font-size: 15px;
  font-weight: 600;
  color: var(--app-text);
}

.topbar-right {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-shrink: 0;
}

.topbar-bell {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 36px;
  height: 36px;
  border: none;
  border-radius: 8px;
  background: transparent;
  color: var(--app-text-secondary);
  cursor: pointer;
}

.topbar-bell:hover {
  background: #f1f5f9;
  color: var(--app-text);
}

.alert-pop__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding-bottom: 8px;
  border-bottom: 1px solid var(--app-border);
  font-size: 13px;
}

.alert-pop__meta {
  font-size: 12px;
  color: var(--app-text-secondary);
}

.alert-pop__err {
  margin-top: 8px;
  font-size: 12px;
  color: #dc2626;
}

.alert-pop__list {
  margin: 6px 0 0;
  padding: 0;
  list-style: none;
}

.alert-pop__item {
  width: 100%;
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 4px;
  border: none;
  border-bottom: 1px solid #f1f5f9;
  background: transparent;
  text-align: left;
  cursor: pointer;
}

.alert-pop__item:hover {
  background: #f8fafc;
}

.alert-pop__text {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 13px;
  color: var(--app-text);
}

.alert-pop__dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: #ef4444;
  flex-shrink: 0;
}

.alert-pop__empty {
  padding: 18px 0;
  text-align: center;
  font-size: 13px;
  color: var(--app-text-secondary);
}

.alert-pop__foot {
  margin-top: 8px;
  padding-top: 8px;
  border-top: 1px solid var(--app-border);
  text-align: right;
}

.topbar-dropdown-trigger {
  display: inline-flex;
  align-items: center;
  outline: none;
  cursor: pointer;
}

.topbar-user {
  font-size: 14px;
  color: var(--app-text-secondary);
}

.topbar-avatar {
  background: linear-gradient(135deg, var(--app-primary-light), var(--app-primary-dark));
  color: #fff;
  font-weight: 600;
}

.main-content {
  flex: 1;
  min-width: 0;
  min-height: 0;
  --el-main-padding: 0;
  padding: var(--app-space-page);
  overflow: hidden;
}

/* 窄屏保留图标导航 */
@media (max-width: 900px) {
  .sidebar {
    width: 72px !important;
  }
  .brand {
    padding: 0;
    justify-content: center;
  }
  .brand-text {
    display: none;
  }
  .sidebar-menu {
    padding: 12px 8px;
  }
  .sidebar-menu :deep(.el-menu-item) {
    justify-content: center;
    padding: 0 !important;
  }
  .sidebar-menu :deep(.el-menu-item .el-icon) {
    margin-right: 0;
  }
  .sidebar-menu :deep(.el-menu-item > span) {
    position: absolute;
    width: 1px;
    height: 1px;
    overflow: hidden;
    clip-path: inset(50%);
    white-space: nowrap;
  }
  .topbar {
    padding: 0 16px;
  }
}
@media (max-width: 500px) {
  .topbar-user {
    display: none;
  }
  .topbar-right {
    gap: 8px;
  }
}
</style>

<style>
html.admin-layout-lock,
html.admin-layout-lock body,
html.admin-layout-lock #app {
  width: 100%;
  height: 100%;
  overflow: hidden;
}

html.admin-layout-lock .layout--admin .main-content {
  overflow-x: hidden;
  overflow-y: auto;
}
</style>
