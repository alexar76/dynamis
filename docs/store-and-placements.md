# Our model store and placements: who can do what

[Русский](store-and-placements.ru.md) · [Español](store-and-placements.es.md) · [Français](store-and-placements.fr.md) · [中文](store-and-placements.zh.md)

A DYNAMIS relay can keep models in its own store and place them on providers' GPUs. Both work inside one hub's
ecosystem by default and are closed to everyone else.

## Defaults

- **Placements go only to providers inside this hub's ecosystem.** These are the providers the relay's operator marked
  trusted on the relay's `/admin` page. Other providers, including new ones on probation, get no placements.
- **The operator can open placements to any provider** by setting `DYNAMIS_PLACEMENT_SCOPE=open`. This is a deliberate
  choice, not the default.
- **The provider's owner still decides.** A placement reaches a computer only if its agent runs with
  `-accept-placements on` and declares how it is isolated, with `-isolation machine`, `vm` or `user` (agent 0.2.1 or
  later). The isolated installers set this up; see [isolated-provider.md](isolated-provider.md).

## Who can see the store

- **Only its own relay, and the operator through `/admin`.** Listing the models and reading their manifests need the
  store's administration token. The relay holds that token; it is never published.
- **Model files need a placement token.** The relay issues one for one model and one provider, valid for at most 6
  hours. Earlier versions could mark a model public; that option is gone.
- **Public:** only the store's signing public key (`/store/v1/key`), which providers use to check manifests, and a
  one-line health answer.

## How a model enters the store

A model enters the store only by the operator's approval on `/admin`. The page is behind the operator's password.

1. **Inspect.** The operator enters a Hugging Face repository, for example `Qwen/Qwen2.5-0.5B-Instruct-GGUF`. The store
   reads the model card and the file list: the commit, the licence, whether the model is gated, and the size and kind
   of each file. **No model file is downloaded**; the licence text is read for the licence check (below). For each weights file the page shows the GPU memory it needs and how many
   GPUs of the ecosystem it fits on.
2. **Approve.** The operator chooses one weights file and any extra files, names the model, and confirms the licence.
3. **Download.** The store downloads exactly those files at the inspected commit. It checks each file against Hugging
   Face's own record (the LFS SHA-256, or the git blob hash for small files), pins every file by SHA-256, and signs the
   manifest with its key. The manifest records who approved it and when.

What the store refuses:
- **Pickle formats** (`.bin`, `.pt`, `.pth`, `.ckpt`, `.pkl` and similar): they run code when loaded.
- **Gated models without access:** they download only if the store's Hugging Face account accepted the terms and its
  token is set.

**Nothing else can add a model.** A provider cannot, a buyer cannot, and the relay cannot on its own. The old direct
download call answers `410`.

## What providers can and cannot do

**Providers can:**
- allow or refuse placements, choose their isolation, and limit the disk given to models;
- receive models from this store only. The agent checks the store's signature and every file's SHA-256 before its
  engine sees the file;
- remove a placed model.

**Providers cannot:**
- add models to the store or start a download from Hugging Face through DYNAMIS;
- list the store;
- fetch a model that was not placed on them.

A provider's engine can still run models its owner installed in it outside DYNAMIS. Those are the owner's own models,
not placements. With `-placed-only on` the agent serves placed models only.

## Answers are sold across the federation; models stay inside

- **Answers.** LLM inference capabilities stay visible and callable across the federation, as before, subject to the
  existing federation listing setting.
- **Models.** Model files never leave this hub's perimeter.
- **Placed models.** A placed model can serve outside buyers only if the operator cleared its licence for sale (below).
  Otherwise it serves this hub only.

## The licence check before approval

When the operator inspects a model, two checks read its licence.

1. **Rules.** The rules read the licence id. Permissive licences (`apache-2.0`, `mit` and others) allow selling.
   Community licences (Llama, Gemma, Qwen) allow it under their own conditions. Ids or names marking non-commercial or
   research use (`*-nc`, "research licence") forbid it. Anything else is unclear.
2. **Analyser.** The analyser reads the licence text and answers allowed, not allowed or unclear, with its reasons and
   the clauses it relied on.
   - It is any OpenAI-compatible endpoint set on `/admin`: base URL, model and API key. DeepSeek is the default.
   - The key stays on the relay and is shown back only masked.
   - It can be switched off, and "Test call" checks another provider without saving it.
   - Only the public licence text is sent to it.

