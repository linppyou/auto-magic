# Google Ads 开户流程 · 到 SSN 入口

本次选择已有的 HubStudio 环境，从 Gmail 进入 Google Ads，完成「仅开设账号」。用户手动继续组织问卷后，页面已到 **Confirm your SSN number → Verify your identity**。本图截至此处，尚未提交 SSN 或驾照。

**查看画布**　客户端 1.0.11 内置 Automa 0.3.1。从「管理员调试」进入 Automa，在「工作流」列表打开「Ads 开户 · SSN 入口」。如需单独导入副本，点「新建工作流」旁的下拉箭头，选「导入工作流」，选择 [ads-before-ssn.automa.json](ads-before-ssn.automa.json)。按编号从左到右阅读，窗口较小时可点画布底部的适应视图按钮。

画布包含六个主节点、五条连线和六张可编辑注释卡。它单独保存，默认停用，适合核对步骤。总控发布使用[完整七节点模板](extension/ads-onboarding.automa.json)，其验证节点还能执行后续步骤。这里的结束位置只适用于这份流程图。

## 本次路径

| 阶段 | 页面与操作 | 如何确认 |
| --- | --- | --- |
| 01 · 环境与任务 | 客户端选择已有环境，核对环境 ID 和目标邮箱。新建环境是另一个入口，取得环境 ID 后汇入同一流程。 | 本次使用已有环境。运行时指定任务模式与网站地址。 |
| 02 · Gmail 与 Ads | 登录后核对当前邮箱。Gmail 切换为英文并复核，从右上角 Google 应用菜单进入 Ads。 | 新标签页显示目标客户编号（CID），首次开户向导已是 English (US)。 |
| 03 · 业务资料 | 在 **About your business** 填写本次网站并点 **Next**。复核自动建议，清空描述、移除产品标签、取消图片来源网页的勾选。**Link accounts** 选 **Skip**，目标页选 **Set up an account only**。 | 出现 **Confirm your account settings**。本次走仅开户路径，未创建广告系列。 |
| 04 · 地区设置 | 核对 **United States**、**Los Angeles Time** 和 **USD**。更改国家后重新检查时区和币种，再点 **Continue**。 | 页面切换至账单设置。洛杉矶时区按地区识别，夏令时会改变 GMT 偏移量。 |
| 05 · 账单与回执 | 本次保存并回读了选中的付款方式。Google 顾问联系选 **No**。提交后页面一度提示关闭广告拦截器。 | 通过同一 CID 回到后台并看到验证待办，确认账号可用。页面提示的临时预授权金额只适用于本次，银行侧结果未核实。 |
| 06 · 广告主验证入口 | 欧盟政治广告声明选 **No**，之后该项从待办移除。用户在组织问卷选择页面所列广告主及「不代管其他组织」，并手动继续。 | 用户截图显示已进入 SSN 表单。披露姓名与证件姓名不一致，付款方声明也没有完成回执。这两项保留为待核对。 |

## 运行参数与分支

| 参数 | 这一步如何使用 |
| --- | --- |
| `task_id`、`mode` | 独立任务使用唯一编号。首次开户用 `create`，接续已有账号用 `resume`，只读查询用 `check`。已暂停任务从原执行记录继续。 |
| `environment`、`new_environment` | 二选一。已有环境按 ID 选择。客户端新建环境成功后保存返回的 ID，后续继续使用该环境。 |
| `params.email`、`params.cid` | 首次开户需要邮箱。已知 CID 时一并核对，多账号时不能靠列表顺序确定目标。首次开户碰到已有工作区时暂停核对。 |
| `params.website_url` | 首次开户必填。网址随任务变化，写入网站输入框，保留可选的商家名称栏。 |
| `params.country`、`params.timezone`、`params.currency` | 当前模板的固定值为 `US`、`America/Los_Angeles`、`USD`。 |
| `params.billing`、`authorization.actions` | 由当次任务提供资料和授权。表单中的选择、银行卡信息和授权额度不随画布导出。 |

**分支区分**　已有工作区的 **Create → Campaign → Sales** 属于较早的广告系列试跑路径。本次按首次开户向导进入 **Set up an account only**。两条路径在不同页面出现，不能串成一条默认步骤。

## 实测与代码的对应关系

| 范围 | 代码与状态 |
| --- | --- |
| 客户端 | [任务参数](../../client/ads_inputs.py)、[环境准备与任务分发](../../client/ads.py)和[阶段判断](../../client/ads_flow.py)负责把表单、Excel、JSON 输入交给同一执行流程。 |
| 自部署 Automa | [原始模板](extension/ads-onboarding.automa.json)定义业务节点，[扩展桥接](extension/ads-bridge.js)负责 Gmail、应用菜单、标签页归属和页面读回。 |
| 0.3.1 修复 | [开户页脚本](overlay/ads-signup-page.js)将介绍弹窗与顶部导航分开，兼容带星号的 `Enter a web page URL*`，并识别共用容器里的描述与产品字段。[回归用例](../../tests/test_ads_signup_live.py)覆盖这些页面变体。 |
| 临时实测 | 登录、部分付款页操作和问卷核对使用了本机临时脚本。正式客户端遇到登录页会暂停。组织问卷的最后选择由用户完成。 |

流程图里没有真实邮箱、账号编号、支付凭据、证件图片或身份号码。图中状态记录本次实测结果，不会在导入后自动读取线上账号。
