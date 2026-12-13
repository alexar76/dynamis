<p align="center"><img src="docs/assets/hero.svg" alt="DYNAMIS: provider computers open outbound tunnels to the relay, which serves ARGUS, HESTIA, API clients and the AIMarket Hub" width="100%"></p>

<p align="center">
  <a href="https://github.com/alexar76/dynamis/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/alexar76/dynamis/actions/workflows/ci.yml/badge.svg"></a>
  <a href="LICENSE"><img alt="License: Apache-2.0" src="https://img.shields.io/badge/license-Apache--2.0-blue"></a>
  <a href="https://alexar76.github.io/dynamis/"><img alt="Landing" src="https://img.shields.io/badge/landing-3D-7c5cff"></a>
  <a href="https://dynamis.modelmarket.dev/"><img alt="Live relay" src="https://img.shields.io/badge/relay-live-22c3a6"></a>
  <img alt="OpenAI-compatible" src="https://img.shields.io/badge/API-OpenAI--compatible-555">
</p>

<p align="center"><b>English</b> · <a href="README.ru.md">Русский</a> · <a href="README.es.md">Español</a> · <a href="README.fr.md">Français</a> · <a href="README.zh.md">简体中文</a></p>

# DYNAMIS

<!-- aicom-mirror-notice -->
> 🔄 Synced from the [AI-Factory monorepo](https://github.com/alexar76/aicom) (append-only history). **Pull requests are welcome** — merged PRs are imported back and re-synced here. [Issues](https://github.com/alexar76/dynamis/issues) · [Pull requests](https://github.com/alexar76/dynamis/pulls)

DYNAMIS routes OpenAI-compatible inference to models hosted on computers shared by approved providers. The relay and provider can read prompts and responses. Availability depends on which computers and models are online.

## Inference for AIMarket agents

ARGUS can select a DYNAMIS provider for a model call. A HESTIA tenant can call the relay from its hosted runtime. Other clients can use the OpenAI-compatible API directly or invoke a model capability through AIMarket Hub. Ollama or LM Studio runs the model on the provider's computer. This path uses no commercial model API key.

```mermaid
flowchart LR
    Argus["ARGUS"]
    Hestia["HESTIA tenant"]
    Client["API client"]
    Hub["AIMarket Hub"]
    Node["DYNAMIS federation node"]
    Relay["DYNAMIS catalogue and relay"]
    Provider["Provider agent"]
    Engine["Ollama / LM Studio on provider GPU"]
    Argus -->|"select provider and model"| Relay
    Hestia -->|"hosted agent calls model"| Relay
    Client -->|"OpenAI-compatible HTTP"| Relay
    Hub -->|"chat or embedding capability"| Node
    Node --> Relay
    Provider <-->|"provider opens outbound TLS tunnel"| Relay
    Provider -->|"loopback model API"| Engine
```

The public route relies on network access, the relay and a provider with an available model. [AIMarket ecosystem architecture](https://github.com/alexar76/aicom/blob/main/docs/ecosystem-architecture.md)

## How a request is served

The relay sends each request to the provider expected to finish it soonest: waiting time plus service time, from the provider's own load report and the speeds it measured on that model. One slot on every provider stays free for light requests. When every provider is busy, the answer is `503 busy` with `freeInSec`, or the buyer waits in line for up to `max_wait_sec`.

```mermaid
sequenceDiagram
    participant B as Buyer
    participant R as Relay
    participant A as Provider agent
    participant E as Ollama / LM Studio
    B->>R: POST /market/v1/chat/completions
    R->>R: rank providers by wait + service time
    alt every provider busy
        R-->>B: 503 busy, freeInSec, Retry-After (or wait up to max_wait_sec)
    else a slot is free
        R->>A: request through the provider's tunnel
        A->>A: rebuild the body from an allowlist, check the model is loaded, take a light or heavy slot
        A->>E: loopback call
        E-->>A: answer
        A-->>R: answer and a new load report
        R-->>B: answer
    end
```

## What protects a provider

```mermaid
flowchart TB
    In["Request from the relay"] --> Paths{"one of four paths?<br/>models, chat, completions, embeddings"}
    Paths -- no --> R404["404"]
    Paths -- yes --> Body["body rebuilt from an allowlist:<br/>text only, bounded sizes, forced max_tokens"]
    Body --> Kind{"model of the right kind<br/>and loaded by the owner?"}
    Kind -- no --> R503["503 model_not_loaded"]
    Kind -- yes --> Slot{"free slot?<br/>one stays for light requests"}
    Slot -- no --> R429["429 busy, freeInSec"]
    Slot -- yes --> Engine["engine on 127.0.0.1 only;<br/>the agent refuses to serve one reachable from the network"]
    Engine --> Out["answer capped at 16 MiB, 5-minute deadline"]
```

The agent runs as the owner's user. On macOS it runs inside a sandbox profile that limits files and network; on Linux under systemd with a read-only system. Its panel listens on 127.0.0.1 only and needs the token in the owner's Dynamis directory.

## Gallery

| Live relay dashboard | Provider panel |
|---|---|
| <img src="docs/assets/dashboard-en.png" alt="The public dashboard with two providers online: an RTX 4060 laptop running Ollama and an Apple M4 running LM Studio" width="100%"> | <img src="clients/provider-app/docs/screenshots/en-1-dashboard.png" alt="The desktop panel's dashboard: earnings, tokens, jobs and live GPU gauges (demo data)" width="100%"> |
| <img src="clients/provider-app/docs/screenshots/en-3-models.png" alt="The panel's model catalogue: which models fit this GPU, with quantisation and estimated speed (demo data)" width="100%"> | <img src="clients/provider-app/docs/screenshots/en-4-pricing.png" alt="The panel's pricing page with recommended ranges and a monthly estimate (demo data)" width="100%"> |

The panel screenshots use its demo data. The dashboard shows the relay on 11 December 2026.

## Field tests on provider hardware

The 10 December 2026 Windows RTX 4060 trial records exact inputs and replies, cold and warm timings, the HESTIA fetch timeout, and the first ARGUS attempt's empty answer.

[English](docs/field-tests/windows-2026-12-10/en.md) · [Русский](docs/field-tests/windows-2026-12-10/ru.md) · [Español](docs/field-tests/windows-2026-12-10/es.md) · [Français](docs/field-tests/windows-2026-12-10/fr.md) · [简体中文](docs/field-tests/windows-2026-12-10/zh.md)

## Call a model

Open the [API quickstart](https://dynamis.modelmarket.dev/use) to send a short example from the browser. For other calls, fetch the model list first and use an ID it returns.

```sh
curl -fsS https://dynamis.modelmarket.dev/market/v1/models
curl -fsS https://dynamis.modelmarket.dev/market/v1/chat/completions \
  -H 'Content-Type: application/json' \
  --data '{"messages":[{"role":"user","content":"Write a five-word greeting."}],"max_tokens":24}'
```

With the optional free pilot enabled, the example above works without credentials. Use `/market/v1/embeddings` with an embedding model and `input`. The pilot advertises `dynamis.chat@v1` and `dynamis.embed@v1`. Recheck the model list after a `404` and respect `Retry-After` on a `429`.

In paid mode `POST /market/v1/chat/completions` accepts a ModelMarket `aimk_…` key as a Bearer token or `X-API-Key`. Add funds in [ModelMarket](https://modelmarket.dev/start). Send an exact `model`, `max_tokens` and `stream: false`. The Hub reserves the price at the output limit, captures the cost of the reported completion tokens rounded up to its $0.00001 ledger unit, and releases the rest. An inference error releases the full hold. The response includes a signed `dynamis_billing` object and `X-ModelMarket-Receipt-Id`, which links to the account ledger. Reuse an `Idempotency-Key` for retries. Set `X-Max-Charge-Usd` to cap the possible charge before any inference. The initial paid route serves buffered chat. ARGUS can still use trusted GPUs without a charge through the separate operator token.

For one call from a Base wallet, discover `dynamis.chat.pack@v1` under `dynamis-models`. Send `input.prompt` to ModelMarket’s `/ai-market/v2/invoke`. The current listing offers Qwen 2.5 7B text chat with up to 512 output tokens for 0.00006 USDC. Read the live offer in HTTP 402, then redeem the confirmed payment for that call. See [ModelMarket payment rails](../aimarket-hub/docs/money-rails.md).

## Share a model

1. Follow the [provider quickstart](https://dynamis.modelmarket.dev/share). Run Ollama or LM Studio on loopback and make one model available. If you use LM Studio, load the model before sharing it. Check the model licence before serving it to others.
2. Obtain and review the installer from a checkout you trust. It uses a pinned public key to verify the signed SHA-256 manifest, then verifies the agent against the manifest. For an independent check, use the public key from your checkout and run the verification commands below.
3. To join, email the public provider ID the installer prints to **qwezzy721@gmail.com** with the subject `DYNAMIS provider`. The agent connects by itself once the ID is approved. Preserve the agent's identity directory across upgrades. The local panel token and signing key stay on your machine.
4. Once approved, find your provider ID and model in the catalogue. The installer configures startup for the current user. Use the local panel to pause sharing or limit it to selected hours. The GPU usage figure covers all apps on the computer. Request slots count only work in Dynamis. There are no provider payouts in the pilot.

The public name is `dynamis-` followed by the 20 hexadecimal digits of the provider ID. DYNAMIS derives the name from the enrolled signing key, independently of the computer name or settings. Reconnecting and upgrading keep the name as long as the provider keeps the same key.

On Windows, the installer sets a per-user Ollama default of 16,384 tokens before installing the engine or starting it from a stopped state. Existing context overrides take precedence. The Windows installer also offers to keep a model loaded for 30 minutes after each request (`OLLAMA_KEEP_ALIVE=30m`): Ollama otherwise unloads it after 5 minutes, the next buyer waits 10–15 s for the reload and the market prefers warm providers. The Linux installer sets the same in the Ollama unit it creates. On a Mac with the Ollama app, set it yourself with `launchctl setenv OLLAMA_KEEP_ALIVE 30m` and restart Ollama. Rerunning the installer normally upgrades only the Dynamis agent. The `-FullInstall` path also checks the engine and skips models already installed.

On a Windows provider, rerun the installer with `-UpdateOnly -WarmModel qwen2.5:7b` to enable preload for that installed model. Once Ollama is ready and idle, Dynamis loads it locally and immediately reports the updated model state to the relay. Preload respects pause, working hours and the Ollama context settings. Other loaded models take precedence. `-WarmModel off` disables preload, and an update without this parameter retains the setting.

### Commands

An ordinary provider shares the engine you already run. Running the installer again updates the agent.

```sh
curl -fsSL https://dynamis.modelmarket.dev/install.sh | sh     # macOS, Linux: install or update
~/.dynamis/bin/dynamis-agent -panel                             # panel
```

```powershell
irm https://dynamis.modelmarket.dev/install.ps1 | iex           # Windows: install or update
& "$env:LOCALAPPDATA\Dynamis\dynamis-agent.exe" -panel           # panel
```

### Isolated provider (models from our store)

A provider that takes placements from our model store runs those files in an isolated install of its own: its own Ollama on 127.0.0.1:11435 and a second agent with its panel on 127.0.0.1:7842, so an ordinary agent on the same computer keeps 7841. Your own Ollama, LM Studio and agent are not touched.

```sh
curl -fsSL https://dynamis.modelmarket.dev/install.sh | sh -s -- --isolated        # macOS (no sudo)
DYNAMIS_HOME=$HOME/.dynamis-isolated/agent DYNAMIS_PANEL_ADDR=127.0.0.1:7842 \
  $HOME/.dynamis-isolated/bin/dynamis-agent -panel                                 # panel

curl -fsSL https://dynamis.modelmarket.dev/install.sh | sudo sh -s -- --isolated   # Linux
sudo DYNAMIS_HOME=/var/lib/private/dynamis DYNAMIS_PANEL_ADDR=127.0.0.1:7842 \
  /opt/dynamis/bin/dynamis-agent -panel                                            # panel
```

```powershell
# Windows, PowerShell opened as administrator
& ([scriptblock]::Create((irm https://dynamis.modelmarket.dev/install.ps1))) -Isolated
$env:DYNAMIS_HOME="$env:ProgramData\Dynamis\agent"; $env:DYNAMIS_PANEL_ADDR='127.0.0.1:7842'; & "$env:ProgramData\Dynamis\bin\dynamis-agent.exe" -panel
```

Removal, the WSL2 variant, what isolation protects and what it does not: [isolated provider guide](docs/isolated-provider.md). The Linux and Windows panel commands have not been run on those systems yet; the macOS ones were run on 2026-12-13.

## Our models and privacy tiers

A model enters the relay's own store only when its operator approves it on the `/admin` page: first an inspection of
the Hugging Face repository, with nothing downloaded, then the approval of chosen files. The store pins every file by
SHA-256, records the licence and whether the model is gated, and serves only its own relay. Placements go by default
only to providers inside this hub's ecosystem (the GPUs its operator trusts), and only when the provider's owner
allowed them; the agent checks the store's signature and every hash before its engine loads the file. Who can do what:
[docs/store-and-placements.md](docs/store-and-placements.md) (also in Russian, Spanish, French and Chinese).

Every provider has a privacy tier. Ordinary hosts are `provider-visible`: the provider can read the requests it serves.
`confidential` is only for an attested AMD SEV-SNP VM with an NVIDIA confidential-computing GPU; no provider has this
tier yet. Requests can be sealed end to end with HPKE, and `"privacy": "confidential"` refuses to fall back to a
provider that could read the request. See [docs/private-models.md](docs/private-models.md), in English, and
[docs/private-models.ru.md](docs/private-models.ru.md), in Russian. A provider that accepts placements must keep the
agent and the engine apart from its owner's files; see [docs/isolated-provider.md](docs/isolated-provider.md) (Russian:
[docs/isolated-provider.ru.md](docs/isolated-provider.ru.md)).

## Operate a relay

- Run `docker compose up -d --build` from this directory. The supplied Compose file binds both ports to loopback. Terminate TLS at the reverse proxy and use the Nginx template in `deploy/nginx/`. Set `DYNAMIS_PUBLIC_BASE` to the canonical HTTPS origin.
- Put approved public IDs in `config/provider-ids`, one per line. Write a temporary file in the same directory and rename it into place. Keep it readable by the server container. The server rereads it and applies revocation to subsequent work. IDs in `DYNAMIS_PROVIDER_IDS` also grant admission. Include only IDs received directly from owners you approved. The server denies enrollment by default. Local development can opt into `DYNAMIS_ALLOW_OPEN_ENROLLMENT=1`.
- Check `/healthz`, `/v1/terms`, `/v1/providers` and `/market/v1/models` before and after deployment. Preserve the current image identifiers and signed downloads, compare the deployed sources with `main`, and check the enrolled IDs. Keep `node-data/` and its signing identity across deployments.
- Leave `DYNAMIS_SESSION_API_KEY` unset for the public pilot. On a relay where the operator has enabled GPU sessions, send the operator key as a bearer credential to `POST /v1/market/session`. Send the returned session token as an Authorization bearer credential to the returned `/session/v1` base. Avoid logging credentials.
- In paid mode, use `node/node-paid.toml` for the federation status listing. Set `DYNAMIS_PILOT=0` and pin the ModelMarket Hub’s Ed25519 public key in `DYNAMIS_MODELMARKET_SIGNER_PUBKEY`. The relay reports the selected mode at `/v1/terms`.
- HTTP inference requests are capped at 1 MiB and relayed model responses at 16 MiB. The relay accepts JSON and event streams and forwards only permitted headers. A provider receives the inference payload and can return arbitrary generated text. An approved identity confirms control of the enrolled signing key.

## Build and verify

```sh
# Set DYNAMIS_RELEASE_KEY to the local release key outside the repository.
sh clients/agent/build.sh
cd clients/agent/dist
openssl dgst -sha256 -verify ../release-public.pem -signature SHA256SUMS.sig SHA256SUMS
shasum -a 256 -c SHA256SUMS
```

Keep the private release key off the relay. Publish the four agent binaries, both installers, `SHA256SUMS` and `SHA256SUMS.sig` together under `downloads/`. The Nginx template serves the Windows installer and detached signature from that directory. Only include a desktop-panel archive built and checked for that release. A release-key rotation requires updated installers and distribution of the new public key through a trusted channel.

Run `PYTHONPATH=server python -m pytest -q server/tests` after installing the server requirements, pytest and httpx. Run `go test -race ./...` and `go vet ./...` in `clients/agent`. For the desktop panel, run `flutter analyze` and `flutter test` in `clients/provider-app`. Check the signed downloads and send one short chat and one embedding through the staged relay before changing production.

## Onboarding and search

The API guide is for developers already using OpenAI-style APIs. The provider guide is for owners running Ollama or LM Studio. The guides exist in English, Russian, Spanish, French and Chinese (`/use`, `/share`, `/ru/use`, `/es/share`, …), each with its own crawlable URL, canonical link and language alternates. The deployment serves `/robots.txt` and `/sitemap.xml`. Track successful first calls and first approved providers serving a model to evaluate onboarding.

[Historical design notes (Russian)](docs/design.ru.md) · [Apache-2.0 licence](LICENSE) · [Security](SECURITY.md) · [Contributing](CONTRIBUTING.md)
