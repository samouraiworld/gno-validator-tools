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
`snapshot.sh` (roles/snapshotter) and `autoheal.sh` (roles/autoheal) keep
working, because they act on the same service in the same dir.

## What the role does

Per host (`gnosupervisor_enabled: true` and `gnosupervisor_nodes`):

1. Builds the supervisor image on the host from a pinned commit
   (`gnosupervisor_version`, `deploy/Dockerfile`), with the tag
   `gnosupervisor:<commit>`. If the tag already exists with the same
   revision label, the build is skipped. No supervisor image is published
   yet. To use a published image instead, set `gnosupervisor_image` to
   `name@sha256:<digest>`.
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
   - downloads the upgrade ledger from a pinned gno commit and checks its sha256;
   - creates `gnosupervisor.env` (mode 0600, empty) if it is missing;
   - renders the override, checks it with `docker compose config`, then runs
     `docker compose up -d --no-deps <service>`. Compose recreates the container
     when the override, the image or the ledger changed (the ledger's sha256 is
     a label), and leaves it alone otherwise. The role never starts a stopped
     container, or one removed by `docker compose down`: when its files
     changed it is recreated with `--no-start` and stays stopped (an operator
     stop: a validator in maintenance, a prepare-only halt, a key move). Start
     it by hand. `heal: true` on a stopped node fails the run. A run killed
     during the recreate can leave no container: run
     `docker compose up -d --no-deps <service>` by hand.
   - after a recreate, waits until the supervisor runs and has started gnoland
     (status `running`, no restart, `starting gnoland` logged since its start,
     `--heal` as asked). If it does not within `gnosupervisor_ready_timeout`
     (300 s), the run fails. A container the run did not recreate must run
     the supervisor image with `--heal` as asked and have stayed up 30 s (a
     crash loop fails; a Docker restart or a log rotation does not). The
     autoheal timer is never left off beside a node the supervisor does not
     heal, nor on beside one it heals.
   - on any failure after a change, puts the previous override back, and the
     previous ledger if the previous override was made for it (a copy that
     failed the pin stays replaced). It brings the container back to them if
     it was running or the run had recreated it; a container that was not
     running stays not running. If the run was turning the autoheal timer
     back on, it turns it off again once the container heals again, and says
     so when it cannot.
4. For each node with `state: absent`: removes the override, recreates the
   container with its plain image, then removes the ledger copy. A failure
   puts the override and the ledger back, as above. It refuses
   during a switch or a restore, and, unless the node has
   `plain_image_confirmed: true`, when the supervisor's state file records a
   live switch, a pending halt or a stop the operator lifts (see "Rollback").

The container runs as root, like the plain gnoland containers, so the root-based
snapshot, restore and autoheal scripts keep working. It has no capabilities, a
read-only root filesystem and `no-new-privileges`. It restarts at most 5 times
(`on-failure:5`) and gets 75 s to stop.

The role refuses to replace a `docker-compose.override.yml` it did not write,
or a `gnosupervisor-upgrades.json` that is not a regular file, and accepts one supervised node per deploy dir (one override file per dir).

## One healer per node

The Ansible autoheal timer (`gno-autoheal-check.timer`, roles/autoheal) heals
exactly one node per host: the node whose dir its unit runs `check-stuck.sh`
from (`ExecStart`), when the `autoheal.sh` in that dir names the node's service
(on a sentry host: the sentry, never the snapshotter). An `autoheal.sh` left in
another dir by an earlier install does not count. The role fails if the unit
is installed but systemd has not loaded its current file (run `systemctl
daemon-reload`), or if its `ExecStart` does not run `<dir>/check-stuck.sh`
directly: it cannot tell then which node the timer heals.

- When a node with `heal: true` is that node, the role turns the timer off
  (stopped and disabled) once the container runs the supervisor with `--heal`.
  If the container does not, the run fails and the timer stays on. If the
  timer was enabled, the role also writes a marker
  (`/var/lib/gnosupervisor/autoheal-timer-off`).
- When heal is turned off again, or the node goes back to `state: absent`, the
  role re-enables the timer, but only if its marker is there. A timer that the
  operator never enabled stays off.
- On any other node (for example the snapshotter), the role never touches the
  timer.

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
timer as it is, and refuses `heal: true` and `state: absent`.

## Variables

The full list, with comments, is in `defaults/main.yml`. Set them per host
(host_vars), never as play vars.

| Variable | Default | Meaning |
| --- | --- | --- |
| `gnosupervisor_enabled` | `false` | opt-in per host |
| `gnosupervisor_nodes` | `[]` | one entry per gnoland instance (below) |
| `gnosupervisor_version` | `7c32dc97…` | gno-node-supervisor commit the image is built from |
| `gnosupervisor_image` | `""` | published image `name@sha256:…` instead of a local build |
| `gnosupervisor_ledger_gno_commit` / `gnosupervisor_ledger_sha256` | required | pinned upgrade ledger; set both together |
| `gnosupervisor_recreate` | `true` | run `docker compose up -d` for each node |
| `gnosupervisor_allow_unguarded` | `false` | lifts the refusal of a validator and of heal on the autoheal timer's node; tests only (see "Not supported yet") |
| `gnosupervisor_ready_timeout` | `300` | seconds to wait after a recreate for the supervisor to start gnoland |
| `gnosupervisor_gnoland_args` | as the plain entrypoint | flags after `--` for `gnoland start` |

Keys of a `gnosupervisor_nodes` entry:

