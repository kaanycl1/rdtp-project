"""Print a markdown table from compare.sh results. Usage: summarize.py DIR FILE

Times are means over repeated runs, with the range when there is more than one.
Goodput and retried bytes are for the two-path runs.
"""
import json
import re
import statistics
import sys
from collections import defaultdict
from pathlib import Path

MODES = ("A", "B", "AB")


def load(directory, name):
    runs = defaultdict(list)
    pattern = re.compile(re.escape(name) + r"-(A|B|AB)-(\d+)(?:-r\d+)?\.json$")
    for path in sorted(Path(directory).iterdir()):
        match = pattern.match(path.name)
        if match:
            runs[int(match[2]), match[1]].append(json.loads(path.read_text()))
    return runs


def seconds(runs):
    if not runs:
        return "failed"
    times = [r["seconds"] for r in runs]
    mean = statistics.mean(times)
    return f"{mean:.2f}" if len(times) == 1 else f"{mean:.2f} ({min(times):.2f}-{max(times):.2f})"


def main(directory, name):
    runs = load(directory, name)
    counts = {len(v) for v in runs.values()}
    print(f"Runs per case: {', '.join(map(str, sorted(counts)))}")
    print()
    print("| Offset (s) | A only (s) | B only (s) | A+B (s) | A+B vs best single | "
          "A+B goodput (kB/s) | A share | Retried % | Duplicate % | MD5 |")
    print("| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |")
    for offset in sorted({offset for offset, _ in runs}):
        row = {mode: runs.get((offset, mode), []) for mode in MODES}
        singles = [statistics.mean(r["seconds"] for r in row[m]) for m in ("A", "B") if row[m]]
        both = row["AB"]
        ratio = goodput = share = retried = dup = "-"
        if both:
            mean = statistics.mean(r["seconds"] for r in both)
            if singles:
                ratio = f"{mean / min(singles):.2f}x"
            goodput = f"{statistics.mean(r['goodput_bytes_per_s'] for r in both) / 1000:.0f}"
            share = f"{statistics.mean(r['paths'].get('A', {}).get('unique_bytes', 0) / r['bytes'] for r in both):.2f}"
            retried = f"{statistics.mean(100 * sum(p['retried_bytes'] for p in r['paths'].values()) / r['bytes'] for r in both):.1f}"
            dup = f"{statistics.mean(100 * sum(p['duplicate_bytes'] for p in r['paths'].values()) / r['bytes'] for r in both):.1f}"
        all_runs = [r for m in MODES for r in row[m]]
        md5 = "ok" if all(row.values()) and all(r["md5_ok"] for r in all_runs) else "MISMATCH or missing"
        print(f"| {offset} | {seconds(row['A'])} | {seconds(row['B'])} | {seconds(both)} | {ratio} | "
              f"{goodput} | {share} | {retried} | {dup} | {md5} |")


if __name__ == "__main__":
    main(*sys.argv[1:])
