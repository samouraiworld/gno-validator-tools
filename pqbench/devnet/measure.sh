#!/usr/bin/env bash
# Measure the running pqbench devnet with pqbench: host pids of the gnoland
# processes, RPC ports and WAL directories of the 4 validators.
#   PQBENCH=<workdir>/bin/pqbench ./measure.sh <outdir> [heights]
# Writes <outdir>/result.json and <outdir>/summary.txt.
set -euo pipefail
OUT=$(realpath -m "$1") H=${2:-20}
cd "$(dirname "$0")"
: "${PQBENCH:?set PQBENCH to the pqbench binary built by setup.sh}"
mkdir -p "$OUT"
RPCS='' WALS='' PIDS=''
i=0
for svc in validator validator2 validator3 validator4; do
  pid=$(docker top "pqbench-devnet-$svc-1" -eo pid,comm | awk '$2=="gnoland"{print $1}' | head -1)
  [ -n "$pid" ] || { echo "no gnoland process in pqbench-devnet-$svc-1" >&2; exit 1; }
  port=$((36658 + i))
  RPCS+="http://127.0.0.1:$port," WALS+="$PWD/$svc/gnoland-data/wal," PIDS+="$pid,"
  i=$((i + 1))
done
from=$(( $(curl -s localhost:36658/status | jq -r .result.sync_info.latest_block_height) + 1 ))
"$PQBENCH" measure -rpcs "${RPCS%,}" -wals "${WALS%,}" -pids "${PIDS%,}" -from "$from" -heights "$H" -out "$OUT/result.json" | tee "$OUT/summary.txt"
