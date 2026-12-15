#!/bin/sh
# DYNAMIS provider agent: install for this user on macOS or Linux, no root.
#   Download and inspect: https://dynamis.modelmarket.dev/share
# 1. Finds the GPU and its memory (Apple Silicon: the share of memory macOS lends the GPU; Linux: nvidia-smi).
# 2. If no model engine runs here, offers to install Ollama for this user:
#      macOS: Ollama.app from ollama.com into ~/Applications, run only if Gatekeeper and codesign accept it;
#      Linux: Ollama's release archive into ~/.local/ollama, served by a systemd --user unit on 127.0.0.1.
# 3. Offers models that fit and downloads the ones you pick.
# 4. Downloads the agent, checks its SHA-256, puts it in ~/.dynamis/bin.
# 5. Shows the public identity and how probation, checks and payouts work.
# 6. Starts the agent at login (macOS: launchd inside a sandbox profile; Linux: systemd --user).
# 7. Offers to open the panel (macOS: the Dynamis Provider app; otherwise the agent's web panel on 127.0.0.1,
#    and on a computer without a screen, how to reach it over SSH).
# Unattended: DYNAMIS_YES=1 takes every default; DYNAMIS_MODELS="qwen2.5:7b nomic-embed-text"
#
# Isolated provider, one command. Linux (root):  curl -fsSL https://dynamis.modelmarket.dev/install.sh | sudo sh -s -- --isolated
#   macOS (no sudo): curl -fsSL https://dynamis.modelmarket.dev/install.sh | sh -s -- --isolated
#   macOS: its own Ollama (signed by Ollama, team 3MU9H2V9Y9) and a second agent, each under a sandbox-exec profile
#   that cannot read outside ~/.dynamis-isolated, on ports 11435 and 7842; your own Ollama, LM Studio and agent stay.
#   Ollama and the agent run as two systemd services under accounts systemd makes for them (DynamicUser): no login,
#   no home, your home folders hidden, the system read-only, no devices but the GPU, no private network. Ollama listens
#   on 127.0.0.1:11435 and the agent uses only that engine. --vm declares the computer itself a VM (the Windows
#   installer's WSL distro). --uninstall-isolated removes both services. See dynamis/docs/isolated-provider.md.
set -eu
isolated=""; isolation_mode=user; uninstall_isolated=""
for arg in "$@"; do
  case "$arg" in
    --isolated) isolated=1 ;;
    --vm) isolation_mode=vm ;;
    --uninstall-isolated) uninstall_isolated=1 ;;
    *) echo "DYNAMIS: unknown option $arg"; exit 1 ;;
  esac
done
OLLAMA_LINUX_VERSION=v0.40.21
OLLAMA_LINUX_SHA256=cd138f8e33433ad7d5c227859e7dc04f6333e69fb1ad1729da5d972602064d7b
BASE="${DYNAMIS_BASE:-https://dynamis.modelmarket.dev}"
BASE=${BASE%/}
case "$BASE" in https://*) ;; *) echo "DYNAMIS: use an HTTPS relay"; exit 1 ;; esac
os=$(uname -s)
olarch=""
case "$os/$(uname -m)" in
  Darwin/arm64) f=dynamis-agent-darwin-arm64 ;;
  Darwin/x86_64) f=dynamis-agent-darwin-amd64 ;;
  Linux/x86_64) f=dynamis-agent-linux-amd64; olarch=amd64 ;;
  *) echo "DYNAMIS: $(uname -s)/$(uname -m) is not supported yet"; exit 1 ;;
esac
home="$HOME/.dynamis"; bin="$home/bin"
if [ -z "$isolated$uninstall_isolated" ]; then mkdir -p "$bin"; chmod 700 "$home"; fi
tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT

# Questions go to the terminal even when this script arrives through a pipe.
interactive=0
if [ -z "${DYNAMIS_YES:-}" ] && (: </dev/tty) 2>/dev/null; then interactive=1; fi
ask() { # ask "question" "default" -> the answer on stdout
  if [ "$interactive" = 1 ]; then
    printf '%s [%s] ' "$1" "$2" >/dev/tty
    IFS= read -r a </dev/tty || a=""
    if [ -n "$a" ]; then printf '%s\n' "$a"; else printf '%s\n' "$2"; fi
  else
    printf '%s\n' "$2"
  fi
}
yes_to() { case "$1" in y|Y|yes|YES|Yes) return 0 ;; *) return 1 ;; esac; }
has_screen() { [ "$os" = Darwin ] || [ -n "${DISPLAY:-}" ] || [ -n "${WAYLAND_DISPLAY:-}" ]; }

fetch_agent() { # fetch_agent DEST: download the agent, check the signed manifest and its SHA-256, install it at DEST
curl -fsSL "$BASE/download/$f" -o "$tmp/$f"
curl -fsSL "$BASE/download/SHA256SUMS" -o "$tmp/SHA256SUMS"
curl -fsSL "$BASE/download/SHA256SUMS.sig" -o "$tmp/SHA256SUMS.sig"
cat > "$tmp/release-public.pem" <<'PEM'
-----BEGIN PUBLIC KEY-----
MIIBojANBgkqhkiG9w0BAQEFAAOCAY8AMIIBigKCAYEA2FYcIqhzysi3gNYWhdsK
8zAbRbnWULOxCOIuT84EwwcKZzxGBWsgpCg8VJ8kg8sw/BH71RkFhtnVr4Y0rWn3
7Qk250OzLd01XElddPwtsEhU4w42QBtnu2dafUMYH4WuV67yIk8CMKAlp2ApuVc3
MWyLA74V28UZN5K2iNb6KH3ReDYnYfbzbgnjXVBxvkjfatuWXNimd4+SkaY/WPuJ
+mSzGqL1qU7FRnbfHusHQkZgsyz0MkWHcpq5X1HU5JTLZpdnXTmz7TJMqhB5dGGi
e+YMI+TH4LwrQl+rBXnuOgMAajuZyEOLodHYQfEkwzFHJKBuVlncH3Wy0Lu/VB09
WE3qrCyJMhF0S3D1X7c7WSJHYwlJmAJmxI0KGw1nZvCZ3jPU2zC+ukmgnjLwdF7r
kQ9SUWAFTaNk/MR0cMisBrpUxLfJoP4WLJKZhmS7mVxuc8NF5sAclLL5MYNbEUKr
ESNZbMYtmz1e6xdcqOYg9h0itoGyjCwBwtXxCwQfazZLAgMBAAE=
-----END PUBLIC KEY-----
PEM
if ! openssl dgst -sha256 -verify "$tmp/release-public.pem" -signature "$tmp/SHA256SUMS.sig" "$tmp/SHA256SUMS" >/dev/null; then
  echo "DYNAMIS: invalid release signature"; exit 1
fi
want=$(awk -v n="$f" '$2==n {print $1}' "$tmp/SHA256SUMS")
if command -v sha256sum >/dev/null 2>&1; then have=$(sha256sum "$tmp/$f" | cut -d' ' -f1); else have=$(shasum -a 256 "$tmp/$f" | cut -d' ' -f1); fi
if [ -z "$want" ] || [ "$want" != "$have" ]; then echo "DYNAMIS: checksum mismatch, not installing"; exit 1; fi
install -m 755 "$tmp/$f" "$1"
}

