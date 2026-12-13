# Running an isolated DYNAMIS provider

[Русский](isolated-provider.ru.md) · [Español (breve)](isolated-provider.es.md) · [Français (court)](isolated-provider.fr.md) · [中文（简明）](isolated-provider.zh.md)

A provider that accepts placements runs files from our model store. The engine (Ollama, LM Studio, llama.cpp) parses
each file. The store's signature and the SHA-256 checks prove the file is the one published on Hugging Face. They do
not prove the file is harmless: memory-safety bugs have been found in GGUF parsers before. The agent and the GPU
driver can have flaws too.

Isolation limits what such a flaw can reach. Run the agent **and** the engine where your own files, keys and network
are out of reach.

Agent 0.2.1 and later accept placements only with `-isolation machine`, `vm` or `user`. The relay refuses placements
to a provider that declares none. That includes agent 0.2.0, which declares nothing.

## One command

The installers set up an isolated provider themselves. You create no account by hand and share no folder.

**Linux** (systemd 245 or newer, root):

```sh
curl -fsSL https://dynamis.modelmarket.dev/install.sh | sudo sh -s -- --isolated
```

- **Accounts.** Ollama and the agent run as two system services, `dynamis-engine` and `dynamis-agent`. Each runs
  under an account that systemd makes for it at start (`DynamicUser`): no login, no home, no fixed user ID, and no
  account that you manage.
- **Files.** `/home`, `/root` and `/run/user` are hidden, the system is read-only, and each service writes only its
  own folder under `/var/lib/private/`.
- **Devices and rights.** No device except the GPU nodes found on this computer: NVIDIA, the DRM render nodes, AMD
  ROCm, WSL's `/dev/dxg`. No new privileges and no capabilities.
- **Network.** No private network: `IPAddressDeny` covers 10/8, 172.16/12, 192.168/16, 169.254/16, 100.64/10, fc00::/7
  and fe80::/10. A resolver on a private address stays reachable for DNS.
- **Engine.** Ollama listens on `127.0.0.1:11435`, and the agent runs with `-engine http://127.0.0.1:11435
  -isolation user`. It starts only after that engine answers.
- **Settings.** `DYNAMIS_WALLET=0x...`, `DYNAMIS_MODELS="qwen2.5:7b"`, `DYNAMIS_PLACEMENTS=off` and `DYNAMIS_YES=1`
  work as with the normal installer.
- **Remove:** `... | sudo sh -s -- --uninstall-isolated`. The identity and models stay in `/var/lib/private/` until
  you delete them.
- **Checked:**
  - `systemd-analyze verify` passes, apart from binaries not yet installed.
  - `systemd-analyze security` gives the agent 1.7 and the engine 3.4. The engine needs the GPU and executable
    memory for its kernels.
  - Not yet run on a machine with an NVIDIA GPU.

**Windows** (administrator PowerShell; the default since agent 0.2.3 is a Windows service, not WSL):

```powershell
& ([scriptblock]::Create((irm https://dynamis.modelmarket.dev/install.ps1))) -Isolated
```

- **One service**, `DynamisProvider`, runs the agent under its virtual account `NT SERVICE\DynamisProvider`. The
  agent starts its own Ollama as a child inside a kill-on-close job, so the engine has the same token and rules, and
  stopping the service ends every engine process.
- **Folder.** Everything lives in `C:\ProgramData\Dynamis`, with inheritance off: only SYSTEM, Administrators and the
  service's account. The service can write only its data folders (agent, models, home, tmp).
- **Four hardening points:**
  1. **A write-restricted service SID** (`sc sidtype DynamisProvider restricted`). The service can write only where
     its SID is granted, even where an ACL lets every user write.
  2. **Minimal privileges** (`sc privs`): `SeChangeNotifyPrivilege`, `SeIncreaseWorkingSetPrivilege`,
     `SeCreateGlobalPrivilege`.
  3. **One firewall rule for that service** blocks 10/8, 172.16/12, 192.168/16, 169.254/16, 100.64/10, fc00::/7 and
     fe80::/10. The internet stays open. DNS goes through Windows' own DNS client, so it keeps working.
  4. **Signatures.** The agent comes from the signed release manifest. Ollama is the pinned release v0.40.22 of
     `ollama-windows-amd64.zip`, checked against its published SHA-256 `8c07d3b7…f0a8`. Its `ollama.exe` must carry a
     valid Authenticode signature from Ollama Inc. (EV, registration 2713355), issued by DigiCert G5 CS ECC SHA384
     2021 CA1.
