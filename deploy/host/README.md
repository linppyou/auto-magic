# 正式站点运维

[总控网页](https://auto-magic.ppspace.xyz/) · [Windows 安装器](https://auto-magic.ppspace.xyz/api/v1/downloads/client/file) · [安装器版本与校验值](https://auto-magic.ppspace.xyz/api/v1/downloads/client)

现有服务器通过系统 Nginx 按域名路由。独立 Compose 项目 `auto-magic` 运行 PostgreSQL 17 和 API，网页由 API 同源提供。只将 API 绑定到本机 `127.0.0.1:18793`，数据库没有外部监听端口。请勿在同一主机并行使用上级目录中的独立网关部署示例。

## 连接与日常操作

这台 Mac 的 SSH 别名为 `auto-magic-prod`。本机连接参数和钥匙串入口见未纳入 Git 的 `deploy/production.local`。以下命令均从仓库根目录执行。

```sh
~/.config/auto-magic/ssh-prod 'docker ps -f name=auto-magic'
~/.config/auto-magic/ssh-prod 'docker logs --tail 50 auto-magic-api-1'
```

管理员登录总控的「用户管理」后，点击「新建用户」，填写用户名和密码。普通成员在 Windows 客户端使用该账号和密码登录，服务端自动登记设备。原有已登录设备可继续使用。管理设备停用时可在服务器运行 `docker exec auto-magic-api-1 python -m server.cli revoke-device <设备 UUID>`。

## 更新服务端和网页

```sh
uv sync --locked --all-extras
npm --prefix web ci
.venv/bin/python -m pytest -q
deploy/host/upload.sh
```

脚本构建前端，用锁文件导出服务端依赖，上传应用到新时间戳目录，构建镜像并运行迁移和健康检查。检查通过后将 `/opt/auto-magic/current` 指向新目录。发布过程中可能短暂中断。迁移前备份数据库，应用回退前确认数据库向后兼容。脚本不会替换系统 Nginx 配置、清空数据库或更新公开安装器。如更新反向代理，先备份站点配置，修改后用 `nginx -t` 检查再平滑重载。

## 更新公开安装器

按[跨平台构建说明](../cross/README.md)生成新版本并核验。仅把已测试的安装器上传至首次下载入口，版本参数应与安装器内置版本一致。

```sh
.venv/bin/python -m deploy.host.publish_installer dist/cross/AutoMagic_Setup.exe --version 1.0.7
```

上传脚本核验长度、SHA-256 和 PE 文件头后，原子切换公开下载清单。旧版本或相同版本不同内容会被拒绝。服务器通过只读挂载提供该目录。已安装设备的自动升级另走[签名发布流程](../README.md)，使用既有签名目录并递增版本号及修订号。不要重新生成信任根。

| 服务器路径 | 内容 |
| --- | --- |
| `/opt/auto-magic/releases/<构建时间>/` | 已部署应用、构建文件与 Compose 配置 |
| `/opt/auto-magic/data/` | 安装器、公开信任根、客户端更新包和独立存放的 Automa 插件包 |
| `/opt/auto-magic/private/db.env` | 数据库凭据，仅限服务器管理员 |
| `/www/server/panel/vhost/nginx/auto-magic.ppspace.xyz.conf` | 站点配置。仓库副本见 [nginx.conf](./nginx.conf) |
| `/opt/auto-magic/challenge/` | Certbot HTTP 验证目录，保留以便自动续证 |

1.0.5 在 Windows 测试机上通过桌面自检、授权环境列表读取、更新包签名及摘要校验。更新器会等待客户端持有的环境释放。1.0.2–1.0.4 的部分安装可能在检查更新时缺少校验依赖，若出现此情况，请先在本机确认所有环境已安全关闭，退出客户端，再使用正式安装器进行修复安装。安装器若检测到旧版，请先用 Windows「已安装的应用」卸载旧程序，保留用户数据及系统凭据。Windows Authenticode 证书签名尚未配置。

1.0.6 已在 Windows 桌面验证两名普通成员登录、退出、密码错误后重试和重启切回原账号，也验证了已在 1.0.5 退出的用户升级后能直接编辑账号。历史更新事件仅由对应成员补报。

1.0.7 使用固定安装标识合并设备展示，退出登录立即离线。已在 Windows 登录桌面与正式网页共同验证登录、退出、错误密码、换账号和重开切回，均只显示一台测试电脑。旧版合并操作见[服务端说明](../../server/README.md)。
