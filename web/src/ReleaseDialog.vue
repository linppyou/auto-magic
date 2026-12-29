<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { ElButton, ElDialog, ElInput, ElMessage } from 'element-plus'
import { FileJson, FolderArchive, ShieldCheck, TriangleAlert } from '@lucide/vue'
import { api, ApiError, messageOf, sizeLabel, stamp, systemLabel, type Preview, type Release } from './api'
import Devices from './Devices.vue'

const props = defineProps<{ release: Release | 'new' }>()
const emit = defineEmits<{ close: []; changed: [] }>()
const open = ref(true)
const item = ref(props.release === 'new' ? undefined : props.release)
const changelog = ref(item.value?.changelog ?? '')
const preview = ref<Preview>()
const key = ref('')
const busy = ref(false)
const error = ref('')
const path = computed(() => '/admin/releases/' + encodeURIComponent(item.value?.id ?? ''))
const published = computed(() => item.value && item.value.status !== 'DRAFT')
const title = computed(() => !item.value ? '新建版本' : published.value ? '版本详情' : preview.value ? '预览全量发布' : '编辑草稿')
const edited = computed(() => changelog.value.trim() !== item.value?.changelog.trim())

async function run(action: () => Promise<void>) {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try { await action() }
  catch (e) {
    error.value = messageOf(e)
    if (e instanceof ApiError && e.status === 409) {
      preview.value = undefined
      emit('changed')
    }
  } finally { busy.value = false }
}

onMounted(() => {
  if (item.value) void run(async () => {
    item.value = await api<Release>(path.value)
    changelog.value = item.value.changelog
  })
})

function save(event: Event) {
  const form = new FormData(event.currentTarget as HTMLFormElement)
  void run(async () => {
    const text = changelog.value.trim()
    form.set('changelog', text)
    item.value = item.value
      ? await api<Release>(path.value, 'PATCH', { changelog: text })
      : await api<Release>('/admin/releases', 'POST', form)
    changelog.value = item.value.changelog
    emit('changed')
    ElMessage.success({ message: '草稿已保存', grouping: true })
  })
}

function showPreview() {
  void run(async () => {
    const result = await api<Preview>(path.value + '/preview', 'POST')
    // Changes made after preview are guarded by preview_revision. Check for
    // edits by a second administrator between opening the dialog and preview.
    const current = await api<Release>(path.value)
    if (current.status !== 'DRAFT' || current.changelog !== item.value?.changelog) {
      item.value = current
      changelog.value = current.changelog
      emit('changed')
      throw new ApiError(409, '版本信息已变化，已载入最新内容，请重新核对')
    }
    preview.value = result
    key.value = Array.from(crypto.getRandomValues(new Uint8Array(16)), b => b.toString(16).padStart(2, '0')).join('')
  })
}
function publish() {
  if (!preview.value) return
  const body = { preview_revision: preview.value.preview_revision }
  void run(async () => {
    item.value = await api<Release>(path.value + '/publish', 'POST', body, key.value)
    preview.value = undefined
    emit('changed')
    ElMessage.success('版本 ' + item.value.version + ' 已全量发布')
  })
}
</script>

<template>
  <ElDialog v-model="open" :title="title" :width="published ? '1090px' : '540px'" :show-close="!busy"
    :close-on-click-modal="false" :close-on-press-escape="!busy" align-center @closed="emit('close')">
    <template v-if="item">
      <div class="release-summary">
        <div><b class="mono">{{ item.version }}</b><small>{{ systemLabel(item) }} · {{ item.channel }} · {{ sizeLabel(item.size) }}</small></div>
        <span class="validated"><ShieldCheck />签名已校验</span>
      </div>
      <dl class="facts release-facts">
        <dt>构建摘要</dt><dd class="mono sha">{{ item.sha256 }}</dd>
        <dt>创建记录</dt><dd>{{ item.created_by }} · {{ stamp(item.created_at) }}</dd>
        <template v-if="published"><dt>发布记录</dt><dd>{{ item.published_by || '—' }} · {{ stamp(item.published_at) }}</dd></template>
        <template v-if="preview || published"><dt>更新说明</dt><dd class="notes">{{ item.changelog }}</dd></template>
      </dl>
    </template>
    <div v-if="error" class="warning" role="alert"><TriangleAlert />{{ error }}</div>
    <Devices v-if="published && item" :release-id="item.id" />
    <template v-else-if="preview">
      <div class="totals">
        <div>目标设备<b>{{ preview.total }}</b></div>
        <div>其中未在线<b>{{ preview.offline }}</b></div>
        <div>排除不兼容<b>{{ preview.incompatible }}</b></div>
      </div>
      <p>发布后，符合条件的客户端将自动下载此版本，等待环境释放后安装。未在线的客户端会在下次连接时检查更新。</p>
      <div class="dialog-actions">
        <ElButton :disabled="busy" @click="preview = undefined; error = ''">返回草稿</ElButton>
        <ElButton type="primary" :loading="busy" @click="publish">确认全量发布</ElButton>
      </div>
    </template>
    <form v-else class="draft" @submit.prevent="save">
      <template v-if="!item">
        <label class="file"><FolderArchive />完整更新包
          <input name="package" required type="file" accept=".zip" aria-label="完整更新包">
        </label>
        <label class="file"><FileJson />签名清单
          <input name="metadata" required type="file" accept=".json" aria-label="签名清单">
        </label>
        <small>上传同一构建的 ZIP 和 JSON 文件。校验通过后将创建草稿。</small>
      </template>
      <label for="changelog">更新说明</label>
      <ElInput id="changelog" v-model="changelog" :disabled="busy" type="textarea" maxlength="4000"
        :rows="5" placeholder="填写本次更新内容，客户端会以纯文本显示" required />
      <div class="dialog-actions">
        <ElButton v-if="!item" :disabled="busy" @click="open = false">取消</ElButton>
        <ElButton native-type="submit" :type="!item || edited ? 'primary' : 'default'" :loading="busy"
          :disabled="!changelog.trim() || !edited">{{ item ? '保存修改' : '校验并创建草稿' }}</ElButton>
        <ElButton v-if="item" :disabled="busy || edited" :type="edited ? 'default' : 'primary'" @click="showPreview">预览发布</ElButton>
      </div>
    </form>
  </ElDialog>
</template>
