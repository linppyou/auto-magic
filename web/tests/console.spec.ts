import { expect, test, type Page } from '@playwright/test'
import { readFile } from 'node:fs/promises'

const device = {
  device_id: '3aac7c08-29dd-4a82-9828-e8f8e8e2ebc6', alias: '办公室电脑', member: '小林',
  platform: 'windows', arch: 'x64', status: 'ONLINE', last_seen_at: '2026-12-28T06:23:01Z',
  app_version: '1.0.0', updater_version: '1.0.0', target_version: '1.1.0', stage: 'WAITING_IDLE', error_code: null,
}
const devices = [
  device,
  { ...device, device_id: '2', alias: '设计电脑', status: 'OFFLINE', stage: 'DOWNLOADING' },
  { ...device, device_id: '3', alias: '新电脑', status: 'NEVER', stage: null, app_version: null, last_seen_at: null },
  { ...device, device_id: '4', alias: '备用电脑', stage: 'ROLLED_BACK', error_code: 'UPDATE_ROLLED_BACK' },
  { ...device, device_id: '5', alias: '测试电脑', app_version: '1.1.0', stage: 'SUCCEEDED' },
]

function list(items: unknown[]) { return { items, total: items.length, page: 1, page_size: 20 } }
test('管理员发布开户工作流与切换默认版本，成员只能使用', async ({ page }) => {
  await mockAuth(page, 'admin')
  await page.route('**/api/v1/dashboard/devices**', route => route.fulfill({ json: list([]) }))
  const definition = JSON.parse(await readFile('../deploy/automa/extension/ads-onboarding.automa.json', 'utf8'))
  delete definition.drawflow.nodes[0].data.adsSchema
  definition.globalData = 'local input'
  const version = { workflow_id: 'ads-onboarding', version: '1.0.0', digest: 'b'.repeat(64),
    published_at: new Date().toISOString(), published_by: 'xiaolin' }
  const versions = [version]
  let active = version.version
  let revision = 1
  await page.route('**/api/v1/admin/workflows**', async route => {
    const req = route.request()
    if (req.method() === 'GET') return route.fulfill({ json: {
      ...list(versions), current_version: active, revision,
    } })
    const input = req.postDataJSON()
    expect(req.headers()['x-csrf-token']).toBe('csrf-test')
    expect(input.expected_revision).toBe(revision)
    if (req.url().endsWith('/publish')) {
      expect(input.graph.nodes.map((n: { label: string }) => n.label)).toHaveLength(7)
      expect(input.graph.schemaVersion).toBeUndefined()
      expect(JSON.stringify(input)).not.toContain('local input')
      expect(JSON.stringify(input)).not.toContain('description')
      active = input.version
      versions.unshift({ ...version, version: active })
    } else {
      expect(req.url()).toContain('/ads-onboarding/1.0.0/activate')
      active = '1.0.0'
    }
    revision += 1
    return route.fulfill({ json: { revision } })
  })
  await page.goto('/')
  await page.getByRole('button', { name: '工作流', exact: true }).click()
  await page.getByRole('button', { name: '发布工作流' }).click()
  await page.getByPlaceholder('例如 1.0.0').fill('1.0.1')
  await page.locator('input[type=file]').setInputFiles({
    name: 'ads-onboarding.automa.json', mimeType: 'application/json', buffer: Buffer.from(JSON.stringify(definition)),
  })
  await page.getByRole('button', { name: '发布给所有成员' }).click()
  await expect(page.getByText('当前版本 1.0.1')).toBeVisible()
  await page.getByRole('button', { name: '设为默认' }).click()
  await page.getByRole('button', { name: '确认切换' }).click()
  await expect(page.getByText('当前版本 1.0.0')).toBeVisible()
  await mockAuth(page, 'member')
  await page.reload()
  await expect(page.getByRole('button', { name: '设备列表' })).toBeVisible()
  await expect(page.getByRole('button', { name: '工作流', exact: true })).toHaveCount(0)
})

