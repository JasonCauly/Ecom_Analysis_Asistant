<template>
  <div class="page-container metrics" v-loading="loading">
    <div class="content-card metrics__head">
      <div>
        <div class="metrics__title">Agent 运行观测看板</div>
        <div class="metrics__sub">
          统计{{ onlyMine ? '当前用户本人' : '全站全部用户' }}的运行成功率、纯机器耗时、路由分布、阶段瓶颈、Token 消耗与估算成本。
        </div>
      </div>
      <div class="metrics__side">
        <el-switch v-if="isAdmin" v-model="onlyMine" active-text="只看我的" @change="load" />
        <span v-if="updatedAt" class="metrics__time">更新于 {{ updatedAt }}</span>
        <el-button :icon="Refresh" @click="load">刷新</el-button>
      </div>
    </div>

    <el-alert v-if="error" :title="error" type="error" show-icon :closable="false" />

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

    <div class="metrics__row">
      <div class="content-card">
        <div class="panel-head">
          <span class="panel-title">路由分布</span>
          <span class="panel-sub">SQL 查询 / 语义检索 / 问题澄清</span>
        </div>
        <div v-if="hasRouteData" ref="routeEl" class="chart"></div>
        <el-empty v-else description="暂无运行记录" :image-size="60" />
      </div>

      <div class="content-card">
        <div class="panel-head">
          <span class="panel-title">各阶段平均耗时（Top 8）</span>
          <span class="panel-sub">按平均耗时倒序，用于定位慢节点</span>
        </div>
        <div v-if="hasStepData" ref="stepEl" class="chart"></div>
        <el-empty v-else description="暂无步骤耗时记录" :image-size="60" />
      </div>
    </div>

    <div class="metrics__row">
      <div class="content-card">
        <div class="panel-head">
          <span class="panel-title">近 {{ stats?.trend_days || 14 }} 天运行量</span>
          <span class="panel-sub">共 {{ trendTotal }} 次</span>
        </div>
        <div ref="runEl" class="chart chart--line"></div>
      </div>

      <div class="content-card">
        <div class="panel-head">
          <span class="panel-title">近 {{ stats?.trend_days || 14 }} 天 Token 消耗</span>
          <span class="panel-sub">合计 {{ formatTokens(tokenTrendTotal) }} Tokens</span>
        </div>
        <div ref="tokenEl" class="chart chart--line"></div>
      </div>
    </div>

    <div class="content-card">
      <div class="panel-head">
        <span class="panel-title">各模型调用与估算成本分布</span>
        <span class="panel-sub">按消耗 Token 倒序，含 LLM / 向量 / 重排模型</span>
      </div>
      <el-table
        v-if="modelCostRows.length"
        :data="modelCostRows"
        size="small"
        style="width: 100%"
      >
        <el-table-column prop="model_name" label="模型名称" min-width="180" />
        <el-table-column prop="call_type" label="调用类别" width="110">
          <template #default="{ row }">{{ callTypeLabel(row.call_type) }}</template>
        </el-table-column>
        <el-table-column prop="calls" label="调用次数" width="100" />
        <el-table-column label="输入 / 输出 Tokens" min-width="160">
          <template #default="{ row }">
            {{ formatTokens(row.prompt_tokens) }} / {{ formatTokens(row.completion_tokens) }}
          </template>
        </el-table-column>
        <el-table-column label="总 Tokens" width="120">
          <template #default="{ row }">{{ formatTokens(row.total_tokens) }}</template>
        </el-table-column>
        <el-table-column label="估算费用(元)" width="130">
          <template #default="{ row }">¥{{ formatCost(row.estimated_cost) }}</template>
        </el-table-column>
      </el-table>
      <el-empty v-else description="暂无模型 Token 用量记录" :image-size="60" />
    </div>
  </div>
</template>

