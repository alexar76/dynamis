# Security policy

**English** · [Русский](SECURITY.ru.md) · [Español](SECURITY.es.md) · [Français](SECURITY.fr.md) · [简体中文](SECURITY.zh.md)

## Report a vulnerability

Write to **qwezzy721@gmail.com** with "DYNAMIS security" in the subject. Do not open a public issue for a vulnerability. Include what you found, how to reproduce it and what an attacker gains. We read every report and reply by email; please give us time to fix the problem before you publish it.

In scope: the relay server (`server/`), the federation node (`node/`), the provider agent and its local panel (`clients/agent/`), the desktop panel (`clients/provider-app/`), the installers (`server/dynamis_server/web/install.ps1`, `install.sh`) and the public relay at https://dynamis.modelmarket.dev.

Out of scope: the content of model answers; load that simply exhausts a free pilot; findings that need the provider's own account, token or signing key.

## What DYNAMIS protects, and what it does not

- **Prompts are not confidential.** The relay and the provider computer can read every request and answer. Send only public or synthetic data to the open market.
- **The provider's computer.** The agent keeps one outbound TLS tunnel. The tunnel exposes four engine paths (models, chat, completions, embeddings). It rebuilds request bodies from an allowlist and serves only loaded models on LM Studio. Engine requests use loopback without HTTP redirects or proxies. The concurrency limit applies before the first engine call. Answers are capped at 16 MiB and requests end after five minutes. Bind the engine to loopback. The startup check helps detect an exposed engine.
- **Isolation.** The standard macOS launcher limits the agent's writes and network access. The Linux systemd service limits writes. The Windows scheduled task uses the owner's existing account without elevation. The model engine runs in a separate process. For stronger protection of files and credentials, run both the agent and engine on a dedicated machine or VM without shared folders.
- **The local panel** listens on 127.0.0.1 only, needs the token in the owner's Dynamis directory, refuses requests whose Host is not local (DNS rebinding) and cannot be framed.
- **Downloads.** The SHA-256 manifest covers the installers and binaries. Before running an installer, use `clients/agent/release-public.pem` from an already trusted checkout to verify the manifest and signature from `/download/`, then compare the downloaded script's hash to its manifest entry. The installer verifies the manifest and the agent binary. It also checks the Ollama installer signature on Windows and uses codesign and Gatekeeper on macOS.
- **Admission.** The relay admits only provider identities its operator approved; an identity is the provider's own signing key.

## Supported versions

The pilot follows `main`. Security fixes land there and on the public relay; there are no maintained release branches yet.
