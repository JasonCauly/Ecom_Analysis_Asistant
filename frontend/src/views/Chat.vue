<template>
  <div class="page-container chat-page">
    <!-- 对话区 -->
    <div class="content-card chat-main">
      <div ref="scrollRef" class="chat-scroll">
        <p v-if="!messages.length" class="chat-hint-empty">
          输入关于商品、订单或评价的问题，例如「洗衣液 2L 有哪些评价？」
        </p>

        <!-- 一轮对话：我的提问 + 分析过程 + 助手回答 -->
        <div v-for="m in messages" :key="m.id" class="turn">
          <div class="msg msg--user">
            <div class="msg__label">我</div>
            <div class="msg__bubble">{{ m.question }}</div>
          </div>

          <div v-if="m.steps.length" class="process">
            <div class="process__head">
              <span class="process__summary">
                <i class="process__dot" />
                {{ m.done ? '已处理' : '处理中' }} · {{ m.steps.length }} 步 ·
                {{ m.elapsed.toFixed(1) }} 秒
              </span>
              <el-button link type="primary" size="small" @click="m.collapsed = !m.collapsed">
                {{ m.collapsed ? '展开' : '收起' }}
              </el-button>
            </div>

            <div v-show="!m.collapsed" class="process__body">
              <p v-for="(step, index) in m.steps" :key="index" class="step">{{ step }}</p>
            </div>
          </div>

          <div v-if="m.answer || m.result" class="msg msg--assistant">
            <div class="msg__label">助手</div>
            <div class="msg__bubble msg__bubble--plain">
              <div v-if="m.answer" class="msg__content" v-html="renderMarkdown(m.answer)"></div>
              <QueryResult v-if="m.result" :result="m.result" />
              <div v-if="m.done || m.error" class="msg__foot">
                <el-button
                  v-if="m.answer"
                  link
                  size="small"
                  :icon="CopyDocument"
                  @click="copyAnswer(m.answer)"
                >
                  复制
                </el-button>
                <template v-if="m.runId && m.done">
                  <el-button
                    link
                    size="small"
                    :type="m.feedback === 1 ? 'primary' : ''"
                    :icon="Select"
                    :disabled="m.submittingFeedback"
                    @click="handleFeedback(m, 1)"
                  >
                    有用
                  </el-button>
                  <el-button
                    link
                    size="small"
                    :type="m.feedback === -1 ? 'danger' : ''"
                    :icon="Close"
                    :disabled="m.submittingFeedback"
                    @click="handleFeedback(m, -1)"
                  >
                    没用
                  </el-button>
                </template>
              </div>
            </div>
          </div>

          <el-alert
            v-if="m.plan?.pending_actions?.length"
            class="turn__alert"
            :type="m.confirmation ? 'warning' : 'info'"
            :closable="false"
            show-icon
            :title="m.confirmation ? '动作计划(等待人工确认)' : '受控动作状态'"
          >
            <p>{{ m.actionMessage || m.plan.decide_reason }}</p>
            <div v-for="(item, idx) in m.plan.pending_actions" :key="idx">
              {{ idx + 1 }}. {{ item.title }}
              <span v-if="item.product_id">（商品 ID：{{ item.product_id }}）</span>
              <span v-if="item.summary">：{{ item.summary }}</span>
              <span v-if="item.content">（{{ item.level }}）：{{ item.content }}</span>
            </div>
            <div v-if="m.confirmation" style="margin-top: 8px; display: flex; gap: 8px">
              <el-button
                type="primary"
                size="small"
                :loading="m.confirming"
                :disabled="m.confirming || !m.done"
                @click="handleConfirm(m, true)"
              >
                确认执行
              </el-button>
              <el-button
                size="small"
                :disabled="m.confirming || !m.done"
                @click="handleConfirm(m, false)"
              >
                取消动作
              </el-button>
            </div>
          </el-alert>

          <el-alert
            v-if="m.error"
            class="turn__alert"
            type="error"
            :closable="false"
            show-icon
            :title="m.error"
          />

          <p v-if="m.id === activeId && sending && !m.answer" class="chat-typing">正在思考…</p>
        </div>
      </div>
    </div>

    <!-- 输入区 -->
    <div class="content-card chat-composer">
      <el-input
        v-model="question"
        type="textarea"
        :rows="3"
        resize="none"
        maxlength="1000"
        :disabled="sending"
        placeholder="输入关于商品,订单或评价的问题..."
        @keydown="handleKeydown"
      />
      <div class="chat-actions">
        <el-button :disabled="sending" @click="startNewConversation">新对话</el-button>
        <span class="chat-tip">Enter 发送 · Shift + Enter 换行</span>
        <span class="chat-count">{{ question.length }} /1000</span>
        <div class="toolbar-spacer" />
        <el-button :disabled="sending || !question.trim()" @click="clearInput">清空</el-button>
        <el-button
          type="primary"
          :loading="sending"
          :disabled="sending || !question.trim()"
          @click="handleSend"
        >
          发送
        </el-button>
      </div>
    </div>
  </div>
