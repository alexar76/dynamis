# 安全政策

[English](SECURITY.md) · [Русский](SECURITY.ru.md) · [Español](SECURITY.es.md) · [Français](SECURITY.fr.md) · **简体中文**

## 报告漏洞

请发邮件至 **qwezzy721@gmail.com**，主题写“DYNAMIS security”。不要为漏洞开公开 issue。请说明你发现了什么、如何复现，以及攻击者能得到什么。我们会阅读每份报告并通过邮件回复；请在公开之前给我们修复的时间。

范围内：中继服务器（`server/`）、联邦节点（`node/`）、提供方智能体及其本地面板（`clients/agent/`）、桌面面板（`clients/provider-app/`）、安装程序（`server/dynamis_server/web/install.ps1`、`install.sh`），以及公共中继 https://dynamis.modelmarket.dev。

范围外：模型回答的内容；仅仅耗尽免费试点的负载；需要提供方本人账户、令牌或签名密钥的发现。

## DYNAMIS 保护什么，不保护什么

- **请求不保密。** 中继和提供方电脑能读取每个请求和回答。只向公开市场发送公开或合成数据。
- **提供方的电脑。** 智能体不向网络开放任何端口：它只保持一条出站 TLS 隧道。它只响应四条路径（models、chat、completions、embeddings），按允许清单重建每个请求体（只有文本、限定大小、强制 `max_tokens`），只提供类型正确的模型；在 LM Studio 上只提供所有者已加载的模型。它拒绝服务可从网络访问的引擎。回答上限 16 MiB，请求 5 分钟后结束。
- **隔离。** 智能体以所有者的用户身份运行。在 macOS 上运行于限制文件和网络的沙盒配置中；在 Linux 上运行于 systemd 之下，系统只读。
- **本地面板** 只监听 127.0.0.1，需要所有者 Dynamis 目录中的令牌，拒绝 Host 不是本地的请求（DNS 重绑定），且不能被嵌入框架。
- **下载。** 安装程序用固定公钥验证已签名的 SHA-256 清单，再依据清单验证每个文件。在 Windows 上，只有带有效 Ollama 签名的 Ollama 安装程序才会运行；在 macOS 上，只有被 codesign 和 Gatekeeper 接受时才会运行。
- **准入。** 中继只接纳其运营者批准的提供方身份；身份就是提供方自己的签名密钥。

## 支持的版本

试点跟随 `main`。安全修复会进入 `main` 并部署到公共中继；目前还没有维护中的发布分支。
