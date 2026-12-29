<script setup lang="ts">
import { computed, onMounted, ref, shallowRef, watch } from 'vue'
import { ElButton, ElDialog } from 'element-plus'
import { RefreshCw, TriangleAlert } from '@lucide/vue'
import { api, ApiError, connections, messageOf, stamp, type TaskDetail } from './api'
import { problem, state, statuses, stepDuration, steps, workflows } from './tasks'

const props = defineProps<{ runId: string; refreshing: boolean }>()
const emit = defineEmits<{ close: [] }>()
const open = ref(true)
const task = shallowRef<TaskDetail>()
const loading = ref(false)
const error = ref('')
const notices = computed(() => {
  const current = task.value
  if (!current) return []
  const messages = []
  const issue = problem(current)
  if (issue) messages.push(issue + (current.error_code ? ' (' + current.error_code + ')' : ''))
  if (current.needs_check) messages.push(current.workflow_id === 'ads-onboarding'
    ? '请在客户端核对原账号及执行结果' : '环境需检查，请在客户端确认是否已关闭')
  if (current.device_status !== 'ONLINE' && current.step !== 'finish') {
    messages.push('设备未在线，最后上报为' + statuses[current.status] + '，当前进度待同步')
  }
  const missing = current.sequence - current.events.length
  if (missing > 0) messages.push('尚有 ' + missing + ' 条记录未收到')
  return messages
})

async function load() {
  if (loading.value || !open.value) return
  loading.value = true
  try {
    task.value = await api<TaskDetail>('/dashboard/tasks/' + encodeURIComponent(props.runId))
    error.value = ''
  } catch (e) {
    if (e instanceof ApiError && [403, 404].includes(e.status)) task.value = undefined
    error.value = messageOf(e)
  } finally {
    loading.value = false
  }
}
// Keep following the selected run even if a status change removes it from the filtered list.
onMounted(load)
watch(() => props.refreshing, loadingList => { if (!loadingList) void load() })
</script>

<template>
  <ElDialog v-model="open" title="执行步骤" width="580px" body-class="task-detail" append-to-body align-center @closed="emit('close')">
    <div v-if="error" class="warning" role="alert">
      <TriangleAlert />{{ task ? '刷新失败，已保留上次记录' : '步骤加载失败' }} · {{ error }}
    </div>
    <p v-if="!task && !error" role="status">正在获取执行步骤…</p>
    <template v-if="task">
      <div class="release-summary">
        <strong>{{ workflows[task.workflow_id] }} · {{ task.version }}</strong>
        <span class="pill" :class="state(task).style">{{ state(task).text }}</span>
      </div>
      <dl class="facts">
        <dt>设备与成员</dt><dd><span class="device-alias" :title="task.alias">{{ task.alias }}</span>（{{ connections[task.device_status] }}） · {{ task.member }}</dd>
        <dt>任务编号</dt><dd class="mono">{{ task.run_id }}</dd>
        <dt>批次编号</dt><dd><span class="mono">{{ task.batch_id }}</span> · 第 {{ task.row_number }} 行</dd>
        <dt>最近上报</dt><dd>{{ stamp(task.received_at) }}</dd>
        <dt>{{ task.failed_step ? '异常步骤' : '最近步骤' }}</dt><dd>{{ steps[task.failed_step ?? task.step] }}</dd>
      </dl>
      <div v-if="notices.length" class="warning">
        <TriangleAlert />
        <div><div v-for="notice in notices" :key="notice">{{ notice }}</div></div>
      </div>
      <ol class="timeline" aria-label="执行时间线" tabindex="0">
        <li v-for="(event, index) in task.events" :key="event.sequence" :class="{
          problem: event.step === task.failed_step, latest: event.sequence === task.sequence,
        }">
          <span class="marker">{{ event.sequence }}</span>
          <div>
            <b>{{ steps[event.step] }}</b>
            <small :title="'服务端接收于 ' + stamp(event.received_at)">{{ stamp(event.occurred_at) }}</small>
          </div>
          <span class="elapsed">{{ event.step === 'finish' ? statuses[event.status] : stepDuration(event, task.events[index + 1]) }}</span>
        </li>
      </ol>
    </template>
    <div class="dialog-actions">
      <small v-if="task">步骤时间来自客户端，按上报序号排列</small>
      <ElButton :loading="loading" @click="load"><RefreshCw v-if="!loading" />刷新步骤</ElButton>
    </div>
  </ElDialog>
</template>

<style scoped>
:global(.task-detail) { max-height: calc(100dvh - 130px); display: flex; flex-direction: column; overflow: auto }
.facts { margin-block: 14px; padding-top: 14px; row-gap: 6px }
.mono { font-size: 13px; user-select: all }
.warning { line-height: 1.6 }
.timeline { list-style: none; padding: 0; margin: 0; min-height: 112px; overflow: auto; border-block: 1px solid var(--line) }
.timeline li { position: relative; display: flex; align-items: center; gap: 12px; padding: 6px 4px }
.timeline li div { display: grid; grid-template-columns: 110px 1fr; align-items: center }
.timeline small { margin: 0 }
.timeline li:not(:last-child)::before { content: ''; position: absolute; left: 17px; height: 100%; top: 50%; border-left: 1px solid #d3dcee }
.marker { z-index: 1; display: grid; place-items: center; background: #f0f3f8; color: #455e93; font-size: 12px; border-radius: 50%;
  min-width: 26px; height: 26px; box-shadow: 0 0 0 4px white }
.latest .marker { color: white; background: var(--blue) }
.problem .marker { color: white; background: #b22d38 }
.problem b { color: #b22d38 }
.elapsed { margin-left: auto; text-align: right; font-size: 13px; color: var(--muted) }
.dialog-actions { margin-top: 14px }
.dialog-actions .el-button { margin-left: auto }
@media (max-width: 500px) {
  .timeline li { gap: 8px }
  .timeline li div { display: block }
  .facts { grid-template-columns: 76px minmax(0, 1fr) }
  .device-alias { display: block; white-space: nowrap; text-overflow: ellipsis; overflow: hidden }
  .timeline small { font-size: 11px }
}
</style>