</template>

<script setup>
defineOptions({ name: 'Chat' })
import { Close, CopyDocument, Select } from '@element-plus/icons-vue'
import DOMPurify from 'dompurify'
import { ElMessage } from 'element-plus'
import { marked } from 'marked'
import { chatStream, confirmActions } from '@/api/chat'
import { submitFeedback } from '@/api/runs'
import QueryResult from '@/components/QueryResult.vue'
import { useAlertUnread } from '@/composables/useAlertUnread'
import { nextTick, onUnmounted, reactive, ref } from 'vue'

const { refresh: refreshAlertUnread } = useAlertUnread()

// 每次用累计正文重新解析，让跨 token 的加粗、列表和表格在补全后正确显示。
function renderMarkdown(text) {
  const html = marked.parse(text || '', { async: false, breaks: true })
  // 模型输出和评价原文都可能含 HTML，清理脚本、事件属性和危险链接后再交给 v-html。
  return DOMPurify.sanitize(html)
}

const messages = ref([])
const question = ref('')
const sending = ref(false)
const scrollRef = ref()

let timer = null
let startedAt = 0
let seq = 0
let activeId = 0

const clearInput = () => {
  question.value = ''
}

const scrollToBottom = () => {
  nextTick(() => {
    const el = scrollRef.value
    if (el) el.scrollTop = el.scrollHeight
  })
}

const stopTimer = () => {
  if (timer) {
    clearInterval(timer)
    timer = null
  }
}

// 从页面已有轮次构造待发送的历史消息
function buildHistory() {
  return (
    messages.value
      .flatMap((round) => [
        { role: 'user', content: round.question || '' },
        { role: 'assistant', content: round.answer || '' }
      ])
      .filter((message) => message.content)
      .slice(-6)
      .map((message) => ({ role: message.role, content: message.content.slice(0, 500) }))
  )
}

const startNewConversation = () => {
  if (sending.value) return
  messages.value = []
  question.value = ''
}

const handleSend = async () => {
  if (sending.value) return
  const value = question.value.trim()
  if (!value) {
    ElMessage.warning('请先输入问题')
    return
  }
  const history = buildHistory()

  const round = reactive({
    id: ++seq,
    runId: null,
    question: value,
    steps: [],
    answer: '',
    result: null,
    plan: null,
    confirmation: null,
    confirming: false,
    actionMessage: '',
    feedback: null,
    submittingFeedback: false,
    error: '',
    done: false,
    elapsed: 0,
    collapsed: false
  })
  messages.value.push(round)
  activeId = round.id

  question.value = ''
  sending.value = true
  scrollToBottom()

  startedAt = Date.now()
  stopTimer()
  timer = setInterval(() => {
    round.elapsed = (Date.now() - startedAt) / 1000
  }, 100)

  await chatStream(value, {
    history,
    onStatus: (message, payload) => {
      if (payload?.run_id) round.runId = payload.run_id
      const prefix = payload?.role ? `[${payload.role}] ` : ''
      round.steps.push(`${prefix}${message}`)
      scrollToBottom()
    },
    // 图结束后先接收运行 ID、表格与动作状态，回答异常时仍保留表格和待确认入口。
    onActionState: (payload) => {
      if (payload?.run_id) round.runId = payload.run_id
      if (payload?.result) round.result = payload.result
      round.plan = payload?.plan || null
      round.confirmation = payload?.confirmation || null
      round.actionMessage = payload?.action_message || ''
      scrollToBottom()
    },
    onToken: (content) => {
      round.answer += content
      scrollToBottom()
    },
    onError: (message, payload) => {
      if (payload?.run_id) round.runId = payload.run_id
      // 若回答失败前已在历史页处理完确认，清掉旧卡片避免误导。
      if (payload?.awaiting_confirmation === false) {
        round.confirmation = null
        round.actionMessage = ''
      }
      round.error = message || '分析失败，请稍后重试'
    },
    onDone: (payload) => {
      if (payload?.run_id) round.runId = payload.run_id
      // 若回答流式期间用户已在历史页提前处理完确认，清掉过期卡片。
      if (payload && 'confirmation' in payload) {
        round.confirmation = payload.confirmation
        round.actionMessage = payload.action_message || ''
      }
    },
    onFinish: () => {
      round.done = true
      round.elapsed = (Date.now() - startedAt) / 1000
      sending.value = false
      stopTimer()
      scrollToBottom()
    }
  })
}

