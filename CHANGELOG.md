# Changelog

All notable changes to DYNAMIS. The pilot follows `main`; versions below are those of the relay server and the provider agent.

## Unreleased

- Relay: `X-Forwarded-For` counts only from named proxies. The default trusted Docker's whole `172.16.0.0/12` pool, so a
  neighbour container could write its own address, which decides the probation limit per source and the admin networks.
  The default is now loopback; `docker-compose.yml` adds the word `gateway`, the one address a proxy on the Docker host
  has inside the container. If you run the relay in Docker with your own compose file, set
  `DYNAMIS_TRUSTED_PROXIES=127.0.0.0/8,::1/128,gateway`, or every provider will share the proxy's address. A setting that
  cannot be read stops the start.
- Relay, attestation: every GPU token must be the one NVIDIA's overall result covers (its SHA-256 is listed there under
  `submods`) and must carry our nonce itself. Only the overall token's nonce was compared, so a good GPU token from
  somebody else's attestation passed beside it. Malformed evidence is always refused: some of it raised an error that
  left the agent without an answer and the old certificate in place. Library and network errors are no longer quoted to
  the provider. No provider could be confidential yet (no image is published), so nothing had been certified this way.
  Found while checking our code against the Veraison advisories (GHSA-86rg-3pxr-6h8c is the same class).
- Relay, paid chat: the quote goes to the cheapest provider that can start now; equal prices go to the one that
  finishes first. The order was finish time alone, and every part of it is the provider's own report: one that
  declared the top speed and a tariff of 50 USD per million output tokens was first for every paid request, and a
  buyer who sent no `X-Max-Charge-Usd` learned the price from the receipt. A tariff above
  `DYNAMIS_MAX_TARIFF_USD_PER_M_OUT` (20 by default) is never quoted.
- Relay: a buyer who stops reading ends only their own request. A full frame queue for one request closed the
  provider's whole tunnel, which failed every other request in flight on it, paid ones included. That request now
  ends with an error, the agent is told to stop it, and the tunnel stays. An oversized frame still closes the tunnel.
- Relay: `/v1/match` no longer answers 500 for everyone when one provider announces a shared model with no size, or a
  card with bandwidth 0 (the schema's default). Such a model is not matched, such a card is not estimated.
- Relay: a store model that serves this hub only ("internal", or "blocked") is not served on the provider's own door
  `/p/<id>/…` to outside callers, is left out of that door's model list, and a provider that holds one takes sealed
  requests from the operator alone (the relay cannot read which model a sealed request asks for). The decision was
  enforced only where the market picks the provider.
- Store: deleting a model while another is being pulled no longer removes the pull's finished blobs and the file it
  is writing. The clean-up of unused blobs is skipped while a pull runs and never touches a temporary file.
- Installers (agent 0.2.16, no other agent change): every isolated engine runs with `OLLAMA_LOAD_TIMEOUT=30m`
  (macOS launchd job, Linux systemd unit, Windows service environment, which the agent passes to `ollama.exe`). Past
  Ollama's 5-minute default it abandons a load, yet the `llama-server` keeps loading: on a busy M4 three 9B loads ran at
  once, 6 GiB each. The owner's own Ollama is not changed.
- Relay: an attestation certificate no longer carries the SEV-SNP chip ID. Certificates are served to anyone
  (`/p/<id>/`, `/v1/privacy`), and the chip ID names one physical CPU for good (for Turin, 8 bytes are AMD's whole
  hardware ID). The relay still checks it against the VCEK and keeps it in the operator's audit log. No provider was
  confidential yet, so none had been exposed. The class was reported in the AAIF security WG (GHSA-fg4x-3qwj-v2w5).
- Agent 0.2.15:
  - Placed chat models get a context of 32K tokens where the cache fits: the largest of 32768, 16384 and 8192 that the
    model was trained for and that fits, with the weights of every placed model, in the GPU's memory. Written at
    placement and when the agent starts. Ollama's own choice was 4096 on both of the owner's computers (below 23 GiB).
  - The agent waits up to 30 minutes for a load it asked for (it was 5): a Mac under heavy load gave up mid-compile,
    and the abandoned loads piled up.
- Agent 0.2.14:
  - Tool calls on Qwen3.5. The `qwen3` template offers tools in Qwen3.5's own XML form, and the model is created with
    Ollama's built-in `qwen3.5` parser, so the engine reports tool support and the calls come back as OpenAI
    `tool_calls`. Chat requests to it go with reasoning off, and plain `/v1/completions` is refused for it (Ollama
    cannot turn reasoning off there). A placement must call one tool before it is announced. Models placed by
    0.2.10–0.2.13 get the new template when the agent starts, from the weights the engine already holds.
  - Placed embedding models stay loaded next to the chat model. A cold load on an M4 took 36–68 s, longer than callers
    wait.
- Store: thinking ChatML with Qwen3.5's XML tool form stays family `qwen3`; any other thinking ChatML is `qwen3-plain`.
- Agent 0.2.13: the four download connections really are HTTP/1.1. In 0.2.12 they offered h2 in TLS (Go 1.27's
  default transport carries it into a clone), nginx took it, and every placement failed on the HTTP/2 SETTINGS frame.
  A test now downloads from a TLS store that offers HTTP/2.
- Agent 0.2.12:
  - Model files of 64 MB or more download over four HTTP/1.1 connections, one byte range each. Each range resumes after
    a drop or a restart and retries on its own; the whole file is hashed at the end.
  - The embedding check reads the whole answer. Before, it read 4 KB of nomic-embed-text-v1.5's 15 KB answer and
    removed the model again.
  - A placed embedding model in memory no longer keeps the chat model from being reloaded.
  - The owner's revocation list: checked against the pinned owner keys, kept for good in `revocations.json`. Covered
    placements are refused, and covered placed models are removed.
- Relay:
  - The owner's revocation list: `POST /v1/operator/revocations` takes a new list only if it grows; `GET
    /v1/owner/revocations` shows it. The relay refuses and takes down covered placements, and sends the list to agents.
  - Placements record their size and owner key. The admin page shows download progress, speed and time left.
- `dynamis-store revoke` (0.2.0) signs revocations with the owner's offline key.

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
