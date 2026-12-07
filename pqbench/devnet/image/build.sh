#!/usr/bin/env bash
# Build the pqbench devnet images from the gno tree prepared by setup.sh,
# without compiling inside Docker: static binaries are built on the host, then
# copied into alpine images with the layout of gno's Dockerfile targets.
# Local tags only: gno-validator:pqbench, gno-gnokey:pqbench, gno-contribs:pqbench.
#
#   GNO_REPO_PATH=<workdir>/gno ./image/build.sh
#
# Run it under a memory cap, for example
#   systemd-run --user --scope -p MemoryMax=4G -p MemorySwapMax=0 -- ./image/build.sh
set -euo pipefail
: "${GNO_REPO_PATH:?set GNO_REPO_PATH to the gno tree prepared by setup.sh}"
GNO=$GNO_REPO_PATH
HERE=$(cd "$(dirname "$0")" && pwd)
[ -f "$HERE/../bootstrap.sh" ] || { echo "run build.sh from a directory made by prepare.sh" >&2; exit 1; }
CTX=$HERE/ctx
rm -rf "$CTX" && mkdir -p "$CTX/bin"

(
  cd "$GNO"
  CGO_ENABLED=0 go build -p "${GO_BUILD_P:-2}" -o "$CTX/bin/gnoland" ./gno.land/cmd/gnoland
  CGO_ENABLED=0 go build -p "${GO_BUILD_P:-2}" -o "$CTX/bin/gnokey" ./gno.land/cmd/gnokey
  cd contribs/gnogenesis
  CGO_ENABLED=0 go build -p "${GO_BUILD_P:-2}" -o "$CTX/bin/gnogenesis" .
)

mkdir -p "$CTX/gnoroot/gnovm/tests" "$CTX/gnoroot/gno.land/genesis"
cp -r "$GNO/examples" "$CTX/gnoroot/examples"
cp -r "$GNO/gnovm/stdlibs" "$CTX/gnoroot/gnovm/stdlibs"
cp -r "$GNO/gnovm/tests/stdlibs" "$CTX/gnoroot/gnovm/tests/stdlibs"
cp "$GNO/gno.land/genesis/genesis_txs.jsonl" "$GNO/gno.land/genesis/genesis_balances.txt" \
  "$CTX/gnoroot/gno.land/genesis/"
cp "$HERE/Dockerfile" "$CTX/"

docker build --target gnoland -t gno-validator:pqbench "$CTX"
docker build --target gnokey -t gno-gnokey:pqbench "$CTX"
docker build --target gnocontribs -t gno-contribs:pqbench "$CTX"
echo "built from $(git -C "$GNO" rev-parse --short HEAD) ($(git -C "$GNO" diff --stat | tail -1))"
