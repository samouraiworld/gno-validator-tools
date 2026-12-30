# Role: gnosupervisor

Runs compose-deployed gnoland nodes under
[gnosupervisor](https://github.com/samouraiworld/gno-node-supervisor). The
supervisor starts `gnoland` as its child and picks the release from the chain's
upgrade ledger. At a halt voted by GovDAO, it prepares and verifies the next
release. When asked, it also heals a stuck node.

The role changes no node file. For each node, it writes a
`docker-compose.override.yml` next to the node's own `docker-compose.yml`.
Docker compose merges the two files. The service keeps its name, deploy dir,
ports, `gnoland-data` and `genesis.json`. Only the image and the command change.
`snapshot.sh` (roles/snapshotter) keeps working, and so does `autoheal.sh`
(roles/autoheal) on a node the supervisor does not heal, because they act on
the same service in the same dir.

## What the role does

Per host (`gnosupervisor_enabled: true` and `gnosupervisor_nodes`):

0. Checks the host prerequisites of the release check (see "Release check
   sandbox"): Landlock in `/sys/kernel/security/lsm`, and Docker running with
   its seccomp profile and without userns-remap (`docker info`). A host
   without them fails before any change. Distinct deploy dirs of a host need
   distinct last components (compose names its project after it). Several
   nodes may share one dir (e.g. `sentry` and `validator` in
   `compose/validator-sentry-tmkms/`): each `dir` and `service` pair once,
   each data dir once (set `data_dir`: the default `<dir>/gnoland-data` would
   be shared), each `metrics_bind` once.
1. Pulls the published supervisor image, pinned by digest
   (`gnosupervisor_image`, by default gno-node-supervisor v0.4.1). With
   `gnosupervisor_image` set to `""`, it builds one on the host instead from a
   pinned commit (`gnosupervisor_version`, `deploy/Dockerfile`), with the tag
   `gnosupervisor:<commit>`; if the tag already exists with the same revision
   label, the build is skipped.
2. Pauses the host's snapshot and autoheal timers while it changes a node,
   refuses to act while a snapshot or an autoheal run is in progress, and
   starts the paused timers again at the end, even after a failure. The paused
   timers are written to `/var/lib/gnosupervisor/paused-timers` first, so a run
   killed halfway leaves them for the next run to start. Only timers still
   installed and enabled are started again: a timer turned off (disabled) by
   the role or the operator stays off.
3. For each node with `state: present`:
   - checks the node is deployed and that its `gnoland-data/config/config.toml`
     is one the supervisor runs: pebbledb, `halt_height = 0`,
     `skip_upgrade_height = 0`, RPC on TCP port 26657;
   - admits a validator only under the conditions of "Not supported yet"
     (admission checks at each run, not a runtime interlock):
     `heal: false`, `snapshot_restore: false`, no snapshot, autoheal or
     restore script in its dir, no snapshot or autoheal unit on the host,
     exactly one external signer in its `config.toml`, and `prepare_only:
     true` unless that signer is tmkms;
   - refuses a node declared `sentry` or `snapshotter` that signs, whatever
     its labels say: its `config.toml` sets a remote signer
     (`consensus.priv_validator.remote_signer.server_address`, or
     `tmkms_listener.listen_addr` in the tmkms fork; parsed as TOML), or its
     RPC `/status` reports a voting power above 0 (a validator with a local
     key). The voting power counts only once the node has caught up: a node
     still catching up is refused (run again later), and so is a running node
     whose RPC does not answer. A node whose container does not run, or whose
     RPC does not answer or is catching up, is refused unless it has
     `not_signing_confirmed: true`; a voting power above 0 is always refused. A refusal stops the
     run for the whole host: set `state: absent` or fix that node first;
   - refuses a `version_check_user` uid or gid that a user, a group or a
     process of the host has (`getent`, `ps`);
   - after rendering the override, refuses a `docker-compose.yml` that widens
     the merged container (privileged, other capabilities, a host namespace,
     devices, `seccomp`/`apparmor` options, shared namespaces, `volumes_from`,
     `sysctls`, `use_api_socket`, `post_start`/`pre_stop`, `configs`/`secrets`,
     another `tmpfs` and the like, another `pids_limit`, `read_only` or user). gnoland
     runs as root, so the only read-write mounts allowed are the data dir and
     the release cache (and a validator's `signer_socket_dir`, the signer's
     socket dir, when set); read-only mounts must be files under the node's
     dir, neither in nor around another node's data dir, a signer socket dir
     or the dir that holds it (the signer's own dir, unless it is a deploy
     dir);
   - downloads the upgrade ledger from a pinned gno commit and checks its sha256;
   - creates `gnosupervisor.env` (mode 0600, empty) if it is missing, and,
     with `gnosupervisor_webhook_url` set, writes the node's webhook URL file
     (see "Alert webhook");
   - renders its block of the override (the file holds one block per
     supervised service of the dir; the node's run rewrites its own block
     and writes the others as it finds them in the file; see "Several nodes
     in one dir"), checks it with `docker compose config`, then runs
     `docker compose up -d --no-deps <service>`. Compose recreates the container
     when the override, the image or the ledger changed (the ledger's sha256 is
     a label), and leaves it alone otherwise. Just before, it refuses when the
     supervisor's state file records a switch or a restore in progress (a
     recreate would stop it halfway). The role never starts a stopped
     container, or one removed by `docker compose down`: when its files
     changed it is recreated with `--no-start` and stays stopped (an operator
     stop: a validator in maintenance, a prepare-only halt, a key move). Start
     it by hand. `heal: true` on a stopped node fails the run. A run killed
     during the recreate can leave no container: run
     `docker compose up -d --no-deps <service>` by hand.
   - after a recreate, waits until the supervisor runs and has started gnoland
     (status `running`, no restart, `release check sandbox ready` and
     `starting gnoland` logged since its start, `--heal` as asked). If it does
     not within `gnosupervisor_ready_timeout` (300 s), the run fails; it fails
     at once when the supervisor logs that the release check cannot run. A
     running container the run did not recreate (a rerun) must run the
     supervisor image with `--heal` as asked, have logged `release check
     sandbox ready` since its last start (unless its first log lines rotated
     out: a warning then) and have stayed up 30 s (a crash loop fails; a
     Docker restart does not). The line must say `"landlock":true` and
     `"same_user":false`. The
     Ansible autoheal units are never left retired beside a node the
     supervisor does not heal, nor in place beside one it heals.
   - on any failure after a change, puts the previous override back, and the
     previous ledger if the previous override was made for it (a copy that
     failed the pin stays replaced). It brings the container back to them
     only if the run had brought it in line (`docker compose up`); a
     container the run never recreated keeps running the previous files, so
     a refused `docker-compose.yml` is never applied by the rescue. A new
     ledger copy (none before) is removed only once no container mounts it:
     the failed container keeps restarting until the rescue recreates it,
     and Docker would make a dir of a missing bind source. A
     container that was not running stays not running. If the run was putting the autoheal units
     back, it retires them again once the container heals again, and says so
     when it cannot.
4. For each node with `state: absent`: removes its block of the override (the
   file when no other block is left), recreates the container with its plain
   image, then removes its ledger copy once no container mounts it. A failure
   puts the override and the ledger back, as above. It refuses
   during a switch or a restore, and, unless the node has
   `plain_image_confirmed: true`, when the supervisor's state file records a
   live switch, a pending halt or a stop the operator lifts (see "Rollback").
   These checks run at the start and again just before the recreate.

The container runs as root, like the plain gnoland containers, so the root-based
snapshot, restore and autoheal scripts keep working. It drops every capability
and adds back only `CAP_SETUID` and `CAP_SETGID`, for the release check (below).
It has a read-only root filesystem, `no-new-privileges` and a limit of 512
tasks. It restarts at most 5 times (`on-failure:5`) and gets 75 s to stop.

## Release check sandbox

Before it uses a release, the supervisor runs the downloaded `gnoland` once
(`gnoland version`) to check the version compiled into it (gno-node-supervisor
`README.md`, "Artifacts"). From `05ef534` that run is sandboxed: it runs as
`version_check_user` (default `61000:61000`), with no capability,
`no_new_privs`, Landlock, a seccomp filter and limits. The role:

- passes `--version-check-user=<version_check_user>`, by default `n:n` with
  `n` in 61000-61183 derived from the node's dir and service (two nodes may
  collide: the play fails, set it on one). One per node: the check's
  thread limit counts every task of that uid on the host. Never root, never
  `65534` (nobody), never in systemd's dynamic user range (61184-65519), and
  no uid or gid a user, a group or a process of the host has.
- gives the container `CAP_SETUID` and `CAP_SETGID` to switch to that user.
  gnoland does not get them: the supervisor starts it through a relay that
  drops every capability and sets `no_new_privs`. gnoland therefore runs as
  root with no capability: `gnoland-data` must belong to root (as in the
  plain setup), and it cannot bind a port below 1024.
- accepts only a short list of flags in `extra_args` (see "Variables"), so
  none can weaken the sandbox (`--version-check-same-user`,
  `--version-check-without-landlock`) or point it at a file gnoland can
  write (`--release-policy`).
- checks Landlock and Docker seccomp on the host first, and requires the log
  line `release check sandbox ready` after the start. Without that line the
  node would run, but every release would be refused at the next halt
  (`halt-not-ready`).

The role refuses to replace a `docker-compose.override.yml` it did not write,
or a `gnosupervisor-upgrades-<service>.json` that is not a regular file.

## Several nodes in one dir

Several services of one deploy dir can run under the supervisor, for example
`sentry` and `validator` in `compose/validator-sentry-tmkms/`. Each node gets
its own supervisor, release cache, release check uid and data dir (set
`data_dir` on each: the default `<dir>/gnoland-data` would be shared, which the
role refuses). No data dir, release cache or `signer_socket_dir` of the host
may be, hold or sit in another, as written and (data dirs) once links are
resolved. In a shared dir, service names must read as strings in YAML (not
`yes`, `on`, `null`, `123`, `1e3` and the like).

- One override file per dir, one block per supervised service. A node's run
  rewrites only its own block and writes the others exactly as it finds them
  in the file: a node whose checks fail never puts another node's new
  settings in place, and its rescue puts the whole previous file back.
- With one block, the file is the template's output as it is. With several,
  it is a header (with the role's marker) and the blocks as JSON with sorted
  keys, without comments (JSON is YAML that compose reads, and its strings
  stay strings): every node's run writes the same bytes, so a rerun changes
  nothing. Going from one form to the other changes no setting of
  the blocks already there: compose does not recreate their containers.
- `state: absent` on one node removes its block only; the file goes with the
  last block. One block left stays in the several-node form until that
  node's next run writes it back in the single-node form (same settings, no
  recreate).
- Each node has its own ledger copy, `gnosupervisor-upgrades-<service>.json`;
  `gnosupervisor.env` is shared by the dir's nodes. Only a node's own run
  writes its copy, and that run recreates its container when the copy
  changes (the ledger-sha256 label changes). So a run of the sentry never
  changes the file a validator's container mounts: a later Docker restart of
  the validator (a crash, `on-failure`) reads the ledger it was admitted
  with. A node's copy goes when the node is rolled back.
- The copy the dir's nodes shared before (`gnosupervisor-upgrades.json`,
  role versions before per-node copies) stays while a block names it. It is
  removed by the first run after which no block names it and no container
  mounts it. The first run after the upgrade recreates each supervised
  container once (its ledger mount moves to its own copy).
