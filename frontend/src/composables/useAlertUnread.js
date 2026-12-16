/**
 * 全局共享的当前用户未读预警统计：供顶栏铃铛、首页指标卡与报告预警页联动刷新。
 */
import { ref } from 'vue'
import { getAlertSummary } from '@/api/ecommerce'

// 模块级单例状态：跨顶栏、首页与报告页共享，避免各页面各自缓存导致角标不同步。
const unread = ref(null)
const loading = ref(false)
const error = ref('')
// 递增请求序号：登出重置或连续刷新时，自动丢弃在途旧请求的晚到响应。
let requestSeq = 0

function setSharedUnread(value) {
  requestSeq++
  unread.value = value
  error.value = ''
}

function resetSharedUnread() {
  requestSeq++
  unread.value = null
  error.value = ''
  loading.value = false
}

// 401 过期、改密重登或主动退出都会派发认证变更事件，立即清空旧账号未读缓存。
if (typeof window !== 'undefined') {
  window.addEventListener('app:auth-changed', resetSharedUnread)
}

export function useAlertUnread() {
  async function refresh() {
    const seq = ++requestSeq
    loading.value = true
    error.value = ''
    try {
      const res = await getAlertSummary()
      // 若期间发生登出、换号或更新的刷新请求，丢弃当前过期响应。
      if (seq !== requestSeq) return unread.value
      if (res.code !== 200) {
        throw new Error(res.message || '未读统计读取失败')
      }
      unread.value = res.data?.unread ?? 0
      return unread.value
    } catch (err) {
      if (seq === requestSeq) {
        error.value = err?.message || '未读统计读取失败'
      }
      return null
    } finally {
      if (seq === requestSeq) {
        loading.value = false
      }
    }
  }

  return { unread, loading, error, refresh, setUnread: setSharedUnread, reset: resetSharedUnread }
}
