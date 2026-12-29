<script setup lang="ts">
import { computed, ref } from 'vue'
import { ElButton, ElDialog, ElInput, ElPagination } from 'element-plus'
import { ChevronRight, Monitor, RefreshCw, Search, TriangleAlert } from '@lucide/vue'
import { connections as labels, stamp, systemLabel, type Device, type Runtime } from './api'
import { useList } from './useList'

const props = defineProps<{ releaseId?: string }>()
const emit = defineEmits<{ tasks: [device: Device] }>()
const activities = { RUNNING: '运行中', QUEUED: '排队中', BLOCKED: '等待资源', IDLE: '空闲' }
const reasons = { cpu: 'CPU 占用高', memory: '可用内存不足', unavailable: '资源采样失败' }
const stages = {
  PENDING: '待检查', DOWNLOADING: '下载中', WAITING_IDLE: '等待空闲',
  INSTALLING: '安装中', SUCCEEDED: '已成功', FAILED: '失败', ROLLED_BACK: '已回滚',
}
const statuses = [{ key: '', label: '全部' }, ...Object.entries(labels).map(([key, label]) => ({ key, label }))]
const query = ref('')
const version = ref('')
const status = ref('')
const activity = ref('')
const filters = ref({ q: '', version: '' })
const detailId = ref('')
const { data, error, loading, refreshed, page, refresh } = useList<Device>(() => {
  if (props.releaseId) return '/admin/releases/' + encodeURIComponent(props.releaseId) + '/devices'
  const params = new URLSearchParams()
  if (status.value) params.set('status', status.value)
  if (activity.value) params.set('activity', activity.value)
  if (filters.value.q) params.set('q', filters.value.q)
  if (filters.value.version) params.set('version', filters.value.version)
  return '/dashboard/devices' + (params.size ? '?' + params : '')
}, { live: true })

const detail = computed(() => data.value?.items.find(d => d.device_id === detailId.value))
const filtered = computed(() => Boolean(filters.value.q || filters.value.version || status.value || activity.value))
function search(nextStatus = status.value) {
  filters.value = { q: query.value, version: version.value }
  status.value = nextStatus
  if (nextStatus && nextStatus !== 'ONLINE') activity.value = ''
  page.value = 1
}
function clear() {
  query.value = version.value = activity.value = ''
  search('')
}
function cpu(r: Runtime) {
  return r.cpu_percent == null ? '未采集' : r.cpu_percent + '%'
}
function memory(r: Runtime) {
  if (r.available_mb == null) return '未采集'
  return r.available_mb < 1024 ? r.available_mb + ' MB' : (r.available_mb / 1024).toFixed(1) + ' GB'
}
function stage(d: Device) {
  return d.stage ?? (d.target_version ? 'PENDING' : null)
}
function unknown(d: Device) {
  const value = stage(d)
  return d.status !== 'ONLINE' && value && !['SUCCEEDED', 'FAILED', 'ROLLED_BACK'].includes(value)
}
function stageTitle(d: Device) {
  const value = stage(d)
  return value ? stages[value] : '—'
}
</script>

