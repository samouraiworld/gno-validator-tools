#!/usr/bin/env bash
# Move the `validator` node's consensus signing between tmkms and gnokms on a
# RUNNING devnet chain, with the same key (same address, no on-chain change).
# This is the rehearsal of the production tmkms -> gnokms switch.
#
#   ./signer-switch.sh gnokms   # tmkms -> gnokms (Unix socket)
#   ./signer-switch.sh tmkms    # gnokms -> tmkms (rollback)
#
# Double-sign safety, in this order:
#   1. stop BOTH signers and the node first, and check nothing still runs;
#   2. carry the last signed height/round across: tmkms keeps it in
#      consensus_state.json, gnokms keeps none (the node does, in
#      priv_validator_state.json, which tmkms mode leaves stale). Never move
#      a state backwards: keep the destination state when it is ahead;
#   3. the node talks to one signer only (gnoland refuses tmkms_listener and
#      remote_signer together).
# The written state blocks any new signature at the carried height/round:
#   - gnoland: step 3 (precommit) with no sign bytes refuses every step there;
#   - tmkms: step 2 (precommit) with a placeholder block_id that matches no
#     real block, so both a block vote and a nil vote there count as a double
#     sign. (block_id null would let a nil precommit through.)
# Step encodings differ: tmkms counts 0 propose / 1 prevote / 2 precommit,
# gnoland 1 / 2 / 3.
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

# Same project as the Makefile and docker-compose.yml: an override would make
# 'stop' miss the running containers.
export COMPOSE_PROJECT_NAME=gnoland-test
node_state=validator/gnoland-data/secrets/priv_validator_state.json
kms_state=tmkms/validator/secrets/consensus_state.json
have="$(cat .signer-mode 2>/dev/null || true)"

die() { echo "❌ $*" >&2; exit 1; }

[ "$have" != "$target" ] || die "the chain already signs with $target"
if [ "$target" = gnokms ]; then
  [ "$have" = tmkms ] || die "switch to gnokms from tmkms only (this chain: ${have:-unknown})"
  [ -d gnokms/validator/keybase/data ] || die "no gnokms keybase: run 'make gnokms-import' first"
  [ -s gnokms/validator/password ] || die "no gnokms/validator/password: run 'make gnokms-import' first"
  [ -s "$kms_state" ] || die "no $kms_state: tmkms never signed, nothing to carry"
else
  [ "$have" = gnokms ] || die "switch to tmkms from gnokms only (this chain: ${have:-unknown})"
  [ -s "$node_state" ] || die "no $node_state: nothing to carry"
fi

ts() { date +%H:%M:%S; }
backup="incidents/signer-switch-$(date +%Y%m%d-%H%M%S)"
mkdir -p "$backup"

# hr FILE: "height round" as numbers (0 0 when the file is missing or empty).
# Fails on a file it cannot parse, so no state is ever written from garbage.
hr() {
  local out
  if [ ! -s "$1" ]; then echo "0 0"; return 0; fi
  out="$(jq -r '"\(.height|tonumber) \(.round|tonumber)"' "$1" 2>/dev/null)" || return 1
  [[ "$out" =~ ^[0-9]+\ [0-9]+$ ]] || return 1
  echo "$out"
}

# Parse both state files before stopping anything: a malformed file aborts here.
hr "$node_state" >/dev/null || die "cannot read height/round from $node_state"
hr "$kms_state" >/dev/null || die "cannot read height/round from $kms_state"

# From here the chain is in neither mode: 'make up' and autoheal refuse to run
# until this script writes the new mode at the end. Set before anything stops,
# so nothing can start a signer behind our back. If the script stops half-way,
# check both state files and the backups, then write the mode by hand.
echo "switching-to-$target" >.signer-mode

# none_running: true only when compose answers and lists no running container.
none_running() {
  local out
  out="$(docker compose --profile tmkms --profile gnokms ps -q --status running tmkms gnokms validator)" || return 1
  [ -z "$out" ]
}

echo "$(ts) stopping both signers and the validator"
docker compose --profile tmkms --profile gnokms stop tmkms gnokms validator
none_running || die "a signer or the validator still runs (or compose failed): not touching any state"
cp -p "$node_state" "$backup/" 2>/dev/null || true
cp -p "$kms_state" "$backup/" 2>/dev/null || true
echo "    state backups in $backup/"


# put_state TMP DEST: flush TMP, rename it to DEST, flush the directory, and
# read DEST back, so a crash cannot bring back the old (behind) state.
put_state() {
  chmod 600 "$1"
  sync "$1"
  mv "$1" "$2"
  sync "$(dirname "$2")"
  hr "$2" >/dev/null || die "state written to $2 does not read back"
}

# ahead H1 R1 H2 R2: true when (H1,R1) > (H2,R2).
ahead() { [ "$1" -gt "$3" ] || { [ "$1" -eq "$3" ] && [ "$2" -gt "$4" ]; }; }

# Read again now that everything is stopped (the files may have moved on).
nhr="$(hr "$node_state")" || die "cannot read height/round from $node_state"
khr="$(hr "$kms_state")" || die "cannot read height/round from $kms_state"
read -r nh nr <<<"$nhr"
read -r kh kr <<<"$khr"
none_running || die "a signer or the validator started again: not touching any state"

if [ "$target" = gnokms ]; then
  if ahead "$nh" "$nr" "$kh" "$kr"; then
    echo "    node state ($nh/$nr) is ahead of tmkms ($kh/$kr): kept as is"
  else
    jq -n --arg h "$kh" --arg r "$kr" '{height: $h, round: $r, step: 3}' >"$node_state.tmp"
    put_state "$node_state.tmp" "$node_state"
    echo "    node state <- tmkms: $(jq -c . "$node_state")"
  fi
  rm -f gnokms/run/gnokms.sock
  GNOKMS_SERVER_ADDR=unix:///run/gnokms/gnokms.sock TMKMS_LISTEN_ADDR='' \
    docker compose --profile gnokms up -d --no-deps gnokms validator
else
  if ahead "$kh" "$kr" "$nh" "$nr"; then
    echo "    tmkms state ($kh/$kr) is ahead of the node ($nh/$nr): kept as is"
  else
    placeholder=FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF
    jq -cn --arg h "$nh" --arg r "$nr" --arg p "$placeholder" \
      '{height: $h, round: $r, step: 2, block_id: {hash: $p, parts: {total: 1, hash: $p}}}' >"$kms_state.tmp"
    put_state "$kms_state.tmp" "$kms_state"
    echo "    tmkms state <- node: $(jq -c . "$kms_state")"
  fi
  TMKMS_LISTEN_ADDR=unix:///run/gnoland/privval.sock GNOKMS_SERVER_ADDR='' \
    docker compose --profile tmkms up -d --no-deps tmkms validator
fi
echo "$target" >.signer-mode
echo "$(ts) validator now signs with $target. Check: make status, then the signer logs."
