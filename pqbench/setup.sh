#!/usr/bin/env bash
# Prepare a pqbench work directory: fetch gno at a pinned commit, apply the
# measurement patches, add the harness as misc/pqbench, build the binaries.
#
#   pqbench/setup.sh <workdir>
#
# Result:
#   <workdir>/gno                  gno source at GNO_COMMIT, patched
#   <workdir>/bin/{gnoland,pqbench,gnokms}
#   <workdir>/env.sh               exports GNOLAND, PQBENCH, GNOKMS, GNO_REPO_PATH
#
# Environment:
#   GNO_COMMIT  full commit to build (default: head of gnolang/gno#6574 used
#               for the published numbers). The patches target that commit;
#               every rebase of the draft PR can break them.
#   GNO_REMOTE  repository to fetch from (default: https://github.com/gnolang/gno.git)
#   GO_BUILD_P  parallel compile jobs (default 2, keeps memory use low)
#
# Builds are memory hungry: run the script under a cap, for example
#   systemd-run --user --scope -p MemoryMax=4G -p MemorySwapMax=0 -- pqbench/setup.sh /path/to/work
set -euo pipefail

GNO_COMMIT=${GNO_COMMIT:-c45cd55e25b436a988a4d3a8fd7f01b8f1ed6be1}
GNO_REMOTE=${GNO_REMOTE:-https://github.com/gnolang/gno.git}
GO_BUILD_P=${GO_BUILD_P:-2}

die() { echo "setup.sh: $*" >&2; exit 1; }

[ $# -eq 1 ] || die "usage: setup.sh <workdir>"
for tool in git go; do
  command -v "$tool" >/dev/null || die "$tool not found in PATH"
done

HERE=$(cd "$(dirname "$0")" && pwd)
WORK=$(mkdir -p "$1" && cd "$1" && pwd)
GNO=$WORK/gno
BIN=$WORK/bin

if [ -e "$GNO" ]; then
  die "$GNO already exists; use an empty work directory"
fi

echo "==> fetching gno $GNO_COMMIT from $GNO_REMOTE"
git init -q "$GNO"
git -C "$GNO" remote add origin "$GNO_REMOTE"
git -C "$GNO" fetch -q --depth 1 origin "$GNO_COMMIT" \
  || die "cannot fetch $GNO_COMMIT (GNO_COMMIT must be a full 40-character commit id)"
git -C "$GNO" checkout -q --detach FETCH_HEAD

echo "==> applying measurement patches"
for p in "$HERE"/harness/patches/*.patch; do
  if ! git -C "$GNO" apply --check "$p" 2>/dev/null; then
    git -C "$GNO" apply --check "$p" || true
    die "$(basename "$p") does not apply on $GNO_COMMIT. The patches target the default GNO_COMMIT; a rebase of gnolang/gno#6574 can move the patched lines."
  fi
  git -C "$GNO" apply "$p"
  echo "    $(basename "$p")"
done

echo "==> adding the harness as misc/pqbench"
mkdir -p "$GNO/misc/pqbench"
cp "$HERE"/harness/*.go "$HERE"/harness/*.sh "$GNO/misc/pqbench/"
chmod +x "$GNO"/misc/pqbench/*.sh

echo "==> building gnoland, pqbench and gnokms"
mkdir -p "$BIN"
(cd "$GNO" && go build -p "$GO_BUILD_P" -o "$BIN/gnoland" ./gno.land/cmd/gnoland) \
  || die "gnoland does not build on $GNO_COMMIT"
(cd "$GNO" && go build -p "$GO_BUILD_P" -o "$BIN/pqbench" ./misc/pqbench) \
  || die "pqbench does not build on $GNO_COMMIT; the harness follows the crypto API of the default GNO_COMMIT"
(cd "$GNO/contribs/gnokms" && go build -p "$GO_BUILD_P" -o "$BIN/gnokms" .) \
  || die "gnokms does not build on $GNO_COMMIT"

{
  printf 'export GNOLAND=%q\n' "$BIN/gnoland"
  printf 'export PQBENCH=%q\n' "$BIN/pqbench"
  printf 'export GNOKMS=%q\n' "$BIN/gnokms"
  printf 'export GNO_REPO_PATH=%q\n' "$GNO"
} >"$WORK/env.sh"

echo "==> done: gno $(git -C "$GNO" rev-parse --short HEAD) + patches"
echo "    source $WORK/env.sh, then run the harness from $GNO (see pqbench/README.md)"
