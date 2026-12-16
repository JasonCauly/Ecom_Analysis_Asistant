<template>
  <div class="page-container">
    <div class="content-card">
      <div class="toolbar-row">
        <el-input
          class="search-input"
          placeholder="请输入评价内容或商品名称查询"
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
      >
        <el-table-column prop="product_name" label="商品名" min-width="160" />
        <el-table-column prop="rating" label="评分" width="100">
          <template #default="{ row }">
            <el-tag size="small" effect="light" round :type="ratingType(row.rating)">
              {{ row.rating }} 星
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column
          prop="content"
          label="评价内容"
          min-width="280"
          show-overflow-tooltip
        />
        <el-table-column prop="img" label="晒图" width="100">
          <template #default="{ row }">
            <el-image
              v-if="row.img"
              class="review-img"
              :src="row.img"
              :preview-src-list="[row.img]"
              preview-teleported
              hide-on-click-modal
              fit="cover"
            >
              <template #error>
                <div class="review-img__error">缺图</div>
              </template>
            </el-image>
            <span v-else class="muted">无</span>
          </template>
        </el-table-column>
        <el-table-column prop="create_time" label="评价时间" width="170">
          <template #default="{ row }">
            <span class="time-text">{{ row.create_time }}</span>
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
  </div>
</template>

<script setup>
defineOptions({ name: 'ReviewList' })
import { onMounted, reactive, ref } from 'vue'
import { Search } from '@element-plus/icons-vue'
import { getReviewPageList } from '@/api/ecommerce'

const tableHeaderStyle = {
  backgroundColor: '#f8fafc',
  color: '#475569',
  fontWeight: 600
}

// 1-2 星视为差评，用红色标出
const ratingType = (rating) => {
  if (rating <= 2) return 'danger'
  if (rating === 3) return 'warning'
  return 'success'
}

const params = reactive({
  page: 1,
  pageSize: 10,
  keywords: ''
})
const loading = ref(false)
const tableData = ref([])
const total = ref(0)

let latestListReq = 0

// 搜索与翻页共用请求序号，丢弃过期响应防止列表抖动错乱。
const load = async () => {
  const reqId = ++latestListReq
  loading.value = true
  try {
    const res = await getReviewPageList({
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

onMounted(load)
</script>

<style scoped>
.muted {
  color: var(--app-text-secondary);
  font-size: 13px;
}

.review-img {
  width: 44px;
  height: 44px;
  border-radius: var(--app-radius-sm);
  cursor: pointer;
}

.review-img__error {
  width: 44px;
  height: 44px;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 11px;
  color: var(--app-text-secondary);
  background: #f1f5f9;
  border-radius: var(--app-radius-sm);
}
</style>
