<template>
  <div class="page-container">
    <div class="content-card">
      <div class="toolbar-row">
        <el-input
          class="search-input"
          placeholder="请输入商品名称或类目查询"
          v-model="params.keywords"
          clearable
          @keyup.enter="handleSearch"
          @clear="handleSearch"
        />
        <el-button type="primary" :icon="Search" @click="handleSearch">查询</el-button>
      </div>

      <el-table
        :header-cell-style="tableHeaderStyle"
        :data="tableData"
        style="width: 100%"
        v-loading="loading"
        @row-click="openDetail"
      >
        <el-table-column prop="name" label="名称" min-width="150" />
        <el-table-column prop="category" label="类目" width="90" />
        <el-table-column prop="price" label="售价" width="110">
          <template #default="{ row }">
            <span class="money-text">￥{{ row.price }}</span>
          </template>
        </el-table-column>
        <el-table-column prop="stock" label="库存" width="80" />
        <el-table-column prop="shelf_status" label="上下架" width="100">
          <template #default="{ row }">
            <el-tag
              size="small"
              effect="light"
              round
              :type="row.shelf_status === 'on_sale' ? 'success' : 'info'"
            >
              {{ row.shelf_status === 'on_sale' ? '在售' : '已下架' }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="review_status" label="复核状态" width="120">
          <template #default="{ row }">
            <el-tag
              size="small"
              effect="light"
              round
              :type="row.review_status === 'normal' ? 'info' : 'warning'"
            >
              {{ row.review_status === 'normal' ? '正常' : '待人工复核' }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column
          prop="description"
          label="描述"
          min-width="220"
          show-overflow-tooltip
        />
        <el-table-column prop="create_time" label="创建时间" width="170">
          <template #default="{ row }">
            <span class="time-text">{{ row.create_time }}</span>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="80" fixed="right">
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

    <!-- 商品详情抽屉：基础与评价/订单为共享数据，诊断报告与预警严格按当前登录用户隔离 -->
    <el-drawer v-model="drawerVisible" title="商品详情" size="min(560px, 100vw)">
      <div v-loading="detailLoading">
        <template v-if="detail">
          <div class="detail-section">
            <div class="detail-title">{{ detail.product.name }}</div>
            <div class="detail-meta">
              类目：{{ detail.product.category }} · 售价：￥{{ detail.product.price }} · 库存：{{
                detail.product.stock
              }}
              ·
              {{ detail.product.review_status === 'normal' ? '复核正常' : '待人工复核' }}
            </div>
            <p class="detail-desc">{{ detail.product.description }}</p>
          </div>

          <div class="detail-section">
            <div class="detail-subhead">
              口碑统计（共 {{ detail.review_summary.review_count }} 条 · 均分
              {{ detail.review_summary.avg_rating }} · 差评 {{ detail.review_summary.bad_count }}）
            </div>
            <div class="rating-bars">
              <div
                v-for="bucket in detail.review_summary.rating_distribution"
                :key="bucket.rating"
                class="rating-bar"
              >
                <span>{{ bucket.rating }} 星</span>
                <div class="rating-bar__track">
                  <span
                    class="rating-bar__fill"
                    :style="{
                      width: detail.review_summary.review_count
                        ? `${Math.round((bucket.count / detail.review_summary.review_count) * 100)}%`
                        : '0%'
                    }"
                  />
                </div>
                <span>{{ bucket.count }}</span>
              </div>
            </div>
            <ul v-if="detail.recent_reviews.length" class="mini-list">
              <li v-for="review in detail.recent_reviews" :key="review.id" class="mini-item">
                <el-tag
                  size="small"
                  effect="light"
                  :type="review.rating <= 2 ? 'danger' : review.rating >= 4 ? 'success' : 'warning'"
                >
                  {{ review.rating }} 星
                </el-tag>
                <span class="mini-item__text">{{ review.content }}</span>
              </li>
            </ul>
            <p v-else class="detail-empty">暂无买家评价</p>
          </div>

          <div class="detail-section">
            <div class="detail-subhead">
              订单汇总（累计 {{ detail.order_summary.order_count }} 笔 · 有效成交 ￥{{
                detail.order_summary.total_amount
              }}）
            </div>
            <ul v-if="detail.recent_orders.length" class="mini-list">
              <li v-for="order in detail.recent_orders" :key="order.id" class="mini-item">
                <span>{{ order.order_no }}</span>
                <span>{{ order.buyer_name }}</span>
                <span class="money-text">￥{{ order.amount }}</span>
                <span class="detail-time">{{ order.create_time }}</span>
              </li>
            </ul>
            <p v-else class="detail-empty">暂无关联订单</p>
          </div>

          <div class="detail-section">
            <div class="detail-subhead">本人关联诊断报告（近 3 条）</div>
            <ul v-if="detail.reports.length" class="mini-list">
              <li v-for="report in detail.reports" :key="report.id" class="mini-item">
                <el-tag
                  size="small"
                  effect="light"
                  :type="report.risk_level === 'high' ? 'danger' : 'success'"
                >
                  {{ report.risk_level === 'high' ? '高风险' : '低风险' }}
                </el-tag>
                <span class="mini-item__text">{{ report.summary }}</span>
              </li>
            </ul>
            <p v-else class="detail-empty">当前账号暂无该商品诊断报告</p>
          </div>

          <div class="detail-section">
            <div class="detail-subhead">本人关联预警通知（近 3 条）</div>
            <ul v-if="detail.alerts.length" class="mini-list">
              <li v-for="alert in detail.alerts" :key="alert.id" class="mini-item">
                <el-tag
                  size="small"
                  effect="light"
                  :type="alert.level === 'critical' ? 'danger' : 'warning'"
                >
                  {{ alert.level === 'critical' ? '严重' : '提醒' }}
                </el-tag>
                <span class="mini-item__text">{{ alert.content }}</span>
              </li>
            </ul>
            <p v-else class="detail-empty">当前账号暂无该商品预警</p>
          </div>
        </template>
      </div>
    </el-drawer>
  </div>
</template>

<script setup>
defineOptions({ name: 'ProductList' })
import { onMounted, reactive, ref } from 'vue'
import { Search } from '@element-plus/icons-vue'
import { getProductDetail, getProductPageList } from '@/api/ecommerce'

const tableHeaderStyle = {
  backgroundColor: '#f8fafc',
  color: '#475569',
  fontWeight: 600
}

const params = reactive({
  page: 1,
  pageSize: 10,
  keywords: ''
})
const loading = ref(false)
const tableData = ref([])
const total = ref(0)

const drawerVisible = ref(false)
const detailLoading = ref(false)
const detail = ref(null)

let latestListReq = 0
let latestDetailReq = 0

// 搜索与翻页共用请求序号，丢弃迟到响应避免旧结果覆盖新查询。
const load = async () => {
  const reqId = ++latestListReq
  loading.value = true
  try {
    const res = await getProductPageList({
      page: params.page,
      page_size: params.pageSize,
      keywords: params.keywords
    })
    if (reqId !== latestListReq) return
    if (res.code === 200) {
      tableData.value = res.data?.list || []
      total.value = res.data?.total || 0
    }
  } catch {
    // 错误已由全局拦截器提示，保留现有列表。
  } finally {
    if (reqId === latestListReq) loading.value = false
  }
}

const handleSearch = () => {
  params.page = 1
  load()
}

const openDetail = async (row) => {
  if (!row?.id) return
  const reqId = ++latestDetailReq
  detail.value = null
  drawerVisible.value = true
  detailLoading.value = true
  try {
    const res = await getProductDetail(row.id)
    if (reqId !== latestDetailReq) return
    if (res.code === 200) {
      detail.value = res.data
    } else {
      detail.value = null
      drawerVisible.value = false
    }
  } catch {
    if (reqId === latestDetailReq) {
      detail.value = null
      drawerVisible.value = false
    }
  } finally {
    if (reqId === latestDetailReq) detailLoading.value = false
  }
}

onMounted(load)
</script>

<style scoped>
.money-text {
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

.detail-section {
  padding-bottom: 14px;
  margin-bottom: 14px;
  border-bottom: 1px solid var(--app-border);
}

.detail-section:last-child {
  border-bottom: none;
  margin-bottom: 0;
}

.detail-title {
  font-size: 16px;
  font-weight: 600;
  color: var(--app-text);
}

.detail-meta {
  margin-top: 6px;
  font-size: 12px;
  color: var(--app-text-secondary);
}

.detail-desc {
  margin-top: 8px;
  font-size: 13px;
  line-height: 1.6;
  color: var(--app-text);
}

.detail-subhead {
  font-size: 13px;
  font-weight: 600;
  color: var(--app-text);
  margin-bottom: 8px;
}

.rating-bars {
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin-bottom: 10px;
}

.rating-bar {
  display: grid;
  grid-template-columns: 36px 1fr 24px;
  align-items: center;
  gap: 8px;
  font-size: 12px;
  color: var(--app-text-secondary);
}

.rating-bar__track {
  height: 6px;
  border-radius: 999px;
  background: #f1f5f9;
  overflow: hidden;
}

.rating-bar__fill {
  display: block;
  height: 100%;
  background: #2563eb;
}

.mini-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.mini-item {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  font-size: 13px;
  line-height: 1.5;
  color: var(--app-text);
}

.mini-item__text {
  flex: 1;
  min-width: 0;
  word-break: break-word;
}

.detail-time {
  margin-left: auto;
  font-size: 12px;
  color: var(--app-text-secondary);
  white-space: nowrap;
}

.detail-empty {
  font-size: 12px;
  color: var(--app-text-secondary);
}
</style>
