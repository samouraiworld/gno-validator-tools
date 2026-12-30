# TMKMS — Externalized Validator Signing

Operational reference for [tmkms](https://github.com/iqlusioninc/tmkms) on Gnoland
validators in this repo: what it is, how to deploy it (one host or two), what
must be backed up, what's safe to delete, and how to restore — including
restoring a validator from a `roles/snapshotter` chain snapshot without
double-signing.

Backend used everywhere in this repo: **softsign** (key in a file, `0600`).
Cloud instances (Scaleway) have no USB passthrough, so YubiHSM/Ledger are not
an option — see `.claude/tmkms-migration-plan.md` §2 for the reasoning.

---

## 1. What tmkms changes

Normally gnoland signs its own consensus votes/proposals with
`priv_validator_key.json`. With `tmkms_listener` mode:

- **gnoland listens** on a privval socket (UDS or TCP); it no longer signs.
- **tmkms dials in and signs**, holding the consensus key instead.
- `priv_validator_key.json` becomes unused for signing once tmkms takes over
  (only `node_key.json`, the P2P identity, still matters on the gnoland side).

Three distinct ed25519 keys — don't confuse them:

| Key | Lives in | Role |
|---|---|---|
| consensus | tmkms (`consensus.key`, softsign) | signs votes/proposals; its pubkey = validator identity in genesis |
| kms-identity | tmkms (`kms-identity.key`) | tmkms's SecretConnection identity; pubkey goes in `allowed_kms_pubkeys` (**TCP only** — ignored in `unix://`) |
| node key | gnoland (`node_key.json`) | gnoland's P2P identity (peer-id); unrelated to signing |

Config: 4 fields under `consensus.priv_validator.tmkms_listener.*`
(`chain_id`, `protocol_version`, `allowed_kms_pubkeys`, `listen_addr`).
`validator/entrypoint.sh` sets them at container start, **`listen_addr` last**
— setting it before the other three is silently rejected.

`1 tmkms softsign process = 1 consensus key = 1 validator` (verified
empirically — a second `[[providers.softsign]]` on the same `chain_id`
errors at startup). N validators need N tmkms instances; this is not a
load-balancing/HA mechanism (see Horcrux for that, out of scope here).

---

## 2. Two topologies

| | Same host (UDS) | Two hosts (TCP) |
|---|---|---|
| Transport | Unix socket, shared Docker volume | TCP, firewalled |
| Isolation | Process isolation only — key still lives on the exposed validator box | Real host isolation — key lives on a separate, non-P2P-exposed box |
| Auth | Socket file perms (`0600`) | `allowed_kms_pubkeys` (tmkms's pubkey) **+** peer-id pinned in tmkms's `addr` |
| Ansible support | ✅ `roles/tmkms/` + `setup-tmkms.yml` (`tmkms_connection_mode: "uds"`, default) | ✅ `roles/tmkms/` + `setup-tmkms.yml` (`tmkms_connection_mode: "tcp"`), on the dedicated signer host |
| Compose | `compose/validator-sentry-tmkms/` | `compose/validator-alone/` (validator host) + `compose/tmkms-alone/` (signer host) |
| Reference impl | This repo, prod | `tmkms-lab/` (proven 2-VM lab pattern, reused as-is by the role) + `.claude/tmkms-tcp-test-runbook.md` |

UDS is what's deployed on `gno-test14` today. TCP is the upgrade path when
you want the signer off the validator box (the real security win on cloud,
since softsign is "key in a file" either way — see
`.claude/tmkms-migration-plan.md` §5-6), now equally supported by
`roles/tmkms/` — see §4.

---

## 3. Deploying on one machine (UDS sidecar)

Prerequisites: `base_setup.yml` already ran on the target (docker, ufw,
gnoland binary). A `gno_image` that includes `tmkms_listener` support (PR
[#5718](https://github.com/gnolang/gno/pull/5718), commit `a870686e4` —
merged in `chain/topaz`; check any other chain branch before assuming it's
there).

```bash
ansible-playbook -i inventory.yaml setup-tmkms.yml \
  -e target=gno-validator \
  -e tmkms_chain_id=<chain_id-matching-genesis>
```

`tmkms_connection_mode` defaults to `"uds"`, no need to pass it explicitly.
No `--tags`/re-render gotcha here anymore: `compose/validator-sentry-tmkms/`
is a static compose file that already includes the `tmkms` service and the
`TMKMS_*` env unconditionally — nothing to re-render before
`docker compose up -d` (see `DEPLOYMENT_RUNBOOK.md` for the full manual
deployment sequence: secrets, non-secret files, `.env`, start).

What the role does (`roles/tmkms/tasks/main.yml`, idempotent, safe to re-run,
never generates gnoland secrets): assert `tmkms_chain_id`, install `jq`,
create `tmkms/{,secrets,run}`, assert `priv_validator_key.json` already
exists (fails with a clear message otherwise — run `gnoland secrets init`
manually first; with gno >= v1.9.0 add `-validator-key-type ed25519`, as the
default secp256k1 key cannot be signed by tmkms), build `tmkms:local` from `files/Dockerfile` (or use a
pre-pushed image if `tmkms_build_image: false`), render `tmkms.toml`, reslice
the 32-byte seed out of `priv_validator_key.json` into `secrets/consensus.key`
(`creates:` guarded — never silently overwritten), generate
`secrets/kms-identity.key` once. Full detail: `roles/tmkms/README.md`.

Verify: `docker compose logs tmkms` → `signed Proposal/Prevote/Precommit`;
`docker compose logs validator` → `Committed state`. Kill the `tmkms`
container → the chain stalls at the next round; restart it → resumes. That's
proof signing is externalized.

---

## 4. Deploying on two machines (TCP signer)

Now a first-class mode of `roles/tmkms/` (`tmkms_connection_mode: "tcp"`),
reusing the proven `tmkms-lab/` pattern rather than reinventing it. The role
runs on the **dedicated signer host** (not the validator), which needs
`base_setup.yml`'s `docker` role but not the rest of the gnoland stack.

1. **Validator host**: secrets already initialized (`gnoland secrets init`
   manual, see `DEPLOYMENT_RUNBOOK.md`). Get the validator's **hex peer-id**
   (`gnoland secrets get` → `node_id.id`).
2. **Reslice the consensus key on the validator host and copy it to the
   signer host** — the role does not do this for you in tcp mode (the
   validator's `priv_validator_key.json` lives on a different host than the
   one the role runs on):

   ```bash
   # on the validator host; tmkms signs ed25519 only, so check the type first
   # stop here if this prints "not ed25519": tmkms cannot sign that key
   set -o pipefail   # a failed decode must not leave a short consensus.key
   jq -e '.priv_key["@type"] == "/tm.PrivKeyEd25519"' gnoland-data/secrets/priv_validator_key.json >/dev/null \
     || { echo "not ed25519" >&2; false; } &&
   jq -r '.priv_key.value' gnoland-data/secrets/priv_validator_key.json \
     | base64 -d | head -c 32 | base64 -w0 > consensus.key &&
   [ "$(base64 -d consensus.key | wc -c)" -eq 32 ] &&
   scp consensus.key <signer-host>:/root/<gno_dir>/tmkms/secrets/consensus.key
   ```

   (same one-liner `roles/tmkms` uses internally for uds mode; see also
   `tmkms-lab/tmkms/setup-vm2-tmkms.sh` step 2 for the reference lab flow).
3. **Signer host**: run the role —

   ```bash
   ansible-playbook -i inventory.yaml setup-tmkms.yml \
     -e target=<signer-host> \
     -e tmkms_connection_mode=tcp \
     -e tmkms_chain_id=<chain_id-matching-genesis> \
     -e tmkms_validator_peer_id=<hex-from-step-1> \
     -e tmkms_validator_ip=<validator-ip>
   ```

   Builds `tmkms:local`, asserts `secrets/consensus.key` is present (from
   step 2, fails with the exact `scp` command otherwise), generates
   `kms-identity.key`, renders `tmkms.toml` with
   `addr = "tcp://<peer-id>@<validator-ip>:26659"` (peer-id pin is
   **mandatory** in TCP — an unpinned `addr` lets tmkms sign for an
   impostor), derives and prints the `ed25519:...` kms-identity pubkey.
   Then deploy `compose/tmkms-alone/` manually (`docker compose up -d`).
4. **Validator host**: fill `TMKMS_CHAIN_ID`, `TMKMS_LISTEN_ADDR`
   (`tcp://0.0.0.0:26659`) and `TMKMS_ALLOWED_KMS_PUBKEYS` (the
   `ed25519:...` printed in step 3 — **required** in TCP, empty = fail-open,
   accepts any signer) in `compose/validator-alone/.env`. `26659:26659` must
   be published in the validator's compose file, otherwise gnoland listens
   only inside the container and the signer gets "connection refused".

   **Restricting that port is a `DOCKER-USER` job, not a UFW one.** A port
   published by Docker bypasses UFW entirely: FORWARD is ordered
   `DOCKER-USER` -> `DOCKER-FORWARD` -> `ufw-*`, so Docker accepts the packet
   before UFW is consulted, and UFW's own rules sit in INPUT, which
   container-bound traffic never traverses. `ufw_tmkms_port` /
   `ufw_tmkms_signer_ip` therefore do **not** protect 26659 — they are
   effective only if the validator runs outside Docker. Use `docker_user_rules`
   in `base_setup.yml`'s `ufw` role instead:

   ```yaml
   docker_user_rules:
     - { port: 26659, from_ip: <SIGNER_HOST_IP> }
   ```

   Then start the validator.
5. Verify the same way as §3 (stop/start the signer, watch the chain stall
   and resume).

Full manual reference walkthrough (useful to understand every step in
isolation, or for a non-Ansible host): `tmkms-lab/README.md`. TCP-specific
pitfalls (image tag drift, peer-id, allowlist): `.claude/tmkms-tcp-test-runbook.md`.

---

## 5. What to back up — out-of-band, never in a chain snapshot

`roles/snapshotter` archives are **chain data only**
(`gnoland-data/db`, wal excluded) — deliberately free of secrets so archives
can sit in object storage. tmkms material is a **separate, encrypted, offline**
backup (e.g. Vaultwarden — see `.claude/tmkms-migration-plan.md` §8).

| File | Where (same-host UDS) | Criticality | If lost |
|---|---|---|---|
| `tmkms/secrets/consensus.key` | validator host | 🔴 **the validator identity** | irrecoverable — the validator can never sign again under that pubkey |
| `tmkms/secrets/consensus_state.json` | validator host | 🔴 anti-double-sign high-water mark (height/round/step) | restoring an **older** copy risks a double-sign / slashing |
| `gnoland-data/secrets/node_key.json` | validator host | 🟠 P2P peer-id | peer-id changes → update `PERSISTENT_PEERS`/`PRIVATE_PEER_IDS` on the sentry side |
| `tmkms/secrets/kms-identity.key` | validator host | 🟡 low in UDS (auth is socket perms, not this key); 🟠 in TCP (= `allowed_kms_pubkeys`) | regenerate; in TCP, update the allowlist afterward |
| `gnoland-data/secrets/priv_validator_key.json` | validator host | source of `consensus.key` (reslice) — becomes non-authoritative once tmkms signs | fine, as long as `consensus.key` is already backed up (see §6) |

Two-host TCP topology: same table but `consensus.key` /
`consensus_state.json` / `kms-identity.key` live on the **signer** host, not
the validator — see `tmkms-lab/README.md` §"Backup — what to save absolutely"
for the exact 4-row table used there.

**Golden rule:** never restore `consensus_state.json` from an older backup
than what the key has already signed. When in doubt, treat it as
append-only.

---

## 6. What's safe to delete

Only **after** confirming tmkms signs (§3/§4 "Verify") **and** `consensus.key`
is safely backed up out-of-band:

- ✅ `gnoland-data/secrets/priv_validator_key.json` — unused for signing once
  `tmkms_listener` is active. Record the validator pubkey first
  (`gnoland secrets get validator_key.pub_key` reads this file before you
  delete it; it's also in `genesis.json`).
- ❌ keep `node_key.json`, `genesis.json`, `config.toml` — always.
- `priv_validator_state.json` (the old local HRS file) stops being
  authoritative once tmkms's `consensus_state.json` takes over — harmless to
  leave in place, no need to back it up.
- `tmkms/run/*.sock` — ephemeral socket, recreated on start, never back up.

---

## 7. Key rotation

The reslice task is `creates:`-guarded on `tmkms/secrets/consensus.key`, so
re-running the role **never** silently rotates the key. To force a refresh
from the *same* `priv_validator_key.json` (e.g. after fixing a corrupted
`consensus.key`), and only while `gnoland-data/secrets/priv_validator_key.json`
is still there: the automatic switch under gnosupervisor needs that file
removed, and `consensus.key` is then the only copy on the host. Without it,
restore `consensus.key` from the backup (§6) instead of removing it.

```bash
rm /root/<gno_dir>/tmkms/secrets/consensus.key
ansible-playbook -i inventory.yaml setup-tmkms.yml \
  -e target=gno-validator -e tmkms_chain_id=<chain_id>
```

(add `-e tmkms_connection_mode=tcp -e tmkms_validator_peer_id=... -e
tmkms_validator_ip=...` and target the signer host instead, for the TCP
topology — but note step 2 in §4 must be redone too in that case: the
signer host doesn't reslice locally, the fresh key must be copied there
again from the validator host.)

This re-derives the **same** key — it is not a true rotation. A genuine
identity change (new pubkey) means generating a fresh
`priv_validator_key.json` (new `gnoland secrets init -validator-key-type
ed25519` in a clean dir, the flag from gno v1.9.0 on) and
getting that new pubkey accepted into the active validator set — a
chain-level/governance action outside this repo's Ansible, not just a file
swap.

---

## 8. Restoring a validator from a snapshot (no double-sign)

Chain-data restore uses `roles/snapshotter/files/restore.sh` — it stops the
service, wipes `gnoland-data/{db,wal}`, extracts the archive, restarts. It
has a **built-in guard** when the target service is `validator`:

```bash
./restore.sh /root/<gno_dir> <archive>.tar.zst validator
```

It prints an anti-double-sign checklist and asks for confirmation before
proceeding. The checklist (enforce it manually — the script cannot verify
these for you):

1. **The old validator + its tmkms must be fully dead** — never run two
   signers off the same `consensus.key` at once, even briefly.
2. Restore the validator's **own** key material from your out-of-band backup
   (§5) **before** restarting: `node_key.json` (gnoland side), and
   `tmkms/secrets/consensus.key` + `consensus_state.json` +
   `kms-identity.key` (tmkms side). None of these come from the snapshot
   archive — the archive is chain data only.
3. The restored `consensus_state.json`'s height/round/step must be **≥**
   whatever that key last signed. A backup taken before the last signature
   is older than that, whatever its date: if no copy is known to be at least
   the last signed height, keep the validator stopped until the chain has
   committed past every height the key may have signed, then set the state
   to that height. Never go backwards. A voted halt keeps the `chain_id`: it
   is never a "new chain" (§10), so the state file stays.

Sequence:

```bash
# 1. Fetch the archive (see roles/snapshotter/README.md for the S3 pull)
rclone copy scw:$S3_BUCKET/$S3_PREFIX/<height>-<ts>.tar.zst ./snapshots/

# 2. Make sure old validator + tmkms are stopped everywhere
docker compose stop tmkms validator     # on whichever host(s) were running

# 3. Put back the validator's own secrets from your encrypted backup
#    (tmkms/secrets/{consensus.key,consensus_state.json,kms-identity.key},
#    gnoland-data/secrets/node_key.json) — do this BEFORE step 4.

# 4. Restore chain data
./restore.sh /root/<gno_dir> ./snapshots/<height>-<ts>.tar.zst validator

# 5. Bring the stack up and verify (§3 "Verify")
docker compose up -d
docker compose logs -f tmkms       # "signed Precommit..."
docker compose logs -f validator   # "Committed state", height climbing
```

Cold (GLACIER-tier) archives need thawing first — see
`roles/snapshotter/README.md` "Restore" section for the lifecycle/RTO notes.

---

## 9. File map

### Same-host UDS deploy (`compose/validator-sentry-tmkms/`, validator host)

```
/root/<gno_dir>/
├── docker-compose.yml            # static, compose/validator-sentry-tmkms/docker-compose.yml
├── .env                          # IMAGES, MONIKER(_*), PERSISTENT_PEERS(_*), TMKMS_CHAIN_ID...
├── sentry/
│   ├── entrypoint.sh, config.toml, genesis.json   # pushed by hand — see DEPLOYMENT_RUNBOOK.md
│   └── gnoland-data/
├── validator/
│   ├── entrypoint.sh, config.toml, genesis.json   # pushed by hand
│   ├── otel/otel-config.yaml
│   └── gnoland-data/
│       └── secrets/
│           ├── node_key.json         # 🟠 back up (P2P identity)
│           └── priv_validator_key.json  # deletable once tmkms confirmed + consensus.key backed up
└── tmkms/                         # staged by setup-tmkms.yml, NOT by hand
    ├── tmkms.toml                 # regenerable (rendered by the role)
    ├── run/                       # ephemeral socket dir — never back up
    └── secrets/
        ├── consensus.key          # 🔴 back up — THE validator key
        ├── consensus_state.json   # 🔴 back up — anti-double-sign gate
        └── kms-identity.key       # 🟡/🟠 back up — regenerable but convenient
```

### Two-host TCP deploy — signer host (`compose/tmkms-alone/`)

```
/root/<gno_dir>/                   # gno_dir here is just a directory name —
│                                  # no gnoland node runs on this host
├── docker-compose.yml            # static, compose/tmkms-alone/docker-compose.yml
├── tmkms.toml                     # regenerable (rendered by setup-tmkms.yml)
├── kmsgen.go                      # pubkey derivation helper, staged by the role
└── secrets/
    ├── consensus.key              # 🔴 back up — THE validator key (copied in from the validator host, §4 step 2)
    ├── consensus_state.json       # 🔴 back up — anti-double-sign gate
    └── kms-identity.key           # 🟠 back up — TCP identity (= TMKMS_ALLOWED_KMS_PUBKEYS)
```

The validator host in this topology only needs `compose/validator-alone/`
with `TMKMS_*` filled in — no `tmkms/` directory there at all.

---

## 10. Repointing tmkms at a new chain (new `chain_id`)

Typical case: you copied `/root/gno-<oldchain>/` to `/root/gno-<newchain>/`
to bring up a new testnet. Everything under `tmkms/` still describes the
**old** chain. Five things are chain-bound and must be dealt with; one is
not.

| Item | Chain-bound? | What to do |
|---|---|---|
| `tmkms/tmkms.toml` | ✅ `chain_id` appears **3×** (`[[chain]].id`, `providers.softsign.chain_ids`, `[[validator]].chain_id`) | re-render (playbook) or `sed` all three — a single leftover breaks signing |
| `tmkms/secrets/consensus_state.json` | ✅ high-water mark (H/R/S) of the **old** chain | **delete it** — tmkms recreates it at height 0 |
| `tmkms/secrets/consensus.key` | ⚠️ depends | new validator identity → delete + reslice from the new `priv_validator_key.json`; same identity reused → keep as is |
| `.env` → `TMKMS_CHAIN_ID` | ✅ | set to the new chain id |
| `validator/gnoland-data/{db,wal,config,genesis.json}` | ✅ old chain data | wipe, drop in the new `genesis.json` |
| `tmkms/secrets/kms-identity.key` | ❌ transport identity, not chain state | keep (TCP: `TMKMS_ALLOWED_KMS_PUBKEYS` stays unchanged) |

**Why `consensus_state.json` is the one that always bites:** tmkms records
the highest height it ever signed and refuses anything `<=` it. The copied
file says "already signed height 120000"; the new chain starts at height 1,
so tmkms refuses every request and the validator never signs — with no
obvious error on the gnoland side. Same reason `devnet/reinit-chain.sh`
deletes it on every chain reset.

> ⚠️ Deleting `consensus_state.json` is safe **only** when the chain is
> genuinely different (different `chain_id`) or has been reset from genesis.
> Never do it on a live chain the key is already signing — that is exactly
> the double-sign the file exists to prevent (§5 golden rule).

### Procedure — same-host UDS sidecar

```bash
cd /root/<gno_dir>            # the freshly copied directory
docker compose down

# 1. New chain identity everywhere
NEW_CHAIN=$(jq -r .chain_id validator/genesis.json)   # authoritative source
sed -i "s/TMKMS_CHAIN_ID=.*/TMKMS_CHAIN_ID=${NEW_CHAIN}/" .env

# 2. Wipe the old chain data (NOT gnoland-data/secrets/)
rm -rf validator/gnoland-data/{db,wal,config}
printf '{"height":"0","round":"0","step":0}\n' \
  > validator/gnoland-data/secrets/priv_validator_state.json

# 3. Drop the old signer state — the step everyone forgets
rm -f tmkms/secrets/consensus_state.json

# 4. New validator identity? (usually yes for a new testnet)
#    a) generate fresh gnoland secrets in validator/gnoland-data/secrets/
#       (`gnoland secrets init -validator-key-type ed25519` from gno v1.9.0 on,
#       see DEPLOYMENT_RUNBOOK.md §1), then:
rm -f tmkms/secrets/consensus.key     # the reslice is `creates:`-guarded (§7):
                                      # without this, the OLD key is kept silently
#    b) reusing the same consensus key on the new chain? skip step 4 entirely.

# 5. Re-render tmkms.toml + reslice, with the new chain id
ansible-playbook -i inventory.yaml setup-tmkms.yml \
  -e target=gno-validator -e tmkms_chain_id="${NEW_CHAIN}"

docker compose up -d
```

No Ansible on that host? Steps 1-4 are unchanged; for step 5 patch the three
occurrences by hand and reslice:

```bash
sed -i "s/\"<oldchain>\"/\"${NEW_CHAIN}\"/g" tmkms/tmkms.toml
grep -c "${NEW_CHAIN}" tmkms/tmkms.toml    # must print 3

jq -e '.priv_key["@type"] == "/tm.PrivKeyEd25519"' \
  validator/gnoland-data/secrets/priv_validator_key.json >/dev/null \
  || { echo "not ed25519: stop, tmkms cannot sign that key" >&2; false; } &&
jq -r '.priv_key.value' validator/gnoland-data/secrets/priv_validator_key.json \
  | base64 -d | head -c 32 | base64 -w0 > tmkms/secrets/consensus.key
chmod 600 tmkms/secrets/consensus.key
```

### Procedure — dedicated TCP signer host

Same five items on the signer host (`/root/<gno_dir>/{tmkms.toml,secrets/}`,
no `tmkms/` prefix — see §9), plus what the transport pins:

- `consensus.key` is **never** resliced locally there: reslice on the
  validator host and `scp` it over again (§4 step 2) if the identity changed.
- `addr = "tcp://<peer-id>@<validator-ip>:26659"` — a new deployment means a
  new `node_key.json`, so the **peer-id changes**. Re-run the role with the
  new `-e tmkms_validator_peer_id=` / `-e tmkms_validator_ip=`.
- `kms-identity.key` kept ⇒ `TMKMS_ALLOWED_KMS_PUBKEYS` on the validator is
  unchanged. Regenerated ⇒ re-derive the pubkey and update it, or the
  validator rejects the signer.

### Verify

```bash
jq -r .chain_id validator/genesis.json      # ─┐ the three must be identical
grep -m1 '^id' tmkms/tmkms.toml             #  │
grep TMKMS_CHAIN_ID .env                    # ─┘

docker compose logs -f tmkms       # "signed Prevote/Precommit ... at h/r/s"
docker compose logs -f validator   # "Committed state", height climbing from 1
```

| Symptom | Cause |
|---|---|
| tmkms connects, gnoland never gets a signature, height stuck | stale `consensus_state.json` (step 3 skipped) |
| tmkms logs a chain-id / unregistered-chain error | one of the 3 `chain_id` occurrences in `tmkms.toml` still points at the old chain, or `TMKMS_CHAIN_ID` disagrees with `genesis.json` |
| validator absent from the set while tmkms signs happily | old `consensus.key` reused while the new genesis holds a different pubkey (step 4 skipped) |
| TCP only: signer dials but is rejected | peer-id pin or `TMKMS_ALLOWED_KMS_PUBKEYS` still from the old deployment |

---

## 11. Switching to gnokms (same key)

[gnokms](https://github.com/gnolang/gno/tree/master/contribs/gnokms) is gno's own
remote signer. It signs with a key held in a gnokey keybase. Upstream rates it
alpha (`gno.land/cmd/gnoland/TMKMS.md` in gno); in gno v1.8.1 it decrypts the
key on every signature (about 200 ms each, fixed upstream by gnolang/gno#6587,
not yet released). It ships in the `ghcr.io/gnolang/gno/gnocontribs` image.

> **Status:** keep tmkms for a validator with material stake. Upstream says
> gnokms is not for material stake, and it has no double-sign guard of its own
> (below). This section is the tested procedure for the day that changes, and
> for testnets.

What differs from tmkms:

| aspect | tmkms | gnokms |
| --- | --- | --- |
| who dials | tmkms dials the node (`TMKMS_LISTEN_ADDR`) | the node dials gnokms (`GNOKMS_SERVER_ADDR`) |
| key | softsign `consensus.key` (32-byte seed) | gnokey keybase, password-encrypted |
| double-sign state | tmkms `consensus_state.json` | the node's `priv_validator_state.json` (gnokms keeps none) |
| TCP auth | `TMKMS_ALLOWED_KMS_PUBKEYS` | `gnokms auth` + `GNOKMS_AUTHORIZED_KEYS` |

The validator keeps its key and its address: no on-chain change. gnoland refuses
both signers at once, so the node only ever talks to one.

**gnokms itself has no double-sign guard.** It signs whatever an authorized
client sends; only the node's state file stops a second vote, and only for
requests that go through that node. Anyone holding the validator's
`node_key.json` (the identity gnokms authorizes on TCP) or able to write to its
Unix socket can get conflicting signatures. So: keep the socket directory
`0700`, owned by the uid both containers run as, and mounted only into the
validator and gnokms; on TCP, open the gnokms port to the validator's address
only; protect `node_key.json` like the consensus key. tmkms checks height,
round and step itself; gnokms does not (upstream work, not released).

**The sign state does not follow on its own.** In tmkms mode the node leaves
`priv_validator_state.json` untouched, so it is stale at the switch. Copy the
last signed height and round across, with both signers and the node stopped.
Step numbers differ: tmkms 0/1/2 (propose/prevote/precommit), gnoland 1/2/3.
Write the highest step, so the node never signs that height and round again.

Procedure (rehearsed on the devnet: `make gnokms-import`, `make switch-to-gnokms`,
`make switch-to-tmkms`, see `devnet/signer-switch.sh`):

0. Under gnosupervisor with `prepare_only: false` (the automatic switch,
   tmkms only): set `prepare_only: true` for the validator in the inventory
   and run `install-gnosupervisor.yml` first. The role reads the signer at
   each run only; a validator moved to gnokms by hand would keep switching
   on its own at the next halt. Then check that the running container
   has the flag: `docker inspect <validator container> --format '{{.Args}}'`
   shows `--prepare-only`. With `gnosupervisor_recreate: false` the run only
   stages the files and does not recreate the container; run
   `docker compose up -d --no-deps validator` in the node's dir yourself
   (without `--no-deps validator`, compose would also touch the dir's other
   services: the sentry, tmkms). Go on to step 1 only
   once `--prepare-only` is there.
1. Import the key: build `tools/gnokms-import-key` against the gno version the
   node runs, then
   `gnokms-import-key -tmkms-key consensus.key -expect-address <g1 validator address> -home <keybase>`.
   It refuses a key whose address differs. Store the keybase password in a
   `0600` file that ends with a newline (gnokms reads one line).
2. TCP only: `gnokms auth generate`, note `gnokms auth identity -raw` (the
   bare `gpub1…` key for `GNOKMS_AUTHORIZED_KEYS`), and
   `gnokms auth authorized add <gnoland secrets get node_id.pub_key>`.
3. Stop tmkms, then the validator. Disable tmkms where it runs (its
   `restart: always`, or its systemd unit, possibly on another host) and check
   that no tmkms process is left. Only then touch a state file.
4. Write `gnoland-data/secrets/priv_validator_state.json` as
   `{"height": "<tmkms height>", "round": "<tmkms round>", "step": 3}` from
   tmkms's `consensus_state.json`. Keep a copy of both files. Write to a
   temporary file, `sync` it, rename it into place, then `sync` the directory,
   so a power cut cannot bring the old file back.
5. In `.env`: empty `TMKMS_*`, set `GNOKMS_SERVER_ADDR` (and
   `GNOKMS_AUTHORIZED_KEYS` on TCP). Under gnosupervisor the override
   replaces `/entrypoint.sh`, so `.env` does not reach `config.toml`: edit
   `gnoland-data/config/config.toml` yourself (empty
   `consensus.priv_validator.tmkms_listener.*`, set
   `consensus.priv_validator.remote_signer.server_address`, and on TCP
   `consensus.priv_validator.remote_signer.tcp_authorized_keys` to the
   `GNOKMS_AUTHORIZED_KEYS` value). With `compose/validator-alone` you can
   roll the role back (`state: absent`) first instead: its entrypoint then
   reads `.env`. Not with `compose/validator-sentry-tmkms`: its
   `docker-compose.yml` sets `TMKMS_LISTEN_ADDR` itself and passes no
   `GNOKMS_*`, so `.env` never turns gnokms on there. The plain entrypoint
   sets tmkms mode again or, with `TMKMS_CHAIN_ID` empty, fails to set it and
   still starts gnoland, which then signs with the local key file if there is
   one. There, edit `config.toml` under gnosupervisor; never start the plain
   setup before you have replaced the validator's `TMKMS_*` lines in
   `docker-compose.yml` with the `GNOKMS_*` ones of
   `compose/validator-alone/docker-compose.yml`. Start gnokms
   (`gnokms gnokey <key> -home <keybase> -listener <addr> -insecure-password-stdin < <password file>`),
   then the validator.
6. Check: the start log shows the remote signer, our address precommits in each
   new block, missed blocks back to the usual rate.
7. Keep tmkms disabled (step 3). It cannot sign while the node does not
   listen for it, but a restarted tmkms is one config change away from a
   second signer.

Rollback: stop gnokms and the validator, write tmkms's `consensus_state.json`
from the node's `priv_validator_state.json` as
`{"height": "<node height>", "round": "<node round>", "step": 2, "block_id": {"hash": "<64 x F>", "parts": {"total": 1, "hash": "<64 x F>"}}}`,
restore the `TMKMS_*` values (under gnosupervisor, in `config.toml`: empty
`consensus.priv_validator.remote_signer.*` and set the `tmkms_listener` fields
back, as in step 5; if step 5 replaced the `TMKMS_*` lines of
`docker-compose.yml`, put them back and remove the `GNOKMS_*` ones first, or
the plain setup starts with no external signer), start tmkms then the
validator. The placeholder
`block_id` matches no real block, so tmkms refuses both a block vote and a nil
vote at that height and round; with `"block_id": null` it would accept a nil
precommit there. In both directions, never write a state that is behind the
one already in the destination file.

Never: run the same key on two nodes; reset either state file on a live chain;
switch during a halt or an upgrade window.

---

## References

- `roles/tmkms/README.md` — role internals, variables.
- `roles/snapshotter/README.md` — snapshot capture/push/restore, S3 lifecycle.
- `tmkms-lab/README.md` — full 2-VM TCP walkthrough + its own backup table.
- `.claude/tmkms-migration-plan.md` — design rationale, decisions, pitfalls log.
- `.claude/tmkms-tcp-test-runbook.md` — TCP-specific test runbook.
