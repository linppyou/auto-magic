<script setup lang="ts">
import { computed, ref } from 'vue'
import { ElButton, ElInput, ElPagination } from 'element-plus'
import { ChevronRight, ListChecks, RefreshCw, Search, TriangleAlert, X } from '@lucide/vue'
import { connections, stamp, type Device, type Task } from './api'
import { duration, problem, state, statuses, steps, workflows } from './tasks'
import { useList } from './useList'
import TaskDialog from './TaskDialog.vue'

const props = defineProps<{ initialDevice?: Pick<Device, 'device_id' | 'alias'> }>()
const device = ref(props.initialDevice)
const batch = ref('')
const status = ref('')
const query = ref('')
const term = ref('')
const selected = ref('')
const filtered = computed(() => Boolean(device.value || batch.value || status.value || term.value))
const { data, error, loading, refreshed, page, refresh } = useList<Task>(() => {
  const params = new URLSearchParams()
  if (device.value) params.set('device_id', device.value.device_id)
  if (batch.value) params.set('batch_id', batch.value)
  if (status.value === 'stalled') params.set('stalled', 'true')
  else if (status.value) params.set('status', status.value)
  if (term.value) params.set('q', term.value)
  return '/dashboard/tasks' + (params.size ? '?' + params : '')
}, { live: true })

function search() {
  term.value = query.value
  page.value = 1
}
function showBatch(id: string) {
  batch.value = id
  status.value = query.value = ''
  search()
}
function clear() {
  device.value = undefined
  showBatch('')
}
</script>

<template>
  <div class="page-heading">
    <div>
      <h1>任务记录<span v-if="data" class="count">{{ data.total }}</span></h1>
      <p v-if="refreshed">上次刷新 {{ stamp(refreshed) }} · 每 10 秒自动同步</p>
    </div>
    <ElButton :loading="loading" @click="refresh"><RefreshCw v-if="!loading" />刷新</ElButton>
  </div>
  <div v-if="error" class="warning" role="alert">
    <TriangleAlert /> {{ data ? '暂时无法刷新，已保留上次数据' : '任务加载失败' }} · {{ error }}
  </div>
  <section class="panel" aria-label="任务列表">
    <div class="toolbar">
      <div class="conditions">
        <select v-model="status" aria-label="任务状态" class="select-filter" @change="search">
          <option value="">全部任务状态</option>
          <option v-for="(label, value) in statuses" :key="value" :value="value">{{ label }}</option>
        </select>
        <button v-if="device" class="pill DRAFT" aria-label="清除设备筛选" :title="device.device_id" @click="device = undefined; page = 1">
          <span>{{ device.alias }}</span><X />
        </button>
        <button v-if="batch" class="pill DRAFT" aria-label="清除批次筛选" :title="batch" @click="batch = ''; page = 1">
          批次 {{ batch.slice(0, 8) }}<X />
        </button>
      </div>
      <form class="filters" @submit.prevent="search">
        <ElInput v-model.trim="query" maxlength="100" clearable aria-label="查询任务" placeholder="设备、成员、任务或批次编号"
          :prefix-icon="Search" @clear="query = ''; search()" />
        <ElButton native-type="submit">查询</ElButton>
        <button v-if="filtered" class="link" type="button" @click="clear">重置</button>
      </form>
    </div>
    <div v-if="data?.items.length" class="scroll-table">
      <table>
        <thead>
          <tr>
            <th>任务</th><th>批次 / 表格行</th><th>设备 / 成员</th><th>状态</th>
            <th>最近步骤</th><th>最近上报</th><th><span class="sr-only">操作</span></th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="item in data.items" :key="item.run_id">
            <td data-label="任务">
              <div class="identity"><span class="symbol"><ListChecks /></span>
                <div><b>{{ workflows[item.workflow_id] }}</b><small class="mono" :title="item.run_id">{{ item.run_id.slice(0, 8) }}</small></div>
              </div>
            </td>
            <td data-label="批次 / 表格行">
              <div>
                <button class="link mono" :title="'查看同批任务 ' + item.batch_id" @click="showBatch(item.batch_id)">{{ item.batch_id.slice(0, 8) }}</button>
                <small>第 {{ item.row_number }} 行</small>
              </div>
            </td>
            <td data-label="设备 / 成员"><div>{{ item.alias }}
              <small>{{ item.member }} · {{ connections[item.device_status] }}</small>
            </div></td>
            <td data-label="状态">
              <div><span class="pill" :class="state(item).style">{{ state(item).text }}</span>
                <small v-if="item.needs_check" class="FAILED">{{ item.workflow_id === 'ads-onboarding' ? '请核对原任务' : '环境需检查' }}</small>
              </div>
            </td>
            <td data-label="最近步骤"><div>
              {{ steps[item.failed_step ?? item.step] }}
              <small v-if="problem(item)" class="FAILED">{{ problem(item) }}</small>
            </div></td>
            <td data-label="最近上报"><div class="date">{{ stamp(item.received_at) }}
              <small v-if="item.step === 'finish' && duration(item.started_at, item.occurred_at)">
                总用时 {{ duration(item.started_at, item.occurred_at) }}
              </small>
            </div></td>
            <td><button class="link" @click="selected = item.run_id">查看步骤<ChevronRight /></button></td>
          </tr>
        </tbody>
      </table>
    </div>
    <div v-else class="empty" role="status">
      <ListChecks />
      <strong>{{ error ? '暂无数据' : loading ? '加载中…' : filtered ? '没有匹配的任务' : '暂无任务记录' }}</strong>
      <button v-if="filtered" class="link" @click="clear">清空筛选</button>
      <span v-else-if="!error && !loading">客户端登录后，已上报的任务和执行步骤会显示在这里</span>
    </div>
    <footer v-if="data && data.total > data.page_size" class="pagination">
      <ElPagination v-model:current-page="page" :page-size="data.page_size" :total="data.total"
        :pager-count="5" layout="prev, pager, next" />
    </footer>
  </section>
  <TaskDialog v-if="selected" :key="selected" :run-id="selected" :refreshing="loading" @close="selected = ''" />
</template>

<style scoped>
.conditions { display: flex; gap: 8px; align-items: center; flex-wrap: wrap }
.conditions button { min-height: 32px }
.conditions button span { max-width: 160px; text-overflow: ellipsis; overflow: hidden }
.filters .el-input:first-child { width: 272px }
.link.mono { padding: 0 }
@media (max-width: 760px) {
  .filters { grid-template-columns: 1fr auto auto }
  .filters .el-input:first-child { width: 100% }
}
</style>
