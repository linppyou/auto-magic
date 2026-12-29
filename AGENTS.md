# Auto Magic 项目协作指南

## Windows 客户端测试

在已配置的 Mac 上测试 Windows 客户端时，直接使用本机 SSH 别名 `test_windows`。该别名可跨 Codex 会话复用连接，并在启用自动重连时按需重连。无需创建 Windows 用户或重新配置 SSH。

测试前先检查连接并核对远端身份。

```sh
ssh -O check test_windows
ssh -T test_windows whoami
```

- 远程执行命令用 `ssh -T test_windows '命令'`。传输文件用 `scp` 或 `sftp`，远端同样使用 `test_windows`。只传测试所需文件，使用独立临时目录。
- 测试步骤见 [Windows 安装包验证](deploy/cross/README.md#验证)和[客户端说明](client/README.md)。SSH 会话与交互桌面分开，离屏自检通过不代表可见窗口已验收。
- 如果连接失败，检查本机别名和测试机网络。若用户手动暂停了自动重连，尊重该状态。需要恢复时可在 Mac 上运行 `"$HOME/Downloads/AutoMagic-Mac/连接 Windows.command"`。测试结束后保留共享连接。
- 认证由本机 SSH 和 macOS 钥匙串处理。不要索取或显示密码、私钥等凭据，也不要把它们写入仓库、命令行、日志或测试报告。