# --- 1. The GPU
if [ "$os" = Darwin ]; then
  mem_gb=$(( $(sysctl -n hw.memsize) / 1073741824 ))
  if [ "$(uname -m)" = arm64 ]; then
    chip=$(sysctl -n machdep.cpu.brand_string 2>/dev/null || echo "Apple Silicon")
    # macOS lends the GPU about two thirds of memory; keep room for the context and for the owner's own apps.
    budget=$(awk -v m="$mem_gb" 'BEGIN { printf "%.1f", m * 0.66 - 3 }')
    echo "DYNAMIS: $chip, $mem_gb GB unified memory; about $budget GB for models"
  else
    budget=$(awk -v m="$mem_gb" 'BEGIN { b = m / 3; if (b > 6) b = 6; printf "%.1f", b }')
    echo "DYNAMIS: Intel Mac, $mem_gb GB memory; models run on the processor, slowly"
  fi
else
  mem_gb=$(awk '/MemTotal/ { printf "%d", $2 / 1048576 }' /proc/meminfo)
  line=""
  if command -v nvidia-smi >/dev/null 2>&1; then
    line=$(nvidia-smi --query-gpu=name,memory.total --format=csv,noheader,nounits 2>/dev/null | head -1 || true)
  fi
  if [ -n "$line" ]; then
    gname=$(printf '%s' "$line" | cut -d, -f1 | sed 's/^ *//')
    gmb=$(printf '%s' "$line" | cut -d, -f2 | tr -d ' ')
    budget=$(awk -v m="$gmb" 'BEGIN { printf "%.1f", m / 1024 - 1.5 }')
    echo "DYNAMIS: GPU $gname, $(awk -v m="$gmb" 'BEGIN { printf "%.1f", m / 1024 }') GB; memory $mem_gb GB"
  else
    budget=$(awk -v m="$mem_gb" 'BEGIN { b = m / 3; if (b > 6) b = 6; printf "%.1f", b }')
    echo "DYNAMIS: no NVIDIA GPU found; memory $mem_gb GB. Models will run on the processor, slowly."
  fi
fi

# --- Isolated provider (Linux): two sandboxed system services, then exit. The default install below is untouched.
iso_root=/opt/dynamis
iso_units=/etc/systemd/system
iso_port=11435

# macOS: everything under ~/.dynamis-isolated and two LaunchAgents of this user; no sudo, nothing else touched.
mac_root="$HOME/.dynamis-isolated"
mac_label=dev.modelmarket.dynamis.isolated
OLLAMA_TEAM_ID=3MU9H2V9Y9  # Ollama's Apple Developer ID team: the only signer accepted for the isolated engine

# launchctl bootout returns before launchd has removed the job; a bootstrap right after it fails with
# "Bootstrap failed: 5: Input/output error" (seen on macOS 27 on 2026-12-13 when rerunning the installer).
# So wait until the job is gone, and give bootstrap a few tries.
mac_unload() {  # <label>
  launchctl bootout "gui/$(id -u)/$1" >/dev/null 2>&1 || true
  n=0; while launchctl print "gui/$(id -u)/$1" >/dev/null 2>&1; do
    n=$((n+1)); if [ $n -ge 30 ]; then echo "DYNAMIS: launchd still has $1 after 15 s"; return 1; fi; sleep 0.5
  done
}
mac_load() {  # <label> <plist>
  mac_unload "$1" || return 1
  n=0; until launchctl bootstrap "gui/$(id -u)" "$2" 2>/dev/null; do
    n=$((n+1)); if [ $n -ge 5 ]; then launchctl bootstrap "gui/$(id -u)" "$2"; return 1; fi; sleep 2
  done
}

mac_uninstall() {
  for part in engine agent; do
    mac_unload "$mac_label.$part" || true
    rm -f "$HOME/Library/LaunchAgents/$mac_label.$part.plist"
  done
  if [ -n "${DYNAMIS_PURGE:-}" ]; then
    rm -rf "$mac_root"
    echo "DYNAMIS: the isolated provider is removed, its identity too."
  elif [ -d "$mac_root" ]; then
    keep=$(mktemp -d)
    [ -f "$mac_root/agent/key" ] && cp -p "$mac_root/agent/key" "$keep/key"
    rm -rf "$mac_root"
    if [ -f "$keep/key" ]; then mkdir -p "$mac_root/agent" && chmod 700 "$mac_root" "$mac_root/agent" && mv "$keep/key" "$mac_root/agent/key"; fi
    rm -rf "$keep"
    echo "DYNAMIS: the isolated provider is removed. Only its identity is kept, in $mac_root/agent/key;"
    echo "         DYNAMIS_PURGE=1 removes that too. Your own Ollama, LM Studio and DYNAMIS agent were not touched."
  fi
}

