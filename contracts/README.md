# Auto Magic HTTP 协议

前缀 `/api/v1`，UTC ISO 8601 时间。标识均为字符串，设备 ID 和 update_id 为 UUID，版本用三段数字。错误为 HTTP 4xx / 5xx 和 `{"detail":"提示"}`。列表 GET 统一 page 从 1 开始，page_size 默认 50，上限 100，返回 `{items,total,page,page_size}`。本文件的对象用字段名简记。

## 网页

同源 Cookie 会话。登录后的写请求发送 X-CSRF-Token 请求头。后端校验权限，禁止设备凭据登录。

- POST /auth/login JSON {username,password} 和 GET /auth/me 返回 {username,role,csrf_token}，role 为 admin 或 member。POST /auth/logout。
- GET /admin/users 分页列出账号 {username,role,enabled}。POST /admin/users JSON {username,password} 创建普通成员，仅管理员可用。密码为必填项，重名返回 409。
- PATCH /admin/users?username=… 更新密码或启用状态，JSON 的 `password`、`enabled` 均可省略，返回 {username,role,enabled}。重置密码或更改启用状态会撤销该账号的网页和设备会话。管理员重置自己的密码时保留本次网页会话。停用当前账号返回 409。
- DELETE /admin/users?username=… 撤销登录并从用户列表移除账号，返回 204。历史记录和用户名占用会保留。编辑或删除已移除或不存在的账号返回 404。删除当前账号返回 409。两种操作均需要管理员会话和 CSRF 令牌。
- GET /dashboard/devices 可选 status (ONLINE, OFFLINE, NEVER)、activity（见下文）、version (精确匹配实际版本)、q (搜索别名或当前账号)。每项 {device_id,alias,member,platform,arch,status,activity,runtime,last_seen_at,app_version,updater_version,target_version,stage,error_code}，其中 device_id 是统一展示的安装 ID。member 在主动退出后为 null，status 立即为 OFFLINE，保留 last_seen_at。时间、版本、阶段、错误码可空。stage 是最近更新阶段，离线无最终结果由界面标注结果未知。无上报阶段但有目标为 PENDING。
- GET /dashboard/presence 使用当前网页会话订阅 SSE，收到 refresh 后重新查询当前设备或任务页，事件不含成员、设备或任务数据。
- GET /admin/releases 分页，GET /admin/releases/{id} 单个，项为 {id,version,platform,arch,channel,changelog,status,created_by,created_at,published_by,published_at,revision,size,sha256}。status 为 DRAFT、ACTIVE、SUPERSEDED。revision 为签名发布序号（整数）。
- POST /admin/releases multipart 表单字段 package (zip)、metadata (json 文件)、changelog (1–4000 字符纯文本，去首尾空白)。校验通过后返回草稿对象。PATCH /admin/releases/{id} JSON {changelog} 仅草稿。POST /admin/releases/{id}/preview 返回 {preview_revision:字符串,total:数量,offline:数量,incompatible:数量}，total 表示兼容设备数含离线，offline 为其中非在线数。POST /admin/releases/{id}/publish 带 Idempotency-Key 请求头和 JSON {preview_revision}，返回发布对象。GET /admin/releases/{id}/devices 同设备列表结构，按该次发布显示进度。

## 设备

登录和心跳都带 platform 和 arch。有效组合为 `windows` + `x64`、`macos` + `arm64`、`macos` + `x64`。有效登录或最新心跳会更新已有登记的平台与架构。macOS 源码客户端支持心跳和任务上报，Windows 软件发布仅适用于 Windows x64。

