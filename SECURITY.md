# Security policy

**English** · [Русский](SECURITY.ru.md) · [Español](SECURITY.es.md) · [Français](SECURITY.fr.md) · [简体中文](SECURITY.zh.md)

## Report a vulnerability

Write to **qwezzy721@gmail.com** with "DYNAMIS security" in the subject. Do not open a public issue for a vulnerability. Include what you found, how to reproduce it and what an attacker gains. We read every report and reply by email; please give us time to fix the problem before you publish it.

In scope: the relay server (`server/`), the federation node (`node/`), the provider agent and its local panel (`clients/agent/`), the desktop panel (`clients/provider-app/`), the installers (`server/dynamis_server/web/install.ps1`, `install.sh`) and the public relay at https://dynamis.modelmarket.dev.

Out of scope: the content of model answers; load that simply exhausts a free pilot; findings that need the provider's own account, token or signing key.

## What DYNAMIS protects, and what it does not

- **Prompts are not confidential.** The relay and the provider computer can read every request and answer. Send only public or synthetic data to the open market.
- **The provider's computer.** The agent opens no port to the network: it keeps one outbound TLS tunnel. It answers four paths only (models, chat, completions, embeddings), rebuilds every request body from an allowlist (text only, bounded sizes, forced `max_tokens`), serves only models of the right kind, and on LM Studio only models the owner has loaded. It refuses to serve an engine reachable from the network. Answers are capped at 16 MiB and requests end after 5 minutes.
- **Isolation.** The agent runs as the owner's user. On macOS it runs inside a sandbox profile that limits files and network; on Linux under systemd with the system read-only.
- **The local panel** listens on 127.0.0.1 only, needs the token in the owner's Dynamis directory, refuses requests whose Host is not local (DNS rebinding) and cannot be framed.
- **Downloads.** The installers verify a signed SHA-256 manifest with a pinned public key, then each file against the manifest. On Windows the Ollama installer runs only with a valid signature from Ollama; on macOS only if codesign and Gatekeeper accept it.
- **Admission.** The relay admits only provider identities its operator approved; an identity is the provider's own signing key.

## Supported versions

The pilot follows `main`. Security fixes land there and on the public relay; there are no maintained release branches yet.
