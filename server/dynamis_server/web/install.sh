#!/bin/sh
# DYNAMIS provider agent: install for this user on macOS or Linux, no root.
#   Download and inspect: https://dynamis.modelmarket.dev/share
# 1. Finds the GPU and its memory (Apple Silicon: the share of memory macOS lends the GPU; Linux: nvidia-smi).
# 2. If no model engine runs here, offers to install Ollama for this user:
#      macOS: Ollama.app from ollama.com into ~/Applications, run only if Gatekeeper and codesign accept it;
#      Linux: Ollama's release archive into ~/.local/ollama, served by a systemd --user unit on 127.0.0.1.
# 3. Offers models that fit and downloads the ones you pick.
# 4. Downloads the agent, checks its SHA-256, puts it in ~/.dynamis/bin.
# 5. Shows the public identity for relay approval.
# 6. Starts the agent at login (macOS: launchd inside a sandbox profile; Linux: systemd --user).
# 7. Offers to open the panel (macOS: the Dynamis Provider app; otherwise the agent's web panel on 127.0.0.1,
#    and on a computer without a screen, how to reach it over SSH).
# Unattended: DYNAMIS_YES=1 takes every default; DYNAMIS_MODELS="qwen2.5:7b nomic-embed-text"
set -eu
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
home="$HOME/.dynamis"; bin="$home/bin"; mkdir -p "$bin"; chmod 700 "$home"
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
  if ! curl -fL --progress-bar "https://github.com/ollama/ollama/releases/download/v0.40.21/ollama-linux-$olarch.tar.zst" -o "$tmp/ollama.tar.zst"; then
    echo "DYNAMIS: the Ollama download failed"; return 1
  fi
  if [ "$(sha256sum "$tmp/ollama.tar.zst" | cut -d' ' -f1)" != "cd138f8e33433ad7d5c227859e7dc04f6333e69fb1ad1729da5d972602064d7b" ]; then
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
install -m 755 "$tmp/$f" "$bin/dynamis-agent"

# --- 5. Prepare the public pilot identity
case "$BASE" in
  https://*) relay="wss://${BASE#https://}/v1/tunnel" ;;
  *) echo "DYNAMIS: the installer requires an HTTPS relay"; exit 1 ;;
esac
"$bin/dynamis-agent" -set -server "$relay"
provider=$("$bin/dynamis-agent" -id)
echo "DYNAMIS: provider ID $provider. To join the pilot, email this ID to qwezzy721@gmail.com with the subject 'DYNAMIS provider'. The agent connects by itself once the ID is approved."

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
  launchctl bootout "gui/$(id -u)" "$plist" >/dev/null 2>&1 || true
  pkill -f "$bin/dynamis-agent" >/dev/null 2>&1 || true
  launchctl bootstrap "gui/$(id -u)" "$plist"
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
