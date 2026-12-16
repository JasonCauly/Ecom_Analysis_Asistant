import request from '@/utils/request'

/** 分页模糊查询商品列表 */
export function getProductPageList(params) {
  return request({ url: '/api/ecommerce/products', method: 'get', params })
}

/** 查询单个商品详情与本人关联报告/预警 */
export function getProductDetail(productId) {
  return request({ url: `/api/ecommerce/products/${productId}/detail`, method: 'get' })
}

/** 分页模糊查询订单列表 */
export function getOrderPageList(params) {
  return request({ url: '/api/ecommerce/orders', method: 'get', params })
}

/** 查询单笔订单详情及关联评价 */
export function getOrderDetail(orderId) {
  return request({ url: `/api/ecommerce/orders/${orderId}/detail`, method: 'get' })
}

/** 分页模糊查询评价列表 */
export function getReviewPageList(params) {
  return request({ url: '/api/ecommerce/reviews', method: 'get', params })
}

/** 分页查询本人诊断报告列表 */
export function getReportPageList(params) {
  return request({ url: '/api/ecommerce/reports', method: 'get', params })
}

/** 分页查询本人预警通知列表 */
export function getAlertPageList(params) {
  return request({ url: '/api/ecommerce/alerts', method: 'get', params })
}

/** 查询首页经营概览与本人预警摘要 */
export function getOverview(params = {}) {
  return request({ url: '/api/ecommerce/overview', method: 'get', params })
}

/** 查询当前登录用户预警总数与未读数 */
export function getAlertSummary() {
  return request({ url: '/api/ecommerce/alerts/summary', method: 'get' })
}

/** 查询当前登录用户最近 N 条预警（供顶栏通知弹窗展示） */
export function getRecentAlerts(pageSize = 5) {
  return request({ url: '/api/ecommerce/alerts', method: 'get', params: { page: 1, page_size: pageSize } })
}

/** 标记单条本人预警为已读 */
export function markAlertRead(alertId) {
  return request({ url: `/api/ecommerce/alerts/${alertId}/read`, method: 'post' })
}

/** 批量标记本人全部未读预警为已读 */
export function markAllAlertsRead() {
  return request({ url: '/api/ecommerce/alerts/read-all', method: 'post' })
}

/** 触发首页一键巡检（最长允许 150 秒覆盖分析图与回答生成） */
export function runPatrolApi() {
  return request({ url: '/api/patrol/run', method: 'post', timeout: 150000 })
}