- POST /ingest/login JSON {username,password,device_id,installation_key,alias,app_version,updater_version,platform,arch} 返回 {device_id,token,member,installation_id}。其余设备接口均带 Authorization: Bearer <token>。
- POST /ingest/logout JSON {installation_key} 撤销本机凭据并立即标为离线，返回 204。用户可切换账号。登录、心跳和退出的 installation_key 为同一份本地数据首次生成的随机 UUID，旧版可不传。上报使用各账号自己的 device_id，界面使用统一的 installation_id。
- POST /ingest/heartbeat JSON {device_id,installation_key,app_version,updater_version,platform,arch,last_policy_revision:整数,runtime} 返回 {received_at}。版本来自运行程序。旧版可省略 runtime。
- GET /updates/check 返回 {release_id,metadata,changelog}，metadata 是完整签名元数据 JSON 对象。没有适用目标时三字段均 null。GET /updates/packages/{artifact_id} 返回 ZIP 原始字节。
- POST /ingest/update-events 每次一个 JSON {device_id,release_id,policy_revision,update_id,sequence,from_version,target_version,actual_version,stage,occurred_at,error_code}。2xx 为确认，冲突 409。sequence 从 1 开始同设备同发布持续递增。stage 为 DOWNLOADING、WAITING_IDLE、INSTALLING、SUCCEEDED、FAILED、ROLLED_BACK。error_code 可空，非空时是简短大写错误码。

## Google Ads 工作流目录

总控使用管理员网页会话和 CSRF 令牌执行发布操作。工作流定义见 [ads_catalog.py](ads_catalog.py)。旧格式校验固定的六个业务节点。`schemaVersion: 2` 校验手动触发器、支持的节点和动作以及从触发器出发的单条连线链，按连线顺序生成规范化定义和摘要。任务输入、附件和预授权由成员本机保管。

- `GET /admin/workflows` 返回历史版本、默认版本和目录修订号。
- `POST /admin/workflows/ads-onboarding/publish` 接收 `version`、`graph`、`expected_revision`。成功发布后新版本成为默认。
- `POST /admin/workflows/ads-onboarding/{version}/activate` 通过 `expected_revision` 核对变更，支持回退。修订号冲突返回 409，客户端需重新核对。
- 设备令牌通过 `GET /workflows/catalog` 获取身份、角色、修订号和默认版本。支持新版画布的客户端发送 `schema_version=2`。旧客户端在新版画布激活后获取最近激活的兼容版本。心跳返回 `workflow_revision`。通过 `GET /workflows/ads-onboarding/{version}` 按任务绑定版本取回定义，客户端校验摘要和节点后使用。

## Automa 插件版本

- `GET /admin/plugins/automa/releases` 使用管理员网页会话分页查询插件版本。`POST` 同一路径使用管理员会话和 CSRF 令牌，提交 `package`（ZIP）、`metadata`（签名 JSON 文件）和 `changelog`（1–4000 字符）。签名和压缩包校验通过后立即发布。再次提交同一签名文件和说明可返回原发布结果。不同发布必须递增插件版本号和签名修订号。
- `GET /plugins/automa/check` 使用设备令牌，查询参数为 `client_version`（当前运行的客户端版本）和 `protocol`（Automa 桥接协议版本）。返回 `{metadata,changelog}`，两个字段在没有兼容发布时均为 `null`。`GET /plugins/automa/packages/{artifact_id}` 使用相同查询参数和鉴权下载兼容发布的 ZIP。下载用 `metadata` 中经签名的文件名确定。
- 插件签名目标为 `automa-<version>.zip`，自定义字段为 `{plugin,version,revision,protocol,min_client,max_client}`。`plugin` 为 `automa`，`revision` 为独立递增的签名修订号，`min_client` 和 `max_client` 为含边界的兼容范围，`max_client` 可以为 `null`。桥接协议不同的插件不匹配。ZIP 上限 32 MiB，元数据上限 512 KiB。服务端和客户端使用预先配置的公开信任根验证签名。下载和安装要求元数据有效，已安装插件可在元数据有效期结束后继续使用，仍须通过签名、包校验和信任根有效期检查。

## 任务监控

