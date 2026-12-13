# 隔离的 DYNAMIS 提供方：简明指南

[English](isolated-provider.md) · [Русский](isolated-provider.ru.md) · [Español (breve)](isolated-provider.es.md) · [Français (court)](isolated-provider.fr.md)

接受模型放置的提供方会运行我们模型商店中的文件。签名和 SHA-256 校验能证明文件就是 Hugging Face 上发布的那个，
但不能证明它无害：GGUF 解析器过去出现过内存安全漏洞。因此代理**和**推理引擎都应运行在碰不到您的文件、密钥和局域网的
地方。从代理 0.2.1 起，只有声明了隔离方式的提供方才会收到放置。

这是一份简明指南。完整指南（隔离能防什么、不能防什么，如何封闭局域网，怀疑被入侵时怎么办）有英文版
（[isolated-provider.md](isolated-provider.md)）和俄文版（[isolated-provider.ru.md](isolated-provider.ru.md)）。

## 各系统安装的内容

- **Linux：** 两个系统服务，`dynamis-engine`（自带的 Ollama，监听 127.0.0.1:11435）和 `dynamis-agent`，使用动态用户，
  不能访问 `/home`，也不能访问私有网络。
- **macOS：** 在 `~/.dynamis-isolated` 中安装由 Ollama 签名的独立 Ollama 和第二个代理，各自作为 LaunchAgent 运行在
  从“全部拒绝”开始的 `sandbox-exec` 配置下。无需 sudo。
- **Windows：** 一个服务 `DynamisProvider`，使用虚拟账户、受限 SID、最小权限、一条阻止私有网络的防火墙规则，以及位于
  `C:\ProgramData\Dynamis` 的独立 Ollama。使用 `-Wsl` 时则改为一个独立的 WSL2 发行版。

您自己的 Ollama、LM Studio 和常规 DYNAMIS 代理都不会被改动。

## 命令

每个隔离代理都有自己的面板，地址为 **127.0.0.1:7842**；同一台电脑上的常规代理仍使用 7841。面板命令会带着本机令牌打开
浏览器；没有浏览器时则打印地址。再次运行安装程序会就地更新，并保留提供方身份和已放置的模型文件。

**macOS**（无需 sudo）：

```sh
curl -fsSL https://dynamis.modelmarket.dev/install.sh | sh -s -- --isolated            # 安装或更新
DYNAMIS_HOME=$HOME/.dynamis-isolated/agent DYNAMIS_PANEL_ADDR=127.0.0.1:7842 \
  $HOME/.dynamis-isolated/bin/dynamis-agent -panel                                     # 面板
curl -fsSL https://dynamis.modelmarket.dev/install.sh | sh -s -- --uninstall-isolated  # 卸载
```

**Linux**（root）：

```sh
curl -fsSL https://dynamis.modelmarket.dev/install.sh | sudo sh -s -- --isolated            # 安装或更新
sudo DYNAMIS_HOME=/var/lib/private/dynamis DYNAMIS_PANEL_ADDR=127.0.0.1:7842 \
  /opt/dynamis/bin/dynamis-agent -panel                                                     # 面板
curl -fsSL https://dynamis.modelmarket.dev/install.sh | sudo sh -s -- --uninstall-isolated  # 卸载
```

**Windows**（以管理员身份打开的 PowerShell）。安装或更新：

```powershell
& ([scriptblock]::Create((irm https://dynamis.modelmarket.dev/install.ps1))) -Isolated
```

面板。文件夹 `C:\ProgramData\Dynamis` 只有 SYSTEM、管理员和该服务本身可以读取，所以这里同样需要管理员 PowerShell：

```powershell
$env:DYNAMIS_HOME="$env:ProgramData\Dynamis\agent"; $env:DYNAMIS_PANEL_ADDR='127.0.0.1:7842'; & "$env:ProgramData\Dynamis\bin\dynamis-agent.exe" -panel
```

卸载：使用同一行安装命令，把 `-Isolated` 换成 `-UninstallIsolated`（加 `-Purge` 会同时删除提供方密钥）。

**Windows + WSL2**（`-Isolated -Wsl`）。面板命令会打印地址；在 Windows 浏览器中打开即可，因为 WSL 默认把 127.0.0.1 转发到 Windows：

```powershell
wsl -d dynamis -u root -- env DYNAMIS_HOME=/var/lib/private/dynamis DYNAMIS_PANEL_ADDR=127.0.0.1:7842 /opt/dynamis/bin/dynamis-agent -panel
```

说明：
- 从 0.2.7 起，每个安装程序结束时都会打印其面板命令。0.2.7 之前，Linux 和 WSL 上的代理面板在 7841；再次运行安装程序
  会把它移到 7842。
- 从 0.2.8 起，Windows 服务可以安装在非英文 Windows 上。0.2.7 安装程序用英文名称指定 Administrators 组，在俄文 Windows
  上因 `IdentityNotMappedException` 而中止；0.2.8 改用众所周知的 SID。在这种未完成的安装上运行 0.2.8 安装程序即可完成
  安装，已下载的 Ollama 会保留。
- macOS 命令已于 2026-12-13 在一台 M4 Mac 上执行。Linux、Windows 和 WSL 的面板命令是按安装程序的路径写出的，尚未在这些
  系统上运行过。

## 版本要求

放置需要代理 0.2.4 或更高版本（它要求每个被放置的模型都有所有者签名；0.2.5 还会检查引擎是否使用代理的聊天模板）、
Ollama 0.17.1 或更高版本，以及上述任一种隔离安装。代理版本较旧时，安装程序会保持放置功能关闭。
