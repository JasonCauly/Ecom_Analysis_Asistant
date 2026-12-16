<template>
  <div class="page-container dashboard">
    <div class="content-card dash-head">
      <div class="dash-head__text">
        <div class="dash-head__title">
          你好，{{ userInfo?.name || userInfo?.username || '同学' }}
        </div>
        <div class="dash-head__sub">
          这里是店铺经营概览与低分巡检入口；需要定向追问或查看晒图线索时，可前往「数据分析对话」。
        </div>
      </div>
      <div class="dash-head__side">
        <span v-if="updatedAt" class="dash-head__time">更新于 {{ updatedAt }}</span>
        <el-tooltip
          placement="bottom"
          content="按固定低分巡检问题复用分析图,高风险动作需跳转&quot;运行历史&quot;人工确认"
        >
          <el-button
            type="primary"
            :icon="MagicStick"
            :loading="patrolling"
            :disabled="patrolling || loading"
            @click="handlePatrol"
          >
            一键巡检
          </el-button>
        </el-tooltip>
        <el-button
          :icon="Refresh"
          :loading="loading"
          :disabled="loading || patrolling"
          @click="load"
        >
          刷新
        </el-button>
      </div>
    </div>

    <el-alert v-if="error" :title="error" type="error" show-icon :closable="false" />

    <!-- 一键巡检结果卡片 -->
    <div v-if="patrol" class="content-card patrol-card">
      <div class="panel-head">
        <span class="panel-title">一键巡检结果</span>
        <span v-if="patrol.reused" class="panel-sub patrol-card__reused">
          已沿用待确认运行 #{{ patrol.run_id }}，未重复发起分析
        </span>
      </div>
      <p class="panel-sub">{{ patrol.question }}</p>

      <!-- 回答失败但高风险计划仍挂起时，同时展示错误提示与下方可恢复计划，不丢确认入口。 -->
      <el-alert
        v-if="patrol.error"
        class="patrol-card__error"
        :title="patrol.error"
        type="error"
        show-icon
        :closable="false"
      />

      <div v-if="patrol.route || patrol.run_id" class="patrol-card__meta">
        <el-tag
          v-if="patrol.route"
          size="small"
          effect="light"
          round
          :type="patrol.route === 'sql' ? 'success' : 'info'"
        >
          {{ routeLabel(patrol.route) }}
        </el-tag>
        <span v-if="patrol.run_id" class="panel-sub">
          运行 #{{ patrol.run_id }} 已同步写入「运行历史」
        </span>
      </div>

      <p v-if="patrol.reused && patrol.answer" class="panel-sub">原运行回答摘要：</p>
      <div
        v-if="patrol.answer"
        class="patrol-card__answer"
        v-html="renderMarkdown(patrol.answer)"
      />
      <QueryResult v-if="patrol.result" :result="patrol.result" />

      <div class="patrol-card__actions">
        <template v-if="patrol.plan?.pending_actions?.length">
          <div class="patrol-card__actions-title">
            本次计划包含 {{ patrol.plan.pending_actions.length }} 个受控动作：
          </div>
          <ul class="patrol-card__action-list">
            <li v-for="(action, index) in patrol.plan.pending_actions" :key="index">
              {{ index + 1 }}. {{ action.title || action.type }}
              <span v-if="action.product_id">（商品 ID：{{ action.product_id }}）</span>
              <span v-else>（跨商品综合）</span>
            </li>
          </ul>
        </template>

        <div class="patrol-card__foot">
          <el-tag v-if="patrol.confirmation" type="warning" effect="light">
            动作等待人工确认，尚未写入数据库
          </el-tag>
          <span v-else-if="!patrol.error" class="patrol-card__ok">
            {{ patrol.action_message || '本次巡检未产生需要确认的动作。' }}
          </span>
          <el-button v-if="patrol.run_id" type="primary" size="small" @click="openRun">
            查看本次运行并处理确认
          </el-button>
        </div>
      </div>
    </div>

    <!-- 经营概览与本人预警 -->
    <div v-loading="loading" class="dashboard">
      <template v-if="stats">
        <div class="stat-grid">
          <div
            v-for="card in cards"
            :key="card.label"
            class="stat-card"
            :class="card.tone ? `stat-card--${card.tone}` : ''"
          >
            <div class="stat-card__label">{{ card.label }}</div>
            <div class="stat-card__value">{{ card.value }}</div>
            <div class="stat-card__hint">{{ card.hint }}</div>
          </div>
        </div>

        <OverviewCharts :stats="stats" />

        <div class="content-card">
          <div class="panel-head">
            <span class="panel-title">本人最近预警</span>
            <el-button
              type="primary"
              link
              @click="router.push({ path: '/manager/reports', query: { tab: 'alerts' } })"
            >
              查看全部
            </el-button>
          </div>
          <ul v-if="stats.recent_alerts.length" class="alert-list">
            <li v-for="alert in stats.recent_alerts" :key="alert.id" class="alert-item">
              <el-tag
                size="small"
                effect="light"
                round
                :type="alert.level === 'critical' ? 'danger' : 'warning'"
              >
                {{ alert.level === 'critical' ? '严重' : '提醒' }}
              </el-tag>
              <el-tag
                size="small"
                effect="plain"
                :type="alert.is_read ? 'info' : 'danger'"
              >
                {{ alert.is_read ? '已读' : '未读' }}
              </el-tag>
              <span class="alert-item__content" :title="alert.content">{{ alert.content }}</span>
              <span class="alert-item__product">
                {{ alert.product_name || (alert.product_id ? `商品 ${alert.product_id}` : '全店') }}
              </span>
              <time class="alert-item__time">{{ alert.create_time || '—' }}</time>
            </li>
          </ul>
          <el-empty v-else description="当前账号还没有触发过预警" :image-size="60" />
        </div>
      </template>
    </div>
  </div>
