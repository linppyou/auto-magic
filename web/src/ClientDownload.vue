<script setup lang="ts">
import { ref } from 'vue'
import { Copy, Download, Monitor, PackageOpen, RefreshCw, TriangleAlert } from '@lucide/vue'
import { ElButton, ElDialog } from 'element-plus'
import { sizeLabel } from './api'

interface Installer {
  version: string
  filename: string
  size: number
  sha256: string
}

defineProps<{ login?: boolean }>()
const open = ref(false)
const state = ref<'loading' | 'ready' | 'missing' | 'error'>('loading')
const info = ref<Installer>()
const checksum = ref<HTMLElement>()
const feedback = ref('')
let request: AbortController | undefined

async function show() {
  open.value = true
  feedback.value = ''
  state.value = 'loading'
  request?.abort()
  const controller = new AbortController()
  request = controller
  const { signal } = controller
  const timer = window.setTimeout(() => controller.abort('timeout'), 12000)
  try {
    // The installer catalog is public. A failed lookup must not affect the login session.
    const response = await fetch('/api/v1/downloads/client', {
      cache: 'no-store', credentials: 'omit', redirect: 'error', signal,
    })
    if (signal.aborted) return
    if (response.status === 404) {
      state.value = 'missing'
      return
    }
    if (!response.ok) throw new Error()
    const data: Installer = await response.json()
    if (signal.aborted) return
    if (!data.filename || typeof data.filename !== 'string' ||
        !Number.isSafeInteger(data.size) || data.size <= 0 ||
        typeof data.version !== 'string' || !/^\d+\.\d+\.\d+$/.test(data.version) ||
        typeof data.sha256 !== 'string' || !/^[a-f0-9]{64}$/i.test(data.sha256)) throw new Error()
    info.value = data
    state.value = 'ready'
  } catch {
    if (!signal.aborted || signal.reason === 'timeout') state.value = 'error'
  } finally {
    window.clearTimeout(timer)
  }
}

async function copyChecksum() {
  if (!info.value) return
  try {
    await navigator.clipboard.writeText(info.value.sha256)
    feedback.value = '已复制 SHA-256'
  } catch {
    if (checksum.value) window.getSelection()?.selectAllChildren(checksum.value)
    feedback.value = '无法自动复制，请手动复制校验值'
  }
}
</script>

<template>
  <button type="button" :class="login ? 'login-download' : 'nav-download'" aria-haspopup="dialog"
    :title="login ? undefined : '下载客户端'" @click="show">
    <Download />{{ login ? '下载 Windows 客户端' : '下载客户端' }}
  </button>
  <ElDialog v-model="open" append-to-body align-center width="460px" title="下载客户端" @close="request?.abort()">
    <div class="identity">
      <span class="symbol"><Monitor /></span>
      <div><b>Auto Magic · Windows x64</b>
        <small v-if="state === 'ready' && info">版本 {{ info.version }} · {{ sizeLabel(info.size) }}</small>
        <small v-else>桌面客户端安装程序</small>
      </div>
    </div>
    <template v-if="state === 'ready' && info">
      <div class="checksum">
        <div>
          <b>SHA-256</b>
          <button type="button" class="link" aria-label="复制 SHA-256" @click="copyChecksum"><Copy />复制</button>
        </div>
        <code ref="checksum" class="mono">{{ info.sha256 }}</code>
        <small v-if="feedback" role="status">{{ feedback }}</small>
      </div>
      <p>首次安装后，请使用管理员提供的账号和密码登录客户端。后续版本由客户端自动检查更新。</p>
      <a class="installer" href="/api/v1/downloads/client/file" download>
        <Download />下载安装包
      </a>
      <small class="filename">{{ info.filename }}</small>
    </template>
    <p v-else-if="state === 'loading'" class="notice" role="status">正在获取安装包信息…</p>
    <template v-else>
      <p v-if="state === 'missing'" class="notice" role="status"><PackageOpen />安装包尚未发布，请稍后再来。</p>
      <p v-else class="notice" role="alert"><TriangleAlert />无法获取安装包信息，请稍后重试。</p>
      <ElButton @click="show"><RefreshCw />重试</ElButton>
    </template>
  </ElDialog>
</template>

<style scoped>
.installer {
  display: flex; align-items: center; justify-content: center; gap: 8px;
  width: 100%; min-height: 42px; border-radius: 8px; font-size: 14px; font-weight: 550;
}
.login-download { min-height: 36px; font-weight: 500; color: var(--muted) }
.login-download:hover { color: var(--blue) }
.installer { margin-top: 20px; background: var(--blue); color: white; text-decoration: none }
.installer:hover { background: #274ad6 }
.filename { text-align: center; margin-top: 8px; overflow-wrap: anywhere }
.checksum { background: #f5f7fb; border-radius: 10px; margin: 18px 0; padding: 10px 14px 14px }
.checksum>div, .notice { display: flex; align-items: center; gap: 8px }
.checksum>div { justify-content: space-between; margin-bottom: 5px }
.checksum code { display: block; user-select: all; overflow-wrap: anywhere; font-size: 12px; line-height: 1.6; color: #536480 }
.notice { margin: 20px 0 }
</style>
