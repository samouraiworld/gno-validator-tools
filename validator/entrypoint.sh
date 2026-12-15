#!/usr/bin/env sh

LOG_LEVEL=${LOG_LEVEL:-"info"}
MONIKER=${MONIKER:-"gnode"}
PEX=${PEX:-"true"}
PERSISTENT_PEERS=${PERSISTENT_PEERS:-""}
PRIVATE_PEER_IDS=${PRIVATE_PEER_IDS:-""}
SEEDS=${SEEDS:-""}
MAX_PEERS=${MAX_PEERS:-"40"}
INBOUND=${INBOUND:-"40"}
TIMEOUT_COMMIT=${TIMEOUT_COMMIT:-"3s"}
PEER_GOSSIP_SLEEP=${PEER_GOSSIP_SLEEP:-"10ms"}
FLUSH_THROTTLE=${FLUSH_THROTTLE:-"10ms"}

# Gen secrets if not exits

# gno >= v1.9.0 defaults the validator key to secp256k1, which tmkms cannot
# sign and gnoland-1 / onyx-1 do not accept (ed25519 only). Pin ed25519 when
# the binary knows the flag; older binaries only generate ed25519.
if [ ! -f ./gnoland-data/secrets/node_key.json ]; then
  case "$(gnoland secrets init -help 2>&1)" in
    *-validator-key-type*) gnoland secrets init -validator-key-type ed25519 ;;
    *) gnoland secrets init ;;
  esac
fi

# Copy base config

mkdir -p ./gnoland-data/config
cp config.toml ./gnoland-data/config/config.toml

# Set the config values
gnoland config init --force
gnoland config set moniker  "${MONIKER}"
gnoland config set p2p.pex  "${PEX}"
gnoland config set p2p.persistent_peers       "${PERSISTENT_PEERS}"
gnoland config set p2p.private_peer_ids       "${PRIVATE_PEER_IDS}"
gnoland config set p2p.seeds "${SEEDS}"
gnoland config set p2p.max_num_outbound_peers  "${MAX_PEERS}"
gnoland config set p2p.max_num_inbound_peers "${INBOUND}"
gnoland config set telemetry.metrics_enabled true
gnoland config set rpc.laddr "tcp://0.0.0.0:26657"

gnoland config set telemetry.service_instance_id "${MONIKER}"
gnoland config set telemetry.exporter_endpoint "otel-collector:4317"
# Chain-wide mandatory values (gnoland-1 docs) — config init --force resets them
gnoland config set consensus.timeout_commit             "${TIMEOUT_COMMIT}"
gnoland config set consensus.peer_gossip_sleep_duration "${PEER_GOSSIP_SLEEP}"
gnoland config set p2p.flush_throttle_timeout           "${FLUSH_THROTTLE}"
gnoland config set application.prune_strategy           "syncable"

# One external signer at most: gnoland refuses tmkms_listener and remote_signer
# together, so stop here with a clear message before writing either.
if [ -n "${TMKMS_LISTEN_ADDR}" ] && [ -n "${GNOKMS_SERVER_ADDR}" ]; then
  echo "[entrypoint] GNOKMS_SERVER_ADDR and TMKMS_LISTEN_ADDR are both set: pick one signer" >&2
  exit 1
fi

# tmkms mode (opt-in via TMKMS_LISTEN_ADDR): externalize consensus signing to a
# tmkms sidecar instead of signing locally with priv_validator_key.json.
# Write the 4 tmkms_listener fields with listen_addr LAST — a non-empty
# listen_addr enables validation of the whole block, so setting it first is
# silently rejected while the others are still empty. On a unix:// listener the
# allowlist is neither required nor enforced (the 0600 socket is the boundary),
# so TMKMS_ALLOWED_KMS_PUBKEYS is optional.
if [ -n "${TMKMS_LISTEN_ADDR}" ]; then
  echo "[entrypoint] tmkms mode enabled → listen_addr=${TMKMS_LISTEN_ADDR}"
  gnoland config set consensus.priv_validator.tmkms_listener.chain_id "${TMKMS_CHAIN_ID}"
  gnoland config set consensus.priv_validator.tmkms_listener.protocol_version "v0.34"
  if [ -n "${TMKMS_ALLOWED_KMS_PUBKEYS}" ]; then
    gnoland config set consensus.priv_validator.tmkms_listener.allowed_kms_pubkeys "${TMKMS_ALLOWED_KMS_PUBKEYS}"
  fi
  gnoland config set consensus.priv_validator.tmkms_listener.listen_addr "${TMKMS_LISTEN_ADDR}"
fi

# gnokms mode (opt-in via GNOKMS_SERVER_ADDR): the node DIALS gnokms (the
# reverse of tmkms, which dials the node). With gnokms the node
# keeps the double-sign state itself (priv_validator_state.json), which tmkms
# mode leaves stale: carry tmkms's consensus_state.json over first (TMKMS.md,
# "Switching to gnokms"). GNOKMS_AUTHORIZED_KEYS pins the gnokms identity
# ('gnokms auth identity -raw'); required on TCP, unused on unix://.
# Every address that is not unix:// is TCP for gnoland (a bare host:port too),
# so anything else needs the identity pin. Each config set must succeed: a
# rejected key would leave the list empty, which accepts any server.
if [ -n "${GNOKMS_SERVER_ADDR}" ]; then
  case "${GNOKMS_SERVER_ADDR}" in
    unix://*) ;;
    *)
      if [ -z "${GNOKMS_AUTHORIZED_KEYS}" ]; then
        echo "[entrypoint] GNOKMS_SERVER_ADDR is not unix://: set GNOKMS_AUTHORIZED_KEYS to the gnokms identity" >&2
        exit 1
      fi
      gnoland config set consensus.priv_validator.remote_signer.tcp_authorized_keys "${GNOKMS_AUTHORIZED_KEYS}" || exit 1
      ;;
  esac
  echo "[entrypoint] gnokms mode enabled → server_address=${GNOKMS_SERVER_ADDR}"
  gnoland config set consensus.priv_validator.remote_signer.server_address "${GNOKMS_SERVER_ADDR}" || exit 1
fi

exec gnoland start --skip-genesis-sig-verification --genesis="./gnoland-data/genesis.json" --log-level=${LOG_LEVEL} --log-format=json
