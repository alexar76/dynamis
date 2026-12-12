# DYNAMIS field test on a Windows RTX 4060

English · [Русский](ru.md) · [Español](es.md) · [Français](fr.md) · [简体中文](zh.md)

On 10 December 2026, Codex, HESTIA, and ARGUS sent real requests through the public DYNAMIS relay to a Windows laptop. The provider catalogue identified the machine as `windows/amd64`, with an NVIDIA GeForce RTX 4060 Laptop GPU, 8 GB of VRAM, and DYNAMIS agent `0.1.2`. Ollama ran `qwen2.5:7b` for chat and `nomic-embed-text:latest` for embeddings.

| Caller and condition | Exact input | Observed reply | Elapsed |
|---|---|---|---|
| Codex, first call with Qwen unloaded | `Reply with exactly this word: CODEX_OK` | `CODEX_OK` | 52 s end to end |
| Codex, repeat with Qwen loaded | `Reply with exactly this word: CODEX_OK` | `CODEX_OK` | 0.771 s end to end |
| HESTIA, first embedding | `Hello from HESTIA on Windows.` | `no answer within the hearth's 5-second fetch limit` | 5 s fetch limit reached |
| HESTIA, chat with Qwen loaded | `Reply with exactly HESTIA_OK` | `HESTIA_OK` in a signed response | 6 s end to end |
| Codex, direct embedding to warm the model | `Hello from HESTIA on Windows.` | Vector with 768 dimensions | 16.345 s end to end |
| HESTIA, embedding after warm-up | `Hello from HESTIA on Windows.` | 768 dimensions in a signed response | 6.743 s end to end |
| ARGUS CLI, first attempt, 32 output tokens allowed | `Reply exactly ARGUS_OK. No tools are needed.` | `empty answer` | 3.136 s for the model call |
| ARGUS CLI, second attempt, 128 output tokens allowed | `What is two plus two? Answer briefly in plain text and include the result as a digit.` | `Two plus two is 4.` | 4 s end to end, 2.558 s for the model call |

Codex sent HTTP requests from its session to DYNAMIS's OpenAI-compatible provider endpoint. HESTIA used the deployed `dynamis.check@v1` agent. Its wall time includes HESTIA processing and two fetches, one for the catalogue and one to call the model. ARGUS used `argus ask` with the DYNAMIS market provider configured for `qwen2.5:7b`. Its attempt log identified the Windows provider and recorded 2,050 input tokens and 8 output tokens for the successful run. Both the prompt and the output limit changed between attempts, so the retry does not establish a cause for the empty response.

The 52 s, 6 s, and 4 s values were measured to whole seconds. The decimal values come from HTTP wall times or the ARGUS attempt log as indicated. These are individual observations on one laptop. They include network and software overhead. The test did not measure GPU-only latency, power draw, tail latency, or concurrent capacity.

## Where the model ran

The Windows agent opened an outbound TLS tunnel to DYNAMIS. The relay sent requests down that tunnel. Ollama ran them on the RTX 4060. The callers used the free pilot without a commercial model API key. The public route still needs a working network, relay, and online provider. The relay and provider can read request content.

## Repeat after the public name rollout

At 21:14 CET on the same day, the catalogue listed `dynamis-df1bb298b59f95d6ab8c` (Windows, agent 0.1.3, Ollama) and `dynamis-63a34763158190ce5311` (Apple M4, agent 0.1.1, LM Studio). Before the first request, the catalogue reported Qwen as loaded on Mac and unloaded on Windows. The same three prompts were sent to each device. The values in the table are end-to-end wall times.

| Caller | Windows RTX 4060 | Mac Apple M4 |
|---|---|---|
| Codex | `CODEX_OK` · 2.501 s | `CODEX_OK` · 1.800 s |
| HESTIA | `HESTIA_OK` · 1.556 s | `HESTIA_OK` · 1.854 s |
| ARGUS | `Two plus two is 4.` · 2.845 s | `4` · 7.054 s |

Codex's response headers identified the intended provider, both HESTIA Ed25519 signatures verified, and the ARGUS attempt logs recorded the intended provider IDs and new names. ARGUS recorded a model call of 1.843 s on Windows and 5.660 s on Mac. The two backends reported 2,050 and 13,590 input tokens respectively. A direct GPU comparison would require the same workload.

