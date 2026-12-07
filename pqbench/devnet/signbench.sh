#!/usr/bin/env bash
# Node-side sign latency on the pqbench devnet: restart the chain from the
# same genesis and keys, measure <heights> blocks, then read the per-signature
# timing lines ("W42 sign", from the sign-timing patch) of each validator.
#   PQBENCH=<workdir>/bin/pqbench ./signbench.sh <outdir> [heights]
# Needs one prior bootstrap.sh. Every run deletes the chain data (not the keys).
set -euo pipefail
OUT=$(realpath -m "$1") H=${2:-20}
cd "$(dirname "$0")"
: "${PQBENCH:?set PQBENCH to the pqbench binary built by setup.sh}"
mkdir -p "$OUT"

# Every validator must still hold its genesis key (rotate.sh swaps one).
for n in validator validator2 validator3 validator4; do
  addr=$(jq -r .address "$n/gnoland-data/secrets/priv_validator_key.json")
  jq -e --arg a "$addr" 'any(.validators[]; .address == $a)' validator/genesis.json >/dev/null \
    || { echo "$n key $addr is not in genesis (re-keyed?): restore rekey/*.old.priv_validator_key.json or bootstrap a new directory" >&2; exit 1; }
done

# Fresh chain from the same genesis and keys: clear node data and sign states.
docker compose down -v --remove-orphans
for n in validator validator2 validator3 validator4; do
  rm -rf "$n/gnoland-data/config" "$n/gnoland-data/db" "$n/gnoland-data/wal"
  printf '{"height":"0","round":"0","step":0}\n' > "$n/gnoland-data/secrets/priv_validator_state.json"
done

T0=$(date -u +%Y-%m-%dT%H:%M:%SZ)
TIMEOUT_COMMIT=5s docker compose up -d
deadline=$((SECONDS + 300))
until h=$(curl -sf localhost:36658/status | jq -r .result.sync_info.latest_block_height) && [ "$h" -ge 5 ]; do
  [ "$SECONDS" -lt "$deadline" ] || { echo "chain did not reach height 5 in 300 s" >&2; exit 1; }
  sleep 2
done

./measure.sh "$OUT" "$H"
FROM=$(jq '.PerHeight[0].Height' "$OUT/result.json")
TO=$(jq '.PerHeight[-1].Height' "$OUT/result.json")
echo "from=$FROM to=$TO" > "$OUT/meta.txt"

for c in $(docker compose ps --format '{{.Service}}'); do
  docker compose logs --no-color --no-log-prefix --since "$T0" "$c" > "$OUT/log-$c.txt" 2>&1
done
python3 sign-stats.py "$OUT" | tee -a "$OUT/summary.txt"
