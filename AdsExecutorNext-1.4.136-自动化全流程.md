# AdsExecutorNext 1.4.136 自动化全流程

这套 Windows 执行器负责 **Google Ads 首次开户、广告客户验证，以及可选的 Google Ads API 接入**。执行器从服务端领任务，在本机调用 HubStudio，再由 Playwright 读取浏览器页面并操作。开户分支会尝试跳过广告系列创建。源码里没有编排 Sales、广告系列类型、预算、广告素材和发布的专门流程。

本文按用户提供的 `AdsExecutorNext-自动化代码-1.4.136.zip` 静态核对。文中的文件路径从解压目录算起，行号对应这个版本。服务端、安装启动器和实际 Google 账号状态都在附件范围之外。本文未执行脚本、提交表单或访问任何测试账号。

## 一张图看主线

```mermaid
flowchart TD
    A["启动、配对、恢复本地记录"] --> B{"有待处理记录吗"}
    B -->|"待回传"| C["重发原结果，等待回执"]
    B -->|"执行中"| D["核对原任务、执行阶段和环境"]
    B -->|"空闲"| E["Runner 与 HubStudio 预检、设备心跳"]
    E --> F{"空闲调度"}
    F -->|"有更新"| G["校验并暂存新版本，交给启动器"]
    F -->|"有 API 作业"| P["领取独立的 Ads API 作业"]
    F -->|"普通任务"| H["校验资料和任务租约"]
    H --> I{"新建或接续"}
    I -->|"新建"| J["建立批次、创建环境、关联邮箱"]
    I -->|"接续"| K["核对历史记录，恢复或接管原环境"]
    J --> L["连接浏览器，识别 Google 页面"]
    K --> L
    D -->|"原运行"| M["监控 Runner 状态"]
    D -->|"API 阶段"| P
    L --> N["登录、开户或已有账号分支"]
    N --> O["按实际页面处理账单、标签、验证和偏好"]
    O --> M
    M -->|"暂停"| Q{"能否确认下一步"}
    Q -->|"可以恢复"| L
    Q -->|"需人工核对"| C
    M -->|"普通完成"| R["确认环境关闭"]
    R --> C
    M -->|"已提交且保留环境"| S["回报开户结果，取得后续作业信息"]
    S --> P
    P --> T["核对客户与 Cloud 项目、审核、权限和产物"]
    T --> U["回报 API 作业结果，确认环境关闭"]
    C --> E
    U --> E
```

执行器监控与浏览器操作并行。图中的 Ads API 分支展示源码设计，附件内嵌运行时的依赖缺口见第 8 节。

| 读到的状态 | 代码实际确认了什么 |
|---|---|
| `submitted=true` | 本地非只读流程命中了完成条件。页面可能还在审核中，也可能通过偏好设置分支结束 |
| `environmentClosed=true` | HubStudio 已回报对应环境关闭 |
| `auto_completed` | 主任务结果得到服务端确认。启用 API 后续接入时，此时浏览器仍可能开着 |
| API 作业 `completed` | 后续 Worker 已校验接入产物、上传并收到完成回执 |

## 1. 执行器如何开始工作

| 层级 | 文件与定位 | 职责 |
|---|---|---|
| Windows 执行器 | `executor/agent-next.cjs:1053–1114` | 读配置、单实例锁、设备配对、主循环、状态桥 |
| 本机调用与状态转换 | `executor/agent.js:132–205` | 主入口复用其中的 `RunnerClient` 和 `mapRunner`。文件还包含旧版独立执行器 |
| 本机 Runner | `skill-runner/cli.js:12–29`、`daemon.js:4–37`、`core.js:16–125` | 接收本地命令、维护 SQLite 数据库、调度批次和单次运行 |
| 环境管理 | `hub.js:95–246`、`automation/connection.js:46–102` | 预检、分组与环境、关联账号、浏览器连接 |
| 网页操作 | `automation/manager.js:94–156`、`page.js:151–199`、`flow.js:1458–1675` | 读取页面，决定动作，保存步骤，核对页面变化 |
| 后续接入 | `automation/ads-onboarding-runtime.js:5–9`、`ads-onboarding-source/worker.cjs:208–326` | 解出内嵌运行时，处理有独立任务编号和租约的 API 作业 |