- **Coexistence.** The engine uses port 11435 and the panel 127.0.0.1:7842. Your own Ollama (port 11434,
  `%USERPROFILE%\.ollama`), LM Studio, WSL and Docker are not touched. A taken port makes the installer stop.
- **Removal.** `-UninstallIsolated` deletes the service, the firewall rule and the folder, keeping only the provider
  key; `-Purge` removes the key too.
- **Not yet run on Windows hardware.** It is unknown whether CUDA works under the restricted SID and these
  privileges. If the GPU is not used, `-RelaxedSandbox` keeps everything except the restricted SID and the privilege
  list. AppContainer could be stronger, but CUDA inside it is unverified: it is being studied, not used.
- **WSL** remains an opt-in: `-Isolated -Wsl` (described below).

**Windows, opt-in** (WSL2): `-Isolated -Wsl`

```powershell
& ([scriptblock]::Create((irm https://dynamis.modelmarket.dev/install.ps1))) -Isolated -Wsl
```

- **The distro.** The installer imports a WSL2 distro of its own, `dynamis`, from Ubuntu's 24.04 WSL image of
  2024-04-23. The image is pinned by SHA-256; its `SHA256SUMS` carries a good signature from Ubuntu's image key
  `D2EB4462…7DB87C81`. Its `/etc/wsl.conf` turns off the Windows drives, Windows programs and the Windows `PATH`, and
  turns on systemd.
- **The install inside.** It runs the Linux isolated install inside the distro with `--vm`, using the `install.sh`
  whose SHA-256 the signed release manifest names. A hidden task started at logon keeps the distro running.
- **Without WSL** it stops and names the administrator step: `wsl --install --no-distribution`, then a restart.
- **Mirrored networking** (`networkingMode=mirrored` in `.wslconfig`) is refused, because it shares `127.0.0.1`
  with Windows.
- **`-BlockLanForAllWsl`** adds a Hyper-V firewall rule against the private ranges. It needs an administrator and
  Windows 11 22H2 or later, and it applies to **every** WSL distro on the computer, so it is off by default. Without
  it, and on older Windows, the sandbox inside the distro still blocks the private network for both services.
- **Limits:**
  - All WSL2 distros of a computer share one utility VM, so `vm` here means apart from Windows, not from your other
    distros.
  - The GPU reaches the distro through the Windows driver.
  - Not yet run on Windows: whether the GPU libraries are present with the Windows drives turned off is still to be
    checked on the laptop.
- **Remove:** `-UninstallIsolated` stops the distro and offers to delete it.

**macOS** (no sudo):

```sh
curl -fsSL https://dynamis.modelmarket.dev/install.sh | sh -s -- --isolated
```

- **Engine.** The installer puts its own Ollama, signed by Ollama with Apple team `3MU9H2V9Y9` and checked with
  `codesign` and Gatekeeper, in `~/.dynamis-isolated`. It runs as a user LaunchAgent under a `sandbox-exec` profile
  that starts from "deny everything".
  - It may read the system, its own app and its own folders, and write only its own folders and the Metal shader
    caches.
  - It may use 127.0.0.1 and HTTPS.
- **Agent.** A second agent with its own identity runs as another LaunchAgent under a sandbox that reads only its own
  folder. It uses `-engine http://127.0.0.1:11435 -isolation sandbox` and serves placed models only. Its panel is at
  127.0.0.1:7842.
- **Checked on an M4 Mac (2026-12-12), with the sandbox profile the installer writes:**
  - the engine found the Metal GPU and offloaded all 31 layers of a test GGUF to it, answering through our ChatML
    template;
  - from inside the sandbox, listing `~/Desktop`, reading a repository file, listing `~/.dynamis` or creating a file
    in the home folder was denied;
  - the agent under its own sandbox found the engine and the GPU (Apple M4, 24 GB) and opened its panel;
  - your own LM Studio (1234) and DYNAMIS agent (7841) kept running.

  On 2026-12-13 the published installer ran on the owner's M4 Mac with its LaunchAgents and a real relay
  connection; a store model was placed on it and answered through the agent's template.
