# DYNAMIS provider agent

**English** · [Русский](README.ru.md) · [Español](README.es.md) · [Français](README.fr.md) · [简体中文](README.zh.md)

The agent shares a model engine on this computer (Ollama or LM Studio) with the DYNAMIS relay. It is one Go program with no dependencies beyond the standard library, built for Windows, macOS and Linux.

## Install

Use the installer for your system from the [provider guide](https://dynamis.modelmarket.dev/share). It finds the GPU, offers to install Ollama, offers models that fit, asks for a payout address on Base, starts the agent at login and offers to open the panel.

```mermaid
flowchart LR
    A["Find the GPU<br/>and its memory"] --> B{"Model engine<br/>running?"}
    B -- no --> C["Offer Ollama<br/>(signature checked)"]
    B -- yes --> D
    C --> D["Offer models<br/>that fit"]
    D --> E["Verify the agent<br/>(signed SHA-256 manifest)"]
    E --> F["Payout address<br/>on Base (optional)"]
    F --> G["Start at login"]
    G --> H["Open the panel"]
```

## Commands

| Command | What it does |
|---|---|
| `dynamis-agent` | Run: keep the tunnel to the relay and serve requests. The installer starts it at login. |
| `-status` | Show the running agent: status, public link, GPU, load, payout address, models. |
| `-pause` / `-resume` | Turn buyers away, or serve them again. Kept across restarts; the relay learns at once. |
| `-panel` | Open the local web panel. Without a screen it prints how to reach it over SSH. |
| `-set -wallet 0x…` | Save the payout address (USDC on Base); `-wallet clear` removes it. Only the address is stored. |
| `-id` | Print this provider's public ID. |
| `-version` | Print the version. |

On a computer without a screen, from your own computer:

```sh
ssh -N -L 7841:127.0.0.1:7841 user@provider-host
# then, on the provider host: dynamis-agent -panel   and open the link it prints
```

An isolated agent (installed with `--isolated` or `-Isolated`) has its own home and its panel on 127.0.0.1:7842, so
`-panel` needs both set, and the tunnel uses 7842. The exact commands for each system are in the
[isolated provider guide](../../docs/isolated-provider.md#commands-at-a-glance); the installers print them too.

## What it accepts

```mermaid
flowchart TB
    In["Request from the relay"] --> P{"models, chat,<br/>completions or embeddings?"}
    P -- no --> X1["404"]
    P -- yes --> G["Body rebuilt from an allowlist"]
    G --> M{"Model of the right kind,<br/>loaded by the owner?"}
    M -- no --> X2["503 model_not_loaded"]
    M -- yes --> S{"Slot free? One stays<br/>for light requests"}
    S -- no --> X3["429 busy, freeInSec"]
    S -- yes --> E["Engine on 127.0.0.1"]
```

- Text only: images, grammars, response formats and logit biases are dropped. Function definitions pass in their plain shape; the agent runs nothing, and the buyer runs any call the model asks for on their own side.
- Bounded sizes and counts, a forced `max_tokens`, a 5-minute deadline and a 16 MiB answer cap.
- A request heavier than about 20 seconds may hold at most all slots but one.
- The local panel and API listen on 127.0.0.1:7841 only, need the token in the Dynamis directory and refuse requests whose Host is not local.

## Build and test

```sh
go vet ./... && GOOS=windows go vet ./... && go test -race ./...
sh build.sh   # all four platforms and the SHA256SUMS manifest in dist/
```

Licensed under the [Apache License 2.0](../../LICENSE).
