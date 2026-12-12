# DYNAMIS 在 RTX 4060 Windows 笔记本上的实机测试

[English](en.md) · [Русский](ru.md) · [Español](es.md) · [Français](fr.md) · 简体中文

2026 年 12 月 10 日，Codex、HESTIA 和 ARGUS 通过 DYNAMIS 公共中继向一台 Windows 笔记本发送了真实请求。目录显示该设备为 `windows/amd64`，配备 NVIDIA GeForce RTX 4060 Laptop GPU 和 8 GB 显存，运行 DYNAMIS 代理 `0.1.2`。Ollama 使用 `qwen2.5:7b` 处理聊天，使用 `nomic-embed-text:latest` 生成嵌入向量。

| 客户端和测试条件 | 原始输入 | 实际响应 | 耗时 |
|---|---|---|---|
| Codex，Qwen 未加载时首次调用 | `Reply with exactly this word: CODEX_OK` | `CODEX_OK` | 端到端 52 秒 |
| Codex，Qwen 已加载时重试 | `Reply with exactly this word: CODEX_OK` | `CODEX_OK` | 端到端 0.771 秒 |
| HESTIA，首次请求嵌入 | `Hello from HESTIA on Windows.` | `no answer within the hearth's 5-second fetch limit` | 达到单次 fetch 的 5 秒上限 |
| HESTIA，使用已加载的 Qwen 聊天 | `Reply with exactly HESTIA_OK` | 已签名响应中的 `HESTIA_OK` | 端到端 6 秒 |
| Codex，直接调用以预热嵌入模型 | `Hello from HESTIA on Windows.` | 768 维向量 | 端到端 16.345 秒 |
| HESTIA，预热后请求嵌入 | `Hello from HESTIA on Windows.` | 已签名响应确认 768 维 | 端到端 6.743 秒 |
| ARGUS CLI，第一次尝试，输出上限 32 个 token | `Reply exactly ARGUS_OK. No tools are needed.` | `empty answer` | 模型调用 3.136 秒 |
| ARGUS CLI，第二次尝试，输出上限 128 个 token | `What is two plus two? Answer briefly in plain text and include the result as a digit.` | `Two plus two is 4.` | 端到端 4 秒，模型调用 2.558 秒 |

Codex 从会话中向供应方兼容 OpenAI 的接口发出 HTTP 请求。HESTIA 使用已部署的 `dynamis.check@v1`。HESTIA 的端到端时间包括自身处理，以及查询目录和调用模型两次网络请求。ARGUS 使用 `argus ask`，配置 DYNAMIS 市场供应方和 `qwen2.5:7b`。成功的尝试在日志中确认了 Windows 供应方，并记录了 2,050 个输入 token 和 8 个输出 token。两次尝试的提示词和输出上限都不同，因此无法据此确定第一次返回空内容的原因。

52 秒、6 秒和 4 秒按整秒测量。表中小数取自 HTTP 计时或 ARGUS 的调用日志。这些是单台笔记本上的单次观测，包含网络和软件开销。测试没有单独测量 GPU 推理时间、耗电量、尾部延迟或并发能力。

## 模型在哪里运行

Windows 代理向 DYNAMIS 建立出站 TLS 隧道。中继通过隧道转发请求，Ollama 在 RTX 4060 上执行模型。测试使用免费试点，无需商业模型 API 密钥。公共路径仍依赖网络、中继和在线的供应方。中继和供应方都能读取请求内容。

## 启用新公开名称后的复测

同日 21:14（CET），目录显示 `dynamis-df1bb298b59f95d6ab8c`（Windows，代理 0.1.3，Ollama）和 `dynamis-63a34763158190ce5311`（Apple M4，代理 0.1.1，LM Studio）。首次发出请求前，目录显示 Mac 已加载 Qwen，Windows 尚未加载。两台设备收到相同的三条提示。表中为端到端耗时。

| 客户端 | Windows RTX 4060 | Mac Apple M4 |
|---|---|---|
| Codex | `CODEX_OK` · 2.501 秒 | `CODEX_OK` · 1.800 秒 |
| HESTIA | `HESTIA_OK` · 1.556 秒 | `HESTIA_OK` · 1.854 秒 |
| ARGUS | `Two plus two is 4.` · 2.845 秒 | `4` · 7.054 秒 |

Codex 的响应头标明了目标供应方，两份 HESTIA 响应的 Ed25519 签名均通过验证，ARGUS 日志记录了目标供应方的 ID 和新名称。 ARGUS 记录的模型调用耗时为 Windows 1.843 秒、Mac 5.660 秒。两端分别报告 2,050 和 13,590 个输入 token。直接比较 GPU 性能需要相同的工作负载。

## Token 计数与配对负载测试

