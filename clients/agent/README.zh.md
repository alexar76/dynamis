# DYNAMIS 提供方智能体

[English](README.md) · [Русский](README.ru.md) · [Español](README.es.md) · [Français](README.fr.md) · **简体中文**

智能体把本机的模型引擎（Ollama 或 LM Studio）共享给 DYNAMIS 中继。它是一个只依赖标准库的 Go 程序，为 Windows、macOS 和 Linux 构建。

## 安装

从[提供方指南](https://dynamis.modelmarket.dev/share)使用适合你系统的安装程序。它会找到 GPU，提议安装 Ollama，推荐适合的模型，询问 Base 上的收款地址，设置登录时启动智能体，并提议打开面板。

```mermaid
flowchart LR
    A["找到 GPU<br/>及其显存"] --> B{"模型引擎<br/>在运行？"}
    B -- 否 --> C["提议安装 Ollama<br/>（校验签名）"]
    B -- 是 --> D
    C --> D["推荐<br/>放得下的模型"]
    D --> E["验证智能体<br/>（已签名的 SHA-256 清单）"]
    E --> F["Base 上的收款地址<br/>（可选）"]
    F --> G["登录时启动"]
    G --> H["打开面板"]
```

## 命令

| 命令 | 作用 |
|---|---|
| `dynamis-agent` | 运行：保持到中继的隧道并处理请求。安装程序会在登录时启动它。 |
| `-status` | 显示运行中的智能体：状态、公共链接、GPU、负载、收款地址、模型。 |
| `-pause` / `-resume` | 拒绝买家，或重新提供服务。重启后保持；中继会立即得知。 |
| `-panel` | 打开本地网页面板。没有屏幕时，会打印如何通过 SSH 访问。 |
| `-set -wallet 0x…` | 保存收款地址（Base 上的 USDC）；`-wallet clear` 删除它。只保存地址。 |
| `-id` | 打印本提供方的公共 ID。 |
| `-version` | 打印版本。 |

在没有屏幕的电脑上，从你自己的电脑执行：

```sh
ssh -N -L 7841:127.0.0.1:7841 user@provider-host
# 然后在提供方电脑上运行：dynamis-agent -panel   并打开它打印的链接
```

隔离代理（使用 `--isolated` 或 `-Isolated` 安装）有自己的目录，面板在 127.0.0.1:7842，因此 `-panel` 需要同时设置这两个变量，
SSH 隧道也使用 7842。各系统的具体命令见[隔离提供方指南](../../docs/isolated-provider.zh.md#命令)；安装程序也会打印这些命令。

## 它接受什么

```mermaid
flowchart TB
    In["来自中继的请求"] --> P{"models、chat、<br/>completions 或 embeddings？"}
    P -- 否 --> X1["404"]
    P -- 是 --> G["按允许清单重建请求体"]
    G --> M{"模型类型正确，<br/>且已由所有者加载？"}
    M -- 否 --> X2["503 model_not_loaded"]
    M -- 是 --> S{"有空闲槽位？始终<br/>为轻量请求保留一个"}
    S -- 否 --> X3["429 busy、freeInSec"]
    S -- 是 --> E["引擎在 127.0.0.1"]
```

- 只有文本：图片、语法约束、回答格式和 logit 偏置都会被丢弃。函数定义以其简单形式通过；智能体不执行任何东西，模型请求的任何调用由买家在自己一侧执行。
- 限定大小和数量，强制 `max_tokens`，期限 5 分钟，回答上限 16 MiB。
- 超过约 20 秒的请求最多占用除一个以外的所有槽位。
- 本地面板和 API 只监听 127.0.0.1:7841，需要 Dynamis 目录中的令牌，并拒绝 Host 不是本地的请求。

## 构建与测试

```sh
go vet ./... && GOOS=windows go vet ./... && go test -race ./...
sh build.sh   # 四个平台以及 dist/ 中的 SHA256SUMS 清单
```

以 [Apache License 2.0](../../LICENSE) 授权。
