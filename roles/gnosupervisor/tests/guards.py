#!/usr/bin/env python3
"""Checks the validator guards of tasks/node.yml on made-up inputs.

Takes the vars of two tasks from tasks/node.yml as they are written:
"Refuse a docker-compose.yml that widens the supervised container" (mounts)
and "Refuse a tcp signer another service of the dir can reach" (signer
address). For each case it feeds them a merged compose config, as
`docker compose config --format json` prints it, and asserts which mounts or
services are refused. Runs on the controller only (no host, no Docker):

    python3 roles/gnosupervisor/tests/guards.py

Exit 0 when every case gives the expected answer. Needs ansible-core 2.19+
and PyYAML.
"""
import json
import os
import subprocess
import sys
import tempfile

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
NODE = os.path.join(HERE, "..", "tasks", "node.yml")


def find(tasks, name):
    for t in tasks:
        if t.get("name") == name:
            return t
        for key in ("block", "rescue", "always"):
            found = find(t.get(key) or [], name)
            if found:
                return found
    return None


doc = yaml.safe_load(open(NODE))
vol_vars = find(doc, "Refuse a docker-compose.yml that widens the supervised container")["vars"]
sig_vars = find(doc, "Refuse a tcp signer another service of the dir can reach")["vars"]

D = "/srv/n"
BASE = {
    "_gnosupervisor_n": {
        "dir": D, "data_dir": D + "/validator/gnoland-data",
        "cache_dir": "/var/cache/gnosupervisor/abc-validator",
        "service": "validator", "role": "validator",
    },
    "_gnosupervisor_real": {"stdout_lines": [D, D + "/validator/gnoland-data",
                                             "/var/cache/gnosupervisor/abc-validator"]},
    "_gnosupervisor_ledger": D + "/gnosupervisor-upgrades-validator.json",
    "_gnosupervisor_socket_real": D + "/tmkms/run",
    "_gnosupervisor_real_data": [D + "/sentry/gnoland-data", D + "/validator/gnoland-data"],
    "_gnosupervisor_node_index": 1,
    "_gnosupervisor_real_sockets": [D + "/tmkms/run"],
    "_gnosupervisor_real_socket_parents": [D + "/tmkms"],
    "gnosupervisor_signer_network_peers": ["tmkms", "gnokms", "otel-collector"],
}

# (type, source as compose prints it, target, read_only, real path of the source)
PLAIN = [
    ("bind", D + "/validator/gnoland-data", "/gnoroot/gnoland-data", False, None),
    ("bind", "/var/cache/gnosupervisor/abc-validator", "/cache", False, None),
    ("bind", D + "/gnosupervisor-upgrades-validator.json", "/etc/gnosupervisor/upgrades.json", True,
     D + "/gnosupervisor-upgrades-validator.json"),
    ("bind", D + "/validator/genesis.json", "/gnoroot/gnoland-data/genesis.json", True,
     D + "/validator/genesis.json"),
    ("bind", D + "/validator/config.toml", "/gnoroot/config.toml", True, D + "/validator/config.toml"),
    ("bind", D + "/validator/entrypoint.sh", "/entrypoint.sh", True, D + "/validator/entrypoint.sh"),
    ("bind", D + "/tmkms/run", "/run/gnoland", False, None),
]

# name: (extra mounts, refused?)
MOUNTS = {
    "plain validator-sentry-tmkms mounts": ([], False),
    "read-only link under the dir to a host file": (
        [("bind", D + "/link/passwd", "/x/passwd", True, "/etc/passwd")], True),
    "read-only link under the dir to /": ([("bind", D + "/rootlink", "/x", True, "/")], True),
    "read-only file over config.toml in the data dir": (
        [("bind", D + "/evil.toml", "/gnoroot/gnoland-data/config/config.toml", True, D + "/evil.toml")], True),
    "read-only file over config/ (trailing slash)": (
        [("bind", D + "/x", "/gnoroot/gnoland-data/config/", True, D + "/x")], True),
    "read-only dir over /gnoroot": ([("bind", D + "/x", "/gnoroot", True, D + "/x")], True),
    "another file over the ledger": (
        [("bind", D + "/fake.json", "/etc/gnosupervisor/upgrades.json", True, D + "/fake.json")], True),
    "a file over the supervisor binary": ([("bind", D + "/x", "/usr/bin/gnosupervisor", True, D + "/x")], True),
    "target with ..": ([("bind", D + "/x", "/foo/../gnoroot/gnoland-data/config", True, D + "/x")], True),
    "target /": ([("bind", D + "/x", "/", True, D + "/x")], True),
    "data dir read-write at a second target": (
        [("bind", D + "/validator/gnoland-data", "/data2", False, None)], False),
    "cache read-write inside the data dir": (
        [("bind", "/var/cache/gnosupervisor/abc-validator", "/gnoroot/gnoland-data/wal", False, None)], True),
    "read-only file under the dir elsewhere": ([("bind", D + "/x.yaml", "/etc/otel/x.yaml", True, D + "/x.yaml")], False),
}