If either check says not allowed, the verdict is not allowed: an analyser that saw no licence text cannot clear an id that marks non-commercial use. Both checks are advice. The operator decides, per model:

| Decision | Effect |
|---|---|
| **sell** | The model is placed and its answers are sold on the open market. |
| **internal** | The model is placed for this hub only and never offered for sale outside. |
| **blocked** | The model is not placed. |

The default follows the verdict: **sell** when selling is allowed, **blocked** otherwise. The operator can change it
at any time. Every decision is logged with time and address.

## The structure check

The store checks every GGUF file before it signs the manifest. A file that fails is not stored. The check reads the
header with bounds on every count, string length and tensor offset, so it catches malformed files of the kind that
crashed GGUF parsers. It also refuses an embedded chat template that reaches for code, such as `__globals__` or
`popen`; that is the Jinja sandbox-escape pattern of CVE-2024-34359.

The check does not load the model in an engine. A sandboxed test load is planned.

## Admin access and the audit log

- **Allowed addresses.** `/admin` and every operator call can be limited to listed addresses or networks, set on
  `/admin`. An empty list means any address. The list always keeps the address of the person saving it.
- **Audit log.** Approvals, sale decisions, settings, placements and deletions are recorded with time and address,
  and the log is shown on `/admin`.

## What protects a provider that takes placements (agent 0.2.3+)

- **Only this hub's store.** The agent accepts a placement only if the store key pinned in its build signed it, and
  only from this relay's own host. Store keys and store addresses the owner lists in the agent's settings no longer
  count. Agents up to 0.2.2 still accepted them.
- **Our chat template.** The store detects the model's template family (ChatML, Llama 3, Mistral, Gemma) and signs it
  into the manifest. The agent creates the model with its own vetted template, so the template embedded in the file is
  never used. An unknown family is refused. Newer Ollama can still choose the template embedded in the GGUF over the
  model's own (seen on 0.40.22). So the isolated installers start the engine with `OLLAMA_GO_TEMPLATE=1`, and from
  0.2.5 the agent asks the engine which template it chose (`/api/show`, `template_source`). If the answer is not ours,
  it removes the model.
- **Qwen3 and Qwen3.5** (agent 0.2.10 and later). A ChatML template that can reason in a `<think>` block is its own
  family, `qwen3`. The agent's template opens the answer with an empty `<think>` block, Qwen's own way to turn reasoning
  off: without it Qwen3.5-9B spent 200 tokens reasoning before a one-word answer. Older agents refuse the family.
- **Tool calls on Qwen3.5** (agent 0.2.14 and later). The `qwen3` template offers tools in the form Qwen3.5's own
  template uses (`<tool_call><function=…><parameter=…>`), and the model is created with Ollama's built-in `qwen3.5`
  parser, which reads the calls back as OpenAI `tool_calls`. That parser is Ollama's code; nothing comes from the file.
  The engine then reports `template_source: parser`, and the agent accepts it only with exactly that parser and no
  renderer. Every chat request to such a model goes with `reasoning_effort: "none"`. Without it the parser files the
  answer under reasoning and the content comes back empty. For the same reason the model answers on
  `/v1/chat/completions` only. Before it announces such a model, the agent offers it one tool and wants the call back.
  Models placed by 0.2.10–0.2.13 are created again with the new template when 0.2.14 starts, from the weights the
  engine holds; nothing is downloaded. Before 0.2.14 the template had no tools section, so the engine reported no tool
  support and agent steps found no offer. A thinking ChatML template without the XML tool form is named `qwen3-plain`
  by the store and keeps the earlier template, without tools.
- **A placed chat model stays loaded** (agent 0.2.11 and later). With Ollama the agent loads the newest placed chat
  model whenever nothing is loaded, and while it waits for buyers it asks for that model again once a minute, so Ollama
  restarts its own keep-alive timer instead of unloading it. A cold Qwen3.5-9B took 50 s to load on an M4, longer than
  some callers wait. While the provider is paused or outside its hours the agent stops asking, and Ollama frees the
  memory as before. An owner's `-warm-model` takes precedence. From 0.2.12 a placed embedding model in memory no longer
  keeps the chat model out: on a small GPU an embedding request can push the chat model out, and the agent loads it
  again.