执行器启动时读取设备配置和上次保存的 `active`、`pending`、`retained`。初次配对通过注册接口完成，后续复用设备身份。本机可选状态桥默认监听 `127.0.0.1:18735`，只提供 `GET /v1/status` 业务查询。实际操作通过另一个本机 Runner 命令接口执行。HubStudio Local API 默认使用 `127.0.0.1:6873`。

主循环按以下优先级工作。

1. 先补发已经生成、尚未确认的结果。若有未结束任务，优先接回原监控、API 作业或待关闭环境。
2. 空闲时检查 Runner 是否可用，向 HubStudio 查询分组、环境和授权状态。预检成功结果在领取任务时最多使用 3 秒。
3. 发送设备心跳，接收停止、清理、撤销、重新预检和升级指令。更新只在空闲时暂存。
4. 优先尝试领取设备的 API 后续作业，再向 `/api/executor/next/tasks/next` 领取普通任务。普通任务容量为 1。

定位见 `executor/agent-next.cjs:82–157、188–308、987–1051` 和 `hub.js:95–138`。

## 2. 任务从哪里来，参数如何传入

**服务端入口**接收 `taskNo`、`leaseId`、尝试次数、周期和五组资料。`taskNo` 标识业务任务，`leaseId` 代表执行器本轮领取的执行权。`materializeCsv()` 将资料转换为本地单行 CSV 和附件，随后调用 Runner 的 `check`。校验后再发一次心跳，确认任务仍归当前设备。

| 输入 | 主要用途 |
|---|---|
| `resources.website.value` | 本次任务的网站。去除协议和末尾斜杠，转小写，校验最多 60 字符的域名，填表时拼成 `https://域名/` |
| `resources.email` | 登录账号、辅助信息和可选环境名 |
| `resources.ip` | 新建 HubStudio 环境时的网络配置 |
| `resources.document` | 国家、时区、个人资料和对应附件 |
| `resources.card` | 付款相关资料 |
| `resume` | 请求接续原环境，可带重新打开或刷新指令 |
| `adsOnboardingEnabled` | 为真时，主流程结束后保留环境并请求后续 API 作业 |

因此 `test.com` 可作为网站字段，包含路径或查询参数的落地页会在 CSV 域名校验处失败。普通服务端任务要求五组资料齐全，仅传网址无法通过这一整套入口。

**本机入口**通过 CLI 调用相同的 Runner。支持从文本或 JSON 生成 CSV、检查、启动、接管、查询、暂停批次、停止运行及重试关闭。CSV 支持 1～100 行，兼容旧 9 列和当前 10 列。国家来自资料或文件名前缀，每批一个国家，检查重复邮箱与环境名。国家共用 `google-ads-v1`，运行资料要求个人账号和 USD。美国默认时区为 `America/Los_Angeles`。

定位见 `executor/agent-next.cjs:170–186、358–385`、`skill-runner/core.js:7–56`、`automation/csv.js:22–72`、`csv-service.js:25–40`、`country-workflows.js:3–14`、`countries.js:4、33–53`、`profile.js:19–43`。

## 3. 如何决定新建、续跑或接管环境

| 路径 | 触发条件 | 实际动作 |
|---|---|---|
| 新建批次 | 普通新任务 | 检查遗留运行和批次，先持久化批次 ID，再由队列逐行创建环境 |
| 恢复 `resume` | 服务端指定原环境，本机仍有可恢复的暂停会话 | 核对任务、环境和检查点，恢复同一个本地运行 |
| 接管 `attach` | 原会话已结束，本地历史可确认，预检通过 | 在原环境创建新的本地运行，带入已确认步骤，重新读取当前页面 |
| 重开 `reopen` | 服务端明确要求重开原环境 | 停止原环境遗留执行，关闭并重新打开同一环境，在新标签页进入 Ads |
| 人工核对 | 已提交、已关闭、上一次写入结果不明、缺少必要记录或环境不匹配 | 退出自动恢复，保留原因和可用状态 |

普通服务端续跑要求 `resume.mode=attach` 和有效环境 ID。执行器再依据本机记录选 `resume` 或 `attach`。直接使用本机 `attach` 命令和服务端恢复指令的前置校验有差异。仅显式指定 `reload` 才会在重新接管时先刷新当前页。

新建路径的顺序为 **校验整批 → 登记本行 → 建环境 → 回读环境与分组 → 关联 Gmail → 启动自动化**。若创建请求的结果不明，记录 `uncertain`。若环境已建但分组、邮箱或启动未确认，记录 `partial`。重复请求使用原批次或导入行标识查询已登记结果。