- Each node's run acts on its own service only (`docker compose up --no-deps
  <service>`).
- A block is kept only for a service that `gnosupervisor_nodes` lists in the
  same dir (any state). A block of a node taken out of the inventory, or
  written by hand, fails the run before any change: list the node again
  (`state: absent` rolls it back), or delete its block by hand (the file if
  no block is left) and run `docker compose up -d --no-deps <service>`.
- While a validator is supervised on the host, the role refuses to put the
  Ansible autoheal units back (heal going off on a node they healed): roll
  the validator back first. "Supervised" means `gnosupervisor_nodes` lists a
  validator with `state: present`, or Docker has a container (running or
  not) that runs the supervisor with `--role=validator`, whatever the
  inventory says (see "Not supported yet").

## One healer per node

Once the supervisor heals a node, Samourai stops using Ansible autoheal on it.
The supervisor's heal replaces both parts of autoheal: a restart, then, on a
sentry with `snapshot_restore: true`, a snapshot restore (gno-node-supervisor
`docs/heal.md` and `docs/restore.md`).

The Ansible autoheal units (`gno-autoheal-check.timer` and `.service`,
roles/autoheal) heal exactly one node per host: the node whose dir the unit
runs `check-stuck.sh` from (`ExecStart`), when the `autoheal.sh` in that dir
names the node's service (on a sentry host: the sentry, never the
snapshotter). An `autoheal.sh` left in another dir by an earlier install does
not count. The role fails if the unit is installed but systemd has not loaded
its current file (run `systemctl daemon-reload`), or if its `ExecStart` does
not run `<dir>/check-stuck.sh` directly: it cannot tell then which node the
timer heals.

- When a node with `heal: true` is that node, the role retires the units
  before it changes the container (the timers are paused during the run
  anyway): it writes the marker `/var/lib/gnosupervisor/autoheal-timer-off`
  (the node, and whether the timer was enabled), stops and disables the timer,
  then moves both unit files out of `/etc/systemd/system` to
  `/var/lib/gnosupervisor/autoheal-units/`. Neither a hand `systemctl start`
  nor an `enable` can then run autoheal beside the supervisor. If the
  container does not end up running the supervisor with `--heal`, the run
  fails and brings the previous files back; the units then go back unless
  the container, as it runs at that point, is the supervisor with `--heal`.
  The rescue leaves the container as it is while the state file records a
  switch or a restore. A run killed halfway leaves the marker: the next run
  finishes the job.
- When heal is turned off again, or the node goes back to `state: absent`, the
  role moves the units back and enables the timer only if it was enabled
  before. A unit that roles/autoheal installed again meanwhile wins over the
  parked copy.
- On any other node (for example the snapshotter), the role never touches the
  units.
- Do not run `install-autoheal.yml` on a host where the supervisor heals: it
  installs the units again. If you do, run `install-gnosupervisor.yml` again
  right after; it retires them again.

- On that node, `prepare_only: false` needs `heal: true`. `check-stuck.sh` does
  not recognise a voted halt: after an automatic switch, the node waits at the
  halt with its RPC up until 2/3 of the power has switched (possibly hours),
  and the timer would restore a snapshot taken below the halt. In
  prepare-only, the node stops at the halt and the timer takes no action on a
  stopped node.
- Write `dir` exactly as `autoheal_deploy_dir` (no trailing slash). The role
  resolves both paths to find the healed node, then fails if the two are
  spelled differently (for example through a symlink).

With `gnosupervisor_recreate: false`, the role only stages the files, leaves the
autoheal units as they are, and refuses `heal: true` and `state: absent`.

## Operator README

Each dir with a supervised node gets `<dir>/README.md` (root, mode 0644),
written at the end of every run from the dir's `gnosupervisor_nodes` entries:
what runs there, the commands at a voted halt in update order (validator
last), a rolling patch (ledger pin bump), taking a node out with the
operator's hold (validator failover, planned removal), rollback, after a
reboot, the alerts and metrics to watch, and its limits. It holds no
secret. No handler and no compose file refers to it: a run where only the
README changes recreates no container. The role refuses to run while a
`<dir>/README.md` it did not write (no marker on its first line) sits in a dir
with a supervised node; move that file aside first. When no node of the dir is
left (`state: absent` on each), the role removes its README. A dir taken out
of the inventory keeps its last README, and a failed run writes no README:
both stay as they were until a run succeeds. Render test:
`ansible-playbook roles/gnosupervisor/tests/readme-render.yml`.

## Variables

The full list, with comments, is in `defaults/main.yml`. Set them per host
(host_vars), never as play vars.

| Variable | Default | Meaning |
| --- | --- | --- |
| `gnosupervisor_enabled` | `false` | opt-in per host |
| `gnosupervisor_nodes` | `[]` | one entry per gnoland instance (below) |
| `gnosupervisor_image` | v0.4.1 `ghcr.io/samouraiworld/gno-node-supervisor@sha256:ec21227c…` | published image `name@sha256:…`; `""`: build on the host |
| `gnosupervisor_version` | `fa114895…` (v0.4.1) | build fallback only: gno-node-supervisor commit the image is built from when `gnosupervisor_image` is `""` |
| `gnosupervisor_webhook_url` | `""` | alert webhook URL, from Ansible Vault; `""`: `gnosupervisor.env` (see "Alert webhook") |
| `gnosupervisor_ledger_gno_commit` / `gnosupervisor_ledger_sha256` | required | pinned upgrade ledger; set both together |
| `gnosupervisor_recreate` | `true` | run `docker compose up -d` for each node |
| `gnosupervisor_allow_unguarded` | `false` | lifts the validator conditions; tests only (see "Not supported yet") |
| `gnosupervisor_signer_network_peers` | `[tmkms, gnokms, otel-collector]` | services that may share a compose network with a validator whose tcp signer address is not loopback (see "Not supported yet") |
| `gnosupervisor_pids_limit` | `512` | task limit of each supervised container (512 or more) |
| `gnosupervisor_ready_timeout` | `300` | seconds to wait after a recreate for the supervisor to start gnoland |
| `gnosupervisor_gnoland_args` | as the plain entrypoint | flags after `--` for `gnoland start` |

Keys of a `gnosupervisor_nodes` entry:

| Key | Default | Meaning |
| --- | --- | --- |
| `service` | required | compose service name (`sentry`, `validator`, `snapshotter`) |
| `dir` | required | the node's deploy dir (holds its `docker-compose.yml`); several services of one dir may be supervised (see "Several nodes in one dir") |
| `role` | required | `sentry`, `snapshotter` or `validator`; `validator` exactly for the `validator` service |
| `state` | `present` | `absent`: back to the plain setup |
| `data_dir` | `<dir>/gnoland-data` | in `compose/validator-sentry-tmkms/`: `<dir>/sentry/gnoland-data` or `<dir>/validator/gnoland-data`; one node per data dir |
| `prepare_only` | `true` | at a halt, prepare and stop; the operator switches; `false` on the autoheal timer's node needs `heal: true`; `false` on a validator needs tmkms as its signer (see "Not supported yet") |
| `switch_after` | `[]` | validator only: RPC URLs of its sentries, as its container reaches them; at a voted halt it starts the new release after them (see "A validator after its sentries") |
| `switch_wait` | `""` | how long it waits for them before it switches all the same: `90s`, `10m`, `1h`, `0` for no limit; empty: the supervisor's default, `10m` |
| `heal` | `false` | the supervisor restarts the node when it is stuck; retires the autoheal units if they heal this node |
| `snapshot_restore` | `false` | sentry with `heal: true` only: restore a snapshot when a restart does not unstick the node |
| `snapshot_source` | `""` | `https://` URL of the snapshots (host, port, path); empty: the supervisor's default, `https://snapshots.gno.land` |
| `trusted_peers` | `""` | peer IDs whose heights count for heal |
| `node_name` | `<host>-<service>` | the node's name in alerts |
| `metrics_bind` | `""` | `127.0.0.1:<port>` to publish Prometheus metrics (localhost only: docker ports bypass ufw); one node per address |
| `stuck_after`, `max_restarts_per_hour` | `10m`, `3` | heal settings (at least `1m` and `1`) |
| `missed_blocks_alert`, `downtime_alert_after` | `20`, `5m` | validator alerts |
| `allow_validator` | `false` | must be `true` for `role: validator` (see "Not supported yet") |
| `signer_socket_dir` | `""` | validator only: the host dir under `dir` that `docker-compose.yml` mounts read-write for the external signer's unix socket (e.g. `<dir>/tmkms/run`, never `<dir>/tmkms`, which holds its keys); it must hold sockets only (no file, no subdir), and its real path must stay under `dir` and neither be, hold nor sit in any data dir or release cache of the host; that real path is allowed read-write besides the data dir and the cache |
| `version_check_user` | `n:n`, n in 61000-61183 from dir and service | `uid:gid` of the release check, one per node; never 0, 65534 or 61184-65519, no host user, group or process |
| `not_signing_confirmed` | `false` | a sentry or snapshotter whose container does not run, whose RPC does not answer or that is catching up: `true` once you know it holds no validator key |
| `extra_args` | `[]` | more `gnosupervisor run` flags, each `--name=value`, only `--platform`, `--registry`, `--max-restarts`, `--poll-interval`, `--halt-confirm-after`, `--restore-after`, `--max-restores-per-day`, `--restore-confirm-after`, `--backups-keep`, `--min-free-after-restore`, `--continue-after-halt`, `--max-plausible-gap`, `--max-restore-regression`, `--snapshot-expand-ratio` (not `--stop-timeout`: `stop_grace_period` is 75 s) |
| `plain_image_confirmed` | `false` | `state: absent` after a live switch, with a pending halt or an operator stop: `.env` `IMAGES=` is the release the node must run |