- **Placed embedding models stay loaded too** (agent 0.2.14 and later). Once the chat model is in memory, the agent
  loads each placed embedding model next to it and asks again once a minute while idle. Every cold load on the owner's
  M4 compiled Metal shaders for 36–68 s. HESTIA's check gives up after 12 s, and Ollama then abandons the load, so an
  embedding model that had idled out never came back from callers alone. If loading it pushes the chat model out (a
  GPU that holds only one of the two), the agent stops loading it ahead for an hour.
- **Context of placed chat models** (agent 0.2.15 and later). Ollama picks a model's context from the GPU's total
  memory when nothing sets it: 4096 tokens below 23 GiB, so the owner's M4 and RTX 4060 laptop both served Qwen3.5-9B with
  4096, too few for a tool loop. The agent now writes `num_ctx` into each placed chat model, at placement and when it
  starts: the largest of 32768, 16384 and 8192 that the model was trained for and whose K/V cache fits, with the weights
  of every placed model and 0.75 GiB for the engine, in the GPU's memory (a discrete card's total; on a Mac the 75 % of
  unified memory the GPU may wire). The cache size comes from the engine's `model_info`: Qwen3.5 keeps it in one layer of
  four, so 32K costs 1 GiB and fits the 8 GB laptop next to nomic. When nothing fits, the engine's choice stays.
- **Loads are waited for** (agent 0.2.15 and later). The agent waits up to 30 minutes for a load it asked for. With a
  5-minute limit, a Mac under heavy load gave up while Metal shaders compiled, Ollama left the abandoned load running,
  and the next attempt started another.
- **Downloads over four connections** (agent 0.2.13 and later; 0.2.12 failed on HTTP/2). A file of 64 MB or more comes over four HTTP/1.1
  connections at once, each fetching its own byte range. A record next to the `.part` file says how far each range
  got, so a broken connection or a restart resumes every range where it stopped; each range retries on its own. The
  whole file is hashed at the end against the signed manifest. One stream to a home connection ran far below the line:
  Qwen3.5-9B came at 0.81 MB/s to a Mac and 0.45 MB/s to a Windows laptop. A `.part` file left by an older agent is
  kept.
- **Embedding models** (agent 0.2.9 and later). The store signs the kind it was approved as. An embedding model never
  chats, so it carries no chat template; its manifest may not name one. Before announcing it, the agent asks the engine
  for one embedding instead of one token, and announces the model as an embedding model. Agents before 0.2.12 read
  only 4 KB of that answer: nomic-embed-text-v1.5 answers 768 numbers, about 15 KB, so they removed the model again.
  Place embedding models on 0.2.12 or later.
- **Engine floor.** Placements run only on Ollama 0.17.1 or later: CVE-2026-7482, a heap out-of-bounds read in GGUF
  tensors, is fixed there, and 0.1.46 fixed CVE-2024-39720. There are no placements on LM Studio. Its llama.cpp
  runtime cannot be checked from the agent, and recent llama.cpp GGUF CVEs (CVE-2026-131828, CVE-2026-131830) name no
  fixed build. The store's structure check covers that class first.
- **Files.** No absolute or `..` paths. Every file must land inside its model folder. There are size ceilings of
  64 GB per file and 128 GB per model.
- **Crashes.** The agent asks for one token before it announces a placed model. A model the engine cannot run is
  removed again. A crash while serving a placed model unplaces it and reports it to the relay.
- **Isolated installs, one command each.**

  | System | What runs where | Level |
  |---|---|---|
  | Linux | systemd services under accounts systemd makes (`user`) | a separate account plus a filesystem and device sandbox |
  | macOS | a sandboxed engine and agent in your account (`sandbox`) | about a separate account, weaker than a VM |
  | Windows | a service under its own virtual account with a write-restricted SID and a firewall rule (`user`) | a separate account |

  None of them touches your own Ollama, LM Studio, WSL or Docker. See [isolated-provider.md](isolated-provider.md).

## Who signs a placed model (agent 0.2.4)

Two signatures, from two places:

1. **The store** checks the files against Hugging Face, runs the GGUF structure check and signs the manifest with its
   own key. That key lives on the server. After an administrator's approval and these checks, a model is **awaiting
   signature**. The relay places nothing that is awaiting signature.
2. **The owner** signs on their own Mac, with a model-signing key that exists only there and in a backup on the
   owner's disk. The command `dynamis-store sign` ([clients/store-sign](../clients/store-sign/README.md)):
   - lists the models awaiting signature (repository, commit, size, every file's SHA-256, licence, template family,
     structure check);
   - re-derives everything from the store's signed bytes, not from what the server says;
   - checks every file against Hugging Face directly from the Mac, at the manifest's commit. It compares the LFS SHA-256
     and size, and downloads and hashes the small files. Any mismatch, a missing file, another licence on the model
     card, no template family or no structure check means no signature;
   - asks y/n for each model and uploads the signature through the relay's authenticated admin endpoint.

Agent 0.2.4 places a model only with both signatures. The owner's public key is pinned in the agent build, and the
release itself is signed with the owner's offline release key. The store's signature alone is no longer enough.

**What a compromised server can still do:**
- refuse, delay or remove placements, and see which provider serves which model;
- read requests on the provider-visible tier as it routes them, as before. Sealed requests stay sealed;
- place on agents 0.2.3 and older anything its own key signs, because those agents check only the store key. Providers
  should update to 0.2.4;
- withhold the owner's revocation list from agents that never received it. Agents 0.2.12 and later keep every entry
  they have received, so a server cannot take a revocation back from them.

**What it cannot do with agent 0.2.4:**
- make a provider run a model, a file or a file list the owner did not sign, because every file's SHA-256 is inside the
  signed manifest and the agent checks each one;
- change the template family, the source commit or the licence of a signed model;
- forge the owner's signature, because the key is not on any server;
- swap the agent, because releases are signed with the offline release key.

## Taking a signature back (agent 0.2.12)

The owner revokes with the same offline key: `dynamis-store revoke -model ID -reason TEXT` for the model's current
build, `-model ID -digest sha256:…` for a given build, or `-key owner-…` for every model a key signed (a lost key, for
example). The command:
- reads the relay's current list and checks it against the pinned owner keys;
- adds the entry under a higher serial;
- asks y/n, signs the whole list on the Mac, and hands it to the relay's admin endpoint.

The signed message is `dynamis-owner-revocation/1\n` followed by the list's exact bytes.

**What happens:**
- **The relay** (`POST /v1/operator/revocations`) accepts a list only if it verifies, has a higher serial and repeats
  every earlier entry. A revocation cannot be taken back.
- It then refuses new placements the list covers, takes down placements already made, and sends the list to every
  connected agent, and again to each agent that connects.
- Anyone can read the list at `GET /v1/owner/revocations`, next to the pinned keys.
- **Agents 0.2.12 and later** check the signature against the owner keys pinned in their build and keep every entry in
  `revocations.json`. They refuse a placement the list covers, before the download and again before announcing it.
- They remove placed models the list covers from the engine and the disk. A model placed before 0.2.12 has no
  recorded key, so a key revocation removes it too.
- **Older agents** ignore the list. The relay's takedown still unplaces their models, but they would accept the same
  build again from a server that ignores the list.

## Privacy tiers

They are unchanged; see [private-models.md](private-models.md).
- **provider-visible:** the provider can read the requests it serves.
- **Sealed end to end:** the relay cannot read the request, the provider can.
- **confidential:** an attested AMD SEV-SNP VM with an NVIDIA confidential-computing GPU. No provider has this tier
  yet.

## The admin page

`https://<relay>/admin`, behind the operator's password. The operator sets the password themselves in the relay's
operator settings (`DYNAMIS_ADMIN_PASSWORD`).

- **Providers:** trust a GPU (this puts it inside the ecosystem) and choose who may use it.
- **Models:** inspect, approve and watch a download; delete a model from the store.
- **Placements:** place a model on a GPU of the ecosystem that accepts placements, follow its status, withdraw it.
  While a model downloads, its row shows a progress bar, what has arrived of the total, the speed over the last minute
  and the time left, and refreshes every 5 s. A failed placement shows its error.