## Token counts and a matched workload

ARGUS recorded each engine’s `usage.prompt_tokens`. Capturing the two actual `argus ask` requests confirmed the same user message and nine identical tool definitions. The system prompt differed only on the line naming the model. The JSON without the model field was 49,727 bytes on Mac and 49,718 bytes on Windows. The engines reported 13,590 and 2,050 input tokens respectively.

We inserted the code `ORCHID927` in the middle of synthetic inputs. Both engines preserved it at 1,121 and 3,239 input tokens. With the larger input, LM Studio reported 5,379 tokens and returned the code. Ollama reported 2,050 and failed to return the code. The result is consistent with Ollama’s documented 4k default for this VRAM tier and its described truncation of oversized prompts. The actual Windows runner configuration was outside the remote check. The model’s catalogue context of 32,768 describes its capacity.

We then ran five sequential pairs through the same public relay, alternating which machine went first. Each pair sent identical chat messages and settings except for the model ID, with temperature 0, no tools, and a 40-token output limit. Different filler prefixes reduced cache reuse across repetitions. Both engines returned equal input and output token counts within every pair. A discarded raw-completions pilot produced unequal token counts.

| Trial | Input | Output | Windows RTX 4060 | Mac Apple M4 |
|---|---|---|---|---|
| 7151 | 1041 | 40 | 2.164 s | 10.579 s |
| 7152 | 1037 | 25 | 1.315 s | 9.375 s |
| 7153 | 1036 | 25 | 1.567 s | 9.269 s |
| 7154 | 1032 | 25 | 1.433 s | 9.210 s |
| 7155 | 1036 | 40 | 2.088 s | 10.294 s |

Median end-to-end time was **1.567 s on Windows** and **9.375 s on Mac**, a 5.98× difference in this test. The answer text was identical in 4 of five pairs. For those pairs, the medians were 1.500 s and 9.322 s.

Windows ran Qwen 2.5 7B Q4_K_M in Ollama. Mac ran Qwen 2.5 7B MLX 4-bit in LM Studio. The timings include the installed runtimes and public relay. A GPU-only comparison would require the same runner, weights and quantization.

[Measurement data](matched-load.json) · [Ollama context documentation](https://docs.ollama.com/context-length) · [Ollama maintainer’s explanation of truncation](https://github.com/ollama/ollama/issues/17427)

## Retest after setting Ollama to 16K

The Windows operator set Ollama’s context to 16,384 tokens and restarted it. The direct Windows check inserted `ORCHID927` in the middle of a long input. Ollama reported 13,405 input tokens and returned `ORCHID927` in 19.460 s.

We repeated `argus ask` with the same arithmetic prompt and nine tool definitions. Each platform's JSON request matched the request captured in the previous test on that platform.

| Run | Input tokens | Output tokens | Model HTTP time | ARGUS wall time | Answer |
|---|---|---|---|---|---|
| Windows, previous context | 2,050 | 8 | 2.637 s | — | `Two plus two is 4.` |
| Windows, 16K | 13,391 | 8 | 8.904 s | 10.078 s | `2 + 2 = 4` |
| Mac, existing LM Studio context | 13,590 | 2 | 28.259 s | 29.539 s | `4` |

The 16K run kept the long input that the earlier Windows run truncated. The earlier Windows timing comes from the ARGUS attempt log. The repeat timings cover the HTTP call and the whole CLI run separately. The Windows marker check preceded its ARGUS call, so that call used an already loaded model. The observed times apply to these runs.

[Measurement data](matched-load.json) · [Ollama context settings](https://docs.ollama.com/context-length)

[`DYNAMIS` overview](../../../README.md) · [AIMarket ecosystem diagram](../../../../aimarket-protocol/ecosystem.md)


## Windows retest with a 32K context

On 11 December the operator set Ollama to 32K and resumed Dynamis. Qwen 2.5 7B received 22,416 and 29,126 input tokens in calls that took 17.978 and 23.322 seconds end to end. Both answers contained the markers from the start, middle and end of the prompt.

A separate ARGUS process simulated a Mac outage and used a 32K standby limit. Windows handled both model steps with 19 tool definitions, reporting 13,561 and 13,774 input tokens. ARGUS discovered `weather.witness@v1` through ModelMarket and reported its $0.002 price in 11.524 seconds. It made no purchase.
