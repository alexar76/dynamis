# Our models on providers' GPUs, and what a provider can see

This covers three pieces: the model store, placement and privacy tiers. Code:
`server/dynamis_server/{store,private,attest,seal}.py` and `clients/agent/{place,seal,attest}.go`. The operator CLI is
`scripts/dynamis-models.py`.

## 1. The model store

`https://dynamis.modelmarket.dev/store`, which runs beside the relay (compose service `store`).

- **Approval.** A model enters the store only by the operator's approval, on `/admin` or with
  `scripts/dynamis-models.py pull`. Both inspect the repository first (nothing downloaded), then approve named files of
  that inspection. See [store-and-placements.md](store-and-placements.md).
  - The store downloads the approved files at the inspected commit, from huggingface.co only.
  - It checks every file against Hugging Face's own record: the LFS SHA-256 for weights, the git blob SHA-1 for small
    files.
  - It refuses pickle formats (`.bin`, `.pt`, `.pth`, `.ckpt`, `.pkl`).
- **Licence and gating.** Both are read from the model card.
  - An approval must name the licence the inspection showed (`accept_license`). If it differs, nothing is downloaded.
  - A gated model needs a Hugging Face token whose account accepted the terms (`store-secrets/hf-token`).
- **Manifest.** Each model gets one manifest listing:
  - every file with its size and SHA-256;
  - the content digest over those files;
  - the source commit, the licence (and who accepted it, and when), and the gating.

  The store signs the manifest with its Ed25519 key, published at `GET /store/v1/key`.
- **API.** The store serves its own relay.
  - Public: `GET /store/v1/key` and a one-line `GET /store/healthz`.
  - Store administration token (held by the relay, never published): `GET /store/v1/models`,
    `GET /store/v1/models/<id>` (the signed document), `POST /store/v1/candidates` (inspect),
    `POST /store/v1/candidates/<id>/approve`, `GET /store/v1/pulls/<job>`, `POST /store/v1/tokens`,
    `DELETE /store/v1/models/<id>`. The old `POST /store/v1/pulls` answers `410`.
  - Placement token required: `GET /store/v1/models/<id>/files/<path>` (supports Range, so downloads can resume) and
    the sealed model key.
- **Encrypted models** (`--encrypt`).
  - The store keeps ciphertext only: AES-256-GCM in chunks, and every chunk is bound to its file, its position and
    whether it is the last one.
  - The key goes, sealed, only to an enclave that presents a valid attestation certificate from the key broker (see
    section 3), for the provider named in its placement token.

```
export DYNAMIS_PLACEMENT_TOKEN=…     # from /opt/dynamis/operator/placement-token (the relay operator)
scripts/dynamis-models.py pull Qwen/Qwen2.5-0.5B-Instruct-GGUF --file qwen2.5-0.5b-instruct-q4_k_m.gguf \
    --name qwen2.5-0.5b-instruct --accept-license apache-2.0
scripts/dynamis-models.py list
```

## 2. Placing a model on a provider's GPU

```
export DYNAMIS_PLACEMENT_TOKEN=…     # from /opt/dynamis/operator/placement-token
scripts/dynamis-models.py place qwen2.5-0.5b-instruct [--provider p…] [--privacy confidential]
```

- **The owner opts in, from an isolated place.** A provider takes placements only if its owner allowed them and keeps
  the agent and the engine apart from their own files: `dynamis-agent -set -isolation machine|vm|user
  -accept-placements on` (agent 0.2.1). The relay refuses providers that declare no isolation. See
  [isolated-provider.md](isolated-provider.md). Placements stay within the disk the owner gave to models
  (`schedule.diskGb`).
- **The relay picks the provider.** It takes the first provider that allows placements and has enough free GPU memory
  and disk. Confidential placements and encrypted models go only to attested providers. The relay then sends that
  provider the store's signed document and a 6-hour download token for that model and that provider.
- **The agent checks before the engine sees anything.** The engine sees no byte until all of these hold:
  - the manifest's signature verifies against a pinned store key;
  - the content digest matches the file list;
  - the store is on the DYNAMIS server's own host;
  - every downloaded file has the SHA-256 the manifest lists.

  A file that fails its check is discarded.
- **How the engine gets the model.**
  - Ollama receives the file through its content-addressed blob API, and Ollama checks the digest again.
  - LM Studio gets it from `~/.lmstudio/models/dynamis/<id>/` and loads it.
- **Serving.** The model is served under its store id. `GET /v1/market/models` shows its `contentDigest`.
  `GET /v1/placements` shows each placement's progress. `DELETE /v1/placements/<id>` unloads the model and deletes it.

