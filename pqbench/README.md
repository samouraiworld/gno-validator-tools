# pqbench — post-quantum validator key benchmarks

Tools to measure what a post-quantum validator consensus key costs a Gno.land
chain. They compare the ed25519 key used today with the composite
ed25519 + ML-DSA-65 key proposed in
[gnolang/gno#6574](https://github.com/gnolang/gno/pull/6574), and reproduce the
numbers posted on that PR.

Two parts:

- **harness**: a local multi-validator network on one machine (up to 30+
  nodes), measured per height. Sizes, bandwidth, CPU, block time, gossip vs
  peer count, remote signing through gnokms, sign/verify micro-benchmark.
- **devnet**: a 4-validator Docker chain built from [`../devnet/`](../devnet/)
  with the composite key allowed in genesis. Node-side sign latency and a live
  re-key of a running validator from ed25519 to the composite key.

## What it measures

Per height and per node, `pqbench measure` reports:

| field | meaning |
|---|---|
| `block_bytes_med`, `commit_bytes_med` | encoded block and last-commit size |
| `commit_rpc_med`, `block_rpc_med` | size of the `/commit` and `/block` RPC responses |
| `block_time_ms_med` | median time between blocks |
| `vote_sent_B_per_h`, `vote_msgs_per_h`, `vote_msg_avg_B` | vote channel traffic sent by one node per height |
| `data_sent_B_per_h`, `all_sent_B_per_h` | block-part channel and total p2p traffic per node per height |
| `vote_recv_msg_max_B` | largest vote message received (one vote on the wire) |
| `cpu_ms_per_h`, `rss_MB` | node process CPU per height and resident memory |
| `wal_B_per_h` | consensus WAL growth per height |
| `precommits_missing_in_commits`, `commits_round_gt0` | health: missed signatures and heights that needed more than one round |

All values are medians over the measured heights. `result.json` holds the raw
per-height, per-node rows.

The vote and block-part counters come from a small gno patch
(`harness/patches/p2p-counters.patch`, per-channel counters in `/net_info`).
Sign latency comes from a second patch (`harness/patches/sign-timing.patch`),
which logs one `"W42 sign"` line per proposal and vote with the time spent in
the signer (`us`). Neither patch is meant to merge into gno.

## Prerequisites

- Linux, `git`, Go (the version in gno's `go.mod`, 1.25 at the pinned commit),
  `jq`, `curl`, `patch`, `python3`.
- For the devnet: Docker with the Compose plugin.
- Memory: about 100 MB per node with `NODE=tm`, about 400 MB per node with
  `NODE=gnoland`, about 800 MB per devnet container. A 30-node `tm` run takes
  about 3 minutes, 3 GB of RAM and 12 GB of disk while it runs (`run.sh`
  deletes the node databases at the end).
- Builds and multi-node runs can take the whole machine. Run them under a
  memory cap:

  ```sh
  systemd-run --user --scope -p MemoryMax=6G -p MemorySwapMax=0 -- <command>
  ```

  The devnet containers are capped by Compose (`NODE_MEM_LIMIT`, default `2g`).

## Setup

```sh
systemd-run --user --scope -p MemoryMax=4G -p MemorySwapMax=0 -- \
  pqbench/setup.sh /path/to/work
source /path/to/work/env.sh   # GNOLAND, PQBENCH, GNOKMS, GNO_REPO_PATH
cd /path/to/work/gno
```

`setup.sh` fetches gno at a pinned commit, applies the two patches, copies the
harness into `misc/pqbench`, and builds `gnoland`, `pqbench` and `gnokms` into
`/path/to/work/bin`. The work directory must not hold a `gno/` directory yet.

**Pinned commit.** The default `GNO_COMMIT` is `c45cd55e2`, the head of
gnolang/gno#6574 used for the published numbers. That PR is a draft: each
rebase can move the patched lines or change the crypto API the harness uses.
`setup.sh` then stops with an error naming the patch or the binary that
failed. Override with a full commit id: `GNO_COMMIT=<40-char sha> setup.sh ...`.
`GNO_REMOTE` changes the repository it fetches from. GitHub serves a commit
of a force-pushed PR only while it keeps the object: if the fetch of the
default commit fails, point `GNO_REMOTE` at a copy that still holds it.

## Harness

From the gno tree prepared by `setup.sh` (`/path/to/work/gno`), with
`env.sh` sourced:

```sh
go test ./misc/pqbench/

# Sizes, CPU, block time: run.sh <validators> <ed25519|ed25519mldsa65|mixed> <outdir> [heights]
# NODE=tm runs the tm2 kvstore app (same consensus and p2p, ~100 MB per node);
# NODE=gnoland runs gnoland (~400 MB per node). Result in <outdir>/summary.txt and result.json.
NODE=tm misc/pqbench/run.sh 30 ed25519mldsa65 /tmp/pq/tm-30-c 20
NODE=gnoland misc/pqbench/run.sh 10 ed25519mldsa65 /tmp/pq/gnoland-10-c 20

# Gossip vs peers: each node dials a ring neighbour plus k-1 random peers (0 = full mesh).
NODE=tm GEN_ARGS="-outbound 5" misc/pqbench/run.sh 30 ed25519mldsa65 /tmp/pq/tm-30-c-o5 20

# gnokms: every validator signs through its own gnokms (Unix socket).
KMS=1 NODE=gnoland misc/pqbench/run.sh 4 ed25519mldsa65 /tmp/pq/kms-4-c 20
grep -h '"W42 sign"' /tmp/pq/kms-4-c/net/node*.log   # per-signature latency, "us"

# Sign and verify micro-benchmark.
go test ./misc/pqbench/ -run '^$' -bench SignVerify -count 5
```

Schemes: `ed25519`, `ed25519mldsa65` (composite key on every validator),
`mixed` (even nodes ed25519, odd nodes composite). Run each case under the
memory cap above. `batch.sh` and `peers.sh` run a list of cases in sequence;
see their headers.

`run.sh` uses ports from 21000 up (two per node) on 127.0.0.1.

## Devnet

`devnet/prepare.sh` copies the tracked files of this repository's
[`devnet/`](../devnet/) into a new directory outside the repository (it will
hold private keys), applies `devnet/devnet.patch`, drops what does not apply to
this stack (`Makefile`, snapshot, restore, auto-heal and tmkms files), and adds
the pqbench files. It never modifies `devnet/`. The changes:

- 4 genesis validators (validator4 joins genesis), each registered as a
  valoper with its own operator account, so it can rotate its key with
  `valopers.UpdateSigningKey`;
- genesis allows `/tm.PubKeyEd25519` and `/tm.PubKeyEd25519MLDSA65`;
- `SCHEME=ed25519mldsa65 ./bootstrap.sh` creates composite validator keys with
  `gnoland secrets init --key-type ed25519-mldsa65`;
- every validator signs locally: tmkms cannot sign with an ML-DSA-65 key;
- own Compose project (`pqbench-devnet`) and RPC ports 36658-36661, so it runs
  next to the regular devnet; no snapshotter, tx-indexer, gnoweb or metrics;
- images built on the host from the patched gno tree (`image/build.sh`, tags
  `gno-validator:pqbench`, `gno-gnokey:pqbench`, `gno-contribs:pqbench`);
- optional `TIMEOUT_COMMIT` for the validators.

Bring it up (after `setup.sh`, with `env.sh` sourced):

```sh
/path/to/gno-validator-tools/pqbench/devnet/prepare.sh /path/to/pqdevnet
cd /path/to/pqdevnet
systemd-run --user --scope -p MemoryMax=4G -p MemorySwapMax=0 -- ./image/build.sh
SCHEME=ed25519mldsa65 ./bootstrap.sh     # SCHEME=ed25519 (default) for the baseline
docker compose up -d
curl -s localhost:36658/status | jq .result.sync_info.latest_block_height

./measure.sh /tmp/pq/devnet-c 20         # same fields as the harness
./signbench.sh /tmp/pq/devnet-sign-c 20  # restart from genesis, node-side sign latency per validator
docker compose down -v
```

A prepared directory holds one key scheme: `bootstrap.sh` keeps the keys it
made before and stops if they do not match `SCHEME`. Prepare one directory per
scheme. `signbench.sh` stops if a validator no longer holds its genesis key
(after `rotate.sh`).

**Live re-key (lab only).** A rehearsal of the protocol path on 4 local
validators with key files on disk. It is not a production re-key procedure: it
does not cover a remote signer, and it resets the sign state of the new key.
Bootstrap with ed25519 keys, start the chain, wait past the rotation period
(below), then:

```sh
./rotate.sh 2 /tmp/pq/rekey-v2   # validator2: ed25519 -> composite, then measure 20 heights
```

`rotate.sh` generates a fresh composite key in `rekey/v2.priv_validator_key.json`
with `pqbench valkey` when none is there, sends `valopers.UpdateSigningKey`
from the validator's operator account, waits until the new key is in the
validator set, stops the node, swaps the key, resets the sign state, restarts
it and waits for the first commit signed by the new key. Each wait stops
after `TIMEOUT` seconds (default 300). If the chain was started with
`TIMEOUT_COMMIT`, set it for `rotate.sh` too. valopers allows one
rotation per rotation period (sys param `rotation_period_blocks`, 600 blocks
by default, about 50 minutes at 5 s blocks), counted from the genesis
registration: on a fresh devnet, wait until the chain passes that height first.
`rotate.sh` stops with the eligible height if it is too early (`ROTATION_PERIOD`
overrides 600). Resuming (`RESUME_AT_SWAP`, `RESUME_AT_START`) is refused once
the node already holds the new key, except to restart it.

All keys, accounts and the genesis are generated at run time and live only in
the prepared directory. The gnokey passphrase of the throwaway dev keybase is
the one hard-coded in `devnet/bootstrap.sh`.

## Reading the output

`summary.txt` starts with `nodes=N heights=a..b`, then the health line, then
the medians described above. Compare runs of the same node count and peer
plan: the composite key adds its signature size (3,373 B against 64 B for
ed25519) to each vote and each commit signature, so `vote_msg_avg_B`,
`commit_bytes_med` and the vote traffic grow with the validator count, while
block time and missed precommits should not change.

`signbench.sh` adds one line per validator (vote and proposal sign latency
median, p90, max, rounds > 0, sign errors) and an `all:` line with the median
over every vote.

## Limits

- One machine, loopback network: no WAN latency, loss or bandwidth limit. The
  gossip numbers are bytes, not delays under real links.
- The p2p counters belong to a connection and restart from zero when a peer
  reconnects. A run whose `log-errors.txt` shows `Stopping peer for error`
  during the measured heights has unreliable byte counts: run it again.
- No transactions: blocks are empty apart from the commit, so block size is
  the commit plus a fixed header.
- Short runs (tens of heights) with a fixed `timeout_commit`; CPU and RSS are
  medians of the node processes on a shared host.
- The patches and the harness follow the pinned gno commit; a later revision of
  gnolang/gno#6574 can need changes in both.