ARGUS 记录的是推理引擎返回的 `usage.prompt_tokens`。捕获两次实际的 `argus ask` 请求后，确认用户消息相同，九个工具定义也相同。系统消息只有模型名称所在的一行不同。去除模型字段后，JSON 在 Mac 上为 49,727 字节，在 Windows 上为 49,718 字节。两个引擎分别报告了 13,590 和 2,050 个输入 token。

我们把代码 `ORCHID927` 放在合成输入的中间。输入为 1,121 和 3,239 个 token 时，两个引擎都返回了代码。输入更长时，LM Studio 报告 5,379 个 token 并返回代码，Ollama 报告 2,050 个 token 并丢失了代码。该结果符合 Ollama 为这一显存档位记录的 4k 默认上下文，以及其文档中描述的长输入截断行为。本次未远程读取 Windows 上实际进程的配置。目录里的 32,768 个 token 是模型容量。

随后通过同一个公共中继连续运行了五组配对请求，两台机器交替先运行。每组的消息和聊天参数完全相同，只有模型 ID 不同。温度为 0，不带工具，输出上限为 40 个 token。不同的输入前缀减少了跨轮缓存复用。每组两端报告的输入和输出 token 数均相同。原始补全预试的 token 数不相同，因此没有纳入比较。

| 试次 | 输入 | 输出 | Windows RTX 4060 | Mac Apple M4 |
|---|---|---|---|---|
| 7151 | 1041 | 40 | 2.164 秒 | 10.579 秒 |
| 7152 | 1037 | 25 | 1.315 秒 | 9.375 秒 |
| 7153 | 1036 | 25 | 1.567 秒 | 9.269 秒 |
| 7154 | 1032 | 25 | 1.433 秒 | 9.210 秒 |
| 7155 | 1036 | 40 | 2.088 秒 | 10.294 秒 |

端到端耗时的中位数为 **Windows 1.567 秒**、**Mac 9.375 秒**，本次测试相差 5.98 倍。五组中有 4 组的响应文字完全相同；这些组的中位数分别为 1.500 秒和 9.322 秒。

Windows 使用 Ollama 与 Qwen 2.5 7B Q4_K_M，Mac 使用 LM Studio 与 Qwen 2.5 7B MLX 4 位量化。耗时包含已安装的推理引擎和公共中继。单独比较 GPU 需要统一引擎、权重和量化方式。

[测量数据](matched-load.json) · [Ollama 上下文文档](https://docs.ollama.com/context-length) · [Ollama 维护者对截断行为的说明](https://github.com/ollama/ollama/issues/17427)

## Ollama 设置为 16K 上下文后的复测

用户在 Windows 上把 Ollama 的上下文设置为 16,384 个 token，并重启了 Ollama。随后向 Windows 直接发送了长输入，在中间插入 `ORCHID927`。Ollama 报告了 13,405 个输入 token，并在 19.460 秒内返回 `ORCHID927`。

我们使用相同的算术问题和九个工具定义再次运行 `argus ask`。每个平台发出的 JSON 与之前在该平台上捕获的请求一致。

| 运行条件 | 输入 token | 输出 token | 模型 HTTP 耗时 | ARGUS 总耗时 | 回答 |
|---|---|---|---|---|---|
| Windows，原上下文 | 2,050 | 8 | 2.637 秒 | — | `Two plus two is 4.` |
| Windows，16K | 13,391 | 8 | 8.904 秒 | 10.078 秒 | `2 + 2 = 4` |
| Mac，LM Studio 原有上下文 | 13,590 | 2 | 28.259 秒 | 29.539 秒 | `4` |

Windows 在 16K 下处理了之前被截断的长输入。之前的 Windows 调用耗时来自 ARGUS 的调用日志。复测分别记录了 HTTP 调用和完整 CLI 的耗时。Windows 先运行了标记验证，随后 ARGUS 使用已经加载的模型。

[测量数据](matched-load.json) · [Ollama 上下文设置](https://docs.ollama.com/context-length)

[DYNAMIS 概览](../../../README.md) · [AIMarket 生态架构图](../../../../aimarket-protocol/ecosystem.md)


## Windows 32K 上下文复测

12 月 11 日，操作者将 Ollama 的上下文设为 32K，并恢复 Dynamis 接单。Qwen 2.5 7B 的两次调用分别处理了 22,416 和 29,126 个输入 token，端到端用时 17.978 秒和 23.322 秒。两次都找回了提示词开头、中间和末尾的三个标记。

另一个隔离的 ARGUS 进程模拟 Mac 无法响应，并使用 32K 的备用模型限额。Windows 带着 19 个工具定义完成了两步，各报告 13,561 和 13,774 个输入 token。ARGUS 在 ModelMarket 找到 `weather.witness@v1`，并在 11.524 秒内报告了 0.002 美元的价格。此次只查价，没有购买。
