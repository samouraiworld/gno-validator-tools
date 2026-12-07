#!/usr/bin/env bash
# Node-side sign latency on the pqbench devnet: restart the chain from the
# same genesis and keys, measure <heights> blocks, then read the per-signature
# timing lines ("W42 sign", from the sign-timing patch) of each validator.
#   PQBENCH=<workdir>/bin/pqbench ./signbench.sh <outdir> [heights]
# Needs one prior bootstrap.sh. Every run deletes the chain data (not the keys).
set -euo pipefail
cd "$(dirname "$0")"
OUT=$(realpath -m "$1") H=${2:-20}
mkdir -p "$OUT"

# Fresh chain from the same genesis and keys: clear node data and sign states.
docker compose down -v --remove-orphans 2>/dev/null
for n in validator validator2 validator3 validator4; do
  rm -rf "$n/gnoland-data/config" "$n/gnoland-data/db" "$n/gnoland-data/wal"
  printf '{"height":"0","round":"0","step":0}\n' > "$n/gnoland-data/secrets/priv_validator_state.json"
done

T0=$(date -u +%Y-%m-%dT%H:%M:%SZ)
TIMEOUT_COMMIT=5s docker compose up -d
until h=$(curl -sf localhost:36658/status | jq -r .result.sync_info.latest_block_height) && [ "$h" -ge 5 ]; do sleep 2; done

./measure.sh "$OUT" "$H"
FROM=$(jq '.PerHeight[0].Height' "$OUT/result.json")
TO=$(jq '.PerHeight[-1].Height' "$OUT/result.json")
echo "from=$FROM to=$TO" > "$OUT/meta.txt"

for c in $(docker compose ps --format '{{.Service}}'); do
  docker compose logs --no-color --no-log-prefix --since "$T0" "$c" > "$OUT/log-$c.txt" 2>&1
done
python3 sign-stats.py "$OUT" | tee -a "$OUT/summary.txt"
