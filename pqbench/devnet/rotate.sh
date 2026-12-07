#!/usr/bin/env bash
# Live re-key rehearsal: move validator <i> (1..4) from its ed25519 consensus
# key to a composite ed25519 + ML-DSA-65 key.
#   PQBENCH=<workdir>/bin/pqbench ./rotate.sh <i> [measure-outdir]
# The new key is rekey/<name>.priv_validator_key.json (name: $KEY, default v<i>);
# it is generated with `pqbench valkey` when missing.
# Order: (1) operator tx valopers.UpdateSigningKey, (2) wait until the new key
# is in the validator set, (3) stop the node, swap the key file, reset the sign
# state, (4) start the node, (5) check the new key signs.
# RESUME_AT_SWAP=1 skips steps 1-2; RESUME_AT_START=1 skips steps 1-3.
set -euo pipefail
cd "$(dirname "$0")"
i=$1 OUT=${2:-}
svcs=(_ validator validator2 validator3 validator4)
k=${KEY:-v$i}
svc=${svcs[$i]} op=op$i rpc=http://127.0.0.1:$((36657 + i))
DEV_PASSPHRASE=${DEV_PASSPHRASE:-devpassword123}  # throwaway keybase made by bootstrap.sh

mkdir -p rekey
if [ ! -f "rekey/$k.priv_validator_key.json" ]; then
  : "${PQBENCH:?set PQBENCH to the pqbench binary built by setup.sh}"
  "$PQBENCH" valkey -scheme ed25519mldsa65 -out "rekey/$k.priv_validator_key.json" >"rekey/$k.txt"
  chmod 600 "rekey/$k.priv_validator_key.json"
fi
newpub=$(sed -n 's/^pubkey=//p' "rekey/$k.txt")
newaddr=$(sed -n 's/^address=//p' "rekey/$k.txt")
opaddr=$(grep "^OP${i}_ADDR" .devaddrs.mk | awk '{print $3}')
oldaddr=$(jq -r .address "$svc/gnoland-data/secrets/priv_validator_key.json")
height() { curl -s "$rpc/status" | jq -r .result.sync_info.latest_block_height; }
log() { echo "$(date -u +%H:%M:%S) h=$(height) $*"; }

log "validator $i ($svc): op=$opaddr old=$oldaddr new=$newaddr"

if [ -z "${RESUME_AT_SWAP:-}" ] && [ -z "${RESUME_AT_START:-}" ]; then
  # 1. Operator tx (no vote): valopers writes remove(old)+add(new) at the same
  #    power to valset:proposed; the EndBlocker applies it.
  printf '%s\n' "$DEV_PASSPHRASE" | docker run --rm -i --network pqbench-devnet_default \
    --user "$(id -u):$(id -g)" -v "$PWD/.gnokey-dev:/gnoroot/keybase" gno-gnokey:pqbench \
    maketx call -pkgpath gno.land/r/gnops/valopers -func UpdateSigningKey \
    -args "$opaddr" -args "$newpub" -gas-fee 100000000ugnot -gas-wanted 600000000 \
    -broadcast -chainid dev -remote validator:26657 -insecure-password-stdin \
    -home /gnoroot/keybase "$op" | tee "rekey/$k.tx.log"
  txh=$(sed -n 's/^HEIGHT: *//p' "rekey/$k.tx.log")
  if [ -z "$txh" ] || [ "$txh" = 0 ]; then echo "tx failed" >&2; exit 1; fi
  log "tx included at height $txh"

  # 2. The change lands at txh+2: the old key must still sign txh+1. Swap as
  #    soon as txh+1 is committed (latest height >= txh+1), not before.
  until [ "$(height)" -ge $((txh + 1)) ]; do sleep 0.2; done
  log "height txh+1=$((txh + 1)) committed; set at txh+2: $(curl -s "$rpc/validators?height=$((txh + 2))" | jq -r '[.result.validators[].pub_key["@type"]] | join(",")' 2>/dev/null || echo pending)"
fi

if [ -z "${RESUME_AT_START:-}" ]; then
  # 3. Stop the node, swap the key. The old key can no longer sign for this
  #    set, and the new key is only on this node: no double-sign window.
  docker compose stop "$svc" >/dev/null
  other=http://127.0.0.1:$((36658 + i % 4))  # a node that stays up
  stoph=$(curl -s "$other/status" | jq -r .result.sync_info.latest_block_height)
  cp -p "$svc/gnoland-data/secrets/priv_validator_key.json" "rekey/$k.old.priv_validator_key.json"
  install -m 600 "rekey/$k.priv_validator_key.json" "$svc/gnoland-data/secrets/priv_validator_key.json"
  # The sign state holds the old key's last signature; the node refuses to
  # start with it ("state signature verification failed using signer public
  # key"). The new key has never signed, so a fresh state is safe for it.
  cp -p "$svc/gnoland-data/secrets/priv_validator_state.json" "rekey/$k.old.priv_validator_state.json"
  docker run --rm --user "$(id -u):$(id -g)" -v "$PWD/$svc/gnoland-data:/gnoroot/gnoland-data" "${GNO_IMAGE:-gno-validator:pqbench}" \
    secrets init validator_state -data-dir /gnoroot/gnoland-data/secrets -force
  echo "$(date -u +%H:%M:%S) stopped $svc at network height $stoph, key swapped, sign state reset"
fi

# 4. Start it again (keeps the TIMEOUT_COMMIT of the running set, if any).
docker compose up -d "$svc" >/dev/null
until [ "$(curl -s "$rpc/status" | jq -r '.result.validator_info.address // empty')" = "$newaddr" ]; do sleep 1; done
log "node restarted with new key"

# 5. First height whose commit carries a signature from the new key.
until h=$(height) && curl -s "$rpc/commit?height=$((h - 1))" | jq -e --arg a "$newaddr" \
  '.result.signed_header.commit.precommits[] | select(. != null and .validator_address==$a)' >/dev/null; do sleep 1; done
log "new key signs (commit of height $((h - 1)))"

if [ -n "$OUT" ]; then ./measure.sh "$OUT" 20; fi