<script setup>
defineOptions({ name: 'Metrics' })
import { computed, onMounted, ref } from 'vue'
import { Refresh } from '@element-plus/icons-vue'
import { getStats } from '@/api/runs'
import { CHART_COLORS, CHART_TEXT_STYLE, useEchart } from '@/composables/useEchart'
import { useUser } from '@/utils/user'

const { userInfo } = useUser()
// 只有管理员页面右上角会展示「只看我的 / 全站」切换开关，普通用户后端也会强制只看本人。
const isAdmin = computed(() => userInfo.value?.role === 'admin')

const loading = ref(false)
const error = ref('')
const stats = ref(null)
const updatedAt = ref('')
const onlyMine = ref(true)

// 四张 ECharts 容器与渲染方法，自动处理窗口缩放和组件卸载销毁。
const routeEl = ref(null)
const stepEl = ref(null)
const runEl = ref(null)
const tokenEl = ref(null)
const { render: renderRoute } = useEchart(routeEl)
const { render: renderStep } = useEchart(stepEl)
const { render: renderRun } = useEchart(runEl)
const { render: renderToken } = useEchart(tokenEl)

const CALL_TYPE_LABELS = {
  llm: '对话 LLM',
  embedding: '向量模型',
  rerank: '重排模型',
  vision: '视觉模型'
}

// 图表与悬浮提示使用的节点中文名映射。
const STEP_LABELS = {
  prepare_question: '问题理解与路由',
  structured_query: 'SQL 查询',
  semantic_query: '语义检索',
  supplement_semantic: '同款评价补查',
  build_evidence: '证据合并去重',
  prepare_result: '整理查询结果',
  decide_actions: '动作规划',
  confirm_gate: '人工确认闸门',
  execute_actions: '受控动作执行',
  answering: '流式生成回答'
}

// 无数据标志位，用于在没有运行记录时展示空态占位而不是空白画布。
const hasRouteData = computed(() => (stats.value?.route_distribution || []).length > 0)
const hasStepData = computed(() => (stats.value?.step_stats || []).length > 0)
const trendPoints = computed(() => stats.value?.run_trend || [])
const trendTotal = computed(() => trendPoints.value.reduce((sum, item) => sum + item.count, 0))
const tokenTrendPoints = computed(() => stats.value?.token_trend || [])
const tokenTrendTotal = computed(() =>
  tokenTrendPoints.value.reduce((sum, item) => sum + Number(item.total_tokens || 0), 0)
)
const modelCostRows = computed(() => stats.value?.model_cost_stats || [])

// 将后端汇总指标组装成顶部 12 张卡片；后端返回 null 表示暂无样本，统一显示 '-' 避免误读为 0%。
const cards = computed(() => {
  const c = stats.value?.cards
  if (!c) return []
  const rated = c.up_count + c.down_count
  return [
    { label: '总运行次数', value: c.total_runs, hint: '含进行中、待确认与已取消' },
    { label: '成功', value: c.success_runs, hint: '正常完成或确认执行成功' },
    {
      label: '失败',
      value: c.failed_runs,
      hint: '节点、回答或动作执行异常',
      tone: c.failed_runs ? 'danger' : ''
    },
    { label: '已取消', value: c.cancelled_runs, hint: '人工取消动作或请求中断' },
    {
      label: '未完成',
      value: c.unfinished_runs,
      hint: '进行中 / 待确认',
      tone: c.unfinished_runs ? 'warning' : ''
    },
    {
      label: '运行成功率',
      value: c.success_rate != null ? `${c.success_rate}%` : '-',
      hint: '成功 / (成功 + 失败)，不含取消与未完成'
    },
    {
      label: '平均耗时',
      value: formatMs(c.avg_elapsed_ms),
      hint: '仅统计成功运行，不含人工等待'
    },
    {
      label: '点赞率',
      value: c.up_rate != null ? `${c.up_rate}%` : '-',
      hint: rated ? `有用 ${c.up_count} / 没用 ${c.down_count}` : '暂无用户反馈'
    },
    {
      label: '累计 Token',
      value: formatTokens(c.total_tokens),
      hint: `输入 ${formatTokens(c.prompt_tokens)} / 输出 ${formatTokens(c.completion_tokens)}`
    },
    {
      label: '估算总成本',
      value: `¥${formatCost(c.total_cost)}`,
      hint: c.missing_usage_calls
        ? `含 ${c.missing_usage_calls} 次未返回 usage 调用`
        : '按配置单价估算（元）'
    },
    {
      label: '单次平均 Token',
      value: c.avg_tokens_per_run != null ? formatTokens(c.avg_tokens_per_run) : '-',
      hint: '按已采集用量的运行计算'
    },
    {
      label: '模型调用次数',
      value: c.model_calls ?? 0,
      hint: '含对话 LLM / 向量 / 重排调用'
    }
  ]
})