本机队列约每秒检查当前行。只有运行完成并确认关闭，或明确保留环境给后续任务时，才推进下一行。暂停或取消批次影响后续行，正在运行的任务另有停止命令。

定位见 `executor/agent-next.cjs:383–516`、`skill-runner/core.js:39–102`、`automation/batches.js:16–66`、`queue.js:3–10`、`csv-service.js:42–65`、`manager.js:43–59、221–263`。

## 4. 浏览器如何判断下一步

`connection.js` 向 HubStudio 请求启动或连接指定 `containerCode`，取返回的调试端口，使用 `playwright-core` 的 `connectOverCDP` 连接现有浏览器。默认选择唯一的 Ads 标签页，也能接续唯一的 Google 登录页。没有合适页面且允许打开 Ads 时，使用官网入口。出现多个候选 Ads 标签页会暂停。指定新标签页模式时会绑定新打开的页面。

```mermaid
flowchart LR
    A["读取页面快照"] --> B["识别弹窗、网址、文字和控件"]
    B --> C{"当前阶段"}
    C -->|"加载中"| A
    C -->|"能处理"| D["保存动作意图和页面指纹"]
    D --> E["执行当前动作"]
    E --> F{"页面及阶段变化已确认"}
    F -->|"已确认"| G["登记完成步骤，清除动作意图"]
    G --> A
    F -->|"结果不明"| H["暂停并记录现场"]
    C -->|"未知或需人工"| H
    C -->|"命中完成条件"| I["交给运行管理器收尾"]
```

每轮优先读取可见弹窗，再结合主页面、受支持的嵌入页面、字段、按钮、网址和语言识别阶段。`stageForProfile()` 还会依据任务国家、已完成步骤和当前运行标志调整判断。页面不同，执行顺序就可能不同。

运行时识别到非英文界面，会尝试在支持的 Google 地址上加入 `hl=en` 并重新加载。同一地址有去重，单次运行最多 32 次语言重载。偏好设置页另走专门逻辑。

| 控制项 | 1.4.136 默认处理 |
|---|---|
| 页面等待 | 普通轮询约 800 毫秒。持续加载约 45 秒后暂停，未知页面通常等到 10 秒 |
| 动作确认 | 先等页面指纹变化，再等阶段稳定。普通动作每段默认 30 秒，一次性付款相关阶段每段 120 秒 |
| 重复提交 | 保存 `intent` 及已完成步骤。遇到未确认的同一步骤通常暂停，少数导航和弹窗动作允许重试 |
| 无法继续 | 记录暂停原因和页面观察信息。单次 `runFlow` 最多循环 80 轮 |

定位见 `automation/connection.js:46–102`、`page.js:22–52、151–199`、`flow.js:323–467、525–545、1458–1675`。

## 5. Google Ads 页面全流程

### 5.1 登录与入口分支

1. 从 Ads 官网或现有标签页进入。遇到可识别的 Google 同意页会点击接受，官网落地页会校验 Start now 的目的地址后进入 `/signup`。
2. 登录页面根据任务资料处理可识别的登录步骤。需要人工完成的安全挑战、邮箱异常或身份不一致会触发暂停。可选引导由页面明确提供的跳过或稍后操作处理。
3. 出现首次开户介绍弹窗时点击 **Create your first campaign**。如果已经进入 Ads 工作区，代码可能改走 **Admin → Policy / Account** 或 **Preferences**，取决于页面和任务状态。

定位见 `automation/google-consent.js:19–57`、`connection.js:29–45、72–90`、`flow.js:323–383、449–465、685–790、886–946`。

### 5.2 首次开户与跳过广告系列