- **Level.** `sandbox` means the same macOS account, with the engine fenced in by the sandbox: about as strong as a
  separate account, weaker than a VM. The relay shows it as declared.
- **Coexistence and removal.** It uses ports 11435 and 7842, and stops if they are taken. `--uninstall-isolated`
  removes both LaunchAgents and the folder, keeping only the provider key (`DYNAMIS_PURGE=1` removes that too). Shader
  cache files that Metal wrote under the user's cache folder stay, as for any app.

**Releases.** Placements need agent 0.2.4 or later (it requires the owner's signature on every placed model; 0.2.5
also checks that the engine chats with the agent's template), Ollama 0.17.1 or later and one of these isolated set-ups.
With an older agent the installers keep placements off. The Windows WSL path takes only an `install.sh` that the
current signed release lists.
Running the installer again updates an existing isolated install and keeps its identity and placed model files;
on macOS this works from 0.2.6 (earlier installers could stop half-way with `Bootstrap failed: 5`; running
them once more finished the job).

## Commands at a glance

Each isolated agent has its own panel on **127.0.0.1:7842**, so an ordinary agent on the same computer keeps 7841.
The panel command opens the browser with this computer's token, or prints the address when there is no browser.
Running the installer again updates an install in place and keeps the provider identity and the placed model files.

**macOS** (no sudo):

```sh
curl -fsSL https://dynamis.modelmarket.dev/install.sh | sh -s -- --isolated            # install or update
DYNAMIS_HOME=$HOME/.dynamis-isolated/agent DYNAMIS_PANEL_ADDR=127.0.0.1:7842 \
  $HOME/.dynamis-isolated/bin/dynamis-agent -panel                                     # panel
curl -fsSL https://dynamis.modelmarket.dev/install.sh | sh -s -- --uninstall-isolated  # remove
```

**Linux** (root):

```sh
curl -fsSL https://dynamis.modelmarket.dev/install.sh | sudo sh -s -- --isolated            # install or update
sudo DYNAMIS_HOME=/var/lib/private/dynamis DYNAMIS_PANEL_ADDR=127.0.0.1:7842 \
  /opt/dynamis/bin/dynamis-agent -panel                                                     # panel
curl -fsSL https://dynamis.modelmarket.dev/install.sh | sudo sh -s -- --uninstall-isolated  # remove
```

**Windows** (PowerShell opened as administrator). Install or update:

```powershell
& ([scriptblock]::Create((irm https://dynamis.modelmarket.dev/install.ps1))) -Isolated
```

Panel. The folder `C:\ProgramData\Dynamis` is readable only by SYSTEM, administrators and the service, so this too
needs an administrator PowerShell:

```powershell
$env:DYNAMIS_HOME="$env:ProgramData\Dynamis\agent"; $env:DYNAMIS_PANEL_ADDR='127.0.0.1:7842'; & "$env:ProgramData\Dynamis\bin\dynamis-agent.exe" -panel
```

Remove: the same install line with `-UninstallIsolated` instead of `-Isolated` (`-Purge` also removes the provider key).

**Windows with WSL2** (`-Isolated -Wsl`). The panel command prints the address; open it in the Windows browser, since
WSL forwards 127.0.0.1 to Windows by default:

```powershell
wsl -d dynamis -u root -- env DYNAMIS_HOME=/var/lib/private/dynamis DYNAMIS_PANEL_ADDR=127.0.0.1:7842 /opt/dynamis/bin/dynamis-agent -panel
```

Notes:
- From 0.2.7 every installer prints its panel command at the end. Before 0.2.7 the Linux and WSL agents had their
  panel on 7841; rerunning the installer moves it to 7842.
- The Windows service installs on a non-English Windows from 0.2.8. The 0.2.7 installer named the Administrators
  group in English and stopped on a Russian Windows with `IdentityNotMappedException`; 0.2.8 uses well-known SIDs.
  Running the 0.2.8 installer over such a half-finished install completes it and keeps the Ollama already downloaded.
- The macOS commands were run on an M4 Mac on 2026-12-13. The Linux, Windows and WSL panel commands follow the
  installers' paths and have not been run on those systems yet.

## What isolation protects, and what it does not

| Protected from a compromised agent or engine | Not protected by isolation |
|---|---|
| Your documents, photos, browser sessions, SSH keys, wallets, password stores | The provider's own keys in its DYNAMIS home (`key`, `seal-key`): they live with the agent; see [rotation](#if-you-suspect-a-compromise) |
| Other computers on your home network, if you also apply [the network rules](#close-the-local-network) | Prompts and answers: on a provider-visible host the provider can read them; see [privacy tiers](private-models.md) |
| Your administrator rights | The GPU itself: on WSL2 the guest uses the host's driver |

## What the agent checks

- `machine` and `vm` are your statement. The agent cannot see from inside whether a VM has shared folders.
- `user`:
  - the agent refuses to run as root;
  - it refuses an account in the `admin`, `sudo` or `wheel` group;
  - from agent 0.2.2 it needs the account's engine named with `-engine`. Every account on a computer shares
    `127.0.0.1`, so a guessed port could be the owner's own engine. A named engine is the only one the agent uses:
    if it stops answering, the agent waits for it and tries no other port;
  - it refuses when it cannot run `id -Gn`. The macOS installer's sandbox, for example, blocks `id -Gn`, and that
    agent runs in your own account.
  - On Windows it checks nothing yet.
- The relay shows the declared mode with each placement as `isolation` and `isolationVerified: false`.

Turn placements on in the isolated place, not in your own account:

```sh
dynamis-agent -set -isolation vm -accept-placements on     # or machine / user
```

## Options, strongest first

### 1. A computer of its own

Nothing personal on it, no network shares mounted, no saved logins. This is the simplest option to reason about.

### 2. A virtual machine without shared folders

- **Linux host, GPU passed through (VFIO).** The guest owns the GPU and runs its driver, so a driver flaw stays in the
  guest.
  - Requirements: IOMMU enabled (`intel_iommu=on` or `amd_iommu=on`), the GPU in its own IOMMU group, and a second GPU
    or a headless host.
  - Add no filesystem devices (virtiofs, 9p), no clipboard sharing and no USB redirection.
- **Windows, WSL2.**
  - Turn off the Windows drives inside the distribution by putting this in `/etc/wsl.conf`:

    ```ini
    [automount]
    enabled = false

    [interop]
    enabled = false
    appendWindowsPath = false
    ```

  - Then run `wsl --shutdown` and check that `/mnt/c` is empty.
  - WSL2 uses the Windows GPU driver through a paravirtual device, so a GPU driver flaw can still reach Windows. This
    is weaker than VFIO.
- **macOS host.**
  - A **Linux** guest gets no GPU on a Mac, so a model runs there on the CPU only.
  - A **macOS** guest under Apple's Virtualization framework (for example in UTM with that backend) gets a
    paravirtual Metal GPU. Whether Ollama runs well on it, and at what speed, has not been measured yet.
  - Give the guest no shared folders. Otherwise use a separate account (below) or a separate Mac.

### 3. A separate standard account (`user`)

The account must run **both** the agent and the engine, and it must not be an administrator. Check afterwards that
it cannot read your files.

**macOS**

1. Create the account: System Settings → Users & Groups → Add User. Choose type **Standard**.
2. Log in to it with fast user switching.
3. Install the engine (Ollama or LM Studio) and the DYNAMIS agent there. Give the engine a port of its own, so that
   it cannot be confused with an engine of your own account. For Ollama, start it with `OLLAMA_HOST=127.0.0.1:11435`
   and pass `-engine http://127.0.0.1:11435` to the agent.
4. Do not reuse the installer's sandboxed login item for this account: the sandbox blocks the `id -Gn` check. Start
   the agent from that account's own Terminal, or from a login item without `sandbox-exec`.
5. Check the separation from your own account:

   ```sh
   sudo -u <account> ls ~/Documents     # must fail: Operation not permitted / Permission denied
   ```

**Linux**

```sh
sudo useradd --create-home --shell /bin/bash dynamis
sudo usermod -aG video,render dynamis        # GPU device access; NVIDIA devices are usually open to all users
sudo loginctl enable-linger dynamis          # lets its systemd --user units run without a login
sudo chmod 700 /home/<you>                   # your home closed to other accounts
sudo machinectl shell dynamis@               # a login session for that account
# inside that session: run the DYNAMIS installer, then
# start the account's Ollama with OLLAMA_HOST=127.0.0.1:11435, then
~/.dynamis/bin/dynamis-agent -set -isolation user -engine http://127.0.0.1:11435 -accept-placements on
```

The official Ollama Linux installer already runs Ollama under its own `ollama` account. Our installer instead runs
the engine in `~/.local` of the account that runs it, which here is `dynamis`.

**Windows**

Create a standard (not administrator) local account, sign in to it, and run the installer there. The agent is
installed in that account's `%LOCALAPPDATA%\Dynamis`. The agent does not yet check the account on Windows.

## Close the local network

The agent needs HTTPS to `dynamis.modelmarket.dev`, which serves both the relay and the store, plus loopback to the
engine. The engine needs nothing on your network. Block the private address ranges for both.

**Linux** (nftables, for the `dynamis` and `ollama` accounts):

```nft
table inet dynamis_lan {
  chain out {
    type filter hook output priority 0; policy accept;
    meta skuid { "dynamis", "ollama" } ip daddr { 10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16, 169.254.0.0/16, 100.64.0.0/10 } drop
    meta skuid { "dynamis", "ollama" } ip6 daddr { fc00::/7, fe80::/10 } drop
  }
}
```

- Load the rules with `sudo nft -f dynamis-lan.nft`. Add the file to `/etc/nftables.conf` to keep them after a
  reboot.
- Delete `"ollama"` from both rules if that account does not exist.
- If `/etc/resolv.conf` points straight at your router instead of `127.0.0.53`, DNS breaks for these accounts. Put a
  rule like `meta skuid "dynamis" ip daddr <router> udp dport 53 accept` first.

**macOS** (pf, for the separate account):

```pf
# /etc/pf.anchors/dynamis
block drop out quick proto { tcp udp } from any to { 10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16, 169.254.0.0/16 } user <account>
```

- Add `anchor "dynamis"` and `load anchor "dynamis" from "/etc/pf.anchors/dynamis"` to `/etc/pf.conf`.
- Then run `sudo pfctl -f /etc/pf.conf -E`.
- DNS goes through the system resolver, so it keeps working.
- macOS updates can rewrite `/etc/pf.conf`. Check again after an update.

**Windows** (in the separate account's paths):

```powershell
$lan = "LocalSubnet","10.0.0.0/8","172.16.0.0/12","192.168.0.0/16","169.254.0.0/16"
New-NetFirewallRule -DisplayName "DYNAMIS agent: no LAN" -Direction Outbound -Action Block -RemoteAddress $lan `
  -Program "C:\Users\<account>\AppData\Local\Dynamis\dynamis-agent.exe"
New-NetFirewallRule -DisplayName "Ollama: no LAN" -Direction Outbound -Action Block -RemoteAddress $lan `
  -Program "C:\Users\<account>\AppData\Local\Programs\Ollama\ollama.exe"
```

**In a VM**

Block the guest's traffic to your LAN on the host:
- libvirt: a forward rule on `virbr0` that drops the private ranges, but allows the libvirt DNS at `192.168.122.1`.
- WSL2 on Windows 11 22H2 and later: Windows' Hyper-V firewall.

**Check it**

From the isolated account or guest, a request to your router must fail, and the agent must stay connected:

```sh
curl -m 3 http://192.168.1.1/ ; echo "exit $?"     # non-zero: blocked
```

## If you suspect a compromise

1. Stop the agent and the engine.
2. Write to **qwezzy721@gmail.com** with your provider ID and ask us to revoke it. The operator removes the ID from
   `config/provider-ids` and the trusted registry, and the relay then refuses that key.
3. Move the agent's home (`~/.dynamis`) aside. Keep it as evidence; do not delete it.
4. Start the agent again. It creates a new signing key, a new provider ID and a new seal key. Send us the new ID.
5. Your payout wallet and your ModelMarket payout account stay the same: the agent stores only the wallet address.
6. Placed models come back only when the operator places them again. Store download tokens expire after 6 hours.
