<script setup lang="ts">
import { computed, ref, shallowRef } from 'vue'
import { ElButton, ElDialog, ElInput, ElMessage, ElPagination } from 'element-plus'
import { FileUp, PackagePlus, TriangleAlert, Workflow } from '@lucide/vue'
import ListHeader from './ListHeader.vue'
import PluginReleaseDialog from './PluginReleaseDialog.vue'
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
type NodeData = {
  type?: string
  intervalSeconds?: number
  actions?: Record<string, string>
  control?: string
  label?: string
}
type ReleaseGraph = {
  schemaVersion?: 2
  nodes: { id: string; label: string; data: NodeData }[]
  edges: { source: string; target: string; sourceHandle: string; targetHandle: string }[]
}
const { data, error, page, loading, refreshed, refresh } = useList<Version, Catalog>(() => '/admin/workflows')
const selected = shallowRef<Version | 'new'>()
const showPluginRelease = ref(false)
const version = ref('')
const busy = ref(false)
const problem = ref('')
const graph = shallowRef<ReleaseGraph>()
const revision = ref(0)
const interval = computed(() => graph.value?.nodes.find(node => node.label === 'ads-review')?.data.intervalSeconds)
const labels = ['trigger', 'ads-target', 'ads-business', 'ads-settings', 'ads-billing', 'ads-verification', 'ads-review']

// Only send executable topology and the public settings accepted by the workflow contract.
function releaseGraph(value: unknown): ReleaseGraph {
  const invalid = () => new Error('请使用管理员编辑器导出的 Google Ads 开户工作流。')
  if (typeof value !== 'object' || !value) throw invalid()
  const source = 'drawflow' in value ? value.drawflow : value
  if (!source || typeof source !== 'object' || !('nodes' in source) || !('edges' in source)
      || !Array.isArray(source.nodes) || !Array.isArray(source.edges)) throw invalid()
  const rawNodes = source.nodes
  const rawEdges = source.edges
  // Native Automa files keep the schema marker on the trigger. The dedicated
  // release export moves it to the graph, which takes precedence if present.
  const trigger = rawNodes.find(node => node?.label === 'trigger')
  const schema = 'schemaVersion' in source ? source.schemaVersion : trigger?.data?.adsSchema
  if (schema !== undefined) {
    if (schema !== 2 || rawNodes.length < 2 || rawNodes.length > 40
        || rawEdges.length !== rawNodes.length - 1) throw invalid()
    const nodes = rawNodes.map(node => {
      if (typeof node?.id !== 'string' || !/^[a-zA-Z0-9_-]{1,80}$/.test(node.id)
          || ![...labels, 'ads-action'].includes(node.label)) throw invalid()
      const settings = node.data ?? {}
      if (typeof settings !== 'object' || Array.isArray(settings) || settings.disableBlock) throw invalid()
      const data: NodeData = {}
      if (node.label === 'trigger') {
        if (settings.type !== 'manual' || settings.parameters?.length) throw invalid()
        data.type = 'manual'
      } else if (node.label === 'ads-action') {
        if (typeof settings.control !== 'string' || typeof (settings.label ?? '') !== 'string') throw invalid()
        data.control = settings.control
        data.label = settings.label ?? ''
      } else {
        if (node.label === 'ads-review') {
          const seconds = settings.intervalSeconds ?? 15
          if (!Number.isInteger(seconds) || seconds < 10 || seconds > 60) throw invalid()
          data.intervalSeconds = seconds
        }
        if ('actions' in settings) {
          if (!settings.actions || typeof settings.actions !== 'object' || Array.isArray(settings.actions)
              || Object.values(settings.actions).some(name => typeof name !== 'string')) throw invalid()
          data.actions = settings.actions as Record<string, string>
        }
      }
      return { id: node.id as string, label: node.label as string, data }
    })
    const ids = new Set(nodes.map(node => node.id))
    const triggers = nodes.filter(node => node.label === 'trigger')
    if (ids.size !== nodes.length || triggers.length !== 1) throw invalid()
    const edges = rawEdges.map(edge => {
      const from: string = edge?.source
      const to: string = edge?.target
      if (!ids.has(from) || !ids.has(to) || edge.sourceHandle !== `${from}-output-1`
          || edge.targetHandle !== `${to}-input-1`) throw invalid()
      return { source: from, target: to, sourceHandle: edge.sourceHandle, targetHandle: edge.targetHandle }
    })
    return { schemaVersion: 2, nodes, edges }
  }
  if (rawNodes.length !== labels.length || rawEdges.length !== labels.length - 1
      || rawNodes.some(node => node?.data?.actions !== undefined)) throw invalid()
  const nodes = labels.map(label => {
    const node = rawNodes.find(item => item?.label === label)
    if (typeof node?.id !== 'string' || !/^[a-zA-Z0-9_-]{1,80}$/.test(node.id) || node.data?.disableBlock) throw invalid()
    const data: NodeData = {}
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
  problem.value = ''
}

async function chooseFile(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  graph.value = undefined
  problem.value = ''
  if (!file) return
  if (file.size > 1024 * 1024) {
    input.value = ''
    problem.value = '工作流文件不得超过 1 MiB。'
    return
  }
  const stillSelected = () => input.isConnected && input.files?.[0] === file && selected.value === 'new'
  try {
    const definition = releaseGraph(JSON.parse(await file.text()))
    if (stillSelected()) graph.value = definition
  } catch {
    if (!stillSelected()) return
    input.value = ''
    problem.value = '请检查工作流文件格式、手动触发器和节点连线。'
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
  <ListHeader title="工作流管理" :loading="loading" :refreshed="refreshed" @refresh="refresh">
    <ElButton type="primary" :disabled="!data" @click="show('new')"><FileUp />发布工作流</ElButton>
    <ElButton @click="showPluginRelease = true"><PackagePlus />发布插件</ElButton>
  </ListHeader>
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
        <label>版本号<ElInput v-model.trim="version" size="large" placeholder="例如 1.0.0" maxlength="32" :disabled="busy" /></label>
        <label>Automa 发布文件<input type="file" accept=".json" :disabled="busy" @change="chooseFile" /></label>
        <p v-if="graph" class="validated" role="status">
          {{ graph.nodes.length - 1 }} 个业务节点<span v-if="interval"> · 每 {{ interval }} 秒查询审核状态</span>
        </p>
        <p>发布后客户端自动同步，已开始的任务继续使用原版本。</p>
        <p v-if="graph?.schemaVersion === 2">旧客户端只能使用上次启用的兼容版本。没有兼容版本时，需升级客户端后再创建任务。</p>
      </template>
      <p v-else>将 {{ version }} 设为新任务的默认版本。旧客户端沿用最近启用的兼容版本，已有任务继续使用原版本。</p>
      <div v-if="problem" class="warning" role="alert">{{ problem }}</div>
    </div>
    <template #footer>
      <ElButton :disabled="busy" @click="selected = undefined">取消</ElButton>
      <ElButton type="primary" :loading="busy" :disabled="selected === 'new' && !graph" @click="save">
        {{ selected === 'new' ? '发布给所有成员' : '确认切换' }}
      </ElButton>
    </template>
  </ElDialog>
  <PluginReleaseDialog v-if="showPluginRelease" @close="showPluginRelease = false" />
</template>

<style scoped>
.flow-name { flex-direction: row; align-items: center }
.release-workflow { display:grid; gap:18px; line-height:1.6 }
.release-workflow label { display:grid; gap:6px; font-weight:500 }
.release-workflow input[type=file] { width: 100%; padding: 12px; border: 1px dashed #c9d2e4; border-radius: 8px }
</style>
