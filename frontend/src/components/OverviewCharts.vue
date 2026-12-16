<template>
  <div class="overview-charts">
    <div class="content-card">
      <div class="panel-head">
        <span class="panel-title">近 {{ stats.trend_days }} 天订单趋势</span>
        <span class="panel-sub">
          区间 {{ stats.trend_start_date }} 至 {{ stats.trend_end_date }} · 共 {{ trendTotal }} 单 ·
          {{ formatMoney(trendAmount) }}
        </span>
      </div>
      <div ref="trendEl" class="chart" />
    </div>

    <div class="dash-row">
      <div class="content-card">
        <div class="panel-head">
          <span class="panel-title">评分分布</span>
          <span class="panel-sub">全店平均 {{ stats.cards.avg_rating }} 分</span>
        </div>
        <div ref="ratingEl" class="chart" />
      </div>

      <div class="content-card">
        <div class="panel-head">
          <span class="panel-title">需要重点关注的商品</span>
          <span class="panel-sub">按低分（≤2 星）条数倒序 Top 5</span>
        </div>
        <ul v-if="stats.worst_products.length" class="rank-list">
          <li v-for="item in stats.worst_products" :key="item.product_id" class="rank-item">
            <div class="rank-item__head">
              <span class="rank-item__name">{{ item.product_name }}</span>
              <span class="rank-item__bad">{{ item.bad_count }} 条差评</span>
            </div>
            <div class="rank-item__bar">
              <span class="rank-item__bar-inner" :style="{ width: badBarWidth(item.bad_count) }" />
            </div>
            <div class="rank-item__meta">
              平均 {{ item.avg_rating }} 分 · 共 {{ item.review_count }} 条评价
            </div>
          </li>
        </ul>
        <el-empty v-else description="暂无评价数据" :image-size="60" />
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed, onMounted, ref, watch } from 'vue'
import { CHART_TEXT_STYLE, useEchart } from '@/composables/useEchart'

const props = defineProps({
  stats: { type: Object, required: true }
})

const trendEl = ref(null)
const ratingEl = ref(null)
// 复用共享 useEchart 组合函数统一托管实例初始化、窗口缩放重绘与卸载销毁。
const { render: renderTrend } = useEchart(trendEl)
const { render: renderRating } = useEchart(ratingEl)

const trendTotal = computed(() =>
  (props.stats.order_trend || []).reduce((sum, row) => sum + row.count, 0)
)
// 金额由后端以十进制字符串返回，先按分累加再转回元，避免浮点误差。
const trendAmount = computed(
  () =>
    (props.stats.order_trend || []).reduce(
      (sum, row) => sum + Math.round(Number(row.amount || 0) * 100),
      0
    ) / 100
)
// 分母保底为 1，防止全店暂无低分评价时出现 0 除 NaN。
const maxBadCount = computed(() =>
  Math.max(1, ...(props.stats.worst_products || []).map((row) => row.bad_count))
)

function formatMoney(value) {
  return `¥${Number(value || 0).toLocaleString('zh-CN', {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2
  })}`
}

function badBarWidth(count) {
  // 按排行最大值缩放进度条，保底 6% 便于视觉辨识，不表示差评占比。
  return `${Math.max(6, Math.round((count / maxBadCount.value) * 100))}%`
}

function drawAll() {
  // 1. 近 N 天订单趋势折线图：X 轴截取 MM-DD 并在点数较多时自动抽稀刻度，悬停显示完整日期与成交额。
  const points = props.stats.order_trend || []
  renderTrend({
    color: ['#2563eb'],
    textStyle: CHART_TEXT_STYLE,
    grid: { left: 8, right: 16, top: 24, bottom: 8, containLabel: true },
    tooltip: {
      trigger: 'axis',
      formatter: (params) => {
        const point = points[params[0]?.dataIndex]
        if (!point) return ''
        return `${point.date}<br/>订单 ${point.count} 单<br/>成交 ${formatMoney(point.amount)}`
      }
    },
    xAxis: {
      type: 'category',
      boundaryGap: false,
      data: points.map((row) => row.date.slice(5)),
      axisLine: { lineStyle: { color: '#e2e8f0' } },
      axisTick: { show: false },
      axisLabel: { interval: Math.max(0, Math.ceil(points.length / 10) - 1) }
    },
    yAxis: {
      type: 'value',
      minInterval: 1,
      splitLine: { lineStyle: { color: '#f1f5f9' } }
    },
    series: [
      {
        name: '订单量',
        type: 'line',
        smooth: true,
        symbolSize: 6,
        data: points.map((row) => row.count),
        areaStyle: { opacity: 0.12 }
      }
    ]
  })

  // 2. 1～5 星口碑分布柱状图：低分红橙警示、高分蓝绿区分，纵轴锁定整数刻度。
  const colors = { 1: '#ef4444', 2: '#f59e0b', 3: '#94a3b8', 4: '#38bdf8', 5: '#10b981' }
  const ratings = props.stats.rating_distribution || []
  renderRating({
    textStyle: CHART_TEXT_STYLE,
    grid: { left: 8, right: 16, top: 24, bottom: 8, containLabel: true },
    tooltip: {
      trigger: 'axis',
      valueFormatter: (value) => `${value} 条`
    },
    xAxis: {
      type: 'category',
      data: ratings.map((row) => `${row.rating} 星`),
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
        name: '评价数',
        type: 'bar',
        barMaxWidth: 48,
        data: ratings.map((row) => ({
          value: row.count,
          itemStyle: {
            color: colors[row.rating] || '#2563eb',
            borderRadius: [4, 4, 0, 0]
          }
        }))
      }
    ]
  })
}

// 首次挂载绘制，后续首页点击“刷新数据”或“一键巡检”更新 stats 时同步重绘。
onMounted(drawAll)
watch(() => props.stats, drawAll)
</script>

<style scoped>
.overview-charts {
  display: flex;
  flex-direction: column;
  gap: var(--app-space-gap);
}

.dash-row {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: var(--app-space-gap);
}

.content-card {
  min-width: 0;
}

.panel-head {
  display: flex;
  flex-wrap: wrap;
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
  height: 240px;
}

.rank-list {
  margin: 0;
  padding: 0;
  list-style: none;
}

.rank-item + .rank-item {
  margin-top: 14px;
}

.rank-item__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-size: 13px;
}

.rank-item__name {
  font-weight: 500;
  color: var(--app-text);
}

.rank-item__bad {
  font-weight: 600;
  color: #ef4444;
  white-space: nowrap;
}

.rank-item__bar {
  margin: 6px 0 4px;
  height: 6px;
  border-radius: 999px;
  background: #f1f5f9;
  overflow: hidden;
}

.rank-item__bar-inner {
  display: block;
  height: 100%;
  border-radius: 999px;
  background: linear-gradient(90deg, #f59e0b 0%, #ef4444 100%);
}

.rank-item__meta {
  font-size: 12px;
  color: var(--app-text-secondary);
}

@media (max-width: 1100px) {
  .dash-row {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
