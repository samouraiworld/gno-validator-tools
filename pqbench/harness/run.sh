#!/usr/bin/env bash
# Run one measurement: N local gnoland validators, one key scheme.
#   misc/pqbench/run.sh <n> <ed25519|ed25519mldsa65|mixed> <outdir> [heights] [port]
# Needs GNOLAND and PQBENCH (built binaries) in the environment.
# NODE=gnoland (default) runs the gno.land app; NODE=tm runs the tm2 kvstore
# app (same consensus and p2p, no GnoVM, much less memory).
set -euo pipefail

N=$1 SCHEME=$2 OUT=${3:?outdir required} HEIGHTS=${4:-20} PORT=${5:-21000}  # below the ephemeral port range (32768-60999)
: "${GNOLAND:?}" "${PQBENCH:?}"

NET="$OUT/net"
rm -rf "$NET"
mkdir -p "$OUT"
# shellcheck disable=SC2086 # GEN_ARGS holds several flags on purpose
"$PQBENCH" gen -n "$N" -scheme "$SCHEME" -dir "$NET" -port "$PORT" ${GEN_ARGS:-}

PIDS=() KPIDS=()
cleanup() { for p in "${PIDS[@]}" "${KPIDS[@]}"; do kill "$p" 2>/dev/null || true; done; wait 2>/dev/null || true; }
trap cleanup EXIT

# KMS=1 (gnoland nodes only): every validator signs through its own gnokms
# (gnokey backend, Unix socket). The node's key is imported into a keybase.
if [ "${KMS:-0}" = 1 ]; then
  : "${GNOKMS:?}"
  for ((i = 0; i < N; i++)); do
    kb="$NET/node$i/kms" sock="$NET/node$i/kms.sock"
    "$PQBENCH" kmskey -key "$NET/node$i/secrets/priv_validator_key.json" -home "$kb" -password pw >/dev/null
    printf 'pw\n' | "$GNOKMS" gnokey validator -home "$kb" -listener "unix://$sock" \
      -insecure-password-stdin >"$NET/kms$i.log" 2>&1 &
    KPIDS+=($!)
    "$GNOLAND" config set -config-path "$NET/node$i/config/config.toml" \
      consensus.priv_validator.remote_signer.server_address "unix://$sock" >/dev/null
  done
  sleep 2
fi

for ((i = 0; i < N; i++)); do
  if [ "${NODE:-gnoland}" = tm ]; then
    "$PQBENCH" tmnode -data-dir "$NET/node$i" -genesis "$NET/genesis.json" >"$NET/node$i.log" 2>&1 &
  else
    "$GNOLAND" start --data-dir "$NET/node$i" --genesis "$NET/genesis.json" \
      --log-level info --log-format json >"$NET/node$i.log" 2>&1 &
  fi
  PIDS+=($!)
done

"$PQBENCH" measure -dir "$NET" -n "$N" -port "$PORT" -pids "$(IFS=,; echo "${PIDS[*]}")" \
  -from 3 -heights "$HEIGHTS" -out "$OUT/result.json" | tee "$OUT/summary.txt"
# Total CPU seconds of each gnokms process over the whole run (start included).
for p in "${KPIDS[@]}"; do echo "gnokms_cpu_s=$(ps -o times= -p "$p")"; done | tee -a "$OUT/summary.txt"

# Errors and size-related warnings seen by any node.
grep -hoE '"msg":"[^"]*(rror|xceed|eject|Trimmed|too small|capacity)[^"]*"' "$NET"/node*.log \
  | sort | uniq -c | sort -rn | head -20 >"$OUT/log-errors.txt" || true
cleanup
trap - EXIT
du -sh "$NET" | tee -a "$OUT/summary.txt"
rm -rf "$NET"/node*/db
