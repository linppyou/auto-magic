# Auto Magic · Automa 本机预览

0.3.18 支持 Gmail 与 Googlemail 别名匹配、新版付款资料弹窗、银行卡保存回执和外层账单提交。扩展支持 Google 验证器登录、表单预览、可编辑画布以及按授权开户、提交身份资料、一次性付款和 Ads API 接入。[运行说明](../../client/README.md#google-ads-开户与验证)包括授权、任务输入和审核续查。

管理员通过客户端的「管理员调试」打开原生 Automa 编辑器，按执行按钮后选择本次参数，可用「导出发布文件」生成仅含节点和连线的工作流定义。初始定义为 [ads-onboarding.automa.json](extension/ads-onboarding.automa.json)。旧广告系列创建节点与首次开户入口分别执行。

从扩展弹窗点「开户流程图」可以查看[首次开户至 SSN 入口的步骤与实测记录](ads-before-ssn.md)。通过客户端进入「管理员调试」后，工作流列表会自动补齐[六节点流程图](ads-before-ssn.automa.json)。这份独立画布默认停用，供查看和编辑注释。后续打开时保留已保存的草稿。

## 在编辑器里试跑新标签页

在「工作流编辑器」新建流程。从左侧拖入「新建标签页」，把「触发器」的输出端连到该节点的输入端。触发类型使用「手动开始」。双击新节点，网址填 `about:blank` 或完整的 HTTP(S) 网址。等右上角出现蓝点后点「保存」，再点击三角形「执行」。

可以直接试跑这条两节点流程。缺少连线、网址格式错误和不支持的节点会显示提示。客户端「运行工作流」继续读取包内两条预览流程。

## Gmail 显示语言

在 0.2.2 编辑器中连好「触发器 → 新建标签页 → 检查 Gmail 语言并切换为 English」。触发器使用手动开始，新标签页网址填 `https://gmail.com/`。运行时使用新开的 Gmail 会话，在常规设置读取显示语言。已是英语时保持设置，其他语言会切换为 English (US)，保存后再次读取语言设置。页面要求登录时，工作流会提示登录。

0.2.3 可以在 Gmail 语言节点后接上「从 Google apps 打开 Google Ads」。扩展会点击 Gmail 右上角的九宫格和菜单里的 Google Ads 磁贴，确认对应的新标签页进入官方 Ads 域名。

0.2.4 可以在打开 Ads 后接上「检查 Google Ads 显示语言」。节点在同一 Ads 标签页读取偏好设置。已有英语时跳过保存。其他语言切换为 English (US)，先核对数字格式，再保存并重新读取显示语言。

0.2.5 中，经授权的 Ads 语言节点可设置 `allowAutomaticNumberFormat: true`，接受 Ads 随语言自动调整数字格式。其他流程保留格式变化时取消保存的行为。

0.2.6 可以在 Ads 语言节点后接上「打开 Ads 新建广告系列」。节点在同一账号的 Ads 标签页点击 Create 和 Campaign，确认显示「Tell us about your business」后结束。

「填写 Ads 网站并准备账号设置」节点从每次运行的「任务参数」读取网址并点 Next。若 Ads 显示开户向导，节点会依次清理业务描述与建议、跳过账号关联、选择 Set up an account only，再准备确认页上的账号设置。旧广告系列流程支持在节点数据中显式启用 `allowSalesObjective`。启用后，遇到 Choose your objective 时会选 Sales 并点 Continue，在 Select a campaign type 停止。

## 从固定源码构建

需 Python 3.12、uv、Git、Node.js 和 npm。在仓库根目录执行。构建不使用 Automa 账号或开发密钥。

```sh
uv sync --locked --all-extras --group automa
uv run --no-sync python -m deploy.automa build
```

[构建脚本](package.py) 校验上游源码归档，排除顶层 business/，再应用[本地补丁](preview.patch)和[预览适配](overlay/)。依赖沿用上游 pnpm 锁并补充 SheetJS 完整性校验。通过 pnpm 9.15.9 禁用安装脚本，只显式调用构建入口。扩展脚本和补丁使用 LF，ZIP 固定条目顺序、时间及平台标记，采用无压缩存储以避免不同 zlib 产生不同字节。变更扩展后应独立构建两次、比对内容和摘要，保留客户端的固定校验。

| dist/automa/ 产物 | 用法 |
| --- | --- |
| auto-magic-preview-0.3.18.zip | 浏览器编辑器扩展包，根目录含 manifest.json |
| auto-magic-preview-0.3.18-source.zip | 已应用补丁的上游源码、自有变更及构建脚本。保留与二进制对应的版本 |
| *.zip.sha256 | 构建机生成的文件校验值。独立核对受信任构建结果，摘要本身不提供发布者身份认证 |
| preview.automa.json、grouped.automa.json | 普通登记和分组登记的原生工作流。直接导入时使用本机回环测试页，客户端调用时改为扩展内置表单 |
| ads-onboarding.automa.json | 供管理员编辑和手动发布的开户流程定义，不含任务资料 |
| ads-before-ssn.automa.json | 默认停用的六节点说明图，可在自部署编辑器中单独导入 |
| ads-before-ssn.html | 离线浏览、打印和下载说明图，内容由同目录的实测记录与画布生成 |

## 桌面接入

客户端随包提供一个经过摘要校验的 Automa 版本。源码调试构建该基线时使用 `dist/automa/auto-magic-preview-0.3.18.zip`。总控也可以[独立发布签名插件](../README.md#独立发布-automa-插件)，成员在桌面端点击「更新插件」安装。

插件包可以跨操作系统分发给兼容的 Chromium 环境。发布包的签名元数据声明客户端版本范围和通信协议版本。只修改页面标签、控件定位或页面识别时，可以保留现有协议并独立更新插件。接口的参数、返回结果或执行约定有变化时，先确认客户端和插件的兼容范围，再签署发布包。

安装版使用安装目录内的公开信任根。源码和独立试用包可把同一个公开信任根配置到客户端的数据目录 `root.json`，然后连接对应的总控。每次启动只选定一个经过验证的插件目录，已经打开的环境仍使用首次启动时的目录。

`preview.automa.json` 和 `grouped.automa.json` 分别定义普通、带分组的图。扩展入口 `overlay/desktop.js` 仅接收本机客户端的结构化值。扩展离屏页从包内取图，监听 Automa 终态，从绑定的标签页读回两个值及事件凭据。客户端使用本机 Chromium 调试连接，仅选择固定扩展的服务进程，没有开放接收网页命令的 HTTP 端口。连接逻辑使用 websocket-client，Playwright 仅供独立测试。

```sh
node --test tests/*.test.mjs
AM_TEST_AUTOMA=1 uv run --no-sync python -m pytest -q tests/test_workflows.py tests/test_workflows_live.py tests/test_ads*.py
```

下方 `deploy.automa hub` 命令单独检查插件界面。客户端离屏验收使用 `deploy/automa/desktop_check.py`，需独立目录和与 Windows 构建匹配的测试解释器。不要在用户正式安装目录加入命令行解释器。

## Hubstudio 单环境加载

在运行 Hubstudio 的 Windows 测试机上使用同一版本的仓库和构建产物，先安装上面的 Python 依赖。只验证 Hubstudio 时无需另装 Chromium。在 PowerShell 中设定本次唯一的授权环境和从构建机核实过的摘要。示例环境须已关闭。

```powershell
$environment = '2069996343'
$sha = (Get-FileHash .\dist\automa\auto-magic-preview-0.3.18.zip -Algorithm SHA256).Hash.ToLowerInvariant()
# 先将 $sha 与受信构建机的 .sha256 文件比对
uv run --no-sync python -m deploy.automa hub --environment $environment --sha256 $sha --interactive
```

- **手动试用**　等待「表单试跑」打开。输入 AM- 加 4 至 8 位数字，选择一个虚构名称后运行。点击「工作流编辑器」可查看或试跑本地示例。回到终端按回车，由工具复核归属并关闭本次环境。
- **自动验收**　去掉 --interactive。可加 --screenshots 指向独立目录，只截取校验过的合成表单。要求真实加载扩展服务进程、验证内容与 input/change 事件、旧页面与无关标签保持不变、编辑器能执行、Playwright 对照通过，并复查环境已关闭。
- **安装范围**　通过 [Local API](https://api-docs.hubstudio.cn/380052361e0) 的 args 加载 build/automa/extensions/ 下按摘要区分的目录，申请只读模式。工具在启动前逐文件校验，发现遗漏、改动、链接或额外文件即停止。请保持目录可供 Windows 登录桌面读取，环境释放前不能移动或删除。启动参数仅用于本次会话。扩展 ID 可随路径变化，试跑不保证编辑记录跨次保留。需要保留修改时先在编辑器导出 JSON。Hubstudio [团队扩展](https://support-orig.hubstudio.cn/645e/2946)默认全局使用，不能将此包直接上传到生产团队做单环境测试。
- **失败处理**　遇到使用中、状态不明、团队切换、实例标记或端口归属不一致时停止。启动超时只查状态，不重复启动。先在 Hubstudio 确认目标环境已关闭，再重新执行。占用证据保存在 build/automa/hub/ 下，不能用删除文件来跳过占用检查。不得关闭其他环境或清理浏览器缓存。

## 独立浏览器对照

```sh
uv run --no-sync playwright install chromium --no-shell
node --test tests/automa_policy.test.mjs
uv run --no-sync python -m deploy.automa local
uv run --no-sync python -m deploy.automa native
```

两个检查使用独立临时配置，依次运行。local 检查自部署包，包括真实 HTTP 回环表单。native 校验官方原版 ZIP、检查简繁中文选项、用原生界面导入 JSON 并点击执行。如无法打开表单，命令以非零退出，并报告是否复现了 StorageArea 调用丢失上下文的问题。只运行原版 JSON 时可另开终端执行以下命令。

```sh
uv run --no-sync python -m deploy.automa serve
```

打开 [本机表单](http://127.0.0.1:18763/auto-magic/preview) 确认服务可用。原版从 Settings → General → Language 选择简体中文或繁體中文后，刷新工作流面板。在工作流界面点击「新建工作流」旁的下拉箭头，导入 preview.automa.json。用完按 Ctrl+C 停止服务。

## 边界

客户端运行固定的四节点表单流程。浏览器编辑器还可以手动运行由触发器和一个新建标签页节点组成的流程。内置表单按目标标签 ID 接受扩展内部消息，网页模式仅给两个精确测试 URL 的顶层页面加载表单处理器。测试程序拦截保留域名 forms.example.test 的两条测试路径，提供内存中的 HTML，可在没有外网的情况下验证普通网页内容脚本。Playwright 对照独立开页，和插件试跑分开执行。没有注册能接收业务指令的 HTTP 服务。

上游仍显示部分通用菜单。本包不支持通用脚本、凭据管理、加密流程、调试器、代理操作、自动提交或云同步。内置示例的编辑副本和「填写并预览」使用的固定模板分离，修改编辑器中的流程不会改写打包模板。扩展保留 storage、alarms、offscreen、webNavigation 权限，工作流执行时仍有临时状态。仅限测试数据。发布前需再次复核权限、[上游许可](https://github.com/AutomaApp/automa/blob/v1.29.12/LICENSE.txt)、依赖许可及对应源码交付。
