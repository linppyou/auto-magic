import { shallowRef } from 'vue'

export interface User { username: string; role: 'admin' | 'member'; csrf_token: string }
export interface Page<T> { items: T[]; total: number; page: number; page_size: number }
export const connections = { ONLINE: '在线', OFFLINE: '离线', NEVER: '未连接' }
export interface Runtime {
  cpu_percent: number | null
  available_mb: number | null
  max_concurrency: number
  running: number
  queued: number
  blocked_reason: 'cpu' | 'memory' | 'unavailable' | null
}
export interface Device {
  device_id: string
  alias: string
  member: string | null
  platform: string
  arch: string
  status: keyof typeof connections
  activity?: 'RUNNING' | 'QUEUED' | 'BLOCKED' | 'IDLE' | null
  runtime?: Runtime | null
  last_seen_at: string | null
  app_version: string | null
  updater_version: string | null
  target_version: string | null
  stage: 'PENDING' | 'DOWNLOADING' | 'WAITING_IDLE' | 'INSTALLING' | 'SUCCEEDED' | 'FAILED' | 'ROLLED_BACK' | null
  error_code: string | null
}
type Step = 'queue' | 'resources' | 'prepare' | 'authorize' | 'open' | 'connect' | 'execute' | 'verify' | 'close' | 'finish'
  | 'ads_target' | 'ads_business' | 'ads_settings' | 'ads_billing' | 'ads_verification' | 'ads_review' | 'ads_api'
export interface TaskEvent {
  run_id: string
  batch_id: string
  row_number: number
  workflow_id: 'registration' | 'grouped' | 'ads-onboarding'
  version: string
  sequence: number
  occurred_at: string
  received_at: string
  step: Step
  status: 'queued' | 'running' | 'previewed' | 'failed' | 'unknown' | 'cancelled'
    | 'completed' | 'paused' | 'reviewing' | 'verified' | 'rejected' | 'supplement'
    | 'api_pending' | 'api_approved' | 'api_denied' | 'api_test' | 'api_disabled'
  error_code: string | null
  failed_step: Step | null
  needs_check: boolean
}
export interface Task extends TaskEvent {
  alias: string
  member: string
  device_id: string
  device_status: Device['status']
  started_at: string | null
  stalled: boolean
}
export interface TaskDetail extends Task { events: TaskEvent[] }
export interface Release {
  id: string
  version: string
  platform: string
  arch: string
  channel: string
  changelog: string
  status: 'DRAFT' | 'ACTIVE' | 'SUPERSEDED'
  created_by: string
  created_at: string
  published_at: string | null
  published_by?: string | null
  revision: number
  size: number
  sha256: string
}
export interface Preview { preview_revision: string; total: number; offline: number; incompatible: number }

export const user = shallowRef<User>()
export class ApiError extends Error {
  constructor(readonly status: number, message: string) { super(message) }
}

export function messageOf(e: unknown) {
  return e instanceof ApiError ? e.message : '请求未完成，请检查网络连接后重试'
}

export async function api<T>(path: string, method = 'GET', data?: FormData | object, key?: string): Promise<T> {
  const headers = new Headers()
  const session = user.value
  if (session && method !== 'GET') headers.set('X-CSRF-Token', session.csrf_token)
  if (key) headers.set('Idempotency-Key', key)
  let body: FormData | string | undefined
  if (data instanceof FormData) body = data
  else if (data) {
    headers.set('Content-Type', 'application/json')
    body = JSON.stringify(data)
  }

  const response = await fetch('/api/v1' + path, {
    method, body, headers, credentials: 'same-origin', cache: 'no-store',
    signal: AbortSignal.timeout(data instanceof FormData ? 300_000 : 15_000),
  })
  if (response.status === 204) return undefined as T
  const result = await response.json().catch(() => null)
  if (!response.ok) {
    if (response.status === 401 && user.value === session) user.value = undefined
    const fallback = response.status === 422 ? '请检查输入内容与文件格式' : '请求失败（' + response.status + '）'
    throw new ApiError(response.status, typeof result?.detail === 'string' ? result.detail : fallback)
  }
  if (result === null && path !== '/auth/logout') throw new ApiError(502, '服务响应异常，请检查接口配置')
  return result as T
}

const datetime = new Intl.DateTimeFormat('zh-CN', {
  year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false,
  timeZone: import.meta.env.VITE_TEAM_TIMEZONE || undefined,
})
export const stamp = (value?: string | Date | null) => value ? datetime.format(new Date(value)) : '—'
const platformLabels: Record<string, string> = { windows: 'Windows', macos: 'macOS' }
export const systemLabel = (item: Device | Release) =>
  (platformLabels[item.platform] ?? item.platform) + ' ' + item.arch
export const sizeLabel = (bytes: number) =>
  bytes < 1024 ? bytes + ' B' : bytes < 1048576 ? (bytes / 1024).toFixed(1) + ' KB' : (bytes / 1048576).toFixed(1) + ' MB'
