/**
 * ECharts 组合式封装：按需注册柱状图、折线图、饼图与基础组件，统一处理缩放和销毁。
 */
import { nextTick, onBeforeUnmount } from 'vue'
import * as echarts from 'echarts/core'
import { BarChart, LineChart, PieChart } from 'echarts/charts'
import { GridComponent, LegendComponent, TooltipComponent } from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'

echarts.use([
  LineChart,
  BarChart,
  PieChart,
  GridComponent,
  LegendComponent,
  TooltipComponent,
  CanvasRenderer
])

export const CHART_COLORS = ['#2563eb', '#38bdf8', '#f59e0b', '#ef4444', '#10b981', '#8b5cf6']

export const CHART_TEXT_STYLE = {
  color: '#64748b',
  fontFamily: 'inherit'
}

export function useEchart(elRef) {
  let chart = null
  let observer = null

  async function render(option) {
    // 数据晚于挂载到达时容器才刚显示，等一次 DOM 更新后再初始化实例。
    await nextTick()
    const el = elRef.value
    if (!el) return
    if (chart && chart.getDom() !== el) {
      // v-if 重建图表容器时销毁旧实例，避免 setOption 继续写入已卸载的 DOM。
      if (observer) observer.disconnect()
      chart.dispose()
      observer = null
      chart = null
    }
    if (!chart) {
      chart = echarts.init(el)
      observer = new ResizeObserver(() => chart && chart.resize())
      observer.observe(el)
    }
    chart.setOption(option, true)
  }

  onBeforeUnmount(() => {
    if (observer) observer.disconnect()
    if (chart) chart.dispose()
    observer = null
    chart = null
  })

  return { render }
}