<template>
  <div class="page-heading" :class="{ compact: releaseId }">
    <div>
      <h1>{{ releaseId ? '目标设备' : '设备列表' }}<span v-if="data" class="count">{{ data.total }}</span></h1>
      <p v-if="refreshed">上次刷新 {{ stamp(refreshed) }} · 登录状态实时刷新 · 每 10 秒同步</p>
    </div>
    <ElButton :loading="loading" @click="refresh"><RefreshCw v-if="!loading" />刷新</ElButton>
  </div>

  <div v-if="error" class="warning" role="alert">
    <TriangleAlert /> {{ data ? '暂时无法刷新，已保留上次数据' : '设备加载失败' }} · {{ error }}
  </div>
  <section class="panel" aria-label="设备状态">
    <div v-if="!releaseId" class="toolbar">
      <div class="connection">
        <div class="segments" role="group" aria-label="连接状态">
          <button v-for="item in statuses" :key="item.key" :aria-pressed="status === item.key" @click="search(item.key)">
            <i v-if="item.key" class="dot" :class="item.key"></i>{{ item.label }}
          </button>
        </div>
        <select v-model="activity" class="select-filter" aria-label="任务调度状态" @change="search(activity ? 'ONLINE' : status)">
          <option value="">全部调度状态</option>
          <option v-for="(name, value) in activities" :key="value" :value="value">{{ name }}</option>
        </select>
      </div>
      <form class="filters" @submit.prevent="search()">
        <ElInput v-model.trim="query" maxlength="100" clearable aria-label="设备或成员" placeholder="搜索设备或当前账号" :prefix-icon="Search" @clear="query = ''; search()" />
        <ElInput v-model.trim="version" maxlength="29" clearable aria-label="实际版本" placeholder="实际版本"
          title="请填写三段版本号，例如 1.0.0" pattern="(0|[1-9][0-9]{0,8})([.](0|[1-9][0-9]{0,8})){2}" @clear="version = ''; search()" />
        <ElButton native-type="submit">查询</ElButton>
        <button v-if="filtered" type="button" class="link" @click="clear">重置</button>
      </form>
    </div>
    <div v-if="data?.items.length" class="scroll-table">
      <table class="device-table">
        <thead>
          <tr>
            <th>设备</th><th>当前账号</th><th>连接状态</th>
            <template v-if="!releaseId"><th>任务调度</th><th>CPU / 可用内存</th></template>
            <th>实际版本</th><th v-if="releaseId">目标版本</th>
            <th>更新阶段</th><th>最后心跳</th><th><span class="sr-only">操作</span></th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="d in data.items" :key="d.device_id">
            <td data-label="设备"><div class="identity"><span class="symbol"><Monitor /></span>
              <div><b>{{ d.alias }}</b><small>{{ systemLabel(d) }}</small></div>
            </div></td>
            <td data-label="当前账号">{{ d.member ?? '未登录' }}</td>
            <td data-label="连接状态"><span class="pill" :class="d.status"><i class="dot"></i>{{ labels[d.status] }}</span></td>
            <template v-if="!releaseId">
              <td data-label="任务调度">
                <div v-if="d.status === 'ONLINE' && d.runtime && d.activity" class="metrics">
                  <b :class="d.activity">{{ activities[d.activity] }}</b>
                  <small v-if="d.runtime.blocked_reason">{{ reasons[d.runtime.blocked_reason] }}</small>
                  <small>运行 {{ d.runtime.running }} · 排队 {{ d.runtime.queued }}</small>
                </div>
                <span v-else class="date">{{ d.status === 'ONLINE' ? '未上报' : '—' }}</span>
              </td>
              <td data-label="CPU / 可用内存">
                <div v-if="d.status === 'ONLINE' && d.runtime" class="metrics">
                  {{ cpu(d.runtime) }}<small>{{ memory(d.runtime) }}</small>
                </div>
                <span v-else class="date">—</span>
              </td>
            </template>
            <td data-label="实际版本"><div class="mono">{{ d.app_version ?? '未知' }}
              <small v-if="!releaseId && d.target_version">目标 {{ d.target_version }}</small>
            </div></td>
            <td v-if="releaseId" data-label="目标版本" class="mono">{{ d.target_version ?? '—' }}</td>
            <td data-label="更新阶段"><div>
              <span v-if="unknown(d)">结果未知</span>
              <span v-else :class="stage(d)">{{ stageTitle(d) }}</span>
              <small v-if="unknown(d)">最近进度 · {{ stageTitle(d) }}</small>
              <small v-if="d.error_code" class="FAILED">{{ d.error_code }}</small>
            </div></td>
            <td data-label="最后心跳" class="date">{{ stamp(d.last_seen_at) }}</td>
            <td><div class="device-actions">
              <button v-if="!releaseId" class="link" @click="emit('tasks', d)">任务</button>
              <button class="link" @click="detailId = d.device_id">详情<ChevronRight /></button>
            </div></td>
          </tr>
        </tbody>
      </table>
    </div>
    <div v-else class="empty" role="status">
      <Monitor />
      <strong>{{ error ? '暂无数据' : loading ? '加载中…' : filtered ? '没有匹配的设备' : releaseId ? '暂无目标设备' : '暂无设备' }}</strong>
      <button v-if="filtered" class="link" @click="clear">清空筛选</button>
      <span v-else-if="!releaseId && !loading && !error">使用账号和密码登录客户端后，可在这里查看设备状态</span>
    </div>
    <footer v-if="data && data.total > data.page_size" class="pagination">
      <ElPagination v-model:current-page="page" :page-size="data.page_size" :total="data.total"
        :pager-count="5" layout="prev, pager, next" />
    </footer>
  </section>

  <ElDialog :model-value="!!detail" title="设备详情" width="480px" append-to-body align-center @close="detailId = ''">
    <div v-if="detail">
      <div class="identity"><span class="symbol"><Monitor /></span>
        <div><b>{{ detail.alias }}</b><small class="mono">{{ detail.device_id }}</small></div>
      </div>
      <dl class="facts">
        <dt>当前账号</dt><dd>{{ detail.member ?? '未登录' }}</dd>
        <dt>平台</dt><dd>{{ systemLabel(detail) }}</dd>
        <dt>连接状态</dt><dd>{{ labels[detail.status] }}</dd>
        <dt>最后心跳</dt><dd>{{ stamp(detail.last_seen_at) }}</dd>
        <template v-if="!releaseId && detail.status === 'ONLINE'">
          <template v-if="detail.runtime && detail.activity">
            <dt>任务调度</dt><dd>{{ activities[detail.activity] }}
              <span v-if="detail.runtime.blocked_reason"> · {{ reasons[detail.runtime.blocked_reason] }}</span>
            </dd>
            <dt>并发与队列</dt><dd>运行 {{ detail.runtime.running }} · 上限 {{ detail.runtime.max_concurrency }} · 排队 {{ detail.runtime.queued }}</dd>
            <dt>CPU 占用</dt><dd>{{ cpu(detail.runtime) }}</dd>
            <dt>可用内存</dt><dd>{{ memory(detail.runtime) }}</dd>
          </template>
          <template v-else><dt>任务调度</dt><dd>客户端未上报任务与资源信息</dd></template>
        </template>
        <dt>实际版本</dt><dd>{{ detail.app_version ?? '未知' }}</dd>
        <dt>目标版本</dt><dd>{{ detail.target_version ?? '—' }}</dd>
        <dt>更新器版本</dt><dd>{{ detail.updater_version ?? '未知' }}</dd>
        <dt>更新阶段</dt><dd>{{ unknown(detail) ? '结果未知，最近进度为' : '' }}{{ stageTitle(detail) }}</dd>
        <dt>最近错误</dt><dd>{{ detail.error_code ?? '—' }}</dd>
      </dl>
      <div v-if="!releaseId" class="dialog-actions">
        <ElButton @click="emit('tasks', detail)">查看该设备的任务记录<ChevronRight /></ElButton>
      </div>
    </div>
  </ElDialog>
</template>

<style scoped>
.connection, .device-actions { display: flex; align-items: center; gap: 14px }
.connection { flex-wrap: wrap }
.device-actions { justify-content: flex-end }
.metrics { font-variant-numeric: tabular-nums; white-space: nowrap }
.metrics b { font-weight: 550 }
.RUNNING { color: var(--blue) }
.BLOCKED { color: #a25012 }
.IDLE { color: var(--muted) }
@media (max-width: 760px) {
  .connection { width: 100%; gap: 10px }
  .select-filter { width: 100% }
  .metrics small { display: inline; margin-left: 6px }
  .metrics { white-space: normal }
}
</style>