## Alert webhook

The supervisor posts its alerts to one webhook URL, which carries a token.
It is never in the repository in plain text. Two forms, one per host:

- `gnosupervisor_webhook_url: ""` (the default): fill
  `GNOSUPERVISOR_WEBHOOK_URL=` in `<dir>/gnosupervisor.env` on the host (mode
  0600, shared by the dir's nodes), then recreate each node: `docker compose
  up -d --no-deps <service>`. The supervisor removes the variable before it
  starts gnoland, so gnoland cannot read the URL; `docker inspect` shows it.
- `gnosupervisor_webhook_url` set to an `https://` URL (with a host,
  printable ASCII, 8191 characters at most), encrypted with Ansible Vault
  (`ansible-vault encrypt_string`) in the host's vars: the role writes
  `<dir>/gnosupervisor-webhook-url-<service>` (one line, root, mode 0600, no
  task logs it), mounts it read-only at `/etc/gnosupervisor/webhook-url` and
  passes `--webhook-url-file`. The override sets `GNOSUPERVISOR_WEBHOOK_URL`
  empty over `gnosupervisor.env` (the supervisor refuses both). A container
  older than its file (a changed URL, or a run that failed before the
  recreate) is recreated: the role compares the file's mtime with the
  container's creation time, so never edit or restore the file by hand. Once every node of the host ran without error,
  the role removes the `GNOSUPERVISOR_WEBHOOK_URL=` line from each dir's
  `gnosupervisor.env` (not with `gnosupervisor_recreate: false`). The URL is
  then out of `docker inspect`, but gnoland, which runs as root like the
  supervisor, can read the file.

