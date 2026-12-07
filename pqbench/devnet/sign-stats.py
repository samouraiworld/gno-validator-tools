#!/usr/bin/env python3
"""Sign latency per validator from the "W42 sign" log lines of the sign-timing
patch, inside the height window measured by signbench.sh; rounds > 0 and
commits with missing precommits.

    python3 sign-stats.py <outdir>
"""
import json
import pathlib
import sys

out = pathlib.Path(sys.argv[1])
meta = dict(kv.split("=") for kv in (out / "meta.txt").read_text().split())
lo, hi = int(meta["from"]), int(meta["to"])
res = json.loads((out / "result.json").read_text())
missing = sum(1 for p in res["PerHeight"] if p["CommitSigs"] < res["Nodes"])


def pct(xs, q):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(q * len(xs)))] if xs else float("nan")


allv = []
for f in sorted(out.glob("log-validator*.txt")):
    votes, props, rounds, errs = [], [], 0, 0
    for line in f.read_text().splitlines():
        if '"W42 sign"' not in line:
            continue
        try:
            j = json.loads(line)
        except ValueError:
            continue
        if not lo <= int(j["height"]) <= hi:
            continue
        rounds += int(j["round"]) > 0
        errs += bool(j["err"])
        (votes if j["kind"] == "vote" else props).append(int(j["us"]))
    allv += votes
    print(f"{f.stem[4:]}: votes n={len(votes)} med_us={pct(votes, .5)} p90_us={pct(votes, .9)} max_us={max(votes or [0])}"
          f" proposals n={len(props)} med_us={pct(props, .5)} max_us={max(props or [0])} round>0={rounds} sign_err={errs}")
print(f"all: vote_sign_med_us={pct(allv, .5)} p90_us={pct(allv, .9)} heights={hi - lo + 1} commits_missing_sigs={missing}")
