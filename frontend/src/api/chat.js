import router from '@/router'
import { ElMessage } from 'element-plus'
import { getToken, logout } from '@/utils/auth'

/**
 * 解析一段 SSE 文本，返回 { event, data }
 * 事件之间以空行分隔；单行格式为 `event: 名称` 与 `data: JSON`
 */
function parseBlock(block) {
  let event = ''
  const dataLines = []

  for (const raw of block.split('\n')) {
    const line = raw.trim()
    if (!line) continue
    if (line.startsWith('event:')) {
      event = line.slice(6).trim()
    } else if (line.startsWith('data:')) {
      dataLines.push(line.slice(5).trim())
    }
  }

  if (!event) return null

  const raw = dataLines.join('\n')
  if (!raw) return { event, data: {} }

  // 数据格式错误交给请求层反馈，避免丢失事件后仍正常结束页面加载。
  return { event, data: JSON.parse(raw) }
}

/**
 * 以 SSE 的方式提问，逐条事件回调。
 * 使用 fetch 读取响应流，并处理登录失效与请求错误。
 */
export async function chatStream(question, handlers = {}) {
  try {
    const res = await fetch('/api/chat/stream', {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Authorization: `Bearer ${getToken()}`
      },
      body: JSON.stringify({ question, history: handlers.history || [] })
    })

    // fetch 不经过 axios 拦截器，登录失效要在这里自己处理
    if (res.status === 401) {
      ElMessage.error('登录状态已失效，请重新登录')
      logout()
      router.push('/login')
      return
    }
    if (!res.ok) {
      let message = `请求失败（HTTP ${res.status}）`
      try {
        const body = await res.json()
        if (body?.message) message = body.message
      } catch {
        // 非 JSON 错误体沿用默认状态码提示。
      }
      ElMessage.error(message)
      handlers.onError?.(message, {})
      return
    }

    const reader = res.body.getReader()
    const decoder = new TextDecoder('utf-8')
    let buffer = ''

    const dispatch = (block) => {
      const parsed = parseBlock(block)
      if (!parsed) return
      const { event, data } = parsed
      // status 与 error 均传回完整载荷，供页面读取 role、run_id 与待确认标记。
      if (event === 'status') handlers.onStatus?.(data.message ?? '', data)
      else if (event === 'action_state') handlers.onActionState?.(data)
      else if (event === 'token') handlers.onToken?.(data.content ?? '')
      else if (event === 'done') handlers.onDone?.(data)
      else if (event === 'error') handlers.onError?.(data.message ?? '', data)
    }

    while (true) {
      const { done, value } = await reader.read()
      if (done) break

      // 按块解码，避免多字节字符被截断；统一换行符方便按空行切分
      buffer += decoder.decode(value, { stream: true }).replace(/\r\n/g, '\n')

      let idx
      // 网络分块与事件边界不对齐，一个 chunk 里可能有 0 条或多条事件
      while ((idx = buffer.indexOf('\n\n')) !== -1) {
        dispatch(buffer.slice(0, idx))
        buffer = buffer.slice(idx + 2)
      }
    }

    // 收尾：解码器里可能还压着半个字符，末尾也可能没有空行
    buffer += decoder.decode()
    if (buffer.trim()) {
      dispatch(buffer)
    }
  } catch {
    handlers.onError?.('接收回答失败，请检查网络或稍后重试', {})
  } finally {
    handlers.onFinish?.()
  }
}

/** 提交人工确认或取消选择，恢复原线程，不重新发送分析问题。 */
export async function confirmActions(threadId, approved) {
  const res = await fetch('/api/chat/actions/confirm', {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Authorization: `Bearer ${getToken()}`
    },
    body: JSON.stringify({ thread_id: threadId, approved })
  })
  if (res.status === 401) {
    ElMessage.error('登录状态已失效，请重新登录')
    logout()
    router.push('/login')
    throw new Error('登录状态已失效')
  }
  const payload = await res.json()
  // 业务异常由后端返回 HTTP 200 + 业务 code（403/404/409），附带 code 供调用方区分断网与业务失败。
  if (!res.ok || payload.code !== 200) {
    const err = new Error(payload.message || '确认失败')
    err.code = payload.code || res.status
    throw err
  }
  return payload.data
}