mac_install() {
  for c in curl ditto codesign spctl launchctl lsof; do
    command -v "$c" >/dev/null 2>&1 || { echo "DYNAMIS: the isolated install needs $c"; exit 1; }
  done
  # A busy port is ours when the job that owns it is loaded: the engine has 11435, the agent's panel 7842.
  for p in 11435:engine 7842:agent; do
    port=${p%%:*}; part=${p#*:}
    if lsof -nP -iTCP:"$port" -sTCP:LISTEN 2>/dev/null | grep -q . && ! launchctl print "gui/$(id -u)/$mac_label.$part" >/dev/null 2>&1; then
      echo "DYNAMIS: port $port on this Mac is taken by another program; the isolated provider needs it free"; exit 1
    fi
  done
  app="$mac_root/Ollama.app"; ollama="$app/Contents/Resources/ollama"
  mkdir -p "$mac_root/bin" "$mac_root/models" "$mac_root/home" "$mac_root/tmp" "$mac_root/agent"
  chmod 700 "$mac_root" "$mac_root/agent"
  echo "DYNAMIS: isolated install: its own Ollama and a second agent, each under a macOS sandbox, in $mac_root"
  if [ ! -x "$ollama" ] || [ -n "${DYNAMIS_REFRESH_ENGINE:-}" ]; then
    echo "DYNAMIS: downloading Ollama for macOS from ollama.com (about 240 MB)"
    curl -fL --progress-bar "https://ollama.com/download/Ollama-darwin.zip" -o "$tmp/Ollama-darwin.zip"
    (cd "$tmp" && ditto -x -k Ollama-darwin.zip .)
    if ! codesign --verify --deep --strict "$tmp/Ollama.app" 2>/dev/null || ! spctl --assess --type execute "$tmp/Ollama.app" 2>/dev/null \
       || ! codesign -dv "$tmp/Ollama.app" 2>&1 | grep -qx "TeamIdentifier=$OLLAMA_TEAM_ID"; then
      echo "DYNAMIS: the downloaded Ollama.app is not signed and notarized by Ollama ($OLLAMA_TEAM_ID); not installing it"; exit 1
    fi
    rm -rf "$app"; ditto "$tmp/Ollama.app" "$app"
  fi
  fetch_agent "$mac_root/bin/dynamis-agent"
  cache=$(getconf DARWIN_USER_CACHE_DIR)
  # The engine's sandbox, checked on an M4 Mac on 2026-12-12: full Metal offload, no reading of the owner's files.
  cat > "$mac_root/engine.sb" <<EOF
(version 1)
(deny default)
(import "system.sb")
(allow process-fork)
(allow process-exec (subpath "$app"))
(allow file-read* (subpath "$app") (subpath "$mac_root/models") (subpath "$mac_root/home") (subpath "$mac_root/tmp"))
(allow file-read-metadata)
(allow file-write* (subpath "$mac_root/models") (subpath "$mac_root/home") (subpath "$mac_root/tmp"))
(allow file-read* file-write* (subpath "${cache}com.apple.metal") (subpath "${cache}com.apple.metalfe") (subpath "${cache}com.apple.gpuarchiver") (subpath "${cache}com.ollama.ollama"))
(allow file-issue-extension)
(allow network-bind (local ip "localhost:*"))
(allow network-inbound (local ip "localhost:*"))
(allow network-outbound (remote ip "localhost:*") (remote tcp "*:443") (remote udp "*:53") (remote tcp "*:53") (literal "/private/var/run/mDNSResponder"))
(allow mach-lookup)
(allow iokit-open)
(allow sysctl-read)
(allow ipc-posix-shm)
(allow system-socket)
(allow signal (target self))
EOF
  # The agent's sandbox: reads only its own folder (plus the system), writes only its identity folder.
  cat > "$mac_root/agent.sb" <<EOF
(version 1)
(deny default)
(import "system.sb")
(allow process-fork)
(allow process-exec (literal "$mac_root/bin/dynamis-agent") (literal "/usr/sbin/sysctl") (literal "/usr/sbin/ioreg") (literal "/usr/bin/id"))
(allow file-read* (subpath "$mac_root/bin") (subpath "$mac_root/agent"))
(allow file-read-metadata)
(allow file-write* (subpath "$mac_root/agent") (literal "/dev/null"))
(allow network-outbound (remote ip "localhost:11435") (remote tcp "*:443") (remote udp "*:53") (remote tcp "*:53") (literal "/private/var/run/mDNSResponder"))
(allow network-bind (local ip "localhost:7842"))
(allow network-inbound (local ip "localhost:7842"))
(allow mach-lookup)
(allow iokit-open)
(allow sysctl-read)
(allow system-socket)
(allow signal (target self))
EOF
  placements="${DYNAMIS_PLACEMENTS:-on}"
  wallet=""
  if [ -n "${DYNAMIS_WALLET:-}" ]; then
    case "$DYNAMIS_WALLET" in 0x*) [ ${#DYNAMIS_WALLET} -eq 42 ] && wallet="<string>-wallet</string><string>$DYNAMIS_WALLET</string>" ;; esac
    [ -n "$wallet" ] || { echo "DYNAMIS: DYNAMIS_WALLET is not an address on Base"; exit 1; }
  fi
  mkdir -p "$HOME/Library/LaunchAgents"
  cat > "$HOME/Library/LaunchAgents/$mac_label.engine.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$mac_label.engine</string>
  <key>ProgramArguments</key><array><string>/usr/bin/sandbox-exec</string><string>-f</string><string>$mac_root/engine.sb</string><string>$ollama</string><string>serve</string></array>
  <key>EnvironmentVariables</key><dict>
    <key>HOME</key><string>$mac_root/home</string><key>TMPDIR</key><string>$mac_root/tmp</string>
    <key>OLLAMA_HOST</key><string>127.0.0.1:11435</string><key>OLLAMA_MODELS</key><string>$mac_root/models</string>
    <key>OLLAMA_KEEP_ALIVE</key><string>30m</string><key>PATH</key><string>/usr/bin:/bin:/usr/sbin:/sbin</string>
    <key>OLLAMA_GO_TEMPLATE</key><string>1</string><key>OLLAMA_LOAD_TIMEOUT</key><string>30m</string>
  </dict>
  <key>RunAtLoad</key><true/><key>KeepAlive</key><true/><key>ProcessType</key><string>Background</string>
  <key>StandardOutPath</key><string>$mac_root/engine.log</string><key>StandardErrorPath</key><string>$mac_root/engine.log</string>
</dict></plist>
EOF
  cat > "$HOME/Library/LaunchAgents/$mac_label.agent.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$mac_label.agent</string>
  <key>ProgramArguments</key><array><string>/usr/bin/sandbox-exec</string><string>-f</string><string>$mac_root/agent.sb</string><string>$mac_root/bin/dynamis-agent</string>
    <string>-server</string><string>$iso_relay</string><string>-engine</string><string>http://127.0.0.1:11435</string>
    <string>-isolation</string><string>sandbox</string><string>-accept-placements</string><string>$placements</string>
    <string>-placed-only</string><string>on</string>$wallet</array>
  <key>EnvironmentVariables</key><dict>
    <key>DYNAMIS_HOME</key><string>$mac_root/agent</string><key>DYNAMIS_PANEL_ADDR</key><string>127.0.0.1:7842</string>
    <key>PATH</key><string>/usr/bin:/bin:/usr/sbin:/sbin</string>
  </dict>
  <key>RunAtLoad</key><true/><key>KeepAlive</key><true/><key>ProcessType</key><string>Background</string>
  <key>StandardOutPath</key><string>/dev/null</string><key>StandardErrorPath</key><string>/dev/null</string>
</dict></plist>
EOF
  for part in engine agent; do
    mac_load "$mac_label.$part" "$HOME/Library/LaunchAgents/$mac_label.$part.plist" || exit 1
  done
  i=0
  until curl -fsS -m 2 http://127.0.0.1:11435/api/version >/dev/null 2>&1; do
    i=$((i+1)); if [ $i -ge 60 ]; then echo "DYNAMIS: the isolated engine does not answer: see $mac_root/engine.log"; exit 1; fi; sleep 1
  done
  i=0; while [ ! -s "$mac_root/agent/key" ] && [ $i -lt 30 ]; do i=$((i+1)); sleep 1; done
  provider=$(DYNAMIS_HOME="$mac_root/agent" "$mac_root/bin/dynamis-agent" -id 2>/dev/null || true)
  echo "DYNAMIS: isolated provider $provider is starting (engine: Ollama $("$ollama" --version 2>&1 | grep -o '[0-9][0-9.]*' | tail -1) on 127.0.0.1:11435; panel 127.0.0.1:7842)."
  echo "DYNAMIS: it takes placements from this hub's store only. Your own Ollama, LM Studio and DYNAMIS agent are untouched."
  echo "DYNAMIS: its panel (opens in the browser with this computer's token):"
  echo "  DYNAMIS_HOME=$mac_root/agent DYNAMIS_PANEL_ADDR=127.0.0.1:7842 $mac_root/bin/dynamis-agent -panel"
  echo "DYNAMIS: remove: curl -fsSL $BASE/install.sh | sh -s -- --uninstall-isolated"
}

iso_uninstall() {
  if [ "$os" = Darwin ]; then mac_uninstall; return; fi
  if [ "$(id -u)" != 0 ]; then echo "DYNAMIS: run it with sudo"; exit 1; fi
  systemctl disable --now dynamis-agent.service dynamis-engine.service >/dev/null 2>&1 || true
  rm -f "$iso_units/dynamis-agent.service" "$iso_units/dynamis-engine.service"
  systemctl daemon-reload
  rm -rf "$iso_root"
  echo "DYNAMIS: both services removed. The provider identity and the models stay in /var/lib/private/dynamis and"
  echo "         /var/lib/private/dynamis-engine; delete those folders to forget them too."
}

# Units are written here and by DYNAMIS_RENDER_ONLY (tests): every value they use is computed before this.
iso_write_units() { # iso_write_units DIR
  cat > "$1/dynamis-engine.service" <<EOF
[Unit]
Description=Ollama for an isolated DYNAMIS provider (loopback $iso_port only)
After=network-online.target
Wants=network-online.target

[Service]
ExecStart=$iso_root/ollama/bin/ollama serve
$iso_modprobe
Environment=OLLAMA_HOST=127.0.0.1:$iso_port
Environment=OLLAMA_MODELS=/var/lib/dynamis-engine/models
Environment=HOME=/var/lib/dynamis-engine
Environment=OLLAMA_KEEP_ALIVE=30m
# Chat with the agent's vetted template, never the one embedded in a placed GGUF.
Environment=OLLAMA_GO_TEMPLATE=1
# A slow load is waited for: past Ollama's 5-minute default it abandons the load and its llama-server keeps loading.
Environment=OLLAMA_LOAD_TIMEOUT=30m
DynamicUser=yes
StateDirectory=dynamis-engine
$iso_groups
Restart=always
RestartSec=5
# What the engine can reach: its own state, the GPU, the internet for model downloads; not your files or network.
ProtectHome=yes
ProtectSystem=strict
PrivateTmp=yes
NoNewPrivileges=yes
CapabilityBoundingSet=
RestrictSUIDSGID=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectKernelLogs=yes
ProtectControlGroups=yes
ProtectClock=yes
ProtectHostname=yes
LockPersonality=yes
RestrictRealtime=yes
RestrictNamespaces=yes
RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6 AF_NETLINK
DevicePolicy=closed
$iso_devices
IPAddressAllow=$iso_allow
IPAddressDeny=10.0.0.0/8 172.16.0.0/12 192.168.0.0/16 169.254.0.0/16 100.64.0.0/10 fc00::/7 fe80::/10
UMask=0077

[Install]
WantedBy=multi-user.target
EOF
  cat > "$1/dynamis-agent.service" <<EOF
[Unit]
Description=DYNAMIS provider agent (isolated)
After=network-online.target dynamis-engine.service
Wants=network-online.target
Requires=dynamis-engine.service

[Service]
# Start only once the engine answers, so the agent never meets another engine first.
# (systemd expands \$VAR in Exec lines itself, so the shell's own variables are written \$\$.)
ExecStartPre=/bin/sh -c 'i=0; until curl -fsS -m 2 http://127.0.0.1:$iso_port/v1/models >/dev/null; do i=\$\$((i+1)); [ \$\$i -lt 120 ] || exit 1; sleep 1; done'
ExecStart=$iso_root/bin/dynamis-agent -server $iso_relay -engine http://127.0.0.1:$iso_port -isolation $isolation_mode -accept-placements $iso_placements$iso_wallet_arg
Environment=DYNAMIS_HOME=/var/lib/dynamis
# The panel on 7842, as on macOS and Windows: an ordinary agent on this computer keeps 7841.
Environment=DYNAMIS_PANEL_ADDR=127.0.0.1:7842
DynamicUser=yes
StateDirectory=dynamis
Restart=always
RestartSec=10
ProtectHome=yes
ProtectSystem=strict
PrivateTmp=yes
NoNewPrivileges=yes
CapabilityBoundingSet=
RestrictSUIDSGID=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectKernelLogs=yes
ProtectControlGroups=yes
ProtectClock=yes
ProtectHostname=yes
ProtectProc=invisible
LockPersonality=yes
RestrictRealtime=yes
RestrictNamespaces=yes
MemoryDenyWriteExecute=yes
SystemCallArchitectures=native
SystemCallFilter=@system-service
RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6 AF_NETLINK
DevicePolicy=closed
$iso_agent_devices
IPAddressAllow=$iso_allow
IPAddressDeny=10.0.0.0/8 172.16.0.0/12 192.168.0.0/16 169.254.0.0/16 100.64.0.0/10 fc00::/7 fe80::/10
UMask=0077

[Install]
WantedBy=multi-user.target
EOF
}

iso_install() {
  case "$BASE" in https://*) iso_relay="wss://${BASE#https://}/v1/tunnel" ;; esac
  if [ "$os" = Darwin ]; then mac_install; return; fi
  if [ "$os" != Linux ]; then echo "DYNAMIS: --isolated supports Linux and macOS"; exit 1; fi
  if [ -z "$olarch" ]; then echo "DYNAMIS: no Ollama build for this processor"; exit 1; fi
  if [ -z "${DYNAMIS_RENDER_ONLY:-}" ]; then
    if [ "$(id -u)" != 0 ]; then
      echo "DYNAMIS: the isolated install sets up system services. Run it with sudo:"
      echo "  curl -fsSL $BASE/install.sh | sudo sh -s -- --isolated"
      exit 1
    fi
    if [ ! -d /run/systemd/system ]; then
      echo "DYNAMIS: the isolated install needs systemd as the init system (on WSL: [boot] systemd=true in /etc/wsl.conf)"
      exit 1
    fi
    sdv=$(systemctl --version | awk 'NR == 1 { print $2 + 0 }')
    if [ "$sdv" -lt 245 ]; then echo "DYNAMIS: systemd $sdv is too old for the sandbox (245 or newer)"; exit 1; fi
    for c in curl openssl sha256sum zstd tar; do
      if ! command -v "$c" >/dev/null 2>&1; then
        echo "DYNAMIS: the isolated install needs $c (Debian/Ubuntu: sudo apt install $c; Fedora: sudo dnf install $c)"; exit 1
      fi
    done
  fi
  case "$BASE" in https://*) iso_relay="wss://${BASE#https://}/v1/tunnel" ;; esac

  # The GPU device nodes the services may open: NVIDIA, the DRM render nodes, AMD ROCm, WSL's /dev/dxg.
  iso_devices=""; iso_agent_devices=""
  for name in nvidia-frontend nvidia-uvm nvidia-caps drm kfd; do
    if awk -v n="$name" '$2 == n { found = 1 } END { exit !found }' /proc/devices 2>/dev/null; then
      iso_devices="${iso_devices}DeviceAllow=char-$name rw
"
    fi
  done
  if [ -e /dev/dxg ]; then iso_devices="${iso_devices}DeviceAllow=/dev/dxg rw
"; fi
  iso_devices=$(printf '%s' "$iso_devices" | sed '/^$/d')
  # The agent only reads GPU numbers (nvidia-smi): the NVIDIA control nodes, nothing else.
  iso_agent_devices=$(printf '%s\n' "$iso_devices" | grep -E 'char-nvidia-frontend|/dev/dxg' || true)
  iso_groups=""
  for g in video render; do
    if getent group "$g" >/dev/null 2>&1; then iso_groups="$iso_groups $g"; fi
  done
  if [ -n "$iso_groups" ]; then iso_groups="SupplementaryGroups=${iso_groups# }"; fi
  # nvidia-uvm's device node is made on first use by a setuid helper, which NoNewPrivileges forbids: make it before.
  iso_modprobe=""
  if command -v nvidia-modprobe >/dev/null 2>&1; then
    iso_modprobe="ExecStartPre=+-$(command -v nvidia-modprobe) -u -c=0"
  fi
  # Name resolution: a resolver on a private address (often the router) must stay reachable; nothing else private is.
  iso_allow="localhost"
  for ns in $(awk '$1 == "nameserver" { print $2 }' /etc/resolv.conf 2>/dev/null); do
    case "$ns" in
      127.*|::1) ;;
      10.*|172.1[6-9].*|172.2[0-9].*|172.3[01].*|192.168.*|169.254.*|100.6[4-9].*|100.[7-9][0-9].*|100.1[01][0-9].*|100.12[0-7].*|f[cd]*|fe80*)
        iso_allow="$iso_allow $ns" ;;
    esac
  done
  iso_placements="${DYNAMIS_PLACEMENTS:-on}"
  iso_wallet_arg=""
  if [ -n "${DYNAMIS_WALLET:-}" ]; then
    case "$DYNAMIS_WALLET" in
      0x[0-9a-fA-F]*) if [ ${#DYNAMIS_WALLET} -eq 42 ]; then iso_wallet_arg=" -wallet $DYNAMIS_WALLET"; fi ;;
    esac
    if [ -z "$iso_wallet_arg" ]; then echo "DYNAMIS: DYNAMIS_WALLET is not an address on Base (0x and 40 hex digits)"; exit 1; fi
  fi

  if [ -n "${DYNAMIS_RENDER_ONLY:-}" ]; then
    mkdir -p "$DYNAMIS_RENDER_ONLY"; iso_write_units "$DYNAMIS_RENDER_ONLY"
    echo "DYNAMIS: units written to $DYNAMIS_RENDER_ONLY"; exit 0
  fi

  if ! systemctl is-active --quiet dynamis-engine.service && command -v ss >/dev/null 2>&1 \
     && ss -ltnH "sport = :$iso_port" 2>/dev/null | grep -q .; then
    echo "DYNAMIS: port $iso_port is taken by another program; the isolated engine needs it free (your own Ollama on"
    echo "         11434 is fine and is not touched)"; exit 1
  fi
  echo "DYNAMIS: isolated install: Ollama and the agent as sandboxed system services (isolation: $isolation_mode)"
  mkdir -p "$iso_root/bin"
  if [ "$(cat "$iso_root/ollama/.version" 2>/dev/null || true)" != "$OLLAMA_LINUX_VERSION" ]; then
    echo "DYNAMIS: downloading Ollama $OLLAMA_LINUX_VERSION (about 1.5 GB with its GPU libraries)"
    curl -fL --progress-bar "https://github.com/ollama/ollama/releases/download/$OLLAMA_LINUX_VERSION/ollama-linux-$olarch.tar.zst" -o "$tmp/ollama.tar.zst"
    if [ "$(sha256sum "$tmp/ollama.tar.zst" | cut -d' ' -f1)" != "$OLLAMA_LINUX_SHA256" ]; then
      echo "DYNAMIS: Ollama release checksum mismatch"; exit 1
    fi
    rm -rf "$iso_root/ollama.new"; mkdir -p "$iso_root/ollama.new"
    zstd -q -d "$tmp/ollama.tar.zst" -o "$tmp/ollama.tar"; rm -f "$tmp/ollama.tar.zst"
    tar -xf "$tmp/ollama.tar" -C "$iso_root/ollama.new"; rm -f "$tmp/ollama.tar"
    if [ ! -x "$iso_root/ollama.new/bin/ollama" ]; then echo "DYNAMIS: the Ollama archive did not contain bin/ollama"; exit 1; fi
    echo "$OLLAMA_LINUX_VERSION" > "$iso_root/ollama.new/.version"
    rm -rf "$iso_root/ollama"; mv "$iso_root/ollama.new" "$iso_root/ollama"
  fi
  echo "DYNAMIS: downloading the agent"
  fetch_agent "$iso_root/bin/dynamis-agent"
  chown -R root:root "$iso_root"; chmod -R go-w "$iso_root"
  # Placements need agent 0.2.2 or newer: before it, a named engine was tagged "custom" and refused them.
  agent_version=$("$iso_root/bin/dynamis-agent" -version 2>/dev/null | awk '{ print $2 }')
  case "$agent_version" in
    0.0.*|0.1.*|0.2.0|0.2.1)
      if [ "$iso_placements" = on ]; then
        echo "DYNAMIS: agent $agent_version cannot take placements with a named engine; placements stay off until 0.2.2"
        iso_placements=off
      fi ;;
  esac
  iso_write_units "$iso_units"
  systemctl daemon-reload
  systemctl enable --now dynamis-engine.service
  i=0
  until curl -fsS -m 2 "http://127.0.0.1:$iso_port/v1/models" >/dev/null 2>&1; do
    i=$((i+1)); if [ $i -ge 60 ]; then echo "DYNAMIS: the engine does not answer: journalctl -u dynamis-engine"; exit 1; fi; sleep 1
  done
  pick="${DYNAMIS_MODELS:-}"
  if [ -z "$pick" ]; then
    rec=qwen2.5:3b; if awk -v b="$budget" 'BEGIN { exit !(b + 0 >= 5) }'; then rec=qwen2.5:7b; fi
    pick=$(ask "Models to download into the isolated engine (separated by spaces)" "$rec")
  fi
  for tag in $(printf '%s' "$pick" | tr ',' ' '); do
    case "$tag" in *[!a-z0-9._:-]*) echo "DYNAMIS: skipping '$tag'"; continue ;; esac
    echo "DYNAMIS: downloading $tag"
    # HOME: the Ollama client keeps a key in ~/.ollama; root's own home stays untouched.
    HOME="$tmp" OLLAMA_HOST="127.0.0.1:$iso_port" "$iso_root/ollama/bin/ollama" pull "$tag" || echo "DYNAMIS: $tag did not download"
  done
  systemctl enable dynamis-agent.service >/dev/null 2>&1
  systemctl restart dynamis-agent.service
  i=0
  while [ ! -s /var/lib/private/dynamis/key ] && [ $i -lt 30 ]; do i=$((i+1)); sleep 1; done
  provider=$(DYNAMIS_HOME=/var/lib/private/dynamis "$iso_root/bin/dynamis-agent" -id 2>/dev/null || true)
  echo "DYNAMIS: isolated provider $provider is starting (journalctl -u dynamis-agent -f)."
  echo "DYNAMIS: its panel on 127.0.0.1:7842 (prints the address with this computer's token):"
  echo "  sudo DYNAMIS_HOME=/var/lib/private/dynamis DYNAMIS_PANEL_ADDR=127.0.0.1:7842 $iso_root/bin/dynamis-agent -panel"
  echo "DYNAMIS: it starts on probation; after three passed relay checks (about 45 minutes) it receives paid requests."
  if [ -z "$iso_wallet_arg" ]; then
    echo "DYNAMIS: to be paid, run the installer again with your payout wallet:"
    echo "  curl -fsSL $BASE/install.sh | sudo DYNAMIS_WALLET=0xYourBaseAddress DYNAMIS_YES=1 sh -s -- --isolated"
  fi
  echo "DYNAMIS: remove: curl -fsSL $BASE/install.sh | sudo sh -s -- --uninstall-isolated"
}

