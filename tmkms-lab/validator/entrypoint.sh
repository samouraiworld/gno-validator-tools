#!/usr/bin/env sh

LOG_LEVEL=${LOG_LEVEL:-"info"}
MONIKER=${MONIKER:-"gnode"}
PEX=${PEX:-"true"}
PERSISTENT_PEERS=${PERSISTENT_PEERS:-""}
PRIVATE_PEER_IDS=${PRIVATE_PEER_IDS:-""}
SEEDS=${SEEDS:-""}
MAX_PEERS=${MAX_PEERS:-"40"}
INBOUND=${INBOUND:-"40"}

# Safety net: generate secrets only if missing (bootstrap.sh pre-generates them).
# gno >= v1.9.0 defaults the validator key to secp256k1, which tmkms cannot
# sign and gnoland-1 / onyx-1 do not accept (ed25519 only). Pin ed25519 when
# the binary knows the flag; older binaries only generate ed25519.
if [ ! -f ./gnoland-data/secrets/priv_validator_key.json ]; then
  case "$(gnoland secrets init -help 2>&1)" in
    *-validator-key-type*) gnoland secrets init -validator-key-type ed25519 ;;
    *) gnoland secrets init ;;
  esac
fi

mkdir -p ./gnoland-data/config
cp config.toml ./gnoland-data/config/config.toml

gnoland config init --force
gnoland config set moniker "${MONIKER}"
gnoland config set p2p.pex "${PEX}"
gnoland config set p2p.persistent_peers "${PERSISTENT_PEERS}"
gnoland config set p2p.private_peer_ids "${PRIVATE_PEER_IDS}"
gnoland config set p2p.seeds "${SEEDS}"
gnoland config set p2p.max_num_outbound_peers "${MAX_PEERS}"
gnoland config set p2p.max_num_inbound_peers "${INBOUND}"
gnoland config set rpc.laddr "tcp://0.0.0.0:26657"

# tmkms mode (opt-in via TMKMS_LISTEN_ADDR). The 4 fields must be written with
# listen_addr LAST. On TCP the allowlist (TMKMS_ALLOWED_KMS_PUBKEYS) is required.
if [ -n "${TMKMS_LISTEN_ADDR}" ]; then
  echo "[entrypoint] tmkms mode enabled -> listen_addr=${TMKMS_LISTEN_ADDR}"
  gnoland config set consensus.priv_validator.tmkms_listener.chain_id "${TMKMS_CHAIN_ID}"
  gnoland config set consensus.priv_validator.tmkms_listener.protocol_version "v0.34"
  if [ -n "${TMKMS_ALLOWED_KMS_PUBKEYS}" ]; then
    gnoland config set consensus.priv_validator.tmkms_listener.allowed_kms_pubkeys "${TMKMS_ALLOWED_KMS_PUBKEYS}"
  fi
  gnoland config set consensus.priv_validator.tmkms_listener.listen_addr "${TMKMS_LISTEN_ADDR}"
fi

exec gnoland start --skip-genesis-sig-verification --genesis="./gnoland-data/genesis.json" --log-level=${LOG_LEVEL} --log-format=json