| Key | Default | Meaning |
| --- | --- | --- |
| `service` | required | compose service name (`sentry`, `validator`, `snapshotter`) |
| `dir` | required | the node's deploy dir (holds its `docker-compose.yml`); one node per dir |
| `role` | required | `sentry`, `snapshotter` or `validator`; `validator` exactly for the `validator` service |
| `state` | `present` | `absent`: back to the plain setup |
| `data_dir` | `<dir>/gnoland-data` | in `compose/validator-sentry-tmkms/`: `<dir>/sentry/gnoland-data` or `<dir>/validator/gnoland-data` |
| `prepare_only` | `true` | at a halt, prepare and stop; the operator switches; `false` on the autoheal timer's node needs `heal: true` |
| `heal` | `false` | the supervisor restarts the node when it is stuck |
| `trusted_peers` | `""` | peer IDs whose heights count for heal |
| `node_name` | `<host>-<service>` | the node's name in alerts |
| `metrics_bind` | `""` | `127.0.0.1:<port>` to publish Prometheus metrics (localhost only: docker ports bypass ufw) |
| `stuck_after`, `max_restarts_per_hour` | `10m`, `3` | heal settings (at least `1m` and `1`) |
| `missed_blocks_alert`, `downtime_alert_after` | `20`, `5m` | validator alerts |
| `allow_validator` | `false` | must be `true` for `role: validator` (not supported yet) |
| `extra_args` | `[]` | more `gnosupervisor run` flags |
| `plain_image_confirmed` | `false` | `state: absent` after a live switch, with a pending halt or an operator stop: `.env` `IMAGES=` is the release the node must run |

The webhook URL for alerts is never set in the repository. Fill
`GNOSUPERVISOR_WEBHOOK_URL=` in `<dir>/gnosupervisor.env` on the host (mode 0600).
Then recreate the container: `docker compose up -d --no-deps <service>`.

Example host_vars for a sentry host, phase 1:

```yaml
gnosupervisor_enabled: true
gnosupervisor_ledger_gno_commit: "<gno commit whose ledger records every halt crossed>"
gnosupervisor_ledger_sha256: "<sha256 of that upgrades.json>"
gnosupervisor_nodes:
  - { service: snapshotter, dir: /root/gnoland1-snapshotter, role: snapshotter }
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
   `heal: true`, together: see "One healer per node"). This turns that host's
   Ansible autoheal timer off. **Not supported yet**: see below.
5. **Validator last**, after one successful halt on the other nodes:
   `role: validator`, `allow_validator: true`, and `data_dir` for the nested
   layout. The supervisor never starts or stops tmkms. **Not supported yet**:
   see below.

Each step:

```bash
ansible-playbook -i inventory.yaml install-gnosupervisor.yml --limit <host> --check --diff
ansible-playbook -i inventory.yaml install-gnosupervisor.yml --limit <host>
```

## Not supported yet

The role refuses two setups until safeguards outside it exist:

- a validator (`role: validator`);
- `heal: true` on the node the Ansible autoheal timer heals (rollout step 4).

Both need, first:

- `roles/autoheal` refusing to act on a node the supervisor heals (a guard in
  `check-stuck.sh`). Today the role only turns the timer off; an operator who
  starts `gno-autoheal-check.service` by hand, or a re-run of roles/autoheal
  that enables the timer again, gives the node two healers;
- one lock shared by this role, `snapshot.sh`, `autoheal.sh` and `restore.sh`.
  Today the role pauses the timers, which does not stop a run started by hand
  or a timer started again by a reboot during the run.

`gnosupervisor_allow_unguarded: true` lifts the refusal, for tests on a
throwaway host only.

## At a halt (prepare-only)

The supervisor prepares the release, stops the node at the halt and exits with
code 3. The container stays stopped once its capped restarts are spent. Run
these commands in the node's dir:

```bash
docker compose logs <service> | grep alert=          # halt-ready, then the stop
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

## Rollback to the plain setup

Set `state: absent` on the node and run the playbook again. The role removes the
override, recreates the container with the image in `.env` (`IMAGES=`), removes
the ledger copy, and re-enables the autoheal timer if it had turned it off.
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

- After any run of roles/autoheal (`install-autoheal.yml`), run
  `install-gnosupervisor.yml` again on that host: roles/autoheal may enable the
  autoheal timer again, and this role is what turns it off on a node the
  supervisor heals.
- A run killed halfway (lost connection, reboot) skips the role's clean-up.
  Run the playbook again: it starts the paused timers and brings each node in
  line with its files. If no container is left, start it by hand
  (`docker compose up -d --no-deps <service>`), then run again. Check the
  autoheal timer state with `systemctl is-enabled gno-autoheal-check.timer`.
- The readiness check shows the supervisor started gnoland. It does not check
  the RPC, the height or the signer: watch the node's metrics and alerts after
  each step.

- While the override is in place, the plain entrypoint does not run. Changes to
  `.env` (peers, moniker) do not reach `config.toml`. Edit
  `gnoland-data/config/config.toml`, or roll back, change, and apply again.
  A changed `.env` still changes the compose config: the next run recreates
  (restarts) the supervised container.
- No supervisor image is published, so the role builds one on the host. The
  build takes a few minutes and needs network access to GitHub and the image
  registries.
- `restart: on-failure:5` (as gno-node-supervisor's `deploy/compose.yml`): after
  5 failed restarts the container stays stopped, also on a sentry whose autoheal
  timer is off. Watch for a stopped container whose exit code is not 3.
- `snapshot.sh` (roles/snapshotter) waits `HEALTH_CHECK_TIMEOUT` (30 s) for the
  restarted snapshotter's RPC. Under the supervisor, the restart also re-hashes
  the cached release; raise the timeout in the snapshotter's `.env` if the
  health check fails.
- The supervisor checks the genesis sha256 against the ledger. A node of
  another chain needs that chain's ledger (`gnosupervisor_ledger_*`).