if [ -n "$uninstall_isolated" ]; then iso_uninstall; exit 0; fi
if [ -n "$isolated" ]; then iso_install; exit 0; fi

# --- 2. The model engine
engine_port() {
  for p in 11434 1234 8080; do
    if curl -fsS -m 2 "http://127.0.0.1:$p/v1/models" >/dev/null 2>&1; then echo "$p"; return 0; fi
  done
  return 0
}
find_ollama() {
  for c in "$(command -v ollama 2>/dev/null || true)" "$HOME/Applications/Ollama.app/Contents/Resources/ollama" \
           "/Applications/Ollama.app/Contents/Resources/ollama" "$HOME/.local/ollama/bin/ollama"; do
    if [ -n "$c" ] && [ -x "$c" ]; then echo "$c"; return 0; fi
  done
  return 0
}
wait_ollama() {
  i=0
  while [ $i -lt 60 ]; do
    [ "$(engine_port)" = 11434 ] && return 0
    i=$((i+1)); sleep 1
  done
  return 1
}

install_ollama_mac() {
  echo "DYNAMIS: downloading Ollama for macOS from ollama.com (about 200 MB)"
  curl -fL --progress-bar "https://ollama.com/download/Ollama-darwin.zip" -o "$tmp/Ollama-darwin.zip"
  (cd "$tmp" && ditto -x -k Ollama-darwin.zip .)
  app="$tmp/Ollama.app"
  if ! codesign --verify --deep --strict "$app" 2>/dev/null || ! spctl --assess --type execute "$app" 2>/dev/null; then
    echo "DYNAMIS: the downloaded Ollama.app is not signed and notarized as macOS expects; not installing it"
    return 1
  fi
  signer=$(codesign -dv "$app" 2>&1 | sed -n 's/^Authority=\(Developer ID Application.*\)/\1/p' | head -1)
  echo "DYNAMIS: signed: $signer"
  mkdir -p "$HOME/Applications"
  rm -rf "$HOME/Applications/Ollama.app"
  ditto "$app" "$HOME/Applications/Ollama.app"
  open -g "$HOME/Applications/Ollama.app"
}

