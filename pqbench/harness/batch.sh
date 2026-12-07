#!/usr/bin/env bash
# Run a list of measurements in sequence: batch.sh <outroot> <node> <heights> <n:scheme:run>...
set -uo pipefail
ROOT=$1 NODEKIND=$2 H=$3; shift 3
mkdir -p "$ROOT"
for spec in "$@"; do
  IFS=: read -r n scheme run <<<"$spec"
  out="$ROOT/$NODEKIND-$n-$scheme-r$run"
  echo "=== $(date -u +%H:%M:%S) $out"
  NODE=$NODEKIND timeout 1200 "$(dirname "$0")/run.sh" "$n" "$scheme" "$out" "$H" >"$out.log" 2>&1 || echo "FAILED $out"
  sed -n '/^nodes=/,$p' "$out.log"
done
echo "=== done $(date -u +%H:%M:%S)"