</template>

<script setup>
defineOptions({ name: 'Home' })
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { MagicStick, Refresh } from '@element-plus/icons-vue'
import DOMPurify from 'dompurify'
import { marked } from 'marked'
import { getOverview, runPatrolApi } from '@/api/ecommerce'
import OverviewCharts from '@/components/OverviewCharts.vue'
import QueryResult from '@/components/QueryResult.vue'
import { useAlertUnread } from '@/composables/useAlertUnread'
import { useUser } from '@/utils/user'

const router = useRouter()
const { userInfo } = useUser()
const { unread: alertUnread, error: alertSummaryError, setUnread: setAlertUnread } = useAlertUnread()
let active = true

const stats = ref(null)
const loading = ref(false)
const error = ref('')
const updatedAt = ref('')
const patrol = ref(null)
const patrolling = ref(false)

// 巡检卡片路由标签映射，把后端内部枚举值转为界面可读中文。
const ROUTE_LABELS = {
  sql: 'SQL 查询',
  semantic_product: '商品语义检索',
  semantic_review: '评价语义检索',
  clarify: '问题澄清'
}

function routeLabel(route) {
  return ROUTE_LABELS[route] || route || '未判定'
}

// 巡检回答来自大模型输出，渲染 Markdown 后经 DOMPurify 清洗防止 XSS。
function renderMarkdown(text) {
  const html = marked.parse(text || '', { async: false, breaks: true })
  return DOMPurify.sanitize(html)
}

function formatMoney(value) {
  return `¥${Number(value || 0).toLocaleString('zh-CN', {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2
  })}`
}

const cards = computed(() => {
  const c = stats.value?.cards
  if (!c) return []
  // 优先读取全站共享的 alertUnread，确保在报告页标为已读后首页卡片即时联动。
  const unreadValue = alertUnread.value ?? c.unread_alerts
  return [
    { label: '商品数', value: c.product_count, hint: '店铺全部商品' },
    { label: '订单数', value: c.order_count, hint: '累计全部状态订单' },
    { label: '评价数', value: c.review_count, hint: '累计买家评价' },
    { label: '平均评分', value: c.avg_rating, hint: '全店评价均分（满分 5 分）' },
    { label: '累计成交', value: formatMoney(c.total_amount), hint: '实付合计（不含已取消）' },
    {
      label: '高风险报告',
      value: c.high_risk_reports,
      hint: '当前账号触发的高风险诊断',
      tone: c.high_risk_reports ? 'warning' : ''
    },
    {
      label: '未读预警',
      value: unreadValue ?? '—',
      hint: alertSummaryError.value ? '未读统计刷新失败' : '当前账号站内通知',
      tone: unreadValue ? 'danger' : ''
    },
    {
      label: '待复核商品',
      value: c.pending_review_products,
      hint: '人工复核状态为待复核',
      tone: c.pending_review_products ? 'warning' : ''
    }
  ]
})

async function load() {
  loading.value = true
  error.value = ''
  try {
    // 顶栏 Layout 挂载时已拉取全局未读数，首页首屏只拉概览接口避免并发双发 /alerts/summary。
    const res = await getOverview({ trend_days: 30 })
    if (!active) return
    if (res.code !== 200) {
      throw new Error(res.message || '加载首页概览失败')
    }
    stats.value = res.data
    // 首页概览已带当前账号最新未读数，直接同步到全局角标，点击刷新后首页卡片与顶栏即时一致。
    if (typeof res.data?.cards?.unread_alerts === 'number') {
      setAlertUnread(res.data.cards.unread_alerts)
    }
    updatedAt.value = new Date().toLocaleTimeString('zh-CN', { hour12: false })
  } catch (err) {
    error.value = err?.message || '加载首页概览失败'
  } finally {
    loading.value = false
  }
}

