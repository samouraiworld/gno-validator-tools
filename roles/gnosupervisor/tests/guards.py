#!/usr/bin/env python3
"""Checks the validator guards of tasks/node.yml on made-up inputs.

Takes the vars of two tasks from tasks/node.yml as they are written:
"Refuse a docker-compose.yml that widens the supervised container" (mounts)
and "Refuse a tcp signer another service of the dir can reach" (signer
address), and the two that gate the automatic switch of a validator
(tmkms only, no local key file), with the signer script of vars/main.yml.
For the first two it feeds them a merged compose config, as
`docker compose config --format json` prints it, and asserts which mounts or
services are refused. Runs on the controller only (no host, no Docker):

    python3 roles/gnosupervisor/tests/guards.py

Exit 0 when every case gives the expected answer. Needs ansible-core 2.19+
and PyYAML.
"""
import json
import os
import shutil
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
vol_task = find(doc, "Refuse a docker-compose.yml that widens the supervised container")
vol_vars = vol_task["vars"]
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
    "_gnosupervisor_webhook_file": D + "/gnosupervisor-webhook-url-validator",
    "_gnosupervisor_socket_real": D + "/tmkms/run",
    "_gnosupervisor_real_data": [D + "/sentry/gnoland-data", D + "/validator/gnoland-data"],
    "_gnosupervisor_node_index": 1,
    "_gnosupervisor_real_sockets": [D + "/tmkms/run"],
    "_gnosupervisor_real_socket_parents": [D + "/tmkms"],
    "_gnosupervisor_real_cache": ["/var/cache/gnosupervisor/abc-sentry", "/var/cache/gnosupervisor/abc-validator"],
    "gnosupervisor_nodes": [{"dir": D, "service": "sentry"}, {"dir": D, "service": "validator"}],
    "gnosupervisor_signer_network_peers": ["tmkms", "gnokms", "otel-collector"],
    "gnosupervisor_node_defaults": {"state": "present"},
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
    "the node's webhook URL file": (
        [("bind", D + "/gnosupervisor-webhook-url-validator", "/etc/gnosupervisor/webhook-url", True,
          D + "/gnosupervisor-webhook-url-validator")], False),
    "another node's webhook URL file at the webhook target": (
        [("bind", D + "/gnosupervisor-webhook-url-sentry", "/etc/gnosupervisor/webhook-url", True,
          D + "/gnosupervisor-webhook-url-sentry")], True),
    "the node's webhook URL file read-write": (
        [("bind", D + "/gnosupervisor-webhook-url-validator", "/etc/gnosupervisor/webhook-url", False, None)], True),
    "the node's webhook URL file over the ledger": (
        [("bind", D + "/gnosupervisor-webhook-url-validator", "/etc/gnosupervisor/upgrades.json", True,
          D + "/gnosupervisor-webhook-url-validator")], True),
    "a file over the supervisor binary": ([("bind", D + "/x", "/usr/bin/gnosupervisor", True, D + "/x")], True),
    "target with ..": ([("bind", D + "/x", "/foo/../gnoroot/gnoland-data/config", True, D + "/x")], True),
    "target /": ([("bind", D + "/x", "/", True, D + "/x")], True),
    "data dir read-write at a second target": (
        [("bind", D + "/validator/gnoland-data", "/data2", False, None)], False),
    "cache read-write inside the data dir": (
        [("bind", "/var/cache/gnosupervisor/abc-validator", "/gnoroot/gnoland-data/wal", False, None)], True),
    "read-only file under the dir elsewhere": ([("bind", D + "/x.yaml", "/etc/otel/x.yaml", True, D + "/x.yaml")], False),
    "read-only file in this node's own data dir (gnoland writes there)": (
        [("bind", D + "/validator/gnoland-data/genesis.json", "/gnoroot/gnoland-data/genesis.json", True,
          D + "/validator/gnoland-data/genesis.json")], True),
    "signer socket dir mounted over /usr/bin": ([("bind", D + "/tmkms/run", "/usr/bin", False, None)], True),
    "a file over /etc/hosts": ([("bind", D + "/hosts", "/etc/hosts", True, D + "/hosts")], True),
    "a source with a newline (realpath prints two lines)": (
        [("bind", D + "/a\n" + D + "/ok", "/x", True, D + "/a\n" + D + "/ok")], True),
}


