<script setup lang="ts">
import { onMounted, ref, watch } from 'vue'
import { ElButton, ElConfigProvider, ElInput, ElMessage } from 'element-plus'
import zhCn from 'element-plus/es/locale/lang/zh-cn'
import { ArrowRight, ListChecks, LockKeyhole, LogOut, Monitor, PackageOpen, UserRound, UsersRound, Workflow } from '@lucide/vue'
import { api, ApiError, messageOf, user, type Device, type User } from './api'
import Devices from './Devices.vue'
import Tasks from './Tasks.vue'
import Releases from './Releases.vue'
import Workflows from './Workflows.vue'
import ClientDownload from './ClientDownload.vue'
import Users from './Users.vue'

const loading = ref(true)
const credentials = ref({ username: '', password: '' })
const busy = ref(false)
const error = ref('')
const section = ref<'devices' | 'tasks' | 'workflows' | 'releases' | 'users'>('devices')
const taskDevice = ref<Pick<Device, 'device_id' | 'alias'>>()

function openTasks(device?: Device) {
  taskDevice.value = device && { device_id: device.device_id, alias: device.alias }
  section.value = 'tasks'
}

onMounted(async () => {
  try { user.value = await api<User>('/auth/me') }
  catch (e) {
    if (!(e instanceof ApiError && e.status === 401)) error.value = messageOf(e)
  } finally { loading.value = false }
})

watch(user, (current, previous) => {
  if (!current) {
    section.value = 'devices'
    taskDevice.value = undefined
    if (previous && !busy.value) error.value = '登录已过期，请重新登录'
  }
})

async function login() {
  if (busy.value) return
  error.value = ''
  busy.value = true
  try {
    user.value = await api<User>('/auth/login', 'POST', credentials.value)
    credentials.value = { username: '', password: '' }
  } catch (e) {
    error.value = e instanceof ApiError && e.status === 401 ? '账号或密码错误，请重试' : messageOf(e)
  } finally { busy.value = false }
}

async function logout() {
  busy.value = true
  try {
    await api('/auth/logout', 'POST')
    user.value = undefined
  } catch (e) {
    if (user.value) ElMessage.error(messageOf(e))
  } finally { busy.value = false }
}
</script>

<template>
  <ElConfigProvider :locale="zhCn">
    <main v-if="loading" class="center" role="status">正在加载控制台…</main>
    <main v-else-if="!user" class="login">
      <div class="splash">
        <img src="/workflow.jpg" class="workflow-art" alt="" fetchpriority="high">
        <div class="brand"><img src="/logo.svg" alt="">Auto Magic</div>
      </div>
      <div class="login-pane">
        <form class="login-form" @submit.prevent="login">
          <h1>登录控制台</h1>
          <p>使用团队账号管理 Google Ads 开户任务和设备</p>
          <label for="username">账号</label>
          <ElInput id="username" v-model.trim="credentials.username" name="username" autocomplete="username"
            required size="large" placeholder="请输入账号" :prefix-icon="UserRound" />
          <label for="password">密码</label>
          <ElInput id="password" v-model="credentials.password" name="password" autocomplete="current-password"
            required size="large" type="password" show-password placeholder="请输入密码" :prefix-icon="LockKeyhole" />
          <div class="login-error" role="alert" aria-live="polite">{{ error }}</div>
          <ElButton type="primary" native-type="submit" size="large" :loading="busy">
            登录 <ArrowRight :size="18" />
          </ElButton>
          <div class="download-area"><ClientDownload login /></div>
        </form>
      </div>
    </main>
    <template v-else>
      <header class="topbar">
        <div class="wrap">
          <div class="brand"><img src="/logo.svg" alt="">Auto Magic</div>
          <nav aria-label="主导航">
            <button :aria-current="section === 'devices' ? 'page' : undefined" @click="section = 'devices'">
              <Monitor />设备列表
            </button>
            <button :aria-current="section === 'tasks' ? 'page' : undefined" @click="openTasks()">
              <ListChecks />任务记录
            </button>
            <button v-if="user.role === 'admin'" :aria-current="section === 'workflows' ? 'page' : undefined" @click="section = 'workflows'">
              <Workflow />工作流
            </button>
            <button v-if="user.role === 'admin'" :aria-current="section === 'releases' ? 'page' : undefined" @click="section = 'releases'">
              <PackageOpen />版本管理
            </button>
            <button v-if="user.role === 'admin'" :aria-current="section === 'users' ? 'page' : undefined" @click="section = 'users'">
              <UsersRound />用户管理
            </button>
          </nav>
          <div class="profile">
            <ClientDownload />
            <span class="avatar">{{ user.username.slice(0, 1).toUpperCase() }}</span>
            <div><b :title="user.username">{{ user.username }}</b><small>{{ user.role === 'admin' ? '管理员' : '成员' }}</small></div>
            <button class="logout" aria-label="退出登录" title="退出登录" :disabled="busy" @click="logout"><LogOut /></button>
          </div>
        </div>
      </header>
      <main class="wrap workspace">
        <Devices v-if="section === 'devices'" @tasks="openTasks" />
        <Tasks v-else-if="section === 'tasks'" :key="taskDevice?.device_id" :initial-device="taskDevice" />
        <Workflows v-else-if="user.role === 'admin' && section === 'workflows'" />
        <Releases v-else-if="user.role === 'admin' && section === 'releases'" />
        <Users v-else-if="user.role === 'admin' && section === 'users'" />
      </main>
    </template>
  </ElConfigProvider>
</template>
