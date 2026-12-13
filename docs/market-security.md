# DYNAMIS market: what protects the money and the buyers

Written 2026-12-12 with the open GPU market (provider payouts, probation enrollment, spot checks, the federation pack).
Each line names the mechanism and its limit.

## Money path between ModelMarket and the relay

| Step | Protection | Limit |
|---|---|---|
| Hub → relay billing request (quote, complete) | Hybrid signature by the hub's key: Ed25519 and ML-DSA-65 over the same canonical JSON. The relay pins both public keys (`DYNAMIS_MODELMARKET_SIGNER_PUBKEY`, `DYNAMIS_MODELMARKET_SIGNER_PQ_PUBKEY`); with the PQ key pinned, both halves must verify. 60-second window, single-use nonce. | Without the PQ pin the relay checks Ed25519 only. |
| Relay → hub answer (provider, wallets, rates, usage) | The relay signs every quote and every billed answer with its own hybrid key (`/v1/relay/key`, file `DYNAMIS_RELAY_KEY_FILE`, owner-only). The answer carries the quote it was served under. With `AIMARKET_DYNAMIS_RELAY_PUBKEY` and `AIMARKET_DYNAMIS_RELAY_PQ_PUBKEY` pinned, the hub refuses an answer that does not verify or names another quote, so nobody between the two can redirect a provider's earnings to another wallet. | Unpinned, the hub trusts TLS to the fixed relay host. |
| Overbilling by a provider | The provider reports its own token usage. The hub bills at most `max_tokens` and at most 2 tokens per returned character plus 16. | A provider can still pad answers with filler text up to `max_tokens`. |
| Provider earnings | Credited to a publisher account whose payout wallet is the wallet the agent announces. The key to that account is issued only for an EIP-191 signature by that wallet (10-minute window, each signature once). Withdrawals pay only that wallet, through the hub's existing withdrawal worker. Only payments backed by Base USDC become withdrawable. | Wallet signatures are secp256k1 (Base), which is not post-quantum. A provider who announces someone else's wallet pays that wallet. |
| Federation pack | x402 USDC on Base to the hub's recipient; the provider and model publisher are credited once per transaction hash. | The hub holds the money until withdrawal, like the credits rail. |

## Providers and buyers

| Risk | Protection | Limit |
|---|---|---|
| A dead or fake provider takes buyer traffic | Probation: a provider outside the approval list is listed but serves no buyer until it passes 3 relay spot checks; 3 failures in a row take any provider out of routing. Results are public at `/v1/checks`. | A check proves the machine answers a fresh code. It does not prove which weights answered: a provider can run a smaller model than it lists. |
| A provider spots the check and behaves only then | Four wordings, a fresh random code each time. | A determined provider can still recognize short single-turn prompts. |
| Tunnel exhaustion by strangers | At most `DYNAMIS_PROBATION_MAX` (12) probation tunnels in all and `DYNAMIS_PROBATION_PER_SOURCE` (2) per address, counted from the address our nginx appended. Approved providers are not counted. | Many addresses still fill the 12 probation slots; approved providers keep the rest. |
| Selling a provider's GPU to outsiders without consent | Outside buyers (the direct API, the federation pack, `/p/`) reach only providers whose access is `public`. `hub` access serves only our own agents; `owner` serves only the owner. | — |
| Buyer privacy | The share and use pages say it: the provider reads the prompts it serves. The sealed tier (HPKE) hides prompts from the relay, and only an attested confidential provider hides them from the provider. | Sealing uses X25519 (classical). No provider is confidential yet. |
| Tunnel identity | Ed25519 challenge signature by the agent key. | Classical; the agent binary is signed offline and changes with a new agent release. |
| Transport | TLS at nginx. Since 2026-12-12 competing-lab's nginx runs with OpenSSL 3.5 and negotiates the hybrid X25519MLKEM768 key exchange with clients that offer it (current browsers, OpenSSL 3.5+, Go 1.24+), X25519 with the rest. | The DYNAMIS agent declares `go 1.22`, so its tunnel still uses X25519 until a release with `go 1.24`; factory-vps (modelmarket.dev and the hub) and the rest of the fleet switched the same day (artifacts/fleet-pq-tls-2026-12-12); only the old HISTOR host, a VPN exit, was left as it is. |
