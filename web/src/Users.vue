<script setup lang="ts">
import { ref } from 'vue'
import { ElButton, ElDialog, ElInput, ElMessage, ElPagination } from 'element-plus'
import { RefreshCw, TriangleAlert, UserRoundPlus, UsersRound } from '@lucide/vue'
import { api, ApiError, messageOf, stamp, user, type User } from './api'
import { useList } from './useList'

interface Account {
  username: string
  role: User['role']
  enabled: boolean
}

const { data, loading, error, refreshed, page, refresh } = useList<Account>(() => '/admin/users')
const creating = ref(false)
const saving = ref(false)
const username = ref('')
const password = ref('')
const problem = ref('')

function resetForm() {
  username.value = ''
  password.value = ''
  problem.value = ''
}

async function createUser() {
  if (saving.value) return
  const name = username.value.trim()
  if (!name || Array.from(name).length > 64) {
    problem.value = '账号需为 1–64 个字符'
    return
  }
  saving.value = true
  problem.value = ''
  try {
    await api<Account>('/admin/users', 'POST', { username: name, password: password.value })
    password.value = ''
    creating.value = false
    ElMessage.success('普通成员账号已创建')
    void refresh()
  } catch (e) {
    if (e instanceof ApiError && e.status === 409) problem.value = '账号已存在，请换一个账号'
    else if (e instanceof ApiError && e.status === 422) problem.value = '请核对账号和密码'
    else problem.value = messageOf(e)
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <div class="page-heading">
    <div>
      <h1>用户管理<span v-if="data" class="count">{{ data.total }}</span></h1>
      <p v-if="refreshed">上次刷新 {{ stamp(refreshed) }} · 每 10 秒自动刷新</p>
    </div>
    <div class="actions">
      <ElButton :loading="loading" @click="refresh"><RefreshCw v-if="!loading" />刷新</ElButton>
      <ElButton type="primary" @click="creating = true"><UserRoundPlus />新建用户</ElButton>
    </div>
  </div>
  <div v-if="error" class="warning" role="alert">
    <TriangleAlert /> {{ data ? '暂时无法刷新，已保留上次数据' : '用户加载失败' }} · {{ error }}
  </div>
  <section class="panel" aria-label="用户列表">
    <table v-if="data?.items.length">
      <thead>
        <tr><th>账号</th><th>角色</th><th>账号状态</th></tr>
      </thead>
      <tbody>
        <tr v-for="account in data.items" :key="account.username">
          <td data-label="账号">
            <div class="identity">
              <span class="avatar" aria-hidden="true">{{ Array.from(account.username)[0]?.toUpperCase() }}</span>
              <b>{{ account.username }}</b>
              <span v-if="user?.username === account.username" class="pill">当前账号</span>
            </div>
          </td>
          <td data-label="角色">{{ account.role === 'admin' ? '管理员' : '普通成员' }}</td>
          <td data-label="账号状态">
            <span class="pill" :class="{ ONLINE: account.enabled }">
              <i class="dot"></i>{{ account.enabled ? '已启用' : '已停用' }}
            </span>
          </td>
        </tr>
      </tbody>
    </table>
    <div v-else class="empty" role="status">
      <UsersRound />
      <strong>{{ error ? '暂无数据' : loading ? '加载中…' : '暂无用户' }}</strong>
    </div>
    <footer v-if="data && data.total > data.page_size" class="pagination">
      <ElPagination v-model:current-page="page" :page-size="data.page_size" :total="data.total"
        :pager-count="5" layout="prev, pager, next" />
    </footer>
  </section>
  <ElDialog v-model="creating" title="新建用户" width="450px" align-center destroy-on-close
    :show-close="!saving" :close-on-press-escape="!saving" :close-on-click-modal="false" @closed="resetForm">
    <form class="draft" @submit.prevent="createUser">
      <p>新用户为普通成员，可使用同一账号登录客户端和控制台，在网页上查看本人的设备。</p>
      <label for="account-name">账号</label>
      <ElInput id="account-name" v-model="username" name="username" placeholder="输入成员账号" autocomplete="off"
        :disabled="saving" size="large" required />
      <label for="account-password">密码</label>
      <ElInput id="account-password" v-model="password" name="password" type="password" autocomplete="new-password"
        :disabled="saving" placeholder="请输入密码" size="large" show-password required />
      <div v-if="problem" role="alert" class="login-error">{{ problem }}</div>
      <div class="dialog-actions">
        <ElButton :disabled="saving" @click="creating = false">取消</ElButton>
        <ElButton type="primary" native-type="submit" :loading="saving">确认创建</ElButton>
      </div>
    </form>
  </ElDialog>
</template>

<style scoped>
.identity b { min-width: 0; overflow-wrap: anywhere }
@media (min-width: 761px) {
  th:first-child { width: 50% }
  th:last-child, td:last-child { text-align: left }
}
</style>
