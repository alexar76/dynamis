# Changelog

All notable changes to DYNAMIS. The pilot follows `main`; versions below are those of the relay server and the provider agent.

## Unreleased

- GitHub Pages landing with a live 3D scene (three.js, vendored): provider GPUs on plinths with fans and slot lamps, the relay, the buyers, requests and answers travelling along the tunnels, soft shadows and bloom; real providers when the relay answers, an illustration badged as such otherwise; a still frame for reduced motion and the SVG without WebGL. Five languages, including the scene's captions.
- The relay lets any origin read its public, read-only facts (`/healthz`, `/v1/terms`, `/v1/providers`, `/v1/market/status`, the model lists), so the landing can draw the live providers.
- Repository prepared for publication: Apache-2.0 licence, security policy, contributing guide and code of conduct, CI for the relay, the agent and the desktop panel, GitHub Pages landing, README and guides in English, Russian, Spanish, French and Chinese.

## Pilot, 2026-12-10 / 11 (server 0.1.2, agent 0.1.3)

### Relay and market
- OpenAI-compatible market at `/market/v1` (models, chat completions, embeddings); a federation node lists `dynamis.chat@v1` and `dynamis.embed@v1` on AIMarket Hub.
- Each request goes to the provider expected to finish it soonest (waiting plus service time from the provider's load report). One slot per provider stays for light requests. When every provider is busy the answer is `503 busy` with `freeInSec`; `max_wait_sec` lets a buyer wait in line up to 120 s. `GET /v1/market/status` shows per model who could start now.
- A request nobody waits for any more is cancelled at the provider.
- Provider admission by approved public IDs; names derive from each provider's signing key.
- DYNAMIS fee as configuration (`DYNAMIS_FEE_BPS`, share of the buyer price; 0 by default for self-hosted relays). Payments are off in the pilot.

### Provider agent
- Go, standard library only, for Windows, macOS and Linux. One outbound TLS tunnel; four paths; every body rebuilt from an allowlist; function calling passed in its plain shape; refuses an engine reachable from the network.
- Serves on LM Studio only the models the owner loaded, so a buyer cannot make the owner's computer load a model.
- Measures each model's prompt and generation speed and reports load and the time until free.
- Local web panel on 127.0.0.1:7841 and commands `-status`, `-pause`, `-resume`, `-panel`, `-set -wallet`.

### Installers
- One command per system: finds the GPU, offers Ollama, offers models that fit, asks for a payout address on Base, starts the agent at login, offers to open the panel. Downloads are verified against a signed SHA-256 manifest.

### Field tests
- Windows laptop with an RTX 4060 and a Mac with an M4 served chat and embeddings to ARGUS, HESTIA and direct API calls; see `docs/field-tests/`.
