"""Print a markdown table from compare.sh results. Usage: summarize.py DIR FILE"""
import json
import sys
from pathlib import Path


def main(directory, name):
    runs = {}
    for path in Path(directory).glob(f"{name}-*-*.json"):
        mode, offset = path.stem[len(name) + 1:].rsplit("-", 1)
        runs[int(offset), mode] = json.loads(path.read_text())
    print("| Offset (s) | A only (s) | B only (s) | A+B (s) | A+B vs best single | A share | Duplicate % | MD5 |")
    print("| ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |")
    for offset in sorted({offset for offset, _ in runs}):
        row = {mode: runs.get((offset, mode)) for mode in ("A", "B", "AB")}
        cells = [f"{r['seconds']:.2f}" if r else "failed" for r in row.values()]
        singles = [r["seconds"] for r in (row["A"], row["B"]) if r]
        both = row["AB"]
        ratio = f"{both['seconds'] / min(singles):.2f}x" if both and singles else "-"
        share = dup = "-"
        if both:
            share = f"{both['paths'].get('A', {}).get('unique_bytes', 0) / both['bytes']:.2f}"
            dup = f"{100 * sum(p['duplicate_bytes'] for p in both['paths'].values()) / both['bytes']:.1f}"
        md5 = "ok" if all(r and r["md5_ok"] for r in row.values()) else "MISMATCH"
        print(f"| {offset} | {' | '.join(cells)} | {ratio} | {share} | {dup} | {md5} |")


if __name__ == "__main__":
    main(*sys.argv[1:])