设备通过心跳发送 runtime，字段与校验见 [Runtime](tasks.py)。cpu_percent 为整机 CPU 使用率整数百分比，available_mb 为可用内存，两者无法采集时可为 null。max_concurrency 为用户设定的 1–32 并发上限，running、queued 分别为正在执行和排队的任务数。blocked_reason 取 cpu、memory、unavailable 或 null。

设备列表用最近一次心跳计算 activity。资源限制新任务启动时为 BLOCKED，即使已有任务正在执行。其余依次按运行数、排队数判断 RUNNING、QUEUED、IDLE。离线、未连接或没有运行快照的设备，activity 与 runtime 都为 null，不参加任何 activity 筛选。

### 设备上报

`POST /ingest/task-events` 使用设备令牌，发送 `{device_id,events}`，每批 1–100 条。一次请求原子写入，成功返回 `{accepted: 条数}`，包含内容一致的重发条目。网络异常可重送原批。参数非法返回 422，设备 ID 不符返回 403，任务归属、固定字段、同序号内容或终态冲突返回 409 并审计。整批失败时不确认任何条目。上报任务不更新设备心跳。

新旧客户端并存时，先升级 API 和网页。对旧总控的 HTTP 422，客户端将含 API 新步骤或状态的执行记录留在本机，单独补报其余兼容记录。下一轮重试原始事件，不改写已获批、拒绝或等待状态。上报内容不包含表单、CID、项目 ID、凭据和付款金额。

每条事件字段见 [TaskEvent](tasks.py)，未列入协议的字段会被拒绝。服务端不接收原始表单、浏览器环境 ID、调试地址或自由文本日志。

| 字段 | 含义 |
| --- | --- |
| run_id、batch_id | 32 位小写十六进制任务编号和批次编号。run_id 唯一且绑定最初上报设备 |
| row_number、workflow_id、version | 表格任务序号，从 1 开始。registration 和 grouped 预览为 1.0.0。ads-onboarding 使用已发布的三段式版本，管理员草稿调试标为 0.0.0。同一次执行的批次、行号、工作流和版本固定 |
| sequence、occurred_at | 单任务从 1 递增的事件序号，客户端带时区的发生时间。按序号确定先后，迟到事件可补齐历史 |
| step | queue、resources、prepare、authorize、open、connect、execute、verify、close、finish。Ads 专用步骤为 ads_target、ads_business、ads_settings、ads_billing、ads_verification、ads_review、ads_api |
| status | 过程为 queued 或 running。finish 为唯一最高序号，可回传 previewed、failed、unknown 或 cancelled。Ads 任务另有 completed、paused、reviewing、verified、rejected、supplement 和 api_disabled、api_test、api_pending、api_approved、api_denied，详见 [tasks.py](tasks.py) |
| error_code、failed_step、needs_check | 终态可附固定错误码、故障步骤和环境待检查标记，默认 null、null、false。环境未能释放可与预览核对成功同时出现 |

### 网页只读查询

- `GET /dashboard/tasks` 分页返回各任务最高序号的事件。可按安装 ID device_id、批次 batch_id、状态 status 和是否长时间无进度 stalled 筛选。q 支持设备别名、成员名、任务或批次编号前缀。按最新进度的服务端接收时间倒序，同批次同时间按行号升序。
- 每项另含 alias、member、device_id、device_status、started_at、received_at、stalled。started_at 取序号 1 的发生时间，尚未收到时为 null。received_at 为服务端首次接收这条最新事件的时间。running 状态超过 180 秒没有更新序号时 stalled 为 true。离线和停滞只提示进度可能已过期，状态保留客户端最后上报的值。
- `GET /dashboard/tasks/{run_id}` 返回同一摘要及 events 数组，每条记录附 received_at，按 sequence 升序。记录数小于最新序号时仍有历史未补齐。管理员可查团队历史，成员可查本人历史。越权查询详情与任务不存在均返回 404。
