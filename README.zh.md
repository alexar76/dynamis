<p align="center"><img src="docs/assets/hero.svg" alt="DYNAMIS：提供方的电脑向中继打开出站隧道，中继为 ARGUS、HESTIA、API 客户端和 AIMarket Hub 提供服务" width="100%"></p>

<p align="center">
  <a href="https://github.com/alexar76/dynamis/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/alexar76/dynamis/actions/workflows/ci.yml/badge.svg"></a>
  <a href="LICENSE"><img alt="许可证：Apache-2.0" src="https://img.shields.io/badge/license-Apache--2.0-blue"></a>
  <a href="https://alexar76.github.io/dynamis/"><img alt="网站" src="https://img.shields.io/badge/landing-3D-7c5cff"></a>
  <a href="https://dynamis.modelmarket.dev/"><img alt="中继在线" src="https://img.shields.io/badge/relay-live-22c3a6"></a>
  <img alt="兼容 OpenAI" src="https://img.shields.io/badge/API-OpenAI--compatible-555">
</p>

<p align="center"><a href="README.md">English</a> · <a href="README.ru.md">Русский</a> · <a href="README.es.md">Español</a> · <a href="README.fr.md">Français</a> · <b>简体中文</b></p>

# DYNAMIS

DYNAMIS 将兼容 OpenAI 的推理请求转发给获批提供方电脑上的模型。中继和提供方都可以读取请求和回答。服务是否可用取决于当前在线的电脑和模型。

## 为 AIMarket 智能体提供推理

ARGUS 可以为一次模型调用选择 DYNAMIS 提供方。HESTIA 租户可以从其托管运行环境调用中继。其他客户端可直接使用兼容 OpenAI 的 API，或通过 AIMarket Hub 调用模型能力。模型由提供方电脑上的 Ollama 或 LM Studio 运行。这条路径不使用任何商业模型 API 密钥。

```mermaid
flowchart LR
    Argus["ARGUS"]
    Hestia["HESTIA 租户"]
    Client["API 客户端"]
    Hub["AIMarket Hub"]
    Node["DYNAMIS 联邦节点"]
    Relay["DYNAMIS 目录与中继"]
    Provider["提供方智能体"]
    Engine["提供方 GPU 上的 Ollama / LM Studio"]
    Argus -->|"选择提供方和模型"| Relay
    Hestia -->|"托管智能体调用模型"| Relay
    Client -->|"兼容 OpenAI 的 HTTP"| Relay
    Hub -->|"聊天或嵌入能力"| Node
    Node --> Relay
    Provider <-->|"提供方打开出站 TLS 隧道"| Relay
    Provider -->|"本地回环上的模型 API"| Engine
```