function callTypeLabel(type) {
  return CALL_TYPE_LABELS[type] || type || '-'
}

function formatTokens(val) {
  const num = Number(val || 0)
  return num.toLocaleString('zh-CN')
}

function formatCost(val) {
  const num = Number(val || 0)
  return num > 0 && num < 0.0001 ? num.toFixed(6) : num.toFixed(4)
}

// 耗时满 1 秒时转成秒展示，无数据时返回 '-'。
function formatMs(ms) {
  if (ms == null) return '-'
  const value = Number(ms)
  return value >= 1000 ? `${(value / 1000).toFixed(1)} s` : `${value} ms`
}

function stepLabel(name) {
  return STEP_LABELS[name] || name
}

// 渲染「路由分布」环形饼图，展示各查询方式占比。
function drawRoute() {
  const buckets = stats.value?.route_distribution || []
  if (!buckets.length) return
  renderRoute({
    color: CHART_COLORS,
    textStyle: CHART_TEXT_STYLE,
    tooltip: { trigger: 'item', formatter: '{b}：{c} 次（{d}%）' },
    legend: { bottom: 0, itemWidth: 10, itemHeight: 10, textStyle: CHART_TEXT_STYLE },
    series: [
      {
        name: '路由分布',
        type: 'pie',
        radius: ['42%', '66%'],
        center: ['50%', '44%'],
        avoidLabelOverlap: true,
        label: { formatter: '{b} {c}' },
        data: buckets.map((b) => ({ name: b.name, value: b.count }))
      }
    ]
  })
}

// 渲染「各阶段平均耗时 Top 8」横向柱状图；反转数组让最慢的步骤排在最上方。
function drawStep() {
  const rows = [...(stats.value?.step_stats || [])].reverse()
  if (!rows.length) return
  renderStep({
    color: [CHART_COLORS[0]],
    textStyle: CHART_TEXT_STYLE,
    grid: { left: 8, right: 64, top: 16, bottom: 8, containLabel: true },
    tooltip: {
      trigger: 'axis',
      axisPointer: { type: 'shadow' },
      formatter: (params) => {
        const row = rows[params[0].dataIndex]
        return `${stepLabel(row.step_name)}<br/>平均 ${formatMs(row.avg_ms)} · 最大 ${formatMs(
          row.max_ms
        )}<br/>样本 ${row.count} 次`
      }
    },
    xAxis: {
      type: 'value',
      axisLabel: { formatter: (value) => (value >= 1000 ? `${(value / 1000).toFixed(1)}s` : `${value}ms`) },
      splitLine: { lineStyle: { color: '#f1f5f9' } }
    },
    yAxis: {
      type: 'category',
      data: rows.map((r) => stepLabel(r.step_name)),
      axisLine: { lineStyle: { color: '#e2e8f0' } },
      axisTick: { show: false }
    },
    series: [
      {
        name: '平均耗时',
        type: 'bar',
        barMaxWidth: 16,
        data: rows.map((r) => r.avg_ms),
        itemStyle: { borderRadius: [0, 4, 4, 0] },
        label: {
          show: true,
          position: 'right',
          formatter: (params) => formatMs(params.value),
          color: '#64748b',
          fontSize: 12
        }
      }
    ]
  })
}