test('管理员确认后发布签名插件，成员看不到发布入口', async ({ page }) => {
  await mockAuth(page, 'admin')
  await page.route('**/api/v1/dashboard/devices**', route => route.fulfill({ json: list([]) }))
  await page.route('**/api/v1/admin/workflows**', route => route.fulfill({
    json: { ...list([]), current_version: null, revision: 0 },
  }))
  let attempts = 0
  await page.route('**/api/v1/admin/plugins/automa/releases', route => {
    const req = route.request()
    expect(req.method()).toBe('POST')
    expect(req.headers()['x-csrf-token']).toBe('csrf-test')
    expect(req.headers()['content-type']).toMatch(/^multipart\/form-data; boundary=/)
    expect(req.postData()).toContain('name="package"; filename="automa-0.3.18.zip"')
    expect(req.postData()).toContain('name="metadata"; filename="automa-0.3.18.json"')
    expect(req.postData()).toContain('name="changelog"\r\n\r\n修复页面识别\r\n')
    attempts++
    if (attempts === 1) return route.fulfill({ status: 422, json: { detail: '插件签名校验失败' } })
    return route.fulfill({ json: {
      version: '0.3.18', revision: 1, protocol: 1, min_client: '1.0.31', max_client: '1.1.0',
    } })
  })
  await page.goto('/')
  await page.getByRole('button', { name: '工作流', exact: true }).click()
  await page.getByRole('button', { name: '发布插件', exact: true }).click()
  const dialog = page.getByRole('dialog', { name: '发布 Automa 插件' })
  const publish = dialog.getByRole('button', { name: '校验并发布插件' })
  await expect(publish).toBeDisabled()
  await dialog.getByLabel('插件包（ZIP）').setInputFiles({
    name: 'automa-0.3.18.zip', mimeType: 'application/zip', buffer: Buffer.from('zip'),
  })
  await dialog.getByLabel('签名清单（JSON）').setInputFiles({
    name: 'automa-0.3.18.json', mimeType: 'application/json', buffer: Buffer.from('{}'),
  })
  await dialog.getByLabel('更新说明').fill(' 修复页面识别 ')
  await expect(publish).toBeDisabled()
  expect(attempts).toBe(0)
  await dialog.getByRole('checkbox', { name: /我确认发布后/ }).check()
  await publish.click()
  await expect(dialog.getByRole('alert')).toHaveText('插件签名校验失败')
  await publish.click()
  await expect(dialog.getByRole('status')).toContainText('Automa 插件 v0.3.18 已发布')
  await expect(dialog.getByText('v1.0.31 至 v1.1.0')).toBeVisible()
  await dialog.getByRole('button', { name: '完成' }).click()
  await expect(dialog).toBeHidden()
  expect(attempts).toBe(2)

  await mockAuth(page, 'member')
  await page.reload()
  await expect(page.getByRole('button', { name: '设备列表' })).toBeVisible()
  await expect(page.getByRole('button', { name: '发布插件', exact: true })).toHaveCount(0)
})

test('原生画布保留自定义动作，缺少格式标记时阻止静默降级', async ({ page }) => {
  await mockAuth(page, 'admin')
  await page.route('**/api/v1/dashboard/devices**', route => route.fulfill({ json: list([]) }))
  const definition = JSON.parse(await readFile('../deploy/automa/extension/ads-onboarding.automa.json', 'utf8'))
  const nodes = definition.drawflow.nodes
  const actions = { 'business.next': 'Continue' }
  nodes.find((node: { label: string }) => node.label === 'ads-business').data.actions = actions
  let published = false
  await page.route('**/api/v1/admin/workflows**', async route => {
    if (route.request().method() === 'GET') return route.fulfill({ json: {
      ...list([]), current_version: published ? '2.0.1' : null, revision: Number(published),
    } })
    const { graph } = route.request().postDataJSON()
    expect(graph.schemaVersion).toBe(2)
    expect(graph.nodes.find((node: { label: string }) => node.label === 'ads-business').data).toEqual({ actions })
    expect(JSON.stringify(graph)).not.toContain('description')
    published = true
    return route.fulfill({ json: { revision: 1 } })
  })
  await page.goto('/')
  await page.getByRole('button', { name: '工作流', exact: true }).click()
  await page.getByRole('button', { name: '发布工作流' }).click()
  await page.getByPlaceholder('例如 1.0.0').fill('2.0.1')
  const upload = (value: unknown) => page.locator('input[type=file]').setInputFiles({
    name: 'ads-onboarding.automa.json', mimeType: 'application/json', buffer: Buffer.from(JSON.stringify(value)),
  })
  const unmarked = structuredClone(definition)
  delete unmarked.drawflow.nodes[0].data.adsSchema
  await upload(unmarked)
  await expect(page.getByRole('alert')).toContainText('请检查工作流文件格式')
  const publish = page.getByRole('button', { name: '发布给所有成员' })
  await expect(publish).toBeDisabled()
  await upload(definition)
  await expect(page.getByText(/旧客户端只能使用/)).toBeVisible()
  await publish.click()
  await expect(page.getByText('当前版本 2.0.1')).toBeVisible()
})