def svc(nets=None, mode=None):
    out = {"image": "x"}
    if nets is not None:
        out["networks"] = {n: None for n in nets}
    if mode:
        out["network_mode"] = mode
    return out


def pub(target, host_ip=""):
    return dict(svc(["signer"]), ports=[{"mode": "ingress", "host_ip": host_ip, "target": target,
                                         "published": str(target), "protocol": "tcp"}])


ALONE = [{"dir": D, "service": "validator"}]
OTHER_DIR = [{"dir": "/srv/other", "service": "sentry"}, {"dir": D, "service": "validator"}]
CHAIN = {"validator": svc(["default"]), "c1": svc(mode="service:validator"),
         "sentry": svc(mode="service:c9")}
CHAIN.update({"c%d" % i: svc(mode="service:c%d" % (i - 1)) for i in range(2, 10)})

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
    "sentry in otel-collector's namespace, otel on the validator's network": (
        "tcp://0.0.0.0:26659", {"validator": svc(["default"]), "otel-collector": svc(["default"]),
                                "sentry": svc(mode="service:otel-collector")}, ["sentry"]),
    "sentry in tmkms's namespace, tmkms in the validator's": (
        "tcp://127.0.0.1:26659", {"validator": svc(["default"]), "tmkms": svc(mode="service:validator"),
                                  "sentry": svc(mode="service:tmkms")}, ["sentry"]),
    "same Docker network under two compose keys": (
        "tcp://0.0.0.0:26659", {"validator": svc(["a"]), "sentry": svc(["b"])}, ["sentry"],
        {"a": {"name": "vst_a"}, "b": {"name": "vst_a"}}),
    "validator on Docker's default bridge": (
        "tcp://0.0.0.0:26659", {"validator": svc(mode="bridge")}, ["validator"]),
    "validator on an external network": (
        "tcp://0.0.0.0:26659", {"validator": svc(["shared"])}, ["validator"],
        {"shared": {"name": "shared", "external": True}}),
    "gnokms also on the sentry's network": (
        "tcp://gnokms:26659", {"validator": svc(["signer"]), "gnokms": svc(["signer", "p2p"]),
                               "sentry": svc(["p2p"])}, ["sentry"]),
    "a supervised node named like a signer peer": (
        "tcp://0.0.0.0:26659", {"validator": svc(["default"]), "otel-collector": svc(["default"])},
        ["otel-collector"], None, [{"dir": D, "service": "otel-collector"}, {"dir": D, "service": "validator"}]),
    "localhost is a name, not loopback": (
        "tcp://localhost:26659", {"validator": svc(["default"]), "sentry": svc(["default"])}, ["sentry"]),
    "gnokms reached by its container_name, also on the sentry's network": (
        "tcp://KMS:26659", {"validator": svc(["signer"]),
                            "gnokms": dict(svc(["signer", "p2p"]), container_name="kms"),
                            "sentry": svc(["p2p"])}, ["sentry"]),
    "gnokms reached by a network alias": (
        "tcp://signer-alias:26659", {"validator": svc(["signer"]),
                                     "gnokms": {"image": "x", "networks": {"signer": {"aliases": ["signer-alias"]},
                                                                           "p2p": None}},
                                     "sentry": svc(["p2p"])}, ["sentry"]),
    "validator network with a name of its own": (
        "tcp://0.0.0.0:26659", {"validator": svc(["default"])}, ["validator"], {"default": {"name": "shared_net"}}),
    "signer port published, a sentry in the dir's inventory": (
        "tcp://0.0.0.0:26659", {"validator": pub(26659), "tmkms": svc(["signer"])}, ["validator"]),
    "signer port published, a sentry in another dir of the host": (
        "tcp://0.0.0.0:26659", {"validator": pub(26659)}, ["validator"], None, OTHER_DIR),
    "signer port published on 127.0.0.1": (
        "tcp://0.0.0.0:26659", {"validator": pub(26659, "127.0.0.1")}, [], None, OTHER_DIR),
    "signer port published, validator alone on the host": (
        "tcp://0.0.0.0:26659", {"validator": pub(26659)}, [], None, ALONE),
    "signer port published, the other node absent": (
        "tcp://0.0.0.0:26659", {"validator": pub(26659)}, [], None,
        [{"dir": "/srv/other", "service": "sentry", "state": "absent"}, {"dir": D, "service": "validator"}]),
    "p2p port published, not the signer's": (
        "tcp://0.0.0.0:26659", {"validator": pub(26656)}, [], None, OTHER_DIR),
    "validator on the host's network, a sentry in another dir": (
        "tcp://0.0.0.0:26659", {"validator": svc(mode="host")}, ["validator"], None, OTHER_DIR),
    "a namespace chain longer than the hops followed": (
        "tcp://127.0.0.1:26659", CHAIN, ["c%d" % i for i in range(1, 10)] + ["sentry"]),
    "127.0.0.300 is not an address": (
        "tcp://127.0.0.300:26659", {"validator": svc(["default"]), "sentry": svc(["default"])}, ["sentry"]),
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


