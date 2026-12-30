# 在 macOS 或 Linux 上制作 Windows x64 安装包

构建桌面客户端时，先将[桌面版固定插件](../automa/README.md#桌面接入)放入 `dist/automa/auto-magic-preview-0.3.18.zip`。打包时校验预览 ZIP 的受信摘要，安装自检也会检查随包插件。

这条构建路径为已配置的服务地址制作首装包。运行时包含 [CPython 3.12.10 官方 Windows x64 嵌入包](https://www.python.org/downloads/release/python-31210/)、Windows 版 Qt Essentials 和项目锁文件中客户端所需的 wheel。用户无需额外安装 Python。桌面程序一并携带驾照正面识别所需的离线 OCR 引擎和模型。原有 [Windows 原生构建](../windows.py) 保留。

## 构建

在仓库根目录准备 Python 3.12、uv 和 curl。Apple Silicon Mac 在没有系统 `makensis` 时使用校验了 SHA-256 的 Homebrew NSIS 3.13 安装包，仅解压到 `build/cross/`。其他平台请先配置 `makensis`。构建工具 Zig 和 pefile 自动装到 `build/cross/tools/`。

```sh
uv sync --all-extras --frozen
.venv/bin/python -m deploy.cross.build \
  --version 1.0.6 \
  --root deploy/data/root.json \
  --server https://auto-magic.ppspace.xyz
```

- `--root` 指向公开的 TUF 信任根。构建会检查根签名与有效期，不需要任何签名私钥。
- `--server` 是首装时预填的 HTTPS 服务根地址。仅回环地址允许使用 HTTP。
- 输出为 `dist/cross/AutoMagic_Setup.exe` 及同名 `.sha256`。重新构建会替换这些文件和 `build/cross/install/`。正式发布请保留原始文件与校验值。
- 只需版本目录时加 `--stage-only`。向版本管理页发布更新前，将 `build/cross/install/versions/<版本号>/` 作为 `python -m deploy.release --keys <外部签名目录> build --app` 的输入，再提供相同的 `--version`、新的 `--revision` 及输出目录。签名目录应与构建目录分开。
- 构建流程不生成 Windows Authenticode 签名。若需要使用企业代码签名证书，请在受控签名流程完成签名并重新计算最终文件的 SHA-256。TUF 软件更新签名是单独的校验步骤。

## 文件结构与运行方式

安装器使用当前 Windows 账户，默认写入 `%LOCALAPPDATA%\Programs\AutoMagic`，并在桌面及开始菜单创建快捷方式。桌面快捷方式指向固定的 `AutoMagic.exe`。已安装用户从客户端「软件更新」获取新版本。首装包检测到现有的 `current.json` 时会停止，避免覆盖已升级的版本。通过 Windows 设置卸载只清理程序与快捷方式，独立的 `%LOCALAPPDATA%\AutoMagic` 目录及系统凭据保留。

三个 x64 图形入口使用同一份 [C 启动程序](launcher.c)，按 [Python 嵌入式应用说明](https://docs.python.org/3.12/using/windows.html#the-embeddable-package) 调用 `Py_Main`。解释器参数由程序固定，`python312._pth` 将模块搜索范围限制到随程序交付的目录。分发时不携带独立的 Python 命令行程序。部分纯 Python 依赖收纳在 `pure.zip` 以减少文件访问。TUF 和 securesystemslib 的完整目录保留在磁盘，构建检查会核对隐式命名空间子模块，安装自检也会加载校验库。初次安装与从旧版本升级共用相同的桌面窗口图标，包含 16 至 256 像素的多种尺寸。

| 入口 | 加载位置 | 职责 |
| --- | --- | --- |
| `AutoMagic.exe` | 安装根目录 | 恢复中断的升级，读取版本指针，启动主程序 |
| `Updater.exe --apply` | 安装根目录 | 等待应用退出，独立复核软件包，切换、自检与回滚 |
| `versions\<版本>\AutoMagicApp.exe` | 本版本目录 | 加载 Qt、应用界面、登录与更新逻辑 |

启动器和更新器共用固定目录中的私有运行时。每个版本另有完整运行时。升级只替换版本目录。客户端和更新器的锁、安装阶段及失败恢复约定见 [客户端说明](../../client/README.md)。

## 验证

构建会检查 x64 PE 文件、图形入口、必要的 DLL、程序模块与证书包。在装有 7-Zip 的构建机上执行以下命令，逐文件比较安装包解压结果和构建目录，并验证安装包哈希。

```sh
.venv/bin/python -m deploy.cross.verify --sevenzip 7zz
```

在独立的 Windows x64 测试账户上安装后，从 PowerShell 检查程序。静默安装参数为 `/S`。

```powershell
$setup = Start-Process -FilePath .\AutoMagic_Setup.exe -ArgumentList '/S' -Wait -PassThru
if ($setup.ExitCode -ne 0) { throw "安装失败，退出码 $($setup.ExitCode)" }
$folder = Join-Path $env:LOCALAPPDATA 'Programs\AutoMagic'
$app = Join-Path $folder 'versions\1.0.6\AutoMagicApp.exe'
$probe = Start-Process -FilePath $app -ArgumentList '--install-test' -Wait -PassThru
if ($probe.ExitCode -ne 0) { throw "客户端自检失败，退出码 $($probe.ExitCode)" }
Start-Process -FilePath (Join-Path $folder 'AutoMagic.exe')
```

`--install-test` 检查 Windows 凭据后端是否可加载，创建临时数据目录并运行离线自检。自检也会初始化随包交付的 OCR 模型。它不会登录、访问服务、写入用户凭据或连接 Hubstudio。独立更新器使用 `--self-test` 对现有数据执行只读验证。1.0.3 起此检查强制使用离屏 Qt 平台，实际启动仍使用 Windows 原生平台。后续仍需在真实 Windows 电脑上检查设备登录、心跳、Hubstudio 授权环境、升级成功和自检失败恢复。


### 登录状态回归验收

在独立的 `AM_CLIENT_DIR` 下启动客户端，使用两名普通测试成员，保持总控管理员设备列表和设备详情可见。避免在测试报告中保存口令、令牌、原始安装标识或成员资料。对同一台测试电脑依次核对以下结果。

| 操作 | 当前账号 | 设备状态与数量 |
| --- | --- | --- |
| A 登录，等待首次心跳 | A | 一行，在线 |
| A 退出，保留原页面不手动刷新 | 未登录 | 同一行立即离线，最后心跳时间不变 |
| B 用错误密码尝试 | 未登录 | 仍离线，未产生新行 |
| B 正确登录 | B | 原行在线，设备 ID 不变 |
| B 退出并重开客户端，再次登录 A | A | 同一行在线，旧凭据不能上报 |

测试后注销临时账号，确认原用户的客户端身份和登录状态未改变。仅清理本次测试创建的账号和资料。

### 工作流独立试用包

准备好插件后，在具备上述构建工具的 Mac 或 Linux 主机执行。此入口不需要签名密钥，也不读取正式服务器配置。

```sh
uv run --no-sync python -m deploy.cross.preview
```

产物为 `dist/automa/AutoMagic-Workflow-Windows-x64.zip` 和同名校验文件。将完整 ZIP 解压，在 Windows 登录桌面运行 `Start.cmd`，脚本会设置单独的数据目录并启动 app 下的客户端。本包只供内部测试，未签名、没有正式更新器，也不会参与总控版本发布。不要替换正式版的启动器或把该 ZIP 上传到版本中心。

### 批量任务独立试用包

桌面端构建前需备好 [受信的 0.3.18 扩展](../../client/README.md#运行工作流)。在仓库根目录运行 `.venv/bin/python -m deploy.cross.preview --batch`，生成 `dist/automa/AutoMagic-Batch-Windows-x64.zip` 和同名校验文件。此版本包含 Excel / CSV 导入和本机步骤记录。解压后运行 `Start.cmd`，数据目录为 `%LOCALAPPDATA%\AutoMagic-BatchPreview`，与正式客户端、原工作流试用包隔离。需要查看任务总控时，先升级服务器到迁移 0006，再在「连接设置」登录。此包仅供内部验证，未签名，不可用于正式发布。

### Ads 独立试用包

运行 `.venv/bin/python -m deploy.cross.preview --ads` 生成 `dist/automa/AutoMagic-Ads-Windows-x64.zip` 和同名校验文件。完整解压后运行 `Start.cmd`，单独使用 `%LOCALAPPDATA%\AutoMagic-AdsPreview`。执行 `app\AutoMagicApp.exe --install-test` 可离屏验证临时数据库和随包扩展，无须登录。正常启动后需登录兼容的总控并同步工作流。**试用包中的授权动作会在所选真实环境生效，包括实际付款。** 请先用隔离的测试账号、只读模式及专用测试环境核对。