test('发布可编辑工作流时保留动作定义和格式版本', async ({ page }) => {
  await mockAuth(page, 'admin')
  await page.route('**/api/v1/dashboard/devices**', route => route.fulfill({ json: list([]) }))
  const graph = {
    schemaVersion: 2,
    nodes: [
      { id: 'start', label: 'trigger', data: { type: 'manual' } },
      { id: 'click', label: 'ads-action', data: { control: 'business.next', label: 'Continue' } },
    ],
    edges: [{ source: 'start', target: 'click', sourceHandle: 'start-output-1', targetHandle: 'click-input-1' }],
  }
  let published = false
  await page.route('**/api/v1/admin/workflows**', async route => {
    if (route.request().method() === 'GET') return route.fulfill({ json: {
      ...list([]), current_version: published ? '2.0.0' : null, revision: Number(published),
    } })
    expect(route.request().postDataJSON()).toEqual({ expected_revision: 0, version: '2.0.0', graph })
    published = true
    return route.fulfill({ json: { revision: 1 } })
  })
  await page.goto('/')
  await page.getByRole('button', { name: '工作流', exact: true }).click()
  await page.getByRole('button', { name: '发布工作流' }).click()
  await page.getByPlaceholder('例如 1.0.0').fill('2.0.0')
  await page.locator('input[type=file]').setInputFiles({
    name: 'ads-onboarding.automa.json', mimeType: 'application/json',
    buffer: Buffer.from(JSON.stringify({ drawflow: graph, globalData: 'local input' })),
  })
  await expect(page.getByText('1 个业务节点')).toBeVisible()
  await page.getByRole('button', { name: '发布给所有成员' }).click()
  await expect(page.getByText('当前版本 2.0.0')).toBeVisible()
})

async function mockAuth(page: Page, role: 'admin' | 'member', signedIn = true) {
  await page.route('**/api/v1/dashboard/presence', route => route.fulfill({ status: 204 }))
  const user = { username: 'xiaolin', role, csrf_token: 'csrf-test' }
  await page.route('**/api/v1/auth/**', async route => {
    if (route.request().url().endsWith('/logout')) {
      expect(route.request().headers()['x-csrf-token']).toBe(user.csrf_token)
      return route.fulfill({ status: 204 })
    }
    if (route.request().url().endsWith('/me') && !signedIn) return route.fulfill({ status: 401, json: { detail: '未登录' } })
    return route.fulfill({ json: user })
  })
}

test('登录、筛选、详情、刷新失败保留原列表、登出', async ({ page }, testInfo) => {
  await mockAuth(page, 'member', false)
  let failure = false
  let params = new URLSearchParams()
  await page.route('**/api/v1/dashboard/devices**', async route => {
    if (failure) return route.fulfill({ status: 503, json: { detail: '服务不可用' } })
    params = new URL(route.request().url()).searchParams
    const rows = devices.filter(d => !params.has('status') || params.get('status') === d.status)
    return route.fulfill({ json: list(rows) })
  })
  await page.goto('/')
  await expect(page.getByRole('heading', { name: '登录控制台' })).toBeVisible()
  const art = page.locator('.workflow-art')
  await art.evaluate((image: HTMLImageElement) => image.decode())
  const illustration = await art.boundingBox()
  expect(illustration!.width / page.viewportSize()!.width).toBeCloseTo(0.618, 2)
  await expect(page.locator('link[rel="icon"]')).toHaveAttribute('href', '/favicon.svg')
  await page.screenshot({ path: testInfo.outputPath('login.png') })
  await page.getByLabel('账号').fill('xiaolin')
  await page.getByLabel('密码').fill('example')
  await page.getByRole('button', { name: '登录' }).click()
  await expect(page.getByText('办公室电脑')).toBeVisible()
  await expect(page.getByText('版本管理')).toHaveCount(0)
  await expect(page.getByText('用户管理')).toHaveCount(0)
  await page.screenshot({ path: testInfo.outputPath('devices.png') })
  await page.getByLabel('设备或成员').fill('电脑')
  await page.getByLabel('实际版本').fill('1.0.0')
  await page.getByRole('button', { name: '离线', exact: true }).click()
  await expect(page.getByText('办公室电脑')).toHaveCount(0)
  expect(params.get('version')).toBe('1.0.0')
  expect(params.get('q')).toBe('电脑')
  await expect(page.getByText('结果未知')).toBeVisible()
  await page.getByRole('button', { name: '详情' }).click()
  await expect(page.getByText('更新器版本')).toBeVisible()
  await page.keyboard.press('Escape')
  failure = true
  await page.getByRole('button', { name: '刷新' }).click()
  await expect(page.getByRole('alert')).toContainText('保留上次数据')
  await expect(page.getByText('设计电脑')).toBeVisible()
  await page.getByRole('button', { name: '退出登录' }).click()
  await expect(page.getByRole('heading', { name: '登录控制台' })).toBeVisible()
})

