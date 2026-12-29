import type { Task, TaskEvent } from './api'

export const workflows = { registration: '登记表预览', grouped: '分组登记预览', 'ads-onboarding': 'Google Ads 开户与验证' }
export const steps = {
  queue: '加入队列', resources: '等待资源', prepare: '校验插件', authorize: '核对授权', open: '打开环境',
  connect: '连接插件', execute: '执行工作流', verify: '核对回传', close: '释放环境', finish: '执行结束',
  ads_target: '核对 Ads 账号', ads_business: '业务信息', ads_settings: '账号设置',
  ads_billing: '账单与开户', ads_verification: '广告客户验证', ads_review: '查询审核结果',
  ads_api: 'Ads API 接入',
}
export const statuses = {
  queued: '排队中', running: '运行中', stalled: '进度停滞', previewed: '预览已核对', failed: '执行失败',
  unknown: '结果待核实', cancelled: '已取消',
  completed: '执行完成', paused: '已暂停', reviewing: '审核中', verified: '已通过验证',
  rejected: '未通过验证', supplement: '需补充资料',
  api_pending: 'API 审核中', api_approved: 'API 权限已获批', api_denied: 'Explorer 申请未获批',
  api_test: '仅测试权限', api_disabled: 'API 未启用',
}
const errors: Record<string, string> = {
  BUNDLE: '插件校验失败', AUTHORIZATION: '授权检查失败', OPEN: '环境启动失败', CONNECT: '插件连接失败',
  EXECUTION: '工作流执行失败', UNCONFIRMED: '未确认执行结果', MISMATCH: '回传结果不匹配', CLEANUP: '环境释放异常',
  INTERNAL: '客户端内部错误', INTERRUPTED: '执行中断', CANCELLED: '已取消', RESOURCE_TIMEOUT: '等待资源超时',
}

export function state(task: Task) {
  if (task.device_status !== 'ONLINE' && (task.status === 'running' || task.status === 'queued')) {
    return { text: '待同步', style: 'unknown' }
  }
  const status = task.stalled ? 'stalled' : task.status
  return { text: statuses[status], style: status }
}

export function problem(task: Task) {
  if (task.error_code) return errors[task.error_code] ?? task.error_code
  return task.stalled ? '超过 3 分钟未收到新进度' : ''
}

export function duration(first?: string | null, last?: string) {
  if (!first || !last) return ''
  const ms = Date.parse(last) - Date.parse(first)
  if (ms < 0) return ''
  if (ms < 1000) return ms + ' 毫秒'
  if (ms < 60000) return (ms / 1000).toFixed(1) + ' 秒'
  return Math.floor(ms / 60000) + ' 分 ' + Math.floor(ms / 1000) % 60 + ' 秒'
}

export function stepDuration(event: TaskEvent, next?: TaskEvent) {
  if (next && event.sequence + 1 === next.sequence) return duration(event.occurred_at, next.occurred_at)
}