// 渲染「近 14 天运行量」折线图，日期横轴截取 MM-DD 保持紧凑。
function drawRunTrend() {
  const points = trendPoints.value
  renderRun({
    color: [CHART_COLORS[4]],
    textStyle: CHART_TEXT_STYLE,
    grid: { left: 8, right: 16, top: 24, bottom: 8, containLabel: true },
    tooltip: { trigger: 'axis', valueFormatter: (value) => `${value} 次` },
    xAxis: {
      type: 'category',
      boundaryGap: false,
      data: points.map((p) => p.date.slice(5)),
      axisLine: { lineStyle: { color: '#e2e8f0' } },
      axisTick: { show: false }
    },
    yAxis: {
      type: 'value',
      minInterval: 1,
      splitLine: { lineStyle: { color: '#f1f5f9' } }
    },
    series: [
      {
        name: '运行量',
        type: 'line',
        smooth: true,
        symbolSize: 6,
        data: points.map((p) => p.count),
        areaStyle: { opacity: 0.12 }
      }
    ]
  })
}

// 渲染「近 14 天 Token 消耗」柱状图，悬浮提示同步展示当日估算费用。
function drawTokenTrend() {
  const points = tokenTrendPoints.value
  renderToken({
    color: [CHART_COLORS[1]],
    textStyle: CHART_TEXT_STYLE,
    grid: { left: 8, right: 16, top: 24, bottom: 8, containLabel: true },
    tooltip: {
      trigger: 'axis',
      formatter: (params) => {
        const point = points[params[0].dataIndex]
        return `${point.date}<br/>消耗：${formatTokens(point.total_tokens)} Tokens<br/>估算：¥${formatCost(
          point.estimated_cost
        )}`
      }
    },
    xAxis: {
      type: 'category',
      data: points.map((p) => p.date.slice(5)),
      axisLine: { lineStyle: { color: '#e2e8f0' } },
      axisTick: { show: false }
    },
    yAxis: {
      type: 'value',
      minInterval: 1,
      splitLine: { lineStyle: { color: '#f1f5f9' } }
    },
    series: [
      {
        name: 'Token 消耗',
        type: 'bar',
        barMaxWidth: 18,
        data: points.map((p) => p.total_tokens),
        itemStyle: { borderRadius: [4, 4, 0, 0] }
      }
    ]
  })
}

// 拉取统计汇总并刷新四张图表；管理员切换「只看我的」开关时复用该函数。
async function load() {
  loading.value = true
  error.value = ''
  try {
    stats.value = await getStats({ only_mine: onlyMine.value, trend_days: 14 })
    updatedAt.value = new Date().toLocaleTimeString('zh-CN', { hour12: false })
    drawRoute()
    drawStep()
    drawRunTrend()
    drawTokenTrend()
  } catch (err) {
    error.value = err.message || '加载观测统计失败'
  } finally {
    loading.value = false
  }
}

onMounted(load)
</script>

<style scoped>
.metrics {
  display: flex;
  flex-direction: column;
  gap: var(--app-space-gap);
}

.metrics__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
}

.metrics__title {
  font-size: 16px;
  font-weight: 600;
  color: var(--app-text);
}

.metrics__sub {
  margin-top: 4px;
  font-size: 13px;
  color: var(--app-text-secondary);
}

.metrics__side {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-shrink: 0;
}

.metrics__time {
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

.metrics__row {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: var(--app-space-gap);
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

.chart {
  width: 100%;
  height: 260px;
}

.chart--line {
  height: 220px;
}

@media (max-width: 1100px) {
  .stat-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .metrics__row {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