test('创建签名草稿、编辑、预览过期、重新预览、重试发布、逐台结果', async ({ page }, testInfo) => {
  await mockAuth(page, 'admin')
  await page.route('**/api/v1/dashboard/devices**', route => route.fulfill({ json: list([]) }))
  const release = {
    id: 'rel1', version: '1.1.0', platform: 'windows', arch: 'x64', channel: 'stable', status: 'DRAFT',
    created_by: 'xiaolin', created_at: '2026-12-28T06:23:01Z', published_at: null as string | null,
    revision: 1, size: 1024, sha256: 'a'.repeat(64), changelog: '首次上传',
  }
  let created = false
  let previews = 0
  const keys: string[] = []
  await page.route('**/api/v1/admin/releases**', async route => {
    const req = route.request()
    const url = new URL(req.url())
    if (req.method() === 'GET') {
      if (url.pathname.endsWith('/devices')) return route.fulfill({ json: list(devices) })
      if (url.pathname.endsWith('/rel1')) return route.fulfill({ json: release })
      return route.fulfill({ json: list(created ? [release] : []) })
    }
    expect(req.headers()['x-csrf-token']).toBe('csrf-test')
    if (req.method() === 'PATCH') release.changelog = req.postDataJSON().changelog
    else if (url.pathname.endsWith('/preview')) {
      previews++
      return route.fulfill({ json: { preview_revision: String(previews), total: 5, offline: 2, incompatible: 1 } })
    } else if (url.pathname.endsWith('/publish')) {
      expect(req.postDataJSON().preview_revision).toBe(String(previews))
      keys.push(req.headers()['idempotency-key'])
      if (keys.length === 1) return route.fulfill({ status: 409, json: { detail: '预览过期' } })
      if (keys.length === 2) return route.fulfill({ status: 503, json: { detail: '服务暂时不可用' } })
      release.status = 'ACTIVE'
      release.published_at = new Date().toISOString()
    } else {
      for (const field of ['package', 'metadata', 'changelog']) expect(req.postData()).toContain('name="' + field + '"')
      created = true
    }
    return route.fulfill({ json: release })
  })
  await page.goto('/')
  await page.getByRole('button', { name: '版本管理' }).click()
  await page.getByRole('button', { name: '新建版本' }).click()
  await page.getByLabel('完整更新包').setInputFiles({ name: 'app.zip', mimeType: 'application/zip', buffer: Buffer.from('zip') })
  await page.getByLabel('签名清单').setInputFiles({ name: 'metadata.json', mimeType: 'application/json', buffer: Buffer.from('{}') })
  await page.getByLabel('更新说明').fill('首次上传')
  await page.getByRole('button', { name: '校验并创建草稿' }).click()
  await expect(page.getByText('签名已校验')).toBeVisible()
  await page.getByLabel('更新说明').fill('<em>修复列表</em>')
  await page.getByRole('button', { name: '保存修改' }).click()
  await page.getByRole('button', { name: '预览发布' }).click()
  await expect(page.getByText('<em>修复列表</em>')).toBeVisible()
  await page.screenshot({ path: testInfo.outputPath('preview.png') })
  const publish = page.getByRole('button', { name: '确认全量发布' })
  await publish.click()
  await expect(page.getByText('预览过期')).toBeVisible()
  await page.getByRole('button', { name: '预览发布' }).click()
  await publish.click()
  await expect(page.getByText('服务暂时不可用')).toBeVisible()
  await publish.click()
  await expect(page.getByText('办公室电脑')).toBeVisible()
  expect(keys[0]).toBeTruthy()
  expect(keys[0]).not.toBe(keys[1])
  expect(keys[2]).toBe(keys[1])
})

test('窄屏下设备卡片和详情不溢出', async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 820, height: 960 })
  await mockAuth(page, 'admin')
  await page.route('**/api/v1/dashboard/devices**', route => route.fulfill({ json: list([device]) }))
  await page.goto('/')
  await expect(page.getByText('办公室电脑')).toBeVisible()
  await expect(page.getByRole('button', { name: '详情' })).toBeInViewport()
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(820)
  await page.setViewportSize({ width: 375, height: 812 })
  await page.screenshot({ path: testInfo.outputPath('mobile.png') })
  await page.getByRole('button', { name: '详情' }).click()
  await expect(page.getByText(device.device_id)).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(375)
})