Moving a host to the file form takes one run (one recreate of each node). To
go back, fill `gnosupervisor.env` first, then set the variable to `""`: the
run recreates each node with the variable form and removes the files once no
container mounts them. A rolled-back node (`state: absent`) loses its file
the same way. Without the variable, the run warns about each dir whose
`gnosupervisor.env` sets no URL (no alert is sent there).

Example host_vars for a sentry host, phase 1:

```yaml
gnosupervisor_enabled: true
gnosupervisor_ledger_gno_commit: "<gno commit whose ledger records every halt crossed>"
gnosupervisor_ledger_sha256: "<sha256 of that upgrades.json>"
gnosupervisor_nodes:
  - { service: snapshotter, dir: /root/gnoland1-snapshotter, role: snapshotter }
```

Sentry and validator of one `compose/validator-sentry-tmkms/` dir (the
validator signs through tmkms, whose socket dir the compose file mounts):

```yaml
gnosupervisor_nodes:
  - service: sentry
    dir: /srv/gno
    role: sentry
    data_dir: /srv/gno/sentry/gnoland-data
  - service: validator
    dir: /srv/gno
    role: validator
    allow_validator: true
    data_dir: /srv/gno/validator/gnoland-data
    signer_socket_dir: /srv/gno/tmkms/run
```

## Rollout (design spec 6.1)

Before the first deploy, the pinned ledger must record every halt the chain
has crossed. gno `9f71d6e7` records the halts up to v1.8.0, not v1.9.0. After
the v1.9.0 halt, pin a gno commit whose ledger records it, together with its
sha256 (`sha256sum upgrades.json`). Otherwise the supervisor stops: it finds
the node past a halt its ledger does not know.

1. **Snapshotter node, `prepare_only: true`, heal off.** Watch the logs: the
   node follows the chain, and at the next voted halt you should see
   `alert=halt-scheduled`, then `halt-ready`. At the halt, the node stops; see
   "At a halt" below.
2. **Sentry, `prepare_only: true`.** Same checks. Heal stays off, so the Ansible
   autoheal timer keeps healing the sentry.
3. **Automatic switch** (`prepare_only: false`) on the snapshotter, once one
   halt went well in prepare-only.