| 页面 | 识别条件和处理 | `automation/flow.js` |
|---|---|---|
| 业务网址 | 在 `/aw/signup/aboutyourbusiness` 或 `/aw/signup/business` 识别网站字段，选择网站，填入任务域名并继续 | 第 359–360、890–896 行 |
| 分析网站 | 出现 Analyzing your business website 时等待重绘 | 第 352、1557–1566 行 |
| 复核业务信息 | 业务复核优先于同页的 Skip。清空描述和产品输入，移除标签，取消网页图片来源并回读，再点 Next | 第 341–346、608–684、898 行 |
| 关联产品、账号 | `signup_link_products` 和 `signup_linked` 走 Next。若页面先被归类为 `skip_campaign`，则走跳过逻辑 | 第 347–364、897–899 行 |
| 首次开户目标或类型页 | 页面有 Skip 时优先跳过。部分页面可选 Set up an account only 或 Create an account without a campaign | 第 947–992 行 |
| 离开创建流程 | 出现 Leave campaign creation 确认弹窗时，处理前景弹窗 | 第 339–340、956–959、993 行 |
| 确认账号设置 | 按国家、时区、货币顺序核对并选择，等待依赖控件稳定，连续回读三轮后点 Continue | 第 883–885 行及 `account-settings.js:21–49` |

跳过流程最多处理 10 次 Skip，每次检查页面是否变化。复核页清理逻辑有一个适用范围限制。它会查找各可见框架中的删除按钮和复选框，依赖当页控件都属于可清理的业务建议。页面新增其他复选框时也可能被取消。

**与环境 `2069996343` 的对应关系**。此前实机走的是工作区的 `Create → Campaign → /aw/campaigns/new/business → Choose your objective → Sales → Continue → Select a campaign type`。这份源码处理的是首次开户向导下的目标页。它识别的 `Choose a campaign type` 还要求同页出现 `Create your first campaign`，接下来找的是 Skip。源码没有为实机所见的 Sales 后续页指定广告系列类型。单凭这次页面也无法判定该账号的全部开户和验证状态。

### 5.3 付款资料、账单与标签

下列动作按实际可见控件触发，部分账号会跳过已有资料的页面。

| 页面阶段 | 自动化行为 |
|---|---|
| `new_profile` / `payments_profile` | 识别或创建个人付款资料，核对资料类型、姓名和邮编等字段 |
| `add_payment` / `add_card` / `card` | 识别已保存的付款方式，按资料处理添加和保存，等待保存后的页面状态 |
| `billing_submit` | 复核可用的账号设置、顾问联系和推广邮件选项。页面显示条款复选框时可勾选并提交 |
| `congratulations` | 识别账号创建提示后继续进入账号 |
| `tag_*` / `enhanced` | 处理 Google Tag 方式、测试安装、稍后设置、警告弹窗及增强型转化选项。代码没有向任务网站部署标签的步骤 |
| `payment_verification` / `payment_receipt` | 识别到一次性付款页时可点击 Pay now，遇到成功回执时确认。银行卡交易验证码另行暂停 |

**全自动模式存在直接提交动作。** `flow.js` 虽然保留了审批提示，主循环对这些步骤调用 `prepareApproval()` 后就进入 `act()`。CSV 路径还会根据是否有卡号设置 `consentPayment`。因此，运行这份源码可能保存付款方式、提交条款和触发一次性付款。看到 `approval` 字段不能推断每个动作都会先等人工确认。

定位见 `automation/flow.js:375–376、416–448、552–555、1283–1457、1591–1602`、`billing-preferences.js:3–23`、`csv-service.js:51`、`skill-runner/core.js:25–30`。

### 5.4 广告客户验证与完成判定

进入 `/aw/policy/account` 后，程序会多次返回验证任务清单，每轮挑选当前可用的任务。优先识别欧盟政治广告、组织信息和广告付款方。西班牙分支还查找付款及电话任务，美国分支处理身份与地址相关任务。找不到带具体名称的入口时，存在选择首个可用 Start task 的回退逻辑。代码能识别的国家数量大于专门适配的验证路径数量。

| 完成路径 | 源码的判断依据 |
|---|---|
| 审核文案 | 识别到相关资料正在审核、身份已验证或广告客户验证已完成，可直接返回 `complete` |
| 验证清单 | 检查指定地址、Completed tasks、Reset verification 和待办控件。美国要求四类确认及至少四个勾选标志。非美国检查三项问答、电话和付款完成文案 |
| 偏好设置 | 严格清单通过后转入 Preferences。直接处在 `/aw/preferences` 也会进入语言阶段。`languageDone` 为真时，下一轮可返回 `complete` |

**运行语言与收尾语言不同。** 运行中使用 `hl=en` 辅助识别，收尾的 `language` 动作却查找 **Chinese (simplified)** 并尝试保存。找不到选项或保存按钮时也可能设置 `languageDone=true`，且没有逐项回读已保存语言。外围循环仍会检查页面变化，页面不变时可能暂停。