def svc(nets=None, mode=None):
    out = {}
    if nets is not None:
        out["networks"] = {n: None for n in nets}
    if mode:
        out["network_mode"] = mode
    return out


# name: (address in config.toml, merged services, services refused)
SIGNERS = {
    "tcp://0.0.0.0 with the sentry on the default network": (
        "tcp://0.0.0.0:26659", {"validator": svc(["default"]), "sentry": svc(["default"]),
                                "tmkms": svc(["default"])}, ["sentry"]),
    "empty host (all interfaces) with the sentry": (
        "tcp://:26659", {"validator": svc(["default"]), "sentry": svc(["default"])}, ["sentry"]),
    "loopback, tmkms in the validator's namespace": (
        "tcp://127.0.0.1:26659", {"validator": svc(["default"]), "sentry": svc(["default"]),
                                  "tmkms": svc(mode="service:validator")}, []),
    "[::1] with the sentry on the default network": (
        "tcp://[::1]:26659", {"validator": svc(["default"]), "sentry": svc(["default"])}, []),
    "loopback, but the sentry shares the validator's namespace": (
        "tcp://127.0.0.1:26659", {"validator": svc(["default"]), "sentry": svc(mode="service:validator")},
        ["sentry"]),
    "127.0.0.1.evil is not loopback": (
        "tcp://127.0.0.1.evil:1", {"validator": svc(["default"]), "sentry": svc(["default"])}, ["sentry"]),
    "validator-alone: tcp://0.0.0.0, only otel-collector": (
        "tcp://0.0.0.0:26659", {"validator": svc(["default"]), "otel-collector": svc(["default"])}, []),
    "gnokms on a network of its own": (
        "tcp://gnokms:26659", {"validator": svc(["p2p", "signer"]), "sentry": svc(["p2p2"]),
                               "gnokms": svc(["signer"])}, []),
    "gnokms network, but the sentry on the validator's p2p network": (
        "tcp://gnokms:26659", {"validator": svc(["p2p", "signer"]), "sentry": svc(["p2p"]),
                               "gnokms": svc(["signer"])}, ["sentry"]),
    "a remote IP with a host-network service": (
        "tcp://10.0.0.5:26659", {"validator": svc(["default"]), "sentry": svc(mode="host")}, ["sentry"]),
}


def mount_task(name, extra, refused):
    vols, ro_real = [], []
    for typ, src, tgt, ro, real in PLAIN + extra:
        vols.append({"type": typ, "source": src, "target": tgt, "read_only": ro})
        if typ == "bind" and ro:
            ro_real.append(real)
    v = dict(BASE)
    v["_svc"] = {"volumes": vols}
    v["_gnosupervisor_ro_real"] = {"stdout_lines": ro_real}
    for key in ("_off_limits", "_data_tgt", "_protected", "_bad_vols"):
        v[key] = vol_vars[key]
    v["_want_refused"] = refused
    return {"name": "mounts: " + name, "vars": v, "ansible.builtin.assert": {
        "that": ["(_bad_vols | length > 0) == _want_refused"],
        "fail_msg": "refused: {{ _bad_vols }}", "quiet": True}}


def signer_task(name, addr, services, refused):
    v = dict(BASE)
    v["_gnosupervisor_merged"] = {"stdout": json.dumps({"services": services})}
    v["_gnosupervisor_val_signer"] = {"stdout": json.dumps(
        {"signers": ["tmkms_listener"], "addresses": {"tmkms_listener": addr}})}
    v.update(sig_vars)
    v["_want_refused"] = refused
    return {"name": "signer: " + name, "vars": v, "ansible.builtin.assert": {
        "that": ["_reach | map('regex_replace', ' .*', '') | list == _want_refused"],
        "fail_msg": "refused: {{ _reach }}", "quiet": True}}


tasks = [mount_task(n, *c) for n, c in MOUNTS.items()]
tasks += [signer_task(n, *c) for n, c in SIGNERS.items()]
play = [{"name": "gnosupervisor validator guards", "hosts": "localhost", "gather_facts": False,
         "tasks": tasks}]

with tempfile.TemporaryDirectory() as tmp:
    path = os.path.join(tmp, "guards.yml")
    with open(path, "w") as f:
        yaml.safe_dump(play, f, sort_keys=False, width=1000)
    r = subprocess.run(["ansible-playbook", "-i", "localhost,", "-c", "local", path])
print("%d mount cases, %d signer cases: %s" % (len(MOUNTS), len(SIGNERS), "ok" if r.returncode == 0 else "FAILED"))
sys.exit(r.returncode)
