# Windows 构建、发布与部署

构建包含「运行工作流」的客户端时，先在仓库根目录执行 `uv run --extra client python -m deploy.automa build`，生成[固定版本的插件](./automa/README.md)。打包时校验预览 ZIP 的受信摘要，安装自检也会检查随包插件。

## 构建和签名

在受控 Windows x64 构建机上使用 Python 3.12、uv、Inno Setup 6.3 或更新的 6.x 版本。下面的 PowerShell 命令从仓库根目录执行。签名目录放在仓库和服务端之外，首次初始化时目录必须尚不存在。

```powershell
uv sync --locked --extra client --extra build
$keys = Join-Path $env:USERPROFILE 'AutoMagicSigning'
uv run --no-sync python -m deploy.release --keys $keys init
$compiler = Join-Path ${env:ProgramFiles(x86)} 'Inno Setup 6\ISCC.exe'
uv run --no-sync python -m deploy.windows --keys $keys --version 1.0.0 --revision 1 --setup-url https://console.example.com --iscc $compiler
```

将示例地址替换为自己的总控 HTTPS 根地址。构建工具用 PyInstaller 生成主程序目录，构建入口注入版本号。固定启动器和独立更新器共用一份引导程序，通过启动参数区分职责。首装程序由 Inno Setup 生成，按当前用户安装，桌面快捷方式始终指向启动器。分发前应通过受信渠道核验首装程序，当前构建脚本未集成 Windows Authenticode 签名。

| 文件 | 用途 |
| --- | --- |
| 签名目录内的 `root.json` | 公开信任根，随首装自动嵌入。仅将该文件复制到服务器的 `deploy/data/root.json` 或由 `AM_TRUSTED_ROOT` 指向的位置 |
| 签名目录内的四个 `.key` | 私钥以未加密 PEM 保存。限制目录权限，保护并备份密钥。初始化后根私钥可移至离线保管，日常签名不需要它。不要将私钥交给网页、服务器或客户端 |
| `dist/AutoMagic_Setup.exe` | 首次安装，包含公开信任根、预填地址、启动器、更新器和初始应用 |
| `dist/releases/AutoMagic-<版本>-win-x64.zip` 和同名 `.json` | 在管理页同时上传。ZIP 为完整应用目录，JSON 包含三份签名元数据，绑定版本、平台、稳定渠道、修订号、更新器要求、数据结构、长度和摘要 |

后续发布使用同一套密钥，递增版本和修订号。无需再次运行初始化命令，也无需向成员发送新安装包。

```powershell
uv run --no-sync python -m deploy.windows --keys $keys --version 1.1.0 --revision 2
```

在「版本管理 → 新建版本」上传新生成的 ZIP 和 JSON，填写更新说明，创建草稿，核对兼容设备数和离线数后确认发布。更新说明仅供显示。单渠道策略在构建时签名，服务端按管理员确认结果激活，不持有签名密钥。已发布版本不可替换。更新元数据默认有效期 90 天，根有效期 5 年。到期前需提前安排后继版本或可信修复安装，首期没有在线根轮换。

## 独立发布 Automa 插件

先在总控部署迁移 `0006`，并在客户端启用插件更新功能。以后保持桥接协议兼容的插件修复可通过插件发布独立交付。使用[插件构建流程](./automa/README.md#从固定源码构建)生成 ZIP，再在受控签名环境使用与首装程序相同的签名目录，指定插件版本、插件发布修订号和支持的客户端范围。以下版本仅为示例，`--version` 须与 ZIP 的清单版本对应，`--min-client` 须使用已验证支持此插件的客户端版本。

```sh
uv run --no-sync python -m deploy.release --keys "$HOME/AutoMagicSigning" build-plugin \
  --package dist/automa/auto-magic-preview-0.3.18.zip \
  --version 0.3.18 --revision 1 --min-client 1.0.31
```

`--max-client` 可指定客户端兼容上限。`--protocol` 默认使用桥接协议 `1`。构建将生成 `dist/plugins/automa/automa-0.3.18.zip` 及同名 `.json`。发布时备妥同版插件构建生成的源码包，供使用者获取。

管理员在总控打开「工作流 → 发布插件」，上传同一次签名构建的 ZIP 和 JSON，填写更新说明并勾选发布确认。点击「校验并发布插件」后，核对结果中的插件版本、客户端兼容范围和桥接协议。成员可在 Google Ads 区域点击「更新插件」，客户端按版本和桥接协议选择相容的发布。

维护工具可通过管理员会话和 `X-CSRF-Token` 向 `POST /api/v1/admin/plugins/automa/releases` 提交 multipart 字段 `package`、`metadata` 和 `changelog`，并用同路径 `GET` 核对历史记录。刷新网关配置后应验证上传请求体上限与 API 匹配。

## Windows 验收

1. 在独立测试发布源及两台无 Python 的 Windows 电脑安装首版。使用各自的账号和密码登录，核对网页的实际版本和设备 ID。
2. 在 A 上用客户端打开测试环境，B 保持空闲。发布新版。用「检查更新」触发一次即时检查，另测启动、联网恢复及定时检查。核对 B 自动重启，A 保持等待直到环境释放，随后自动升级。
3. 在测试构建机提取一个已打包的旧主程序目录，用独立测试密钥签署为更高版本，模拟新版自检失败。下面示例只用于隔离测试源。主程序内置版本与目标不符时，自检会拒绝启动，更新器应恢复原版本和配套数据库，重新启动后应显示已回滚。

```powershell
uv run --no-sync python -m deploy.release --keys $keys build --app dist/AutoMagicApp --version 1.1.1 --revision 3
```

4. 从快捷方式重启并核实配置、登录和上报记录，确保同一失败构建不循环安装。另测切换中断、空间不足和恢复联网后的结果补报。异常恢复前不要手动删除 `updates/` 或修改版本指针。

## 服务端部署

开发环境可参考[本地启动](../README.md)。部署示例使用 Compose、Caddy、PostgreSQL 17 和 FastAPI。域名需指向服务器，允许访问网关的 80 和 443 端口。接口和数据库不映射宿主机端口。先把公开信任根放入 `deploy/data/root.json`。在受保护的 `deploy/.env` 中配置 `AM_DOMAIN` 和随机生成的 `AM_DB_PASSWORD`。域名不带协议或路径，密码由容器环境注入。

```sh
docker compose -f deploy/compose.yaml config --quiet
docker compose -f deploy/compose.yaml up -d --build
docker compose -f deploy/compose.yaml exec api python -m server.cli create-user admin --role admin
docker compose -f deploy/compose.yaml exec api python -m server.cli create-user alice
```

API 启动时先迁移数据库，再提供同源网页与 API。数据库、发布包和证书使用独立持久卷。示例复用一个数据库账号执行迁移和应用查询，正式上线前应分离迁移账号与应用权限，增加入口限流，备份并验证数据库、更新包与密钥的恢复。API 只应在隔离内网接受入口代理请求。