这三条完成路径的证据强度不同。判断 Google 最终是否审核通过，需要看账号实际审核状态。单独的 `completed` 或 `submitted` 无法回答这个问题。

定位见 `automation/flow.js:382–383、491–545、749–760、1183–1282、1529–1530` 和 `manager.js:124–137`。

## 6. 暂停、AI 辅助与恢复

Runner 在暂停时记录步骤、原因、已完成步骤和页面观察。执行器约每 1.5 秒读取本地状态。下表是本机运行状态转换成执行器状态后的处理方式。

| 状态 | 进入条件 | 接下来的处理 |
|---|---|---|
| `starting` / `running` | 正在连接、执行、等待批次行落库或关闭环境 | 继续轮询并维护心跳 |
| `waiting_approval` | 本地显式返回 `approval` | 等待与当前步骤一致的授权，再核对原运行后恢复 |
| `waiting_ai` | 本机标记安全重试，常见于连接、加载或导航，且没有待确认提交 | 服务端同意后，再核对运行 ID、步骤和提交状态，原地续跑 |
| `waiting_human` | 页面未知、需人工操作、资料或状态不明确 | 符合条件时先尝试运行时 AI 和页面导航协助。无法恢复则回报异常，等待人工核对 |
| `abnormal` / `failed` | 关闭失败、运行中断、过期、标志缺失或记录不匹配 | 按原因重试关闭、隔离或记录待核对结果 |
| `waiting_ads` | 已提交，明确保留环境，环境尚未关闭 | 先确认开户结果，再进入第 8 节 |
| `succeeded` | 已提交且环境确认关闭。批次模式还要求本行完成 | 进入普通结果回传 |

三种辅助路径的作用不同。

- **运行时 AI 操作**。客户端向服务端提交页面观察，请求动作计划和授权。重新核对租约及本地运行后，Runner 校验目标可见、唯一、可用，支持点击、填写和选择。动作结果经回读或页面变化确认后，重新进入原流程。
- **未知页面导航**。仅在允许的 Ads 页面和可恢复的导航现场生成候选动作，凭操作票据和服务端授权执行。一次协助分支最多处理 5 个不同场景，时间上限 120 秒。成功后交回原来的运行。
- **原地重试**。服务端决定是否恢复可安全重试的任务。该路径不会另建一个批次。需要人工确认的安全挑战、支付异常及证件错误在规则流程中会暂停，服务端具体处理策略未随附件提供。

`manager.js` 会在执行前写入动作意图，确认后写入已完成步骤。普通续跑遇到提交结果不明、环境已关、任务已提交、人工审批或现场不匹配，会要求核对。Agent 重启以后可按本机状态继续监控。Runner 自身重启时，内存会话和待运行资料会丢失，在途记录改为 `interrupted`，已提交但关窗未确认的记录转为 `close_failed`。

定位见 `executor/agent.js:164–205`、`executor/agent-next.cjs:562–641、783–968`、`automation/manager.js:29–70、139–164、199–216、236–296`、`page-assist.js:28–42`、`ai-action-runner.js:72–132`。

## 7. 普通任务如何收尾

1. `runFlow` 命中完成条件，`manager.execute` 在非只读模式下写入 `submitted=true`。需要关窗时，先断开 CDP 连接并清理本次内存资料。
2. `lifecycle.js` 用环境 ID 查询 HubStudio 状态。状态 3 表示已关闭，状态 2 继续等待，其他可识别状态尝试发送一次停止请求。每次关闭默认最多等待 45 秒，约每 800 毫秒核对一次。
3. 普通关闭失败由执行器按 1、3、8 秒的间隔最多重试三次。仍无法确认时将记录标为 `close_failed_quarantined`，保留环境和记录供人工处理，释放对后续任务的阻塞。
4. 执行器将普通结果先保存为 `pending`，再发送至 `/api/executor/next/tasks/{taskNo}/result`。结果包括任务与设备标识、租约、提交状态、关窗状态，以及适用的环境信息、失败原因、观察和重试标志。
5. 可确认的服务端回执包括 `queued`、`auto_completed`、`needs_human`、`cancelled`。回传中断时先补发同一结果。租约不匹配时记录 `unconfirmedResult`，转人工核对。

