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
2. For each node with `state: present`:
   - checks the node is deployed and that its `gnoland-data/config/config.toml`
     is one the supervisor runs: pebbledb, `halt_height = 0`,
     `skip_upgrade_height = 0`, RPC on TCP port 26657;
   - downloads the upgrade ledger from a pinned gno commit and checks its sha256;
   - creates `gnosupervisor.env` (mode 0600, empty) if it is missing;
   - renders the override, and recreates the container when the override or
     the ledger changed.
3. For each node with `state: absent`: removes the override and the ledger
   copy, then recreates the container with its plain image.

The container runs as root, like the plain gnoland containers, so the root-based
snapshot, restore and autoheal scripts keep working. It has no capabilities, a
read-only root filesystem and `no-new-privileges`. It restarts at most 5 times
(`on-failure:5`) and gets 75 s to stop.

The role never acts while `gno-autoheal-check.service` or `gno-snapshot.service`
is running. It refuses to replace a `docker-compose.override.yml` it did not
write.

## One healer per node

The Ansible autoheal timer (`gno-autoheal-check.timer`, roles/autoheal) heals
exactly one node per host: the node whose dir and service its `autoheal.sh`
names (on a sentry host: the sentry, never the snapshotter).

- When a node with `heal: true` is that node, the role stops and disables the
  timer before the supervisor starts. If the timer was enabled, the role also
  writes a marker (`/var/lib/gnosupervisor/autoheal-timer-off`).
- When heal is turned off again, or the node goes back to `state: absent`, the
  role re-enables the timer, but only if its marker is there. A timer that the
  operator never enabled stays off.
- On any other node (for example the snapshotter), the role never touches the
  timer.

With `gnosupervisor_recreate: false`, the role only stages the files and leaves
the timer as it is. The operator then recreates the container and handles the
timer by hand.

## Variables

The full list, with comments, is in `defaults/main.yml`. Set them per host
(host_vars), never as play vars.

| Variable | Default | Meaning |
| --- | --- | --- |
| `gnosupervisor_enabled` | `false` | opt-in per host |
| `gnosupervisor_nodes` | `[]` | one entry per gnoland instance (below) |
| `gnosupervisor_version` | `7c32dc97…` | gno-node-supervisor commit the image is built from |
| `gnosupervisor_image` | `""` | published image `name@sha256:…` instead of a local build |
| `gnosupervisor_ledger_gno_commit` / `gnosupervisor_ledger_sha256` | gnoland-1 at gno `9f71d6e7` | pinned upgrade ledger; update both together |
| `gnosupervisor_recreate` | `true` | recreate the container when its files change |
| `gnosupervisor_gnoland_args` | as the plain entrypoint | flags after `--` for `gnoland start` |

Keys of a `gnosupervisor_nodes` entry:

| Key | Default | Meaning |
| --- | --- | --- |
| `service` | required | compose service name (`sentry`, `validator`, `snapshotter`) |
| `dir` | required | the node's deploy dir (holds its `docker-compose.yml`) |
| `role` | required | `sentry`, `snapshotter` or `validator` |
| `state` | `present` | `absent`: back to the plain setup |
| `data_dir` | `<dir>/gnoland-data` | set it for `compose/validator-sentry-tmkms/` (`<dir>/sentry/gnoland-data`) |
| `prepare_only` | `true` | at a halt, prepare and stop; the operator switches |
| `heal` | `false` | the supervisor restarts the node when it is stuck |
| `trusted_peers` | `""` | peer IDs whose heights count for heal |
| `node_name` | `<host>-<service>` | the node's name in alerts |
| `metrics_bind` | `""` | e.g. `127.0.0.1:9465` to publish Prometheus metrics |
| `stuck_after`, `max_restarts_per_hour` | `10m`, `3` | heal settings |
| `missed_blocks_alert`, `downtime_alert_after` | `20`, `5m` | validator alerts |
| `allow_validator` | `false` | must be `true` for `role: validator` |
| `extra_args` | `[]` | more `gnosupervisor run` flags |

The webhook URL for alerts is never set in the repository. Fill
`GNOSUPERVISOR_WEBHOOK_URL=` in `<dir>/gnosupervisor.env` on the host (mode 0600).
Then recreate the container: `docker compose up -d --no-deps <service>`.

Example host_vars for a sentry host, phase 1:

```yaml
gnosupervisor_enabled: true
gnosupervisor_nodes:
  - { service: snapshotter, dir: /root/gnoland1-snapshotter, role: snapshotter }
```

## Rollout (design spec 6.1)

Before the first deploy, the pinned ledger must record every halt the chain
has crossed. The default pin (gno `9f71d6e7`) does not record the v1.9.0 halt.
After that halt, pin a gno commit whose ledger records it, together with its
sha256. Otherwise the supervisor stops: it finds the node past a halt its
ledger does not know.

1. **Snapshotter node, `prepare_only: true`, heal off.** Watch the logs: the
   node follows the chain, and at the next voted halt you should see
   `alert=halt-scheduled`, then `halt-ready`. At the halt, the node stops; see
   "At a halt" below.
2. **Sentry, `prepare_only: true`.** Same checks. Heal stays off, so the Ansible
   autoheal timer keeps healing the sentry.
3. **Automatic switch** (`prepare_only: false`) on the snapshotter, then on the
   sentry, once one halt went well in prepare-only.
4. **Heal** (`heal: true`) on the sentry, when wanted. This turns that host's
   Ansible autoheal timer off.
5. **Validator last**, after one successful halt on the other nodes:
   `role: validator`, `allow_validator: true`, and `data_dir` for the nested
   layout. The supervisor never starts or stops tmkms.

Each step:

```bash
ansible-playbook -i inventory.yaml install-gnosupervisor.yml --limit <host> --check --diff
ansible-playbook -i inventory.yaml install-gnosupervisor.yml --limit <host>
```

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

`status`, `switch` and `resume` refuse to run while the supervisor runs, because
they take the data dir lock. For a failed switch or a crash loop, run `resume`
the same way. Details: gno-node-supervisor `README.md` and `docs/heal.md`.

## Rollback to the plain setup

Set `state: absent` on the node and run the playbook again. The role removes the
override and the ledger copy, recreates the container with the image in `.env`
(`IMAGES=`), and re-enables the autoheal timer if it had turned it off.
`gnosupervisor.env`, the release cache (`/var/cache/gnosupervisor/`) and the
supervisor's state file in `gnoland-data` stay on the host. The plain node
ignores them.

After a live switch, the node runs a newer release than the one in `.env`. Set
`IMAGES=` to that release before you roll back. The old release refuses to start
past the halt.

## Limits

- While the override is in place, the plain entrypoint does not run. Changes to
  `.env` (peers, moniker) do not reach `config.toml`. Edit
  `gnoland-data/config/config.toml`, or roll back, change, and apply again.
- No supervisor image is published, so the role builds one on the host. The
  build takes a few minutes and needs network access to GitHub and the image
  registries.
- The supervisor checks the genesis sha256 against the ledger. A node of
  another chain needs that chain's ledger (`gnosupervisor_ledger_*`).
