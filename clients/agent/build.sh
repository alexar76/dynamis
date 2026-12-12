#!/bin/sh
# Build the release binaries and sign their manifest with the offline release key.
set -eu
cd "$(dirname "$0")"
: "${DYNAMIS_RELEASE_KEY:?path to the local release signing key}"
dist="${DYNAMIS_DIST:-dist}"
mkdir -p "$dist"
build() { CGO_ENABLED=0 GOOS=$1 GOARCH=$2 go build -trimpath -ldflags "-s -w $3" -o "$dist/$4" .; }
build darwin arm64 "" dynamis-agent-darwin-arm64
build darwin amd64 "" dynamis-agent-darwin-amd64
build linux amd64 "" dynamis-agent-linux-amd64
build windows amd64 "-H=windowsgui" dynamis-agent-windows-amd64.exe

# Include the bootstrap scripts so they can be verified before running them.
cp ../../server/dynamis_server/web/install.ps1 ../../server/dynamis_server/web/install.sh "$dist/"

# Only sign a panel zip explicitly provided for this release.
if [ -n "${DYNAMIS_MACOS_PANEL_ZIP:-}" ]; then
  cp "$DYNAMIS_MACOS_PANEL_ZIP" "$dist/dynamis-provider-macos.zip"
fi
(
  cd "$dist"
  set -- dynamis-agent-darwin-arm64 dynamis-agent-darwin-amd64 dynamis-agent-linux-amd64 dynamis-agent-windows-amd64.exe install.ps1 install.sh
  if [ -n "${DYNAMIS_MACOS_PANEL_ZIP:-}" ]; then set -- "$@" dynamis-provider-macos.zip; fi
  shasum -a 256 "$@" > SHA256SUMS
)
openssl dgst -sha256 -sign "$DYNAMIS_RELEASE_KEY" -out "$dist/SHA256SUMS.sig" "$dist/SHA256SUMS"
openssl dgst -sha256 -verify release-public.pem -signature "$dist/SHA256SUMS.sig" "$dist/SHA256SUMS"
cat "$dist/SHA256SUMS"