**中止与失联**。执行器通过心跳接收停止请求，并检查普通任务租约。心跳失联超过约 90 秒、遇到授权错误，或连续三次读取 Runner 状态失败时，会尝试停止并确认本地运行。原批次或运行记录缺失、匹配失败时，按 `reconcile` 回报，提交和关窗状态都置为 `null`，防止将未知结果当作可以重做。

定位见 `automation/manager.js:80–94、124–156、329–349`、`lifecycle.js:7–39`、`executor/agent-next.cjs:267–308、309–347、518–560、783–826、885–924`。

## 8. 可选的 Google Ads API 后续接入

**先看版本限制。** 附件的 `automation/ads-onboarding-runtime.js` 在第 5 行内嵌 13 个文件。逐个解码后核对了长度、摘要及可读源码，13 个文件均一致。清单遗漏了 `review-outcome.cjs`。该文件存在于 `ads-onboarding-source/`，但 `worker.cjs:18` 和 `unattended.cjs:4` 均从自身目录加载它。主入口从解出的版本目录加载 Worker。仅使用附件清单初始化全新目录时，Node 会在装载 Worker 时缺少模块，执行器捕获异常并回到 `pending_claim`。安装环境若另外提供了这个文件，结果可能不同。

### 触发方式

- **紧接开户**。`adsOnboardingEnabled=true` 时，Runner 保留原环境，主任务上报 `submitted=true`、`environmentClosed=false` 和 `keepOpenForAds=true`。执行器要求服务端返回 `auto_completed` 及已启用的 `adsOnboarding.job_id`，然后进入待领取状态。
- **独立领取**。设备空闲且预检通过时，也会先向 `/api/executor/next/ads/claim` 请求后续作业。这允许把前一轮尚在审核的工作放到以后处理。服务端选择和重派作业的算法未包含在附件中。

### 依赖齐备时的设计流程

| 顺序 | 责任模块 | 结果与分支 |
|---|---|---|
| 1 | `worker.cjs` | 领取独立作业和租约，取得环境锁。为本轮分配运行 ID，持续维护心跳、进度及取消状态 |
| 2 | `unattended.cjs`、`resolve-cid.cjs` | 打开或连接指定 Hub 环境，确认 Ads 客户编号 CID，核对已有任务记录中的环境、账号、项目和角色 |
| 3 | `prepare-tabs.cjs` | 准备 Ads 访问权限页与 Google Cloud 页面 |
| 4 | `ads_first_browser.cjs` | 检查或准备 Cloud 项目、启用 Google Ads API、处理 Explorer 申请并读取审核结果 |
| 5 | `ads_first_browser.cjs` | 审核满足条件后继续处理服务账号与本地密钥归档，核对其在目标 Ads 账号的 Standard 权限 |
| 6 | `unattended.cjs`、`worker.cjs` | 校验本轮权限证明与任务身份，检查本地密钥归档，上传两份产物。服务端确认 `complete` 才返回 API 作业完成 |
| 7 | `agent-next.cjs` | Worker 返回结果后关闭本轮环境并清理任务。关闭未确认时保存 `adsClosePending`，后续优先重试关闭 |

**结果分支**。Explorer 仍在审核时，Worker 调用 `/review` 并返回 `reviewing`，本轮仍进入关窗。明确拒绝与结果无法确认使用不同原因。部分上传或完成回执中断返回 `interrupted`，另有取消、丢失租约和失败分支。`unattended.cjs` 内部一些分支名为 `retry_scheduled`，但 `save()` 实际将这类结果写成 `failed` 且 `retryable=false`。

**运行时路径还存在一处复用问题。** 主入口第一次解出版本目录后缓存了 Worker，代码中没有同步保存 `adsWorkerDir`。同一进程再次调用时会回退到上级目录寻找 `unattended.cjs`。另外，主入口传入了现有调试端口，附件里的监督脚本仍向 HubStudio 请求原环境的端口。

定位见 `executor/agent-next.cjs:655–686、715–780、830–836`、`automation/ads-onboarding-runtime.js:5–9`、`ads-onboarding-source/worker.cjs:165–205、208–326`、`unattended.cjs:4–26、32–92`、`review-outcome.cjs:5–18`。核心浏览器逻辑位于 `ads-onboarding-source/vendor/Magic-GMC/deploy/windows/ads_first_browser.cjs:531–945`。

## 9. 数据落在哪里，哪些内容会发出

