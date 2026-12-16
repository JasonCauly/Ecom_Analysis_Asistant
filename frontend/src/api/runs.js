/**
 * 运行历史、步骤详情、用户反馈与观测看板 API
 */
import request from '@/utils/request'

/** 校验统一业务码，防止业务异常（HTTP 200 + code != 200）被当成正常数据消费。 */
async function unwrap(promise) {
  const res = await promise
  if (res.code !== 200) {
    const err = new Error(res.message || '请求失败')
    err.code = res.code
    throw err
  }
  return res.data
}

/** 分页查询本人运行历史 */
export function listRuns(params = {}) {
  return unwrap(request.get('/api/runs', { params }))
}

/** 查询观测看板统计数据 */
export function getStats(params = {}) {
  return unwrap(request.get('/api/runs/stats', { params }))
}

/** 查看本人单次运行详情（含步骤、反馈与可用确认入口） */
export function getRunDetail(runId) {
  return unwrap(request.get(`/api/runs/${runId}`))
}

/** 提交或修改本人运行反馈（1=有用，-1=没用） */
export function submitFeedback(runId, rating, comment) {
  return unwrap(
    request.post(`/api/runs/${runId}/feedback`, {
      rating,
      comment: comment || null
    })
  )
}