// 按钮加载期间或回答未结束前禁止点击，避免流式期间并发触发状态竞态。
async function handleConfirm(round, approved) {
  if (round.confirming || !round.done || !round.confirmation) return
  round.confirming = true
  try {
    const result = await confirmActions(round.confirmation.thread_id, approved)
    round.actionMessage = result.status_message
    round.confirmation = null
    refreshAlertUnread()
  } catch (err) {
    ElMessage.error(err.message || '确认失败')
    // 后端已明确返回业务失败（如 404/409/回滚失败）时清除已失效的确认按钮；纯断网则保留以便重试。
    if (err?.code) {
      round.actionMessage = err.message || '确认失败'
      round.confirmation = null
    }
  } finally {
    round.confirming = false
  }
}

// 允许切换评分：重复点当前已选项不发请求，切换另一项时覆盖更新。
async function handleFeedback(round, rating) {
  if (!round.runId || round.submittingFeedback || round.feedback === rating) return
  round.submittingFeedback = true
  try {
    await submitFeedback(round.runId, rating)
    round.feedback = rating
    ElMessage.success(rating === 1 ? '已标记有用' : '已标记没用')
  } catch (err) {
    if (!err?.code) {
      ElMessage.error(err.message || '反馈提交失败')
    }
  } finally {
    round.submittingFeedback = false
  }
}

const handleKeydown = (event) => {
  if (event.key !== 'Enter' || event.shiftKey) return
  event.preventDefault()
  handleSend()
}

const copyAnswer = async (text) => {
  try {
    await navigator.clipboard.writeText(text)
    ElMessage.success('已复制回答')
  } catch {
    ElMessage.error('复制失败，请手动选择文本')
  }
}

onUnmounted(stopTimer)
</script>

<style scoped>
/* 顶栏 60px + 内容区上下内边距 16px×2 */
.chat-page {
  display: flex;
  flex-direction: column;
  gap: 12px;
  height: calc(100vh - 92px);
}

.chat-main {
  flex: 1;
  min-height: 0;
  display: flex;
  padding: 0;
  overflow: hidden;
}

.chat-scroll {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: var(--app-space-card);
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.chat-hint-empty {
  margin: auto;
  font-size: 13px;
  color: var(--app-text-secondary);
}

.turn {
  display: flex;
  flex-direction: column;
  gap: 12px;
  flex-shrink: 0;
}

.msg,
.process {
  flex-shrink: 0;
}

.process {
  max-width: 70%;
}

.msg {
  display: flex;
  flex-direction: column;
  gap: 4px;
  max-width: 70%;
}

.msg--user {
  align-self: flex-end;
  align-items: flex-end;
}

.msg--assistant {
  align-self: flex-start;
  width: 70%;
  min-width: 0;
}

.msg__label {
  font-size: 12px;
  color: var(--app-text-secondary);
}

.msg__bubble {
  padding: 10px 14px;
  border-radius: var(--app-radius-sm);
  background: #eff6ff;
  color: var(--app-text);
  font-size: 14px;
  line-height: 1.7;
  word-break: break-word;
}

.msg__bubble--plain {
  padding: 0;
  background: transparent;
}

.msg__content {
  min-width: 0;
  line-height: 1.6;
  overflow-wrap: anywhere;
  color: var(--app-text);
}

.msg__content :deep(p) {
  margin: 0 0 0.5em;
}

.msg__content :deep(p:last-child) {
  margin-bottom: 0;
}

.msg__content :deep(ul),
.msg__content :deep(ol) {
  padding-left: 1.2em;
  margin: 0.4em 0;
}

.msg__content :deep(ul) {
  list-style: disc;
}

.msg__content :deep(ol) {
  list-style: decimal;
}

.msg__content :deep(table) {
  display: block;
  max-width: 100%;
  overflow-x: auto;
  border-collapse: collapse;
}

.msg__content :deep(th),
.msg__content :deep(td) {
  padding: 8px;
  border: 1px solid var(--app-border);
}

.msg__content :deep(th) {
  background: #f8fafc;
}

.msg__foot {
  margin-top: 6px;
  display: flex;
  align-items: center;
  gap: 8px;
}

.chat-typing {
  font-size: 13px;
  color: var(--app-text-secondary);
}

.turn__alert {
  align-self: flex-start;
  max-width: 70%;
  flex-shrink: 0;
}

.process {
  border: 1px solid var(--app-border);
  border-radius: var(--app-radius-sm);
  background: #f8fafc;
  overflow: hidden;
}

.process__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 8px 12px;
  border-bottom: 1px solid var(--app-border);
}

.process__summary {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  color: var(--app-text-secondary);
  font-variant-numeric: tabular-nums;
}

.process__dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--app-primary);
}

.process__body {
  max-height: 260px;
  overflow-y: auto;
  padding: 10px 12px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.step {
  font-size: 13px;
  line-height: 1.6;
  color: var(--app-text);
  word-break: break-word;
}

.chat-composer {
  flex-shrink: 0;
}

.chat-actions {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-top: 10px;
}

.chat-tip,
.chat-count {
  font-size: 12px;
  color: var(--app-text-secondary);
  font-variant-numeric: tabular-nums;
}
</style>