test('定时刷新能感知会话过期并清除设备记录', async ({ page }) => {
  await page.clock.install()
  await mockAuth(page, 'admin')
  let expired = false
  await page.route('**/api/v1/dashboard/devices**', route => {
    if (expired) return route.fulfill({ status: 401, json: { detail: '请重新登录' } })
    return route.fulfill({ json: list([device]) })
  })
  await page.goto('/')
  await expect(page.getByText('办公室电脑')).toBeVisible()
  expired = true
  await page.clock.fastForward(11000)
  await expect(page.getByText('登录已过期，请重新登录')).toBeVisible()
  await expect(page.getByText('办公室电脑')).toHaveCount(0)
})

const installer = {
  version: '1.1.0', filename: 'AutoMagic_Setup.exe', size: 90 * 1024 * 1024,
  sha256: 'da3543c10f1d981c581910c1ad41fde7206635a899a9602360ed25a912ece709',
  url: '/api/v1/downloads/client/file',
}

test('未登录可查看安装包、复制校验值，下载链接始终为同源固定路径', async ({ page }, testInfo) => {
  await mockAuth(page, 'member', false)
  await page.route('**/api/v1/downloads/client', route => route.fulfill({
    json: { ...installer, url: 'https://example.invalid/untrusted.exe' },
  }))
  await page.addInitScript(() => Object.defineProperty(navigator, 'clipboard', {
    value: { writeText: async (text: string) => { document.body.dataset.copied = text } },
  }))
  await page.goto('/')
  await expect(page.getByRole('button', { name: '下载 Windows 客户端' })).toBeVisible()
  await page.screenshot({ path: testInfo.outputPath('login-download.png') })
  await page.getByRole('button', { name: '下载 Windows 客户端' }).click()
  const dialog = page.getByRole('dialog')
  await expect(dialog.getByText('版本 1.1.0 · 90.0 MB')).toBeVisible()
  await expect(dialog.getByText(/账号和密码登录客户端/)).toBeVisible()
  await expect(dialog.getByText(installer.sha256)).toBeVisible()
  await dialog.getByRole('button', { name: '复制 SHA-256' }).click()
  await expect(page.locator('body')).toHaveAttribute('data-copied', installer.sha256)
  const link = dialog.getByRole('link', { name: '下载安装包' })
  await expect(link).toHaveAttribute('href', installer.url)
  await expect(link).toHaveAttribute('download', '')
  await page.keyboard.press('Escape')
  await expect(page.getByRole('heading', { name: '登录控制台' })).toBeVisible()
})

test('已登录下载入口兼容小屏，安装包缺失或接口异常可重试', async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 320, height: 740 })
  await mockAuth(page, 'admin')
  await page.route('**/api/v1/dashboard/devices**', route => route.fulfill({ json: list([device]) }))
  let attempt = 0
  await page.route('**/api/v1/downloads/client', route => {
    attempt++
    if (attempt === 1) return route.fulfill({ status: 404 })
    if (attempt === 2) return route.fulfill({ status: 503 })
    if (attempt === 3) return route.fulfill({ json: { ...installer, sha256: 'invalid' } })
    return route.fulfill({ json: installer })
  })
  await page.goto('/')
  await page.getByRole('button', { name: '下载客户端' }).click()
  const dialog = page.getByRole('dialog')
  await expect(dialog.getByText('安装包尚未发布，请稍后再来。')).toBeVisible()
  await expect(dialog.getByRole('link')).toHaveCount(0)
  for (let i = 0; i < 2; i++) {
    await dialog.getByRole('button', { name: '重试' }).click()
    await expect(dialog.getByRole('alert')).toContainText('无法获取安装包信息')
    await expect(dialog.getByRole('link')).toHaveCount(0)
  }
  await dialog.getByRole('button', { name: '重试' }).click()
  await expect(dialog.getByText(installer.filename)).toBeVisible()
  await expect(dialog.getByRole('link')).toHaveAttribute('href', installer.url)
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(320)
  await page.screenshot({ path: testInfo.outputPath('download-mobile.png'), animations: 'disabled' })
})

