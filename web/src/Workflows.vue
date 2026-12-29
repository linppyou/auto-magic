<script setup lang="ts">
import { computed, ref, shallowRef } from 'vue'
import { ElButton, ElDialog, ElInput, ElMessage, ElPagination } from 'element-plus'
import { FileUp, RefreshCw, TriangleAlert, Workflow } from '@lucide/vue'
import { api, messageOf, stamp, type Page } from './api'
import { useList } from './useList'

type Version = {
  workflow_id: 'ads-onboarding'
  version: string
  digest: string
  published_by: string
  published_at: string
}
interface Catalog extends Page<Version> { current_version: string | null; revision: number }
const { data, error, page, loading, refresh } = useList<Version, Catalog>(() => '/admin/workflows')
const selected = shallowRef<Version | 'new'>()
const version = ref('')
const busy = ref(false)
const problem = ref('')
const graph = shallowRef<ReturnType<typeof releaseGraph>>()
const fileName = ref('')
const revision = ref(0)
const interval = computed(() => graph.value?.nodes.find(node => node.label === 'ads-review')?.data.intervalSeconds)
const labels = ['trigger', 'ads-target', 'ads-business', 'ads-settings', 'ads-billing', 'ads-verification', 'ads-review']

// Only pass the executable topology and its fixed, public settings to the server.
function releaseGraph(value: unknown) {
  const invalid = () => new Error('请使用管理员编辑器导出的 Google Ads 开户工作流。')
  if (typeof value !== 'object' || !value) throw invalid()
  const source = 'drawflow' in value ? value.drawflow : value
  if (!source || typeof source !== 'object' || !('nodes' in source) || !('edges' in source)
      || !Array.isArray(source.nodes) || !Array.isArray(source.edges)
      || source.nodes.length !== labels.length || source.edges.length !== labels.length - 1) throw invalid()
  const rawNodes = source.nodes
  const rawEdges = source.edges
  const nodes = labels.map(label => {
    const node = rawNodes.find(item => item?.label === label)
    if (typeof node?.id !== 'string' || !/^[a-zA-Z0-9_-]{1,80}$/.test(node.id) || node.data?.disableBlock) throw invalid()
    const data: { type?: string; intervalSeconds?: number } = {}
    if (label === 'trigger') {
      if (node.data?.type !== 'manual' || node.data?.parameters?.length) throw invalid()
      data.type = 'manual'
    } else if (label === 'ads-review') {
      const seconds = node.data?.intervalSeconds ?? 15
      if (!Number.isInteger(seconds) || seconds < 10 || seconds > 60) throw invalid()
      data.intervalSeconds = seconds
    }
    return { id: node.id as string, label, data }
  })
  if (new Set(nodes.map(n => n.id)).size !== nodes.length) throw invalid()
  const edges = nodes.slice(1).map(({ id: target }, i) => {
    const from = nodes[i].id
    const link = { source: from, target, sourceHandle: from + '-output-1', targetHandle: target + '-input-1' }
    if (!rawEdges.some(edge => Object.entries(link).every(([key, expected]) => edge?.[key] === expected))) throw invalid()
    return link
  })
  return { nodes, edges }
}

function show(choice: Version | 'new') {
  if (!data.value) return
  selected.value = choice
  version.value = choice === 'new' ? '' : choice.version
  revision.value = data.value.revision
  graph.value = undefined
  fileName.value = ''
  problem.value = ''
}

async function chooseFile(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  graph.value = undefined
  problem.value = ''
  fileName.value = ''
  if (!file) return
  input.value = ''
  if (file.size > 1024 * 1024) {
    problem.value = '工作流文件不得超过 1 MiB。'
    return
  }
  try {
    const definition = releaseGraph(JSON.parse(await file.text()))
    if (selected.value !== 'new') return
    graph.value = definition
    fileName.value = file.name
  } catch {
    problem.value = '请检查文件格式、手动触发器和六个开户节点的连线。'
  }
}