install_ollama_linux() {
  if [ -z "$olarch" ]; then echo "DYNAMIS: no Ollama build for this processor"; return 1; fi
  # Ollama ships Linux as .tar.zst (the old .tgz answers 404 since late 2026).
  if ! command -v zstd >/dev/null 2>&1; then
    echo "DYNAMIS: unpacking Ollama needs zstd. Install it (Debian/Ubuntu: sudo apt install zstd; Fedora: sudo dnf install zstd)"
    echo "         and run this installer again, or follow https://docs.ollama.com/linux"
    return 1
  fi
  echo "DYNAMIS: downloading Ollama for Linux from ollama.com (about 1.5 GB with its GPU libraries)"
  mkdir -p "$HOME/.local/ollama"
  if ! curl -fL --progress-bar "https://github.com/ollama/ollama/releases/download/$OLLAMA_LINUX_VERSION/ollama-linux-$olarch.tar.zst" -o "$tmp/ollama.tar.zst"; then
    echo "DYNAMIS: the Ollama download failed"; return 1
  fi
  if [ "$(sha256sum "$tmp/ollama.tar.zst" | cut -d' ' -f1)" != "$OLLAMA_LINUX_SHA256" ]; then
    echo "DYNAMIS: Ollama release checksum mismatch"; return 1
  fi
  if ! zstd -d "$tmp/ollama.tar.zst" -o "$tmp/ollama.tar" || ! tar -xf "$tmp/ollama.tar" -C "$HOME/.local/ollama"; then
    echo "DYNAMIS: could not unpack Ollama"; return 1
  fi
  rm -f "$tmp/ollama.tar"
  rm -f "$tmp/ollama.tar.zst"
  if [ ! -x "$HOME/.local/ollama/bin/ollama" ]; then echo "DYNAMIS: the Ollama archive did not contain bin/ollama"; return 1; fi
  unit="$HOME/.config/systemd/user/ollama.service"
  mkdir -p "$(dirname "$unit")"
  cat > "$unit" <<EOF
[Unit]
Description=Ollama for DYNAMIS (this user only, loopback only)
[Service]
ExecStart=$HOME/.local/ollama/bin/ollama serve
Environment=OLLAMA_HOST=127.0.0.1:11434
# Keep a model loaded 30 minutes after a request: Ollama's 5-minute default makes the next buyer wait for a reload.
Environment=OLLAMA_KEEP_ALIVE=30m
Restart=always
RestartSec=5
[Install]
WantedBy=default.target
EOF
  systemctl --user daemon-reload
  systemctl --user enable --now ollama.service
}