test('新建成员密码必填且原样提交，重名与 CSRF 校验生效', async ({ page }, testInfo) => {
  await mockAuth(page, 'admin')
  await page.route('**/api/v1/dashboard/devices**', route => route.fulfill({ json: list([]) }))
  const accounts = [
    { username: 'xiaolin', role: 'admin', enabled: true },
    { username: 'xiaozhou', role: 'member', enabled: false },
  ]
  let submits = 0
  const password = crypto.randomUUID()[0]
  const longPassword = ' ' + crypto.randomUUID().repeat(30) + ' '
  await page.route('**/api/v1/admin/users**', route => {
    const req = route.request()
    if (req.method() === 'GET') return route.fulfill({ json: list(accounts) })
    submits++
    expect(req.method()).toBe('POST')
    expect(req.headers()['x-csrf-token']).toBe('csrf-test')
    const payload = req.postDataJSON()
    expect(Object.keys(payload).sort()).toEqual(['password', 'username'])
    expect(payload.password === (submits === 1 ? longPassword : password)).toBe(true)
    if (accounts.some(item => item.username === payload.username)) return route.fulfill({ status: 409 })
    const created = { username: payload.username, role: 'member', enabled: true }
    accounts.push(created)
    return route.fulfill({ json: created })
  })
  await page.goto('/')
  await expect(page.getByText(/使用账号和密码登录客户端后/)).toBeVisible()
  await page.getByRole('button', { name: '用户管理' }).click()
  await expect(page.getByText('已停用')).toBeVisible()
  const add = page.getByRole('button', { name: '新建用户' })
  await add.click()
  const dialog = page.getByRole('dialog')
  const username = dialog.getByLabel('账号', { exact: true })
  const secret = dialog.getByLabel('密码', { exact: true })
  const confirm = dialog.getByRole('button', { name: '确认创建' })
  await username.fill('xiaolin')
  await page.screenshot({ path: testInfo.outputPath('new-user.png'), animations: 'disabled' })
  await confirm.click()
  await expect(secret).toBeFocused()
  expect(submits).toBe(0)
  await secret.fill(longPassword)
  await confirm.click()
  await expect(dialog.getByRole('alert')).toContainText('账号已存在')
  await username.fill('  xiaoyu  ')
  await secret.fill(password)
  await confirm.click()
  await expect(dialog).toBeHidden()
  await expect(page.getByRole('row').filter({ hasText: 'xiaoyu' })).toContainText('普通成员')
  expect(submits).toBe(2)
  await page.setViewportSize({ width: 320, height: 740 })
  await expect(add).toBeVisible()
  await page.screenshot({ path: testInfo.outputPath('users-narrow.png'), animations: 'disabled' })
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(320)
  await add.click()
  await expect(secret).toHaveValue('')
  await expect(username).toHaveValue('')
  await expect(confirm).toBeInViewport()
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(320)
})

test('编辑成员密码与状态，确认删除及保护当前账号', async ({ page }) => {
  await mockAuth(page, 'admin')
  await page.route('**/api/v1/dashboard/devices**', route => route.fulfill({ json: list([]) }))
  const admin = { username: 'xiaolin', role: 'admin', enabled: true }
  const member = { username: '小周 / ?#', role: 'member', enabled: true }
  let accounts = [admin, member]
  const password = ' ' + crypto.randomUUID() + ' '
  const patches: { enabled?: boolean; password?: string }[] = []
  let deletes = 0
  await page.route('**/api/v1/admin/users**', route => {
    const req = route.request()
    if (req.method() === 'GET') return route.fulfill({ json: list(accounts) })
    expect(new URL(req.url()).searchParams.get('username')).toBe(member.username)
    expect(req.headers()['x-csrf-token']).toBe('csrf-test')
    if (req.method() === 'PATCH') {
      const changes = req.postDataJSON()
      patches.push(changes)
      member.enabled = changes.enabled ?? member.enabled
      return route.fulfill({ json: member })
    }
    expect(req.method()).toBe('DELETE')
    deletes++
    if (deletes === 1) return route.fulfill({ status: 503, json: { detail: '服务暂不可用' } })
    accounts = [admin]
    return route.fulfill({ status: 204 })
  })
  await page.setViewportSize({ width: 320, height: 740 })
  await page.goto('/')
  await page.getByRole('button', { name: '用户管理' }).click()
  const adminRow = page.getByRole('row').filter({ hasText: admin.username })
  const memberRow = page.getByRole('row').filter({ hasText: member.username })
  const dialog = page.getByRole('dialog')
  const status = dialog.getByRole('checkbox', { name: '启用账号' })
  const secret = dialog.getByLabel('新密码')
  const save = dialog.getByRole('button', { name: '保存修改' })
  await expect(adminRow.getByRole('button', { name: '删除' })).toBeDisabled()
  await adminRow.getByRole('button', { name: '编辑' }).click()
  await expect(status).toBeDisabled()
  await dialog.getByRole('button', { name: '取消' }).click()
  await expect(dialog).toBeHidden()

  await memberRow.getByRole('button', { name: '编辑' }).click()
  await expect(dialog.getByText(member.username, { exact: true })).toBeVisible()
  await expect(save).toBeDisabled()
  await status.uncheck()
  await save.click()
  await expect(dialog).toBeHidden()
  await expect(memberRow.getByText('已停用')).toBeVisible()
  expect(patches).toEqual([{ enabled: false }])

  await memberRow.getByRole('button', { name: '编辑' }).click()
  await expect(secret).toHaveValue('')
  await secret.fill(password)
  await save.click()
  await expect(dialog).toBeHidden()
  expect(Object.keys(patches[1])).toEqual(['password'])
  expect(patches[1].password === password).toBe(true)

  const remove = memberRow.getByRole('button', { name: '删除' })
  const confirm = dialog.getByRole('button', { name: '确认删除' })
  await remove.click()
  await expect(dialog.getByText(member.username, { exact: true })).toBeVisible()
  await dialog.getByRole('button', { name: '取消' }).click()
  await expect(dialog).toBeHidden()
  expect(deletes).toBe(0)
  await remove.click()
  await expect(confirm).toBeInViewport()
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(320)
  await confirm.click()
  await expect(dialog.getByRole('alert')).toHaveText('服务暂不可用')
  await expect(memberRow).toBeVisible()
  await confirm.click()
  await expect(dialog).toBeHidden()
  await expect(memberRow).toHaveCount(0)
  expect(deletes).toBe(2)
})

