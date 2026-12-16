<template>
  <div class="page-container">
    <div class="content-card">
      <div class="toolbar-row">
        <el-input
          class="search-input"
          placeholder="请输入订单号,买家或商品名称查询"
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
        <el-table-column prop="order_no" label="订单号" width="150" />
        <el-table-column prop="product_name" label="商品名" min-width="160" />
        <el-table-column prop="buyer_name" label="买家" width="100" />
        <el-table-column prop="quantity" label="数量" width="80" />
        <el-table-column prop="amount" label="实付" width="110">
          <template #default="{ row }">
            <span class="money-text">￥{{ row.amount }}</span>
          </template>
        </el-table-column>
        <el-table-column prop="status" label="状态" width="100">
          <template #default="{ row }">
            <el-tag size="small" effect="light" round :type="statusType(row.status)">
              {{ statusText(row.status) }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="create_time" label="下单时间" width="170">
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

    <el-drawer v-model="drawerVisible" title="订单详情" size="min(480px, 100vw)">
      <div v-loading="detailLoading">
        <template v-if="detail">
          <div class="order-section">
            <div class="order-title">{{ detail.order.order_no }}</div>
            <el-descriptions :column="1" border size="small" style="margin-top: 10px">
              <el-descriptions-item label="商品名称">{{ detail.order.product_name }}</el-descriptions-item>
              <el-descriptions-item label="买家昵称">{{ detail.order.buyer_name }}</el-descriptions-item>
              <el-descriptions-item label="购买数量">{{ detail.order.quantity }}</el-descriptions-item>
              <el-descriptions-item label="实付金额">￥{{ detail.order.amount }}</el-descriptions-item>
              <el-descriptions-item label="订单状态">
                <el-tag size="small" effect="light" round :type="statusType(detail.order.status)">
                  {{ statusText(detail.order.status) }}
                </el-tag>
              </el-descriptions-item>
              <el-descriptions-item label="下单时间">{{ detail.order.create_time }}</el-descriptions-item>
            </el-descriptions>
          </div>

          <div class="order-section">
            <div class="order-subhead">关联买家评价</div>
            <div v-if="detail.review" class="review-box">
              <div class="review-box__head">
                <el-tag
                  size="small"
                  effect="light"
                  :type="detail.review.rating <= 2 ? 'danger' : detail.review.rating >= 4 ? 'success' : 'warning'"
                >
                  {{ detail.review.rating }} 星
                </el-tag>
                <span class="review-box__time">{{ detail.review.create_time }}</span>
              </div>
              <p class="review-box__content">{{ detail.review.content }}</p>
              <el-image
                v-if="detail.review.img"
                class="review-box__img"
                :src="detail.review.img"
                :preview-src-list="[detail.review.img]"
                preview-teleported
                fit="cover"
              />
            </div>
            <el-empty v-else description="该订单暂无关联评价" :image-size="56" />
          </div>
        </template>
      </div>
    </el-drawer>
  </div>
</template>

<script setup>
defineOptions({ name: 'OrderList' })
import { onMounted, reactive, ref } from 'vue'
import { Search } from '@element-plus/icons-vue'
import { getOrderDetail, getOrderPageList } from '@/api/ecommerce'

const tableHeaderStyle = {
  backgroundColor: '#f8fafc',
  color: '#475569',
  fontWeight: 600
}

const STATUS_TEXT = {
  paid: '已支付',
  shipped: '已发货',
  completed: '已完成',
  cancelled: '已取消'
}
const STATUS_TYPE = {
  paid: 'warning',
  shipped: 'primary',
  completed: 'success',
  cancelled: 'info'
}

const statusText = (status) => STATUS_TEXT[status] || status
const statusType = (status) => STATUS_TYPE[status] || 'info'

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

const load = async () => {
  const reqId = ++latestListReq
  loading.value = true
  try {
    const res = await getOrderPageList({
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
    // 失败已由拦截器提示。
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
    const res = await getOrderDetail(row.id)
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

.order-section {
  margin-bottom: 18px;
}

.order-title {
  font-size: 16px;
  font-weight: 600;
  color: var(--app-text);
}

.order-subhead {
  font-size: 13px;
  font-weight: 600;
  color: var(--app-text);
  margin-bottom: 8px;
}

.review-box {
  padding: 12px;
  border: 1px solid var(--app-border);
  border-radius: var(--app-radius-sm);
  background: #f8fafc;
}

.review-box__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 8px;
}

.review-box__time {
  font-size: 12px;
  color: var(--app-text-secondary);
}

.review-box__content {
  font-size: 13px;
  line-height: 1.6;
  color: var(--app-text);
}

.review-box__img {
  margin-top: 8px;
  width: 68px;
  height: 68px;
  border-radius: 6px;
}
</style>
