# Auto Magic

Auto Magic 提供桌面客户端、FastAPI 服务和 Vue 总控网页。成员通过单条表单或 Excel / CSV 在本机调度获准的 Hubstudio 环境。管理员在网页上查看全队设备、资源、任务和异常步骤，普通成员只看自己名下的记录。总控不远程操纵浏览器。

客户端「运行工作流」和「批量任务」共用 [Python 单任务执行器](./client/executor.py)。当前流程为两种内置表单预览，只用虚构数据，不向网站提交。任务事件不含表单、环境 ID 和调试地址。参见[批量操作](./client/README.md#批量任务)、[Mac 调试](./client/README.md#mac-单任务调试)和[总控查询](./web/README.md#使用)。

[第一阶段计划与验收清单](./第一阶段实施计划.md) · [服务端与账号管理](./server/README.md) · [桌面端与 Hubstudio](./client/README.md) · [总控网页](./web/README.md) · [接口字段](./contracts/README.md) · [Windows 构建和部署](./deploy/README.md)

[正式站点运维](./deploy/host/README.md) · [Windows 首装下载](https://auto-magic.ppspace.xyz/api/v1/downloads/client/file) · [跨平台构建](./deploy/cross/README.md)

## 本地启动

在仓库根目录执行。开发环境使用 uv、Python 3.12、Node.js 22.12+ 或 24+。默认 SQLite 数据保存在 `deploy/data/`。迁移可重复执行，创建账号只需一次，交互输入密码。仓库中没有预设密码。

```sh
uv sync --locked --all-extras
npm --prefix web ci
npm --prefix web run build
uv run --no-sync python -m server.cli migrate
uv run --no-sync python -m server.cli create-user admin --role admin
uv run --no-sync uvicorn server.main:app --host 127.0.0.1 --port 8000
```

打开 [总控网页](http://127.0.0.1:8000/)，用管理员账号登录。在第二个终端从同一仓库目录启动桌面端。

```sh
uv run --no-sync python -m client
```

1. 管理员在网页的「用户管理」中创建普通成员。成员进入客户端「连接设置」，输入账号、密码，点击登录。正式安装版已预填总控地址，开发环境使用 `http://127.0.0.1:8000`。设备别名默认使用本机名。需要换账号时，在「连接设置」中退出登录，再输入另一账号的用户名和密码。同一安装在总控始终只占一行，切换账号后显示当前登录者。
2. 查看「设备列表」。登录后客户端立即上报，之后每 15 秒发送心跳。主动退出登录会立即显示「未登录 · 离线」，并保留最后心跳。意外断网、关机或关闭程序时，超过 45 秒未收到心跳才判为离线。实际版本取最后心跳，更新阶段取该次发布的事件。
3. 在本机 Hubstudio 登录并开启 Local API。客户端默认打开「浏览器环境」，从本机 6873 端口自动读取当前账号获准的全部环境，无需填写配置或先登录总控。仅在能确认实例归属时启用关闭按钮。
4. 发布前配置 [签名和信任根](./deploy/README.md)。源码模式只检查版本。自动下载、切换和回滚由安装版的独立更新器执行。

### 更新已有环境

先备份服务端数据库并执行上面的迁移命令至 `0003`，然后更新 API 和网页，再启用新版客户端。旧客户端仍可上报在线状态，没有资源和任务数据时网页显示「未上报」。新版客户端在本机独立运行，登录后创建的任务按原账号补报。未登录时的记录仅在本机查看。客户端扩展继续锁定已核验的 0.2.1，详见[客户端说明](./client/README.md#运行工作流)。

## 验证

```sh
uv run --no-sync python -m pytest -q
uv run --no-sync ruff check .
uv run --no-sync ruff format --check .
npm --prefix web test
npm --prefix web run test:live
```

浏览器测试需要 Playwright Chromium 或已安装 Chrome，见[配置方法](./web/README.md)。默认 Python 测试使用临时 SQLite。设置 `AM_TEST_POSTGRES` 为独立测试库的 `postgresql+psycopg://…` 地址后，服务端及交付测试会为每个用例单独创建和清理 schema。

| 验证层次 | 当前覆盖 |
| --- | --- |
| [服务端](./tests/test_server.py) | 登录和权限隔离、心跳边界、并发、幂等、过期预览、版本校验与事件乱序 |
| [本机适配](./tests/test_client.py)及[桌面界面](./tests/test_client_ui.py) | 模拟 Hubstudio 分页、权限、限流、超时、外部重开和进程归属，离屏验证窗口、心跳与定时检查 |
| [分发器](./tests/test_dispatcher.py)和[表格](./tests/test_task_sheets.py) | 整表校验、同环境串行、不同环境并发、真实启动前复查、资源等待、停止新任务、异常回收和中断恢复 |
| [更新器](./tests/test_updater.py)及[交付联调](./tests/test_delivery.py) | 临时签名密钥、真实 HTTP 服务、下载、等待环境释放、切换、模拟自检失败和断电恢复。系统凭据库与 Windows 进程使用测试替身 |
| [浏览器联调](./web/tests/live.mjs) | 真实网页、API 与签名验证，临时账号和模拟设备事件，测试结束后清理 |
| 真机验收 | 仍需 Windows x64 安装、真实 Hubstudio 启停、升级重启、断电和回滚。详见[验收清单](./第一阶段实施计划.md) |

本阶段采用单团队、单一稳定渠道和完整包全量发布。客户端与报告服务、更新服务分别通信，当前二者同源，避免将设备令牌发送至其他主机。Windows 客户端更新包的数据兼容版本仍为 1，本机启动时按需新增记录表。服务端迁移编号独立管理。不支持强制升级、灰度发布或在线根密钥轮换。