const runtime = { cpu_percent: 34, available_mb: 7082, max_concurrency: 4, running: 2, queued: 7, blocked_reason: null }
const monitored = [
  { ...device, activity: 'RUNNING', runtime },
  { ...devices[1], activity: 'RUNNING', runtime }, // Even a stale cached sample must not look live.
  devices[2],
  { ...devices[3], activity: 'BLOCKED', runtime: { ...runtime, blocked_reason: 'memory', available_mb: 651 } },
  { ...devices[4], activity: 'IDLE', runtime: { ...runtime, running: 0, queued: 0 } },
  { ...device, device_id: '6', alias: '旧版电脑' },
]
const task = {
  device_id: device.device_id, alias: device.alias, member: device.member, device_status: 'ONLINE',
  run_id: 'c732feac56b54241a0b52b27177b0f48', batch_id: 'f032aa2c1a7b4eae8f9b0b607cba862b',
  row_number: 2, workflow_id: 'registration', version: '1.0.0', sequence: 5, status: 'running',
  step: 'open', stalled: true, needs_check: false, failed_step: null, error_code: null,
  started_at: '2026-12-29T08:00:00Z', received_at: '2026-12-29T08:00:09Z', occurred_at: '2026-12-29T08:00:06Z',
}
const finished = {
  ...task, sequence: 7, status: 'failed', stalled: false, step: 'finish', failed_step: 'open',
  error_code: 'OPEN', needs_check: true, occurred_at: '2026-12-29T08:05:34Z', received_at: '2026-12-29T08:05:36Z',
}
const events = ['queue', 'resources', 'prepare', 'authorize', 'open'].map((step, index) => ({
  ...task, step, sequence: index + 1, status: index === 0 ? 'queued' : 'running',
  occurred_at: new Date(Date.parse(task.started_at) + index * 1500).toISOString(),
}))