case "${OLLAMA_HOST:-}" in
  ""|127.0.0.1*|localhost*|http://127.0.0.1*|http://localhost*) ;;
  *) echo "DYNAMIS: OLLAMA_HOST is '$OLLAMA_HOST'. The agent refuses to serve an engine reachable from the network; remove that setting." ;;
esac

port=$(engine_port)
ollama=$(find_ollama)
if [ -z "$port" ] && [ -z "$ollama" ] && [ "${DYNAMIS_ENGINE:-}" != skip ]; then
  echo "DYNAMIS: no model engine on this computer. Ollama (free, MIT license) runs the models."
  if yes_to "$(ask 'Install Ollama now? (y/n)' y)"; then
    if [ "$os" = Darwin ]; then install_ollama_mac || true; else install_ollama_linux || true; fi
    ollama=$(find_ollama)
    if [ -n "$ollama" ]; then wait_ollama || echo "DYNAMIS: Ollama is installed but does not answer yet; the agent keeps checking."; fi
  fi
elif [ -n "$ollama" ] && [ -z "$port" ]; then
  if [ "$os" = Darwin ]; then
    if [ -d "$HOME/Applications/Ollama.app" ]; then open -g "$HOME/Applications/Ollama.app"; elif [ -d /Applications/Ollama.app ]; then open -g /Applications/Ollama.app; fi
  else
    systemctl --user start ollama.service 2>/dev/null || true
  fi
  wait_ollama || true