4. **Automatic switch and heal on the sentry** (`prepare_only: false`,
   `heal: true`, `snapshot_restore: true`, together: see "One healer per
   node"). This retires that host's Ansible autoheal units. Heal needs trusted
   peers: the sentry's `persistent_peers` count, or set `trusted_peers`.
5. **Validator last**, after one successful halt on the other nodes:
   `role: validator`, `allow_validator: true`, `data_dir` for the nested
   layout and `signer_socket_dir` if its signer's socket dir is mounted, in
   prepare-only, under the conditions of "Not supported yet" below. The
   supervisor never starts or stops tmkms.
6. **Automatic switch on the validator** (`prepare_only: false`), tmkms
   only, once one halt went well with the validator in prepare-only and the
   sentry switching by itself. Set `switch_after` to its sentries in the same
   change, so that it switches after them (see "A validator after its
   sentries"). Heal and snapshot restore stay off. At the halt both switch on
   their own: watch the alerts of both (see the dir's `README.md`, "Update at
   a voted halt").

Each step:

```bash
ansible-playbook -i inventory.yaml install-gnosupervisor.yml --limit <host> --check --diff
ansible-playbook -i inventory.yaml install-gnosupervisor.yml --limit <host>
```

## A validator after its sentries

At a voted halt each supervisor switches its own node. A validator that
starts the new release before its sentries has no peer on it. `switch_after`
makes it wait (`gnosupervisor run --switch-after`, gno-node-supervisor v0.4.1
or later): once its release is ready it stays stopped at the halt until every
URL answers `/status` on the chain, with a version that meets the voted floor
and the halt height (alert `switch-waiting-sentries`). After `switch_wait`
(`10m` by default, `0`: no limit) it switches all the same (alert
`switch-sentry-timeout`). The order is a matter of liveness: tmkms, not the
wait, prevents a double signature. gnoland is stopped during the wait, so
`validator-down` comes too once it passes `downtime_alert_after` (`5m`):
expected, no reason to start a node by hand or to fail over.

The sentries' answers are not authenticated: whoever can change them on the
way can end the wait early or stretch it to `switch_wait`, never choose the
release. Keep the default limit unless the network between them is yours:
with `0`, a sentry that never comes back keeps the validator stopped.

```yaml
# Sentry and validator in one dir (compose/validator-sentry-tmkms):
- service: validator
  # ...
  prepare_only: false
  switch_after: ["http://sentry:26657"]
  switch_wait: 10m      # optional
```

The URLs are read from the validator's container, not from the host:

- **Sentry in the same dir**: `http://<sentry service>:26657`, over the compose
  network the two services share. Nothing to publish. Never
  `http://127.0.0.1:26657`: there it is the validator itself (refused, as are
  `localhost` and the validator's own service name).
- **Sentry in another dir or on another host**: the address of the sentry's
  RPC on a private network. The compose files publish the RPC on the host's
  `127.0.0.1` only, so add a second port to the sentry's `docker-compose.yml`,
  bound to its private address: `"<private ip>:26657:26657"`, then
  `docker compose up -d` on the sentry. Never bind it to `0.0.0.0` or to a
  public address: Docker's published ports bypass ufw, and the RPC would be
  open to the Internet. A private address is not enough by itself: on a cloud
  with 1:1 NAT (AWS, GCP) Internet traffic arrives on it, and on a shared
  private network every neighbour reaches it. Let only the validator's host
  in: the provider's firewall, or a `DOCKER-USER` rule (`docker_user_rules` of
  `roles/ufw`, `TMKMS.md` §4; it filters the interface of the default route
  only, a separate private interface needs its own rule). Then check from
  another machine that the port is closed. On a tunnel (WireGuard), the
  address must exist before Docker starts, or the sentry's container fails to
  start at boot. Otherwise leave `switch_after` empty.

The role checks the values before any change on the host: `http://` or
`https://`, a host, a port and a path only (no credentials, query or
fragment), 16 at most, on a validator only; `switch_wait` as `90s`, `10m`,
`1h` or `0`, and only with `switch_after`. Put no token in the path: it would
show in the container's command line. `switch_after` needs a published
supervisor image of v0.4.1 or later on a validator with `prepare_only: false`.
An image built on the host (`gnosupervisor_image: ""`) is refused whatever its
label says, with `--check` too. A published image older than v0.4.1 (v0.4.0 sees an operator's hold only
at the end of the wait) is refused before any node changes, by the real run
only: `--check` does not read the image's release. The role does not try the
URLs: a name or an address that does not answer shows only at the halt, as
`switch-waiting-sentries`. Try each one
from the validator's network first, with the plain gnoland image of `.env`:

```bash
docker run --rm --pull never --cap-drop ALL --security-opt no-new-privileges --read-only \
  --network "container:$(docker compose ps -q validator)" \
  --entrypoint wget "$(sed -n 's/^IMAGES=//p' .env)" -qO- http://sentry:26657/status | grep -E '"(network|build_version|latest_block_height)"'
```

A run during the wait keeps the new files (it does not take the wait for a
failed start) and ends with a warning, so a wrong URL can be corrected then.

That run also checks the other nodes of the host, and at a halt a sentry can
fail the check that it does not sign: a stopped one (`prepare_only: true`), and
a running one that reports `catching_up: true`, which lasts until the chain
moves if this validator is its only peer. Nodes are handled in the order of
`gnosupervisor_nodes`, and the first refusal stops the run. With the sentry
listed first, the validator keeps the wrong URL, for as long as the halt lasts
with `switch_wait: 0`. So, before that run:

1. Make sure that the sentry holds no validator key. Its `config.toml` must
   name no external signer, and the address of its local key must not be in the
   validator set (`/validators` of an RPC of the chain at its last block). The
   key file is the one `consensus.priv_validator.local_signer` names in that
   `config.toml` (`priv_validator_key.json` by default). It holds the private
   key: print its address only, never the file:

   ```bash
   jq -r .address <data_dir>/secrets/<local_signer>
   ```

2. Only then set `not_signing_confirmed: true` on it, and remove it once the
   sentry has caught up. Step 1 is the proof, not the role: it cannot read the
   voting power of a stopped node, and that of a node catching up is the one at
   its own height (above 0, it is refused all the same).

Keep the sentry first in the list all the same. With the validator first its
URL is corrected, but the run still fails at a stopped sentry, and at a running
one if the chain has not moved yet. The validator then keeps its new
configuration and switches by itself once its wait ends: a failed run is no
reason to start a failover.

To stop the switch itself during the wait, use the operator's hold
(`gnosupervisor hold`, see the dir's `README.md`), not `prepare_only: true`:
the recreated supervisor would exit at the halt, and the run would put the
automatic switch back. The hold takes effect at the next poll; the time on
hold does not count, and the wait starts over once the hold is lifted.

With `prepare_only: true` the flags are left out: the operator's `switch` is
the go-ahead. An automatic validator without `switch_after` is accepted: the
run ends with a warning that names it and the sentries supervised on the same
host. It is a warning because the role cannot tell which sentries, there or
on another host, are the validator's, and because nothing unsafe follows.

## Not supported yet

No lock is shared yet by the supervisor, this role, `snapshot.sh`,
`autoheal.sh` and `restore.sh`. Today the role pauses the timers, which does
not stop a run started by hand or a timer started again by a reboot during
the run. So the role admits a validator (`role: validator`) only when, at
the time of the playbook run, it finds nothing installed that could act on
it without that lock, and refuses it otherwise, naming the dir, the service
and the reason. These are admission checks, run at each playbook run, not a
runtime interlock: they do not prove that the validator cannot sign twice,
and nothing stops a change made on the host after the run.

- `heal: false` and `snapshot_restore: false`: the supervisor never restarts
  or restores it on its own.
- `prepare_only: true` (at a halt it stops and the operator switches), unless
  its signer is tmkms. With tmkms, `prepare_only: false` lets the supervisor
  switch it on its own at a voted halt: it stops the old gnoland and starts
  the new release at the same height, through the same signer, as the
  operator's `switch` and `up -d` do. tmkms keeps the last height, round,
  step and block it signed in its state file (`state_file`), shared by all
  the connections of its process, and refuses a conflicting signature there
  (it signs the same vote again, which is not a double signature), across
  its restarts and while an old gnoland is still connected. gnokms signs the
  bytes it gets; the only check is the `priv_validator_state.json` inside
  each gnoland process, so a gnokms validator stays prepare-only.
- With `prepare_only: false`, no local validator key in the data dir:
  neither `secrets/<local_signer>` (`consensus.priv_validator.local_signer`
  in `config.toml`) nor `secrets/priv_validator_key.json` may exist. A
  release that does not know `tmkms_listener` ignores it and signs with that
  file, out of tmkms's sight; without the file it makes a random key that is
  not in the validator set, so the node stops signing instead of signing
  twice. Check that `tmkms/secrets/consensus.key` (on the signer host in
  tcp mode) is backed up (`TMKMS.md`), then remove the file. `secrets` must
  be a plain directory, not a link: through a link the host would check
  other files than the container uses.
- What the role cannot see, and the operator keeps true: exactly one tmkms
  process holds this key, anywhere (a second one, a leftover sidecar after a
  move to two hosts or a copy on the signer host, has a state file of its
  own); its state file is never put back from a backup or deleted on the
  same chain (a voted halt keeps the `chain_id`: it is never a "new chain"),
  and survives a crash (tmkms renames a temp file without fsync: keep
  `tmkms/secrets` on a journaled file system). The check also rests on the
  height, round, step and block gnoland's `tmkms_listener` sends tmkms.
  `tmkms_listener` is a wire protocol other signers speak too (Horcrux, for
  example): the `config.toml` check shows which protocol gnoland uses, not
  which program answers. The remote end must be tmkms.
- The signer is read at each playbook run, not at the switch. Before moving
  a validator to another signer (gnokms, `TMKMS.md` §11), set
  `prepare_only: true` and run the playbook first.
- No `snapshot.sh`, `autoheal.sh`, `restore.sh` or `check-stuck.sh` in its dir
  (roles/snapshotter, roles/autoheal; on a shared dir that includes the
  sentry's autoheal), and no `gno-snapshot` or `gno-autoheal-check` timer or
  service on the host at all: not in `/etc/systemd/system`, not known to
  systemd (any load state but `not-found`, masked included), not parked by
  this role.
- Its `config.toml` sets exactly one external signer:
  `consensus.priv_validator.remote_signer.server_address` (gnokms) or
  `consensus.priv_validator.tmkms_listener.listen_addr` (tmkms), set to an
  address (not empty, not `none`). None (a local key) or both is refused.
- A signer on a unix socket (`unix:///<path>`) needs `signer_socket_dir`, and
  the merged compose config must bind it read-write exactly once, on the
  socket's dir (`dirname <path>`).
- A `tcp://` signer needs no mount, but no service that could be a sentry
  may reach it. A loopback address (a literal `127.x.x.x` or `::1`; a name
  such as `localhost` is not one) stays in the validator's network
  namespace: no other service may share it (`network_mode: service:`,
  followed from service to service, or `container:`). Any other address
  (`0.0.0.0`, an empty host, a service name, an IP) is reachable on the
  validator's compose networks, and on the signer service's when the
  address names a service (gnokms): no other service of the dir may share
  one of them, compared by Docker network name, directly or through another
  service's namespace, nor run with `network_mode: host`; the validator may
  not use Docker's default bridge (`network_mode: bridge`), an external
  network or one with a name of its own (not `<project>_<key>`: another
  project could join it). The signer service is found by its service name,
  `container_name`, `hostname`, network aliases or fixed address. Exempt: the services named in `gnosupervisor_signer_network_peers`
  (default `tmkms`, `gnokms`, `otel-collector`), unless the inventory lists
  them as nodes of the dir. Services under a compose profile count. Use, in
  this order: a `unix://` socket; `127.0.0.1` with
  the signer in the validator's network namespace; or a compose network of
  the validator and its signer only, with the sentry on another network.
  `compose/validator-alone/` with a remote tmkms (`TMKMS.md`) passes as it is
  (no sentry in the dir). A namespace chain longer than 8 services is
  refused. While the inventory lists another node on the host (any dir, any
  role, `state: present`), the validator may neither publish the signer port
  outside `127.0.0.1` nor run with `network_mode: host`: every container of
  the host reaches those. Containers the inventory does not list stay
  unseen: a sentry with `network_mode: host` also reaches the container IPs
  of the validator's networks. Outside compose the role sees nothing: limit
  a published signer port to the signer host (`ufw_tmkms_signer_ip`).
- The snapshot and autoheal units are refused host-wide, at every node's run,
  while a validator is supervised on the host (listed with `state: present`,
  or a container that runs the supervisor as a validator, as Docker says):
  a sentry's run does not put them back beside a validator either.
  `roles/snapshotter` and `roles/autoheal` refuse such a host the other way
  round, before any change (they read Docker the same way). The scripts
  themselves have no such check: a unit installed by hand is not caught at
  runtime.
- Mounts of the merged config (validator or not): a read-only bind must
  resolve (links followed) to a path under the node's dir, never `/`. No
  mount may be on, in or around a path the supervisor or gnoland relies on
  (`/gnoroot/gnoland-data`, `/cache`, `/etc/gnosupervisor`, `/usr`, `/bin`,
  `/sbin`, `/lib*`, `/etc/ssl`, `/etc/passwd`, `/etc/group`, `/etc/hosts`,
  `/etc/resolv.conf`, `/etc/nsswitch.conf`, `/etc/ld.so.preload`, `/proc`,
  `/sys`, `/dev`, `/tmp`), besides the role's own mounts (data dir, cache,
  ledger) and `genesis.json` in the data dir; the signer socket dir goes on
  the socket's dir only. A read-only source may not sit in any data dir or
  release cache, this node's included (gnoland writes there and could leave
  a link that Docker follows at the next start), and a path with a control
  character is refused. `configs`, `secrets`, `use_api_socket`,
  `post_start`, `pre_stop`, `gpus`, `uts: host` and any `tmpfs` but the
  override's `/tmp` are refused too. So a file under the dir cannot stand in
  for `config/config.toml` or the ledger.

The supervisor never restores a validator on its own either: heal alerts
`heal-restore-proposed` and the operator decides.

`gnosupervisor_allow_unguarded: true` lifts these conditions, for tests on a
throwaway host only.

## At a halt (prepare-only)

The supervisor prepares the release, stops the node at the halt and exits with
code 3. The container stays stopped once its capped restarts are spent. Run
these commands in the node's dir:

```bash
docker compose logs <service> | grep '"alert"'      # halt-ready, then the stop
docker compose run --rm --no-deps <service> status --data-dir=/gnoroot/gnoland-data
docker compose run --rm --no-deps <service> switch --data-dir=/gnoroot/gnoland-data
docker compose up -d --no-deps <service>             # starts the new release
```

Before the halt, stop the snapshot timer on the snapshotter's host
(`systemctl stop gno-snapshot.timer`) and start it again after the switch:
`snapshot.sh` starts the node again after each snapshot, so the stopped node
would be restarted every hour.

`status`, `switch` and `resume` refuse to run while the supervisor runs, because
they take the data dir lock. For a failed switch or a crash loop, run `resume`
the same way. Details: gno-node-supervisor `README.md` and `docs/heal.md`.

With several supervised nodes in one dir (sentry and validator), each
supervisor stops only its own node at the halt. Run the commands above once
per service, naming it: switching the sentry does not switch the validator.

## Rollback to the plain setup

Set `state: absent` on the node and run the playbook again. The role removes the
node's block of the override (the file with the last block), recreates the
container with the image in `.env` (`IMAGES=`), removes the node's ledger copy
once no container mounts it, and puts the autoheal units back if it had retired them
(enabled if they were). With several nodes in one dir, the others keep
running under the supervisor. `IMAGES=` in the dir's shared `.env` is the plain
image of every service of the dir the supervisor does not run: set it for
the node you roll back without breaking the others. The role never reads or
writes `.env`.
`gnosupervisor.env`, the release cache (`/var/cache/gnosupervisor/`) and the
supervisor's state file in `gnoland-data` stay on the host. The plain node
ignores them.

After a live switch, the node runs a newer release than the one in `.env`, and
the old release refuses to start past the halt. With a pending halt or a stop
at a halt, the plain node goes back to the manual upgrade. Without the
supervisor's state file (`gnoland-data/gnosupervisor.state`, written when it
starts), the role cannot tell what the node ran. In these cases it refuses the
rollback: set `IMAGES=` to the release the node must run
(`gnosupervisor status`, or the `switch-done` alert), then set
`plain_image_confirmed: true` on the node. The role always refuses during a
switch or a restore.

## Limits

- No lock between two playbook runs on the same host: run one at a time.
- In check mode, two nodes of one dir that both change in the same run each
  show their diff against the file on disk, not the combined file.
- After one node of a dir is removed, the remaining node's next run rewrites
  the override in the single-node form: reported as changed, no recreate.
- `gnosupervisor.env` is shared by the nodes of a dir: its webhook reaches
  every supervised container of the dir. With `gnosupervisor_webhook_url`
  set, gnoland can read the node's webhook URL file (it runs as root, the
  supervisor's user); the URL is also on the Ansible controller (vault).
- `--approved-releases` (gno-node-supervisor v0.3.0) is off: the role has no
  variable for it. A live halt switches to any release the policy accepts.
- The operator's hold (`gnosupervisor hold`) is not lifted by a run. A
  recreate of a held node waits for the `operator-hold` alert instead of
  `starting gnoland`. Only gno-node-supervisor v0.3.0 or later reads the hold:
  - a rollback (`state: absent`) of a held node is refused, before any change
    and again just before the recreate (the plain image would start gnoland);
  - a held node whose image's `org.opencontainers.image.version` label is
    not v0.3.0 or later (a local build has no label; the label is what the
    image says, not a proof) is never brought in line: compose up is not run
    for it (compose may recreate on what no file shows, such as a new image
    behind the same tag), and a run that changes its files is refused, with
    `gnosupervisor_recreate: false` too (the next compose up would start
    gnoland). Its container, running or not, is killed with restart policy
    `no` (that image would start gnoland at its next restart), before that
    refusal too, and the run fails, unless the container itself carries a
    v0.3.0 or later label and runs no gnoland process;
  - a node held after the recreate whose supervisor logs `starting gnoland`
    (held before the recreate, or held since on an image without a v0.3.0
    or later label) is killed at once after its restart policy is set to
    `no` (a stop or a kill alone comes back at the next start of dockerd),
    and the run fails; the rescue keeps the files, leaves the container
    stopped and the paused timers off;
  - a run that fails once compose up started on a node that is now held
    keeps the new files, the new ledger copy and the container (the previous
    ones may ignore the hold), and says so. It contains that node as above
    first: killed if its container (compose up may have failed before the
    recreate) has no v0.3.0 or later label, or if it was held before the
    recreate and is not shown to keep gnoland stopped (`starting gnoland`
    logged since this run recreated it, a gnoland process, no `operator-hold`
    alert since its start yet, or docker cannot tell). The autoheal units
    stay retired for a held node. After a kill the paused timers stay
    stopped but enabled (the run names them, and they start again at the
    next boot: disable them until the hold is lifted); no later run starts
    them again. A run refused before compose up
    puts the previous files back on disk and leaves the container alone;
  - `gnosupervisor_webhook_url` with a published image labelled below v0.3.0
    is refused before any change.

  The hold fences this supervisor only, not another host or a gnoland
  started by hand: a failover still needs the other node kept off the key
  until an `operator-hold` alert logged after the `hold` and no `gnoland
  start` process in the container (the operator README's wait checks both). A rollback (`state: absent`) is refused
  whenever the hold file is there, even on a node already plain: remove a
  stale hold file by hand.

  A hold set in the seconds between the check and the recreate is not
  caught (the operator README says never to set it during a run). The checks read the data dir the inventory names (`data_dir`). With
  `gnosupervisor_recreate: false`, a rollback removes the block without a
  recreate: check that `gnosupervisor.hold` is gone before you run
  `docker compose up` by hand.
- A ledger pin change reaches a node with its own run only (one copy per
  node): until then a Docker restart of that node reads its old copy.
- The role detects only the fixed unit and script names
  (`gno-snapshot.*`, `gno-autoheal-check.*`, `snapshot.sh`, `autoheal.sh`,
  `restore.sh`, `check-stuck.sh`): instantiated units and cron jobs are not
  seen.
- A prepare-only validator may keep `priv_validator_key.json` in its data
  dir (`setup-tmkms.yml` reslices `consensus.key` from it). With
  `prepare_only: false` it must be gone (see "Not supported yet");
  `setup-tmkms.yml` accepts that once `consensus.key` exists. The signer
  guard checks `config.toml` only when the role runs.

- After any run of roles/autoheal (`install-autoheal.yml`), run
  `install-gnosupervisor.yml` again on that host: roles/autoheal installs the
  autoheal units again, and this role is what retires them on a node the
  supervisor heals.
- A run killed halfway (lost connection, reboot) skips the role's clean-up.
  Run the playbook again: it starts the paused timers and brings each node in
  line with its files. If no container is left, start it by hand
  (`docker compose up -d --no-deps <service>`), then run again. Check the
  autoheal units with `systemctl is-enabled gno-autoheal-check.timer` and
  `ls /var/lib/gnosupervisor/autoheal-units/`.
- The state file is read just before the recreate, not under a lock: a switch
  or a restore that starts in the seconds left is not caught. A restore resumes
  after a restart (gno-node-supervisor `docs/restore.md`); still, run the role
  outside a halt window.
- The readiness check shows the supervisor started gnoland and that its
  release check can run. It does not check the RPC, the height or the signer:
  watch the node's metrics and alerts after each step.
- A rerun with heal on reads `release check sandbox ready` from the logs since
  the container's last start. If a long-running container's first lines
  rotated out, the run only warns: recreate it
  (`docker compose up -d --no-deps --force-recreate <service>`) to check again.
- The signing check reads the node's RPC through the port compose publishes
  for 26657, else the container's address (127.0.0.1 with `network_mode:
  host`). A node whose RPC listens on 127.0.0.1 inside its container cannot
  be read and is refused.
- The supervisor keeps `CAP_SETUID` and `CAP_SETGID` for its whole life
  (gnoland does not); `docker compose exec` into the container gets them
  too.
- An admin command that checks a release (`gnosupervisor init`, run with
  `docker compose run`) defaults to `--version-check-user=61000:61000`: pass
  the node's own `version_check_user`.
- After a host reboot or a restart of dockerd, Docker starts the supervised
  container again: on SIGTERM the supervisor stops gnoland and exits with
  code 143 (130 on SIGINT; v0.2.1 and older exited 0), and `on-failure` restarts a
  container that exited non-zero. Exit 143 is expected, not a crash. So
  `docker compose stop` keeps a supervised node stopped only until the next
  reboot: use the operator's hold (operator README, "Take a node out") or
  `docker compose down`. The plain containers (gnoland exits 0, the signer
  per its own policy) may stay stopped: start them by hand
  (`docker compose up -d --no-deps <service>`), the signer first.

- While the override is in place, the plain entrypoint does not run. Changes to
  `.env` (peers, moniker) do not reach `config.toml`. Edit
  `gnoland-data/config/config.toml`, or roll back, change, and apply again.
  A changed `.env` still changes the compose config: the next run recreates
  (restarts) the supervised container.
- The role pulls the image by digest; it does not verify its signature
  (cosign). The build fallback takes a few minutes and needs network access
  to GitHub and the image registries.
- The first run of this version on a host that ran a built image (or an
  older digest) recreates every supervised container once: a gnoland
  restart per node, as at a rolling patch. The old build stays on the host
  (`/opt/gno-node-supervisor`, image `gnosupervisor:<commit>`): remove them by
  hand once no rollback to it is needed.
- `restart: on-failure:5` (as gno-node-supervisor's `deploy/compose.yml`): after
  5 failed restarts the container stays stopped, also on a sentry whose autoheal
  units are retired. Watch for a stopped container whose exit code is not 3.
- `snapshot.sh` (roles/snapshotter) waits `HEALTH_CHECK_TIMEOUT` (30 s) for the
  restarted snapshotter's RPC. Under the supervisor, the restart also re-hashes
  the cached release; raise the timeout in the snapshotter's `.env` if the
  health check fails.
- A snapshot restore checks the snapshot's sha256, not its origin. Samourai's
  own snapshotter is not a source until it publishes a sha256 manifest
  (gno-node-supervisor `docs/restore.md`).
- The supervisor checks the genesis sha256 against the ledger. A node of
  another chain needs that chain's ledger (`gnosupervisor_ledger_*`).