def signer_task(name, addr, services, refused, networks=None, nodes=None):
    v = dict(BASE)
    if networks is None:
        names = sorted({k for s in services.values() for k in (s.get("networks") or {})})
        networks = {k: {"name": "vst_" + k} for k in names}
    if nodes is not None:
        v["gnosupervisor_nodes"] = nodes
    v["_gnosupervisor_merged"] = {"stdout": json.dumps({"name": "vst", "services": services, "networks": networks})}
    v["_gnosupervisor_val_signer"] = {"stdout": json.dumps(
        {"signers": ["tmkms_listener"], "addresses": {"tmkms_listener": addr}})}
    v.update(sig_vars)
    v["_want_refused"] = refused
    return {"name": "signer: " + name, "vars": v, "ansible.builtin.assert": {
        "that": ["_reach | map('regex_replace', ' .*', '') | list | sort == _want_refused | sort"],
        "fail_msg": "refused: {{ _reach }}", "quiet": True}}


# The whole widening check on the merged service the override renders,
# plus one key from docker-compose.yml. name: (extra keys, refused?)
WIDEN = {
    "the override alone": ({}, False),
    "use_api_socket": ({"use_api_socket": True}, True),
    "post_start with privileged": ({"post_start": [{"command": ["sh"], "user": "root", "privileged": True}]}, True),
    "pre_stop": ({"pre_stop": [{"command": ["sh"]}]}, True),
    "configs over config.toml": ({"configs": [{"source": "c", "target": "/gnoroot/gnoland-data/config/config.toml"}]}, True),
    "secrets": ({"secrets": [{"source": "s"}]}, True),
    "a tmpfs over the data dir's secrets": ({"tmpfs": ["/tmp", "/gnoroot/gnoland-data/secrets"]}, True),
    "uts: host": ({"uts": "host"}, True),
}


def widen_task(name, extra, refused):
    vols, ro_real = [], []
    for typ, src, tgt, ro, real in PLAIN:
        vols.append({"type": typ, "source": src, "target": tgt, "read_only": ro})
        if ro:
            ro_real.append(real)
    merged = {"volumes": vols, "cap_drop": ["ALL"], "cap_add": ["SETUID", "SETGID"],
              "security_opt": ["no-new-privileges:true"], "pids_limit": 512, "read_only": True,
              "user": "0:0", "tmpfs": ["/tmp"]}
    merged.update(extra)
    v = dict(BASE)
    v["_gnosupervisor_merged"] = {"stdout": json.dumps({"services": {"validator": merged}})}
    v["_gnosupervisor_ro_real"] = {"stdout_lines": ro_real}
    v["gnosupervisor_pids_limit"] = 512
    v.update(vol_vars)
    cond = " and ".join("(" + c + ")" for c in vol_task["ansible.builtin.assert"]["that"])
    v["_want_refused"] = refused
    return {"name": "widen: " + name, "vars": v, "ansible.builtin.assert": {
        "that": ["(not (" + cond + ")) == _want_refused"], "quiet": True}}