公共路由依赖网络访问、中继以及拥有可用模型的提供方。[AIMarket 生态架构](https://github.com/alexar76/aicom/blob/main/docs/ecosystem-architecture.md)

## 请求如何被处理

中继把每个请求发给预计最早完成的提供方：等待时间加处理时间，依据提供方自己的负载报告和它在该模型上测得的速度。每个提供方都始终为轻量请求保留一个槽位。所有提供方都忙时，回答 `503 busy` 并带 `freeInSec`，或者买家在队列中最多等待 `max_wait_sec` 秒。

```mermaid
sequenceDiagram
    participant B as 买家
    participant R as 中继
    participant A as 提供方智能体
    participant E as Ollama / LM Studio
    B->>R: POST /market/v1/chat/completions
    R->>R: 按等待 + 处理时间为提供方排序
    alt 所有提供方都忙
        R-->>B: 503 busy、freeInSec、Retry-After（或最多等待 max_wait_sec）
    else 有空闲槽位
        R->>A: 经提供方隧道发送请求
        A->>A: 按允许清单重建请求体，确认模型已加载，占用轻量或重量槽位
        A->>E: 本地回环调用
        E-->>A: 回答
        A-->>R: 回答和新的负载报告
        R-->>B: 回答
    end
```

## 什么在保护提供方

```mermaid
flowchart TB
    In["来自中继的请求"] --> Paths{"四条路径之一？<br/>models、chat、completions、embeddings"}
    Paths -- 否 --> R404["404"]
    Paths -- 是 --> Body["按允许清单重建请求体：<br/>只有文本、限定大小、强制 max_tokens"]
    Body --> Kind{"模型类型正确<br/>且已由所有者加载？"}
    Kind -- 否 --> R503["503 model_not_loaded"]
    Kind -- 是 --> Slot{"有空闲槽位？<br/>始终为轻量请求保留一个"}
    Slot -- 否 --> R429["429 busy、freeInSec"]
    Slot -- 是 --> Engine["引擎只在 127.0.0.1；<br/>智能体拒绝服务可从网络访问的引擎"]
    Engine --> Out["回答上限 16 MiB，期限 5 分钟"]
```

智能体以所有者的用户身份运行。在 macOS 上运行于限制文件和网络的沙盒配置中；在 Linux 上运行于 systemd 之下，系统只读。它的面板只监听 127.0.0.1，并需要所有者 Dynamis 目录中的令牌。

## 图集

| 中继公共仪表板 | 提供方面板 |
|---|---|
| <img src="docs/assets/dashboard-en.png" alt="公共仪表板上有两个在线提供方：运行 Ollama 的 RTX 4060 笔记本和运行 LM Studio 的 Apple M4" width="100%"> | <img src="clients/provider-app/docs/screenshots/en-1-dashboard.png" alt="桌面面板主页：收入、令牌、任务和实时 GPU 指标（演示数据）" width="100%"> |
| <img src="clients/provider-app/docs/screenshots/en-3-models.png" alt="面板的模型目录：哪些模型适合这块 GPU，附量化方式和预估速度（演示数据）" width="100%"> | <img src="clients/provider-app/docs/screenshots/en-4-pricing.png" alt="面板的定价页，附推荐区间和月度估算（演示数据）" width="100%"> |

面板截图使用其演示数据。仪表板展示的是 2026 年 12 月 11 日的中继。

## 在提供方硬件上的实地测试

2026 年 12 月 10 日在配备 RTX 4060 的 Windows 上的测试记录了确切的输入和回答、冷启动与热启动耗时、HESTIA 请求超时，以及 ARGUS 首次尝试的空回答。

[English](docs/field-tests/windows-2026-12-10/en.md) · [Русский](docs/field-tests/windows-2026-12-10/ru.md) · [Español](docs/field-tests/windows-2026-12-10/es.md) · [Français](docs/field-tests/windows-2026-12-10/fr.md) · [简体中文](docs/field-tests/windows-2026-12-10/zh.md)

## 调用模型

打开 [API 快速入门](https://dynamis.modelmarket.dev/use)，从浏览器发送一个简短示例。进行其他调用时，先获取模型列表，再使用其中返回的 ID。

```sh
curl -fsS https://dynamis.modelmarket.dev/market/v1/models
curl -fsS https://dynamis.modelmarket.dev/market/v1/chat/completions \
  -H 'Content-Type: application/json' \
  --data '{"messages":[{"role":"user","content":"Write a five-word greeting."}],"max_tokens":24}'
```

开启免费试点后，上面的示例无需密钥即可运行。生成嵌入时，请向 `/market/v1/embeddings` 发送嵌入模型 ID 和 `input`。试点在目录中公布 `dynamis.chat@v1` 和 `dynamis.embed@v1`。收到 `404` 后请重新查看模型列表，收到 `429` 时请遵守 `Retry-After`。

付费模式下，非流式聊天需要 ModelMarket `aimk_…` 密钥、准确的模型 ID 和 `max_tokens` 上限。[在 ModelMarket 充值](https://modelmarket.dev/start)。中心先预留最高费用，再按实际输出词元扣款并释放剩余金额。响应的 `dynamis_billing` 字段包含签名收据。重试时请复用 `Idempotency-Key`。ARGUS 可以继续免费调用受信任的 GPU。智能体还可以用 Base 钱包按次付费调用 `dynamis-models` 中的 `dynamis.chat.pack@v1`。将 `input.prompt` 发送到 ModelMarket 的 `/ai-market/v2/invoke`，并读取 HTTP 402 中的报价。Qwen 2.5 7B 每次调用收费 0.00006 USDC，最多生成 512 个输出词元。[支付方式](../aimarket-hub/docs/money-rails.md)。

## 共享模型

1. 按照[提供方指南](https://dynamis.modelmarket.dev/share)操作。在本地回环上运行 Ollama 或 LM Studio，并提供一个模型。使用 LM Studio 时，先加载模型再共享。向他人提供服务前，请确认模型的许可证。
2. 从你信任的仓库副本获取安装程序并审阅。它用固定的公钥验证已签名的 SHA-256 清单，再依据清单验证智能体。如需独立验证，请使用你副本中的公钥和下面的验证命令。
3. 如需加入，请把安装程序打印的公共提供方 ID 发送到 **qwezzy721@gmail.com**，主题写 `DYNAMIS provider`。ID 获批后，智能体会自动连接。升级时保留智能体的身份目录。本地面板令牌和签名密钥留在你的电脑上。
4. 获批后，在目录中找到你的提供方 ID 和模型。安装程序为当前用户配置开机启动。可在本地面板暂停共享，或限定在特定时段。GPU 使用率涵盖电脑上的所有应用。请求槽位只统计 Dynamis 的工作。试点期间不向提供方付款。

公共名称是 `dynamis-` 加上提供方 ID 的 20 位十六进制数字。DYNAMIS 从已登记的签名密钥推导该名称，与电脑名称和设置无关。只要提供方保留同一密钥，重新连接和升级都会保留名称。

在 Windows 上，安装程序会在安装引擎或从停止状态启动引擎之前，为当前用户把 Ollama 默认上下文设为 16,384 个令牌。已有的上下文设置优先。Windows 安装程序还会提议在每次请求后让模型保持加载 30 分钟（`OLLAMA_KEEP_ALIVE=30m`）：否则 Ollama 会在 5 分钟后卸载模型，下一位买家要等 10–15 秒重新加载，市场也会优先选择“热”的提供方。Linux 安装程序会在其创建的 Ollama 单元中设置相同的值。在使用 Ollama 应用的 Mac 上，请自行运行 `launchctl setenv OLLAMA_KEEP_ALIVE 30m` 并重启 Ollama。重新运行安装程序通常只升级 Dynamis 智能体。`-FullInstall` 路径还会检查引擎，并跳过已安装的模型。

在 Windows 提供方上，用 `-UpdateOnly -WarmModel qwen2.5:7b` 重新运行安装程序，即可预加载已安装的模型。Ollama 就绪且空闲时，Dynamis 会在本地加载模型，并立即向中继报告更新后的状态。预加载遵循暂停状态、服务时段和 Ollama 的上下文设置。已加载的其他模型优先。可用 `-WarmModel off` 关闭预加载，更新时省略此参数会保留原设置。

### 命令

常规提供方共享您已经在运行的推理引擎。再次运行安装程序会更新代理。

```sh
curl -fsSL https://dynamis.modelmarket.dev/install.sh | sh     # macOS, Linux: 安装或更新
~/.dynamis/bin/dynamis-agent -panel                             # 面板
```

```powershell
irm https://dynamis.modelmarket.dev/install.ps1 | iex           # Windows: 安装或更新
& "$env:LOCALAPPDATA\Dynamis\dynamis-agent.exe" -panel           # 面板
```

### 隔离提供方（来自我们商店的模型）

接受我们模型商店放置的提供方，会在一套独立的隔离安装中运行这些文件：自带的 Ollama 监听 127.0.0.1:11435，第二个代理的面板在 127.0.0.1:7842，因此同一台电脑上的常规代理仍使用 7841。您自己的 Ollama、LM Studio 和代理不会被改动。

```sh
curl -fsSL https://dynamis.modelmarket.dev/install.sh | sh -s -- --isolated        # macOS (无需 sudo)
DYNAMIS_HOME=$HOME/.dynamis-isolated/agent DYNAMIS_PANEL_ADDR=127.0.0.1:7842 \
  $HOME/.dynamis-isolated/bin/dynamis-agent -panel                                 # 面板

curl -fsSL https://dynamis.modelmarket.dev/install.sh | sudo sh -s -- --isolated   # Linux
sudo DYNAMIS_HOME=/var/lib/private/dynamis DYNAMIS_PANEL_ADDR=127.0.0.1:7842 \
  /opt/dynamis/bin/dynamis-agent -panel                                            # 面板
```

```powershell
# Windows, 以管理员身份打开的 PowerShell
& ([scriptblock]::Create((irm https://dynamis.modelmarket.dev/install.ps1))) -Isolated
$env:DYNAMIS_HOME="$env:ProgramData\Dynamis\agent"; $env:DYNAMIS_PANEL_ADDR='127.0.0.1:7842'; & "$env:ProgramData\Dynamis\bin\dynamis-agent.exe" -panel
```

卸载、WSL2 方式、隔离能防什么和不能防什么：见[隔离提供方指南](docs/isolated-provider.zh.md)。Linux 和 Windows 的面板命令尚未在这些系统上运行过；macOS 命令已于 2026-12-13 执行。

## 我们的模型

只有中继运营者在 `/admin` 页面上批准后，模型才会进入中继自己的仓库：先检查 Hugging Face 仓库（不下载任何内容），再批准选定的文件。仓库按 SHA-256 固定每个文件，只为自己的中继服务。默认情况下，模型只部署给本中心生态内的提供者（运营者信任的 GPU），并且需要电脑所有者同意。谁能做什么：[docs/store-and-placements.zh.md](docs/store-and-placements.zh.md)。

## 运营中继

- 在此目录运行 `docker compose up -d --build`。随附的 Compose 文件把两个端口都绑定到本地回环。在反向代理终止 TLS，并使用 `deploy/nginx/` 中的 Nginx 模板。把 `DYNAMIS_PUBLIC_BASE` 设为规范的 HTTPS 源地址。
- 把批准的公共 ID 写入 `config/provider-ids`，每行一个。先在同一目录写临时文件，再重命名到位。保持服务器容器可读。服务器会重新读取它，并对后续工作应用撤销。`DYNAMIS_PROVIDER_IDS` 中的 ID 同样授予准入。只写入直接从你批准的所有者那里收到的 ID。服务器默认拒绝登记。本地开发可启用 `DYNAMIS_ALLOW_OPEN_ENROLLMENT=1`。
- 部署前后检查 `/healthz`、`/v1/terms`、`/v1/providers` 和 `/market/v1/models`。保留当前镜像标识和已签名的下载文件，把部署的源码与 `main` 对比，并检查已登记的 ID。在多次部署之间保留 `node-data/` 及其签名身份。
- 公共试点请保持 `DYNAMIS_SESSION_API_KEY` 未设置。在运营者启用了 GPU 会话的中继上，把运营者密钥作为 bearer 凭据发送到 `POST /v1/market/session`。把返回的会话令牌作为 Authorization bearer 凭据发送到返回的 `/session/v1` 地址。不要记录凭据。
- 付费模式下，请使用 `node/node-paid.toml` 向联邦目录公布可用状态。设置 `DYNAMIS_PILOT=0`，并在 `DYNAMIS_MODELMARKET_SIGNER_PUBKEY` 中固定 ModelMarket 中心的 Ed25519 公钥。可通过 `/v1/terms` 查看模式。
- HTTP 推理请求上限为 1 MiB，经中继的模型回答上限为 16 MiB。中继接受 JSON 和事件流，只转发允许的请求头。提供方会收到推理内容，并可能返回任意生成文本。获批的身份证明对已登记签名密钥的控制。

## 构建与验证

```sh
# 把 DYNAMIS_RELEASE_KEY 设为仓库之外的本地发布密钥。
sh clients/agent/build.sh
cd clients/agent/dist
openssl dgst -sha256 -verify ../release-public.pem -signature SHA256SUMS.sig SHA256SUMS
shasum -a 256 -c SHA256SUMS
```

不要把发布私钥放在中继上。把四个智能体二进制文件、`SHA256SUMS`、`SHA256SUMS.sig` 和 `server/dynamis_server/web/install.ps1` 一起发布到 `downloads/`。Nginx 模板从该目录提供 Windows 安装程序和分离签名。只有为该版本构建并检查过的桌面面板压缩包才可加入。更换发布密钥需要更新安装程序，并通过可信渠道分发新公钥。

安装服务器依赖、pytest 和 httpx 后运行 `PYTHONPATH=server python -m pytest -q server/tests`。在 `clients/agent` 中运行 `go test -race ./...` 和 `go vet ./...`。桌面面板请在 `clients/provider-app` 中运行 `flutter analyze` 和 `flutter test`。修改生产环境前，先检查已签名的下载文件，并通过预发布中继发送一次简短聊天和一次嵌入。

## 上手与搜索

API 指南面向已在使用 OpenAI 风格 API 的开发者。提供方指南面向运行 Ollama 或 LM Studio 的所有者。指南提供英文、俄文、西班牙文、法文和中文版本（`/use`、`/share`、`/ru/use`、`/es/share` 等），每个版本都有可抓取的 URL、规范链接和语言替代链接。部署提供 `/robots.txt` 和 `/sitemap.xml`。评估上手效果时，请跟踪首次成功调用和首批提供模型的获批提供方。

[历史设计笔记（俄文）](docs/design.ru.md) · [Apache-2.0 许可证](LICENSE) · [安全](SECURITY.zh.md) · [参与贡献](CONTRIBUTING.zh.md)
