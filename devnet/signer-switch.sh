#!/usr/bin/env bash
# Move the `validator` node's consensus signing between tmkms and gnokms on a
# RUNNING devnet chain, with the same key (same address, no on-chain change).
# This is the rehearsal of the production tmkms -> gnokms switch.
#
#   ./signer-switch.sh gnokms   # tmkms -> gnokms (Unix socket)
#   ./signer-switch.sh tmkms    # gnokms -> tmkms (rollback)
#
# Double-sign safety, in this order:
#   1. stop BOTH signers and the node first;
#   2. carry the last signed height/round across: tmkms keeps it in
#      consensus_state.json, gnokms keeps none (the node does, in
#      priv_validator_state.json, which tmkms mode leaves stale);
#   3. the node talks to one signer only (gnoland refuses tmkms_listener and
#      remote_signer together).
# The copied state uses the highest step at that height/round, so the node
# never signs that height/round again. Step encodings differ: tmkms counts
# 0 propose / 1 prevote / 2 precommit, gnoland 1 / 2 / 3.
#
# Needs: the gnokms keybase made by 'make gnokms-import', jq.
set -euo pipefail
cd "$(dirname "$0")"

target="${1:-}"
case "$target" in gnokms | tmkms) ;; *)
  echo "usage: $0 gnokms|tmkms" >&2
  exit 2
  ;;
esac

export COMPOSE_PROJECT_NAME="${COMPOSE_PROJECT_NAME:-gnoland-test}"
node_state=validator/gnoland-data/secrets/priv_validator_state.json
kms_state=tmkms/validator/secrets/consensus_state.json
have="$(cat .signer-mode 2>/dev/null || true)"

die() { echo "❌ $*" >&2; exit 1; }

[ "$have" != "$target" ] || die "the chain already signs with $target"
if [ "$target" = gnokms ]; then
  [ "$have" = tmkms ] || die "switch to gnokms from tmkms only (this chain: ${have:-unknown})"
  [ -d gnokms/validator/keybase/data ] || die "no gnokms keybase: run 'make gnokms-import' first"
  [ -s gnokms/validator/password ] || die "no gnokms/validator/password: run 'make gnokms-import' first"
else
  [ "$have" = gnokms ] || die "switch to tmkms from gnokms only (this chain: ${have:-unknown})"
fi

ts() { date +%H:%M:%S; }
backup="incidents/signer-switch-$(date +%Y%m%d-%H%M%S)"
mkdir -p "$backup"

echo "$(ts) stopping both signers and the validator"
docker compose --profile tmkms --profile gnokms stop tmkms gnokms validator
cp -p "$node_state" "$backup/" 2>/dev/null || true
cp -p "$kms_state" "$backup/" 2>/dev/null || true
echo "    state backups in $backup/"

if [ "$target" = gnokms ]; then
  [ -s "$kms_state" ] || die "no $kms_state: tmkms never signed, nothing to carry"
  jq --slurpfile t "$kms_state" -n \
    '{height: $t[0].height, round: ($t[0].round | tostring), step: 3}' >"$node_state.tmp"
  mv "$node_state.tmp" "$node_state"
  chmod 600 "$node_state"
  echo "    node state <- tmkms: $(jq -c . "$node_state")"
  rm -f gnokms/run/gnokms.sock
  GNOKMS_SERVER_ADDR=unix:///run/gnokms/gnokms.sock TMKMS_LISTEN_ADDR='' \
    docker compose --profile gnokms up -d --no-deps gnokms validator
else
  jq --slurpfile n "$node_state" -n \
    '{height: $n[0].height, round: ($n[0].round | tostring), step: 2, block_id: null}' >"$kms_state.tmp"
  mv "$kms_state.tmp" "$kms_state"
  chmod 600 "$kms_state"
  echo "    tmkms state <- node: $(jq -c . "$kms_state")"
  TMKMS_LISTEN_ADDR=unix:///run/gnoland/privval.sock GNOKMS_SERVER_ADDR='' \
    docker compose --profile tmkms up -d --no-deps tmkms validator
fi
echo "$target" >.signer-mode
echo "$(ts) validator now signs with $target. Check: make status, then the signer logs."