# The automatic switch of a validator: tmkms only, no local key file.
AUTO_TMKMS = "Refuse the automatic switch on a validator that does not sign through tmkms"
AUTO_KEY = "Refuse the automatic switch on a validator that keeps a local key file"
# name: (task, prepare_only, signers, local_signer, local key files found, refused)
AUTO = {
    "tmkms, automatic": (AUTO_TMKMS, False, ["tmkms_listener"], "priv_validator_key.json", [], False),
    "gnokms, automatic": (AUTO_TMKMS, False, ["remote_signer"], "priv_validator_key.json", [], True),
    "gnokms, prepare-only": (AUTO_TMKMS, True, ["remote_signer"], "priv_validator_key.json", [], False),
    "no signer, automatic": (AUTO_TMKMS, False, [], "priv_validator_key.json", [], True),
    "tmkms and gnokms, automatic": (AUTO_TMKMS, False, ["remote_signer", "tmkms_listener"],
                                    "priv_validator_key.json", [], True),
    "no local key": (AUTO_KEY, False, ["tmkms_listener"], "priv_validator_key.json", [], False),
    "default local key present": (AUTO_KEY, False, ["tmkms_listener"], "priv_validator_key.json",
                                  [D + "/validator/gnoland-data/secrets/priv_validator_key.json"], True),
    "other local key present": (AUTO_KEY, False, ["tmkms_listener"], "k.json",
                                [D + "/validator/gnoland-data/secrets/k.json"], True),
    "local_signer with ..": (AUTO_KEY, False, ["tmkms_listener"], "../../k.json", [], True),
    "local_signer in a subdir": (AUTO_KEY, False, ["tmkms_listener"], "sub/k.json", [], True),
}


def auto_task(name, task, prepare_only, signers, local_signer, found, refused):
    t = find(doc, task)
    v = dict(BASE)
    v["_gnosupervisor_n"] = dict(BASE["_gnosupervisor_n"], prepare_only=prepare_only)
    v["_gnosupervisor_val_signer"] = {"stdout": json.dumps(
        {"signers": signers, "addresses": {k: "unix:///x" for k in signers}, "local_signer": local_signer})}
    v["_gnosupervisor_val_localkey"] = {"results": [{"item": f, "stat": {"exists": True}} for f in found]
                                        + [{"item": "/nowhere", "stat": {"exists": False}}]}
    v.update(t.get("vars") or {})
    cond = " and ".join("(" + c + ")" for c in t["ansible.builtin.assert"]["that"])
    v["_want_refused"] = refused
    return {"name": "auto: " + name, "vars": v, "ansible.builtin.assert": {
        "that": ["(not (" + cond + ")) == _want_refused"], "quiet": True}}


# The signer script of vars/main.yml in count mode: (config.toml, exit code, local_signer).
VARS = yaml.safe_load(open(os.path.join(HERE, "..", "vars", "main.yml")))
TOML_CASES = {
    "tmkms, default key name": ('[consensus.priv_validator.tmkms_listener]\nlisten_addr = "unix:///r/s"\n',
                                0, "priv_validator_key.json"),
    "tmkms, own key name": ('[consensus.priv_validator]\nlocal_signer = "k.json"\n'
                            '[consensus.priv_validator.tmkms_listener]\nlisten_addr = "unix:///r/s"\n', 0, "k.json"),
    "local_signer twice": ('[consensus.priv_validator]\nlocal_signer = "a"\nLOCAL_SIGNER = "b"\n', 1, None),
    "local_signer empty": ('[consensus.priv_validator]\nlocal_signer = ""\n', 1, None),
    "local_signer not a string": ('[consensus.priv_validator]\nlocal_signer = 5\n', 1, None),
}


def toml_case(name, text, code, local_signer):
    import base64
    r = subprocess.run([sys.executable, "-I", "-c", VARS["_gnosupervisor_signer_py"], "count"],
                       input=base64.b64encode(text.encode()).decode(), capture_output=True, text=True)
    ok = (r.returncode == 0) == (code == 0)
    if ok and code == 0:
        ok = json.loads(r.stdout)["local_signer"] == local_signer
    if not ok:
        print("signer script case %r: exit %d, out %r, err %r" % (name, r.returncode, r.stdout, r.stderr))
    return ok


toml_ok = all([toml_case(n, *c) for n, c in TOML_CASES.items()])

