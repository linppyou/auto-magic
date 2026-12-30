<script setup lang="ts">
import { computed, ref, shallowRef } from 'vue'
import { ElButton, ElDialog, ElInput } from 'element-plus'
import { FileJson, FolderArchive, ShieldCheck, TriangleAlert } from '@lucide/vue'
import { api, messageOf } from './api'

type PluginRelease = {
  version: string
  revision: number
  protocol: number
  min_client: string
  max_client: string | null
}

const emit = defineEmits<{ close: [] }>()
const open = ref(true)
const busy = ref(false)
const packageFile = shallowRef<File>()
const metadata = shallowRef<File>()
const changelog = ref('')
const acknowledged = ref(false)
const problem = ref('')
const published = shallowRef<PluginRelease>()
const ready = computed(() => Boolean(
  packageFile.value?.size && metadata.value?.size && changelog.value.trim() && acknowledged.value,
))

function choose(event: Event, field: 'package' | 'metadata') {
  const file = (event.target as HTMLInputElement).files?.[0]
  if (field === 'package') packageFile.value = file
  else metadata.value = file
  acknowledged.value = false
  problem.value = file?.size === 0 ? '请选择非空文件。' : ''
}

async function publish() {
  if (busy.value || !ready.value || !packageFile.value || !metadata.value) return
  const form = new FormData()
  form.set('package', packageFile.value)
  form.set('metadata', metadata.value)
  form.set('changelog', changelog.value.trim())
  problem.value = ''
  busy.value = true
  try {
    published.value = await api<PluginRelease>('/admin/plugins/automa/releases', 'POST', form)
  } catch (e) {
    problem.value = messageOf(e)
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <ElDialog v-model="open" title="发布 Automa 插件" width="540px" align-center append-to-body
    :show-close="!busy" :close-on-click-modal="false" :close-on-press-escape="!busy" @closed="emit('close')">
    <template v-if="published">
      <div class="release-summary" role="status">
        <b>Automa 插件 v{{ published.version }} 已发布</b>
        <span class="validated"><ShieldCheck />签名已校验</span>
      </div>
      <dl class="facts release-facts">
        <dt>兼容客户端</dt>
        <dd>v{{ published.min_client }}{{ published.max_client ? ` 至 v${published.max_client}` : ' 及以上' }}</dd>
        <dt>桥接协议</dt><dd>{{ published.protocol }}</dd>
        <dt>签名修订号</dt><dd>{{ published.revision }}</dd>
      </dl>
      <div class="dialog-actions"><ElButton type="primary" @click="open = false">完成</ElButton></div>
    </template>
    <form v-else class="draft" @submit.prevent="publish">
      <label class="file"><FolderArchive />插件包（ZIP）
        <input type="file" accept=".zip" required :disabled="busy" @change="choose($event, 'package')">
      </label>
      <label class="file"><FileJson />签名清单（JSON）
        <input type="file" accept=".json" required :disabled="busy" @change="choose($event, 'metadata')">
      </label>
      <small>请选择同一次签名构建生成的两个文件。</small>
      <label for="plugin-changelog">更新说明</label>
      <ElInput id="plugin-changelog" v-model="changelog" type="textarea" maxlength="4000" :rows="4"
        placeholder="填写本次插件更新内容" required :disabled="busy" />
      <div class="plugin-confirmation">
        <label><input v-model="acknowledged" type="checkbox" required :disabled="busy">
          我确认发布后，兼容的客户端可通过「更新插件」下载此版本。
        </label>
      </div>
      <div v-if="problem" class="warning" role="alert"><TriangleAlert />{{ problem }}</div>
      <div class="dialog-actions">
        <ElButton :disabled="busy" @click="open = false">取消</ElButton>
        <ElButton type="primary" native-type="submit" :loading="busy" :disabled="!ready">校验并发布插件</ElButton>
      </div>
    </form>
  </ElDialog>
</template>

<style scoped>
.plugin-confirmation { margin: 16px 0 }
.plugin-confirmation label { display: flex; gap: 8px; align-items: baseline; line-height: 1.5 }
</style>
