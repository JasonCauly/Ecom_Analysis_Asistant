<template>
  <div class="page-container history-page">
    <div class="content-card">
      <div class="toolbar-row">
        <span class="history-page__tip">仅展示当前登录用户本人的运行历史，点击任意行查看步骤与确认入口。</span>
        <div class="toolbar-spacer" />
        <el-button :icon="Refresh" :loading="loading" @click="load">刷新</el-button>
      </div>

      <el-alert
        v-if="error"
        :title="error"
        type="error"
        show-icon
        :closable="false"
        style="margin-bottom: 12px"
      />

      <el-table
        :data="tableData"
        v-loading="loading"
        style="width: 100%"
        :header-cell-style="tableHeaderStyle"
        @row-click="openDetail"
      >
        <el-table-column prop="id" label="运行 ID" width="90" />
        <el-table-column prop="question" label="问题" min-width="240" show-overflow-tooltip />
        <el-table-column prop="route" label="查询方式" width="130">
          <template #default="{ row }">
            {{ routeLabel(row.route) }}
          </template>
        </el-table-column>
        <el-table-column prop="status" label="状态" width="110">
          <template #default="{ row }">
            <el-tag size="small" effect="light" round :type="statusTag(row.status)">
              {{ statusLabel(row.status) }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="elapsed_ms" label="耗时(ms)" width="100">
          <template #default="{ row }">
            {{ row.elapsed_ms ?? '-' }}
          </template>
        </el-table-column>
        <el-table-column label="Token / 估算费用" width="160">
          <template #default="{ row }">
            <span v-if="row.model_calls" class="history-page__cost-cell">
              {{ formatTokens(row.total_tokens) }} · ¥{{ formatCost(row.estimated_cost) }}
            </span>
            <span v-else>-</span>
          </template>
        </el-table-column>
        <el-table-column prop="create_time" label="时间" width="180">
          <template #default="{ row }">
            <span class="time-text">{{ row.create_time || '-' }}</span>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="90" fixed="right">
          <template #default="{ row }">
            <el-button type="primary" link @click.stop="openDetail(row)">详情</el-button>
          </template>
        </el-table-column>
      </el-table>

      <div class="table-footer">
        <el-pagination
          v-model:current-page="params.page"
          v-model:page-size="params.pageSize"
          :total="total"
          background
          small
          layout="total, prev, pager, next"
          @current-change="load"
        />
      </div>
    </div>

    <el-drawer v-model="drawerVisible" title="运行详情" size="520px">
      <div v-loading="detailLoading">
        <template v-if="detail">
          <div class="history-page__detail-block">
            <div class="history-page__detail-label">问题</div>
            <div>{{ detail.question }}</div>
          </div>

          <div class="history-page__detail-block">
            <div class="history-page__detail-label">状态 / 查询方式 / 耗时</div>
            <div>
              <el-tag size="small" effect="light" round :type="statusTag(detail.status)">
                {{ statusLabel(detail.status) }}
              </el-tag>
              · {{ routeLabel(detail.route) }} · {{ detail.elapsed_ms ?? '-' }} ms
            </div>
          </div>

          <div class="history-page__detail-block" v-if="detail.answer_preview">
            <div class="history-page__detail-label">回答摘要（前 500 字）</div>
            <div class="history-page__preview" v-html="renderMarkdown(detail.answer_preview)"></div>
          </div>

          <div class="history-page__detail-block" v-if="detail.error_message">
            <div class="history-page__detail-label">错误提示</div>
            <el-alert :title="detail.error_message" type="error" :closable="false" show-icon />
          </div>

          <div class="history-page__detail-block" v-if="detail.pending_confirmation">
            <div class="history-page__detail-label">待人工确认动作（支持跨重启恢复）</div>
            <el-alert type="warning" :closable="false" show-icon :title="detail.pending_confirmation.reason">
              <ul class="history-page__actions">
                <li v-for="(action, index) in detail.pending_confirmation.actions" :key="index">
                  {{ index + 1 }}. {{ action.title || action.type }}
                  <span v-if="action.product_id">（商品 ID：{{ action.product_id }}）</span>
                </li>
              </ul>
              <div style="margin-top: 8px; display: flex; gap: 8px">
                <template v-if="detail.pending_confirmation.recovery_only">
                  <el-button
                    type="primary"
                    size="small"
                    :loading="confirming"
                    :disabled="confirming"
                    @click="handleConfirm(detail.pending_confirmation.decided_approved)"
                  >
                    恢复处理（原决定：{{
                      detail.pending_confirmation.decided_approved ? '批准执行' : '取消动作'
                    }}）
                  </el-button>
                </template>
                <template v-else>
                  <el-button
                    type="primary"
                    size="small"
                    :loading="confirming"
                    :disabled="confirming"
                    @click="handleConfirm(true)"
                  >
                    确认执行
                  </el-button>
                  <el-button size="small" :disabled="confirming" @click="handleConfirm(false)">
                    取消动作
                  </el-button>
                </template>
              </div>
            </el-alert>
          </div>

          <div
            class="history-page__detail-block"
            v-else-if="detail.status === 'awaiting_confirm'"
          >
            <el-alert
              type="info"
              :closable="false"
              show-icon
              title="该运行的检查点已清理或不可恢复(如升级前历史记录),当前仅保留历史记录供回看,请重新提问发起分析."
            />
          </div>

          <div class="history-page__detail-block">
            <div class="history-page__detail-label">执行步骤</div>
            <ul class="history-page__steps">
              <li v-for="step in detail.steps || []" :key="step.id">
                <span class="history-page__step-order">#{{ step.step_order }}</span>
                <span class="history-page__step-name">{{ stepLabel(step.step_name) }}</span>
                <el-tag
                  v-if="!step.success"
                  size="small"
                  type="danger"
                  effect="light"
                >
                  失败
                </el-tag>
                <span>{{ step.summary }}</span>
                <span v-if="step.elapsed_ms != null" class="history-page__step-ms">
                  {{ step.elapsed_ms }} ms
                </span>
                <pre v-if="step.detail?.sql" class="history-page__step-sql">{{
                  step.detail.sql
                }}</pre>
              </li>
            </ul>
          </div>

          <div class="history-page__detail-block" v-if="detail.usages?.length">
            <div class="history-page__detail-label">模型调用与 Token 成本</div>
            <div class="history-page__usage-summary">
              共 {{ detail.model_calls }} 次调用 · 输入 {{ formatTokens(detail.prompt_tokens) }} / 输出
              {{ formatTokens(detail.completion_tokens) }} / 合计 {{ formatTokens(detail.total_tokens) }}
              Tokens · 估算 <strong>¥{{ formatCost(detail.estimated_cost) }}</strong>
              <span v-if="detail.missing_usage_calls" class="history-page__usage-warn">
                （{{ detail.missing_usage_calls }} 次调用上游未返回 usage，按 0 计）
              </span>
            </div>
            <ul class="history-page__usages">
              <li v-for="item in detail.usages" :key="item.id">
                <el-tag size="small" effect="plain">{{ callTypeLabel(item.call_type) }}</el-tag>
                <span class="history-page__usage-step">{{ stepLabel(item.step_name) || '模型调用' }}</span>
                <span class="history-page__usage-model">{{ item.model_name || '-' }}</span>
                <span class="history-page__usage-num">
                  <template v-if="item.usage_available">
                    {{ item.prompt_tokens }}/{{ item.completion_tokens }}（{{ item.total_tokens }}）· ¥{{
                      formatCost(item.estimated_cost)
                    }}
                  </template>
                  <template v-else>接口未返回 usage</template>
                </span>
              </li>
            </ul>
          </div>

          <div class="history-page__detail-block">
            <div class="history-page__detail-label">用户反馈</div>
            <div class="history-page__feedback-row">
              <el-button
                size="small"
                :type="detail.feedback?.rating === 1 ? 'primary' : 'default'"
                :disabled="submittingFeedback"
                @click="handleFeedback(1)"
              >
                有用
              </el-button>
              <el-button
                size="small"
                :type="detail.feedback?.rating === -1 ? 'danger' : 'default'"
                :disabled="submittingFeedback"
                @click="handleFeedback(-1)"
              >
                没用
              </el-button>
              <span v-if="detail.feedback" class="history-page__feedback-text">
                当前：{{ detail.feedback.rating === 1 ? '有用（点赞）' : '没用（点踩）' }}
              </span>
              <span v-else class="history-page__feedback-text">尚未评价</span>
            </div>
          </div>
        </template>
      </div>
    </el-drawer>
  </div>
</template>

<script setup>
defineOptions({ name: 'History' })
import { onMounted, reactive, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { Refresh } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import DOMPurify from 'dompurify'
import { marked } from 'marked'
import { confirmActions } from '@/api/chat'
import { getRunDetail, listRuns, submitFeedback } from '@/api/runs'
import { useAlertUnread } from '@/composables/useAlertUnread'

const route = useRoute()
const { refresh: refreshAlertUnread } = useAlertUnread()

const tableHeaderStyle = {
  backgroundColor: '#f8fafc',
  color: '#475569',
  fontWeight: 600
}

// 后端字段值到中文标签与 Element Plus 标签样式的映射。
const ROUTE_LABELS = {
  sql: 'SQL 查询',
  semantic_product: '商品语义检索',
  semantic_review: '评价语义检索',
  clarify: '问题澄清'
}

const STATUS_LABELS = {
  running: '进行中',
  success: '成功',
  error: '失败',
  awaiting_confirm: '待确认',
  confirming: '处理中',
  cancelled: '已取消'
}

const STATUS_TAGS = {
  success: 'success',
  error: 'danger',
  awaiting_confirm: 'warning',
  confirming: 'warning',
  cancelled: 'info',
  running: ''
}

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

// 回答摘要支持 Markdown 排版，渲染前先过 DOMPurify 防止 XSS。
function renderMarkdown(text) {
  const html = marked.parse(text || '', { async: false, breaks: true })
  return DOMPurify.sanitize(html)
}

function routeLabel(route) {
  return ROUTE_LABELS[route] || '未判定'
}

function statusLabel(status) {
  return STATUS_LABELS[status] || status || '-'
}

function statusTag(status) {
  return STATUS_TAGS[status] || 'info'
}

const CALL_TYPE_LABELS = {
  llm: '对话 LLM',
  embedding: '向量模型',
  rerank: '重排模型',
  vision: '视觉模型'
}

function callTypeLabel(callType) {
  return CALL_TYPE_LABELS[callType] || callType || '-'
}

function formatTokens(val) {
  const num = Number(val || 0)
  return num.toLocaleString('zh-CN')
}

function formatCost(val) {
  const num = Number(val || 0)
  return num > 0 && num < 0.0001 ? num.toFixed(6) : num.toFixed(4)
}

function stepLabel(stepName) {
  return STEP_LABELS[stepName] || stepName
}

const loading = ref(false)
const error = ref('')
const tableData = ref([])
const total = ref(0)
const params = reactive({ page: 1, pageSize: 10 })

// 详情抽屉状态；detailRequestId 用来丢弃过期的并发请求响应，防止快速点多行时内容错乱。
const drawerVisible = ref(false)
const detailLoading = ref(false)
const detail = ref(null)
const confirming = ref(false)
const submittingFeedback = ref(false)
let detailRequestId = 0

// 分页拉取当前登录用户本人的运行历史列表。
async function load() {
  loading.value = true
  error.value = ''
  try {
    const data = await listRuns({
      page: params.page,
      page_size: params.pageSize
    })
    tableData.value = data?.list || []
    total.value = data?.total || 0
  } catch (err) {
    error.value = err.message || '加载运行历史失败'
  } finally {
    loading.value = false
  }
}

// 打开单次运行详情抽屉，加载步骤明细、SQL、反馈与当前仍有效的待确认动作。
async function openDetail(row) {
  if (!row?.id) return
  const reqId = ++detailRequestId
  drawerVisible.value = true
  detailLoading.value = true
  try {
    const data = await getRunDetail(row.id)
    // 如果请求返回前用户已经点开了另一行，直接忽略旧结果。
    if (reqId !== detailRequestId) return
    detail.value = data
  } catch {
    if (reqId !== detailRequestId) return
    detail.value = null
    drawerVisible.value = false
  } finally {
    if (reqId === detailRequestId) {
      detailLoading.value = false
    }
  }
}

// 从历史抽屉直接确认或取消高风险动作，调用与对话页相同的确认接口。
async function handleConfirm(approved) {
  const task = detail.value?.pending_confirmation
  if (!task || confirming.value) return
  confirming.value = true
  try {
    const res = await confirmActions(task.thread_id, approved)
    ElMessage.success(res?.status_message || '任务已处理')
  } catch (err) {
    ElMessage.error(err.message || '操作失败')
  } finally {
    confirming.value = false
    // 无论确认成功、取消还是回滚失败，都刷新抽屉详情和外层列表，保持状态与后端一致。
    if (detail.value?.id) {
      await openDetail({ id: detail.value.id })
    }
    await Promise.all([load(), refreshAlertUnread()])
  }
}

// 在详情抽屉提交或切换「有用 / 没用」评价，相同评分不重复发请求。
async function handleFeedback(rating) {
  const targetRunId = detail.value?.id
  if (!targetRunId || submittingFeedback.value) return
  if (detail.value.feedback?.rating === rating) return
  submittingFeedback.value = true
  try {
    const saved = await submitFeedback(targetRunId, rating)
    // 仅当抽屉仍在展示同一条运行时更新反馈，防止切行后把旧响应写到新详情里。
    if (detail.value?.id === targetRunId) {
      detail.value = { ...detail.value, feedback: saved }
    }
    ElMessage.success(rating === 1 ? '已标记有用' : '已标记没用')
  } catch (err) {
    // 带 err.code 的业务错误已由公共拦截器弹窗，这里只兜底网络异常。
    if (!err?.code) {
      ElMessage.error(err.message || '反馈提交失败')
    }
  } finally {
    submittingFeedback.value = false
  }
}

function openRunFromQuery(runId) {
  const numericId = Number(runId)
  if (Number.isInteger(numericId) && numericId > 0) {
    openDetail({ id: numericId })
  }
}

watch(
  () => route.query.run_id,
  (runId) => openRunFromQuery(runId)
)

onMounted(() => {
  load()
  openRunFromQuery(route.query.run_id)
})
</script>

<style scoped>
.history-page__tip {
  font-size: 13px;
  color: var(--app-text-secondary);
}

.history-page__detail-block {
  margin-bottom: 16px;
  font-size: 14px;
  line-height: 1.6;
  color: var(--app-text);
}

.history-page__detail-label {
  margin-bottom: 6px;
  font-weight: 600;
  font-size: 13px;
  color: var(--app-text-secondary);
}

.history-page__preview {
  word-break: break-word;
  max-height: 220px;
  overflow-y: auto;
  padding: 8px 10px;
  border: 1px solid var(--app-border);
  border-radius: var(--app-radius-sm);
  background: #f8fafc;
}

.history-page__preview :deep(p) {
  margin: 6px 0;
}

.history-page__preview :deep(p:first-child) {
  margin-top: 0;
}

.history-page__preview :deep(p:last-child) {
  margin-bottom: 0;
}

.history-page__actions {
  margin: 6px 0 0;
  padding-left: 0;
  list-style: none;
  font-size: 13px;
}

.history-page__steps {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin: 0;
  padding: 0;
  list-style: none;
}

.history-page__steps li {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  font-size: 13px;
  line-height: 1.5;
}

.history-page__step-order {
  color: var(--app-text-secondary);
}

.history-page__step-name {
  font-weight: 600;
}

.history-page__step-sql {
  width: 100%;
  margin: 2px 0 4px;
  padding: 6px 8px;
  border: 1px solid var(--app-border);
  border-radius: var(--app-radius-sm);
  background: #f8fafc;
  font-family: Consolas, Menlo, monospace;
  font-size: 12px;
  line-height: 1.6;
  color: var(--app-text);
  white-space: pre-wrap;
  word-break: break-all;
}

.history-page__step-ms {
  color: var(--app-text-secondary);
  margin-left: auto;
  font-variant-numeric: tabular-nums;
}

.history-page__cost-cell {
  font-size: 12px;
  font-variant-numeric: tabular-nums;
  color: var(--app-text);
}

.history-page__usage-summary {
  margin-bottom: 8px;
  font-size: 13px;
  color: var(--app-text);
}

.history-page__usage-warn {
  color: #b45309;
  font-size: 12px;
}

.history-page__usages {
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin: 0;
  padding: 8px 10px;
  list-style: none;
  border: 1px solid var(--app-border);
  border-radius: var(--app-radius-sm);
  background: #f8fafc;
}

.history-page__usages li {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  font-size: 12px;
}

.history-page__usage-step {
  font-weight: 600;
  color: var(--app-text);
}

.history-page__usage-model {
  color: var(--app-text-secondary);
}

.history-page__usage-num {
  margin-left: auto;
  font-variant-numeric: tabular-nums;
  color: var(--app-text);
}

.history-page__feedback-row {
  display: flex;
  align-items: center;
  gap: 8px;
}

.history-page__feedback-text {
  font-size: 13px;
  color: var(--app-text-secondary);
}
</style>