fi
port=$(engine_port)

# --- 3. Models that fit
# Sizes are Ollama's 4-bit downloads. "fits" = the weights plus the context fit in the memory available for models.
catalogue="qwen2.5:1.5b|1.0|tiny and fast: sorting, short answers
llama3.2:3b|2.0|small: chat, summaries
qwen2.5:3b|1.9|small, can call functions
qwen2.5:7b|4.7|good all-round, calls functions (agents such as ARGUS)
llama3.1:8b|4.9|good all-round, calls functions
qwen2.5-coder:7b|4.7|code
mistral-nemo:12b|7.1|stronger, long context
qwen2.5:14b|9.0|stronger, calls functions
qwen2.5:32b|20.0|strong; needs a big GPU or 48 GB on a Mac"

if [ "$port" = 11434 ] && [ -n "$ollama" ]; then
  recommended=$(printf '%s\n' "$catalogue" | awk -F'|' -v b="$budget" '$1 ~ /^qwen2\.5:/ && $2 + 0 <= b + 0 { n = NR } END { print (n ? n : 1) }')
  if [ -n "${DYNAMIS_MODELS:-}" ]; then
    pick="$DYNAMIS_MODELS"
  else
    echo ""
    echo "DYNAMIS: models for this computer"
    have=$(curl -fsS -m 5 http://127.0.0.1:11434/api/tags 2>/dev/null || true)
    printf '%s\n' "$catalogue" | awk -F'|' -v b="$budget" -v r="$recommended" -v have="$have" '{
      state = ($2 + 0 <= b + 0) ? "fits" : (($2 + 0 <= b + 4) ? "partly on the processor, slower" : "too big")
      got = (index(have, "\"" $1 "\"") || index(have, "\"" $1 ":latest\"")) ? " (already here)" : ""
      printf "  %s%2d. %-18s %5s GB  %s; %s%s\n", (NR == r ? "*" : " "), NR, $1, $2, state, $3, got }'
    answer=$(ask "Numbers to download, separated by spaces or commas (0 = none). * = recommended" "$recommended")
    pick=""
    for n in $(printf '%s' "$answer" | tr ',' ' '); do
      case "$n" in *[!0-9]*|"") continue ;; esac
      tag=$(printf '%s\n' "$catalogue" | awk -F'|' -v n="$n" 'NR == n + 0 { print $1 }')
      if [ -n "$tag" ]; then pick="$pick $tag"; fi
    done
    if yes_to "$(ask 'Also the embeddings model nomic-embed-text (0.3 GB, for search)? (y/n)' y)"; then pick="$pick nomic-embed-text"; fi
  fi
  for tag in $(printf '%s' "$pick" | tr ',' ' '); do
    case "$tag" in *[!a-z0-9._:-]*) echo "DYNAMIS: skipping '$tag'"; continue ;; esac
    echo "DYNAMIS: downloading $tag"
    "$ollama" pull "$tag" || echo "DYNAMIS: $tag did not download"
  done