| 位置 | 内容及生命周期 |
|---|---|
| Agent 本机状态文件 | 保存活跃任务摘要、批次和运行标识、待回传结果、保留项。`pending` 可能包含失败时的页面观察 |
| 私有任务目录 | 存放临时 CSV 和图片。CSV 包含敏感资料。普通回执确认后尝试清理，人工接管和清理失败的任务使用 48 小时到期标记，实际删除依赖后续清理成功 |
| Runner 的 `tasks.sqlite` | `automation_imports` 记录导入行，`automation_batches` 记录批次进度，`automation_runs` 记录环境、步骤、动作意图、检查点及关窗状态 |
| Runner 内存 | 保存活动资料和待执行行。闲置批次等待超 30 分钟会过期。单次运行按会话创建时间计算，超过 30 分钟且处于非忙状态时清理 |
| HubStudio | 新建路径会保存环境配置、网站备注和关联的邮箱账号。关闭浏览器后环境记录仍存在 |
| API 作业目录 | 保留环境级任务记录、审核状态、权限证明和加密密钥。Worker 结束时清除本轮临时作业目录并释放环境锁 |

有两条对接时需要看清的数据流。

- **暂停现场可能包含表单原值。** `page.js` 会采集文本字段和密码输入框的值。`ai-observation.js` 默认 `redact=false`，`manager.js` 捕获时没有传入脱敏选项。观察内容可能出现在 AI 请求及部分失败回传中。具体是否携带某个值取决于暂停时页面和控件。
- **API 接入会上传服务账号密钥。** Worker 读取本地加密归档并核对身份后，将权限证明和服务账号密钥作为两份独立产物送到配置的后端。实际服务端的存储、授权及清理实现需要另行核对。

定位见 `automation/page.js:161–198`、`ai-observation.js:37–87`、`manager.js:139–164`、`batches.js:6–26`、`executor/agent-next.cjs:170–186、217–241、328–345、604–614、962–966`、`ads-onboarding-source/worker.cjs:175–205、321–325`。

## 10. 维护与定位索引

| 想核对的问题 | 首先查看 |
|---|---|
| 设备在线却没有接到任务 | `executor/agent-next.cjs` 的 `probeLocal`、`canPollTask`、`loop`。检查预检时效、待回传项和 API 作业优先级 |
| 为什么创建新环境或接回旧环境 | `executor/agent-next.cjs` 的 `runTask`、`skill-runner/core.js` 的 `start` 与 `attach`、`automation/manager.js` 的 `preflight` |
| 为什么点击了这个控件 | `automation/flow.js` 的 `classify`、`stageForProfile` 和 `act`。先看命中的页面规则，再看对应动作 |
| 为什么没有继续下一步 | `automation/flow.js` 的 `runFlow`、`automation/manager.js` 的 `diagnosticState`。核对当前阶段、`intent`、`completedSteps` 和 `pauseCode` |
| 为什么本机完成，服务端仍显示等待 | `executor/agent.js` 的 `mapRunner`、`executor/agent-next.cjs` 的 `monitor` 与 `flush`。核对批次行、保留环境标志和服务端回执 |
| 为什么开户完成但 API 没有完成 | `submitEnrollmentKeepOpen`、`runAdsPhaseFromState`、`executeAdsClaim`，再核对内嵌文件清单、API 作业编号和审核状态 |
| 如何更新执行器 | `executor/next-updater.cjs:80–179` 校验版本、路径、文件大小与摘要，暂存并写入 `ready.json`。`agent-next.cjs:970–985、1023、1099–1111` 使用退出码 75 交给外部启动器，后续授权心跳确认新版健康 |

### 与当前 Auto Magic 工作流的关系

现有工作流从 Gmail 九宫格进入 Ads，随后执行 `Create → Campaign`。当前项目的 `deploy/automa/overlay/ads-campaign.js` 识别 `/aw/campaigns/new/business`，`ads-onboarding.js` 只接受 `/aw/campaigns/new` 及子路径，`deploy/automa/package.py` 的对应内容脚本匹配也未覆盖首次开户路径。两套流程的分歧在进入向导时已经发生。

如果目标是重现截图中的仅开户路径，分支判断应放在进入 Ads 后、点击 Create 前。首次开户页走业务复核和跳过广告系列，已有工作区单独呈现账号状态。若用户明确要求创建广告系列，Sales 后的类型选择需要独立处理。关联账号页的 Skip 和最终保持 English (US) 也需要沿用当前项目的要求。
