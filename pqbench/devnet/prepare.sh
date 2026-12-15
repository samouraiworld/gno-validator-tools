#!/usr/bin/env bash
# Make a pqbench devnet: copy this repository's devnet/ into <dir>, apply
# devnet.patch (4 genesis validators registered as valopers, composite key
# option, local signing, optional commit timeout) and add the pqbench files.
# devnet/ itself is never modified.
#
#   pqbench/devnet/prepare.sh <dir>
#
# <dir> must not exist yet and must be outside this repository (it will hold
# private keys). Then, from <dir> (see pqbench/README.md):
#   GNO_REPO_PATH=<workdir>/gno ./image/build.sh
#   SCHEME=ed25519mldsa65 ./bootstrap.sh
#   docker compose up -d
set -euo pipefail

die() { echo "prepare.sh: $*" >&2; exit 1; }

[ $# -eq 1 ] || die "usage: prepare.sh <dir>"
HERE=$(cd "$(dirname "$0")" && pwd)
ROOT=$(cd "$HERE/../.." && pwd -P)
DEST=$1
[ -e "$DEST" ] && die "$DEST already exists"
command -v patch >/dev/null || die "patch not found in PATH"

mkdir -p "$DEST"
DEST=$(cd "$DEST" && pwd -P)
case "$DEST/" in
  "$ROOT/"*) rmdir "$DEST"; die "$DEST is inside $ROOT; pick a directory outside the repository" ;;
esac

# devnet/ as committed in HEAD: never local edits, nor the keys, genesis or
# chain data of a devnet that already ran in this checkout.
git -C "$ROOT" rev-parse --verify -q HEAD >/dev/null \
  || die "$ROOT is not a git checkout; cannot tell committed devnet files from generated ones"
git -C "$ROOT" archive HEAD devnet | tar -C "$DEST" -xf - --strip-components=1

# No fuzz: if devnet/ changed under the patched lines, stop instead of guessing.
if ! patch -d "$DEST" -p1 -F 0 --dry-run -s -f <"$HERE/devnet.patch" >/dev/null; then
  die "devnet.patch does not apply on this devnet/; regenerate it against the current devnet/ (last made after the ed25519 validator key pin for gno v1.9.0)"
fi
patch -d "$DEST" -p1 -F 0 -s -f --no-backup-if-mismatch <"$HERE/devnet.patch"

# Drop what does not apply to this stack: the Makefile and these scripts act on
# the regular devnet's Compose project, snapshotter or tmkms.
(cd "$DEST" && rm -rf Makefile README.md SNAPSHOT-RESTORE.md autoheal.sh check-stuck.sh \
  config.devnet.yaml.example reinit-chain.sh restore.sh snapshot.sh systemd tmkms)

cp "$HERE/docker-compose.yml" "$DEST/docker-compose.yml"
mkdir -p "$DEST/image"
cp "$HERE/image/Dockerfile" "$HERE/image/build.sh" "$DEST/image/"
cp "$HERE/measure.sh" "$HERE/rotate.sh" "$HERE/signbench.sh" "$HERE/sign-stats.py" "$DEST/"
chmod +x "$DEST"/*.sh "$DEST/image/build.sh"

echo "pqbench devnet ready in $DEST"