elif [ "$port" = 1234 ]; then
  echo "DYNAMIS: LM Studio is running. Load in it the models you want to share: the agent serves only loaded models."
elif [ -z "$port" ]; then
  echo "DYNAMIS: no engine yet. Later: install Ollama (https://ollama.com/download), then: ollama pull qwen2.5:7b . The agent waits for it."
fi

# --- 4. The agent
echo "DYNAMIS: downloading the agent"
fetch_agent "$bin/dynamis-agent"

# --- 5. Prepare the public pilot identity
case "$BASE" in
  https://*) relay="wss://${BASE#https://}/v1/tunnel" ;;
  *) echo "DYNAMIS: the installer requires an HTTPS relay"; exit 1 ;;
esac
"$bin/dynamis-agent" -set -server "$relay"
provider=$("$bin/dynamis-agent" -id)
echo "DYNAMIS: provider ID $provider. The agent connects by itself and starts on probation: after three passed relay checks (about 45 minutes) it receives paid requests. Set your payout wallet with: dynamis-agent -set -wallet 0xYourBaseAddress (then restart the agent). Earnings: https://dynamis.modelmarket.dev/earnings"

# --- 6. Start at login
if [ "$os" = Darwin ]; then
  profile="$home/agent.sb"
  # The sandbox: the agent may read the system, write only ~/.dynamis, talk only to 127.0.0.1 (the engine) and port
  # 443 (the DYNAMIS server) and DNS; it may run sysctl/ioreg for GPU numbers and nothing else.
  cat > "$profile" <<EOF
(version 1)
(deny default)
(allow file-read*)
(allow file-write* (subpath "$home") (literal "/dev/null"))
(allow process-fork)
(allow process-exec (literal "$bin/dynamis-agent") (literal "/usr/sbin/sysctl") (literal "/usr/sbin/ioreg"))
(allow network-outbound (remote ip "localhost:*") (remote tcp "*:443") (remote udp "*:53") (remote tcp "*:53") (literal "/private/var/run/mDNSResponder"))
(allow network-bind (local ip "localhost:7841"))
(allow network-inbound (local ip "localhost:7841"))
(allow system-socket)
(allow mach-lookup)
(allow sysctl-read)
(allow iokit-open)
(allow signal (target self))
EOF
  plist="$HOME/Library/LaunchAgents/dev.modelmarket.dynamis.agent.plist"
  mkdir -p "$HOME/Library/LaunchAgents"
  cat > "$plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>dev.modelmarket.dynamis.agent</string>
  <key>ProgramArguments</key><array><string>/usr/bin/sandbox-exec</string><string>-f</string><string>$profile</string><string>$bin/dynamis-agent</string></array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ProcessType</key><string>Background</string>
  <key>StandardOutPath</key><string>/dev/null</string>
  <key>StandardErrorPath</key><string>/dev/null</string>
</dict></plist>
EOF
  mac_unload dev.modelmarket.dynamis.agent || true
  pkill -f "$bin/dynamis-agent" >/dev/null 2>&1 || true
  mac_load dev.modelmarket.dynamis.agent "$plist" || exit 1
else
  unit="$HOME/.config/systemd/user/dynamis-agent.service"
  mkdir -p "$(dirname "$unit")"
  cat > "$unit" <<EOF
[Unit]
Description=DYNAMIS provider agent
After=network-online.target
[Service]
ExecStart=$bin/dynamis-agent
Restart=always
RestartSec=10
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=read-only
ReadWritePaths=$home
PrivateTmp=true
[Install]
WantedBy=default.target
EOF
  systemctl --user daemon-reload
  systemctl --user enable dynamis-agent.service >/dev/null 2>&1
  systemctl --user restart dynamis-agent.service
  # Keep running after logout on a server: allowed for one's own user on most systems.
  loginctl enable-linger "$(id -un)" >/dev/null 2>&1 || true
fi

i=0
url=""
while [ $i -lt 25 ]; do
  if curl -fsS -m 3 "$BASE/v1/providers/$provider" >/dev/null 2>&1; then
    url="$BASE/p/$provider/"
    break
  fi
  i=$((i+1)); sleep 1
done
if [ -n "$url" ]; then
  echo "DYNAMIS: online at $url"
else
  echo "DYNAMIS: installed. Check the engine and relay approval for $provider in the local panel."
fi
echo "DYNAMIS: everyone online: $BASE/   log: $home/agent.log"

# --- 7. The panel
app="$HOME/Applications/Dynamis Provider.app"
if [ "$os" = Darwin ] && [ ! -d "$app" ] && curl -fsS -m 10 -o "$tmp/panel.zip" "$BASE/download/dynamis-provider-macos.zip" 2>/dev/null; then
  pwant=$(awk '$2=="dynamis-provider-macos.zip" {print $1}' "$tmp/SHA256SUMS")
  phave=$(shasum -a 256 "$tmp/panel.zip" | cut -d' ' -f1)
  if [ -n "$pwant" ] && [ "$pwant" = "$phave" ]; then
    mkdir -p "$HOME/Applications" && ditto -x -k "$tmp/panel.zip" "$HOME/Applications/"
  fi
fi
if has_screen; then
  if yes_to "$(ask 'Open the DYNAMIS panel now? (y/n)' y)"; then
    if [ "$os" = Darwin ] && [ -d "$app" ]; then open "$app"; else "$bin/dynamis-agent" -panel || true; fi
  fi
else
  echo "DYNAMIS: this computer has no screen. The panel runs here on 127.0.0.1:7841; from your own computer:"
  echo "  ssh -N -L 7841:127.0.0.1:7841 $(id -un)@$(hostname)"
  echo "  then open the link that this prints here:  $bin/dynamis-agent -panel"
fi
echo "DYNAMIS: commands: $bin/dynamis-agent -status | -pause | -resume | -panel"
echo "DYNAMIS: to stop and uninstall, follow $BASE/share."