# The stat task and the assert together, as written, on real files: name:
# (files in secrets/, local_signer, prepare_only, refused).
KEYFILES = {
    "no file": ([], "priv_validator_key.json", False, False),
    "default file": (["priv_validator_key.json"], "priv_validator_key.json", False, True),
    "own name, its file": (["k.json"], "k.json", False, True),
    "own name, default file": (["priv_validator_key.json"], "k.json", False, True),
    "own name with leading /": (["k.json"], "/k.json", False, True),
    "own name, no file": (["other.json"], "k.json", False, False),
    "default file, prepare-only": (["priv_validator_key.json"], "priv_validator_key.json", True, False),
    "dangling link": (["@priv_validator_key.json"], "priv_validator_key.json", False, True),
    "own name in upper case, default file": (["priv_validator_key.json"], "PRIV_VALIDATOR_KEY.JSON",
                                             False, True),
    # secrets/ is a link to an empty dir: what the host sees through it is
    # not what the container sees.
    "secrets dir a link": (None, "priv_validator_key.json", False, True),
    "secrets dir a link, prepare-only": (None, "priv_validator_key.json", True, False),
    "no secrets dir": ("none", "priv_validator_key.json", False, False),
    "secrets a regular file": ("file", "priv_validator_key.json", False, True),
}
KEYDIR = tempfile.mkdtemp(prefix="gnosupervisor-guards-")
stat_task = find(doc, "Look for the validator's local key file")
key_task = find(doc, AUTO_KEY)
dir_stat_task = find(doc, "Look at the validator's secrets dir")
dir_task = find(doc, "Refuse the automatic switch on a validator whose secrets dir is a link")


def keyfile_task(i, name, files, local_signer, prepare_only, refused):
    data = os.path.join(KEYDIR, str(i))
    if files is None:
        os.makedirs(os.path.join(KEYDIR, str(i) + "-elsewhere"))
        os.makedirs(data)
        os.symlink(os.path.join(KEYDIR, str(i) + "-elsewhere"), os.path.join(data, "secrets"))
        files = []
    elif files in ("none", "file"):
        os.makedirs(data)
        if files == "file":
            open(os.path.join(data, "secrets"), "w").close()
        files = []
    else:
        os.makedirs(os.path.join(data, "secrets"))
    for f in files:
        if f.startswith("@"):
            os.symlink("/nowhere/at/all", os.path.join(data, "secrets", f[1:]))
        else:
            open(os.path.join(data, "secrets", f), "w").close()
    v = {"_gnosupervisor_n": dict(BASE["_gnosupervisor_n"], data_dir=data, prepare_only=prepare_only),
         "_gnosupervisor_val_signer": {"stdout": json.dumps(
             {"signers": ["tmkms_listener"], "addresses": {"tmkms_listener": "unix:///x"},
              "local_signer": local_signer})},
         "gnosupervisor_allow_unguarded": False}
    return [
        {"name": "keyfile: " + name, "vars": v, "block": [
            stat_task, dir_stat_task, dir_task, key_task,
            {"ansible.builtin.set_fact": {"_keyfile_refused": False}}],
         "rescue": [{"ansible.builtin.set_fact": {"_keyfile_refused": True}}]},
        {"name": "keyfile result: " + name, "ansible.builtin.assert": {
            "that": ["_keyfile_refused == " + str(refused)], "quiet": True}},
    ]

tasks = [mount_task(n, *c) for n, c in MOUNTS.items()]
tasks += [widen_task(n, *c) for n, c in WIDEN.items()]
tasks += [signer_task(n, *c) for n, c in SIGNERS.items()]
tasks += [auto_task(n, *c) for n, c in AUTO.items()]
for i, (n, c) in enumerate(KEYFILES.items()):
    tasks += keyfile_task(i, n, *c)
play = [{"name": "gnosupervisor validator guards", "hosts": "localhost", "gather_facts": False,
         "tasks": tasks}]

with tempfile.TemporaryDirectory() as tmp:
    path = os.path.join(tmp, "guards.yml")
    with open(path, "w") as f:
        yaml.safe_dump(play, f, sort_keys=False, width=1000)
    r = subprocess.run(["ansible-playbook", "-i", "localhost,", "-c", "local", path])
shutil.rmtree(KEYDIR)
ok = r.returncode == 0 and toml_ok
print("%d mount cases, %d widening cases, %d signer cases, %d automatic switch cases, %d key file cases, "
      "%d signer script cases: %s" % (len(MOUNTS), len(WIDEN), len(SIGNERS), len(AUTO), len(KEYFILES),
                                      len(TOML_CASES), "ok" if ok else "FAILED"))
sys.exit(0 if ok else 1)
