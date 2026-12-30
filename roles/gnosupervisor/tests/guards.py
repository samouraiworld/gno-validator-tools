#!/usr/bin/env python3
"""Checks the validator guards of tasks/node.yml on made-up inputs.

Takes the vars of two tasks from tasks/node.yml as they are written:
"Refuse a docker-compose.yml that widens the supervised container" (mounts)
and "Refuse a tcp signer another service of the dir can reach" (signer
address), and the two that gate the automatic switch of a validator
(tmkms only, no local key file), with the signer script of vars/main.yml;
from tasks/main.yml, the checks of switch_after and switch_wait; and it
renders templates/docker-compose.override.yml.j2 with them.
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
MAIN = os.path.join(HERE, "..", "tasks", "main.yml")
OVERRIDE = os.path.join(HERE, "..", "templates", "docker-compose.override.yml.j2")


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

# --- A validator that waits for its sentries (switch_after, switch_wait) ---
# The tasks of tasks/main.yml, as written, on inventories.
MAIN_DOC = yaml.safe_load(open(MAIN))
DEFAULTS = yaml.safe_load(open(os.path.join(HERE, "..", "defaults", "main.yml")))
SW_ASSERT = find(MAIN_DOC, "Assert the switch_after and switch_wait of each node")
SW_FACTS = find(MAIN_DOC, "Find the validators that wait for their sentries at a halt, and those that do not")
SW_BUILD = find(MAIN_DOC, "Refuse switch_after with an image built on the host")
SW_IMAGE = find(MAIN_DOC, "Refuse switch_after without a published image of v0.4.1 or later")
S1 = "http://sentry:26657"


def val(**kw):
    return dict({"service": "validator", "dir": D, "role": "validator", "allow_validator": True,
                 "prepare_only": False}, **kw)


def sentry(**kw):
    return dict({"service": "sentry", "dir": D, "role": "sentry"}, **kw)


# name: (node, refused)
SWITCH = {
    "not set": (val(), False),
    "empty list": (val(switch_after=[]), False),
    "null": (val(switch_after=None, switch_wait=None), False),
    "the sentry of the same dir": (val(switch_after=[S1]), False),
    "a private address, https, a path, IPv6": (
        val(switch_after=["http://10.0.0.5:26657", "https://rpc.example.org/sentry-1/", "http://[fd00::5]:26657"]), False),
    "kept in prepare-only": (val(prepare_only=True, switch_after=[S1]), False),
    "16 URLs": (val(switch_after=["http://10.0.0.%d:26657" % i for i in range(16)]), False),
    "17 URLs": (val(switch_after=["http://10.0.0.%d:26657" % i for i in range(17)]), True),
    "a sentry": (sentry(switch_after=["http://10.0.0.5:26657"]), True),
    "a sentry with switch_wait": (sentry(switch_wait="5m"), True),
    "a string, not a list": (val(switch_after=S1), True),
    "a mapping": (val(switch_after={"url": S1}), True),
    "false": (val(switch_after=False), True),
    "an entry that is not a string": (val(switch_after=[26657]), True),
    "an empty entry": (val(switch_after=[""]), True),
    "no scheme": (val(switch_after=["sentry:26657"]), True),
    "tcp://": (val(switch_after=["tcp://sentry:26657"]), True),
    "upper-case scheme": (val(switch_after=["HTTP://sentry:26657"]), True),
    "credentials": (val(switch_after=["http://u:p@sentry:26657"]), True),
    "query": (val(switch_after=[S1 + "/?a=b"]), True),
    "bare ?": (val(switch_after=[S1 + "?"]), True),
    "fragment": (val(switch_after=[S1 + "/#x"]), True),
    "two URLs in one entry": (val(switch_after=[S1 + ",http://b:1"]), True),
    "a $ compose would interpolate": (val(switch_after=["http://sentry:26657/${X}"]), True),
    "a trailing newline": (val(switch_after=[S1 + "\n"]), True),
    "port 0": (val(switch_after=["http://sentry:0"]), True),
    "port 65536": (val(switch_after=["http://sentry:65536"]), True),
    "port 65535": (val(switch_after=["http://sentry:65535"]), False),
    # In the validator's container these are the validator itself.
    "127.0.0.1": (val(switch_after=["http://127.0.0.1:26657"]), True),
    "localhost": (val(switch_after=["http://LocalHost:26657"]), True),
    "0.0.0.0": (val(switch_after=["http://0.0.0.0:26657"]), True),
    "[::1]": (val(switch_after=["http://[::1]:26657"]), True),
    "[::]": (val(switch_after=["http://[::]:26657"]), True),
    "IPv4-mapped loopback": (val(switch_after=["http://[::ffff:7f00:1]:26657"]), True),
    "IPv4-mapped loopback, dotted": (val(switch_after=["http://[::ffff:127.0.0.1]:26657"]), True),
    "IPv4-mapped, all groups": (val(switch_after=["http://[0:0:0:0:0:ffff:7f00:1]:26657"]), True),
    # Go's url.Parse refuses these: a crash loop once recreated.
    "IPv6 with :::": (val(switch_after=["http://[fd00:::5]:26657"]), True),
    "IPv6 with two ::": (val(switch_after=["http://[fd00::1::5]:26657"]), True),
    "IPv6 too short": (val(switch_after=["http://[fd00:1:5]:26657"]), True),
    "IPv6 with a lone leading colon": (val(switch_after=["http://[:1:2:3:4:5:6:7]:26657"]), True),
    "no address in brackets": (val(switch_after=["http://[abc]:26657"]), True),
    "IPv6, all groups": (val(switch_after=["http://[fd00:0:0:0:0:0:0:5]:26657"]), False),
    "IPv6 ending with ::": (val(switch_after=["http://[fd00:1::]:26657"]), False),
    # One zero group compressed at either end: 7 groups are written.
    "IPv6, last group compressed": (val(switch_after=["http://[fd00:1:2:3:4:5:6::]:26657"]), False),
    "IPv6, first group compressed": (val(switch_after=["http://[::2:3:4:5:6:7:8]:26657"]), False),
    "IPv6, 8 groups and :: at the end": (val(switch_after=["http://[fd00:1:2:3:4:5:6:7::]:26657"]), True),
    "IPv6, 8 groups and :: at the start": (val(switch_after=["http://[::1:2:3:4:5:6:7:8]:26657"]), True),
    "IPv6, 8 groups and :: inside": (val(switch_after=["http://[fd00:1:2:3::4:5:6:7]:26657"]), True),
    "[::] written with 7 groups": (val(switch_after=["http://[0:0:0:0:0:0:0::]:26657"]), True),
    "[::1] written with 7 groups": (val(switch_after=["http://[::0:0:0:0:0:0:1]:26657"]), True),
    "0 is not a host": (val(switch_after=["http://0:26657"]), True),
    "127.1 is not a host": (val(switch_after=["http://127.1:26657"]), True),
    "2130706433 is not a host": (val(switch_after=["http://2130706433:26657"]), True),
    "0x7f000001 is not a host": (val(switch_after=["http://0x7f000001:26657"]), True),
    "10.0.0.300 is not an address": (val(switch_after=["http://10.0.0.300:26657"]), True),
    "a name that starts with digits": (val(switch_after=["http://1sentry.internal:26657"]), False),
    "its own service": (val(switch_after=["http://validator:26657"]), True),
    "its own service, second entry": (val(switch_after=[S1, "http://validator"]), True),
    "a host that starts like its own service": (val(switch_after=["http://validator-sentry:26657"]), False),
    "wait 10m": (val(switch_after=[S1], switch_wait="10m"), False),
    "wait 0": (val(switch_after=[S1], switch_wait=0), False),
    "wait '0'": (val(switch_after=[S1], switch_wait="0"), False),
    "wait 90s": (val(switch_after=[S1], switch_wait="90s"), False),
    "wait with no unit": (val(switch_after=[S1], switch_wait=10), True),
    "wait negative": (val(switch_after=[S1], switch_wait="-1m"), True),
    "wait in days": (val(switch_after=[S1], switch_wait="1d"), True),
    "wait out of Go's range": (val(switch_after=[S1], switch_wait="99999999h"), True),
    "wait false": (val(switch_after=[S1], switch_wait=False), True),
    "wait without switch_after": (val(switch_wait="5m"), True),
}


def switch_tasks(name, node, refused):
    v = {"gnosupervisor_nodes": [sentry(), node] if node["role"] == "validator" else [node],
         "gnosupervisor_node_defaults": DEFAULTS["gnosupervisor_node_defaults"]}
    return [
        {"name": "switch: " + name, "vars": v, "block": [
            SW_ASSERT, {"ansible.builtin.set_fact": {"_switch_refused": False}}],
         "rescue": [{"ansible.builtin.set_fact": {
             "_switch_refused": True, "_switch_msg": "{{ ansible_failed_result.msg | default('') }}"}}]},
        {"name": "switch result: " + name, "ansible.builtin.assert": {
            "that": ["_switch_refused == " + str(refused),
                     # A refused URL may hold credentials: never quoted.
                     "not _switch_refused or ('need' in _switch_msg and 'u:p' not in _switch_msg)"],
            "quiet": True}},
    ]


# name: (nodes, nodes that wait, nodes that do not: name and sentries of the host)
WAITS = {
    "automatic validator and its sentry, no wait": ([sentry(), val()], [], [(D + " validator", [D + " sentry"])]),
    "with switch_after": ([sentry(), val(switch_after=[S1])], [D + " validator"], []),
    "prepare-only validator": ([sentry(), val(prepare_only=True)], [], []),
    "prepare-only validator with switch_after": ([sentry(), val(prepare_only=True, switch_after=[S1])], [], []),
    "validator alone on its host": ([val()], [], [(D + " validator", [])]),
    "sentry rolled back": ([sentry(state="absent"), val()], [], [(D + " validator", [])]),
    "validator rolled back": ([sentry(), val(state="absent", switch_after=[S1])], [], []),
}


def waits_tasks(name, nodes, wait, nowait):
    return [
        {"name": "waits: " + name, "vars": {
            "gnosupervisor_nodes": nodes,
            "gnosupervisor_node_defaults": DEFAULTS["gnosupervisor_node_defaults"]}, "block": [SW_FACTS]},
        {"name": "waits result: " + name, "vars": {
            "_want": wait, "_want_not": [{"node": n, "sentries": s} for n, s in nowait]},
         "ansible.builtin.assert": {
             "that": ["_gnosupervisor_switch_waits == _want", "_gnosupervisor_switch_no_wait == _want_not"],
             "quiet": True}},
    ]


# name: (release label of the image, a node waits, built on the host, refused)
IMAGES = {
    "v0.4.1": ("v0.4.1", True, False, False),
    "v0.4.0 (a hold waits for the end of the wait)": ("v0.4.0", True, False, True),
    "0.10.0, no v": ("0.10.0", True, False, False),
    "v0.3.0": ("v0.3.0", True, False, True),
    "no label": ("", True, False, True),
    "a pre-release": ("v0.4.1-rc.1", True, False, True),
    "v0.3.0, no node waits": ("v0.3.0", False, False, False),
    "local build": ("", True, True, True),
    "local build with a v0.4.1 label": ("v0.4.1", True, True, True),
    "local build, no node waits": ("", False, True, False),
}


def image_tasks(name, label, waits, build, refused, check=False):
    if check:  # --check reads no label: only the local build is refused.
        refused = waits and build
    return [
        {"name": "image: " + name, "vars": {
            "_gnosupervisor_image_version": label, "_gnosupervisor_image_ref": "x",
            "_gnosupervisor_build": build, "_gnosupervisor_any_present": True,
            "_gnosupervisor_switch_waits": [D + " validator"] if waits else []}, "block": [
                SW_BUILD, SW_IMAGE, {"ansible.builtin.set_fact": {"_image_refused": False}}],
         "rescue": [{"ansible.builtin.set_fact": {"_image_refused": True}}]},
        {"name": "image result: " + name, "ansible.builtin.assert": {
            "that": ["_image_refused == " + str(refused)], "quiet": True}},
    ]


# What the role says and refuses once the container is recreated, the two
# tasks in the order of tasks/node.yml: name: (starts of gnoland, sandbox
# ready lines, release check errors, refused, warning)
SAY_WAIT = "Say that the validator waits for its sentries at a halt"
NO_CHECK = "Refuse a supervisor whose release check cannot run"
AFTER = {
    "gnoland runs": (1, 1, 0, False, False),
    "waits for its sentries": (0, 1, 0, False, True),
    "the release check fails before the first start": (0, 0, 1, True, False),
    "no release check line, no start": (0, 0, 0, True, False),
}


def in_order(tasks, names):
    out = []
    for t in tasks:
        if t.get("name") in names:
            out.append(t)
        for key in ("block", "rescue", "always"):
            out += in_order(t.get(key) or [], names)
    return out


def after_tasks(name, starts, box, errors, refused, warning):
    lines = ["running 0 x", str(starts), str(box), str(errors), "40", "1", str(starts)]
    pair = [dict(t, register="_said") if t["name"] == SAY_WAIT else t for t in in_order(doc, [SAY_WAIT, NO_CHECK])]
    return [
        {"name": "after: reset", "ansible.builtin.set_fact": {"_after_refused": False, "_said": {"skipped": True}}},
        {"name": "after: " + name, "vars": {
            "_gnosupervisor_n": {"dir": D, "service": "validator"}, "_gnosupervisor_up": {"changed": True},
            "_gnosupervisor_ready": {"changed": False, "rc": 0, "stdout_lines": lines}}, "block": pair,
         "rescue": [{"ansible.builtin.set_fact": {"_after_refused": True}}]},
        {"name": "after result: " + name, "ansible.builtin.assert": {
            "that": ["_after_refused == " + str(refused), "(_said is not skipped) == " + str(warning)], "quiet": True}},
    ]


# The awk program of the readiness check, on a supervisor's log: name: (log
# lines, its first five output lines but the time). The first number counts
# what ends the wait, the last one the starts of gnoland (the hold
# containment reads that one: a wait or a hold is never a start).
AWK_CMD = find(doc, "Wait for the supervisor to start gnoland")["ansible.builtin.shell"]["cmd"]
AWK = AWK_CMD[AWK_CMD.index("NR == 1"):AWK_CMD.index("}' > \"$OUT\"") + 1]
BOX = '{"msg":"release check sandbox ready","same_user":false,"landlock":true}'
READY = {
    "started": ([BOX, '{"msg":"starting gnoland","version":"v1"}'], ["1", "1", "0", "1"]),
    "waits for its sentries": ([BOX, '{"msg":"alert","alert":"switch-waiting-sentries"}'], ["1", "1", "0", "0"]),
    "held": ([BOX, '{"msg":"alert","alert":"operator-hold"}'], ["1", "1", "0", "0"]),
    "neither yet": ([BOX, '{"msg":"alert","alert":"halt-ready"}'], ["0", "1", "0", "0"]),
    "the release check fails": (['{"msg":"the release check cannot run"}'], ["0", "0", "1", "0"]),
}


def ready_case(name, lines, want):
    r = subprocess.run(["awk", "-v", "started=T0", AWK], capture_output=True, text=True,
                       input="".join("T1 " + ln + "\n" for ln in lines))
    out = r.stdout.split()
    if out[:3] + out[4:] == want and r.returncode == 0:
        return True
    print("readiness case %r: %r, err %r" % (name, out, r.stderr))
    return False


ready_ok = all([ready_case(n, *c) for n, c in READY.items()])

# The rendered override. name: (node, --switch-* arguments expected)
RENDER = {
    "not set": (val(), []),
    "one sentry": (val(switch_after=[S1]), ["--switch-after=" + S1]),
    "two sentries and a wait": (val(switch_after=[S1, "http://10.0.0.5:26657"], switch_wait="30m"),
                                ["--switch-after=" + S1 + ",http://10.0.0.5:26657", "--switch-wait=30m"]),
    "wait 0": (val(switch_after=[S1], switch_wait=0), ["--switch-after=" + S1, "--switch-wait=0"]),
    "prepare-only": (val(prepare_only=True, switch_after=[S1], switch_wait="30m"), []),
    "null": (val(switch_after=None, switch_wait=None), []),
    # An inventory whose gnosupervisor_node_defaults predates the keys.
    "old defaults, switch_after only": (val(switch_after=[S1]), ["--switch-after=" + S1]),
}


def render_task(name, node, want):
    n = dict(DEFAULTS["gnosupervisor_node_defaults"], **node)
    if name.startswith("old defaults"):
        del n["switch_wait"]
    n.update(data_dir=D + "/validator/gnoland-data", node_name="h-validator", cache_dir="/c",
             version_check_user="61000:61000")
    return {"name": "render: " + name, "vars": {
        "_gnosupervisor_n": n, "_gnosupervisor_image_ref": "x", "_gnosupervisor_build": False,
        "_gnosupervisor_webhook_on": False, "gnosupervisor_override_marker": "m",
        "gnosupervisor_gnoland_args": ["--log-level=info"], "gnosupervisor_ledger_sha256": "0",
        "gnosupervisor_pids_limit": 512, "_want": want,
        "_cmd": "{{ (lookup('ansible.builtin.template', '" + os.path.abspath(OVERRIDE)
                + "') | from_yaml).services.validator.command }}"},
        "ansible.builtin.assert": {"that": [
            "_cmd | select('match', '^--switch-') | list == _want",
            # The supervisor's flags, never gnoland's (after --).
            "_cmd[(_cmd.index('--')):] == ['--', '--log-level=info']"], "quiet": True}}


# One playbook per group of cases, run at the same time: no case depends on
# another group's.
GROUPS = {
    "mounts": [mount_task(n, *c) for n, c in MOUNTS.items()] + [widen_task(n, *c) for n, c in WIDEN.items()],
    "signers": [signer_task(n, *c) for n, c in SIGNERS.items()] + [auto_task(n, *c) for n, c in AUTO.items()],
    "key files": [t for i, (n, c) in enumerate(KEYFILES.items()) for t in keyfile_task(i, n, *c)],
    "switch_after": [t for n, c in SWITCH.items() for t in switch_tasks(n, *c)],
    # Apart from the images: the facts it sets would win over their vars.
    "waits": [t for n, c in WAITS.items() for t in waits_tasks(n, *c)],
    "images, override": [t for n, c in IMAGES.items() for t in image_tasks(n, *c)]
                        + [render_task(n, *c) for n, c in RENDER.items()],
    "images, check mode": [t for n, c in IMAGES.items() for t in image_tasks(n, *c, check=True)],
    "after the recreate": [t for n, c in AFTER.items() for t in after_tasks(n, *c)],
}

with tempfile.TemporaryDirectory() as tmp:
    runs = []
    for i, (group, tasks) in enumerate(GROUPS.items()):
        path = os.path.join(tmp, "guards-%d.yml" % i)
        with open(path, "w") as f:
            yaml.safe_dump([{"name": "gnosupervisor validator guards: " + group, "hosts": "localhost",
                             "gather_facts": False, "tasks": tasks}], f, sort_keys=False, width=1000)
        log = open(os.path.join(tmp, "guards-%d.log" % i), "w+")
        runs.append((group, log, subprocess.Popen(["ansible-playbook", "-i", "localhost,", "-c", "local", path]
                                                  + (["--check"] if "check mode" in group else []),
                                                  stdout=log, stderr=subprocess.STDOUT)))
    failed = []
    for group, log, proc in runs:
        if proc.wait() != 0:
            failed.append(group)
        log.seek(0)
        sys.stdout.write(log.read())
        log.close()
shutil.rmtree(KEYDIR)
if failed:
    print("failed: " + ", ".join(failed))
ok = not failed and toml_ok and ready_ok
print("%d mount cases, %d widening cases, %d signer cases, %d automatic switch cases, %d key file cases, "
      "%d signer script cases, %d switch_after cases, %d wait cases, %d image cases, %d readiness cases, "
      "%d recreate cases, %d override cases: %s"
      % (len(MOUNTS), len(WIDEN), len(SIGNERS), len(AUTO), len(KEYFILES), len(TOML_CASES), len(SWITCH),
         len(WAITS), len(IMAGES), len(READY), len(AFTER), len(RENDER), "ok" if ok else "FAILED"))
sys.exit(0 if ok else 1)
