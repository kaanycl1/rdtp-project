"""Simulated benchmark: one path versus two paths under the course shaping policies.

Path A follows ``tc/policy1`` and path B follows ``tc/policy2``, as in
``tc_policy.sh``. Each run starts at a different point of the policy cycle and
uses different loss seeds. Run from the repository root::

    python3 -m benchmarks.simulate
    python3 -m benchmarks.simulate --files test3 --offsets 0 60 120 --seeds 2 --csv out.csv

Results come from ``rdtp.netsim``, not from the real server.
"""
from __future__ import annotations

import argparse
import csv
import statistics
from pathlib import Path

from rdtp.netsim import Link, parse_policy, simulate

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "upstream" / "FileListServer" / "files"
POLICIES = ROOT / "upstream" / "FileListServer" / "tc"
MODES = ("A only", "B only", "A+B")


def run(files, offsets, seeds):
    policy_a = parse_policy((POLICIES / "policy1").read_text())
    policy_b = parse_policy((POLICIES / "policy2").read_text())
    rows = []
    for name in files:
        size = (FIXTURES / name).stat().st_size
        for offset in offsets:
            for seed in range(seeds):
                for mode in MODES:
                    links = {}
                    if "A" in mode:
                        links["A"] = Link(policy_a, offset=offset, seed=2 * seed)
                    if "B" in mode:
                        links["B"] = Link(policy_b, offset=offset, seed=2 * seed + 1)
                    result = simulate(links, size)
                    rows.append({
                        "file": name, "bytes": size, "offset": offset, "seed": seed, "mode": mode,
                        "seconds": result.duration, "goodput_kBps": result.goodput / 1000,
                        "duplicate_pct": 100 * result.duplicate_bytes / size,
                        "retried_pct": 100 * result.retried_bytes / size,
                        "timeouts": result.timeouts,
                        "share_a": result.share("A") if "A" in links else 0.0,
                    })
    return rows


def summarize(rows):
    lines = ["| File | Mode | Mean time (s) | Mean goodput (kB/s) | vs best single path "
             "| Duplicate % | Retried % | Timeouts | A share |",
             "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"]
    best_single = {}
    for row in rows:
        if row["mode"] != "A+B":
            key = (row["file"], row["offset"], row["seed"])
            best_single[key] = min(best_single.get(key, float("inf")), row["seconds"])
    for name in dict.fromkeys(row["file"] for row in rows):
        for mode in MODES:
            group = [r for r in rows if r["file"] == name and r["mode"] == mode]
            ratios = [r["seconds"] / best_single[(r["file"], r["offset"], r["seed"])]
                      for r in group]
            lines.append(
                f"| {name} | {mode} | {statistics.mean(r['seconds'] for r in group):.2f} "
                f"| {statistics.mean(r['goodput_kBps'] for r in group):.0f} "
                f"| {statistics.mean(ratios):.2f}x "
                f"| {statistics.mean(r['duplicate_pct'] for r in group):.2f} "
                f"| {statistics.mean(r['retried_pct'] for r in group):.1f} "
                f"| {statistics.mean(r['timeouts'] for r in group):.0f} "
                f"| {statistics.mean(r['share_a'] for r in group):.2f} |")
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--files", nargs="+", default=["test1", "test2", "test3.6M"])
    parser.add_argument("--offsets", nargs="+", type=float, default=[0, 45, 90, 135],
                        help="seconds into the 180 s policy cycle at which each run starts")
    parser.add_argument("--seeds", type=int, default=3)
    parser.add_argument("--csv", type=Path, help="also write one row per run to this file")
    args = parser.parse_args()
    rows = run(args.files, args.offsets, args.seeds)
    print(summarize(rows))
    if args.csv:
        args.csv.parent.mkdir(parents=True, exist_ok=True)
        with args.csv.open("w", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)


if __name__ == "__main__":
    main()
