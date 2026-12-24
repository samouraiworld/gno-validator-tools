#!/usr/bin/env python3
"""Checks the consensus.key guard of tasks/main.yml on made-up files.

Once the validator's priv_validator_key.json is removed (roles/gnosupervisor
needs it gone for the automatic switch), consensus.key is the only key on the
host: the role must refuse it unless it is a regular file holding the base64
of a 32-byte seed. Takes the four tasks as they are written, runs them on
files in a temporary dir, in normal and in --check mode. Runs on the
controller only (no host, no Docker):

    python3 roles/tmkms/tests/consensus-key.py

Exit 0 when every case gives the expected answer. Needs ansible-core and
PyYAML.
"""
import base64
import os
import shutil
import signal
import subprocess
import sys
import tempfile

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
TASKS = yaml.safe_load(open(os.path.join(HERE, "..", "tasks", "main.yml")))
NAMES = [
    "Check whether validator secrets already exist (uds mode)",
    "Check whether the consensus key is already resliced (uds mode)",
    "Check whether the resliced consensus key was copied here (tcp mode)",
    "Decode the consensus key when it is the only key on the host",
    "Fail if the consensus key is not a 32-byte seed in a regular file",
]
SEL = [t for n in NAMES for t in TASKS if t.get("name") == n]
assert len(SEL) == len(NAMES), "a task was renamed: update NAMES"


def seed(n):
    return base64.b64encode(os.urandom(n)).decode()


# name: (connection mode, consensus.key content, kind, refused). kind: file,
# link (to a regular file), fifo, or pvk (priv_validator_key.json still there).
CASES = {
    "32-byte seed": ("uds", seed(32), "file", False),
    "64-byte key, not resliced": ("uds", seed(64), "file", True),
    "not base64": ("uds", "!!!", "file", True),
    "link to a 32-byte seed": ("uds", seed(32), "link", True),
    "fifo": ("uds", None, "fifo", True),
    "validator key file still there": ("uds", "x", "pvk", False),
    "tcp, 32-byte seed": ("tcp", seed(32), "file", False),
    "tcp, 64-byte key": ("tcp", seed(64), "file", True),
    "tcp, fifo": ("tcp", None, "fifo", True),
}

root = tempfile.mkdtemp(prefix="tmkms-consensus-key-")
ok = True
try:
    for i, (name, (conn, content, kind, refused)) in enumerate(CASES.items()):
        d = os.path.join(root, str(i))
        os.makedirs(os.path.join(d, "node", "secrets"))
        os.makedirs(os.path.join(d, "tmkms", "secrets"))
        key = os.path.join(d, "tmkms", "secrets", "consensus.key")
        if kind == "link":
            with open(os.path.join(d, "real"), "w") as f:
                f.write(content)
            os.symlink(os.path.join(d, "real"), key)
        elif kind == "fifo":
            os.mkfifo(key)
        else:
            with open(key, "w") as f:
                f.write(content)
        if kind == "pvk":
            open(os.path.join(d, "node", "secrets", "priv_validator_key.json"), "w").close()
        play = [{"hosts": "localhost", "gather_facts": False,
                 "vars": {"tmkms_connection_mode": conn,
                          "tmkms_node_secrets_dir": os.path.join(d, "node", "secrets"),
                          "tmkms_remote_dir": os.path.join(d, "tmkms")},
                 "tasks": SEL}]
        path = os.path.join(d, "play.yml")
        with open(path, "w") as f:
            yaml.safe_dump(play, f, sort_keys=False, width=1000)
        for mode in ([], ["--check"]):
            # A blocked read (the FIFO case on a guard that reads before it
            # checks) is a failure, not a hang: its own process group, killed.
            p = subprocess.Popen(["ansible-playbook", "-i", "localhost,", "-c", "local", path] + mode,
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                 start_new_session=True)
            try:
                out, _ = p.communicate(timeout=60)
            except subprocess.TimeoutExpired:
                os.killpg(p.pid, signal.SIGKILL)
                if kind == "fifo":
                    # The module may run outside that group: an EOF on the FIFO
                    # ends its blocked read (ENXIO: no reader left).
                    try:
                        os.close(os.open(key, os.O_WRONLY | os.O_NONBLOCK))
                    except OSError:
                        pass
                p.communicate()
                ok = False
                print("case %r %s: blocked" % (name, " ".join(mode) or "normal"))
                continue
            got = p.returncode != 0
            if got != refused:
                ok = False
                print("case %r %s: %s, want %s\n%s" % (name, " ".join(mode) or "normal",
                      "refused" if got else "accepted", "refused" if refused else "accepted",
                      out[-2000:]))
finally:
    shutil.rmtree(root)
print("%d consensus.key cases, normal and --check: %s" % (len(CASES), "ok" if ok else "FAILED"))
sys.exit(0 if ok else 1)