A limit that holds whatever the tier: on an ordinary host, the provider could run other weights after downloading ours.
The digest is the agent's statement. Only a confidential host's attestation covers the code that checks it.

## 3. Privacy tiers: what holds where

| Tier | Hardware | Who can read prompts and answers | Who can read the weights |
|---|---|---|---|
| `provider-visible` | Any ordinary host: every consumer GPU, every Mac, any server without confidential computing | Whoever has administrator or root access on the provider's computer, and the relay (ours) for unsealed calls | The provider (the files are on its disk) |
| `provider-visible` with an end-to-end sealed request | Same | The provider; **not** the relay | The provider |
| `confidential` | AMD SEV-SNP confidential VM plus an NVIDIA Hopper or Blackwell GPU in confidential-computing mode, both attested | Nobody on the provider's side, root included. The relay sees the request only when it seals it on a buyer's behalf (hub calls); with end-to-end sealing it does not | Only the attested enclave (encrypted models) |

How a provider becomes `confidential`:

1. On every connection the relay gives the provider's tunnel a fresh nonce.
2. Inside the confidential VM the agent (`-enclave`) asks the CPU for an SEV-SNP report. Its `report_data` is
   SHA-512("dynamis-attest/1|" ‖ nonce ‖ seal key ‖ sorted model digests). The agent also asks NVIDIA for a GPU
   report bound to SHA-256 of the same value.
3. The key broker (`attest.py`) on the relay checks the evidence:
   - the report's signature, against the chip's VCEK;
   - the VCEK's chain to AMD's root (ARK fingerprints are pinned in the code), and that the VCEK's TCB and chip id
     match the report;
   - that debug is off, the VMPL is 0, and the TCB is at least the minimum;
   - that the launch measurement is one we published in `config/attest-policy.json`;
   - the binding to the nonce, the key and the models;
   - NVIDIA's signed tokens (attestation service). The overall token: result true, our nonce, and the list of the GPUs
     it covers with the SHA-256 of each GPU's own token. Every GPU token: the one that list names, our nonce again,
     measurements `success`, secure boot on, debug off, a Hopper or Blackwell GPU.
4. Only after all of that does the broker sign a certificate for that seal key. Certificates last 6 hours and each
   nonce works once.

What we do **not** claim:

- **No consumer GPU can be confidential.** That includes the pilot's Mac and the RTX laptop. For them, sealing hides a
  request from the relay, never from the provider.
- **The hardware has limits.** Physical attacks on memory and side channels are outside what SEV-SNP and NVIDIA CC
  defend against. We trust AMD's and NVIDIA's roots and the image whose measurement we published.
- **TDX is not supported yet.** Intel TDX quotes are refused: their verification needs Intel's TCB collateral, which is
  not implemented.
- **Images.** There is no published confidential VM image yet, so `config/attest-policy.json` lists no measurement and
  every provider is `provider-visible`. To go further we need a host with a Hopper or Blackwell GPU and SEV-SNP (an
  Azure NCCadsH100v5-class or bare-metal rental). That costs money and is the owner's decision. Note that Azure's
  vTPM/paravisor layout reports the paravisor's measurement, and this verifier expects a directly measured guest.

### Using it

- **Market, hub and paid chat.** Add `"privacy": "confidential"` to the body. If no attested provider has the model, the
  answer is `503 no_confidential_provider` and the request is not sent anywhere. With the field absent or set to
  `"any"`, any provider may serve it, and that provider can read it.
- **End to end.** Seal the request yourself with the client the relay serves at `/client/dynamis_seal.py` (the same
  file as `clients/python/dynamis_seal.py`), or with `scripts/dynamis-models.py call … --via sealed [--privacy
  confidential]`.
  1. It reads `GET /v1/seal/keys?model=…`.
  2. For confidential, it checks the certificate against the key broker's key. Pin that key: `DYNAMIS_KBS_PUBLIC_KEY`.
  3. It seals with HPKE (RFC 9180: X25519, HKDF-SHA256, AES-256-GCM) and posts to `/market/v1/sealed`.

  The relay reads only `aad`: path, model, provider, time and request id. These facts are authenticated, so if the relay
  changes any of them the provider refuses the request. The answer is sealed with a key only the sender holds.
  Replayed and stale envelopes are refused. While paid inference is on, end-to-end sealed calls are open to the
  operator's trusted-inference credential only, because the relay cannot count tokens inside a sealed answer.
- **Who reads what, for each provider.** `GET /v1/privacy` lists the tiers, the key broker's key, the published images
  and each provider's tier.
