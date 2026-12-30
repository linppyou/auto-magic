// Exercise the real SPA, FastAPI auth and TUF upload on isolated loopback ports.
// The temporary "exe" is inert test data. No installed client or live release is used.
import { spawn, execFileSync } from 'node:child_process'
import { randomBytes, randomUUID } from 'node:crypto'
import { mkdtempSync, rmSync, mkdirSync, writeFileSync, existsSync, readFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'
import { setTimeout as delay } from 'node:timers/promises'
import { chromium, expect } from '@playwright/test'
import { createServer } from 'vite'

const repo = resolve('..')
const interpreter = join(repo, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')
const temp = mkdtempSync(join(tmpdir(), 'am-browser-'))
const shots = mkdtempSync(join(tmpdir(), 'am-preview-'))
const keys = join(temp, 'keys')
const app = join(temp, 'fixture')
const password = randomBytes(24).toString('hex')
const settings = {
  cwd: repo,
  env: {
    ...process.env, AM_DATA_DIR: join(temp, 'api'), AM_TRUSTED_ROOT: join(keys, 'root.json'),
    AM_DATABASE_URL: undefined, AM_PASSWORD: password,
  },
}
const run = (...args) => execFileSync(interpreter, ['-m', ...args], settings).toString().trim()
let server, web, browser
try {
  run('server.cli', 'migrate')
  run('deploy.release', '--keys', keys, 'init')
  mkdirSync(app)
  writeFileSync(join(app, 'AutoMagicApp.exe'), 'not executable - signed integration fixture')
  run('deploy.release', '--keys', keys, 'build', '--app', app, '--output', temp, '--version', '1.1.0', '--revision', '1')

  // Bind the actual listener before communicating the random port to the test.
  server = spawn(interpreter, ['-c', [
    'import socket, uvicorn, sys',
    's = socket.socket()',
    's.bind(("127.0.0.1", 0))',
    'open(sys.argv[1], "w").write(str(s.getsockname()[1]))',
    'uvicorn.Server(uvicorn.Config("server.main:app", log_level="error")).run(sockets=[s])',
  ].join('\n'), join(temp, 'port')], { ...settings, stdio: 'inherit' })
  const portFile = join(temp, 'port')
  for (let i = 0; i < 100 && !existsSync(portFile) && server.exitCode === null; i++) await delay(50)
  const origin = 'http://127.0.0.1:' + readFileSync(portFile, 'utf8')
  const api = origin + '/api/v1'
  await expect.poll(async () => {
    const res = await fetch(api + '/auth/me').catch(() => undefined)
    return res?.status
  }, { timeout: 15_000 }).toBe(401)
  const endpoints = [
    ['admin', '办公电脑 A'], ['xiaolin', '办公电脑 B'], ['xiaoyu', '测试电脑 C'], ['xiaozhou', '备用电脑 D'],
  ]
  const profiles = []
  async function send(path, body, token) {
    const headers = { 'Content-Type': 'application/json' }
    if (token) headers.Authorization = 'Bearer ' + token
    const result = await fetch(api + path, { method: body ? 'POST' : 'GET', headers, body: JSON.stringify(body) })
    if (!result.ok) throw new Error(path + ' HTTP ' + result.status)
    return result.status === 204 ? null : result.json()
  }
  run('server.cli', 'create-user', 'admin', '--role', 'admin')

  process.env.API_TARGET = origin
  web = await createServer({ server: { port: 0, host: '127.0.0.1' } })
  await web.listen()
  browser = await chromium.launch({ channel: process.env.PW_CHANNEL || undefined })
  const page = await browser.newPage({ viewport: { width: 1440, height: 940 } })
  page.setDefaultTimeout(10000)
  const button = name => page.getByRole('button', { name, exact: true })
  const shot = name => page.screenshot({ path: join(shots, name + '.png'), animations: 'disabled' })
  await page.goto(web.resolvedUrls.local[0])
  await page.getByLabel('账号').fill('admin')
  await page.getByLabel('密码').fill(password)
  await button('登录').click()
  await button('用户管理').click()
  const users = page.getByRole('region', { name: '用户列表' })
  const shortPassword = randomBytes(1).toString('hex')[0]
  const secrets = {
    admin: password,
    xiaolin: shortPassword,
    xiaoyu: ' ' + randomBytes(600).toString('hex') + ' ',
    xiaozhou: randomBytes(24).toString('hex'),
  }
  for (const [username, alias] of endpoints) {
    const secret = secrets[username]
    if (username !== 'admin') {
      await button('新建用户').click()
      const dialog = page.getByRole('dialog')
      await dialog.getByLabel('账号', { exact: true }).fill(username)
      await dialog.getByLabel('密码', { exact: true }).fill(secret)
      await button('确认创建').click()
      await expect(dialog).toBeHidden()
    }
    await expect(users.getByText(username, { exact: true })).toBeVisible()
    const common = { device_id: randomUUID(), installation_key: randomUUID(), app_version: '1.0.0', updater_version: '1.0.0', platform: 'windows', arch: 'x64' }
    const { token, member } = await send('/ingest/login', { ...common, alias, username, password: secret })
    expect(member).toBe(username)
    profiles.push({ common, token })
    if (profiles.length < endpoints.length) await send('/ingest/heartbeat', { ...common, last_policy_revision: 0 }, token)
  }
  const temporaryUser = '临时用户/测试?#'
  const replacement = randomBytes(24).toString('hex')
  const dialog = page.getByRole('dialog')
  const temporaryRow = users.getByRole('row').filter({ hasText: temporaryUser })
  await button('新建用户').click()
  await dialog.getByLabel('账号', { exact: true }).fill(temporaryUser)
  await dialog.getByLabel('密码', { exact: true }).fill(password)
  await button('确认创建').click()
  await temporaryRow.getByRole('button', { name: '编辑' }).click()
  await dialog.getByLabel('新密码').fill(replacement)
  await dialog.getByRole('checkbox', { name: '启用账号' }).uncheck()
  await button('保存修改').click()
  await expect(temporaryRow.getByText('已停用')).toBeVisible()
  await temporaryRow.getByRole('button', { name: '编辑' }).click()
  await dialog.getByRole('checkbox', { name: '启用账号' }).check()
  await button('保存修改').click()
  await expect(temporaryRow.getByText('已启用')).toBeVisible()
  const memberPage = await browser.newPage()
  await memberPage.goto(web.resolvedUrls.local[0])
  await memberPage.getByLabel('账号').fill(temporaryUser)
  await memberPage.getByLabel('密码').fill(replacement)
  await memberPage.getByRole('button', { name: '登录', exact: true }).click()
  await expect(memberPage.getByRole('button', { name: '设备列表' })).toBeVisible()
  await temporaryRow.getByRole('button', { name: '删除' }).click()
  await button('确认删除').click()
  await expect(temporaryRow).toHaveCount(0)
  await memberPage.reload()
  await expect(memberPage.getByRole('button', { name: '登录', exact: true })).toBeVisible()
  await memberPage.close()
  await page.locator('.el-message').last().waitFor({ state: 'hidden' })
  await shot('users')
  await button('设备列表').click()
  await expect(page.getByText('办公电脑 A')).toBeVisible()
  await button('版本管理').click()
  await button('新建版本').click()
  await page.getByLabel('完整更新包').setInputFiles(join(temp, 'AutoMagic-1.1.0-win-x64.zip'))
  await page.getByLabel('签名清单').setInputFiles(join(temp, 'AutoMagic-1.1.0-win-x64.json'))
  await page.getByLabel('更新说明').fill('第一阶段测试发布，验证客户端更新状态和版本展示。')
  await button('校验并创建草稿').click()
  await button('预览发布').click()
  await expect(page.getByText('其中未在线')).toContainText('1')
  await button('确认全量发布').click()
  await expect(page.getByText('办公电脑 B')).toBeVisible()
  for (const [i, stage] of ['WAITING_IDLE', 'SUCCEEDED', 'DOWNLOADING'].entries()) {
    const { common, token } = profiles[i]
    const { release_id } = await send('/updates/check', undefined, token)
    const actual_version = stage === 'SUCCEEDED' ? '1.1.0' : '1.0.0'
    await send('/ingest/update-events', {
      device_id: common.device_id, release_id, policy_revision: 1, sequence: 1, update_id: randomUUID(),
      from_version: '1.0.0', target_version: '1.1.0', actual_version, stage, occurred_at: new Date().toISOString(),
    }, token)
    await send('/ingest/heartbeat', { ...common, app_version: actual_version, last_policy_revision: 1 }, token)
  }
  await page.getByRole('dialog').getByRole('button', { name: '刷新' }).click()
  await expect(page.getByText('已成功')).toBeVisible()
  await page.locator('.el-message').last().waitFor({ state: 'hidden' })
  await shot('release')
  await page.keyboard.press('Escape')
  await button('设备列表').click()
  await expect(page.getByText('等待空闲')).toBeVisible()
  await expect(page.getByText('已成功')).toBeVisible()
  await expect(page.getByText('下载中')).toBeVisible()
  await expect(page.getByText('结果未知')).toBeVisible()
  await shot('devices')

  // Use the authenticated sender and real SSE invalidations, without opening Hubstudio.
  const machine = profiles[0]
  const runtime = { cpu_percent: 26, available_mb: 5120, max_concurrency: 3, running: 1, queued: 0 }
  const runtimeBeat = () => send('/ingest/heartbeat', { ...machine.common, last_policy_revision: 1, runtime }, machine.token)
  await runtimeBeat()
  const row = page.locator('tbody tr').filter({ hasText: '办公电脑 A' })
  await expect(row.getByText('运行 1 · 排队 0')).toBeVisible({ timeout: 3000 })
  const sample = {
    run_id: randomBytes(16).toString('hex'), batch_id: randomBytes(16).toString('hex'),
    row_number: 2, workflow_id: 'registration', version: '1.0.0',
  }
  const events = ['queue', 'prepare', 'authorize', 'open', 'connect', 'execute', 'verify', 'close', 'finish'].map((step, i) => ({
    ...sample, step, status: step === 'queue' ? 'queued' : step === 'finish' ? 'previewed' : 'running',
    sequence: i + 1, occurred_at: new Date(Date.now() - (8 - i) * 1000).toISOString(),
  }))
  const report = events => send('/ingest/task-events', { device_id: machine.common.device_id, events }, machine.token)
  await report(events.slice(0, 6))
  await row.getByRole('button', { name: '任务', exact: true }).click()
  await expect(page.getByText('执行工作流')).toBeVisible()
  await button('查看步骤').click()
  const timeline = page.getByRole('list', { name: '执行时间线' })
  await expect(timeline.getByRole('listitem')).toHaveCount(6)
  await report(events.slice(5)) // A repeated event is acknowledged only once.
  runtime.running = 0
  await runtimeBeat()
  await expect(timeline.getByRole('listitem')).toHaveCount(9, { timeout: 3000 })
  await expect(timeline.getByText('预览已核对')).toBeVisible()
  await shot('timeline')
  await page.keyboard.press('Escape')
  const adsRun = { ...sample, run_id: randomBytes(16).toString('hex'), workflow_id: 'ads-onboarding' }
  await report([
    { ...adsRun, sequence: 1, step: 'ads_api', status: 'running', occurred_at: new Date().toISOString() },
    { ...adsRun, sequence: 2, step: 'finish', status: 'api_approved', occurred_at: new Date().toISOString() },
  ])
  await page.getByLabel('任务状态').selectOption('api_approved')
  await expect(page.locator('tbody tr')).toHaveCount(1)
  await expect(page.locator('tbody tr')).toContainText('API 权限已获批')
  await button('查看步骤').click()
  await expect(timeline.getByText('Ads API 接入')).toBeVisible()
  await expect(timeline.getByText('API 权限已获批')).toBeVisible()
  await page.keyboard.press('Escape')
  await button('设备列表').click()
  await expect(row.getByText('空闲', { exact: true })).toBeVisible()

  // A visible dashboard must react to logout and switch without a manual reload.
  await row.getByRole('button', { name: '详情' }).click()
  const detail = page.getByRole('dialog')
  await expect(detail.getByText('在线', { exact: true })).toBeVisible()
  const started = Date.now()
  await send('/ingest/logout', {}, machine.token)
  await expect(detail.getByText('未登录', { exact: true })).toBeVisible({timeout: 3000})
  await expect(detail.getByText('离线', { exact: true })).toBeVisible({timeout: 3000})
  console.log('退出至页面离线用时', Date.now() - started, 'ms')
  await page.keyboard.press('Escape')
  const second = { ...machine.common, device_id: randomUUID() }
  const switched = await send('/ingest/login', { ...second, alias: '办公电脑 A', username: 'xiaoyu', password: secrets.xiaoyu })
  await send('/ingest/heartbeat', { ...second, last_policy_revision: 1 }, switched.token)
  await expect(row.getByText('xiaoyu', { exact: true })).toBeVisible({timeout: 3000})
  await expect(row.getByText('在线', {exact:true})).toBeVisible({timeout: 3000})
  await expect(page.locator('tbody tr')).toHaveCount(4)
  await expect(row).toHaveCount(1)
  await send('/ingest/logout', {}, switched.token)
  await expect(row.getByText('未登录', {exact:true})).toBeVisible({timeout: 3000})
  await expect(row.getByText('离线', {exact:true})).toBeVisible({timeout: 3000})
  await button('退出登录').click()
  await page.getByLabel('账号').fill('xiaolin')
  await page.getByLabel('密码').fill(shortPassword)
  await button('登录').click()
  await expect(page.getByText('办公电脑 B')).toBeVisible()
  await expect(button('用户管理')).toHaveCount(0)
  await expect(page.getByText('办公电脑 A')).toHaveCount(0)
  await button('任务记录').click()
  await expect(page.getByText('暂无任务记录')).toBeVisible()
  await button('退出登录').click()
  await expect(page.getByLabel('账号')).toBeVisible()
  console.log('通过真实 HTTP 登录、用户新建编辑及删除、客户端登录、上传、预览、发布、设备监控、任务步骤与账号隔离。测试截图保存在', shots)
} finally {
  await browser?.close()
  await web?.close()
  if (server?.exitCode === null) {
    const exit = new Promise(resolve => server.once('exit', resolve))
    server.kill()
    await exit
  }
  rmSync(temp, { recursive: true, force: true })
}
