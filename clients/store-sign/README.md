# dynamis-store: the owner's signature on placed models

Agents from 0.2.4 place a model only if the owner signed its store manifest with the model-signing key. The key is
made and kept on the owner's computer and never goes to a server. This command makes the key, re-checks models
against Hugging Face and signs them. It uses the Go standard library only, and Go 1.22 or later.

```sh
cd dynamis/clients/store-sign && go build -o ~/bin/dynamis-store .
```

**Once: make the key.** It goes to `~/.dynamis-model-signing/model-signing.key` (mode 600, folder mode 700). The
optional backup copy goes into the folder you name, also mode 600. The public key is printed; it gets pinned in the
agent (`place.go`, `builtinOwnerModelKeys`) and the relay (`ownerkey.py`).

```sh
dynamis-store keygen -backup /path/to/your/key-backup-folder
```

**Sign the models awaiting signature.** The command asks for the relay's admin password (the /admin page's) without
showing it, or reads `DYNAMIS_ADMIN_TOKEN`. For each model it:
1. derives the manifest from the store's signed bytes;
2. checks every file against Hugging Face at the manifest's commit, from this computer. Large files are compared by
   their LFS SHA-256 and size; small files are downloaded and hashed;
3. shows repository, commit, size, hashes, licence, template family and the store's structure check, plus what the
   relay reports about the licence and sale decision (not verified here);
4. asks y/n.

Any mismatch, a missing file, another licence on the model card, or a missing template family or structure check
means no signature. For gated models, set `HF_TOKEN`.

```sh
dynamis-store sign
```

**Check one store document without signing anything.** This needs no key and no password.

```sh
dynamis-store check -document qwen.json
```

The signature covers `dynamis-owner-model/1\n` followed by the store document's exact signed bytes (Ed25519). The
relay re-checks it against the pinned key before it stores it. A new pull of a model is a new manifest, and it waits
for a new signature.

**Take a signature back** (dynamis-store 0.2.0, agents 0.2.12). Name the current build of a model, a given build, or
a whole key:

```sh
dynamis-store revoke -model qwen3.5-9b -reason "wrong file in this build"
dynamis-store revoke -model qwen3.5-9b -digest sha256:… -reason "…"
dynamis-store revoke -key owner-774a1abb62d8589e -reason "key lost"
```

The command:
- reads the relay's current revocation list and checks it against the owner keys the relay pins;
- adds the entry under a higher serial and asks y/n;
- signs the whole list with this key and hands it to the relay.

The signature covers `dynamis-owner-revocation/1\n` followed by the list's exact bytes. The list only grows: the relay
refuses a list that drops an earlier entry, and agents keep every entry they have received. The relay takes down the
placements the list covers and sends it to every agent; agents from 0.2.12 also check it themselves. See
[store-and-placements.md](../../docs/store-and-placements.md#taking-a-signature-back-agent-0212).
