<script setup lang="ts">
import { ref } from 'vue'
import { ElButton, ElPagination } from 'element-plus'
import { PackageOpen, PackagePlus, TriangleAlert } from '@lucide/vue'
import ListHeader from './ListHeader.vue'
import { sizeLabel, stamp, systemLabel, type Release } from './api'
import { useList } from './useList'
import ReleaseDialog from './ReleaseDialog.vue'

const labels = { DRAFT: '草稿', ACTIVE: '全量发布', SUPERSEDED: '已替代' }
const { data, error, refreshed, loading, page, refresh } = useList<Release>(() => '/admin/releases')
const selected = ref<Release | 'new'>()
</script>

<template>
  <ListHeader title="版本管理" :count="data?.total" :loading="loading" :refreshed="refreshed" @refresh="refresh">
    <ElButton type="primary" @click="selected = 'new'"><PackagePlus />新建版本</ElButton>
  </ListHeader>
  <div v-if="error" class="warning" role="alert">
    <TriangleAlert /> {{ data ? '暂时无法刷新，已保留上次数据' : '版本加载失败' }} · {{ error }}
  </div>
  <section class="panel" aria-label="版本列表">
    <div v-if="data?.items.length" class="scroll-table">
      <table>
        <thead>
          <tr>
            <th>版本</th><th>渠道</th><th>发布状态</th><th>包大小</th>
            <th>创建人</th><th>发布时间</th><th><span class="sr-only">操作</span></th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="r in data.items" :key="r.id">
            <td data-label="版本"><div class="identity"><span class="symbol"><PackageOpen /></span>
              <div><b class="mono">{{ r.version }}</b><small>{{ systemLabel(r) }}</small></div>
            </div></td>
            <td data-label="渠道">{{ r.channel }}</td>
            <td data-label="发布状态"><span class="pill" :class="r.status">{{ labels[r.status] }}</span></td>
            <td data-label="包大小" class="date">{{ sizeLabel(r.size) }}</td>
            <td data-label="创建人">{{ r.created_by }}</td>
            <td data-label="发布时间" class="date">{{ stamp(r.published_at) }}</td>
            <td><button class="link" @click="selected = r">{{ r.status === 'DRAFT' ? '编辑与发布' : '查看详情' }}</button></td>
          </tr>
        </tbody>
      </table>
    </div>
    <div v-else role="status" class="empty">
      <PackageOpen />
      <strong>{{ error ? '暂无数据' : loading ? '加载中…' : '暂无版本' }}</strong>
      <span v-if="!error && !loading">新建版本，上传已签名的更新包和清单</span>
    </div>
    <footer v-if="data && data.total > data.page_size" class="pagination">
      <ElPagination v-model:current-page="page" :page-size="data.page_size" :total="data.total"
        :pager-count="5" layout="prev, pager, next" />
    </footer>
  </section>
  <ReleaseDialog v-if="selected" :release="selected" @close="selected = undefined" @changed="refresh" />
</template>