test('设备调度与资源监控、按设备和批次筛选、卡点与断点补报', async ({ page }, testInfo) => {
  await mockAuth(page, 'admin')
  let filters = new URLSearchParams()
  let complete = false
  let denied = false
  await page.route('**/api/v1/dashboard/devices**', route => {
    filters = new URL(route.request().url()).searchParams
    return route.fulfill({ json: list(monitored.filter(d =>
      (!filters.get('activity') || 'activity' in d && filters.get('activity') === d.activity)
      && (!filters.get('status') || filters.get('status') === d.status))) })
  })
  await page.route('**/api/v1/dashboard/tasks**', route => {
    const url = new URL(route.request().url())
    if (url.pathname.endsWith('/' + task.run_id)) {
      if (denied) return route.fulfill({ status: 404, json: { detail: '任务不存在' } })
      return route.fulfill({ json: complete ? { ...finished, events: [...events, finished] } : { ...task, events } })
    }
    filters = url.searchParams
    if (filters.get('stalled')) return route.fulfill({ json: list(complete ? [] : [task]) })
    return route.fulfill({ json: list([
      complete ? finished : task,
      { ...finished, row_number: 3, run_id: 'a'.repeat(32) },
      { ...task, row_number: 4, run_id: 'b'.repeat(32), stalled: false, device_status: 'OFFLINE' },
      { ...task, row_number: 5, run_id: 'd'.repeat(32), stalled: false, status: 'previewed', step: 'finish' },
    ]) })
  })
  await page.goto('/')
  const office = page.locator('tbody tr').filter({ hasText: device.alias })
  await expect(office).toContainText('运行 2 · 排队 7')
  await expect(office).toContainText('34%')
  await expect(page.getByText('可用内存不足')).toBeVisible()
  await expect(page.getByText('未上报')).toBeVisible()
  await expect(page.locator('tbody tr').filter({ hasText: '设计电脑' })).not.toContainText('运行中')
  await page.screenshot({ path: testInfo.outputPath('monitor.png'), animations: 'disabled' })
  await page.getByLabel('任务调度状态').selectOption('RUNNING')
  await expect(page.locator('tbody tr')).toHaveCount(1)
  expect(filters.get('activity')).toBe('RUNNING')
  expect(filters.get('status')).toBe('ONLINE')
  await office.getByRole('button', { name: '详情' }).click()
  await expect(page.getByRole('dialog')).toContainText('上限 4')
  await page.getByRole('button', { name: '查看该设备的任务记录' }).click()
  await expect(page.getByText('待同步')).toBeVisible()
  expect(filters.get('device_id')).toBe(device.device_id)
  await page.screenshot({ path: testInfo.outputPath('tasks.png'), animations: 'disabled' })
  await page.getByRole('button', { name: task.batch_id.slice(0, 8) }).first().click()
  await expect.poll(() => filters.get('batch_id')).toBe(task.batch_id)
  await page.getByLabel('任务状态', { exact: true }).selectOption('stalled')
  await expect(page.locator('tbody tr')).toHaveCount(1)
  expect(filters.get('stalled')).toBe('true')
  await page.getByLabel('查询任务').fill('c732')
  await page.getByRole('button', { name: '查询', exact: true }).click()
  await expect.poll(() => filters.get('q')).toBe('c732')
  await page.getByRole('button', { name: '查看步骤' }).click()
  const dialog = page.getByRole('dialog')
  await expect(dialog.getByText('超过 3 分钟未收到新进度')).toBeVisible()
  await expect(dialog.getByRole('listitem')).toHaveCount(5)
  await expect(dialog.getByText('1.5 秒')).toHaveCount(4)
  complete = true
  await dialog.getByRole('button', { name: '刷新步骤' }).click()
  await expect(dialog.getByText(/环境启动失败/)).toBeVisible()
  await expect(dialog.getByText(/尚有 1 条记录未收到/)).toBeVisible()
  await expect(dialog.getByText(/环境需检查/)).toBeVisible()
  await page.screenshot({ path: testInfo.outputPath('steps.png'), animations: 'disabled' })
  denied = true
  await dialog.getByRole('button', { name: '刷新步骤' }).click()
  await expect(dialog.getByRole('alert')).toContainText('任务不存在')
  await expect(dialog.getByText(task.run_id)).toHaveCount(0)
  await page.keyboard.press('Escape')
  await page.getByRole('button', { name: '重置' }).click()
  await expect(page.locator('tbody tr')).toHaveCount(4)
  expect([...filters.keys()]).toEqual(['page', 'page_size'])
})

test('窄屏查看设备和任务记录，状态切换后详情跟随自动刷新', async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 320, height: 740 })
  await page.clock.install()
  await mockAuth(page, 'member')
  const alias = '工作室 A 号设备'.repeat(8)
  await page.route('**/api/v1/dashboard/devices**', route => route.fulfill({ json: list([{ ...monitored[3], alias }]) }))
  let complete = false
  await page.route('**/api/v1/dashboard/tasks**', route => {
    const detail = { ...(complete ? finished : task), alias }
    return route.fulfill({ json: route.request().url().endsWith(task.run_id)
      ? { ...detail, events: complete ? [...events, finished] : events }
      : list(complete ? [] : [detail]) })
  })
  await page.goto('/')
  const width = () => page.evaluate(() => document.documentElement.scrollWidth)
  await expect(page.getByText('可用内存不足')).toBeVisible()
  expect(await width()).toBeLessThanOrEqual(320)
  await page.getByRole('button', { name: '任务', exact: true }).click()
  await expect(page.getByText('第 2 行')).toBeVisible()
  expect(await width()).toBeLessThanOrEqual(320)
  await page.screenshot({ path: testInfo.outputPath('tasks-mobile.png'), animations: 'disabled' })
  await page.getByRole('button', { name: '查看步骤' }).click()
  const dialog = page.getByRole('dialog')
  await expect(dialog.getByRole('listitem')).toHaveCount(5)
  complete = true
  await page.clock.fastForward(11000)
  await expect(dialog.getByRole('listitem')).toHaveCount(6)
  await expect(dialog.getByText(/环境启动失败/)).toBeVisible()
  expect(await width()).toBeLessThanOrEqual(320)
  await expect(dialog.getByRole('button', { name: '刷新步骤' })).toBeInViewport({ ratio: 1 })
  expect(await dialog.evaluate(el => el.scrollWidth - el.clientWidth)).toBe(0)
  await page.screenshot({ path: testInfo.outputPath('steps-mobile.png'), animations: 'disabled' })
})
