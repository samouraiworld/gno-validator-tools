#!/usr/bin/env bash
# Vote gossip vs peer count. tm2 kvstore nodes (NODE=tm), PEX off,
# topology fixed by persistent_peers (gen -outbound k: ring + k-1 random dials).
#   misc/pqbench/peers.sh <outroot> <heights> <n:scheme:outbound:run>...
# outbound 0 = full mesh. Needs GNOLAND and PQBENCH in the environment.
set -uo pipefail
ROOT=$1 H=$2; shift 2
HERE=$(cd "$(dirname "$0")" && pwd)
for spec in "$@"; do
  IFS=: read -r n scheme ob run <<<"$spec"
  out="$ROOT/tm-$n-$scheme-o$ob-r$run"
  mkdir -p "$out"
  echo "=== $(date -u +%H:%M:%S) $out"
  NODE=tm GEN_ARGS="-outbound $ob" timeout 1200 "$HERE/run.sh" "$n" "$scheme" "$out" "$H" >"$out.log" 2>&1 || echo "FAILED $out"
  sed -n '/^nodes=/,$p' "$out.log"
  rm -rf "$out/net"  # 300+ MB per run (WAL, logs); summary and result.json stay
done
echo "=== done $(date -u +%H:%M:%S)"