async function handlePatrol() {
  // 前端先防抖拦截，再叠加后端按用户互斥锁，彻底避免连点触发重复巡检。
  if (patrolling.value) return
  patrolling.value = true
  try {
    const res = await runPatrolApi()
    if (res.code !== 200) {
      throw new Error(res.message || '一键巡检失败')
    }
    patrol.value = res.data
    // 区分“复用已有待确认”“新发现高风险需确认”“普通完成”三种反馈提示。
    if (res.data?.reused) {
      ElMessage.info(`已复用待确认巡检运行 #${res.data.run_id}`)
    } else if (res.data?.confirmation) {
      ElMessage.warning('巡检发现高风险问题，请前往运行历史确认处理')
    } else if (!res.data?.error) {
      ElMessage.success('巡检完成')
    }
    // 复用已有挂起巡检不产生新写库，仅新发起巡检后才刷新概览（同时同步全局未读角标）。
    if (!res.data?.reused) {
      await load()
    }
  } catch (err) {
    // 带 err.code 的业务错误已由全局响应拦截器弹窗提示，此处仅兜底网络/未知异常。
    if (!err?.code) {
      ElMessage.error(err?.message || '一键巡检请求失败')
    }
  } finally {
    patrolling.value = false
  }
}

function openRun() {
  // 带 run_id 跳往运行历史页，由 History.vue 自动定位并展开对应详情与确认抽屉。
  if (!patrol.value?.run_id) return
  router.push({ path: '/manager/history', query: { run_id: String(patrol.value.run_id) } })
}

onBeforeUnmount(() => {
  active = false
})
onMounted(load)
</script>

<style scoped>
.dashboard {
  display: flex;
  flex-direction: column;
  gap: var(--app-space-gap);
}

.dash-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  flex-wrap: wrap;
}

.dash-head__title {
  font-size: 16px;
  font-weight: 600;
  color: var(--app-text);
}

.dash-head__sub {
  margin-top: 4px;
  font-size: 13px;
  color: var(--app-text-secondary);
}

.dash-head__side {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-shrink: 0;
}

.dash-head__time {
  font-size: 12px;
  color: var(--app-text-secondary);
}

.stat-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: var(--app-space-gap);
}

.stat-card {
  padding: 14px 16px;
  background: var(--app-card-bg);
  border: 1px solid var(--app-border);
  border-radius: var(--app-radius-sm);
  box-shadow: var(--app-shadow);
}

.stat-card__label {
  font-size: 13px;
  color: var(--app-text-secondary);
}

.stat-card__value {
  margin: 6px 0 2px;
  font-size: 24px;
  font-weight: 600;
  color: var(--app-text);
  line-height: 1.2;
}

.stat-card__hint {
  font-size: 12px;
  color: var(--app-text-secondary);
}

.stat-card--warning .stat-card__value {
  color: #f59e0b;
}

.stat-card--danger .stat-card__value {
  color: #ef4444;
}

.panel-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 8px;
}

.panel-title {
  font-size: 14px;
  font-weight: 600;
  color: var(--app-text);
}

.panel-sub {
  font-size: 12px;
  color: var(--app-text-secondary);
}

.patrol-card {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.patrol-card__reused {
  color: #b45309;
  font-weight: 500;
}

.patrol-card__meta {
  display: flex;
  align-items: center;
  gap: 10px;
}

.patrol-card__answer {
  padding: 12px 14px;
  border-radius: var(--app-radius-sm);
  background: #f8fafc;
  border: 1px solid var(--app-border);
  font-size: 14px;
  line-height: 1.7;
  color: var(--app-text);
}

.patrol-card__answer :deep(p + p),
.patrol-card__answer :deep(ul),
.patrol-card__answer :deep(ol) {
  margin-top: 8px;
}

.patrol-card__actions {
  padding-top: 8px;
  border-top: 1px dashed var(--app-border);
}

.patrol-card__actions-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--app-text);
  margin-bottom: 6px;
}

.patrol-card__action-list {
  margin: 0 0 10px;
  padding-left: 4px;
  font-size: 13px;
  line-height: 1.7;
  color: var(--app-text-secondary);
}

.patrol-card__foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.patrol-card__ok {
  font-size: 13px;
  color: #059669;
}

.alert-list {
  margin: 0;
  padding: 0;
  list-style: none;
}

.alert-item {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 10px 0;
  border-bottom: 1px solid #f1f5f9;
  font-size: 13px;
}

.alert-item:last-child {
  border-bottom: none;
}

.alert-item__content {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--app-text);
}

.alert-item__product {
  color: var(--app-text-secondary);
  white-space: nowrap;
}

.alert-item__time {
  color: var(--app-text-secondary);
  font-size: 12px;
  white-space: nowrap;
}

@media (max-width: 1100px) {
  .stat-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
</style>