async function save() {
  if (!selected.value || busy.value) return
  const publishing = selected.value === 'new'
  if (publishing && (!graph.value || !/^(0|[1-9]\d{0,8})(\.(0|[1-9]\d{0,8})){2}$/.test(version.value))) {
    problem.value = '请选择工作流并填写三段式版本号，例如 1.0.0。'
    return
  }
  problem.value = ''
  busy.value = true
  try {
    const path = publishing ? 'publish' : encodeURIComponent(version.value) + '/activate'
    await api('/admin/workflows/ads-onboarding/' + path, 'POST', {
      expected_revision: revision.value,
      ...(publishing ? { version: version.value, graph: graph.value } : {}),
    })
    ElMessage.success('已设为默认工作流，成员客户端将在同步后用于新任务。')
    selected.value = undefined
    page.value = 1
    await refresh()
  } catch (e) {
    problem.value = messageOf(e)
    await refresh()
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <div class="page-heading">
    <div>
      <h1>工作流管理</h1>
      <p>发布后全体成员自动同步，已开始的任务继续使用原版本。</p>
    </div>
    <div class="actions">
      <ElButton :loading="loading" @click="refresh"><RefreshCw v-if="!loading" />刷新</ElButton>
      <ElButton type="primary" :disabled="!data" @click="show('new')"><FileUp />发布工作流</ElButton>
    </div>
  </div>
  <div v-if="error" class="warning" role="alert"><TriangleAlert />{{ error }}</div>
  <section class="panel" aria-label="Google Ads 开户与验证">
    <div class="toolbar flow-name">
      <div class="identity"><span class="symbol"><Workflow /></span>
        <div><b>Google Ads 开户与验证</b><small>首次开户、接续开户、仅检查状态</small></div>
      </div>
      <span v-if="data?.current_version" class="pill ACTIVE">当前版本 {{ data.current_version }}</span>
    </div>
    <div v-if="data?.items.length" class="scroll-table">
      <table>
        <thead><tr><th>工作流版本</th><th>内容摘要</th><th>发布人</th><th>发布时间</th><th>操作</th></tr></thead>
        <tbody>
          <tr v-for="item in data.items" :key="item.version">
            <td data-label="版本"><b class="mono">{{ item.version }}</b></td>
            <td data-label="内容摘要"><span class="mono" :title="item.digest">{{ item.digest.slice(0, 16) }}</span></td>
            <td data-label="发布人">{{ item.published_by }}</td>
            <td data-label="发布时间" class="date">{{ stamp(item.published_at) }}</td>
            <td>
              <span v-if="item.version === data.current_version" class="pill ACTIVE">默认版本</span>
              <button v-else class="link" @click="show(item)">设为默认</button>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <div v-else role="status" class="empty">
      <Workflow />
      <strong>{{ loading ? '加载中…' : '还没有可用版本' }}</strong>
      <span>在 Automa 调试窗口导出发布文件，再上传到这里。</span>
    </div>
    <footer v-if="data && data.total > data.page_size" class="pagination">
      <ElPagination v-model:current-page="page" :page-size="data.page_size" :total="data.total"
        :pager-count="5" layout="prev, pager, next" />
    </footer>
  </section>
  <ElDialog v-if="selected" :model-value="true" :title="selected === 'new' ? '发布 Google Ads 工作流' : '切换默认工作流'"
    width="500px" align-center append-to-body :close-on-click-modal="false" :show-close="!busy"
    :close-on-press-escape="!busy" @close="selected = undefined">
    <div class="release-workflow">
      <template v-if="selected === 'new'">
        <label>版本号<ElInput v-model.trim="version" placeholder="例如 1.0.0" maxlength="32" :disabled="busy" /></label>
        <label>Automa 发布文件<input type="file" accept=".json" :disabled="busy" @change="chooseFile" /></label>
        <p v-if="graph">{{ fileName }} · 6 个业务节点 · 每 {{ interval }} 秒查询审核状态</p>
      </template>
      <p v-else>将 {{ version }} 设为全体成员的新任务默认版本，原任务仍使用各自绑定的版本。</p>
      <div v-if="problem" class="warning" role="alert">{{ problem }}</div>
    </div>
    <template #footer>
      <ElButton :disabled="busy" @click="selected = undefined">取消</ElButton>
      <ElButton type="primary" :loading="busy" :disabled="selected === 'new' && !graph" @click="save">
        {{ selected === 'new' ? '发布给所有成员' : '确认切换' }}
      </ElButton>
    </template>
  </ElDialog>
</template>

<style scoped>
.flow-name { display:flex; align-items:center; gap:16px; justify-content:space-between; flex-wrap:wrap }
.release-workflow { display:grid; gap:18px; line-height:1.6 }
.release-workflow label { display:grid; gap:6px; font-weight:500 }
.release-workflow input[type=file] { width:100%; padding:12px; border:1px dashed var(--line); border-radius:8px }
</style>
