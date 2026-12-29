<script setup lang="ts">
import { computed, ref, shallowRef } from 'vue'
import { ElButton, ElDialog, ElInput, ElMessage, ElPagination } from 'element-plus'
import { TriangleAlert, UserRoundPlus, UsersRound } from '@lucide/vue'
import { api, ApiError, messageOf, user, type User } from './api'
import ListHeader from './ListHeader.vue'
import { useList } from './useList'

interface Account {
  username: string
  role: User['role']
  enabled: boolean
}

type UserAction = { kind: 'create' } | { kind: 'edit' | 'delete'; account: Account }

const usersPath = '/admin/users'
const { data, loading, error, refreshed, page, refresh } = useList<Account>(() => usersPath)
const action = shallowRef<UserAction>()
const dialogOpen = ref(false)
const saving = ref(false)
const username = ref('')
const password = ref('')
const enabled = ref(true)
const problem = ref('')
const isCurrent = computed(() => action.value && action.value.kind !== 'create'
  && action.value.account.username === user.value?.username)
const hasChanges = computed(() => action.value?.kind !== 'edit'
  || password.value !== '' || enabled.value !== action.value.account.enabled)

function show(next: UserAction) {
  action.value = next
  username.value = ''
  password.value = ''
  enabled.value = next.kind === 'create' || next.account.enabled
  problem.value = ''
  dialogOpen.value = true
}

async function saveUser() {
  const selected = action.value
  if (!selected || saving.value || !hasChanges.value) return
  const name = username.value.trim()
  if (selected.kind === 'create' && (!name || Array.from(name).length > 64)) {
    problem.value = '账号需为 1–64 个字符'
    return
  }
  saving.value = true
  problem.value = ''
  try {
    if (selected.kind === 'create') {
      await api<Account>(usersPath, 'POST', { username: name, password: password.value })
      ElMessage.success('普通成员账号已创建')
    } else {
      const path = usersPath + '?' + new URLSearchParams({ username: selected.account.username })
      if (selected.kind === 'edit') {
        const changes: { password?: string; enabled?: boolean } = {}
        if (password.value) changes.password = password.value
        if (enabled.value !== selected.account.enabled) changes.enabled = enabled.value
        await api<Account>(path, 'PATCH', changes)
        ElMessage.success('用户已更新')
      } else {
        await api<void>(path, 'DELETE')
        ElMessage.success('用户已删除')
      }
    }
    password.value = ''
    dialogOpen.value = false
    void refresh()
  } catch (e) {
    if (selected.kind === 'create' && e instanceof ApiError && e.status === 409) {
      problem.value = '账号已存在，请换一个账号'
    } else if (selected.kind === 'create' && e instanceof ApiError && e.status === 422) {
      problem.value = '请核对账号和密码'
    } else {
      problem.value = messageOf(e)
    }
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <ListHeader title="用户管理" :count="data?.total" :loading="loading" :refreshed="refreshed" @refresh="refresh">
    <ElButton type="primary" @click="show({ kind: 'create' })"><UserRoundPlus />新建用户</ElButton>
  </ListHeader>
  <div v-if="error" class="warning" role="alert">
    <TriangleAlert /> {{ data ? '暂时无法刷新，已保留上次数据' : '用户加载失败' }} · {{ error }}
  </div>
  <section class="panel" aria-label="用户列表">
    <table v-if="data?.items.length">
      <thead>
        <tr><th>账号</th><th>角色</th><th>账号状态</th><th>操作</th></tr>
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
          <td data-label="操作">
            <div class="user-actions">
              <ElButton type="primary" text @click="show({ kind: 'edit', account })">编辑</ElButton>
              <ElButton type="danger" text :disabled="user?.username === account.username"
                @click="show({ kind: 'delete', account })">删除</ElButton>
            </div>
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
  <ElDialog v-model="dialogOpen" :title="action?.kind === 'edit' ? '编辑用户' : action?.kind === 'delete' ? '删除用户' : '新建用户'"
    width="450px" align-center destroy-on-close :show-close="!saving" :close-on-press-escape="!saving"
    :close-on-click-modal="false" @close="password = ''">
    <form v-if="action" class="draft" @submit.prevent="saveUser">
      <template v-if="action.kind === 'create'">
        <p>新用户为普通成员，可使用同一账号登录客户端和控制台，在网页上查看本人的设备。</p>
        <label for="account-name">账号</label>
        <ElInput id="account-name" v-model="username" name="username" placeholder="输入成员账号" autocomplete="off"
          :disabled="saving" size="large" required />
      </template>
      <p v-else-if="action.kind === 'edit'" class="account-target">
        <b>{{ action.account.username }}</b> · {{ action.account.role === 'admin' ? '管理员' : '普通成员' }}
      </p>
      <p v-else class="account-target">
        删除 <b>{{ action.account.username }}</b> 后，该账号将退出网页和客户端。历史记录会保留，账号名无法再次注册。
      </p>
      <template v-if="action.kind !== 'delete'">
        <label for="account-password">{{ action.kind === 'create' ? '密码' : '新密码' }}</label>
        <ElInput id="account-password" v-model="password" name="password" type="password" autocomplete="new-password"
          :disabled="saving" :placeholder="action.kind === 'create' ? '请输入密码' : '留空则保留现有密码'"
          size="large" show-password :required="action.kind === 'create'" />
      </template>
      <template v-if="action.kind === 'edit'">
        <label class="status-input">
          <input v-model="enabled" type="checkbox" :disabled="saving || isCurrent" /> 启用账号
        </label>
        <p v-if="isCurrent">保存新密码后，其他网页会话和客户端将退出。</p>
        <p v-else>修改密码或启用状态会退出该账号的网页和客户端会话。</p>
      </template>
      <div v-if="problem" role="alert" class="login-error">{{ problem }}</div>
      <div class="dialog-actions">
        <ElButton :disabled="saving" @click="dialogOpen = false">取消</ElButton>
        <ElButton :type="action.kind === 'delete' ? 'danger' : 'primary'" native-type="submit" :loading="saving" :disabled="!hasChanges">
          {{ action.kind === 'create' ? '确认创建' : action.kind === 'edit' ? '保存修改' : '确认删除' }}
        </ElButton>
      </div>
    </form>
  </ElDialog>
</template>

<style scoped>
.identity b { min-width: 0; overflow-wrap: anywhere }
.user-actions { display: inline-flex; gap: 6px }
.user-actions .el-button { height: 30px; padding-inline: 9px }
.account-target { overflow-wrap: anywhere }
.account-target b { color: var(--el-text-color-primary) }
.draft > label.status-input { display: flex; align-items: center; gap: 8px }
.status-input input { width: 16px; height: 16px; margin: 0; accent-color: var(--blue) }
@container (width > 960px) {
  th:first-child { width: 43% }
  th:last-child { width: 145px }
}
</style>
